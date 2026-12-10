# 统一资产审核修复任务清单

关联报告：`.trae/specs/unified-assets-audit/spec.md`

## 实现进度（2026-12-01，分支 `feature/unified-assets`）

| Task | 状态 | 备注 |
|------|------|------|
| 1–3 P0 | ✅ | 代码+单测（部分集成测待补） |
| 4–5 P1 | ✅ | dry-run/异常透出 |
| 6 | ⚠️ | 500 批 flush、`peak_rss_mb`；无 10 万分片 |
| 7–8 | ✅ | 椒图触发、建表校验 |
| 9–10 | ⚠️ | 置信度、列表瘦字段；无 unified 表 trgm |
| 11 | ⚠️ | M6 查询 501；策略 PUT/POST 501 |
| 12 | ⚠️ | 白名单、`device_ids`、操作人审计、CIDR/脏 IP |
| 13 | ⚠️ | `test_unified_asset_api.py` 已加 |
| 14 | ❌ | 干净库 dry-run → real → 二次 real 待填 `rehearsal.md` |
| 15–16 P0 | ✅ | UA-25/26/30：`normalize_mac`、`_build_ambiguous_keys`、EIP 禁 name |
| 17 P1 | ✅ | UA-27：临时 ID + 500 批 flush + link ID 映射 |
| 18–20 P2 | ❌ | 异步审计、trgm/防抖、PG 集成测 |
| M3–M5/M8/MV | ❌ | 见主方案里程碑 |

## 审批门禁

- 当前阶段：一审 P0/P1 已落地；二审 P0（Task 15–16）与 UA-27 批写已落地，**待干净库演练（Task 14）** 后方可首次 real 归集。
- Task 1–8 + 15–17 完成前执行的 real 归集数据不可作验收基线。
- 修复分支：`feature/unified-assets`（与实现一致）。

## Task 1：修复青藤 MAC 提取（P0 / UA-01）

依赖：无

修改文件：
- `backend/app/core/unified_asset/sources.py`
  - `extract_mac_from_raw()`：新增 JSON 字符串兼容，`network_cards` 为 `str` 时先 `json.loads`，解析失败返回空。
  - `_from_qingteng()`：MAC 提取改为 `extract_mac_from_raw({"network_cards": row.network_cards}, "qingteng_host")`。
- `backend/tests/test_unified_asset_sources.py`
  - 新增 `network_cards` 为 JSON 字符串的用例。
  - 新增 `network_cards` 为空、非法字符串的用例。

验证：
```bash
docker exec -w /app soar-backend-dev python -m pytest tests/test_unified_asset_sources.py -q
```
数据核对 SQL：
```sql
-- 归集后，抽查有网卡的青藤主机对应 link 的 raw_snapshot
select raw_snapshot->>'mac'
from unified_asset_links
where source_type = 'qingteng_host' and raw_snapshot->>'mac' <> ''
limit 10;
```

验收：至少 10 条青藤 link 的 `raw_snapshot.mac` 非空；单测通过。

## Task 2：修复重复 IP 误合并（P0 / UA-02）

依赖：Task 1（MAC 可用后，MAC 优先可显著降低 IP 依赖）

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - 新增 `_ambiguous_ips(db, source_types, device_ids)`：按来源统计 IP 基数，返回 `count > 1` 的 `(source_type, ip)` 集合；查询使用 `group by`，不要加载全表。
  - `_MatchIndex.candidates_ip()`：接收 `ambiguous` 集合，跳过非唯一 IP。
  - 主匹配循环：IP 候选必须恰好 1 个，否则继续尝试 `name`。
  - `name` 候选也必须恰好 1 个，否则新建资产并计入 `conflicts`。
  - `stats` 增加 `ip_ambiguous_skipped`、`name_ambiguous_skipped`。
- `backend/tests/test_unified_asset_reconcile.py`（新增）
  - 3 条不同 `source_id`、相同 IP 的天擎记录，不得全部指向 1 个资产。
  - 唯一 IP 的正常合并仍生效。

验证：
- dry-run 统计：`created` 接近 25,322，而非 6,184。
- SQL：
```sql
select max(cnt) from (
  select asset_id, count(*) cnt
  from unified_asset_links
  where source_type = 'tianqing_endpoint' and is_active
  group by asset_id
) t;
```
验收：单 IP 对应资产不超过可配置阈值（建议默认 50），且 `192.168.34.163` 不再形成 3,586 条 link 的单一资产。

