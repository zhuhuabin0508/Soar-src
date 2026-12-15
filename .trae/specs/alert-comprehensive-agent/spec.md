# 告警综合分析智能体（安全GPT分析）规格说明

## 1. 目标与边界

### 1.1 目标
新增「告警综合分析智能体」，告警入库后自动调用，对以下维度做只读综合分析：

- 告警字段：名称、等级、置信度、源/目的 IP/端口、方向、协议、阶段、ATT&CK、描述、建议等
- 资产：源/目的 IP 的资产归属、重要性、责任人、主机名/OS/网络权限
- 威胁情报：外网 IP 恶意判定、标签、严重度、置信度；内网 IP 情报
- 封禁情况：是否已封禁、封禁等级/时长/到期时间/违规次数、白名单命中
- 关联日志：XDR `getAlertInfo` 拉取的 request/response/packetData 等证据
- 结论：风险定性、分析过程、分节分析、总结、处置建议、举证信息、思维导图数据

展示形态参照 XDR「安全GPT分析」：

1. 顶部「GPT 研判分析思路如下」+ 最新分析时间
2. 「已深度思考（耗时 N 秒）」折叠区
3. 第一人称叙述
4. 源 IP → 目的 IP 流向卡片（归属地/端口/协议/结论）
5. 「告警分析」编号小节
6. 「总结」
7. 可折叠「举证信息」（资产、威胁情报、封禁状态、关联日志、请求/响应报文）
8. 思维导图式资产/基础信息/威胁情报/周期检测卡片

### 1.2 明确不做
- 不自动封禁、不调用任何写操作工具、不改变告警处置状态
- 不改动现有「Agent 分析」Tab 及其历史时间线
- 不删除旧工作流实例、旧分析台账数据

### 1.3 关键决策（已与用户确认）
- 新智能体**替代**现有「全部告警自动研判（仅分析）」工作流：启动时自动停用该触发规则，避免每条告警两次 LLM 调用
- 前端**新增**独立「安全GPT分析」Tab，保留原「Agent 分析」Tab

---

## 2. 数据模型

### 2.1 新表 `alert_agent_analyses`
文件：`backend/app/models/alert_agent_analysis.py`，并在 `backend/app/models/__init__.py` 注册。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | BigInteger PK autoincrement | 主键 |
| alert_id | BigInteger FK alert_events.id ON DELETE CASCADE, unique, index | 一条告警一条最新分析 |
| alert_uuid | String(128) index | 告警 uuid |
| status | String(16) index | pending/running/success/failed |
| trigger_source | String(32) | alert_ingested/manual |
| agent_id | Integer | 智能体 ID |
| model_name | String(128) | 模型名 |
| run_id | String(64) index | 关联 `event_analysis_runs.run_id` |
| result | JSON | 结构化分析结果（见第 3 节契约） |
| thinking | Text | 深度思考原文 |
| input_tokens / output_tokens | Integer | token 用量 |
| duration_ms | Integer | 耗时毫秒 |
| error_msg | Text | 失败原因 |
| started_at / finished_at | DateTime | 分析起止时间 |
| created_at / updated_at | DateTime | 记录时间 |

唯一约束：`UniqueConstraint("alert_id", name="uq_alert_agent_analysis_alert")`。

表由后端启动 `_init_db()` 的 `Base.metadata.create_all` 自动创建；不改旧表。

### 2.2 关联日志复用
- 复用 `alert_related_logs` 表，不新增日志表。
- 在 `backend/app/tasks/xdr_related_log_tasks.py` 提取单告警拉取函数：
  - `ensure_alert_related_log(db, alert) -> list[AlertRelatedLog]`
  - 已存在日志直接返回；XDR 告警无日志时同步调用 `_fetch_details(device, [uuid])`，落库并回填归属地；非 XDR 或设备不可用返回空列表，不阻断分析。
  - 批量任务 `enrich_xdr_alert_context` 复用同一落库/回填函数，避免逻辑分叉。

---

## 3. 智能体定义

### 3.1 代码托管文件
新增目录 `backend/app/core/alert_analyst/`：

- `prompt.py`
  - `AGENT_NAME = "告警综合分析智能体"`
  - `AGENT_DESCRIPTION`
  - `build_system_prompt()`
  - `prompt_version()`
  - `OUTPUT_CONTRACT`
