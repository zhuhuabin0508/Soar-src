"""标准告警列表 API。

- ``GET /alerts``：分页列表（筛选/排序全部后端执行，深分页用延迟关联）。
- ``GET /alerts/{id}``：详情（JSON 字段全部反序列化返回）。
- ``GET /alerts/stats``：列表页顶部统计卡片。
- ``POST /alerts/export``：CSV 导出（文件名 告警列表_YYYYMMDD_HHmmss.csv）。
"""
import csv
import io
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.core.audit import get_client_ip, log_audit
from app.core.timezone import beijing_now
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.alert_event import AlertEvent
from app.models.alert_handle_log import AlertHandleLog
from app.models.alert_related_log import AlertRelatedLog
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.ingestion_metric import IngestionMetric
from app.models.parse_error import ParseErrorQueue
from app.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["alerts"])

# 支持排序的列（表头排序白名单）
SORTABLE_COLUMNS = {
    "occur_timestamp": AlertEvent.occur_timestamp,
    "risk_level": AlertEvent.risk_level,
    "severity": AlertEvent.severity,
    "created_at": AlertEvent.created_at,
}

# 列头统计（点击字段查看取值分布）：字段 → (展示名, 取值列)；gpt_verdict 由分析结果归一化派生
FIELD_STATS_COLUMNS = {
    "alert_name": ("告警名称", AlertEvent.alert_name),
    "threat_type": ("威胁类型", AlertEvent.threat_type),
    "threat_class": ("威胁分类", AlertEvent.threat_class),
    "device_type": ("设备类型", AlertEvent.device_type),
    "risk_level": ("风险等级", AlertEvent.risk_level_name),
    "attack_state": ("攻击状态", AlertEvent.attack_state_name),
    "deal_status": ("处置状态", AlertEvent.deal_status_name),
    "stage": ("告警阶段", AlertEvent.stage_name),
    "direction": ("访问方向", AlertEvent.direction_name),
    "protocol": ("协议", AlertEvent.protocol),
    "parse_status": ("解析状态", AlertEvent.parse_status),
    "event_version": ("事件版本", AlertEvent.event_version),
    "gpt_verdict": ("GPT研判结论", None),
}

# JSON 文本字段 → 反序列化（列表/详情共用，体积可控）
_JSON_FIELDS = (
    "devices", "host_ip", "risk_tag", "src_ip", "dst_ip",
    "attck_technique", "extensions",
)
# 详情专有 JSON 字段（体积大，列表模式不返回）
_JSON_FIELDS_DETAIL = ("parse_warnings", "threat_define")

# IP 列表字段：展示前按唯一值去重（XDR 聚合告警会重复上报同一 IP）
_IP_LIST_FIELDS = ("src_ip", "dst_ip", "host_ip")


def _load_json(raw: Any) -> Any:
    """JSON 字符串 → 对象；解析失败原样返回，空/非字符串直接返回。"""
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return raw
    return raw


def _dedupe_ip_list(value: Any) -> Any:
    """IP 数组去重（保留首次出现顺序）；非数组原样返回。"""
    if not isinstance(value, list):
        return value
    seen = set()
    out = []
    for item in value:
        key = "" if item is None else str(item).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out

# 导出 CSV 列（表头 → 取值字段）
_EXPORT_COLUMNS = [
    ("告警名称", "alert_name"), ("风险等级", "risk_level_name"), ("严重度", "severity"),
    ("置信度", "confidence"), ("设备类型", "device_type"), ("攻击状态", "attack_state_name"),
    ("源IP", "src_ip"), ("源端口", "src_port"), ("目的IP", "dst_ip"), ("目的端口", "dst_port"),
    ("方向", "direction_name"), ("协议", "protocol"), ("攻击阶段", "stage_name"),
    ("威胁大类", "threat_class"), ("威胁类型", "threat_type"),
    ("处置状态", "deal_status_name"), ("解析状态", "parse_status"),
    ("XDR告警ID", "xdr_alert_id"), ("事件版本", "event_version"),
    ("主体", "actor_name"), ("主体类型", "actor_kind"), ("动作", "action"),
    ("资源", "resource_name"), ("资源类型", "resource_type"), ("结果", "outcome"),
    ("发生时间", "occur_timestamp"), ("上报时间", "upload_time"), ("uuid", "uuid"),
]


def _parse_int_list(raw: str) -> list[int]:
    """逗号分隔整数串 → int 列表（忽略非法片段）。"""
    if not raw:
        return []
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            try:
                out.append(int(part))
            except ValueError:
                continue
    return out


def _body_int_list(body: dict, key: str) -> list[int]:
    """导出请求体里的多选筛选：兼容数组与逗号分隔字符串两种写法。"""
    value = body.get(key)
    if isinstance(value, (list, tuple, set)):
        value = ",".join(str(v) for v in value)
    return _parse_int_list(str(value or ""))


_EXPORT_MAX_ROWS = 10000


def _parse_dt(raw: str) -> Optional[datetime]:
    """ISO 字符串 → 北京时间 naive datetime（与库内存储一致）。"""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone(tz=None).replace(tzinfo=None)
        return dt
    except ValueError:
        return None


# IP 类关键词（IPv4 / IPv6 / 带端口）：按完整地址匹配
_IP_KEYWORD_RE = re.compile(
    r"^(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?$|^[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,}$"
)


def _build_query(
    db: Session,
    *,
    start_time: Optional[datetime],
    end_time: Optional[datetime],
    risk_levels: list[int],
    attack_states: list[int],
    deal_statuses: list[int],
    stages: list[int],
    directions: list[int],
    keyword: str,
    parse_status: str,
    device_type: str,
    field_filters: Optional[dict] = None,
):
    """构造告警列表筛选查询（列表/统计/导出共用）。"""
    query = db.query(AlertEvent)
    if start_time is not None:
        query = query.filter(AlertEvent.occur_timestamp >= start_time)
    if end_time is not None:
        query = query.filter(AlertEvent.occur_timestamp < end_time)
    if risk_levels:
        query = query.filter(AlertEvent.risk_level.in_(risk_levels))
    if attack_states:
        query = query.filter(AlertEvent.attack_state.in_(attack_states))
    if deal_statuses:
        # 未处置包含新入库的 -1（列默认值）与 0 两种取值
        codes = set(deal_statuses)
        if 0 in codes:
            codes.add(-1)
        query = query.filter(AlertEvent.deal_status.in_(codes))
    if stages:
        query = query.filter(AlertEvent.stage.in_(stages))
    if directions:
        # direction 列是 VARCHAR，前端筛选值按 int 传入；必须转字符串再比较，
        # 否则 PostgreSQL 报 operator does not exist: character varying = integer
        query = query.filter(AlertEvent.direction.in_([str(v) for v in directions]))
    if parse_status:
        query = query.filter(AlertEvent.parse_status == parse_status)
    if device_type:
        query = query.filter(AlertEvent.device_type == device_type)
    if keyword:
        # 关键词中的 LIKE 通配符按字面匹配；IP 类关键词按完整地址匹配，避免 1.2.3.4 命中 11.2.3.4
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        if _IP_KEYWORD_RE.fullmatch(keyword):
            exact = or_(AlertEvent.src_ip == keyword, AlertEvent.src_ip.ilike(f'%"{keyword}"%'))
            query = query.filter(or_(
                AlertEvent.alert_name.ilike(like, escape="\\"),
                exact,
                or_(AlertEvent.dst_ip == keyword, AlertEvent.dst_ip.ilike(f'%"{keyword}"%')),
            ))
        else:
            query = query.filter(or_(
                AlertEvent.alert_name.ilike(like, escape="\\"),
                AlertEvent.src_ip.ilike(like, escape="\\"),
                AlertEvent.dst_ip.ilike(like, escape="\\"),
            ))
    if field_filters:
        query = _apply_field_filters(db, query, field_filters)
    return query


