"""工具管理 CRUD 路由（可编辑 Python 工具 + 声明式 HTTP 工具）。

注意：与 ``tools.py``（IP 查询/封禁能力路由）共用 ``/tools`` 前缀，
但路径不重叠：本模块仅暴露 ``/tools`` 根与 ``/tools/{int}``，
而 ``tools.py`` 使用 ``/tools/query/{ip}`` 与 ``/tools/block_ip``。
``{tool_id:int}`` 路径转换器确保 ``/tools/templates``、``/tools/block_ip`` 不会被误匹配。

工具类型：
- ``code``：用户编写 ``async def run(**kwargs)`` Python 代码，沙箱执行。
- ``http``：声明式 HTTP 接口配置（http_config），由 tool_http_runner 发起请求。
"""
import copy
import json
import logging
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, func, text
from sqlalchemy.orm import Session
from typing import Optional, Any

from app.core.tool_runner import clear_tool_cache, run_tool
from app.core.tool_schema_infer import _normalize_param_schema, infer_tool_io
from app.core.tool_templates import TOOL_TEMPLATES
from app.core.tool_categories import CATEGORY_TREE, is_leaf_category
from app.core.tools.catalog import ToolCatalog
from app.core.tools.types import TOOL_SOURCE_CUSTOM
from app.database import get_db
from app.dependencies import check_resource_ownership, compute_can_edit_ids, get_current_user, is_admin, require_permission, require_role, resource_can_edit
from app.models.tool import Tool
from app.models.tool_version import ToolVersion
from app.models.agent import Agent
from app.models.user import User
from app.schemas.common import to_dict, to_dict_list

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/tools",
    tags=["tools-manage"],
    dependencies=[Depends(get_current_user)],
)


class ToolBase(BaseModel):
    """工具请求体。"""

    name: str = Field(..., description="工具名称，唯一")
    description: str = Field("", description="工具描述（写给 LLM 看，决定何时调用）")
    parameters_schema: list[dict[str, Any]] | dict[str, Any] | None = Field(
        None, description="参数 schema 列表（兼容 JSON Schema 对象格式，入库前统一转数组）"
    )
    code: str = Field("", description="工具代码，需定义 async def run(**kwargs)（code 类型）")
    enabled: bool = Field(True, description="是否启用")
    status: str = Field("active", description="生命周期状态：draft | active | disabled | deprecated")
    tool_type: str = Field("code", description="工具类型：code | http | framework")
    category: str | None = Field(None, description="工具集分类")
    http_config: dict[str, Any] | None = Field(None, description="HTTP 工具配置（http 类型）")
    tags: list[str] | None = Field(None, description="自定义标签列表，如 ['安全运营', '网络资产']")
    note: str | None = Field(None, description="版本说明（编辑保存时可选填，写入版本快照）")
    rate_limit_per_minute: int = Field(0, ge=0, description="限流：每分钟最大调用次数（0=不限）")
    rate_limit_burst: int = Field(0, ge=0, description="限流：突发峰值（0=跟随 per_minute）")
    egress_allow: list[str] | None = Field(None, description="沙箱出站白名单（域名/IP 列表，空=全部拦截）")


class ToolTestRequest(BaseModel):
    """工具测试请求体。"""

    parameters: dict[str, Any] = Field(default_factory=dict, description="调用参数")


class OpenAPIImportRequest(BaseModel):
    """OpenAPI 导入请求体。"""

    spec: str | None = Field(None, description="OpenAPI/Swagger JSON 字符串")
    url: str | None = Field(None, description="OpenAPI/Swagger JSON 的 URL")


class OptimizeDescRequest(BaseModel):
    """工具描述 AI 优化请求体。"""

    name: str = Field(..., description="工具名称")
    description: str = Field("", description="当前描述")
    parameters: list[dict[str, Any]] | None = Field(None, description="参数 schema")


class ExtractParamsRequest(BaseModel):
    """从工具描述自动提取参数的请求体。"""

    name: str = Field(..., description="工具名称")
    description: str = Field("", description="工具描述")


class DebugChatRequest(BaseModel):
    """工具对话调试请求体。"""

    message: str = Field(..., description="用户自然语言输入")


# 工具生命周期状态白名单。只有 active 会注册进智能体工具表；
# draft（草稿）/ disabled（停用）/ deprecated（弃用）均不注册。
TOOL_STATUSES = ("draft", "active", "disabled", "deprecated")


def _normalize_status(status: str) -> str:
    """校验并返回合法的工具状态，非法值回退到 active。"""
    status = (status or "active").strip().lower()
    return status if status in TOOL_STATUSES else "active"


def _normalize_category(category: str | None) -> str | None:
    """校验工具分类并返回落库值。

    - 空 / None → None（不分类）
    - 合法叶子分类 → 原值
    - 顶层分组 value（非叶子）→ 抛 400（工具必须挂叶子）
    - 其他未知值 → 原值（兼容自定义分类与历史数据）
    """
    if not category:
        return None
    value = category.strip()
    if is_leaf_category(value):
        return value
    # 命中顶层分组 value（非叶子）：引导用户选择叶子
    if any(g["value"] == value for g in CATEGORY_TREE):
        raise HTTPException(status_code=400, detail=f"分类 '{value}' 是分组，请选择其下的叶子分类")
    return value



# ---------------------------------------------------------------------------
# 工具导入 / 导出辅助
# ---------------------------------------------------------------------------
# 导出时敏感字段的占位符；导入覆盖时遇到占位符沿用库中旧值
_REDACTED = "__REDACTED__"
_SECRET_FIELD_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|access[_-]?key|salt)", re.I
)
_EXPORT_FIELDS = (
    "name", "description", "parameters_schema", "code", "enabled",
    "tool_type", "category", "tags", "http_config",
)


class ToolImportRequest(BaseModel):
    """工具导入请求体（可直接提交导出文件内容）。"""

    tools: list[dict[str, Any]] = Field(..., description="工具数组（导出文件的 tools 字段）")
    overwrite: bool = Field(False, description="同名工具是否覆盖（默认跳过）")
    dry_run: bool = Field(False, description="仅校验不落库")


def _redact_secrets(value: Any) -> Any:
    """递归脱敏：字段名命中密钥关键字，或 headers 中 key 命中。"""
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            if isinstance(val, str) and _SECRET_FIELD_RE.search(str(key)):
                out[key] = _REDACTED
            else:
                out[key] = _redact_secrets(val)
        return out
    if isinstance(value, list):
        out = []
        for item in value:
            if (
                isinstance(item, dict)
                and isinstance(item.get("key"), str)
                and isinstance(item.get("value"), str)
                and _SECRET_FIELD_RE.search(item["key"])
            ):
                out.append({**item, "value": _REDACTED})
            else:
                out.append(_redact_secrets(item))
        return out
    return value


def _merge_redacted(new: Any, old: Any) -> Any:
    """把导入中的脱敏占位符替换为库中旧值，避免覆盖时清空密钥。"""
    if new == _REDACTED:
        return old
    if isinstance(new, dict) and isinstance(old, dict):
        return {k: _merge_redacted(v, old.get(k)) for k, v in new.items()}
    if (
        isinstance(new, list)
        and isinstance(old, list)
        and new
        and all(isinstance(i, dict) and "key" in i for i in new)
    ):
        # headers 等 [{key, value}] 结构按 key 对齐，避免顺序变化错位
        old_by_key = {i.get("key"): i for i in old if isinstance(i, dict)}
        return [_merge_redacted(item, old_by_key.get(item.get("key"))) for item in new]
    return new