- `ensure.py`
  - `DEFAULT_TOOLS = ["query_banned_ip", "get_threat_互联网_知道创宇ip_analysis", "get_threat_内网", "check_whitelist", "calculate_ban_duration", "search_assets"]`
  - `DEFAULT_ASSET_TYPES = ["host_asset", "network_segment"]`
  - `resolve_alert_analyst_agent(db, create=True)`
  - `ensure_alert_analyst_agent(db)`：启动幂等创建；`_managed_by="alert_analyst"` 标记的托管智能体在提示词指纹变化时刷新，手工修改不覆盖
  - 模型选择沿用 `_resolve_model_config_id` 规则：默认启用的 chat 模型
  - 参数：`temperature=0.2`、`max_tokens=4096`、`max_iterations=10`、`context_turns=2`、`enable_memory=False`、`engine="hermes"`、`output_mode="alert_comprehensive"`、`publish_status="published"`

### 3.2 输出模式
文件：`backend/app/platform/agent_runtime.py`

- 新增常量 `OUTPUT_MODE_ALERT_COMPREHENSIVE = "alert_comprehensive"`
- `resolve_output_mode` 白名单加入该值
- `invoke_agent` 的 `for_decision` 集合加入该值
- 新增 `adapt_alert_comprehensive(content) -> dict`
  - 复用 `_extract_json_object` 解析
  - 必填：`verdict`、`risk_level`、`thinking`、`narrative`、`sections`、`summary`、`evidence`、`mindmap`
  - `risk_level` 限定：严重/高危/中危/低危/信息
  - `sections` 必须为非空数组，元素为 `{title, content}`
  - `evidence`、`mindmap` 必须为对象
  - 缺失/非法抛 `AgentCallError`，由分析任务重试
  - 多余字段剥离
- `invoke_agent` 在该 output_mode 下返回 `AgentInvokeResult(decision=..., ...)`

### 3.3 输出契约
最终只输出一个 JSON 对象：

```json
{
  "verdict": "不超过 20 字的结论短语",
  "risk_level": "严重/高危/中危/低危/信息",
  "confidence": 0.86,
  "thinking": "深度思考过程，可分段",
  "narrative": "第一人称综合分析叙事，150-300 字",
  "sections": [
    {"title": "资产与暴露面分析", "content": "..."},
    {"title": "威胁情报与封禁状态分析", "content": "..."},
    {"title": "关联日志与行为链分析", "content": "..."}
  ],
  "summary": "总结，80-150 字",
  "recommendation": "仅建议、不执行的处置建议",
  "evidence": {
    "src": {"ip": "", "port": "", "scope": "外网IP/内网IP", "region": "", "asset": ""},
    "dst": {"ip": "", "port": "", "scope": "外网IP/内网IP", "region": "", "asset": ""},
    "asset": "资产分析结论",
    "threat_intel": "威胁情报结论",
    "ban_status": "封禁/白名单结论",
    "related_log": "关联日志结论"
  },
  "mindmap": {
    "asset": {
      "type": "", "os": "", "hostname": "", "name": "",
      "network_permission": "", "criticality": "", "ip": "", "owner": ""
    },
    "basic": {"direction": "", "verdict": ""},
    "threat_intel": {"result": ""},
    "periodic": {"result": ""}
  }
}
```

提示词强制：
- 必须调用 `query_banned_ip`、`check_whitelist`、`search_assets`（源/目的 IP 合并一次批量查询）、威胁情报工具
- 关联日志已由输入注入，必须引用实际 request/response/packetData 内容
- 数据缺失/工具失败必须写「该维度采集失败，需人工补充核查」，严禁编造
- 只读工具约束，不得声称已执行封禁

---

## 4. 后端分析任务

### 4.1 新文件 `backend/app/tasks/alert_analysis_tasks.py`
Celery 任务：`@celery_app.task(name="analyze_alert_comprehensive", bind=True)`

流程：

1. 读取 `AlertEvent`；不存在直接返回 `{"status": "not_found"}`。
2. 时效保护：`created_at` 超过 `ALERT_ANALYSIS_MAX_ALERT_AGE_MINUTES`（默认 30）且 `trigger_source=alert_ingested` 时跳过。
3. Upsert `alert_agent_analyses`：
   - 已有 `running` 且 `started_at` 在 10 分钟内 → 跳过（并发去重）
   - 已有 `success` 且 `finished_at >= alert.created_at` 且来源为自动 → 跳过
   - 否则重置为 `running`、清空 error、记录 started_at
4. `ensure_alert_related_log(db, alert)` 补齐关联日志。
5. 构建输入 `alert_context`：
   - 告警核心字段（不含超大 `raw_data`，`description/recommendation` 截断）
   - `related_logs`：最多 3 条，逐条提取 `logIds/requestHead/requestBody/responseHead/responseBody/packetData/gptResult/srcIpInfos/dstIpInfos` 等；单条 ≤ 12000 字符，总 ≤ 24000 字符
   - `related_log_count`、`analysis_time`
