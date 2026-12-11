# 告警综合分析智能体（安全GPT分析）任务清单

> 规格：`.trae/specs/alert-comprehensive-agent/spec.md`  
> 执行顺序按编号；每完成一项勾选并做对应验证。

## 阶段 A：智能体与运行时

- [x] A1. 新增 `backend/app/core/alert_analyst/__init__.py`、`prompt.py`
  - 定义 `AGENT_NAME="告警综合分析智能体"`、`AGENT_DESCRIPTION`
  - `build_system_prompt()`：角色、输入说明、只读工具约束、5 维分析步骤、JSON 输出契约、示例
  - `prompt_version()`：提示词 SHA256 前 16 位
  - `OUTPUT_CONTRACT`：供任务层透传输出要求
- [x] A2. 新增 `backend/app/core/alert_analyst/ensure.py`
  - `DEFAULT_TOOLS`：query_banned_ip / get_threat_互联网_知道创宇ip_analysis / get_threat_内网 / check_whitelist / calculate_ban_duration / search_assets
  - `DEFAULT_ASSET_TYPES=["host_asset","network_segment"]`
  - `resolve_alert_analyst_agent(db, create=True)`：`ALERT_ANALYST_AGENT_ID` → 名称 → 加锁创建
  - `ensure_alert_analyst_agent(db)`：启动幂等 + `_managed_by="alert_analyst"` 提示词指纹同步
  - 创建参数：output_mode=`alert_comprehensive`、max_tokens=4096、max_iterations=10、engine=hermes、published
- [x] A3. 修改 `backend/app/platform/agent_runtime.py`
  - 新增 `OUTPUT_MODE_ALERT_COMPREHENSIVE="alert_comprehensive"`
  - `resolve_output_mode` 白名单加入
  - `invoke_agent` 的 `for_decision` 集合加入
  - 新增 `adapt_alert_comprehensive(content)`
  - `invoke_agent` 返回对应 `decision`
  - `_LINKAGE_CHANNELS` 加入 `"alert_analysis"`
- [x] A4. 修改 `backend/app/config.py`
  - `ALERT_ANALYST_AGENT_ID: int = 0`
  - `ALERT_COMPREHENSIVE_AUTO_ENABLED: bool = True`
  - `ALERT_ANALYSIS_MAX_ALERT_AGE_MINUTES: int = 30`
  - `ALERT_ANALYSIS_DEDUP_MINUTES: int = 10`

## 阶段 B：数据模型与关联日志

- [x] B1. 新增 `backend/app/models/alert_agent_analysis.py`
  - 表 `alert_agent_analyses`，字段与唯一约束按规格 2.1
  - `result` 使用 PostgreSQL JSON
- [x] B2. 修改 `backend/app/models/__init__.py`
  - import 并加入 `__all__`
- [x] B3. 修改 `backend/app/tasks/xdr_related_log_tasks.py`
  - 提取 `_persist_detail(db, alert_id, uuid, item, src_ip_raw, dst_ip_raw)`：归属地回填 + 日志落库
  - 批量任务改为调用 `_persist_detail`
  - 新增 `ensure_alert_related_log(db, alert)`：已有日志直接返回；XDR 无日志时同步拉取单条详情并落库；非 XDR/设备缺失返回 `[]`

## 阶段 C：分析任务与触发

- [x] C1. 新增 `backend/app/tasks/alert_analysis_tasks.py`
  - `analyze_alert_comprehensive(self, alert_id, trigger_source="alert_ingested")`
  - 时效保护、running/success 去重、upsert 分析行
  - 关联日志补齐
  - 构建 alert_context + related_logs（单条/总长截断）
  - `start_run` → `invoke_agent(output_mode=alert_comprehensive, channel="alert_analysis")` → 2 次尝试
  - 成功/失败落库 + `finish_run`
  - 不向 Celery 抛异常