## Task 3：在线状态与动态字段回写（P0 / UA-03）

依赖：无

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - 新增 `_refresh_dynamic(asset, rec)`，仅对 `qingteng_host/tianqing_endpoint/jiaotu_host` 生效率。
  - `status` 仅接受 `online/offline`，`unknown` 不覆盖已知值。
  - `last_online_time` 取较大值（格式已确认 `YYYY-MM-DD HH:MM:SS`）。
  - `agent_version` 非空即更新。
  - 在 `_fill_empty` 之后调用。
- `backend/tests/test_unified_asset_reconcile.py`
  - unknown → online → offline 状态迁移。
  - 较旧来源不得覆盖较新状态。

验证：归集后 `/unified-assets/overview` 的 `online + offline > 0`；详情 `last_online_time` 随来源更新。

## Task 4：dry-run 隔离与统计修正（P1 / UA-04）

依赖：Task 2（统计口径稳定后再校验）

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - dry-run 新建资产分配临时负数 ID 并 `index.register(asset)`，不加入会话。
  - dry-run 结束统一 `db.rollback()`（或 `db.expunge_all()`），确保会话无脏对象。
- `backend/app/core/unified_asset/trigger.py`
  - dry-run 分支改用独立 `SessionLocal()`，`finally` 关闭。
- `backend/tests/test_unified_asset_reconcile.py`
  - dry-run 前后表行数不变。
  - dry-run `created` 与真实执行 `created` 一致。

验证：连续两次 dry-run，第二次 `created` 为 0（假设来源数据未变）。

## Task 5：异常可见与任务失败（P1 / UA-05）

依赖：无

修改文件：
- `backend/app/tasks/unified_asset_tasks.py`
  - 捕获异常后写 run 失败，再 `raise`，让 Celery 标记 FAILURE。
- `backend/app/core/unified_asset/reconcile.py`
  - 保留 `status=failed` 返回，但增加 `raise_on_error` 参数，任务与同步 API 使用 `True`。
- `backend/app/api/v1/unified_asset_sync.py`
  - 同步执行失败返回 HTTP 500，body 含 `run_id` 与错误摘要。

验证：注入异常（如临时把来源表名改错）后，Celery 状态为 FAILURE，接口返回 500。

## Task 6：归集性能改造（P1 / UA-06）

依赖：Task 2、Task 4

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - 新资产改为每 500 条 `add_all` + `flush`，再批量写 link。
  - 资产数超过 10 万时，按来源分片预加载，不再一次性加载全部 assets/links。
  - `stats` 增加 `peak_rss_mb`（可用 `resource.getrusage`）。
- `backend/app/models/unified_asset.py`
  - 增加复合索引 `(asset_kind, primary_ip)`、`(asset_kind, name)`。
- `backend/tests/test_unified_asset_reconcile.py`
  - 1 万条模拟数据下的批处理行为测试（不要求真实 30 万）。

验证：
- 二次归集 < 3 分钟。
- 首次全量 < 10 分钟，worker 峰值内存 < 2 GB。
- 记录 `duration_ms`。

## Task 7：补齐椒图触发点（P1 / UA-07）

依赖：Task 6（避免同步后触发超时）

修改文件：
- `backend/app/tasks/jiaotu_asset_tasks.py`
  - 在主机清单 + 全部详情批次完成后的收尾处调用 `dispatch_reconcile_after_sync`。
  - `source_types=["jiaotu_host"]`，`device_ids=成功设备`，`full_snapshot=(mode=="full" and 全部成功)`。
  - 分批详情阶段不得派发。
- `backend/app/tasks/qingteng_component_tasks.py`、`backend/app/tasks/tianqing_software_tasks.py`
  - 不派发；在文件头注释“依赖 M3 事实层”，并在方案文档更新状态。

验证：椒图全量同步完成后，`unified_asset_links` 出现 `jiaotu_host` 记录；分批同步只触发一次。

## Task 8：建表与启动校验（P1 / UA-08）

依赖：无

操作：
1. 重启后端容器，确认 lifespan 执行建表。
2. 查询 `information_schema.tables`，确认 5 张表存在。
3. 若仍缺失，手动执行：
```bash
docker exec -w /app soar-backend-dev python -c "from app.database import Base, engine; import app.models; Base.metadata.create_all(bind=engine); print('done')"
```

修改文件：
- `backend/app/main.py`
  - `_init_db()` 异常在非 dev 环境 fail-fast；至少 `logger.error` 并上报健康检查。
  - 启动后校验 `unified_assets` 等关键表存在。