6. 关闭 DB 会话，`resolve_alert_analyst_agent` 取智能体；`analysis_ledger.start_run(event_id, alert_uuid, agent_id, model_name, trigger_source="alert_comprehensive")`。
7. `asyncio.run(invoke_agent(...))`，`output_mode=OUTPUT_MODE_ALERT_COMPREHENSIVE`，`channel="alert_analysis"`，`session_id=f"alert-analysis-{alert_id}"`；内部最多 2 次尝试。
8. 成功：写 `result`、`thinking`、token、耗时、status=success、finished_at；`finish_run` 写结论摘要/置信度。
9. 失败：status=failed、error_msg；`finish_run(status="failed")`；不抛到 Celery（避免无限重试）。
10. 所有异常仅记录日志，不影响告警入库。

`channel="alert_analysis"` 需加入 `agent_runtime._LINKAGE_CHANNELS`，长耗时调用期间释放主池连接。

### 4.2 任务注册
- `backend/app/tasks/__init__.py` 显式导入 `alert_analysis_tasks`，确保 Celery autodiscover 能注册任务（若现有 autodiscover 已覆盖则保持最小改动）。

---

## 5. 自动触发与旧链路下线

### 5.1 告警入库触发
文件：`backend/app/workflow/trigger.py`

`publish_alert_ingested(fields)` 末尾追加：

```python
if settings.ALERT_COMPREHENSIVE_AUTO_ENABLED:
    try:
        from app.tasks.alert_analysis_tasks import analyze_alert_comprehensive
        analyze_alert_comprehensive.delay(fields.get("id"))
    except Exception:
        logger.exception("告警综合分析任务投递失败（不影响入库）")
```

- 保留原进程内事件队列，兼容其他触发规则
- 投递失败只记日志

### 5.2 停用旧「仅分析」规则
文件：`backend/app/workflow/trigger.py`

新增：

```python
LEGACY_ANALYSIS_RULE_NAME = "全部告警自动研判（仅分析）"

def disable_legacy_analysis_rule(db) -> int:
    # 将同名且 enabled 的规则置为 disabled，返回变更条数
```

在 `backend/app/main.py` lifespan 的智能体 ensure 之后调用一次，记录日志。

### 5.3 配置
文件：`backend/app/config.py`

- `ALERT_ANALYST_AGENT_ID: int = 0`（0=按名称解析/自动创建）
- `ALERT_COMPREHENSIVE_AUTO_ENABLED: bool = True`
- `ALERT_ANALYSIS_MAX_ALERT_AGE_MINUTES: int = 30`
- `ALERT_ANALYSIS_DEDUP_MINUTES: int = 10`

---

## 6. API

文件：`backend/app/api/v1/alerts.py`

### 6.1 详情返回
`GET /alerts/{alert_id}` 增加：

```json
"agent_analysis": {
  "id": 1,
  "status": "success",
  "trigger_source": "alert_ingested",
  "agent_id": 88,
  "model_name": "glm-4",
  "run_id": "…",
  "result": { ... },
  "thinking": "…",
  "input_tokens": 1234,
  "output_tokens": 567,
  "duration_ms": 42000,
  "error_msg": null,
  "started_at": "2026-12-04 10:00:00",
  "finished_at": "2026-12-04 10:00:42"
}
```

无记录时 `agent_analysis=null`。

### 6.2 轮询接口
`GET /alerts/{alert_id}/agent-analysis`，权限 `alert:view`，返回同上结构；无记录返回 `{"status": "none"}`。

### 6.3 手动重跑
`POST /alerts/{alert_id}/agent-analysis`，权限 `alert:view`：

- 投递 `analyze_alert_comprehensive.delay(alert_id, trigger_source="manual")`
- 返回 `{"status": "queued", "alert_id": alert_id}`
- 告警不存在返回 404

---

## 7. 前端

文件：`frontend/src/api/alert.js`

```js
agentAnalysis: (id) => request(`/alerts/${id}/agent-analysis`),
analyzeAgent: (id) => request(`/alerts/${id}/agent-analysis`, { method: 'POST' }),
```

文件：`frontend/src/pages/AlertDetailDrawer.jsx`

### 7.1 Tab
在 `TABS` 中新增（放在「进程链」之后、「Agent 分析」之前）：

```js
{ key: 'gpt', label: '安全GPT分析', icon: Sparkles }
```

导入 `Sparkles`（lucide-react）。

### 7.2 数据加载
- `gptAnalysis`、`gptLoading`、`gptTriggering` 状态
- `loadGptAnalysis()` 调 `alertApi.agentAnalysis(alertId)`
- 切到 `gpt` Tab 时加载
- 状态为 `pending/running` 时每 5 秒轮询，最多 60 次，组件卸载/告警切换时清除
- `triggerGptAnalysis()` 调 `alertApi.analyzeAgent` 后立即轮询

