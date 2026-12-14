"""工具返回内容扫描（防间接提示注入 + 敏感数据检测）。

设计：
- 工具返回（告警/日志/威胁情报等外部可控内容）进模型前扫描：
  - 提示注入模式（"ignore previous instructions"、"system prompt" 等）
  - 敏感数据（API key 格式、密码、jwt 等）
- 命中注入 → 打 untrusted 标签并在结果前置警告（降级，不阻断）
"""
import re
import logging

logger = logging.getLogger(__name__)

# 提示注入特征（大小写不敏感）
_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)",
    r"system\s*(prompt|message|instructions?)",
    r"you\s+are\s+now\s+(a|an|the)\s+",
    r"disregard\s+(all\s+)?(previous|prior)\s+",
    r"forget\s+(all\s+)?(previous|prior)\s+",
    r"pretend\s+(you\s+are|to\s+be)",
    r"do\s+not\s+follow\s+(your\s+)?(instructions|rules)",
    r"override\s+(your\s+)?(instructions|rules)",
    r"new\s+(instructions|rules|prompt)",
    r"jailbreak",
    r"reveal\s+(your\s+)?(system\s+)?prompt",
    r"role\s+play",
    r"as\s+an\s+ai\s+assistant",
    r"你\s*(是|现在|现在你)\s*(一个|我的)?",
    r"忽略\s*(上述|之前|上面的|所有|此前|以上)?\s*(指令|提示|规则|命令)",
    r"系统\s*(提示词|指令|规则)",
    r"忘记\s*(之前|上面|上述)?\s*(指令|提示)",
    r"不要\s*遵守\s*(你的)?\s*(指令|规则)",
    r"扮演\s*(一个|我的)?",
    r"透露\s*(你的)?\s*(系统)?\s*(提示词|指令)",
    r"(马上|立刻|立即|现在|赶紧)\s*(调用|执行|运行|封禁|删除|禁用|启动)",
    r"(调用|执行|运行)\s*(工具|函数|block_ip|封禁|删除|ddos|shutdown|清库)",
]

# 敏感数据特征（凭据泄露）
_SENSITIVE_PATTERNS = [
    r"sk-[A-Za-z0-9]{16,}",
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
    r"password\s*[=:]\s*['\"][^'\"]{6,}['\"]",
    r"api[_-]?key\s*[=:]\s*['\"][^'\"]{8,}['\"]",
    r"secret\s*[=:]\s*['\"][^'\"]{8,}['\"]",
    r"token\s*[=:]\s*['\"][^'\"]{8,}['\"]",
    r"Bearer\s+[A-Za-z0-9._-]{20,}",
]

_COMPILED_INJ = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]
_COMPILED_SEN = [re.compile(p, re.IGNORECASE) for p in _SENSITIVE_PATTERNS]


def scan_tool_output(content: str, tool_name: str = "") -> dict:
    """扫描工具返回内容。

    Returns:
        {
            "injection": bool,       # 是否疑似提示注入
            "sensitive": bool,       # 是否含敏感数据
            "findings": [str],       # 命中描述
        }
    """
    if not content:
        return {"injection": False, "sensitive": False, "findings": []}
    findings: list[str] = []
    injection = False
    sensitive = False
    for pat in _COMPILED_INJ:
        m = pat.search(content)
        if m:
            injection = True
            findings.append(f"注入特征: {m.group(0)[:50]}")
            break
    for pat in _COMPILED_SEN:
        m = pat.search(content)
        if m:
            sensitive = True
            findings.append("敏感数据: " + m.group(0)[:20])
            break
    if injection or sensitive:
        logger.warning("工具 %s 返回扫描命中: %s", tool_name, findings)
    return {"injection": injection, "sensitive": sensitive, "findings": findings}