def _serialize(row: AlertEvent, *, full: bool = False, list_mode: bool = False) -> dict[str, Any]:
    """行序列化。

    - 默认：轻量常用字段（导出等内部场景）。
    - ``list_mode=True``（列表接口）：全量普通字段供前端「显示列」自定义，
      剔除超大/详情专用文本字段（raw_data / base_content / proof_description /
      parse_warnings / threat_define），中等 JSON 字段反序列化，控制分页响应体积。
    - ``full=True``（详情）：全部字段（含大文本）+ JSON 字段反序列化。
    """
    data: dict[str, Any] = {
        "id": row.id,
        "uuid": row.uuid,
        "alert_name": row.alert_name,
        "risk_level": row.risk_level,
        "risk_level_name": row.risk_level_name,
        "severity": row.severity,
        "confidence": row.confidence,
        "device_type": row.device_type,
        "rule_id": row.rule_id,
        "log_type": row.log_type,
        "alert_rule_id": row.alert_rule_id,
        "alert_rule_name": row.alert_rule_name,
        "attack_state": row.attack_state,
        "attack_state_name": row.attack_state_name,
        "src_ip": row.src_ip,
        "src_port": row.src_port,
        "dst_ip": row.dst_ip,
        "dst_port": row.dst_port,
        "direction": row.direction,
        "direction_name": row.direction_name,
        "protocol": row.protocol,
        "stage": row.stage,
        "stage_name": row.stage_name,
        "deal_status": row.deal_status,
        # 名称列为空时按状态码补齐；-1（新入库默认值）即未处置
        "deal_status_name": row.deal_status_name
        or _DEAL_STATUS_NAMES.get(0 if row.deal_status in (None, -1) else row.deal_status, ""),
        "assignee_id": row.assignee_id,
        "assignee_name": row.assignee_name,
        "handled_at": row.handled_at,
        "parse_status": row.parse_status,
        "occur_timestamp": row.occur_timestamp,
        "created_at": row.created_at,
        # 告警聚合（XDR：同键同窗合并计数，1=未聚合）
        "aggregation_count": row.aggregation_count if row.aggregation_count is not None else 1,
        # A2：XDR 原始告警 ID / 事件版本 / 去重指纹
        "xdr_alert_id": row.xdr_alert_id or "",
        "event_version": row.event_version if row.event_version is not None else 1,
        "dedup_fingerprint": row.dedup_fingerprint or "",
        # L3：Event v1 活动投影
        "event_schema_version": row.event_schema_version or "1.0",
        "actor_id": row.actor_id or "",
        "actor_kind": row.actor_kind or "",
        "actor_name": row.actor_name or "",
        "action": row.action or "",
        "resource_type": row.resource_type or "",
        "resource_id": row.resource_id or "",
        "resource_name": row.resource_name or "",
        "outcome": row.outcome or "",
    }
    if not (full or list_mode):
        return data
    # ===== 全量普通字段（列表/详情共用；大文本仅详情返回）=====
    data.update({
        "seq_id": row.seq_id,
        "tenant": row.tenant,
        "customer": row.customer,
        "data_version": row.data_version,
        "strategy_id": row.strategy_id,
        "agent_id": row.agent_id,
        "asset_id": row.asset_id,
        "region_id": row.region_id,
        "relate_asset_type": row.relate_asset_type,
        "relate_asset_type_name": row.relate_asset_type_name,
        "relate_asset_id": row.relate_asset_id,
        "relate_asset_name": row.relate_asset_name,
        "relate_asset_ip": row.relate_asset_ip,
        "group_id": row.group_id,
        "subject_type": row.subject_type,
        "user_name": row.user_name,
        "account_id": row.account_id,
        "account_name": row.account_name,
        "first_timestamp": row.first_timestamp,
        "last_timestamp": row.last_timestamp,
        "upload_timestamp": row.upload_timestamp,
        "upload_time": row.upload_time,
        "upload_time_raw": row.upload_time_raw,
        "time_region": row.time_region,
        "description": row.description,
        "recommendation": row.recommendation,
        "src_asset_id": row.src_asset_id,
        "src_ip_tag": row.src_ip_tag,
        "src_ip_tag_name": row.src_ip_tag_name,
        "src_region_id": row.src_region_id,
        "src_region_name": row.src_region_name,
        "dst_asset_id": row.dst_asset_id,
        "dst_region_id": row.dst_region_id,
        "dst_region_name": row.dst_region_name,
        "xff_client_ip": row.xff_client_ip,
        "src_country": row.src_country,
        "src_province": row.src_province,
        "src_city": row.src_city,
        "threat_class": row.threat_class,
        "threat_type": row.threat_type,
        "threat_sub_type": row.threat_sub_type,
        "proof_type": row.proof_type,
        # 应用层标准字段（URL / 域名 / 请求响应、文件与病毒、登录）
        "url": row.url or "",
        "http_uri": row.http_uri or "",
        "domain": row.domain or "",
        "http_method": row.http_method or "",
        "http_status": row.http_status if row.http_status is not None else -1,
        "referer": row.referer or "",
        "user_agent": row.user_agent or "",
        "request_content_type": row.request_content_type or "",
        "response_content_type": row.response_content_type or "",
        "file_name": row.file_name or "",
        "file_path": row.file_path or "",
        "virus_name": row.virus_name or "",
        "login_user": row.login_user or "",
        "login_type": row.login_type or "",
        "login_success": row.login_success if row.login_success is not None else -1,
    })
    # 中等 JSON 字段：反序列化（列表/详情共用）
    for field in _JSON_FIELDS:
        value = _load_json(getattr(row, field, None))
        if field in _IP_LIST_FIELDS:
            value = _dedupe_ip_list(value)
        data[field] = value
    if not full:
        return data
    # ===== 详情专有：超大文本字段 + 详情 JSON 字段 =====
    data.update({
        "proof_description": row.proof_description,
        "base_content": row.base_content,
        # 请求/响应报文等长文本仅详情返回
        "request_head": row.request_head or "",
        "request_body": row.request_body or "",
        "response_head": row.response_head or "",
        "response_body": row.response_body or "",
        "packet_data": row.packet_data or "",
    })
    for field in _JSON_FIELDS_DETAIL:
        data[field] = _load_json(getattr(row, field, None))
    # raw_data 单独处理：尝试格式化为对象（前端再做格式化高亮）；空串统一为 None
    data["raw_data"] = _load_json(row.raw_data) if row.raw_data else None
    return data