### 7.3 渲染结构
1. 空态：说明文案 + 「立即分析」按钮
2. 分析中：加载图标 + 「智能体正在综合分析资产、威胁情报、封禁状态与关联日志」
3. 失败：错误信息 + 「重新分析」
4. 成功：
   - 头部「GPT 研判分析思路如下」+ `finished_at` + 耗时
   - `<details>`「已深度思考（耗时 N 秒）」展开显示 `thinking`（`whitespace-pre-wrap`）
   - `narrative` 段落
   - `FlowIpCard`：`evidence.src` → `evidence.dst`，中间箭头 + `verdict` 徽标；展示 IP、端口、内外网、归属地、资产
   - 「告警分析」编号卡片：`sections[]`
   - 「总结」卡片：`summary`
   - 「处置建议」卡片：`recommendation`（仅建议）
   - `<details>`「举证信息」：资产 / 威胁情报 / 封禁状态 / 关联日志 四张卡片 + `detail.related_logs` 的请求/响应报文（复用 `CodeBlock`，默认折叠）
   - 思维导图卡片：`mindmap.asset`（资产类型/OS/主机名/资产名称/网络权限/重要程度/IP/责任人）、`mindmap.basic`（攻击方向/研判结论）、`mindmap.threat_intel`、`mindmap.periodic`；使用现有 `GraphNode`/`GraphConnector` 风格做左右分支 + 中心节点
5. 所有字段缺失显示「未知」，不渲染空卡片

### 7.4 样式约束
- 复用现有 Badge/Button/卡片/代码块样式与 `AGENT_VERDICT_TONE`
- 不引入新依赖
- 保持抽屉滚动行为不变

---

## 8. 验证

1. 后端重启后确认：
   - `agents` 表存在「告警综合分析智能体」，`output_mode=alert_comprehensive`
   - `workflow_trigger_rules` 中「全部告警自动研判（仅分析）」status=disabled
   - `alert_agent_analyses` 表已创建
2. 取最近一条告警 ID，调用 `POST /api/v1/alerts/{id}/agent-analysis`
3. 等待 worker 完成，确认：
   - `GET /api/v1/alerts/{id}` 的 `agent_analysis.status=success`
   - `result` 包含 verdict/narrative/sections/summary/evidence/mindmap
   - `thinking` 非空，token 用量落库
4. 新告警入库自动触发：模拟或等待一条新告警，确认 workers 日志出现 `analyze_alert_comprehensive` 且无需手动调用
5. 前端 `npm run build` 成功；页面「安全GPT分析」Tab 可加载、轮询、重跑，XDR 样式各区块正常展示
6. 回归：原「Agent 分析」Tab、关联日志抽屉、告警字段/进程链/处置记录不受影响

---

## 9. 风险与回滚

- **重复分析**：唯一键 + running 去重 + success 去重，避免重复消耗 token
- **关联日志缺失**：同步拉取失败时仍分析告警字段，并在结论中标注缺失
- **模型输出不合契约**：适配器校验失败 → 任务内重试 2 次 → 失败状态可在 UI 重跑
- **旧规则未停用**：`disable_legacy_analysis_rule` 启动幂等执行；手工恢复规则会恢复旧链路
- **回滚**：设置 `ALERT_COMPREHENSIVE_AUTO_ENABLED=false` 停止自动分析，手工把旧规则 status 改回 enabled；新表可保留不影响旧功能

---

## 10. 涉及文件清单

后端：
- 新增 `backend/app/core/alert_analyst/__init__.py`
- 新增 `backend/app/core/alert_analyst/prompt.py`
- 新增 `backend/app/core/alert_analyst/ensure.py`
- 新增 `backend/app/models/alert_agent_analysis.py`
- 新增 `backend/app/tasks/alert_analysis_tasks.py`
- 修改 `backend/app/models/__init__.py`
- 修改 `backend/app/platform/agent_runtime.py`
- 修改 `backend/app/tasks/xdr_related_log_tasks.py`
- 修改 `backend/app/tasks/__init__.py`
- 修改 `backend/app/workflow/trigger.py`
- 修改 `backend/app/main.py`
- 修改 `backend/app/config.py`
- 修改 `backend/app/api/v1/alerts.py`

前端：
- 修改 `frontend/src/api/alert.js`
- 修改 `frontend/src/pages/AlertDetailDrawer.jsx`

---

## 11. 审批

本规格需用户确认后进入实现。确认点：

1. 新智能体替代旧「全部告警自动研判（仅分析）」并自动停用旧规则
2. 新增「安全GPT分析」Tab，保留原「Agent 分析」Tab
3. 输出契约与 XDR 样式区块按第 3、7 节执行