验证：`GET /unified-assets/overview` 返回 200；容器重启后仍正常。

## Task 9：匹配质量与置信度（P2 / UA-09）

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - `_CONFIDENCE = {"link": "high", "mac": "high", "ip": "medium", "name": "low", "create": ""}`。
  - 冲突时降一级。
  - `name` 匹配要求候选唯一。
- 单测覆盖每种匹配方式的 `match_method/match_confidence`。

验收：抽查 link 表，name 匹配记录的 `match_confidence='low'`。

## Task 10：查询接口与索引优化（P2 / UA-12、UA-13）

修改文件：
- `backend/app/core/unified_asset/read.py`
  - 新增 `to_summary_dict()` 或在查询时只取列表字段。
  - `links_for_assets()` 增加 `slim=True`，不返回 `raw_snapshot`。
  - `keyword` 增加 `max_length=128`，查询前 `strip`。
- `backend/app/models/unified_asset.py`
  - 增加 `gin_trgm_ops` 索引：`name`、`primary_ip`、`department`、`business_group`。
- `backend/app/api/v1/unified_assets.py`
  - `keyword` 增加 `Query(..., max_length=128)`。

验证：
- 30 万级数据下 `EXPLAIN ANALYZE` 使用 GIN 索引。
- 列表页响应体不超过当前实现的 30%。

## Task 11：补齐 M6 接口（P2 / UA-14）

依赖：M3/M4 数据层

修改文件：
- `backend/app/api/v1/unified_assets.py`
  - `GET /assets/{id}/coverage`
  - `GET /assets/{id}/facts`
  - `GET /assets/{id}/realtime`
  - `GET /assets/{id}/observations`
  - `GET /facts/search`
- `backend/app/api/v1/unified_asset_sync.py`
  - `PUT /policies/{id}`（校验 5–10080）
  - `POST /policies/{id}/run`
- `backend/app/core/unified_asset/read.py`
  - 补充对应读函数；M3 未落地前返回 501 或空结构，不要返回误导性的 `fact_counts={}`。

验证：按方案 8.4 用 curl 冒烟；无权限返回 403。

## Task 12：输入校验、CIDR 与审计（P2 / UA-15、UA-16、UA-17）

修改文件：
- `backend/app/schemas/unified_asset.py`
  - `source_types` 使用 `Literal[...]` 或 validator 校验白名单。
  - `device_ids` 去重、限制数量（建议 <= 200）。
- `backend/app/core/unified_asset/sources.py`
  - `normalize_cidr()`：`ipaddress.ip_network(strict=False)`。
  - host 类来源过滤 `0.0.0.0`、`255.255.255.255`、回环、组播。
  - `primary_ip` 只取合法单播 IP，CIDR 不进入 `primary_ip`。
- `backend/app/core/unified_asset/reconcile.py`
  - `trigger_reconcile` 增加 `actor_user_id/actor_username`，审计记录真实操作人。
- `backend/app/api/v1/unified_asset_sync.py`
  - 从当前用户注入 actor。

验证：非法 `source_types` 返回 422；手动归集审计记录为真实用户名。

## Task 13：测试与验收（P1 / UA-18）

新增文件：
- `backend/tests/test_unified_asset_reconcile.py`
- `backend/tests/test_unified_asset_api.py`

覆盖用例：
1. 归一化：IP 端口、CIDR、主机名、MAC（含 JSON 字符串）。
2. 重复 IP 不误合并。
3. unknown → online → offline。
4. dry-run 不写库且统计一致。
5. 重复执行 `created=0`。
6. 失效 link 只在完整快照范围生效。
7. 多候选冲突记录 `conflicts`。
8. 异常抛出。
9. API 权限 403/200。
10. 列表响应不含 `raw_snapshot`。

验证命令：
```bash
docker exec -w /app soar-backend-dev python -m pytest tests/test_unified_asset_sources.py tests/test_unified_asset_reconcile.py tests/test_unified_asset_api.py -q
```

## Task 14：首次归集演练（上线门禁）

依赖：Task 1–8、Task 13

步骤：
1. dry-run 全量，记录 `created/matched/conflicts/ip_ambiguous_skipped/duration_ms`。
2. 抽样核对：青藤 + 椒图同一主机指向同一 `asset_id`。
3. 真实全量执行。
4. 立即重复执行，确认 `created=0`。
5. 查询异常资产：`source_count > 50`、同 IP 多终端、空名称资产。
6. 输出演练记录到本目录 `rehearsal.md`。