# ===== GPT 研判结论（列表列）=====
# 分析结论归一化到标准取值：等待GPT研判 / 真实攻击成功 / 真实攻击未成功 / 误报 /
# 脆弱性访问 / 主机失陷活动 / 病毒木马活动 / 疑似攻击行为 / 数据不足
GPT_VERDICT_WAITING = "等待GPT研判"
GPT_VERDICT_INSUFFICIENT = "数据不足"
# (标准取值, 命中关键词)：按顺序匹配结论原文，未命中时保留原文（自定义结论）
_GPT_VERDICT_PATTERNS = (
    (GPT_VERDICT_INSUFFICIENT, ("数据不足", "信息不足", "无法判定", "证据不足")),
    ("误报", ("误报", "正常业务", "业务正常", "白名单", "爬虫", "公开文件", "公开站点", "sitemap", "正常访问")),
    ("病毒木马活动", ("病毒", "木马", "恶意软件", "蠕虫")),
    ("主机失陷活动", ("失陷", "被控", "后门")),
    ("脆弱性访问", ("脆弱性", "漏洞扫描", "漏洞探测", "扫描探测", "敏感文件", "文件探测", "信息收集")),
    ("疑似攻击行为", ("疑似", "可疑")),
    ("真实攻击未成功", ("未成功", "失败", "未遂", "已阻断", "被拦截")),
    ("真实攻击成功", ("成功",)),
)
# 无法归类的历史自由文本结论统一归入「疑似攻击行为」，保证列表与统计只出现标准结论档位
GPT_VERDICT_FALLBACK = "疑似攻击行为"


def _normalize_gpt_verdict(verdict: str) -> str:
    """模型给出的结论 → 标准研判结论（仅限截图确认的档位，无法归类时归入疑似攻击行为）。"""
    value = (verdict or "").strip()
    for label, keywords in _GPT_VERDICT_PATTERNS:
        if any(keyword in value for keyword in keywords):
            return label
    return GPT_VERDICT_FALLBACK


def _attach_gpt_verdicts(db: Session, items: list[dict]) -> None:
    """为列表行补充 GPT 研判结论：分析中/未分析显示「等待GPT研判」，分析失败显示「数据不足」。"""
    ids = [item["id"] for item in items]
    if not ids:
        return
    rows = (
        db.query(AlertAgentAnalysis.alert_id, AlertAgentAnalysis.status, AlertAgentAnalysis.result)
        .filter(AlertAgentAnalysis.alert_id.in_(ids))
        .all()
    )
    by_alert = {alert_id: (status, result) for alert_id, status, result in rows}
    for item in items:
        status, result = by_alert.get(item["id"], (None, None))
        verdict = ""
        if status == "success" and isinstance(result, dict):
            verdict = str(result.get("verdict") or "").strip()
        if verdict:
            item["gpt_verdict"] = _normalize_gpt_verdict(verdict)
            item["gpt_verdict_raw"] = verdict
        elif status == "failed" or status == "success":
            item["gpt_verdict"] = GPT_VERDICT_INSUFFICIENT
        else:
            # 尚未分析 / 排队中 / 分析中
            item["gpt_verdict"] = GPT_VERDICT_WAITING
        item["gpt_analysis_status"] = status or "none"


# ===== 列头统计 / 字段筛选 =====
def _parse_field_filters(raw: str) -> dict:
    """字段筛选 JSON → {field: {include: [...], exclude: [...]}}；非法内容直接忽略。"""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict = {}
    for field, rule in data.items():
        if field not in FIELD_STATS_COLUMNS or not isinstance(rule, dict):
            continue

        def _values(key: str) -> list[str]:
            values = rule.get(key)
            if not isinstance(values, list):
                return []
            return [str(v) for v in values if v is not None][:200]

        include, exclude = _values("include"), _values("exclude")
        if include or exclude:
            out[field] = {"include": include, "exclude": exclude}
    return out


def _gpt_verdict_categories(db: Session, query) -> dict[int, str]:
    """查询范围内每条告警的研判结论档位（没有分析记录的告警不出现在结果中）。"""
    ids_sub = query.with_entities(AlertEvent.id.label("id")).subquery()
    verdict_expr = AlertAgentAnalysis.result["verdict"].as_string()
    rows = (
        db.query(AlertAgentAnalysis.alert_id, AlertAgentAnalysis.status, verdict_expr)
        .join(ids_sub, ids_sub.c.id == AlertAgentAnalysis.alert_id)
        .all()
    )
    out: dict[int, str] = {}
    for alert_id, status, verdict in rows:
        text = (verdict or "").strip()
        if status == "success" and text:
            out[alert_id] = _normalize_gpt_verdict(text)
        elif status == "failed" or status == "success":
            out[alert_id] = GPT_VERDICT_INSUFFICIENT
        else:
            out[alert_id] = GPT_VERDICT_WAITING
    return out


def _deal_status_filter(query, include: list, exclude: list):
    """处置状态筛选按状态码匹配（统计卡片里的「未处置」= 0，同时包含新入库的 -1）。"""
    known = list(_DEAL_STATUS_NAMES) + [-1]

    def codes_of(values: list) -> list:
        out = []
        for value in values:
            try:
                code = int(value)
            except (TypeError, ValueError):
                continue
            out.extend([-1, 0] if code == 0 else [code])
        return out

    if include:
        conds = []
        if "" in include:
            conds.append(~AlertEvent.deal_status.in_(known))
        codes = codes_of(include)
        if codes:
            conds.append(AlertEvent.deal_status.in_(codes))
        query = query.filter(or_(*conds))
    if exclude:
        conds = []
        if "" in exclude:
            conds.append(AlertEvent.deal_status.in_(known))
        codes = codes_of(exclude)
        if codes:
            conds.append(~AlertEvent.deal_status.in_(codes))
        query = query.filter(and_(*conds))
    return query