- [x] C2. 修改 `backend/app/tasks/__init__.py`
  - 显式导入 `alert_analysis_tasks`，确保任务注册
- [x] C3. 修改 `backend/app/workflow/trigger.py`
  - `publish_alert_ingested` 末尾投递 `analyze_alert_comprehensive.delay`
  - 新增 `LEGACY_ANALYSIS_RULE_NAME` 与 `disable_legacy_analysis_rule(db)`
  - 投递失败只记日志
- [x] C4. 修改 `backend/app/main.py`
  - lifespan 中调用 `ensure_alert_analyst_agent(db)`
  - lifespan 中调用 `disable_legacy_analysis_rule(db)` 并记录变更条数

## 阶段 D：API

- [x] D1. 修改 `backend/app/api/v1/alerts.py`
  - 新增 `_serialize_agent_analysis(row)` 辅助函数
  - `GET /alerts/{id}` 返回 `agent_analysis`
  - 新增 `GET /alerts/{id}/agent-analysis`（权限 alert:view）
  - 新增 `POST /alerts/{id}/agent-analysis`（权限 alert:view，投递 manual 任务）
  - 404 处理

## 阶段 E：前端

- [x] E1. 修改 `frontend/src/api/alert.js`
  - `agentAnalysis(id)` GET
  - `analyzeAgent(id)` POST
- [x] E2. 修改 `frontend/src/pages/AlertDetailDrawer.jsx`
  - TABS 新增 `gpt`「安全GPT分析」，导入 `Sparkles`
  - 状态与加载：`gptAnalysis/gptLoading/gptTriggering`、切 Tab 加载、running 轮询 5s×60、卸载清理
  - 空态/分析中/失败/成功四态
  - 成功渲染：思路头部、深度思考折叠、叙事、源→目的流向卡片、编号告警分析、总结、处置建议、举证信息折叠（资产/情报/封禁/日志/请求响应报文）、思维导图卡片
  - 复用现有 Badge/Button/CodeBlock/GraphNode/GraphConnector/AGENT_VERDICT_TONE
  - 不改原「Agent 分析」Tab

## 阶段 F：验证与交付

- [x] F1. 重启后端/worker/beat，确认建表、智能体、旧规则状态
  - `agents` 存在「告警综合分析智能体」
  - `workflow_trigger_rules` 旧「仅分析」规则 disabled
  - `alert_agent_analyses` 表存在
- [x] F2. 用最近一条告警手动触发 `POST /alerts/{id}/agent-analysis`，检查行状态与 result/thinking/token
- [x] F3. 验证自动触发：新告警入库后 worker 日志出现 `analyze_alert_comprehensive`，无重复分析
- [x] F4. `cd frontend && npm run build` 成功，检查「安全GPT分析」Tab 各区块与轮询/重跑
- [x] F5. 回归原「Agent 分析」、关联日志抽屉、告警字段/进程链/处置记录
- [x] F6. 记录最终变更与验证结果，提交给用户

## 验证结果（2026-12-04）

- 新表 `alert_agent_analyses` 已创建；智能体 id=56「告警综合分析智能体」，`output_mode=alert_comprehensive`
- 旧规则「全部告警自动研判（仅分析）」已自动置为 `disabled`
- 手动触发告警 22445：`success`，input/output tokens=9694/2078，耗时约 120s，关联日志报文已进入分析结论
- 自动触发告警 22446/22447/22459-22466 等：`trigger_source=alert_ingested`，均成功落库
- 五维证据抽查（22462）：资产、威胁情报、封禁状态、关联日志、告警字段均有结论；情报接口失败时明确标注「需人工补充核查」
- `GET /alerts/{id}` 返回 `agent_analysis`；`GET/POST /alerts/{id}/agent-analysis` 可用
- `npm run build` 成功，Nginx 已引用最新 `index-JrBGLPFU.js`；原「Agent 分析」Tab 已过滤综合分析 run，避免旧卡片误读
