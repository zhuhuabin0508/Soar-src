"""⑤ Normalizer 阶段：NormalizedEvent → AlertEvent 落库（末端映射）。

- ``to_alert_fields()`` 把 ECS 事件无损映射回 AlertEvent 兼容 dict；
- 复用 SQLAlchemySink.save_alert（uuid 重复 → partial「重复告警，已跳过」，
  成功触发封禁工作流）；
- 告警聚合（XDR 风格）：同规则 + 同聚合键 + 时间窗内的既有告警合并计数、
  不产生新告警记录；规则显式配置 ``alert_aggregation`` 时按其键值合并，
  未配置时走系统默认合并策略（同攻击手法 + 同目标，忽略源 IP / 源端口，
  默认 30 分钟窗口）；合并时把新事件的源 IP 并入既有告警的 src_ip 列表，
  供列表/详情展示「多个源 IP 攻击同一目标」；
- 逐条写接收明细（success/partial/fail）+ 解析量指标；
- 富化结果（norm.enrichments 非空时）并入 extensions["enrichment"] 归档，
  默认无富化则不触碰 extensions（与重构前逐字段一致）。
"""
import json
import logging
from datetime import timedelta

from app.config import settings
from app.core.event_identity import prepare_event_fields
from app.engine.parser_engine import TAXONOMY_RAW_EXT_KEY

from ..registry import stage_registry
from .base_stage import BaseStage, PipelineData

logger = logging.getLogger(__name__)

# 系统默认合并键：同攻击手法（名称/分类/状态/阶段/等级）+ 同目标（目的 IP/端口/
# 协议/方向/账号），刻意忽略 src_ip / src_port，实现「多个源 IP 用同一种攻击手段
# 打同一目标」时合并为一条告警并累积源 IP 列表。
# target_ip 为虚拟键：有目的 IP 时取 dst_ip（网络侧告警），否则取 host_ip
# （终端侧告警的目标主机），避免把源主机 IP 当成目标导致漏合并。
DEFAULT_MERGE_KEYS = (
    "alert_name",
    "threat_class",
    "threat_type",
    "threat_sub_type",
    "attack_state",
    "stage",
    "risk_level",
    "target_ip",
    "dst_port",
    "protocol",
    "direction",
    "account_name",
    "user_name",
    "device_type",
)

# 合并源 IP 列表的安全上限（避免单条告警在极端扫描场景下无限膨胀）
_MERGE_MAX_SRC_IPS = 1000


def _record(sink, raw, result, status, err=None, alert_id=None) -> None:
    """记录单条解析终态明细（带命中信息：模板/规则 + 解析后字段）。"""
    sink.record_parsed(
        raw, status, err, alert_id,
        strategy_id=result.strategy_id,
        strategy_name=result.strategy_name,
        rule_id=result.rule_id,
        log_type=result.log_type,
        parsed_fields=result.fields or None,
    )