def _apply_field_filters(db: Session, query, field_filters: Optional[dict]):
    """把列头统计卡片里的包含/排除条件应用到查询上。"""
    for field, rule in (field_filters or {}).items():
        include = rule.get("include") or []
        exclude = rule.get("exclude") or []
        if not include and not exclude:
            continue
        if field == "deal_status":
            query = _deal_status_filter(query, include, exclude)
            continue
        _, col = FIELD_STATS_COLUMNS[field]
        if col is not None:
            # 空值（NULL 或空串）在统计卡片里显示为「未知」，筛选时按同一口径处理
            include_blank = "" in include
            exclude_blank = "" in exclude
            include_values = [v for v in include if v != ""]
            exclude_values = [v for v in exclude if v != ""]
            if include:
                conds = []
                if include_blank:
                    conds.append(or_(col.is_(None), col == ""))
                if include_values:
                    conds.append(col.in_(include_values))
                query = query.filter(or_(*conds))
            if exclude:
                conds = []
                if exclude_blank:
                    conds.append(and_(col.is_not(None), col != ""))
                if exclude_values:
                    conds.append(or_(col.is_(None), ~col.in_(exclude_values)))
                query = query.filter(and_(*conds))
            continue
        # GPT研判结论：先解析查询范围内每条告警的结论档位，再按档位保留
        categories = _gpt_verdict_categories(db, query)
        alert_ids = [row[0] for row in query.with_entities(AlertEvent.id).all()]
        keep = []
        for alert_id in alert_ids:
            category = categories.get(alert_id, GPT_VERDICT_WAITING)
            if include and category not in include:
                continue
            if exclude and category in exclude:
                continue
            keep.append(alert_id)
        query = query.filter(AlertEvent.id.in_(keep)) if keep else query.filter(False)
    return query