验收：
- 无 `source_count > 100` 的异常资产（网络/EIP 除外需单独阈值）。
- 青藤 MAC 覆盖 > 95%。
- 二次归集 < 3 分钟。

## 后续里程碑

M3 事实层、M4 实时兜底、M5 策略扫描、M6 完整 API、M7 前端、M8 Agent 工具、MV 漏洞情报不在本次修复范围，按 `资产模块重构-执行方案与步骤.md` 的依赖顺序另行排期。

## 二次审核增量任务（HEAD `f18092b`）

### Task 15：零 MAC 与 MAC 歧义防护（P0 / UA-25、UA-30）

依赖：无

修改文件：
- `backend/app/core/unified_asset/sources.py`
  - `normalize_mac()`：拒绝 `00:00:00:00:00:00`、`FF:FF:FF:FF:FF:FF`、`EE:EE:EE:EE:EE:EE`、`01:00:5E` 组播前缀。
  - `extract_mac_from_raw()`：依赖 `normalize_mac` 返回空后继续遍历下一张网卡，确保取到真实 MAC。
- `backend/app/core/unified_asset/reconcile.py`
  - `_build_ambiguous_keys()`：增加 MAC 基数统计；`candidates_mac()` 跳过基数 > 1 的 MAC。
- `backend/tests/test_unified_asset_sources.py`
  - 首网卡 `lo` 零 MAC、第二网卡真实 MAC。
  - 全零数组、广播 MAC。
  - 现有 `EE:EE:EE:EE:EE:EE` 应返回空。

验证：
```bash
docker exec -w /app soar-backend-dev python -m pytest tests/test_unified_asset_sources.py -q
```
SQL 抽查：
```sql
select count(*) from qingteng_hosts
where upper(coalesce(network_cards->0->>'mac','')) = '00:00:00:00:00:00';
```
验收：青藤 MAC 覆盖 > 95%（预期 3,223/3,241）；`raw_snapshot.mac` 无零 MAC。

### Task 16：名称基数防护（P0 / UA-26）

依赖：Task 15（共用 `_build_ambiguous_keys`）

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - `_build_ambiguous_keys()`：统计 `(source_type, normalize_hostname(name))` 基数。
  - `candidates_name()`：基数 > 1 时返回空；计入 `name_ambiguous_skipped`。
  - `elastic_ip`：直接禁用名称匹配。
  - `mac`：基数 > 1 时返回空。
- `backend/tests/test_unified_asset_reconcile.py`
  - 3 条同名、不同 IP 的终端不得全部指向同一资产。
  - 唯一名称仍可匹配。
  - 同名 EIP 不合并。

验证：
- dry-run 后 `created` 接近来源总数；`kylin-pc` 不再形成单一资产。
- SQL：
```sql
select max(cnt) from (
  select asset_id, count(*) cnt from unified_asset_links
  where source_type='tianqing_endpoint' and is_active group by asset_id
) t;
```
验收：单资产 link 数不超过阈值（建议 50）；`name_ambiguous_skipped > 0`。

### Task 17：批量建资产与索引清理性能（P0 / UA-27、UA-28、UA-40）

依赖：Task 15、16

现状（未提交改动复核）：
- 每个新资产仍触发 `_flush_pending_new(force=True)`，500 条批量不可达。
- `drop_id()` 全量扫描索引 bucket，整体 O(n²)；实测 500 次 / 20,000 bucket = 10.8 秒。
- dry-run 不经过 `pending_new`/`drop_id`，138 秒不能证明真实写入性能。

修改文件：
- `backend/app/core/unified_asset/reconcile.py`
  - `_MatchIndex.register()` 记录 `asset_id -> [(bucket, key), ...]`；`drop_id()` 只清理该资产的键，列表为空时删除键。
  - 删除 L550-L552 的立即 flush；link payload 暂存临时 `asset_id`。
  - `_flush_links_resolved()` 在批量 flush 后解析临时 ID；未解析的负数 ID 抛 `ReconcileError`。
  - `_flush_pending_new()` 每 500 条 `add_all` + flush；断言每个临时 ID 都映射到真实 ID。
  - `link_updates` 若引用临时 ID，同样在批量 flush 后解析。
- `backend/tests/test_unified_asset_reconcile.py`
  - mock `Session.flush` 计数：10,000 条新资产约 20 次 flush，而不是 10,000 次。
  - `drop_id` 单次复杂度只与该资产的键数相关。
  - 临时 ID 全部解析、无负数外键。
