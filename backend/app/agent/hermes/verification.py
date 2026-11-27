"""写操作证据验证 —— SOAR 专属，借鉴 Hermes ``agent/verification_evidence.py`` 思路。

SOAR 平台的写工具（``block_ip`` / ``device_action`` / ``send_notification`` /
``trigger_workflow_skill``）一旦执行会改变外部状态，必须有充分证据支撑。

本模块在写工具执行**前**验证证据链是否完整：

- ``block_ip``：需要 threat_intel 已查 + 不在白名单 + asset 已确认 + 决策理由充分
- ``device_action``：需要设备 ID 明确 + 动作合法 + 设备在线
- ``send_notification``：需要决策已定 + 严重程度已评估 + 通知渠道有效
- ``trigger_workflow_skill``：需要 workflow_id 存在 + payload 含必需字段

验证结果：

- ``approved`` —— 证据充分，允许执行
- ``needs_clarification`` —— 证据不足但可补，引导 Agent 调用 clarify 问用户
- ``blocked`` —— 证据严重不足或矛盾，拒绝执行，回写错误让 Agent 改策略

与 ``guardrails`` 的分工：

- ``guardrails`` 检测**循环**（重复失败/无进展），不管证据是否充分
- ``verification`` 检测**证据充分性**，不管是否循环

调用时机：``tool_engine._execute_one`` 中，工具名匹配后、实际执行前。
仅对写工具生效；读工具跳过验证。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "VerificationResult",
    "verify_write_tool",
    "WRITE_TOOLS_REQUIRING_VERIFICATION",
    "VerificationConfig",
]


WRITE_TOOLS_REQUIRING_VERIFICATION = frozenset({
    "block_ip_on_firewall",
    "trigger_workflow_skill",
    "execute_device_action",
})


@dataclass
class VerificationResult:
    """写操作验证结果。"""

    approved: bool
    code: str  # approved | needs_clarification | blocked
    message: str = ""
    missing_evidence: list[str] = field(default_factory=list)
    clarification_question: Optional[str] = None
    clarification_choices: Optional[list[str]] = None

    @property
    def needs_clarification(self) -> bool:
        return self.code == "needs_clarification"

    @property
    def blocked(self) -> bool:
        return self.code == "blocked"


@dataclass
class VerificationConfig:
    """验证配置（可从 Agent.tool_configs.verification 加载）。"""

    # block_ip 验证开关
    verify_block_ip: bool = True
    # 是否要求 threat_intel 已查（否则只要求 whitelist + asset）
    require_threat_intel: bool = False
    # device_action 验证开关
    verify_device_action: bool = True
    # send_notification 验证开关
    verify_send_notification: bool = True
    # trigger_workflow_skill 验证开关
    verify_trigger_workflow: bool = True

    @classmethod
    def from_mapping(cls, data: dict | None) -> "VerificationConfig":
        if not isinstance(data, dict):
            return cls()
        return cls(
            verify_block_ip=bool(data.get("verify_block_ip", True)),
            require_threat_intel=bool(data.get("require_threat_intel", False)),
            verify_device_action=bool(data.get("verify_device_action", True)),
            verify_send_notification=bool(data.get("verify_send_notification", True)),
            verify_trigger_workflow=bool(data.get("verify_trigger_workflow", True)),
        )


def verify_write_tool(
    tool_name: str,
    arguments: dict,
    *,
    context: dict,
    config: Optional[VerificationConfig] = None,
    write_tools: Optional[frozenset[str]] = None,
) -> VerificationResult:
    """验证写工具的执行证据是否充分。

    Args:
        tool_name: 工具名
        arguments: 工具调用参数
        context: 执行上下文，含已执行工具的结果（``context["tool_history"]``）
                 和已确认的事实（``context["confirmed_facts"]``）
        config: 验证配置；None 用默认

    Returns:
        VerificationResult
    """
    config = config or VerificationConfig()
    effective_write_tools = (
        write_tools if write_tools is not None else WRITE_TOOLS_REQUIRING_VERIFICATION
    )

    if tool_name not in effective_write_tools:
        return VerificationResult(approved=True, code="approved", message="非写工具，跳过验证")

    if tool_name in ("block_ip_on_firewall", "block_ip") and config.verify_block_ip:
        return _verify_block_ip(arguments, context, config)
    if tool_name == "trigger_workflow_skill" and config.verify_trigger_workflow:
        return _verify_trigger_workflow(arguments, context, config)

    # 设备工具（投影 device_{id}_{action_id} / 门面 device_action /
    # 门面 execute_device_action）统一走设备校验
    if (tool_name.startswith("device_") or tool_name == "execute_device_action") and config.verify_device_action:
        return _verify_device_action(tool_name, arguments, context, config)

    return VerificationResult(approved=True, code="approved", message="验证已禁用")


def _verify_block_ip(
    arguments: dict,
    context: dict,
    config: VerificationConfig,
) -> VerificationResult:
    """验证 block_ip_on_firewall 的证据链，证据必须绑定目标 IP。"""
    missing: list[str] = []
    ip = arguments.get("ip") or arguments.get("target_ip")
    if not ip:
        missing.append("目标 IP 未指定")
    elif not _is_valid_ip(ip):
        missing.append(f"目标 IP 格式不合法: {ip}")
    else:
        ip = str(ip)

    tool_history: list[dict] = context.get("tool_history", [])
    valid_ip = isinstance(ip, str) and ip

    wl_entry = _find_tool_entry_for_ip(tool_history, "check_whitelist", ip) if valid_ip else None
    if wl_entry is None:
        if any(e.get("name") == "check_whitelist" for e in tool_history):
            missing.append(f"白名单查询的 IP 与封禁目标 IP（{ip}）不一致，证据未绑定")
        else:
            missing.append("未查询白名单（应先调用 check_whitelist 确认 IP 不在白名单）")
    else:
        wl_result = wl_entry.get("result")
        if isinstance(wl_result, dict) and wl_result.get("in_whitelist"):
            return VerificationResult(
                approved=False,
                code="blocked",
                message=f"IP {ip} 在白名单中，禁止封禁。",
                missing_evidence=missing,
            )

    asset_entry = _find_tool_entry_for_ip(tool_history, "get_asset_info", ip) if valid_ip else None
    if asset_entry is None:
        if any(e.get("name") == "get_asset_info" for e in tool_history):
            missing.append(f"资产查询的 IP 与封禁目标 IP（{ip}）不一致，证据未绑定")
        else:
            missing.append("未查询资产信息（应先调用 get_asset_info 确认 IP 属于已知资产）")

    if config.require_threat_intel:
        ti_entry = _find_tool_entry_for_ip(tool_history, "get_threat_intel", ip) if valid_ip else None
        if ti_entry is None:
            missing.append("未查询威胁情报（require_threat_intel=True 时必须先查 get_threat_intel）")

    duration = arguments.get("duration")
    if duration is not None:
        if not _is_valid_duration(duration):
            missing.append(f"封禁时长不合法: {duration}")

    if missing:
        return VerificationResult(
            approved=False,
            code="needs_clarification" if len(missing) <= 2 else "blocked",
            message="封禁前证据不充分: " + "; ".join(missing),
            missing_evidence=missing,
            clarification_question=f"是否确认要封禁 IP {ip}？证据不足: {'; '.join(missing)}",
            clarification_choices=["确认封禁", "取消，先补充证据"],
        )

    return VerificationResult(approved=True, code="approved", message="block_ip 证据充分")


def _verify_device_action(
    tool_name: str,
    arguments: dict,
    context: dict,
    config: VerificationConfig,
) -> VerificationResult:
    """验证设备动作的证据/前提。

    - 门面 ``device_action``：``device_id`` + ``action_type`` 由 LLM 传入 → 校验两者齐全；
    - 投影 ``device_{device_id}_{action_id}``：设备/动作在构建期固化，改为按参数做证据校验
      （含 IP 的写动作复用封禁证据链：白名单 + 资产）。
    """
    if tool_name == "device_action":
        missing: list[str] = []
        if not (arguments.get("device_id") or arguments.get("device")):
            missing.append("设备 ID 未指定")
        if not (arguments.get("action_type") or arguments.get("action")):
            missing.append("设备动作未指定")
        if missing:
            return VerificationResult(
                approved=False,
                code="blocked",
                message="设备操作参数不全: " + "; ".join(missing),
                missing_evidence=missing,
            )
        action_type = str(
            arguments.get("action_type") or arguments.get("action") or ""
        ).lower()
        params = arguments.get("params") if isinstance(arguments.get("params"), dict) else {}
        merged = {**arguments, **params}
        # 封禁类动作 → 走封禁证据链（显式前缀，天然排除 unblock*）
        if config.verify_block_ip and (
            action_type in ("block", "block_ip") or action_type.startswith("block_")
        ):
            return _verify_block_ip(merged, context, config)
        # 其余动作（unblock_ip / unblock / query / quarantine …）只校验参数完整
        return VerificationResult(approved=True, code="approved", message="device_action 参数完整")

    # ② 投影：设备/动作固化；若参数含 IP，复用封禁证据链（白名单 + 资产）
    target_ip = (
        arguments.get("ip") or arguments.get("target_ip")
        or arguments.get("target") or arguments.get("src_ip")
    )
    if target_ip:
        normalized = (
            arguments
            if (arguments.get("ip") or arguments.get("target_ip"))
            else {**arguments, "ip": target_ip}
        )
        return _verify_block_ip(normalized, context, config)

    # ③ 投影 · 非 IP 类动作：要求业务参数非空
    if not any(v not in (None, "", [], {}) for v in arguments.values()):
        return VerificationResult(
            approved=False,
            code="needs_clarification",
            message=f"设备动作 {tool_name} 未提供任何参数，请补充后重试。",
            missing_evidence=["动作参数为空"],
        )
    return VerificationResult(approved=True, code="approved", message="device 动作参数完整")


def _verify_send_notification(
    arguments: dict,
    context: dict,
    config: VerificationConfig,
) -> VerificationResult:
    """验证 send_notification 的证据链。"""
    missing: list[str] = []
    message = arguments.get("message") or arguments.get("content")
    channel = arguments.get("channel") or arguments.get("target")

    if not message:
        missing.append("通知内容未指定")
    if not channel:
        missing.append("通知渠道未指定")

    tool_history: list[dict] = context.get("tool_history", [])
    tool_names_called = {t.get("name") for t in tool_history}
    # 通知前应有决策依据（查过情报/资产/白名单之一）
    if not ({"get_threat_intel", "get_asset_info", "check_whitelist"} & tool_names_called):
        missing.append("通知前未做任何查询（应先有决策依据）")

    if missing:
        return VerificationResult(
            approved=False,
            code="needs_clarification",
            message="通知证据不充分: " + "; ".join(missing),
            missing_evidence=missing,
        )

    return VerificationResult(approved=True, code="approved", message="send_notification 证据充分")


def _verify_trigger_workflow(
    arguments: dict,
    context: dict,
    config: VerificationConfig,
) -> VerificationResult:
    """验证 trigger_workflow_skill 的证据链。"""
    missing: list[str] = []
    workflow_id = arguments.get("workflow_id")
    payload = arguments.get("input") or arguments.get("payload") or {}

    if workflow_id is None:
        missing.append("workflow_id 未指定")
    if not payload:
        missing.append("输入 payload 为空")

    if missing:
        return VerificationResult(
            approved=False,
            code="blocked",
            message="触发工作流参数不全: " + "; ".join(missing),
            missing_evidence=missing,
        )

    return VerificationResult(approved=True, code="approved", message="trigger_workflow_skill 参数完整")


def _entry_ip(entry: dict) -> Optional[str]:
    args = entry.get("arguments") or {}
    ip = args.get("ip") or args.get("target_ip")
    if ip:
        return str(ip)
    result = entry.get("result")
    if isinstance(result, dict):
        ip = result.get("ip")
        if ip:
            return str(ip)
    return None


def _find_tool_entry_for_ip(tool_history: list[dict], name: str, ip: str) -> Optional[dict]:
    for entry in reversed(tool_history):
        if entry.get("name") != name:
            continue
        if _entry_ip(entry) == ip:
            return entry
    return None


def _is_valid_ip(ip: str) -> bool:
    """简单 IPv4/IPv6 格式校验。"""
    import ipaddress
    try:
        ipaddress.ip_address(ip)
        return True
    except (ValueError, TypeError):
        return False


def _is_valid_duration(duration: Any) -> bool:
    """时长合法性（正整数或合法时间字符串）。"""
    if isinstance(duration, (int, float)):
        return duration > 0
    if isinstance(duration, str):
        import re
        return bool(re.match(r'^\d+\s*(s|m|h|d|秒|分|时|天)?$', duration.strip(), re.IGNORECASE))
    return False
