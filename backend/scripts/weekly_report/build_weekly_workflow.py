"""用平台 API 创建工作流《网络安全资讯周报》。

用法（WSL / 任意能访问平台 API 的环境）：
    API_TOKEN=<登录 token> [API_BASE=http://127.0.0.1:8001/api/v1] python build_weekly_workflow.py

流程：POST /workflows 创建工作流《网络安全资讯周报》并写入 graph_config，打印返回 id。
本脚本只做编排，不执行工作流；不设置任何环境变量（邮件节点用 ${env.auth_code}，请在平台 UI 里配置）。
节点 data 字段写法参照 nvd_report/build_nvd_workflow.py。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

WF_NAME = "网络安全资讯周报"
WF_DESCRIPTION = "奇安信热点周报聚合：每 2 小时抓取最新周报，URL 去重后逐篇格式化并发送邮件"

API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8001/api/v1").rstrip("/")
API_TOKEN = os.environ.get("API_TOKEN", "")

SCRIPT_DIR = Path(__file__).resolve().parent

# 奇安信情报 API 公共请求头（照 vuln_report 的 n_list_http）
QAX_HEADERS = [
    {"key": "User-Agent", "value": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
    {"key": "Accept", "value": "application/json, text/plain, */*"},
    {"key": "Content-Type", "value": "application/json"},
    {"key": "lang", "value": "zh-CN"},
    {"key": "Referer", "value": "https://ti.qianxin.com/vulnerability/notice-list"},
]


def api(method: str, path: str, body: dict | None = None):
    """调平台 API（Bearer 鉴权，JSON in/out）。HTTP 错误直接抛 SystemExit 带 detail。"""
    if not API_TOKEN:
        raise SystemExit("缺少 API_TOKEN 环境变量（必填）")
    url = API_BASE + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer %s" % API_TOKEN)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise SystemExit("API %s %s 失败 HTTP %s: %s" % (method, path, e.code, detail))
    except urllib.error.URLError as e:
        raise SystemExit("API %s %s 连接失败: %s" % (method, path, e))


def read_code(filename: str) -> str:
    """读同目录代码节点源码，嵌入 graph_config。"""
    return (SCRIPT_DIR / filename).read_text(encoding="utf-8")


def build_graph() -> dict:
    """组装 graph_config（节点 data 字段写法照 build_nvd_workflow.py）。"""
    nodes = [
        # ── 主链 ──────────────────────────────────────────────
        {"id": "n_trig", "type": "schedule_trigger", "position": {"x": 0, "y": 0},
         "data": {"label": "定时触发器", "cron": "0 */2 * * *", "timezone": "Asia/Shanghai"}},
        {"id": "n_list_http", "type": "http_request", "position": {"x": 240, "y": 0},
         "data": {"label": "拉取周报列表", "method": "POST",
                  "url": "https://ti.qianxin.com/alpha-api/v2/vuln/article-notice",
                  "headers": QAX_HEADERS,
                  "body_type": "json", "body_content": '{"page": 1, "size": 10, "type": "weekly"}',
                  "timeout": 30, "ssl_verify": True}},
        {"id": "n_list_parse", "type": "code_execute", "position": {"x": 480, "y": 0},
         "data": {"label": "解析周报列表", "code": read_code("code_list_parse.py"),
                  "variables": [{"name": "resp", "value_selector": ["n_list_http", "body"]},
                                {"name": "category", "value_selector": ["env", "category"]}],
                  "timeout": 30,
                  "output_variables": [{"name": "message", "type": "String"},
                                       {"name": "articles", "type": "String"},
                                       {"name": "urls", "type": "Array"},
                                       {"name": "count", "type": "Number"}]}},
        # ── 迭代 1：逐个查重 ─────────────────────────────────
        {"id": "n_it1", "type": "iteration", "position": {"x": 720, "y": 0},
         "data": {"label": "逐个查重", "iterator_selector": ["n_list_parse", "output", "urls"],
                  "output_selector": ["n_it1_match", "output", "result"],
                  "flatten_output": True, "parallel_nums": 2, "error_handle_mode": "terminated",
                  "start_node_id": "n_it1_start"}},
        {"id": "n_it1_start", "type": "iteration-start", "position": {"x": 40, "y": 120},
         "data": {}, "parentId": "n_it1"},
        {"id": "n_it1_check", "type": "tool", "position": {"x": 280, "y": 120}, "parentId": "n_it1",
         "data": {"label": "查是否已发送", "tool_name": "check_sent_url",
                  "parameters": {"url": "{{n_it1.item}}"}}},
        {"id": "n_it1_match", "type": "code_execute", "position": {"x": 520, "y": 120}, "parentId": "n_it1",
         "data": {"label": "过滤已发送", "code": read_code("code_match_sent.py"),
                  "variables": [{"name": "query_result", "value_selector": ["n_it1_check", "result"]},
                                {"name": "current_url", "value_selector": ["n_it1", "item"]}],
                  "timeout": 30,
                  "output_variables": [{"name": "result", "type": "String"}]}},
        # ── 迭代 2：取详情 → 格式化 → 登记 / 发信 ─────────────
        {"id": "n_it2", "type": "iteration", "position": {"x": 960, "y": 0},
         "data": {"label": "逐篇生成周报邮件", "iterator_selector": ["n_it1", "output"],
                  "output_selector": ["n_it2_parse", "output", "url"],
                  "flatten_output": True, "parallel_nums": 2, "error_handle_mode": "terminated",
                  "start_node_id": "n_it2_start"}},
        {"id": "n_it2_start", "type": "iteration-start", "position": {"x": 40, "y": 160},
         "data": {}, "parentId": "n_it2"},
        {"id": "n_it2_cond", "type": "condition_branch", "position": {"x": 240, "y": 160}, "parentId": "n_it2",
         "data": {"label": "有内容才继续", "mode": "if_else", "logic": "AND",
                  "conditions": [{"variable": "n_it2.item", "operator": "is_not_empty",
                                  "value": "", "value_type": "string"}],
                  "true_label": "是", "false_label": "否"}},
        {"id": "n_it2_id", "type": "code_execute", "position": {"x": 480, "y": 160}, "parentId": "n_it2",
         "data": {"label": "提取文章ID", "code": read_code("code_extract_id.py"),
                  "variables": [{"name": "url", "value_selector": ["n_it2", "item"]}],
                  "timeout": 30,
                  "output_variables": [{"name": "article_id", "type": "String"}]}},
        {"id": "n_it2_http", "type": "http_request", "position": {"x": 720, "y": 160}, "parentId": "n_it2",
         "data": {"label": "拉取周报详情", "method": "GET",
                  "url": "https://ti.qianxin.com/alpha-api/v2/vuln/article-detail",
                  "headers": QAX_HEADERS,
                  "query_params": [{"key": "id", "value": "${n_it2_id.output.article_id}"}],
                  "body_type": "none", "timeout": 30, "ssl_verify": True}},
        {"id": "n_it2_parse", "type": "code_execute", "position": {"x": 960, "y": 160}, "parentId": "n_it2",
         "data": {"label": "解析周报详情", "code": read_code("code_detail_parse.py"),
                  "variables": [{"name": "resp", "value_selector": ["n_it2_http", "body"]},
                                {"name": "url", "value_selector": ["n_it2", "item"]}],
                  "timeout": 60,
                  "output_variables": [{"name": "title", "type": "String"}, {"name": "content", "type": "String"},
                                       {"name": "summary", "type": "String"}, {"name": "author", "type": "String"},
                                       {"name": "published_at", "type": "String"}, {"name": "url", "type": "String"}]}},
        {"id": "n_it2_format", "type": "code_execute", "position": {"x": 1200, "y": 160}, "parentId": "n_it2",
         "data": {"label": "格式化HTML邮件", "code": read_code("code_format.py"),
                  "variables": [{"name": "title", "value_selector": ["n_it2_parse", "output", "title"]},
                                {"name": "content", "value_selector": ["n_it2_parse", "output", "content"]},
                                {"name": "summary", "value_selector": ["n_it2_parse", "output", "summary"]},
                                {"name": "author", "value_selector": ["n_it2_parse", "output", "author"]},
                                {"name": "published_at", "value_selector": ["n_it2_parse", "output", "published_at"]},
                                {"name": "url", "value_selector": ["n_it2_parse", "output", "url"]}],
                  "timeout": 60,
                  "output_variables": [{"name": "message", "type": "String"},
                                       {"name": "report", "type": "String"}]}},
        {"id": "n_it2_save", "type": "tool", "position": {"x": 1520, "y": 100}, "parentId": "n_it2",
         "data": {"label": "登记已发送", "tool_name": "record_sent_url",
                  "parameters": {"url": "{{n_it2.item}}"}}},
        {"id": "n_it2_mail", "type": "send_notification", "position": {"x": 1520, "y": 300}, "parentId": "n_it2",
         "data": {"label": "发送周报邮件", "channel": "email", "severity": "info",
                  "smtp_host": "smtp.qq.com", "smtp_port": "465", "use_ssl": True,
                  "smtp_username": "995160976@qq.com", "smtp_password": "${env.auth_code}",
                  "from_email": "", "recipients": "3206116164@qq.com",
                  "subject": "【网络安全资讯周报】", "body": "${n_it2_format.output.report}",
                  "attachments": []}},
        # ── 收尾 ──────────────────────────────────────────────
        {"id": "n_end", "type": "end", "position": {"x": 1280, "y": 0},
         "data": {"label": "结束", "end_type": "success",
                  "output_variables": [{"name": "end", "value": "${env.end}"}]}},
    ]
    edges = [
        # 主链
        {"id": "e1", "source": "n_trig", "target": "n_list_http"},
        {"id": "e2", "source": "n_list_http", "target": "n_list_parse"},
        {"id": "e3", "source": "n_list_parse", "target": "n_it1"},
        {"id": "e4", "source": "n_it1", "target": "n_it2"},
        {"id": "e5", "source": "n_it2", "target": "n_end"},
        # 迭代 1 内部
        {"id": "e11", "source": "n_it1_start", "target": "n_it1_check"},
        {"id": "e12", "source": "n_it1_check", "target": "n_it1_match"},
        # 迭代 2 内部
        {"id": "e21", "source": "n_it2_start", "target": "n_it2_cond"},
        {"id": "e22", "source": "n_it2_cond", "target": "n_it2_id", "sourceHandle": "true"},
        {"id": "e23", "source": "n_it2_id", "target": "n_it2_http"},
        {"id": "e24", "source": "n_it2_http", "target": "n_it2_parse"},
        {"id": "e25", "source": "n_it2_parse", "target": "n_it2_format"},
        {"id": "e26", "source": "n_it2_format", "target": "n_it2_save"},
        {"id": "e27", "source": "n_it2_format", "target": "n_it2_mail"},
    ]
    return {"nodes": nodes, "edges": edges, "variables": []}


def main() -> None:
    print("API_BASE = %s" % API_BASE)
    graph = build_graph()
    created = api("POST", "/workflows", {
        "name": WF_NAME,
        "description": WF_DESCRIPTION,
        "graph_config": graph,
    })
    print("已创建工作流《%s》 id=%s" % (WF_NAME, created.get("id")))
    print("graph_config：%d 节点 / %d 边" % (len(graph["nodes"]), len(graph["edges"])))


if __name__ == "__main__":
    sys.exit(main())