def _normalize_key_value(value) -> str:
    """聚合键取值归一：数组/JSON 数组按去重排序拼接，避免顺序差异导致漏合并。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        items = sorted({str(v).strip() for v in value if str(v).strip()})
        return ",".join(items)
    text = str(value).strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return text
        if isinstance(parsed, list):
            items = sorted({str(v).strip() for v in parsed if str(v).strip()})
            return ",".join(items)
    return text


def _aggregation_key(fields: dict, keys: list) -> str:
    """聚合键值串：键字段按序拼接（缺失留空，数组值归一化排序）。

    ``target_ip`` 为虚拟键：优先取目的 IP（网络侧告警），目的 IP 为空时
    回退主机 IP（终端侧告警），避免 host_ip 在 XDR 网络告警中表示源主机
    时把同一攻击目标拆成多条。
    """
    # 分类字段按字典翻译前的编码取值：首条告警入库时分类字典可能尚未补齐
    # （保留数字编码），字典补齐后同类告警被翻译成中文；按编码取值才能保证
    # 字典补齐前后入库的同类告警聚合键一致（编码由 parser_engine 归档）
    raw_codes = _raw_taxonomy_codes(fields)
    values = []
    for key in keys:
        if key in raw_codes:
            value = raw_codes.get(key)
        elif key == "target_ip":
            # 目的 IP 归一化后为空（含字段缺失时的空列表串 "[]"）才回退主机 IP
            value = (
                _normalize_key_value(fields.get("dst_ip"))
                or _normalize_key_value(fields.get("host_ip"))
            )
        else:
            value = fields.get(key)
        values.append(_normalize_key_value(value))
    return "|".join(values)[:255]


def _raw_taxonomy_codes(fields: dict) -> dict:
    """extensions 中归档的分类翻译前取值（{目标字段: 取值}），未归档返回空 dict。"""
    ext_text = fields.get("extensions")
    if not isinstance(ext_text, str) or f'"{TAXONOMY_RAW_EXT_KEY}"' not in ext_text:
        return {}
    try:
        ext = json.loads(ext_text)
    except (ValueError, TypeError):
        return {}
    raw = ext.get(TAXONOMY_RAW_EXT_KEY) if isinstance(ext, dict) else None
    return raw if isinstance(raw, dict) else {}


def _default_aggregation_config() -> dict | None:
    """系统默认合并策略配置（与规则显式配置结构一致；关闭时返回 None）。"""
    if not bool(getattr(settings, "ALERT_AUTO_MERGE_ENABLED", True)):
        return None
    try:
        minutes = max(1, int(getattr(settings, "ALERT_AUTO_MERGE_WINDOW_MINUTES", 30)))
    except (TypeError, ValueError):
        minutes = 30
    return {
        "window": {"value": minutes, "unit": "minute"},
        "keys": list(DEFAULT_MERGE_KEYS),
        "default": True,
    }


def _resolve_aggregation_config(rule_id) -> dict | None:
    """规则显式聚合配置优先；未配置时回退系统默认合并策略。"""
    from .alert_rule_stage import get_alert_aggregation_config

    cfg = get_alert_aggregation_config(rule_id)
    return cfg if cfg else _default_aggregation_config()


def _ip_items(value) -> list[str]:
    """源 IP 字段 → 去重后的字符串列表（兼容数组 / JSON 数组串 / 逗号串）。"""
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif value is None:
        raw_items = []
    else:
        text = str(value).strip()
        if not text:
            raw_items = []
        elif text.startswith("["):
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
            raw_items = parsed if isinstance(parsed, list) else text.split(",")
        else:
            raw_items = text.split(",")
    out: list[str] = []
    for item in raw_items:
        ip = str(item).strip()
        if ip and ip not in out:
            out.append(ip)
    return out


def _merge_src_ips(existing_value, incoming_value) -> str:
    """合并既有源 IP 列表与新事件源 IP：去重保序，单值保持原字符串格式。"""
    merged = _ip_items(existing_value)
    for ip in _ip_items(incoming_value):
        if ip not in merged:
            merged.append(ip)
    if len(merged) > _MERGE_MAX_SRC_IPS:
        merged = merged[:_MERGE_MAX_SRC_IPS]
    if len(merged) <= 1:
        return merged[0] if merged else ""
    return json.dumps(merged, ensure_ascii=False)


def _find_aggregatable(db, AlertEvent, rule_id: int, key: str, window_start) -> object | None:
    """查找可合并的既有告警：同规则 + 同聚合键 + 时间窗内（最新一条）。

    ``with_for_update`` 锁行，避免并发入库时聚合计数与源 IP 列表互相覆盖。
    """
    return (
        db.query(AlertEvent)
        .filter(
            AlertEvent.alert_rule_id == rule_id,
            AlertEvent.aggregation_key == key,
            AlertEvent.created_at >= window_start,
        )
        .order_by(AlertEvent.id.desc())
        .with_for_update()
        .first()
    )


def _replay_outcome(existing, fields: dict) -> str | None:
    """合并命中的既有行若就是本条告警的重复投递/更新，返回 save_alert 对应的处理结论。

    判定与 SQLAlchemySink.save_alert 的幂等语义一致（合并先于落库去重执行，
    须在这里先行识别，否则重放报文会被计为新告警）：
    - None：既有行是另一条告警，正常合并；
    - "duplicate"：同一告警重放 / 同内容重复投递，跳过且不累加聚合计数；
    - "updated"：同一告警内容变化，不合并，交给 save_alert 更新原记录。
    """
    identity = prepare_event_fields(fields)
    uuid_val = str(identity.get("uuid") or "")
    xdr_id = str(identity.get("xdr_alert_id") or "")
    fingerprint = str(identity.get("dedup_fingerprint") or "")
    same_alert = (
        (uuid_val and existing.uuid == uuid_val)
        or (xdr_id and existing.xdr_alert_id == xdr_id)
        or (fingerprint and existing.dedup_fingerprint == fingerprint)
    )
    if not same_alert:
        return None
    if fingerprint and existing.dedup_fingerprint == fingerprint:
        return "duplicate"
    if xdr_id and existing.xdr_alert_id != xdr_id:
        # 同 uuid / 同内容，但既有行带的是另一个 XDR 告警 ID → 与 save_alert 一致判重复
        return "duplicate"
    return "updated"


def _publish_merged_src_ips(alert, src_ips_before: list, status) -> None:
    """合并新增的源 IP 投递封禁工作流触发（合并不产生入库事件，不重复投递综合分析）。"""
    if str(status or "") not in ("success", "partial"):
        return
    added = [ip for ip in _ip_items(alert.src_ip) if ip not in src_ips_before]
    if not added:
        return
    try:
        from app.workflow.trigger import publish_merged_src_ips

        publish_merged_src_ips(
            alert_id=alert.id, alert_uuid=alert.uuid, src_ips=added,
        )
    except Exception:  # noqa: BLE001
        logger.exception("合并告警新增源 IP 的封禁触发事件发布失败（不影响告警入库）")


@stage_registry.register
class NormalizerStage(BaseStage):
    """范式化落库步骤。"""

    name = "normalizer"

    def process(self, data: PipelineData, sink, db) -> None:
        from app.core.timezone import beijing_now
        from app.models.alert_event import AlertEvent
        from app.core.log_receiver_manager.pipeline.alert_rule_stage import (
            _stats_window_seconds,
        )

        engine = data.engine
        raw = data.event.raw
        for result, norm in zip(data.results, data.normalized):
            fields = norm.to_alert_fields()
            # 告警名称兜底：模板规则未提取 alert_name 时，用命中规则名（log_type）/
            # 威胁类型（threat_type）填充，避免告警列表出现空名称
            if not fields.get("alert_name"):
                fields["alert_name"] = (
                    norm.get_field("log_type")
                    or norm.get_field("threat_type")
                    or ""
                )
            # 富化结果并入 extensions（仅在有富化时；默认空富化不动 extensions）
            if norm.enrichments:
                try:
                    ext = json.loads(fields.get("extensions") or "{}")
                    if isinstance(ext, dict):
                        ext["enrichment"] = norm.enrichments
                        fields["extensions"] = json.dumps(ext, ensure_ascii=False)
                except (ValueError, TypeError):
                    pass
            try:
                # ===== 告警聚合：同规则 + 同聚合键 + 时间窗内 → 合并计数，不产生新告警 =====
                # 规则显式配置优先；未配置时走系统默认策略（忽略源 IP / 源端口）
                agg_cfg = _resolve_aggregation_config(fields.get("alert_rule_id"))
                if agg_cfg:
                    key = _aggregation_key(fields, agg_cfg.get("keys") or [])
                    window_start = beijing_now() - timedelta(
                        seconds=_stats_window_seconds(agg_cfg.get("window") or {})
                    )
                    rule_id = fields.get("alert_rule_id")
                    try:
                        rule_id_val = int(rule_id) if rule_id else None
                    except (TypeError, ValueError):
                        rule_id_val = None
                    existing = _find_aggregatable(
                        db, AlertEvent, rule_id_val, key, window_start
                    )
                    if existing is not None:
                        # 合并前先按 save_alert 的幂等语义识别重放/更新报文：
                        # 同一告警重放、同内容重复投递不算新告警（不累加聚合计数）；
                        # 同一告警内容有变化则不合并，交给下方 save_alert 更新原记录
                        replay = _replay_outcome(existing, fields)
                        if replay == "duplicate":
                            db.commit()  # 释放合并查询的行锁
                            _record(sink, raw, result, "partial", err="重复告警，已跳过")
                            engine.sink.record_metrics(
                                data.stat_hour, result.strategy_id, result.strategy_name,
                                result.status, result.parse_ms,
                            )
                            continue
                        if replay == "updated":
                            existing = None
                    if existing is not None:
                        src_ips_before = _ip_items(existing.src_ip)
                        existing.aggregation_count = (existing.aggregation_count or 1) + 1
                        # 累积不同源 IP（列表展示首个 +N，详情展示全部）
                        merged_src = _merge_src_ips(existing.src_ip, fields.get("src_ip"))
                        if merged_src:
                            existing.src_ip = merged_src
                        # 发生时间推进到最新一条（保持窗口语义）
                        if fields.get("occur_timestamp") is not None:
                            existing.occur_timestamp = fields.get("occur_timestamp")
                        if fields.get("last_timestamp") is not None:
                            existing.last_timestamp = fields.get("last_timestamp")
                        db.commit()
                        # 合并不产生入库事件：合并新进来的源 IP 单独投递封禁工作流触发
                        _publish_merged_src_ips(existing, src_ips_before, result.status)
                        _record(
                            sink, raw, result, result.status,
                            err=f"同类告警聚合：合并至告警 #{existing.id}（累计 {existing.aggregation_count} 条）",
                            alert_id=existing.id,
                        )
                        engine.sink.record_metrics(
                            data.stat_hour, result.strategy_id, result.strategy_name,
                            result.status, result.parse_ms,
                        )
                        continue
                    # 窗口内首条（或同一告警的更新报文）：携带聚合键落库后交给 save_alert
                    fields["aggregation_key"] = key
                outcome = engine.sink.save_alert(fields)
                if outcome == "duplicate":
                    _record(sink, raw, result, "partial", err="重复告警，已跳过")
                    engine.sink.record_metrics(
                        data.stat_hour, result.strategy_id, result.strategy_name,
                        result.status, result.parse_ms,
                    )
                    continue
                alert_row = (
                    db.query(AlertEvent.id)
                    .filter(AlertEvent.uuid == fields.get("uuid"))
                    .first()
                )
                if alert_row is None and fields.get("xdr_alert_id"):
                    alert_row = (
                        db.query(AlertEvent.id)
                        .filter(AlertEvent.xdr_alert_id == fields.get("xdr_alert_id"))
                        .order_by(AlertEvent.id.desc())
                        .first()
                    )
                _record(
                    sink, raw, result, result.status,
                    alert_id=alert_row[0] if alert_row else None,
                )
                engine.sink.record_metrics(
                    data.stat_hour, result.strategy_id, result.strategy_name,
                    result.status, result.parse_ms,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("接收日志入库失败: %s", exc)
                _record(sink, raw, result, "fail", err=str(exc))
                engine.sink.record_metrics(
                    data.stat_hour, result.strategy_id, result.strategy_name,
                    "fail", result.parse_ms,
                )