def _serialize_agent_analysis(row: Optional[AlertAgentAnalysis]) -> Optional[dict]:
    """告警综合分析结果序列化（无记录返回 None）。"""
    if row is None:
        return None
    return {
        "id": row.id,
        "status": row.status,
        "trigger_source": row.trigger_source,
        "agent_id": row.agent_id,
        "model_name": row.model_name,
        "run_id": row.run_id,
        "result": row.result,
        "thinking": row.thinking,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "duration_ms": row.duration_ms,
        "error_msg": row.error_msg,
        "metrics": row.metrics,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


# ===== IP 上下文：资产精确匹配 / 归属地区 =====
# 资产卡片展示的扩展字段（assets.extra_fields）
_ASSET_EXTRA_KEYS = ("操作系统", "实例名称", "业务区", "运维单位", "责任人", "资产一级分类", "资产二级分类")
_IP_CTX_MAX_IPS = 5
# IP 归属地区进程内缓存（地址库基本不变；同一 IP 在列表翻页/刷新时反复出现）
_IP_REGION_CACHE: dict[str, str] = {}
_IP_REGION_CACHE_MAX = 20000


def _lookup_ip_regions(db: Session, ips: list[str]) -> dict[str, str]:
    """批量查询 IP 归属地区：每个地址库只查一次，结果与逐个点查（``lookup_ip_region``）一致。

    单个点查用 ``ip_range @> ip`` 取出各库命中的网段，再按地址库优先级取首个能拼出
    归属地区的库；同一地址库内命中多个网段时取起始地址最大的网段。这里一次取回
    包含任一待查地址的网段并按 IP 分组，沿用同一选取规则。
    """
    import ipaddress
    from bisect import bisect_left

    from sqlalchemy import BigInteger, bindparam, text as sa_text
    from sqlalchemy.dialects.postgresql import ARRAY

    from app.api.v1.ip_library import LIBRARY_DEFS, LIBRARY_MODELS, _exclude_hk_mo_overlap
    from app.core.ip_region import _REGION_LIBRARY_PRIORITY, _compose_region_text

    ip_by_value: dict[int, str] = {}
    for ip in ips:
        try:
            addr = ipaddress.IPv4Address(str(ip or "").strip())
        except ValueError:
            continue
        ip_by_value.setdefault(int(addr), ip)
    if not ip_by_value:
        return {}

    values = sorted(ip_by_value)
    matches: dict[int, list[dict]] = {value: [] for value in values}
    # 包含任一待查地址的网段一次取回（GiST 索引支持 @> ANY，仍是每个地址一次索引探测）
    contains_any = sa_text("ip_range @> ANY(CAST(:ips AS bigint[]))").bindparams(
        bindparam("ips", value=values, type_=ARRAY(BigInteger))
    )
    for library_type, model in LIBRARY_MODELS.items():
        query = db.query(model).filter(contains_any)
        if library_type == "overseas":
            # 港澳网段归属 hk_mo，点查不再重复返回 overseas 的同网段记录
            query = query.filter(_exclude_hk_mo_overlap(model))
        for record in query.order_by(model.ip_start).all():
            match = {
                "library_type": library_type,
                "library_label": LIBRARY_DEFS[library_type]["label"],
                **record.to_dict(),
            }
            # 网段为右开区间 [ip_start, ip_end)：二分找出落在该网段内的待查地址
            for value in values[bisect_left(values, record.ip_start):bisect_left(values, record.ip_end)]:
                matches[value].append(match)

    regions: dict[str, str] = {}
    for value, ip in ip_by_value.items():
        by_type = {
            match.get("library_type"): match
            for match in matches[value]
            if isinstance(match, dict) and match.get("library_type")
        }
        for library_type in _REGION_LIBRARY_PRIORITY:
            match = by_type.get(library_type)
            if not match:
                continue
            text = _compose_region_text(match)
            if text:
                regions[ip] = text
                break
    return regions


def _attach_ip_context(db: Session, rows: list, items: list[dict]) -> None:
    """为序列化结果补充 src_ip_info / dst_ip_info。

    每个 IP 一项 {ip, region, asset}：asset 为本地资产库中「单个 IP 完全相同」的资产
    （网段/区间包含不算匹配，按未匹配处理）；未匹配时 region 取 IP 地址库归属地区，
    再回退告警自带的区域名。XDR 自带的关联资产名称作为目的侧兜底。
    """
    try:
        from app.core.asset_index_cache import ensure_asset_index

        single = ensure_asset_index(db).get("single") or {}
    except Exception:  # noqa: BLE001
        logger.warning("资产索引加载失败，IP 上下文按未匹配资产处理", exc_info=True)
        single = {}

    resolved: dict[str, dict] = {}
    asset_ids: set[int] = set()

    def resolve(ip: str) -> dict:
        info = resolved.get(ip)
        if info is None:
            hit = single.get(ip)
            info = {"ip": ip, "region": "", "asset": None, "asset_id": int(hit[0]) if hit else None}
            resolved[ip] = info
            if info["asset_id"]:
                asset_ids.add(info["asset_id"])
        return info

    for row, data in zip(rows, items):
        for side in ("src", "dst"):
            raw = _dedupe_ip_list(_load_json(getattr(row, f"{side}_ip", None)))
            ips = raw if isinstance(raw, list) else ([raw] if raw else [])
            infos = []
            for ip in ips[:_IP_CTX_MAX_IPS]:
                text = "" if ip is None else str(ip).strip()
                if not text:
                    continue
                info = resolve(text)
                if (
                    info["asset"] is None and info["asset_id"] is None
                    and row.relate_asset_name and text == (row.relate_asset_ip or "").strip()
                ):
                    info["asset"] = {"id": None, "name": row.relate_asset_name, "type_code": "", "external": True}
                infos.append(info)
            data[f"{side}_ip_info"] = infos

    if asset_ids:
        from app.models.asset import Asset

        for asset in db.query(Asset).filter(Asset.id.in_(asset_ids)).all():
            extra = _load_json(asset.extra_fields) if asset.extra_fields else {}
            info = {
                "id": asset.id,
                "name": asset.name or asset.identifier or "",
                "type_code": asset.type_code or "",
                "ip": asset.ip or asset.identifier or "",
                "owner": asset.owner or "",
                "department": asset.department or "",
                "criticality": asset.criticality or "",
                "status": asset.status or "",
                "location": asset.location or "",
                "extra": {k: extra[k] for k in _ASSET_EXTRA_KEYS if isinstance(extra, dict) and extra.get(k)},
            }
            for item in resolved.values():
                if item["asset_id"] == asset.id:
                    item["asset"] = info

    if any(not i["asset"] for i in resolved.values()):
        # 缓存未命中的地址一次批量查询（每个地址库只查一次），结果写回进程内缓存
        uncached = sorted({
            item["ip"] for item in resolved.values()
            if item["asset"] is None and item["ip"] not in _IP_REGION_CACHE
        })
        if uncached:
            try:
                regions = _lookup_ip_regions(db, uncached)
            except Exception:  # noqa: BLE001
                logger.warning("IP 归属地区批量查询失败，按无归属地区处理", exc_info=True)
                regions = {}
            for ip in uncached:
                if len(_IP_REGION_CACHE) >= _IP_REGION_CACHE_MAX:
                    _IP_REGION_CACHE.clear()
                _IP_REGION_CACHE[ip] = regions.get(ip, "")
        for item in resolved.values():
            if item["asset"] is None:
                item["region"] = _IP_REGION_CACHE.get(item["ip"], "")
    for row, data in zip(rows, items):
        for side in ("src", "dst"):
            fallback = data.get(f"{side}_region_name") or " ".join(
                x for x in (data.get(f"{side}_country"), data.get(f"{side}_province")) if x
            ).strip()
            for info in data[f"{side}_ip_info"]:
                info["region"] = info["region"] or fallback
                info.pop("asset_id", None)


@router.get("", dependencies=[Depends(require_permission("alert", "view"))])
def list_alerts(    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    sort: str = Query("occur_timestamp", description="排序字段：occur_timestamp/risk_level/severity/created_at"),
    order: str = Query("desc", description="asc / desc"),
    start_time: str = Query("", description="发生时间起（ISO），默认最近24小时"),
    end_time: str = Query("", description="发生时间止（ISO）"),
    risk_levels: str = Query("", description="风险等级多选，逗号分隔"),
    attack_states: str = Query("", description="攻击状态多选，逗号分隔"),
    deal_statuses: str = Query("", description="处置状态多选，逗号分隔"),
    stages: str = Query("", description="告警阶段多选，逗号分隔"),
    directions: str = Query("", description="访问方向多选，逗号分隔"),
    keyword: str = Query("", description="源IP/目的IP/告警名称模糊匹配"),
    parse_status: str = Query("", description="success/partial/fail"),
    device_type: str = Query("", description="设备类型"),
    field_filters: str = Query("", description="列头统计卡片筛选 JSON"),
    db: Session = Depends(get_db),
) -> dict:
    """分页查询告警（深分页用延迟关联：先取 id 子查询再回表）。"""
    st = _parse_dt(start_time)
    et = _parse_dt(end_time)
    if st is None and et is None:
        st = beijing_now() - timedelta(hours=24)

    query = _build_query(
        db,
        start_time=st, end_time=et,
        risk_levels=_parse_int_list(risk_levels),
        attack_states=_parse_int_list(attack_states),
        deal_statuses=_parse_int_list(deal_statuses),
        stages=_parse_int_list(stages),
        directions=_parse_int_list(directions),
        keyword=keyword.strip(),
        parse_status=parse_status,
        device_type=device_type,
        field_filters=_parse_field_filters(field_filters),
    )
    total = query.count()

    col = SORTABLE_COLUMNS.get(sort)
    if col is None:
        col = AlertEvent.occur_timestamp
    order_col = col.desc() if str(order).lower() == "desc" else col.asc()

    # 延迟关联：offset/limit 只作用在 id 子查询上，大偏移时避免整行扫描排序
    subq = (
        query.with_entities(AlertEvent.id)
        .order_by(order_col, AlertEvent.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .subquery()
    )
    rows = (
        db.query(AlertEvent)
        .join(subq, AlertEvent.id == subq.c.id)
        .order_by(order_col, AlertEvent.id.desc())
        .all()
    )
    items = [_serialize(r, list_mode=True) for r in rows]
    _attach_ip_context(db, rows, items)
    _attach_gpt_verdicts(db, items)
    return {
        "total": total,
        "items": items,
        "page": page,
        "page_size": page_size,
    }


@router.get("/stats", dependencies=[Depends(require_permission("alert", "view"))])
def alert_stats(db: Session = Depends(get_db)) -> dict:
    """列表页顶部统计卡片：今日告警总数（对比昨日）、今日高危及以上、解析失败数、接入设备类型数。"""
    now = beijing_now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_start = today_start - timedelta(days=1)

    today_total = db.query(func.count(AlertEvent.id)).filter(
        AlertEvent.occur_timestamp >= today_start,
        AlertEvent.occur_timestamp < now,
    ).scalar() or 0
    yesterday_total = db.query(func.count(AlertEvent.id)).filter(
        AlertEvent.occur_timestamp >= yesterday_start,
        AlertEvent.occur_timestamp < today_start,
    ).scalar() or 0
    # 高危及以上：risk_level 0=严重 1=高危
    today_high = db.query(func.count(AlertEvent.id)).filter(
        AlertEvent.occur_timestamp >= today_start,
        AlertEvent.occur_timestamp < now,
        AlertEvent.risk_level.in_([0, 1]),
    ).scalar() or 0
    # 解析失败数：今日入库指标 fail（含无匹配策略）
    today_fail = db.query(func.coalesce(func.sum(IngestionMetric.fail_count), 0)).filter(
        IngestionMetric.stat_hour >= today_start.strftime("%Y-%m-%dT%H"),
    ).scalar() or 0
    # 接入设备类型数：告警表中出现过的设备类型
    device_types = db.query(AlertEvent.device_type).filter(
        AlertEvent.device_type != "",
    ).distinct().all()

    delta = today_total - yesterday_total if yesterday_total else (today_total if today_total else 0)

    # 近24小时告警趋势（统计卡片 sparkline）：整点小时标签 + 逐小时告警数
    # 一条聚合 SQL 按小时条件求和（不依赖 to_char 等数据库专属函数），避免把逐条时间取回内存
    trend_hours = [(now - timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(24)]
    trend_start = (now - timedelta(hours=23)).replace(minute=0, second=0, microsecond=0)
    hour_sums = [
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            AlertEvent.occur_timestamp >= trend_start + timedelta(hours=i),
                            AlertEvent.occur_timestamp < trend_start + timedelta(hours=i + 1),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )
        for i in range(24)
    ]
    sums = (
        db.query(*hour_sums)
        .filter(AlertEvent.occur_timestamp >= trend_start, AlertEvent.occur_timestamp < now)
        .first()
    )
    by_hour = {hour: int(count or 0) for hour, count in zip(trend_hours, sums or [])}
    trend_24h = [{"hour": h, "total": by_hour.get(h, 0)} for h in reversed(trend_hours)]

    return {
        "today_total": today_total,
        "yesterday_total": yesterday_total,
        "delta": delta,
        "today_high": today_high,
        "today_fail": int(today_fail),
        "device_type_count": len(device_types),
        "device_types": sorted({t[0] for t in device_types}),
        "trend_24h": trend_24h,
    }


@router.get("/field-stats", dependencies=[Depends(require_permission("alert", "view"))])
def alert_field_stats(
    field: str = Query(..., description="统计字段"),
    limit: int = Query(50, ge=1, le=200),
    start_time: str = Query("", description="发生时间起（ISO），默认最近24小时"),
    end_time: str = Query("", description="发生时间止（ISO）"),
    risk_levels: str = Query("", description="风险等级多选，逗号分隔"),
    attack_states: str = Query("", description="攻击状态多选，逗号分隔"),
    deal_statuses: str = Query("", description="处置状态多选，逗号分隔"),
    stages: str = Query("", description="告警阶段多选，逗号分隔"),
    directions: str = Query("", description="访问方向多选，逗号分隔"),
    keyword: str = Query(""),
    parse_status: str = Query(""),
    device_type: str = Query(""),
    field_filters: str = Query("", description="其他列已应用的筛选 JSON"),
    db: Session = Depends(get_db),
) -> dict:
    """列头统计卡片：按当前列表筛选条件统计某字段的取值分布（含条数与去重数）。"""
    if field not in FIELD_STATS_COLUMNS:
        raise HTTPException(status_code=400, detail=f"不支持的统计字段：{field}")
    field_label, col = FIELD_STATS_COLUMNS[field]

    st = _parse_dt(start_time)
    et = _parse_dt(end_time)
    if st is None and et is None:
        st = beijing_now() - timedelta(hours=24)
    filters = _parse_field_filters(field_filters)
    # 统计某列时忽略该列自身的筛选，便于在已筛选结果上继续看全量分布
    filters.pop(field, None)

    query = _build_query(
        db,
        start_time=st, end_time=et,
        risk_levels=_parse_int_list(risk_levels),
        attack_states=_parse_int_list(attack_states),
        deal_statuses=_parse_int_list(deal_statuses),
        stages=_parse_int_list(stages),
        directions=_parse_int_list(directions),
        keyword=keyword.strip(),
        parse_status=parse_status,
        device_type=device_type,
        field_filters=filters,
    )
    total = query.count()

    if col is None:
        # GPT研判结论：派生值，Python 端归一后计数；无分析记录的告警计入“等待GPT研判”
        categories = _gpt_verdict_categories(db, query)
        counter: dict[str, int] = {}
        for category in categories.values():
            counter[category] = counter.get(category, 0) + 1
        # 无分析记录的告警计入“等待GPT研判”（没有则不展示 0 条档位）
        waiting = max(0, total - len(categories))
        if waiting:
            counter[GPT_VERDICT_WAITING] = counter.get(GPT_VERDICT_WAITING, 0) + waiting
        ordered = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
        items = [{"value": value, "label": value, "count": count} for value, count in ordered[:limit]]
        return {
            "field": field,
            "field_label": field_label,
            "total": total,
            "distinct": len(counter),
            "items": items,
            "truncated": len(counter) > len(items),
        }

    if field == "deal_status":
        # 按状态码统计（-1 并入「未处置」），名称由状态码得出，不依赖可能为空的名称列
        code = case((AlertEvent.deal_status == -1, 0), else_=AlertEvent.deal_status)
        rows = query.with_entities(code.label("code"), func.count()).group_by("code").all()
        counter = {
            str(c): n for c, n in rows if c in _DEAL_STATUS_NAMES
        }
        unknown = sum(n for c, n in rows if c not in _DEAL_STATUS_NAMES)
        if unknown:
            counter[""] = unknown
        ordered = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
        items = [
            {"value": value, "label": _DEAL_STATUS_NAMES.get(int(value), "未知") if value else "未知", "count": count}
            for value, count in ordered[:limit]
        ]
        return {
            "field": field,
            "field_label": field_label,
            "total": total,
            "distinct": len(counter),
            "items": items,
            "truncated": len(counter) > len(items),
        }

    distinct = query.with_entities(col).distinct().count()
    rows = (
        query.with_entities(col, func.count())
        .group_by(col)
        .order_by(func.count().desc(), col.asc())
        .limit(limit)
        .all()
    )
    items = []
    for value, count in rows:
        raw = "" if value is None else str(value)
        items.append({"value": raw, "label": raw or "未知", "count": count})
    return {
        "field": field,
        "field_label": field_label,
        "total": total,
        "distinct": distinct,
        "items": items,
        "truncated": distinct > len(items),
    }


@router.get("/{alert_id}", dependencies=[Depends(require_permission("alert", "view"))])
def get_alert(alert_id: int, db: Session = Depends(get_db)) -> dict:
    """告警详情：全部字段 + JSON 字段反序列化。"""
    row = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="告警不存在或已被删除")
    detail = _serialize(row, full=True)
    _attach_ip_context(db, [row], [detail])
    # 关联日志体积大（含完整报文），改为按页签懒加载：/alerts/{id}/related-logs
    detail["related_log_count"] = (
        db.query(func.count(AlertRelatedLog.id)).filter(AlertRelatedLog.alert_id == alert_id).scalar() or 0
    )
    analysis = (
        db.query(AlertAgentAnalysis)
        .filter(AlertAgentAnalysis.alert_id == alert_id)
        .first()
    )
    detail["agent_analysis"] = _serialize_agent_analysis(analysis)
    return detail


def _serialize_related_log(log: AlertRelatedLog) -> dict:
    return {
        "id": log.id,
        "log_id": log.log_id,
        "log_type": log.log_type,
        "fetched_at": log.fetched_at,
        "payload": _load_json(log.payload),
    }


@router.get(
    "/{alert_id}/related-logs",
    dependencies=[Depends(require_permission("alert", "view"))],
)
def list_alert_related_logs(
    alert_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """告警关联日志（含完整报文）分页返回，供详情抽屉「关联日志」页签与 GPT 举证按需加载。"""
    query = db.query(AlertRelatedLog).filter(AlertRelatedLog.alert_id == alert_id)
    total = query.count()
    logs = (
        query.order_by(AlertRelatedLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [_serialize_related_log(log) for log in logs],
    }


@router.get(
    "/{alert_id}/agent-analysis",
    dependencies=[Depends(require_permission("alert", "view"))],
)
def get_alert_agent_analysis(alert_id: int, db: Session = Depends(get_db)) -> dict:
    """查询告警综合分析结果（供前端轮询）。"""
    exists = db.query(AlertEvent.id).filter(AlertEvent.id == alert_id).first()
    if exists is None:
        raise HTTPException(status_code=404, detail="告警不存在或已被删除")
    row = (
        db.query(AlertAgentAnalysis)
        .filter(AlertAgentAnalysis.alert_id == alert_id)
        .first()
    )
    if row is None:
        return {"status": "none", "alert_id": alert_id}
    return _serialize_agent_analysis(row)


@router.post(
    "/{alert_id}/agent-analysis",
    dependencies=[Depends(require_permission("alert", "view"))],
)
def trigger_alert_agent_analysis(alert_id: int, db: Session = Depends(get_db)) -> dict:
    """手动触发/重跑告警综合分析（只读分析，不改变告警状态）。

    投递前先把分析记录置为排队中并清空上一次结论，读取接口即可返回排队状态；
    已在排队中或分析中且未超时的分析不重复投递，直接返回当前状态。
    """
    exists = db.query(AlertEvent.id).filter(AlertEvent.id == alert_id).first()
    if exists is None:
        raise HTTPException(status_code=404, detail="告警不存在或已被删除")
    try:
        from app.tasks.alert_analysis_tasks import analyze_alert_comprehensive, queue_manual_analysis

        status, queued = queue_manual_analysis(db, alert_id)
        if queued:
            # 先投递后提交：投递失败时回滚，分析记录保持原状态
            analyze_alert_comprehensive.delay(alert_id, trigger_source="manual")
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("告警综合分析任务投递失败: alert=%s", alert_id)
        raise HTTPException(status_code=503, detail="分析任务投递失败，请稍后重试") from exc
    return {"status": "queued" if queued else status, "alert_id": alert_id}


@router.post("/export", dependencies=[Depends(require_permission("alert", "export"))])
def export_alerts(
    body: dict,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """按当前筛选条件导出 CSV（UTF-8 BOM，Excel 可直接打开）。"""
    st = _parse_dt(str(body.get("start_time") or ""))
    et = _parse_dt(str(body.get("end_time") or ""))
    if st is None and et is None:
        st = beijing_now() - timedelta(hours=24)
    query = _build_query(
        db,
        start_time=st, end_time=et,
        risk_levels=_body_int_list(body, "risk_levels"),
        attack_states=_body_int_list(body, "attack_states"),
        deal_statuses=_body_int_list(body, "deal_statuses"),
        stages=_body_int_list(body, "stages"),
        directions=_body_int_list(body, "directions"),
        keyword=str(body.get("keyword") or "").strip(),
        parse_status=str(body.get("parse_status") or ""),
        device_type=str(body.get("device_type") or ""),
        field_filters=_parse_field_filters(str(body.get("field_filters") or "")),
    )
    sort = str(body.get("sort") or "occur_timestamp")
    col = SORTABLE_COLUMNS.get(sort, AlertEvent.occur_timestamp)
    order_col = col.desc() if str(body.get("order") or "desc").lower() != "asc" else col.asc()
    total = query.count()
    truncated = total > _EXPORT_MAX_ROWS
    rows = query.order_by(order_col, AlertEvent.id.desc()).limit(_EXPORT_MAX_ROWS).all()

    buf = io.StringIO()
    buf.write("\ufeff")  # BOM
    writer = csv.writer(buf)
    writer.writerow([h for h, _ in _EXPORT_COLUMNS])
    for row in rows:
        cells = []
        for _, field in _EXPORT_COLUMNS:
            val = getattr(row, field, None)
            if isinstance(val, datetime):
                val = val.strftime("%Y-%m-%d %H:%M:%S")
            elif field in _IP_LIST_FIELDS:
                parsed = _dedupe_ip_list(_load_json(val))
                val = ", ".join(str(x) for x in parsed) if isinstance(parsed, list) else (parsed or "")
            elif val is None:
                val = ""
            cells.append(str(val))
        writer.writerow(cells)

    filename = f"告警列表_{beijing_now().strftime('%Y%m%d_%H%M%S')}.csv"
    content = buf.getvalue()
    from urllib.parse import quote
    return StreamingResponse(
        iter([content]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Content-Length": str(len(content.encode("utf-8"))),
            # 实际导出条数与是否截断，供前端提示
            "X-Export-Count": str(len(rows)),
            "X-Export-Total": str(total),
            "X-Export-Truncated": "1" if truncated else "0",
        },
    )


# ============ 处置闭环 ============

# 状态机流转规则：key=当前状态 → value=允许到达的目标状态集合
# 0=未处置/待确认, 70=处置中, 20=已关闭/已完成, 30=已加白, 40=已驳回,
# 50=已忽略, 60=已遏制, 80=误报
_TRANSITIONS: dict[int, set[int]] = {
    0: {0, 10, 70, 20, 30, 40, 50, 60, 80},  # 待确认 → 自身(指派/备注)/生成事件/处置中/各终态
    10: {10, 70, 0, 20, 30, 40, 50, 60, 80}, # 生成事件 → 自身/处置中/退回/各终态
    70: {70, 0, 10, 20, 30, 40, 50, 60, 80}, # 处置中 → 自身(指派/备注)/退回/各终态
    20: {20, 70},                             # 已关闭 → 自身(备注)/重新打开
    30: {30, 70, 0},                          # 已加白 → 自身/重新打开
    40: {40, 70, 0},                          # 已驳回 → 自身/重新打开
    50: {50, 70, 0},                          # 已忽略 → 自身/重新打开
    60: {60, 70, 0},                          # 已遏制 → 自身/重新打开
    80: {80, 70, 0},                          # 误报 → 自身/重新打开
}

_DEAL_STATUS_NAMES: dict[int, str] = {
    0: "未处置", 10: "生成事件", 20: "已完成", 30: "已加白",
    40: "已驳回", 50: "已忽略", 60: "已遏制", 70: "处置中", 80: "误报",
}


class HandleBody(BaseModel):
    """告警处置请求体。"""
    to_status: int = Field(..., description="目标处置状态")
    assignee_id: int | None = Field(None, description="指派处理人 ID（NULL=不变更）")
    comment: str = Field("", description="处置备注")


class BatchHandleBody(BaseModel):
    """批量处置请求体。"""
    alert_ids: list[int] = Field(..., description="告警 ID 列表")
    to_status: int = Field(..., description="目标处置状态")
    assignee_id: int | None = Field(None, description="指派处理人 ID")
    comment: str = Field("", description="处置备注")


def _resolve_assignee_name(db: Session, assignee_id: int | None) -> str:
    """根据 user_id 查询 display_name/username，找不到返回空串。"""
    if not assignee_id:
        return ""
    u = db.query(User).filter(User.id == assignee_id).first()
    if u is None:
        return ""
    return u.display_name or u.username


def _do_handle(
    db: Session,
    alert: AlertEvent,
    body: HandleBody,
    operator_id: int,
    operator_name: str,
) -> AlertHandleLog:
    """执行单条告警处置：校验状态机 → 更新告警 → 写日志 → 返回日志记录。"""
    from_status = 0 if alert.deal_status in (None, -1) else alert.deal_status  # -1 为新入库默认值
    allowed = _TRANSITIONS.get(from_status, set())
    if body.to_status not in allowed:
        raise HTTPException(
            status_code=422,
            detail=f"不允许的状态流转：{_DEAL_STATUS_NAMES.get(from_status, str(from_status))} "
            f"→ {_DEAL_STATUS_NAMES.get(body.to_status, str(body.to_status))}",
        )

    # 确定指派变更
    from_assignee = alert.assignee_name or ""
    to_assignee = from_assignee
    if body.assignee_id is not None:
        to_assignee = _resolve_assignee_name(db, body.assignee_id)

    now = beijing_now()

    # 更新告警主记录
    alert.deal_status = body.to_status
    alert.deal_status_name = _DEAL_STATUS_NAMES.get(body.to_status, str(body.to_status))
    if body.assignee_id is not None:
        alert.assignee_id = body.assignee_id
        alert.assignee_name = to_assignee
    alert.handled_at = now

    # 确定操作类型
    if body.to_status == 70 and from_status in (20, 30, 40, 50, 60, 80):
        action = "reopen"
    elif body.to_status == 20:
        action = "close"
    elif body.assignee_id is not None and from_status == body.to_status:
        action = "assign"
    elif body.to_status != from_status:
        action = "status_change"
    else:
        action = "comment"

    log = AlertHandleLog(
        alert_id=alert.id,
        action=action,
        from_status=from_status,
        to_status=body.to_status,
        from_assignee=from_assignee,
        to_assignee=to_assignee,
        operator_id=operator_id,
        operator_name=operator_name,
        comment=body.comment,
        created_at=now,
    )
    db.add(log)
    db.flush()
    return log


@router.post("/{alert_id}/handle", dependencies=[Depends(require_permission("alert", "handle"))])
def handle_alert(
    alert_id: int,
    body: HandleBody,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
) -> dict:
    """单条告警处置：变更状态 + 指派 + 备注，写处置日志与审计。"""
    alert = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
    if alert is None:
        raise HTTPException(status_code=404, detail="告警不存在或已被删除")

    log = _do_handle(db, alert, body, user.id, user.display_name or user.username)
    db.commit()

    ip = get_client_ip(request)
    log_audit(
        db, user.id, user.username, "handle", "alert", alert_id,
        {"to_status": body.to_status, "assignee_id": body.assignee_id, "comment": body.comment},
        ip,
    )
    db.commit()

    return {
        "id": alert.id,
        "deal_status": alert.deal_status,
        "deal_status_name": alert.deal_status_name,
        "assignee_id": alert.assignee_id,
        "assignee_name": alert.assignee_name,
        "handled_at": alert.handled_at,
        "log_id": log.id,
    }


@router.post("/batch-handle", dependencies=[Depends(require_permission("alert", "handle"))])
def batch_handle_alerts(
    body: BatchHandleBody,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
) -> dict:
    """批量处置告警：对每条告警执行状态变更+指派+备注。"""
    if not body.alert_ids:
        raise HTTPException(status_code=422, detail="alert_ids 不能为空")
    if len(body.alert_ids) > 500:
        raise HTTPException(status_code=422, detail="单次批量最多 500 条")

    handle_body = HandleBody(to_status=body.to_status, assignee_id=body.assignee_id, comment=body.comment)
    alerts = db.query(AlertEvent).filter(AlertEvent.id.in_(body.alert_ids)).all()
    succeeded: list[int] = []
    skipped: list[dict] = []
    for alert in alerts:
        from_status = 0 if alert.deal_status in (None, -1) else alert.deal_status  # -1 为新入库默认值
        allowed = _TRANSITIONS.get(from_status, set())
        if body.to_status not in allowed:
            skipped.append({
                "alert_id": alert.id,
                "reason": f"不允许的状态流转：{_DEAL_STATUS_NAMES.get(from_status, str(from_status))} "
                          f"→ {_DEAL_STATUS_NAMES.get(body.to_status, str(body.to_status))}",
            })
            continue
        _do_handle(db, alert, handle_body, user.id, user.display_name or user.username)
        succeeded.append(alert.id)

    db.commit()

    ip = get_client_ip(request)
    log_audit(
        db, user.id, user.username, "batch_handle", "alert", 0,
        {"count": len(succeeded), "to_status": body.to_status, "assignee_id": body.assignee_id},
        ip,
    )
    db.commit()

    return {"succeeded": succeeded, "skipped": skipped}


@router.get("/{alert_id}/handle-logs", dependencies=[Depends(require_permission("alert", "view"))])
def get_handle_logs(
    alert_id: int,
    db: Session = Depends(get_db),
) -> list[dict]:
    """告警处置时间线：按操作时间降序返回处置日志列表。"""
    logs = (
        db.query(AlertHandleLog)
        .filter(AlertHandleLog.alert_id == alert_id)
        .order_by(AlertHandleLog.created_at.desc())
        .all()
    )
    return [
        {
            "id": log.id,
            "action": log.action,
            "from_status": log.from_status,
            "to_status": log.to_status,
            "from_status_name": _DEAL_STATUS_NAMES.get(log.from_status, str(log.from_status)) if log.from_status is not None else "",
            "to_status_name": _DEAL_STATUS_NAMES.get(log.to_status, str(log.to_status)) if log.to_status is not None else "",
            "from_assignee": log.from_assignee,
            "to_assignee": log.to_assignee,
            "operator_id": log.operator_id,
            "operator_name": log.operator_name,
            "comment": log.comment,
            "created_at": log.created_at,
        }
        for log in logs
    ]