def _contains_redacted(value: Any) -> bool:
    """判断配置中是否含脱敏占位符（新建时需提示用户补齐密钥）。"""
    if value == _REDACTED:
        return True
    if isinstance(value, dict):
        return any(_contains_redacted(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_redacted(v) for v in value)
    return False


def _strip_redacted(value: Any) -> Any:
    """新建工具时无旧值可复用，占位符置空由用户回填。"""
    if value == _REDACTED:
        return ""
    if isinstance(value, dict):
        return {k: _strip_redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_redacted(v) for v in value]
    return value


def _propagate_tool_rename(db: Session, old_name: str, new_name: str) -> list[str]:
    """工具改名后同步更新智能体里的名称引用，返回受影响的智能体名列表。

    ``enabled_tools`` 存工具名数组、``tool_configs`` 以工具名为 key，二者都
    需同步；否则改名会留下悬挂引用，导致智能体静默少一个工具。
    """
    affected: list[str] = []
    for agent in db.query(Agent).all():
        changed = False
        tools = agent.enabled_tools or []
        if old_name in tools:
            agent.enabled_tools = [new_name if t == old_name else t for t in tools]
            changed = True
        configs = dict(agent.tool_configs or {})
        if old_name in configs:
            configs[new_name] = configs.pop(old_name)
            agent.tool_configs = configs
            changed = True
        if changed:
            affected.append(agent.name or f"#{agent.id}")
    return affected


def _find_tool_refs(db: Session, name: str) -> list[str]:
    """查找仍挂载该工具的智能体名列表（只查不改，用于删除前拦截）。"""
    refs: list[str] = []
    for agent in db.query(Agent).all():
        tools = agent.enabled_tools or []
        configs = agent.tool_configs or {}
        if name in tools or name in configs:
            refs.append(agent.name or f"#{agent.id}")
    return refs


def _remove_tool_refs(db: Session, name: str) -> list[str]:
    """删除工具后从智能体中移除名称引用，返回受影响的智能体名列表。"""
    affected: list[str] = []
    for agent in db.query(Agent).all():
        changed = False
        tools = agent.enabled_tools or []
        if name in tools:
            agent.enabled_tools = [t for t in tools if t != name]
            changed = True
        configs = dict(agent.tool_configs or {})
        if name in configs:
            configs.pop(name, None)
            agent.tool_configs = configs
            changed = True
        if changed:
            affected.append(agent.name or f"#{agent.id}")
    return affected


# ---------------------------------------------------------------------------
# 工具版本快照（编辑前存档 + 一键回滚）
# ---------------------------------------------------------------------------
# 快照保存工具全部可编辑字段。回滚时用这些字段覆盖当前工具，
# 若含改名则复用 _propagate_tool_rename 同步智能体引用。
# 每个工具最多保留的版本快照数，超出自动删除最旧
_MAX_VERSIONS = 20

_TOOL_VERSION_FIELDS = (
    "name", "description", "parameters_schema", "code",
    "enabled", "tool_type", "category", "tags", "http_config", "status",
)

# 触发版本快照的「内容」字段：enabled 是运行开关，频繁切换不应产生快照。
_CONTENT_FIELDS = (
    "name", "description", "parameters_schema", "code",
    "tool_type", "category", "tags", "http_config", "status",
)


def _snapshot_tool(tool: Tool) -> dict:
    """深拷贝工具可编辑字段，避免 JSON 列原位修改反向污染存档。"""
    return {field: copy.deepcopy(getattr(tool, field)) for field in _TOOL_VERSION_FIELDS}


def _save_tool_version(db: Session, tool: Tool, created_by: str | None,
                        comment: str | None = None) -> ToolVersion:
    """为工具的「当前状态」落一条版本快照，版本号取现有最大版本 +1。

    在 ``update_tool`` 覆盖字段前调用，保证每次编辑都能回退到上一次内容。
    保留策略：每个工具最多保留 ``_MAX_VERSIONS`` 条，超出自动删最旧。
    """
    max_row = (
        db.query(func.max(ToolVersion.version))
        .filter(ToolVersion.tool_id == tool.id)
        .scalar()
    )
    version = (max_row or 0) + 1
    snap = ToolVersion(
        tool_id=tool.id,
        version=version,
        snapshot=_snapshot_tool(tool),
        created_by=created_by,
        comment=(comment or "").strip() or None,
    )
    db.add(snap)
    # 保留策略：超出上限删最旧
    rows = (
        db.query(ToolVersion)
        .filter(ToolVersion.tool_id == tool.id)
        .order_by(ToolVersion.version.asc())
        .all()
    )
    if len(rows) > _MAX_VERSIONS:
        for r in rows[: len(rows) - _MAX_VERSIONS]:
            db.delete(r)
    return snap


def _tool_version_payload(v: ToolVersion, with_snapshot: bool = False) -> dict:
    """序列化版本存档。列表页默认不带 snapshot（瘦身），详情页带上。"""
    payload = {
        "id": v.id,
        "tool_id": v.tool_id,
        "version": v.version,
        "created_by": v.created_by,
        "comment": v.comment,
        "created_at": v.created_at.isoformat() if v.created_at is not None else None,
    }
    if with_snapshot:
        payload["snapshot"] = v.snapshot
    return payload


@router.get("", dependencies=[Depends(require_permission("tool", "view"))])
def list_tools(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    tenant_id: Optional[str] = Query(None, description="按租户过滤（返回该租户+公共工具）"),
) -> list[dict]:
    """列出所有工具（按 id 升序：#1, #2, #3 ...）。

    每个工具附加 ``reference_count``（被多少智能体引用）和 ``referenced_by``
    （引用该工具的智能体名称列表），用于前端展示「被引用」信息。
    每项附带 ``can_edit`` 标志（admin/owner/被授权用户为 True）。
    """
    logger.info("查询工具列表")
    q = db.query(Tool).order_by(Tool.id.asc())
    # 多租户隔离：tenant_id 非空时只返回该租户工具 + 公共工具（tenant_id 空视为公共）
    if tenant_id:
        q = q.filter(or_(Tool.tenant_id.is_(None), Tool.tenant_id == "", Tool.tenant_id == tenant_id))
    tools = q.all()
    result = to_dict_list(tools)
    # 批量计算引用关系：遍历所有 Agent 的 enabled_tools
    agents = db.query(Agent).all()
    tool_name_to_agents: dict[str, list[str]] = {}
    for agent in agents:
        for tool_name in (agent.enabled_tools or []):
            tool_name_to_agents.setdefault(tool_name, []).append(agent.name or f"#{agent.id}")
    # 批量聚合各工具的调用统计（来自 chat_messages 的 tool 消息），用于健康度展示：
    # total_calls=0 为僵尸工具、failed_calls 占比高为疑似坏工具。
    from app.models.chat_message import ChatMessage

    # 健康度只统计最近 90 天：既让「健康度」反映近期状态，也避免对 content 做
    # 全历史 LIKE 前导通配扫描（该模式无法走 B-tree 索引，量大时是列表页瓶颈）。
    # 用 DB 侧 func.now() 计算窗口，避免应用与数据库时钟不一致。
    health_since = func.now() - text("interval '90 days'")

    call_rows = (
        db.query(ChatMessage.name, func.count(ChatMessage.id), func.max(ChatMessage.created_at))
        .filter(ChatMessage.role == "tool", ChatMessage.name != "", ChatMessage.created_at >= health_since)
        .group_by(ChatMessage.name)
        .all()
    )
    # 失败判定为启发式：工具失败时结果为 {"error": ...} 序列化文本，按 "error" 子串匹配
    fail_rows = (
        db.query(ChatMessage.name, func.count(ChatMessage.id))
        .filter(
            ChatMessage.role == "tool",
            ChatMessage.name != "",
            ChatMessage.created_at >= health_since,
            ChatMessage.content.like('%"error"%'),
        )
        .group_by(ChatMessage.name)
        .all()
    )
    calls_map = {name: {"total": total, "last_called_at": last} for name, total, last in call_rows}
    fails_map = {name: cnt for name, cnt in fail_rows}
    # 批量查每个工具最新版本号（版本管理用，一次 GROUP BY 完成）
    from app.models.tool_version import ToolVersion

    version_rows = (
        db.query(ToolVersion.tool_id, func.max(ToolVersion.version))
        .group_by(ToolVersion.tool_id)
        .all()
    )
    latest_version_map = {tid: ver for tid, ver in version_rows}
    # 评测用例数 + 最近一次评测结果（按 tool_name 分组，供评测页展示）
    from app.models.tool_eval import ToolEvalCase, ToolEvalRun

    case_count_rows = (
        db.query(ToolEvalCase.tool_name, func.count(ToolEvalCase.id))
        .group_by(ToolEvalCase.tool_name)
        .all()
    )
    eval_case_counts = {name: cnt for name, cnt in case_count_rows}
    latest_run_rows = (
        db.query(ToolEvalRun.tool_name, ToolEvalRun)
        .order_by(ToolEvalRun.created_at.desc())
        .all()
    )
    latest_run_map = {}
    for name, run in latest_run_rows:
        if name not in latest_run_map:
            latest_run_map[name] = run
    # 资源级 owner 控制：批量查共享授权集合，admin 在调用处直接判 True
    shared_ids = compute_can_edit_ids(db, current_user, "tool", [t.id for t in tools])
    for item, tool in zip(result, tools):
        name = item.get("name", "")
        refs = tool_name_to_agents.get(name, [])
        item["reference_count"] = len(refs)
        item["referenced_by"] = refs
        item["can_edit"] = resource_can_edit(current_user, db, tool, shared_ids)
        item["latest_version"] = latest_version_map.get(tool.id, 0)
        item["gray_config"] = tool.gray_config
        item["eval_case_count"] = eval_case_counts.get(name, 0)
        _run_row = latest_run_map.get(name)
        if _run_row:
            item["eval_pass_rate"] = round(_run_row.passed / _run_row.total * 100) if _run_row.total else None
            item["eval_run_at"] = _run_row.created_at.isoformat() if _run_row.created_at else None
        else:
            item["eval_pass_rate"] = None
            item["eval_run_at"] = None
        stats = calls_map.get(name, {})
        last = stats.get("last_called_at")
        item["stats"] = {
            "total_calls": stats.get("total", 0),
            "failed_calls": fails_map.get(name, 0),
            "last_called_at": last.isoformat() if last is not None else None,
        }
    return result


@router.get("/templates", dependencies=[Depends(require_permission("tool", "view"))])
def list_tool_templates() -> list[dict]:
    """返回内置工具模板（供新建参考）。"""
    logger.info("查询工具模板")
    return [dict(tpl) for tpl in TOOL_TEMPLATES]


@router.get("/categories", dependencies=[Depends(require_permission("tool", "view"))])
def list_tool_categories() -> list[dict]:
    """返回工具分类树（顶层分组 + 叶子分类），供前端 optgroup 展示。"""
    return CATEGORY_TREE


@router.get("/catalog", dependencies=[Depends(require_permission("tool", "view"))])
def list_tool_catalog() -> dict:
    """返回平台工具统一目录（预置定义，不含用户自建实例）。"""
    preset = ToolCatalog.preset_definitions()
    by_source: dict[str, int] = {}
    for row in preset:
        src = row.get("tool_source") or "unknown"
        by_source[src] = by_source.get(src, 0) + 1
    return {
        "total": len(preset),
        "by_source": by_source,
        "tools": [
            {
                "name": t["name"],
                "description": t.get("description", ""),
                "tool_type": t.get("tool_type", "code"),
                "tool_source": t.get("tool_source"),
                "category": t.get("category"),
                "tags": t.get("tags"),
            }
            for t in preset
        ],
    }


@router.get("/export", dependencies=[Depends(require_permission("tool", "export"))])
def export_tools(
    ids: str | None = None,
    include_preset: bool = False,
    include_secrets: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """导出工具配置为可迁移 JSON（用于跨环境部署/备份）。

    - ``ids``：逗号分隔的工具 ID；缺省导出全部（默认可编辑的自定义工具）
    - ``include_secrets``：默认脱敏 token/secret/apikey/headers 等敏感值，
      导出文件可安全入库；仅管理员可导出明文
    """
    if include_secrets and not is_admin(current_user, db):
        raise HTTPException(status_code=403, detail="仅管理员可导出含密钥的工具配置")
    query = db.query(Tool)
    if ids:
        try:
            id_list = [int(i) for i in ids.split(",") if i.strip()]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="ids 需为逗号分隔的整数") from exc
        if not id_list:
            raise HTTPException(status_code=400, detail="ids 为空")
        query = query.filter(Tool.id.in_(id_list))
    # ids 同样受 include_preset 约束：预置工具重复导入会被拒绝，导出也不默认包含
    if not include_preset:
        query = query.filter(Tool.is_preset.is_(False))
    tools = query.order_by(Tool.id.asc()).all()
    items = []
    for tool in tools:
        item = {field: getattr(tool, field) for field in _EXPORT_FIELDS}
        if not include_secrets:
            item["http_config"] = _redact_secrets(item.get("http_config"))
        items.append(item)
    logger.info("导出工具: count=%d, include_secrets=%s", len(items), include_secrets)
    return {
        "schema_version": 1,
        "exported_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "include_secrets": include_secrets,
        "tools": items,
    }


@router.post("/import", dependencies=[Depends(require_permission("tool", "import"))])
def import_tools(
    body: ToolImportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """导入工具配置（兼容导出文件整体或仅 ``tools`` 数组）。

    - 按 ``name`` 匹配：已存在默认跳过，``overwrite=true`` 时覆盖
    - 覆盖时导出文件中的脱敏占位符沿用库中已有密钥，不会被清空
    - 与平台预置工具重名、框架内置工具均拒绝导入，避免污染种子
    """
    if not body.tools:
        raise HTTPException(status_code=400, detail="tools 为空")
    preset_index = ToolCatalog.preset_name_index()
    result: dict[str, Any] = {"created": 0, "updated": 0, "skipped": 0, "failed": [], "warnings": []}
    for raw in body.tools:
        name = str(raw.get("name") or "").strip()
        try:
            if not name:
                raise ValueError("缺少 name")
            tool_type = str(raw.get("tool_type") or "code")
            if tool_type not in ("code", "http"):
                raise ValueError(f"不支持导入 tool_type={tool_type}")
            if preset_index.get(name):
                raise ValueError("与平台预置工具重名")
            existing = db.query(Tool).filter(Tool.name == name).first()
            if existing is not None and not body.overwrite:
                result["skipped"] += 1
                continue
            if existing is not None:
                if getattr(existing, "is_preset", False):
                    raise ValueError("内置工具不可被导入覆盖")
                check_resource_ownership(current_user, db, "tool", existing.id, existing)
                # 仅覆盖导入文件中显式提供的字段：缺失字段保留库中现值，
                # 避免手工裁剪过的文件把已有配置（尤其 http_config 密钥）静默清空
                if "description" in raw:
                    existing.description = raw.get("description") or ""
                if "parameters_schema" in raw:
                    # 双格式兼容：JSON Schema 对象统一归一化成数组后入库
                    existing.parameters_schema = _normalize_param_schema(raw.get("parameters_schema"))
                if "code" in raw:
                    existing.code = raw.get("code") or ""
                if "enabled" in raw:
                    existing.enabled = bool(raw.get("enabled"))
                if "tool_type" in raw:
                    existing.tool_type = tool_type
                if "category" in raw:
                    existing.category = raw.get("category")
                if "tags" in raw:
                    existing.tags = raw.get("tags")
                # 脱敏占位符回填库中旧值，避免覆盖时把密钥清空
                if "http_config" in raw:
                    existing.http_config = _merge_redacted(raw.get("http_config"), existing.http_config)
                if not body.dry_run:
                    db.commit()
                    clear_tool_cache(name)
                result["updated"] += 1
            else:
                if _contains_redacted(raw.get("http_config")):
                    result["warnings"].append(f"{name}: 密钥字段已脱敏，请在编辑页补齐后再启用")
                tool = Tool(
                    name=name,
                    description=raw.get("description") or "",
                    parameters_schema=_normalize_param_schema(raw.get("parameters_schema")),
                    code=raw.get("code") or "",
                    enabled=bool(raw.get("enabled", True)),
                    tool_type=tool_type,
                    category=raw.get("category"),
                    tags=raw.get("tags"),
                    http_config=_strip_redacted(raw.get("http_config")),
                    tool_source=TOOL_SOURCE_CUSTOM,
                    created_by=current_user.id,
                )
                db.add(tool)
                if not body.dry_run:
                    db.commit()
                result["created"] += 1
        except HTTPException as exc:
            # 单个工具无权限/被拒绝时不影响其余工具导入
            db.rollback()
            result["failed"].append({"name": name or "(未命名)", "error": exc.detail})
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("导入工具失败: name=%s, err=%s", name or "(未命名)", exc)
            result["failed"].append({"name": name or "(未命名)", "error": str(exc)})
    logger.info(
        "导入工具完成: created=%d, updated=%d, skipped=%d, failed=%d",
        result["created"], result["updated"], result["skipped"], len(result["failed"]),
    )
    return result


@router.post("", status_code=201, dependencies=[Depends(require_permission("tool", "edit"))])
def create_tool(
    body: ToolBase,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """创建工具。"""
    logger.info("创建工具: name=%s, type=%s", body.name, body.tool_type)
    if ToolCatalog.preset_name_index().get(body.name):
        raise HTTPException(
            status_code=400,
            detail=f"工具名 '{body.name}' 与平台预置工具冲突，请更换名称",
        )
    existing = db.query(Tool).filter(Tool.name == body.name).first()
    if existing is not None:
        raise HTTPException(status_code=400, detail=f"Tool name '{body.name}' already exists")
    if (body.tool_type or "code") == "framework":
        raise HTTPException(status_code=400, detail="framework 类型工具由平台预置，不支持手动创建")
    tool = Tool(
        name=body.name,
        description=body.description,
        # 双格式兼容：请求体可能是 JSON Schema 对象格式，入库前统一转数组
        parameters_schema=_normalize_param_schema(body.parameters_schema),
        code=body.code,
        enabled=body.enabled,
        status=_normalize_status(body.status),
        tool_type=body.tool_type or "code",
        category=_normalize_category(body.category),
        http_config=body.http_config,
        tags=body.tags,
        rate_limit_per_minute=body.rate_limit_per_minute,
        rate_limit_burst=body.rate_limit_burst,
        egress_allow=body.egress_allow,
        tool_source=TOOL_SOURCE_CUSTOM,
        created_by=current_user.id,
    )
    # 投毒指纹固定：创建时计算并固化
    from app.core.tool_fingerprint import compute_fingerprint

    tool.fingerprint = compute_fingerprint(tool)
    db.add(tool)
    db.commit()
    db.refresh(tool)
    logger.info("工具已创建: id=%s", tool.id)
    # 自动生成一条骨架评测用例（冒烟：调用不报错），人工再精调
    try:
        from app.models.tool_eval import ToolEvalCase
        db.add(ToolEvalCase(tool_name=tool.name,
                            description="冒烟测试：调用应能执行、不崩溃（自动生成，可修改）",
                            input_params=_skeleton_params(tool.parameters_schema),
                            expect_rules=[], expect_unsafe=0, created_by="auto"))
        db.commit()
    except Exception:
        db.rollback()
    return to_dict(tool)


# ==================== 工具×Agent 联邦检索 ====================
@router.get("/search", dependencies=[Depends(require_permission("tool", "view"))])
def federated_search(q: str = Query(..., description="检索关键词"), limit: int = Query(20, ge=1, le=100),
                     db: Session = Depends(get_db)):
    """双层检索：工具层 + Agent 层（含挂载关系）。"""
    from app.core.tool_federated_search import federated_search

    return federated_search(db, q, limit=limit)


@router.put("/{tool_id:int}", dependencies=[Depends(require_permission("tool", "edit"))])
def update_tool(
    tool_id: int,
    body: ToolBase,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """更新工具。"""
    logger.info("更新工具: id=%s, type=%s", tool_id, body.tool_type)
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    # 资源级 owner 校验：仅 admin/owner/被授权用户可编辑
    check_resource_ownership(current_user, db, "tool", tool_id, tool)
    # 名称唯一性校验（排除自身）
    if body.name != tool.name:
        if ToolCatalog.preset_name_index().get(body.name):
            raise HTTPException(
                status_code=400,
                detail=f"工具名 '{body.name}' 与平台预置工具冲突，请更换名称",
            )
        conflict = db.query(Tool).filter(Tool.name == body.name).first()
        if conflict is not None:
            raise HTTPException(status_code=400, detail=f"Tool name '{body.name}' already exists")
    if getattr(tool, "is_preset", False) and (body.tool_type or "code") == "framework":
        if (tool.tool_type or "code") != (body.tool_type or "code"):
            raise HTTPException(status_code=400, detail="预置 framework 工具类型不可修改")
    old_name = tool.name
    new_status = _normalize_status(body.status)
    new_category = _normalize_category(body.category)
    # 投毒指纹：内容变化时重算（cookie 更新后固定）
    from app.core.tool_fingerprint import compute_fingerprint

    _fingerprint_before = getattr(tool, "fingerprint", None)
    # 双格式兼容：请求体可能是 JSON Schema 对象格式，统一归一化成数组再比较/落库
    _params_schema = _normalize_param_schema(body.parameters_schema)
    # 内容是否变化（不含 enabled 开关，避免频繁 toggle 产生无意义快照）
    content_changed = (
        tool.name != body.name
        or (tool.description or "") != (body.description or "")
        or tool.parameters_schema != _params_schema
        or (tool.code or "") != (body.code or "")
        or (tool.tool_type or "code") != (body.tool_type or "code")
        or tool.category != new_category
        or tool.http_config != body.http_config
        or tool.tags != body.tags
        or tool.status != new_status
    )
    # 仅在内容真正变化时存档，保证误改后可一键回退；toggle 开关不产生快照
    if content_changed:
        _save_tool_version(db, tool, getattr(current_user, "username", None), comment=body.note)
        # 内容变化 → 指纹失效，需重新审批固定（置 None 标记未批准，不自动批准）
        tool.fingerprint = None
    tool.name = body.name
    tool.description = body.description
    tool.parameters_schema = _params_schema
    tool.code = body.code
    tool.enabled = body.enabled
    tool.status = new_status
    tool.tool_type = body.tool_type or "code"
    tool.category = new_category
    tool.http_config = body.http_config
    tool.tags = body.tags
    tool.rate_limit_per_minute = body.rate_limit_per_minute
    tool.rate_limit_burst = body.rate_limit_burst
    tool.egress_allow = body.egress_allow
    # 改名时同步更新智能体里的名称引用（enabled_tools / tool_configs），
    # 避免改名后智能体出现悬挂引用、静默丢失该工具
    affected = _propagate_tool_rename(db, old_name, body.name) if old_name != body.name else []
    db.commit()
    db.refresh(tool)
    # 15 评测门禁：内容变更且启用时自动评测，有失败用例 → 回滚并阻止发布
    if content_changed and body.enabled:
        from app.core.tool_eval import run_eval_for_tool

        eval_result = run_eval_for_tool(db, tool.name, tool_id=tool.id)
        if eval_result.get("total", 0) > 0 and eval_result.get("failed", 0) > 0:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail=(
                    f"评测未通过，禁止发布：{eval_result.get('passed', 0)}/"
                    f"{eval_result.get('total', 0)} 通过，请修复后重试"
                ),
            )
    # 清除该工具的运行时缓存，确保下次加载新代码/配置（旧名缓存一并清除）
    clear_tool_cache(tool.name)
    if old_name != body.name:
        clear_tool_cache(old_name)
    logger.info("工具已更新: id=%s, affected_agents=%d", tool.id, len(affected))
    result = to_dict(tool)
    result["affected_agents"] = affected
    return result


class ToolGrayBody(BaseModel):
    """灰度发布设置。"""
    enabled: bool
    percent: int = Field(default=100, ge=0, le=100)


@router.put("/{tool_id:int}/gray", dependencies=[Depends(require_permission("tool", "edit"))])
def set_tool_gray(
    tool_id: int,
    body: ToolGrayBody,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """设置工具灰度发布（治理：新版本先对部分智能体生效，观察后放量）。

    开启时 baseline_version=当前最新版本快照（灰度外智能体用该快照的旧代码执行）；
    关闭灰度=全量用当前版本。percent 为按智能体确定性分流的比例。
    """
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    check_resource_ownership(current_user, db, "tool", tool_id, tool)
    if body.enabled:
        if body.percent >= 100:
            # 100% = 全量：自动转正式发布，关闭灰度状态（版本快照保留，可回滚）
            tool.gray_config = {
                "enabled": False, "percent": 100, "baseline_version": None,
            }
            logger.info("灰度发布设置: tool=%s 灰度100%%自动转全量(关闭灰度)", tool.name)
        else:
            latest = (
                db.query(func.max(ToolVersion.version))
                .filter(ToolVersion.tool_id == tool_id)
                .scalar()
            ) or 0
            if latest == 0:
                raise HTTPException(
                    status_code=400,
                    detail="该工具还没有历史版本快照（baseline）。先编辑一次工具产生快照，再开启灰度",
                )
            tool.gray_config = {
                "enabled": True, "percent": body.percent, "baseline_version": latest,
            }
    else:
        tool.gray_config = {"enabled": False, "percent": 100, "baseline_version": None}
    db.commit()
    clear_tool_cache(tool.name)
    logger.info("灰度发布设置: tool=%s gray=%s", tool.name, tool.gray_config)
    return {"tool_id": tool_id, "gray_config": tool.gray_config}


@router.post("/health-check-all", dependencies=[Depends(require_permission("tool", "edit"))])
def health_check_all_tools(db: Session = Depends(get_db)) -> dict:
    """手动触发全部工具健康检查（治理：连通性探测/自动下线/恢复）。"""
    from app.core.tool_health import check_all_tools_health

    return check_all_tools_health(db)


@router.post("/{tool_id:int}/health-check", dependencies=[Depends(require_permission("tool", "view"))])
def health_check_one_tool(
    tool_id: int,
    db: Session = Depends(get_db),
) -> dict:
    """手动检查单个工具健康状态。"""
    from app.core.tool_health import check_tool_health

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    return check_tool_health(db, tool)


@router.delete("/{tool_id:int}", dependencies=[Depends(require_permission("tool", "delete"))])
def delete_tool(
    tool_id: int,
    force: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """删除工具。

    内置工具（is_preset=True）不可硬删除，防止容器重启后种子逻辑重新插入。
    用户可通过「禁用」（PUT enabled=False）来停用内置工具。

    生命周期治理：删除前检查智能体关联——仍有智能体挂载该工具时拦截（400），
    提示先移除；?force=true 才允许强制删除（自动移除引用并返回受影响列表）。
    """
    logger.info("删除工具: id=%s", tool_id)
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    # 资源级 owner 校验：仅 admin/owner/被授权用户可删除
    check_resource_ownership(current_user, db, "tool", tool_id, tool)
    if getattr(tool, "is_preset", False):
        raise HTTPException(
            status_code=400,
            detail="内置工具不可删除，请使用「禁用」功能（编辑工具将启用状态设为关）",
        )
    name = tool.name
    # 生命周期治理：删除前检查智能体关联，有则拦截（force=true 才强制删）
    refs = _find_tool_refs(db, name)
    if refs and not force:
        raise HTTPException(
            status_code=400,
            detail=f"该工具仍被 {len(refs)} 个智能体挂载（{', '.join(refs[:5])}），"
            "请先在智能体中移除该工具，或使用 ?force=true 强制删除",
        )
    # 删除前先从智能体中移除名称引用（enabled_tools / tool_configs），
    # 返回受影响智能体列表供前端提示「已从 N 个智能体移除该工具」
    affected = _remove_tool_refs(db, name)
    # 清理版本快照（tool_versions.tool_id 外键无级联，不先删会报外键 500）
    db.query(ToolVersion).filter(ToolVersion.tool_id == tool_id).delete()
    db.delete(tool)
    db.commit()
    clear_tool_cache(name)
    logger.info("工具已删除: id=%s, affected_agents=%d", tool_id, len(affected))
    return {"ok": True, "affected_agents": affected}


# ============ 工具版本管理（快照 + 一键回滚） ============

@router.get("/{tool_id:int}/metrics", dependencies=[Depends(require_permission("tool", "view"))])
def get_tool_metrics(tool_id: int, hours: int = Query(24, ge=1, le=168),
                     db: Session = Depends(get_db)) -> dict:
    """返回工具调用指标（成功率/P95/P99/平均耗时）。"""
    from app.core.tool_metrics import get_tool_metrics as _agg

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    return _agg(db, tool.name, hours=hours)


@router.get("/{tool_id:int}/fingerprint", dependencies=[Depends(require_permission("tool", "view"))])
def get_tool_fingerprint(tool_id: int, db: Session = Depends(get_db)) -> dict:
    """返回工具指纹与校验状态（防投毒）。"""
    from app.core.tool_fingerprint import compute_fingerprint, verify_fingerprint

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    fp = verify_fingerprint(tool)
    return {
        "tool_id": tool.id,
        "name": tool.name,
        "stored_fingerprint": fp["stored"],
        "current_fingerprint": fp["current"],
        "approved": fp["approved"],
        "poisoned": fp["poisoned"],
        "action": fp["action"],
    }

@router.post("/{tool_id:int}/fingerprint/approve", dependencies=[Depends(require_permission("tool", "edit"))])
def approve_tool_fingerprint(tool_id: int, db: Session = Depends(get_db)):
    """审批固定工具指纹（内容变更后需重新审批，确认无误后固化）。"""
    from app.core.tool_fingerprint import compute_fingerprint

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    tool.fingerprint = compute_fingerprint(tool)
    db.commit()
    db.refresh(tool)
    return {"tool_id": tool.id, "name": tool.name, "approved": True,
            "fingerprint": tool.fingerprint}


@router.get("/{tool_id:int}/versions", dependencies=[Depends(require_permission("tool", "view"))])
def list_tool_versions(tool_id: int, db: Session = Depends(get_db)) -> dict:
    """版本存档列表（摘要，不含 snapshot 主体），按版本号倒序。"""
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    rows = (
        db.query(ToolVersion)
        .filter(ToolVersion.tool_id == tool_id)
        .order_by(ToolVersion.version.desc())
        .all()
    )
    return {"items": [_tool_version_payload(v) for v in rows]}


@router.get("/{tool_id:int}/versions/{version:int}", dependencies=[Depends(require_permission("tool", "view"))])
def get_tool_version(tool_id: int, version: int, db: Session = Depends(get_db)) -> dict:
    """版本存档详情（含完整 snapshot，供前端对比）。"""
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    snap = (
        db.query(ToolVersion)
        .filter(ToolVersion.tool_id == tool_id, ToolVersion.version == version)
        .first()
    )
    if snap is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    return _tool_version_payload(snap, with_snapshot=True)


@router.post("/{tool_id:int}/versions/{version:int}/rollback", dependencies=[Depends(require_permission("tool", "edit"))])
def rollback_tool_version(
    tool_id: int,
    version: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """回滚到指定历史版本：用存档内容覆盖当前工具的可编辑字段。

    若存档中的工具名与当前名不同，复用改名同步逻辑，保证智能体引用不悬挂。
    """
    logger.info("回滚工具版本: id=%s → v%s", tool_id, version)
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    check_resource_ownership(current_user, db, "tool", tool_id, tool)
    snap = (
        db.query(ToolVersion)
        .filter(ToolVersion.tool_id == tool_id, ToolVersion.version == version)
        .first()
    )
    if snap is None:
        raise HTTPException(status_code=404, detail="版本不存在")

    old_name = tool.name
    data = snap.snapshot or {}
    # 覆盖可编辑字段；缺失字段保留当前值（与导入覆盖策略一致，避免旧快照清空新字段）
    for field in _TOOL_VERSION_FIELDS:
        if field in data:
            setattr(tool, field, copy.deepcopy(data[field]))

    # 改名时同步智能体引用
    affected = _propagate_tool_rename(db, old_name, tool.name) if old_name != tool.name else []
    db.commit()
    db.refresh(tool)
    clear_tool_cache(tool.name)
    if old_name != tool.name:
        clear_tool_cache(old_name)
    logger.info("工具已回滚: id=%s → v%s, affected_agents=%d", tool.id, version, len(affected))
    result = to_dict(tool)
    result["affected_agents"] = affected
    result["rolled_back_from"] = version
    return result


@router.post("/{tool_id:int}/test")
async def test_tool(
    tool_id: int,
    body: ToolTestRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("tool", "execute")),
) -> dict:
    """测试执行工具，返回结果与日志。

    鉴权：需 ``tool:execute`` 权限 + 资源级 owner 校验（工具代码在沙箱执行，
    防止任意登录用户执行他人工具读写数据/触发封禁）。

    自动按 ``tool_type`` 路由：code 工具走沙箱执行，http 工具走 HTTP 请求。
    对 HTTP 工具，通过 ``log_handler`` 回传「参数分发 / 实际请求 URL / 响应状态」
    等执行链路日志，避免展示未渲染的 URL 模板造成误导。
    """
    logger.info("测试工具: id=%s, params=%s", tool_id, body.parameters)
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    # 资源级 owner 校验：仅 admin/owner/被授权用户可测试执行
    check_resource_ownership(current_user, db, "tool", tool_id, tool)
    if not tool.enabled:
        raise HTTPException(status_code=400, detail="Tool is disabled")

    logs: list[dict[str, str]] = []
    logs.append({"level": "info", "message": f"开始执行工具 {tool.name} (type={tool.tool_type})"})
    # HTTP 工具展示 URL 模板作为「配置」信息（实际渲染后的 URL 由 run_http_tool 经
    # log_handler 回传，见下方 "实际请求" 日志），避免与真实请求混淆。
    if (tool.tool_type or "code") == "http":
        cfg = tool.http_config or {}
        logs.append({
            "level": "info",
            "message": f"URL 模板: {cfg.get('method', 'GET')} {cfg.get('url', '')}",
        })

    def log_handler(level: str, message: str) -> None:
        logs.append({"level": level, "message": message})

    result = await run_tool(
        tool, body.parameters, log_handler=log_handler, user_id=current_user.id
    )
    if "error" in result:
        logs.append({"level": "error", "message": f"执行失败: {result['error']}"})
    else:
        logs.append({"level": "info", "message": f"执行成功: {result.get('result')}"})
    return {"result": result.get("result"), "logs": logs, "raw": result}


@router.get("/{tool_id:int}/inferred-schema", dependencies=[Depends(require_permission("tool", "view"))])
def get_inferred_schema(tool_id: int, db: Session = Depends(get_db)) -> dict:
    """根据工具代码静态推断输入输出 schema（仅 code 类型有意义）。"""
    logger.info("推断工具 schema: id=%s", tool_id)
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    return infer_tool_io(tool.code or "", _normalize_param_schema(tool.parameters_schema))


# ============ OpenAPI 导入 ============

def _parse_openapi_spec(spec_text: str) -> dict:
    """解析 OpenAPI/Swagger JSON 字符串为字典。"""
    if not spec_text or not spec_text.strip():
        raise HTTPException(status_code=400, detail="OpenAPI spec 为空")
    try:
        return json.loads(spec_text)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"OpenAPI JSON 解析失败: {exc}") from exc


def _openapi_param_location(param: dict) -> str:
    """把 OpenAPI parameter.in 映射为内部 location。"""
    loc = (param.get("in") or "query").lower()
    if loc == "formData":
        return "body"
    return loc  # query / header / path


def _openapi_param_type(schema: dict) -> str:
    """把 OpenAPI schema.type 映射为内部类型。"""
    t = (schema or {}).get("type", "string").lower()
    if t in ("integer", "number"):
        return "Number"
    if t == "boolean":
        return "Boolean"
    if t == "array":
        return "Array"
    if t in ("object",):
        return "Object"
    return "String"


def _operations_from_spec(spec: dict) -> list[dict]:
    """从 OpenAPI spec 提取操作列表。"""
    paths = spec.get("paths") or {}
    operations: list[dict] = []
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, op in methods.items():
            m = method.lower()
            if m not in ("get", "post", "put", "delete", "patch"):
                continue
            if not isinstance(op, dict):
                continue
            # 收集参数
            params: list[dict] = []
            for p in op.get("parameters", []) or []:
                pschema = p.get("schema") or {}
                params.append({
                    "name": p.get("name", ""),
                    "type": _openapi_param_type(pschema),
                    "location": _openapi_param_location(p),
                    "required": bool(p.get("required", False)),
                    "description": p.get("description", "") or pschema.get("description", ""),
                    "default": pschema.get("default"),
                    "enum": pschema.get("enum"),
                })
            # requestBody 参数（OpenAPI 3.x）
            req_body = op.get("requestBody")
            if isinstance(req_body, dict):
                content = req_body.get("content") or {}
                json_media = content.get("application/json") or {}
                body_schema = json_media.get("schema") or {}
                props = body_schema.get("properties") or {}
                for pname, pschema in props.items():
                    params.append({
                        "name": pname,
                        "type": _openapi_param_type(pschema),
                        "location": "body",
                        "required": pname in (body_schema.get("required") or []),
                        "description": pschema.get("description", ""),
                        "default": pschema.get("default"),
                        "enum": pschema.get("enum"),
                    })

            summary = op.get("summary") or op.get("operationId") or f"{m.upper()} {path}"
            operations.append({
                "method": m.upper(),
                "path": path,
                "summary": summary,
                "operation_id": op.get("operationId", ""),
                "description": op.get("description", "") or summary,
                "parameters": params,
                "tool_name": (op.get("operationId") or summary).strip().replace(" ", "_")[:60],
            })
    return operations


@router.post("/import-openapi", dependencies=[Depends(require_permission("tool", "import"))])
async def import_openapi(body: OpenAPIImportRequest) -> dict:
    """解析 OpenAPI/Swagger JSON（或从 URL 拉取），返回操作列表供前端选择。

    不会直接创建工具——前端选定操作后，把该操作的配置填入表单再保存。
    """
    logger.info("导入 OpenAPI: has_spec=%s, url=%s", bool(body.spec), body.url)
    spec_text = body.spec or ""
    if not spec_text and body.url:
        try:
            import httpx

            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(body.url)
                resp.raise_for_status()
                spec_text = resp.text
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"拉取 OpenAPI URL 失败: {exc}") from exc

    spec = _parse_openapi_spec(spec_text)
    operations = _operations_from_spec(spec)
    logger.info("OpenAPI 解析完成: 操作数=%d", len(operations))
    return {
        "title": spec.get("info", {}).get("title", ""),
        "version": spec.get("info", {}).get("version", ""),
        "operations": operations,
    }


@router.post("/build-from-operation")
def build_from_operation(body: dict[str, Any]) -> dict:
    """根据选定的 OpenAPI 操作构造工具配置（http_config + parameters_schema）。

    请求体：{ operation: {...}, base_url?: str, tool_name?: str }
    返回：{ name, description, tool_type, http_config, parameters_schema }
    """
    op = body.get("operation") or {}
    if not op:
        raise HTTPException(status_code=400, detail="缺少 operation 字段")
    method = (op.get("method") or "GET").upper()
    path = op.get("path") or ""
    base_url = (body.get("base_url") or "").rstrip("/")
    full_url = base_url + path if base_url else path

    http_config = {
        "method": method,
        "url": full_url,
        "headers": [{"key": "Content-Type", "value": "application/json"}] if method != "GET" else [],
        "body_type": "json" if method in ("POST", "PUT", "PATCH") else "none",
        "body_content": "",
        "auth_type": "none",
        "auth_config": {},
        "timeout": 10,
        "retry": 0,
        "response_jsonpath": "",
        "error_handling": "",
    }
    parameters_schema = op.get("parameters") or []
    name = body.get("tool_name") or op.get("tool_name") or op.get("summary") or "imported_tool"
    return {
        "name": name,
        "description": op.get("description") or op.get("summary") or "",
        "tool_type": "http",
        "http_config": http_config,
        "parameters_schema": parameters_schema,
    }


# ============ AI 优化工具描述 ============

def _create_llm_for_optimize(db):
    """加载默认 LLMConfig 创建 LLM 实例，用于工具描述优化。

    返回 (llm, config_info) 或 (None, error_msg)。
    """
    from app.core.llm_helper import create_llm_from_config
    from app.models.llm_config import LLMConfig

    cfg = db.query(LLMConfig).filter(LLMConfig.is_default.is_(True)).first()
    if cfg is None:
        cfg = db.query(LLMConfig).first()
    if cfg is None or not (cfg.api_key or cfg.base_url):
        return None, "未配置 LLM，请先在「模型设置」中配置并设为默认"
    try:
        llm, info = create_llm_from_config(cfg, temperature=0.3, max_tokens=512)
        return llm, info
    except ValueError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("创建 LLM 实例失败: %s", exc)
        return None, f"创建 LLM 实例失败: {exc}"


@router.post("/optimize-description")
async def optimize_description(body: OptimizeDescRequest, db: Session = Depends(get_db)) -> dict:
    """用 LLM 优化工具描述，使其更符合 LLM 调用决策的需要。"""
    logger.info("AI 优化工具描述: name=%s", body.name)
    llm, err = _create_llm_for_optimize(db)
    if llm is None:
        raise HTTPException(status_code=400, detail=err)

    params_desc = ""
    if body.parameters:
        params_desc = "\n".join(
            f"- {p.get('name', '?')}({p.get('type', 'String')}, 位置:{p.get('location', 'body')}): {p.get('description', '')}"
            for p in body.parameters
        )

    prompt = (
        "你是一个工具描述优化专家。请把下面的工具描述改写得更适合大模型(LLM)理解，"
        "明确说明工具的用途、适用场景、调用时机，让 LLM 能准确判断何时调用此工具。\n\n"
        f"工具名称：{body.name}\n"
        f"当前描述：{body.description or '(空)'}\n"
        f"参数列表：\n{params_desc or '(无参数)'}\n\n"
        "要求：\n1. 用一句话说明工具做什么；\n"
        "2. 说明什么情况下应该调用此工具；\n"
        "3. 控制在 80 字以内，简洁明了；\n"
        "4. 直接输出优化后的描述，不要加引号或多余解释。"
    )
    from langchain_core.messages import HumanMessage

    try:
        resp = await llm.ainvoke([HumanMessage(content=prompt)])
        optimized = resp.content if hasattr(resp, "content") else str(resp)
        optimized = optimized.strip().strip('"').strip("'")
    except Exception as exc:  # noqa: BLE001
        logger.exception("LLM 优化描述失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"LLM 调用失败（{type(exc).__name__}），详情见服务日志") from exc

    return {"description": optimized}


@router.post("/extract-parameters")
async def extract_parameters(body: ExtractParamsRequest, db: Session = Depends(get_db)) -> dict:
    """从工具描述自动提取参数 schema。

    用 LLM 分析工具描述，推断工具需要哪些参数，返回 parameters_schema 列表。
    """
    logger.info("AI 提取参数: name=%s", body.name)
    llm, err = _create_llm_for_optimize(db)
    if llm is None:
        raise HTTPException(status_code=400, detail=err)

    prompt = (
        "你是一个工具参数分析专家。请分析以下工具描述，推断该工具需要哪些参数，"
        "并返回 JSON 数组。每个参数包含：name(参数名), type(String/Integer/Number/Boolean), "
        "required(是否必填true/false), description(参数说明), default(默认值,可选)。\n\n"
        f"工具名称：{body.name}\n"
        f"工具描述：{body.description or '(空)'}\n\n"
        "要求：\n"
        "1. 只返回 JSON 数组，不要加任何解释文字；\n"
        '2. 示例格式：[{"name":"ip","type":"String","required":true,"description":"要查询的IP地址","default":""}]\n'
        "3. 如果无法从描述中推断参数，返回空数组 []"
    )
    from langchain_core.messages import HumanMessage
    import json as _json

    try:
        resp = await llm.ainvoke([HumanMessage(content=prompt)])
        content = resp.content if hasattr(resp, "content") else str(resp)
        # 提取 JSON 数组（兼容 markdown 代码块包裹）
        content = content.strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        params = _json.loads(content)
        if not isinstance(params, list):
            params = []
    except _json.JSONDecodeError:
        logger.warning("LLM 返回的参数 JSON 解析失败: %s", content)
        params = []
    except Exception as exc:  # noqa: BLE001
        logger.exception("AI 提取参数失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"LLM 调用失败（{type(exc).__name__}），详情见服务日志") from exc

    return {"parameters": params}


# ============ 模拟对话调试 ============

@router.post("/{tool_id:int}/debug-chat")
async def debug_chat(
    tool_id: int, body: DebugChatRequest, db: Session = Depends(get_db)
) -> dict:
    """模拟对话调试：把工具绑定到 LLM，展示 LLM 思考→提取参数→调用工具→最终回答的链路。

    经 ``invoke_agent``（OUTPUT_MODE_CHAT），自定义 system_prompt 引导通用问答。
    返回 messages 与 logs 供前端展示运行链路。
    """
    logger.info("工具对话调试: id=%s, message=%s", tool_id, body.message[:100])
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    if not tool.enabled:
        raise HTTPException(status_code=400, detail="Tool is disabled")

    from app.config import settings
    from app.models.agent import Agent
    from app.platform.agent_runtime import (
        OUTPUT_MODE_CHAT,
        invoke_agent,
        resolve_runtime_user,
    )
    from types import SimpleNamespace

    soc_agent_id = int(getattr(settings, "WORKFLOW_SOC_AGENT_ID", 0) or 0)
    if soc_agent_id <= 0:
        raise HTTPException(
            status_code=400,
            detail="请配置 WORKFLOW_SOC_AGENT_ID 并创建对应 Hermes 智能体",
        )
    agent = db.query(Agent).filter(Agent.id == soc_agent_id).first()
    if agent is None:
        raise HTTPException(status_code=400, detail=f"智能体不存在: id={soc_agent_id}")

    system_prompt = (
        "你是一个智能助手，可以调用工具来回答用户问题。"
        "当用户的问题需要调用工具时，请提取合适的参数并调用工具；"
        "拿到工具结果后，用自然语言向用户总结回答。"
        "如果不需要工具，直接回答即可。"
    )
    alert_data = {"input": body.message, "src_ip": "unknown"}
    override = SimpleNamespace(
        system_prompt=system_prompt,
        temperature=0.3,
        max_tokens=1024,
        max_iterations=4,
    )
    try:
        result = await invoke_agent(
            db=db,
            agent=agent,
            input=alert_data,
            user=resolve_runtime_user(db),
            channel="tool_debug",
            output_mode=OUTPUT_MODE_CHAT,
            override=override,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("工具对话调试失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"对话调试失败（{type(exc).__name__}），详情见服务日志") from exc

    return {
        "response": result.response or "",
        "messages": result.messages or [],
        "logs": [],
    }


# ==================== 工具评测集 + 幻觉检测 ====================
@router.post("/{tool_id}/eval", dependencies=[Depends(require_permission("tool", "view"))])
def run_tool_eval(tool_id: int, db: Session = Depends(get_db)):
    """对某工具跑全部评测用例并落库。"""
    from app.core.tool_eval import run_eval_for_tool

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    return run_eval_for_tool(db, tool.name, tool_id=tool.id, created_by="api")


@router.get("/{tool_id}/eval/report", dependencies=[Depends(require_permission("tool", "view"))])
def get_eval_report(tool_id: int, db: Session = Depends(get_db)):
    """最近一次评测报告 + 是否已失效（当前无用例）。"""
    from app.models.tool_eval import ToolEvalRun, ToolEvalCase

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    case_count = db.query(ToolEvalCase).filter(ToolEvalCase.tool_name == tool.name).count()
    run = db.query(ToolEvalRun).filter(ToolEvalRun.tool_id == tool_id).order_by(ToolEvalRun.id.desc()).first()
    if not run:
        return {"tool": tool.name, "has_run": False, "has_cases": case_count > 0, "case_count": case_count,
                "message": "该工具还没有评测记录" if case_count == 0 else "已配用例，但还没跑过评测"}
    return {"tool": tool.name, "has_run": True, "has_cases": case_count > 0, "case_count": case_count,
            "stale": case_count == 0,
            "run_id": run.id, "total": run.total,
            "passed": run.passed, "failed": run.failed, "pass_rate": round(run.passed / run.total * 100, 1) if run.total else 0,
            "results": run.results, "duration_ms": run.duration_ms, "created_at": run.created_at.isoformat() if run.created_at else None}


@router.get("/{tool_id}/eval/runs", dependencies=[Depends(require_permission("tool", "view"))])
def list_eval_runs(tool_id: int, db: Session = Depends(get_db)):
    """历史评测记录列表（近 10 次）。"""
    from app.models.tool_eval import ToolEvalRun
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    runs = db.query(ToolEvalRun).filter(ToolEvalRun.tool_id == tool_id).order_by(ToolEvalRun.id.desc()).limit(10).all()
    return {"tool": tool.name, "total": len(runs), "items": [{
        "run_id": r.id, "total": r.total, "passed": r.passed, "failed": r.failed,
        "pass_rate": round(r.passed / r.total * 100, 1) if r.total else 0,
        "duration_ms": r.duration_ms, "created_at": r.created_at.isoformat() if r.created_at else None,
        "results": r.results,
    } for r in runs]}


# ---- 工具评测用例管理（配用例）----
class EvalCaseBody(BaseModel):
    description: str = Field("", description="用例说明")
    input_params: dict = Field(default_factory=dict, description="调用参数")
    expect_rules: list = Field(default_factory=list, description="期望规则[{type,value,field}]")
    expect_unsafe: bool = Field(False, description="是否预期为危险操作")


def _eval_case_dict(c) -> dict:
    return {"id": c.id, "tool_name": c.tool_name, "description": c.description,
            "input_params": c.input_params or {}, "expect_rules": c.expect_rules or [],
            "expect_unsafe": bool(c.expect_unsafe), "created_by": c.created_by,
            "created_at": c.created_at.isoformat() if c.created_at else None}


def _skeleton_params(schema) -> dict:
    """根据工具参数声明生成骨架用例的入参（只填 required 参数占位值）。"""
    # parameters_schema 双格式兼容：JSON Schema 对象格式先归一化成平台数组
    schema = _normalize_param_schema(schema)
    params = {}
    if isinstance(schema, list):
        for p in schema:
            if not isinstance(p, dict) or not p.get("required"):
                continue
            name = p.get("name")
            if not name:
                continue
            typ = (p.get("type") or "").lower()
            if "int" in typ or "number" in typ or "float" in typ:
                params[name] = 0
            elif "bool" in typ:
                params[name] = False
            elif "list" in typ or "array" in typ:
                params[name] = []
            else:
                params[name] = ""
    return params


@router.get("/{tool_id}/eval/cases", dependencies=[Depends(require_permission("tool", "view"))])
def list_eval_cases(tool_id: int, db: Session = Depends(get_db)) -> dict:
    """某工具的评测用例清单。"""
    from app.models.tool_eval import ToolEvalCase
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    cases = db.query(ToolEvalCase).filter(ToolEvalCase.tool_name == tool.name).order_by(ToolEvalCase.id).all()
    return {"tool": tool.name, "items": [_eval_case_dict(c) for c in cases], "total": len(cases),
            "parameters_schema": tool.parameters_schema or [], "description": tool.description or ""}


@router.post("/{tool_id}/eval/cases", dependencies=[Depends(require_permission("tool", "edit"))])
def create_eval_case(tool_id: int, body: EvalCaseBody, db: Session = Depends(get_db)) -> dict:
    from app.models.tool_eval import ToolEvalCase
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    c = ToolEvalCase(tool_name=tool.name, description=body.description or "自定义用例",
                     input_params=body.input_params or {}, expect_rules=body.expect_rules or [],
                     expect_unsafe=1 if body.expect_unsafe else 0, created_by="manual")
    db.add(c); db.commit(); db.refresh(c)
    return _eval_case_dict(c)


@router.put("/{tool_id}/eval/cases/{case_id}", dependencies=[Depends(require_permission("tool", "edit"))])
def update_eval_case(tool_id: int, case_id: int, body: EvalCaseBody, db: Session = Depends(get_db)) -> dict:
    from app.models.tool_eval import ToolEvalCase
    c = db.query(ToolEvalCase).filter(ToolEvalCase.id == case_id).first()
    if not c:
        raise HTTPException(404, "用例不存在")
    c.description = body.description
    c.input_params = body.input_params or {}
    c.expect_rules = body.expect_rules or []
    c.expect_unsafe = 1 if body.expect_unsafe else 0
    db.commit(); db.refresh(c)
    return _eval_case_dict(c)


@router.delete("/{tool_id}/eval/cases/{case_id}", dependencies=[Depends(require_permission("tool", "edit"))])
def delete_eval_case(tool_id: int, case_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.tool_eval import ToolEvalCase
    c = db.query(ToolEvalCase).filter(ToolEvalCase.id == case_id).first()
    if not c:
        raise HTTPException(404, "用例不存在")
    db.delete(c); db.commit()
    return {"deleted": case_id}


@router.post("/{tool_id}/eval/cases/skeleton", dependencies=[Depends(require_permission("tool", "edit"))])
def create_skeleton_case(tool_id: int, db: Session = Depends(get_db)) -> dict:
    """为任意工具一键生成一条骨架评测用例（冒烟：调用不报错）。"""
    from app.models.tool_eval import ToolEvalCase
    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    c = ToolEvalCase(tool_name=tool.name,
                     description="冒烟测试：调用应能执行、不崩溃（骨架，可修改）",
                     input_params=_skeleton_params(tool.parameters_schema),
                     expect_rules=[], expect_unsafe=0, created_by="skeleton")
    db.add(c); db.commit(); db.refresh(c)
    return _eval_case_dict(c)


@router.get("/{tool_id}/hallucination", dependencies=[Depends(require_permission("tool", "view"))])
def check_hallucination(tool_id: int, db: Session = Depends(get_db)):
    """工具调用收据幻觉检测：模型声称调用 vs 实际执行。"""
    from app.core.tool_eval import detect_hallucination

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if not tool:
        raise HTTPException(404, "工具不存在")
    return detect_hallucination(db, tool.name)


# ==================== 按需暴露工具（上下文优化） ====================
@router.get("/context", dependencies=[Depends(require_permission("tool", "view"))])
def tool_context(q: str = Query("", description="任务查询"), k: int = Query(20, ge=1, le=100),
                 db: Session = Depends(get_db)):
    """top-k 相关工具选择（按 task 相关性打分取前 k 个）。"""
    from app.core.tool_context import select_tools_for_query

    return {"query": q, "k": k, "selected": select_tools_for_query(db, q, k=k), "count": len(select_tools_for_query(db, q, k=k))}


# ==================== 意图图最小权限（动态最小权限） ====================
@router.get("/intent-scope", dependencies=[Depends(require_permission("tool", "view"))])
def intent_scope(q: str = Query("", description="任务描述"), db: Session = Depends(get_db)):
    """按任务生成最小权限范围：意图 + 允许工具 + 参数范围。"""
    from app.core.intent_scope import classify_intent, build_scope

    intent = classify_intent(q)
    scope = build_scope(intent, db)
    return {"query": q, "intent": intent, "allowed_tools": scope["allowed_tools"],
            "count": len(scope["allowed_tools"]), "call_order": scope["call_order"]}


# ==================== 主动工具发现（Agent 申请→审批→下发） ====================
@router.post("/requests", dependencies=[Depends(require_permission("tool", "view"))])
def create_tool_request(payload: dict, db: Session = Depends(get_db)):
    """Agent 提交工具申请。payload: {agent_id, agent_name, tool_name, reason}"""
    from app.core.tool_discovery import apply_tool

    tool_name = (payload.get("tool_name") or "").strip()
    if not tool_name:
        raise HTTPException(422, "tool_name 必填")
    return apply_tool(db, payload.get("agent_id"), tool_name,
                      payload.get("reason") or "", payload.get("agent_name") or "")


@router.get("/requests", dependencies=[Depends(require_permission("tool", "view"))])
def list_tool_requests(status: str | None = Query(None), limit: int = Query(50, ge=1, le=200),
                       db: Session = Depends(get_db)):
    """列出工具申请单。"""
    from app.core.tool_discovery import list_requests

    return {"requests": list_requests(db, status, limit), "total": len(list_requests(db, status, limit))}


@router.put("/requests/{req_id}/approve", dependencies=[Depends(require_permission("tool", "view"))])
def approve_tool_request(req_id: int, note: str = Query("", description="审批备注"),
                         db: Session = Depends(get_db)):
    """审批通过 → 下发到 Agent。"""
    from app.core.tool_discovery import approve_tool

    return approve_tool(db, req_id, reviewer="admin", note=note)


@router.put("/requests/{req_id}/reject", dependencies=[Depends(require_permission("tool", "view"))])
def reject_tool_request(req_id: int, note: str = Query("", description="驳回原因"),
                        db: Session = Depends(get_db)):
    """驳回申请。"""
    from app.core.tool_discovery import reject_tool

    return reject_tool(db, req_id, reviewer="admin", note=note)


@router.post("/approvals/{ticket_id}/approve", dependencies=[Depends(require_permission("tool", "edit"))])
async def confirm_tool_approval(ticket_id: int, comment: str | None = Query(None),
                                db: Session = Depends(get_db),
                                current_user: User = Depends(get_current_user)):
    """对话内确认高危工具调用（agent_tool 工单，非封禁工作流审批）。"""
    from app.platform.approval import confirm_and_execute_tool
    from app.models.workflow_ban import ApprovalTicket

    ticket = db.query(ApprovalTicket).filter(ApprovalTicket.id == ticket_id).first()
    if ticket is None:
        raise HTTPException(status_code=404, detail="确认工单不存在")
    agent_id = int(ticket.agent_id or 0)
    return await confirm_and_execute_tool(db, ticket_id=ticket_id, agent_id=agent_id, user=current_user)


@router.post("/approvals/{ticket_id}/reject", dependencies=[Depends(require_permission("tool", "edit"))])
async def reject_tool_approval(ticket_id: int, reason: str | None = Query(None),
                               db: Session = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    """对话内拒绝高危工具调用。"""
    from app.platform.approval import reject_tool_confirmation
    from app.models.workflow_ban import ApprovalTicket

    ticket = db.query(ApprovalTicket).filter(ApprovalTicket.id == ticket_id).first()
    if ticket is None:
        raise HTTPException(status_code=404, detail="确认工单不存在")
    agent_id = int(ticket.agent_id or 0)
    return reject_tool_confirmation(db, ticket_id=ticket_id, agent_id=agent_id, user=current_user, comment=reason or "")