- `backend/scripts/reconcile_unified_assets_cli.py`
  - 增加 `--truncate-unified`（仅限 dev/测试）或独立库参数，便于干净演练。
- `.trae/specs/unified-assets-audit/rehearsal.md`
  - 用干净库重跑 dry-run + real + 二次 real。

验证：
- 真实首次全量 < 10 分钟，二次 < 3 分钟，峰值内存 < 2 GB。
- 二次执行 `created=0`。
- 记录 `duration_ms/peak_rss_mb`，并写入 run stats（当前 peak_rss 在 commit 后计算，未持久化）。
- 首次 real 若仍超时，停止上线并回到集合式写入方案。

### Task 18：异步归集审计透传（P2 / UA-29）

修改文件：
- `backend/app/tasks/unified_asset_tasks.py`
  - 任务签名增加 `actor_user_id: int = 0`、`actor_username: str = "system"`。
  - 调用 `reconcile_unified_assets` 时透传。
- `backend/app/core/unified_asset/trigger.py`
  - 异步 `.delay` 增加 actor 参数。
- `backend/tests/test_unified_asset_api.py` 或任务测试
  - 断言异步任务参数包含操作人。

验收：手动异步归集的审计记录为真实用户名。

### Task 19：查询索引、前端防抖与 CLI 安全（P2 / UA-31、UA-32、UA-33、UA-34）

修改文件：
- `backend/app/models/unified_asset.py`
  - 增加 `gin_trgm_ops` 索引：`name`、`primary_ip`、`department`、`business_group`。
- `backend/app/core/security.py` 或 `main.py`
  - 对已存在的 `unified_assets` 表执行 `CREATE INDEX IF NOT EXISTS`，弥补 `create_all` 不补索引。
- `frontend/src/pages/UnifiedAssets.jsx`
  - 关键词使用独立 `appliedKeyword` + 300ms 防抖，或仅在 Enter/查询按钮触发。
- `backend/scripts/reconcile_unified_assets_cli.py`
  - 不再调用 `run_lightweight_migrations`；只执行 `Base.metadata.create_all` + 统一资产索引 DDL。
  - 明确提示 `--deactivate-missing-links` 风险。

验收：
- `EXPLAIN ANALYZE` 命中 GIN 索引。
- 输入关键词不再每键一次请求。
- CLI 不会触发政务云分表 DROP/TRUNCATE。

### Task 20：测试补齐与干净演练（P2 / UA-35）

新增/修改：
- `backend/tests/test_unified_asset_reconcile.py` 增加 PostgreSQL 集成测试：
  1. 零 MAC 不合并。
  2. 同名终端不合并。
  3. 重复 IP 不合并。
  4. dry-run 前后行数不变。
  5. 二次执行 `created=0`。
  6. 失效 link 仅完整快照生效。
  7. 异常抛出。
- `backend/tests/test_unified_asset_api.py` 增加 FastAPI TestClient 权限/响应测试。
- `rehearsal.md` 记录干净库的 dry-run、real、二次 real 三组数据。

验收：上述测试全绿；演练数据自洽（`created + matched = 来源记录数`）。

### Task 21：网络/EIP 名称匹配硬化（P2 / UA-41）

依赖：Task 16

修改：
- `backend/app/core/unified_asset/reconcile.py`
  - `candidates_name()` 对 `network` 与 `elastic_ip` 直接返回空。
  - `name_ambiguous_skipped` 与“按设计禁用名称匹配”分开统计。
- `backend/app/core/unified_asset/sources.py`
  - `normalize_hostname()` 拒绝可解析为 IP/CIDR、纯数字或无字母的名称。
- `backend/tests/test_unified_asset_reconcile.py`
  - `inst_name="10.215.3.51"` 不得产生名称匹配键 `"10"`。
  - 唯一首段名称也不得让两个网络合并。

验收：网络/EIP 不再通过名称合并；名称统计不再把“设计禁用”算成“歧义跳过”。

## 审批

请确认：
1. 是否按 Task 1–8 先做一审 P0/P1 修复；
2. 是否同意在修复完成前不执行首次全量归集；
3. 是否需要同时补 M3/M4，还是先交付 M1/M2 稳定版；
4. Task 15–17 是否作为本次合并的阻断项（建议：是）；其中 Task 17 因 UA-40 的 O(n²) 与逐资产 flush，优先级已升为 P0。
