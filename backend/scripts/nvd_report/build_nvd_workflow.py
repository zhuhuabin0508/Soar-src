"""用平台 API 创建/更新工作流《NVD 漏洞资讯聚合》。

用法（WSL / 任意能访问平台 API 的环境）：
    API_TOKEN=<登录 token> [API_BASE=http://127.0.0.1:8001/api/v1] python build_nvd_workflow.py

流程：
1) GET /workflows 找同名「NVD 漏洞资讯聚合」：有 → PUT 更新 graph_config；没有 → POST 新建再 PUT；
2) 从工作流 48 reveal 四个环境变量（smtp_server/smtp_port/sender/auth_code），
   PUT 写入本工作流（发送节点密码用 ${env.auth_code}）；
3) PATCH /status 发布（自动 enabled=true）；
4) GET 确认并打印 id / status / enabled。

本脚本只做编排，不执行工作流。节点 data 字段写法参照 wf48_graph_reference.json。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

WF_NAME = "NVD 漏洞资讯聚合"
WF_DESCRIPTION = "国外 NVD 漏洞资讯聚合：CVSS≥7.0 高危漏洞，URL+CVE 去重，每 2 小时汇总一封邮件"
SOURCE_WF_ID = 48  # 环境变量（SMTP 配置）来源工作流
ENV_VAR_NAMES = ["smtp_server", "smtp_port", "sender", "auth_code"]

API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8001/api/v1").rstrip("/")
API_TOKEN = os.environ.get("API_TOKEN", "")

SCRIPT_DIR = Path(__file__).resolve().parent


def api(method: str, path: str, body: dict | None = None, *, ok_not_found: bool = False):
    """调平台 API（Bearer 鉴权，JSON in/out）。HTTP 错误直接抛 SystemExit 带 detail。"""
    if not API_TOKEN:
        raise SystemExit("缺少 API_TOKEN 环境变量（必填）")
    url = API_BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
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
        if ok_not_found and e.code == 404:
            return None
        raise SystemExit("API %s %s 失败 HTTP %s: %s" % (method, path, e.code, detail))
    except urllib.error.URLError as e:
        raise SystemExit("API %s %s 连接失败: %s" % (method, path, e))


def read_code(filename: str) -> str:
    """读同目录代码节点源码，嵌入 graph_config。"""
    return (SCRIPT_DIR / filename).read_text(encoding="utf-8")


def build_graph() -> dict:
    """组装 graph_config（节点 data 字段写法照 wf48_graph_reference.json）。"""
    nodes = [
        # ── 主链 ──────────────────────────────────────────────
        {"id": "n_trig", "type": "schedule_trigger", "position": {"x": 0, "y": 0},
         "data": {"label": "定时触发器", "cron": "0 */2 * * *", "timezone": "Asia/Shanghai"}},
        {"id": "n_time", "type": "code_execute", "position": {"x": 240, "y": 0},
         "data": {"label": "计算时间窗口", "code": read_code("code_time_window.py"), "variables": [],
                  "timeout": 30,
                  "output_variables": [{"name": "start", "type": "String"}, {"name": "end", "type": "String"}]}},
        {"id": "n_http", "type": "http_request", "position": {"x": 480, "y": 0},
         "data": {"label": "拉取 NVD 漏洞", "method": "GET",
                  "url": "https://services.nvd.nist.gov/rest/json/cves/2.0",
                  "headers": [{"key": "Accept", "value": "application/json"}],
                  "query_params": [
                      {"key": "lastModStartDate", "value": "${n_time.output.start}"},
                      {"key": "lastModEndDate", "value": "${n_time.output.end}"},
                      {"key": "resultsPerPage", "value": "2000"},
                  ],
                  "body_type": "none", "timeout": 120, "retry": 1, "ssl_verify": True}},
        {"id": "n_parse", "type": "code_execute", "position": {"x": 720, "y": 0},
         "data": {"label": "解析高危漏洞", "code": read_code("code_parse_items.py"),
                  "variables": [{"name": "body", "value_selector": ["n_http", "body"]}],
                  "timeout": 60,
                  "output_variables": [{"name": "items", "type": "Array"}, {"name": "count", "type": "Number"},
                                       {"name": "message", "type": "String"}]}},
        {"id": "n_cond", "type": "condition_branch", "position": {"x": 960, "y": 0},
         "data": {"label": "有漏洞才继续", "mode": "if_else", "logic": "AND",
                  "conditions": [{"variable": "n_parse.output.items", "operator": "is_not_empty",
                                  "value": "", "value_type": "array"}],
                  "true_label": "是", "false_label": "否"}},
        # ── 迭代 1：逐个查重 ─────────────────────────────────
        {"id": "n_it1", "type": "iteration", "position": {"x": 1200, "y": 0},
         "data": {"label": "逐个查重", "iterator_selector": ["n_parse", "output", "items"],
                  "output_selector": ["n_it1_flt", "output", "result"],
                  "flatten_output": True, "parallel_nums": 2, "error_handle_mode": "terminated",
                  "start_node_id": "n_it1_start"}},
        {"id": "n_it1_start", "type": "iteration-start", "position": {"x": 40, "y": 120},
         "data": {}, "parentId": "n_it1"},
        {"id": "n_it1_chk", "type": "tool", "position": {"x": 280, "y": 120}, "parentId": "n_it1",
         "data": {"label": "查是否已发送", "tool_name": "check_sent_url",
                  "parameters": {"url": "{{n_it1.item.url}}"}}},
        {"id": "n_it1_flt", "type": "code_execute", "position": {"x": 520, "y": 120}, "parentId": "n_it1",
         "data": {"label": "过滤已发送", "code": read_code("code_filter_sent.py"),
                  "variables": [{"name": "exists", "value_selector": ["n_it1_chk", "exists"]},
                                {"name": "item", "value_selector": ["n_it1", "item"]}],
                  "timeout": 30,
                  "output_variables": [{"name": "result", "type": "String"}]}},
        # ── 迭代 2：生成卡片并登记 ───────────────────────────
        {"id": "n_it2", "type": "iteration", "position": {"x": 1480, "y": 0},
         "data": {"label": "生成漏洞卡片", "iterator_selector": ["n_it1", "output"],
                  "output_selector": ["n_it2_card", "output", "report"],
                  "flatten_output": True, "parallel_nums": 2, "error_handle_mode": "terminated",
                  "start_node_id": "n_it2_start"}},
        {"id": "n_it2_start", "type": "iteration-start", "position": {"x": 40, "y": 120},
         "data": {}, "parentId": "n_it2"},
        {"id": "n_it2_cond", "type": "condition_branch", "position": {"x": 280, "y": 120}, "parentId": "n_it2",
         "data": {"label": "有内容才做卡片", "mode": "if_else", "logic": "AND",
                  "conditions": [{"variable": "n_it2.item", "operator": "is_not_empty",
                                  "value": "", "value_type": "string"}],
                  "true_label": "是", "false_label": "否"}},
        {"id": "n_it2_card", "type": "code_execute", "position": {"x": 520, "y": 120}, "parentId": "n_it2",
         "data": {"label": "生成 HTML 卡片", "code": read_code("code_card.py"),
                  "variables": [{"name": "item_json", "value_selector": ["n_it2", "item"]}],
                  "timeout": 30,
                  "output_variables": [{"name": "report", "type": "String"}, {"name": "url", "type": "String"}]}},
        {"id": "n_it2_rec", "type": "tool", "position": {"x": 760, "y": 120}, "parentId": "n_it2",
         "data": {"label": "登记已发送", "tool_name": "record_sent_url",
                  "parameters": {"url": "{{n_it2_card.output.url}}"}}},
        # ── 汇总发信收尾 ──────────────────────────────────────
        {"id": "n_sum", "type": "code_execute", "position": {"x": 1780, "y": 0},
         "data": {"label": "汇总邮件", "code": read_code("code_summary.py"),
                  "variables": [{"name": "reports", "value_selector": ["n_it2", "output"]}],
                  "timeout": 60,
                  "output_variables": [{"name": "html", "type": "String"}, {"name": "subject", "type": "String"},
                                       {"name": "count", "type": "Number"}]}},
        {"id": "n_mail", "type": "send_notification", "position": {"x": 2020, "y": 0},
         "data": {"label": "发送汇总邮件", "channel": "email", "severity": "info",
                  "smtp_host": "smtp.qq.com", "smtp_port": "465", "use_ssl": True,
                  "smtp_username": "995160976@qq.com", "smtp_password": "${env.auth_code}",
                  "from_email": "", "recipients": "3206116164@qq.com",
                  "subject": "${n_sum.output.subject}", "body": "${n_sum.output.html}", "attachments": []}},
        {"id": "n_end", "type": "end", "position": {"x": 2260, "y": 0},
         "data": {"label": "结束", "end_type": "success",
                  "output_variables": [{"name": "end", "value": "完成"}]}},
    ]
    edges = [
        {"id": "e1", "source": "n_trig", "target": "n_time"},
        {"id": "e2", "source": "n_time", "target": "n_http"},
        {"id": "e3", "source": "n_http", "target": "n_parse"},
        {"id": "e4", "source": "n_parse", "target": "n_cond"},
        {"id": "e5", "source": "n_cond", "target": "n_it1", "sourceHandle": "true"},
        {"id": "e6", "source": "n_cond", "target": "n_end", "sourceHandle": "false"},
        {"id": "e7", "source": "n_it1", "target": "n_it2"},
        {"id": "e8", "source": "n_it2", "target": "n_sum"},
        {"id": "e9", "source": "n_sum", "target": "n_mail"},
        {"id": "e10", "source": "n_mail", "target": "n_end"},
        # 迭代 1 内部
        {"id": "e11", "source": "n_it1_start", "target": "n_it1_chk"},
        {"id": "e12", "source": "n_it1_chk", "target": "n_it1_flt"},
        # 迭代 2 内部
        {"id": "e21", "source": "n_it2_start", "target": "n_it2_cond"},
        {"id": "e22", "source": "n_it2_cond", "target": "n_it2_card", "sourceHandle": "true"},
        {"id": "e23", "source": "n_it2_card", "target": "n_it2_rec"},
    ]
    return {"nodes": nodes, "edges": edges, "variables": []}


def find_workflow_by_name() -> dict | None:
    """GET /workflows 找同名工作流。"""
    items = api("GET", "/workflows")
    for wf in items or []:
        if wf.get("name") == WF_NAME:
            return wf
    return None


def main() -> None:
    print("API_BASE = %s" % API_BASE)

    # 1) 找 / 建工作流
    existing = find_workflow_by_name()
    if existing is not None:
        wf_id = existing["id"]
        print("找到已有工作流《%s》 id=%s，更新 graph_config" % (WF_NAME, wf_id))
    else:
        created = api("POST", "/workflows", {
            "name": WF_NAME,
            "description": WF_DESCRIPTION,
            "graph_config": {"nodes": [], "edges": [], "variables": []},
        })
        wf_id = created["id"]
        print("新建工作流《%s》 id=%s" % (WF_NAME, wf_id))

    # 2) 写 graph_config
    graph = build_graph()
    api("PUT", "/workflows/%s" % wf_id, {"graph_config": graph})
    print("graph_config 已写入：%d 节点 / %d 边" % (len(graph["nodes"]), len(graph["edges"])))

    # 3) 从工作流 48 reveal 环境变量并写入本工作流
    src_list = api("GET", "/workflows/%s/env-vars" % SOURCE_WF_ID)
    src_names = {it.get("name") for it in (src_list or {}).get("items", [])}
    items = []
    for name in ENV_VAR_NAMES:
        if name not in src_names:
            print("警告：工作流 %s 缺少环境变量 %s，跳过" % (SOURCE_WF_ID, name))
            continue
        revealed = api("POST", "/workflows/%s/env-vars/reveal" % SOURCE_WF_ID, {"name": name})
        items.append({"name": name, "description": "NVD 漏洞通告邮件配置", "value": revealed.get("value") or ""})
    if not items:
        raise SystemExit("未能从工作流 %s 获取任何环境变量，中止（发送节点将无法解析 ${env.auth_code}）" % SOURCE_WF_ID)
    api("PUT", "/workflows/%s/env-vars" % wf_id, {"items": items})
    print("环境变量已写入：%s" % ", ".join(it["name"] for it in items))

    # 4) 发布（PATCH /status published 自动 enabled=true）
    api("PATCH", "/workflows/%s/status" % wf_id, {"status": "published"})
    print("已发布并启用")

    # 5) 确认
    final = api("GET", "/workflows/%s" % wf_id)
    print("完成：workflow id=%s status=%s enabled=%s" % (
        final.get("id"), final.get("status"), final.get("enabled")))


if __name__ == "__main__":
    sys.exit(main())
