# 统一资产模块代码审核报告

- 分支：`feature/unified-assets`
- 基线：`main...HEAD`，23 个文件，+2182 / -45
- 审核日期：2026-12-01
- 审核依据：`.trae/documents/资产模块重构-背景方案与目标.md`、`.trae/documents/资产模块重构-执行方案与步骤.md`
- 审核方式：静态代码审查、单测执行、模块导入检查、开发库数据抽样
- 审核结论：**不建议直接合并上线**。M1/M2 主链路已成型，但存在 3 个会导致资产口径错误的 P0 缺陷、5 个 P1 缺陷；M3–M8 基本未实现。

## 0. 验证记录

| 验证项 | 命令/方法 | 结果 |
|---|---|---|
| 来源归一化单测 | `pytest tests/test_unified_asset_sources.py -q` | 5 passed |
| 模块导入 | `python -c "import app.main; import app.api.v1.unified_assets; import app.api.v1.unified_asset_sync"` | 通过 |
| 青藤网卡覆盖 | `select count(*) ... from qingteng_hosts` | 3,241 台，3,224 台有 `network_cards` |
| 天擎 IP 分布 | `select count(distinct ip) ... from tianqing_endpoints` | 25,322 行，仅 6,184 个 IP；918 个 IP 对应多行；单 IP 最多 3,586 行（192.168.34.163） |
| 天擎 MAC 覆盖 | `select count(*) filter (where mac <> '')` | 25,246 / 25,322 |
| 网络资源名称 | `govcloud_networks` | 201,335 行，空名称 0 行，`0.0.0.0` 0 行 |
| 统一资产表 | `\dt unified_asset*`（`soar_dev`） | **5 张表均不存在** |

关键事实：当前开发库尚未创建统一资产表，说明尚未执行过首次全量归集。这是修复匹配缺陷的窗口期，修复后再跑首次归集可避免历史脏数据清洗。

## 1. 问题总表

| ID | 严重度 | 类别 | 位置 | 结论 |
|---|---|---|---|---|
| UA-01 | P0 | 功能正确性 | `sources.py#L217-L246`、`qingteng_host.py#L197-L201` | 青藤 MAC 100% 提取失败 |
| UA-02 | P0 | 功能正确性 | `reconcile.py#L281-L296` | IP 作为匹配键导致天擎终端大规模误合并 |
| UA-03 | P0 | 功能正确性 | `reconcile.py#L74-L96` | 在线状态、最后在线时间、Agent 版本永不更新 |
| UA-04 | P1 | 数据正确性 | `reconcile.py#L337-L343` | dry-run 修改 ORM 对象且统计失真 |
| UA-05 | P1 | 可靠性 | `reconcile.py#L443-L456`、`unified_asset_tasks.py#L29-L33` | 归集异常被吞，Celery 显示成功 |
| UA-06 | P1 | 性能 | `reconcile.py#L239-L242`、`L340-L343` | 全量加载 + 逐条 flush，与方案 4.2 冲突 |
| UA-07 | P1 | 方案完整性 | `jiaotu_asset_tasks.py`、`qingteng_component_tasks.py`、`tianqing_software_tasks.py` | 方案 4.3 要求的三个触发点缺失 |
| UA-08 | P1 | 部署验证 | `soar_dev` | 5 张统一资产表未创建；启动建表异常被吞 |
| UA-09 | P2 | 匹配质量 | `reconcile.py#L355`、`L178-L187` | 置信度不区分匹配方式；短主机名匹配风险 |
| UA-10 | P2 | 并发控制 | `reconcile.py#L190-L214` | 互斥为“先查后写”，存在竞态；僵死锁 2 小时 |
| UA-11 | P2 | 数据安全 | `celery_app.py#L99-L104` | 夜间归集无条件失效 link，缺少完整快照证明 |
| UA-12 | P2 | API 契约 | `read.py#L115-L134`、`unified_asset.py#L164-L183` | 列表返回完整 attributes 与 raw_snapshot，超出方案 8.1 |
| UA-13 | P2 | 性能 | `read.py#L96-L104`、`unified_asset.py#L44-L51` | keyword ILIKE 前导通配，无 trgm 索引 |
| UA-14 | P2 | 方案完整性 | `read.py#L137-L150`、`unified_assets.py`、`unified_asset_sync.py` | M6 的 facts/realtime/observations/coverage/policies 写接口缺失 |
| UA-15 | P2 | 输入校验 | `schemas/unified_asset.py#L8-L15`、`sources.py#L343-L378` | source_types 未校验；govcloud 忽略 device_ids |
| UA-16 | P2 | 边界处理 | `sources.py#L54-L72`、`L138-L143` | CIDR 未归一；0.0.0.0/回环地址未过滤 |
| UA-17 | P2 | 审计 | `reconcile.py#L425-L436` | 手动归集审计固定 user_id=0，丢失操作人 |
| UA-18 | P2 | 可测试性 | `tests/test_unified_asset_sources.py` | 仅 5 个归一化测试，归集/读层/API 零覆盖 |
| UA-19 | P3 | 代码质量 | `reconcile.py#L246`、`L328-L335`、`L376-L381` | 死变量、空分支、重复 add_all |
| UA-20 | P3 | 架构 | `core/unified_asset_sources.py`、`core/unified_asset_reconcile.py` | 兼容 shim 与包内模块重复 |
| UA-21 | P3 | 可维护性 | `reconcile.py#L203-L456` | 单函数约 250 行，匹配/建资产/写 link 耦合 |
| UA-22 | P3 | 安全边界 | `unified_assets.py#L25-L45`、`unified_asset_sync.py#L20-L41` | keyword 无长度上限；归集触发无频率限制 |
| UA-23 | P3 | 数据模型 | `unified_asset.py#L65-L66` | `last_online_time` 存字符串，无法排序/比较 |
| UA-24 | P3 | 文档一致性 | `unified_asset_tasks.py#L1`、`unified_assets.py#L1` | 注释声明“后续里程碑补充”，与已实现内容不一致 |

## 2. P0 问题详情与修正方案

### UA-01 青藤 MAC 提取必然失败

证据：
- `QingtengHostAsset.to_dict()` 在 `backend/app/models/qingteng_host.py#L197-L201` 对 `list/dict` 字段执行 `json.dumps`。
- `_from_qingteng()` 在 `backend/app/app/core/unified_asset/sources.py#L217-L236` 用 `row.to_dict()` 生成 `raw`。
- `extract_mac_from_raw()` 在 `sources.py#L103-L111` 仅接受 `isinstance(cards, list)`，收到 JSON 字符串时直接返回空。
- 数据库实测 3,224 / 3,241 台青藤主机有网卡数据，MAC 将全部丢失。

影响：青藤主机无法通过 MAC 与椒图、天擎、云主机匹配，只能退化到 IP/主机名，进一步放大 UA-02 的误合并风险。

修正方案（可直接修复）：

```python
# sources.py
def _coerce_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []

def extract_mac_from_raw(raw, source_type):
    ...
    if source_type == "qingteng_host":
        for card in _coerce_list(raw.get("network_cards")):
            ...
```

同时把 `_from_qingteng` 的 MAC 提取改为直接使用 ORM 属性，避免依赖序列化结果：

```python
mac=extract_mac_from_raw({"network_cards": row.network_cards}, "qingteng_host"),
```

验证：
- 新增单测：`network_cards` 为 JSON 字符串、list、空值三种输入。
- 数据核对：抽 10 台有网卡的青藤主机，归集后 `unified_asset_links.raw_snapshot.mac` 非空。

### UA-02 IP 匹配导致终端大规模误合并

证据：
- `_MatchIndex.candidates_ip()` 在 `reconcile.py#L165-L176` 用任意一个 IP 命中即返回候选。
- 主循环在 `reconcile.py#L281-L296` 依次尝试 mac → ip → name，IP 命中后立即合并。
- 天擎 25,322 条终端只有 6,184 个不同 IP；918 个 IP 被多条记录复用；`192.168.34.163` 被 3,586 条记录复用。
- 背景方案已明确“天擎 IP 重复 19,138 条，不能用 IP 作唯一键”。

影响：数千个不同终端会被归集成 1 个统一资产，`source_count`、在线状态、详情来源全部失真，且后续漏洞影响面、Agent 查询都会出错。这是本次审核最严重的正确性缺陷。

修正方案（推荐 A+B 组合）：

A. 归集前构建“IP 基数表”，只把唯一 IP 作为匹配键：

```python
# 每个来源范围内统计 IP 出现次数；count > 1 的 IP 不参与 IP 匹配
ambiguous_ips = {
    (source_type, ip)
    for source_type, ip, cnt in rows
    if cnt > 1
}
```

B. 匹配候选必须唯一；多候选时不合并：

```python
if method == "ip":
    cands = [c for c in cands if not _is_ambiguous_ip(rec, ip)]
    if len(cands) != 1:
        stats["ip_ambiguous_skipped"] += 1
        continue  # 继续尝试 name，仍不唯一则新建
```

C. 名称匹配只允许唯一候选，且置信度降为 `low`；`conflicts` 不要静默选一个。

D. 由于当前库还没有统一资产数据，建议修复后再执行首次全量归集，无需清洗历史误合并数据。

验证：
- 用当前库数据跑 dry-run，断言 `max(links_per_asset) < 50`，天擎 `created` 接近 25,322 而不是 6,184。
- 新增单测：3 条不同 source_id、相同 IP 的记录必须生成 3 个资产，或至少不能全部指向 1 个资产。

### UA-03 在线状态永不更新

证据：
- `_fill_empty()` 在 `reconcile.py#L74-L96` 只填充空字段。
- 资产首次由政务云 Excel 创建时 `status="unknown"`（`sources.py#L211`），该值非空。
- 后续青藤/天擎/椒图记录命中时，`status`、`last_online_time`、`agent_version` 均因“已有非空值”被跳过。
- 资产由青藤首次创建为 `online` 后，后续变为 `offline` 也不会更新。

影响：统一资产列表的在线/离线统计长期失真；`last_online_time` 永远停留在首次归集时间。

修正方案：

```python
_DYNAMIC_FIELDS = ("status", "last_online_time", "agent_version")
_AGENT_SOURCES = {"qingteng_host", "tianqing_endpoint", "jiaotu_host"}

def _refresh_dynamic(asset, rec):
    if rec.source_type not in _AGENT_SOURCES:
        return
    if rec.status in ("online", "offline"):
        asset.status = rec.status
        asset.attributes = {
            **(asset.attributes or {}),
            "status_source": rec.source_type,
            "status_updated_at": rec.last_online_time or "",
        }
    if rec.last_online_time:
        cur = asset.last_online_time or ""
        if not cur or rec.last_online_time >= cur:  # 已确认格式为 YYYY-MM-DD HH:MM:SS
            asset.last_online_time = rec.last_online_time
    if rec.agent_version:
        asset.agent_version = rec.agent_version
```

多来源冲突时以 `last_online_time` 较新者为准；`unknown` 永不覆盖已知状态。

验证：
- 单测：政务云资产 status=unknown → 青藤 online → 青藤 offline，状态依次正确。
- 数据核对：归集后 `overview.online + offline > 0`。

## 3. P1 问题详情与修正方案

### UA-04 dry-run 不干净且统计失真

证据：
- `reconcile.py#L327-L335` 在 dry-run 判断之前修改 `asset`（`_fill_empty`、`last_seen_at`、`asset_kind`）。
- `reconcile.py#L337-L338` 只 `continue`，没有 `rollback()`/`expunge()`。
- `reconcile.py#L340-L343` 在 dry-run 下不注册新建资产，导致同一轮后续来源无法命中，`created` 被重复计数。
- `trigger.py#L20-L41` 直接用请求会话执行 dry-run。

影响：
- 请求会话关闭时通常回滚，但会话脏对象在请求内可见，任何后续 commit 都会把 dry-run 写入库。
- dry-run 的 `created/conflicts` 偏高，无法作为上线前校验依据。

修正方案：
1. dry-run 使用独立会话：`SessionLocal()` 执行，`finally: db.rollback(); db.close()`。
2. 为 dry-run 新建资产分配临时负数 ID 并注册进索引，但不加入会话：

```python
_dry_seq = 0
if asset.id is None:
    _dry_seq -= 1
    asset.id = _dry_seq
    index.register(asset)
```

3. 返回统计中增加 `dry_run=true` 与 `pending_persist=0`，便于校验。

验证：
- 单测：dry-run 前后 `unified_assets`、`unified_asset_links` 行数不变。
- 单测：dry-run `created` 与随后真实执行的 `created` 一致。

### UA-05 归集异常被吞，任务显示成功

证据：
- `reconcile.py#L443-L456` 捕获所有异常并返回 `{"status": "failed"}`。
- `unified_asset_tasks.py#L29-L33` 再次捕获并返回 `{"status": "failed"}`。
- Celery 任务本身不抛异常，监控/重试无法感知失败。

影响：归集失败会长期静默，前端只看到“暂无新数据”。

修正方案：
- 任务层记录 run 失败后 `raise`，让 Celery 标记 FAILURE；或使用 `self.retry`。
- 同步 API 捕获异常返回 HTTP 500，并返回 `run_id`。
- 保留结构化日志：`run_id/trigger/source_types/error`。

验证：构造异常（如非法 source_types 触发内部错误），确认 Celery 状态为 FAILURE、API 返回 500。

### UA-06 全量加载与逐条 flush 违反方案性能设计

证据：
- `reconcile.py#L239-L242` 一次加载全部 `unified_assets` 与全部 `unified_asset_links`。
- 方案 4.2 第 2 条明确要求“资产数超过 10 万时改为分块查询”。
- 方案 4.2 第 4 条要求“新资产每 500 条 add_all + flush”。
- 代码在 `reconcile.py#L340-L343` 对每个新资产单独 `flush()`，30 万资产意味着 30 万次数据库往返。
- 现网来源规模：政务云网络 201,335、EIP 58,620、云主机 29,723、青藤 3,241、天擎 25,322、椒图 7,980。

影响：首次全量归集极可能超过 1800 秒软超时，且 worker 内存占用高；与方案“归集 < 3 分钟”目标不符。

修正方案（分两步）：
1. 短期：按 500 条批量 `add_all` + `flush`，批量拿 ID 后再写 link；资产数超过 10 万时按来源分片处理，只预加载该来源 link 涉及到的资产。
2. 中期：改用集合式匹配（临时表 + `INSERT ... SELECT`），彻底避免 Python 内存索引。

验收标准：
- 二次归集（无新建）< 3 分钟。
- 首次全量 < 10 分钟，worker 峰值内存 < 2 GB。
- 记录 `duration_ms` 与峰值 RSS 到 run stats。

### UA-07 方案 4.3 触发点缺失

证据：
- 全仓库仅 `govcloud.py#L1473-L1479`（Excel）、`#L1567-L1576`（青藤主机）、`#L2188-L2197`（天擎终端）三处调用 `dispatch_reconcile_after_sync`。
- `jiaotu_asset_tasks.py` 的 `sync_jiaotu_assets` / 分批任务收尾处无派发。
- `qingteng_component_tasks.py`、`tianqing_software_tasks.py` 无派发。

影响：
- 椒图主机同步完成后统一资产最长延迟 24 小时（等夜间任务）。
- 青藤组件、天擎软件数据在 M3 事实层落地前不会进入统一资产。

修正方案：
- 椒图：在主机清单与详情全部批次完成后的收尾函数中派发一次，`source_types=["jiaotu_host"]`，`device_ids=成功设备`，`full_snapshot=(mode=="full" and 全部成功)`；不要在每批详情后派发。
- 青藤组件/天擎软件：属于 M3 事实层，建议在 M3 建表后随事实写入派发，避免当前空转归集；在方案文档中把这两项标记为“依赖 M3”。

验证：
- 椒图全量同步完成后，`unified_asset_links` 出现 `source_type='jiaotu_host'` 记录。
- 单设备分批同步不会触发多次全量归集。

### UA-08 开发库未建表，启动建表失败被吞

证据：
- `soar_dev` 中 5 张统一资产表均不存在。
- 容器内 `app.models` 已注册 5 个模型。
- `main.py#L281-L285` 对 `_init_db()` 异常只记录 warning，API 继续启动。
- 容器入口日志只有 `DB tables ensured (dev)`，未见应用 lifespan 的建表日志。

影响：接口上线后会直接 500；由于启动不失败，健康检查仍可能通过，问题被掩盖。

修正方案：
- 重启后端后确认 `\dt unified_asset*` 五张表存在。
- `_init_db` 失败在非 dev 环境应 fail-fast；至少把日志级别提升为 error 并接入告警。
- 启动后校验关键表是否存在，缺失时暴露到健康检查。

验证：`docker restart soar-backend-dev` 后查询 `information_schema.tables`。

## 4. P2/P3 问题与改进方向

| ID | 修正方案 |
|---|---|
| UA-09 | `match_confidence` 按方式分级：link/mac=high，ip=medium，name=low；name 匹配要求候选唯一，否则不合并 |
| UA-10 | 使用 PostgreSQL `pg_try_advisory_lock(hashtext('unified_asset_reconcile'))` 做互斥，`finally` 释放；僵死 running 仅用于展示，不再作为锁 |
| UA-11 | 夜间任务默认 `deactivate_missing_links=False`；只有同步成功回调传入完整快照范围时才开启 |
| UA-12 | 列表使用精简 DTO（id/asset_kind/name/primary_ip/os_type/status/department/business_group/source_count/sources 摘要/last_seen_at），不回传 `attributes` 与 `raw_snapshot` |
| UA-13 | 为 `name/primary_ip/department/business_group` 建 `gin_trgm_ops` 索引；keyword 限长 128；IP 精确查询走 `primary_ip` 等值 |
| UA-14 | 按方案 8.1/8.2 补齐：`/assets/{id}/coverage`、`/facts`、`/realtime`、`/observations`、`/facts/search`、`PUT /policies/{id}`、`POST /policies/{id}/run` |
| UA-15 | `source_types` 用 `Literal` 或白名单校验并返回 422；显式说明 Excel 来源 `device_id=0`，`device_ids` 仅对 API 来源生效 |
| UA-16 | CIDR 用 `ip_network(strict=False)` 归一后单独存储，不写入 `primary_ip`；host 类来源过滤 `0.0.0.0`、回环、组播、广播地址 |
| UA-17 | `trigger_reconcile` 透传操作人 `user_id/username`，审计记录真实操作人；Celery 参数携带 actor |
| UA-18 | 增加归集单测：dry-run、重复执行 created=0、状态更新、重复 IP 不误合并、失效 link、冲突、异常抛出；增加 API 权限测试 |
| UA-19 | 删除 `link_updates`、`if match_note: pass`、`if terminal and host: pass`；避免 `add_all` 重复添加 |
| UA-20 | 兼容 shim 若无外部引用则删除；测试改为直接从 `app.core.unified_asset.*` 导入 |
| UA-21 | 拆分 `reconcile_unified_assets` 为 `_load_index/_match_record/_create_asset/_upsert_links/_deactivate_links/_update_counts`，单函数不超过 50 行 |
| UA-22 | keyword 增加 `max_length=128`；归集触发增加每用户/每设备频控或复用 advisory lock |
| UA-23 | `last_online_time` 保持展示字符串的同时，在 `attributes` 增加可排序时间戳；M3 事实层统一为 `DateTime` |
| UA-24 | 更新模块 docstring，删除“后续里程碑补充”等过期描述 |

## 5. 方案完整性对照

| 里程碑 | 方案要求 | 当前状态 | 结论 |
|---|---|---|---|
| M1 数据模型 | 5 张表 + 模型注册 | 模型与索引已完成 | 基本完成（未建表，见 UA-08） |
| M2 来源适配与归集 | 7 类来源、匹配、去重、触发、任务、API | 主链路已实现 | 部分完成（UA-01/02/03/04/05/06/07） |
| M3 统一事实层 | 能力注册、事实表、按资产/跨主机查询 | `fact_counts={}` 占位 | 未完成 |
| M4 实时兜底 | provider、缓存、观测、脱敏 | 仅 Observation 模型 | 未完成 |
| M5 定时同步 | 默认策略、扫描任务、Beat、策略 API | 仅夜间归集 Beat；策略表无数据、无写接口 | 未完成 |
| M6 API | 9 个查询接口 + 5 个同步接口 | 4 个查询 + 3 个同步接口 | 部分完成（UA-14） |
| M7 前端 | 列表/详情/策略 | 未实现 | 未完成 |
| M8 智能体工具 | `unified_asset_*` + `vuln_intel_*` | 未实现 | 未完成 |
| MV1-MV3 漏洞情报 | 批次/记录、匹配、影响面 | 未实现 | 未完成 |
| M9 验证上线 | 单测、数据核对、性能、回滚 | 仅 5 个单测 | 未完成 |

结论：当前分支可定位为“M1 完成 + M2 主链路原型”，不能按完整统一资产方案验收。

## 6. 安全、性能与可维护性评估

安全：
- 接口均已挂 `require_permission("asset_discovery", view/edit)`，权限边界正确。
- 全部使用 ORM 参数化查询，未发现 SQL 注入。
- 未发现密钥、Token、密码落库或写入日志。
- 主要缺口：手动归集审计丢失操作人（UA-17）；keyword 无长度限制（UA-22）；归集触发无频控（UA-22）。

性能：
- 归集：全量加载、逐条 flush、首次冷启动是最大瓶颈（UA-06）。
- 查询：列表 `ILIKE '%kw%'` 在 30 万级资产上会退化为全表扫描（UA-13）。
- 响应：列表回传完整 `attributes` 与 `raw_snapshot`，页大小 100 时响应体偏大（UA-12）。

可维护性：
- 分层清晰：constants/sources/reconcile/read/dispatch/trigger/tasks/api 职责明确。
- 常量集中，避免了魔法字符串。
- 主要债务：`reconcile.py` 单函数过长、死代码、兼容 shim、测试覆盖不足。

可扩展性：
- `SourceRecord` 与 `SOURCE_ITER_ORDER` 便于新增来源。
- 但新增来源时 `sources.py` 的 `_SOURCE_MODELS`、`extract_ips_from_raw`、`extract_mac_from_raw`、`read` 过滤均需手工扩展，缺少注册表式能力声明；建议在 M3 能力注册表中统一。

## 7. 上线准入门槛

必须全部满足后才能合并/上线：

1. UA-01、UA-02、UA-03 修复并有单测覆盖。
2. UA-04、UA-05、UA-06 修复；dry-run 与真实执行统计一致；归集失败可见。
3. UA-07 至少补齐椒图触发点；青藤组件/天擎软件明确标注依赖 M3。
4. UA-08 五张表创建成功，`/unified-assets/overview` 返回 200。
5. 首次全量归集 dry-run 与真实执行各一次，记录 `created/matched/conflicts/duration_ms`。
6. 抽查：青藤与椒图同一主机通过 MAC/IP 指向同一 `asset_id`；天擎重复 IP 不产生大规模合并。
7. 二次执行 `created=0`（除新增来源数据外）。

## 8. 审核声明

- 本次审核未修改业务代码；工作区仅存在审核前已有的 `frontend/vite.config.js` 未提交改动，未触碰。
- 容器内测试文件为验证而临时复制，不属于仓库变更。
- 所有修复建议均对应最新方案 M1/M2/M3/M4/M5/M6 的设计目标，具体执行步骤见 `tasks.md`。

## 9. 二次审核（HEAD `f18092b`）

### 9.1 复核范围与结果

新增 10 个提交：`6024f3b`、`7e2d98a`、`2012a06`、`85fcb41`、`f68e5d3`、`02a798a`、`dbb9069`、`a45410e`、`f18092b` 等，覆盖 P0 匹配/动态字段、dry-run、批写、失败透出、触发点、列表瘦字段、M6 占位、M7 前端、CIDR/脏 IP。

复跑结果：

| 项 | 结果 |
|---|---|
| 单测 | 18 passed（3 个文件） |
| 导入 | `import app.main` 通过 |
| 青藤首网卡 MAC | 3,215 / 3,241 台为 `00:00:00:00:00:00` |
| 青藤首个可用 MAC | 3,223 个不同值，仅 18 台重复 |
| 天擎重名 | `kylin-pc` 2,553 台，`kylin-W515-PGUV-WBY0` 1,116 台 |
| EIP 重名 | 15,252 行落在重名组（最大组 11 行） |
| 云主机重名 | 3,015 行落在重名组 |
| 网络 IP/CIDR | 重复 0 行 |
| 归集演练 | 仅旧代码 dry-run；`matched+created` 与来源行数一致；待 UA-25/26 后重跑 |

### 9.2 一审问题状态

| ID | 状态 | 说明 |
|---|---|---|
| UA-01 | 已修复 | JSON 字符串与 `row.network_cards`；零 MAC 已由 UA-25 补丁闭环 |
| UA-02 | 已修复 | IP/MAC/名称基数歧义均已实现（UA-26/UA-30） |
| UA-03 | 已修复 | `_refresh_dynamic` 覆盖在线状态/最后在线/Agent 版本 |
| UA-04 | 已修复 | 独立会话、临时负数 ID、结束 rollback |
| UA-05 | 已修复 | `raise_on_error` + Celery 任务抛出 |
| UA-06 | 部分修复 | 500 批 flush + 临时 ID（UA-27）；全量加载仍在 |
| UA-07 | 部分修复 | 椒图非分批与分批收尾均已派发；组件/软件依赖 M3 |
| UA-08 | 部分修复 | 启动校验与生产 fail-fast；开发库仍未建表 |
| UA-09 | 已修复 | 置信度分级；IP/名称候选唯一 + 名称基数 |
| UA-10 | 未修复 | 互斥仍是先查后写，僵死锁 2 小时 |
| UA-11 | 已修复 | 夜间任务改为 `deactivate_missing_links=False` |
| UA-12 | 已修复 | 列表改为精简 DTO + slim links |
| UA-13 | 部分修复 | keyword 限长、复合索引；仍无 trgm |
| UA-14 | 占位 | 新增接口返回 501，属于诚实的未实现 |
| UA-15 | 部分修复 | source_types/device_ids 校验；govcloud 仍忽略 device_ids |
| UA-16 | 已修复 | CIDR 归一、脏 IP 过滤 |
| UA-17 | 部分修复 | 同步归集透传用户；异步仍丢失 |
| UA-18 | 部分修复 | 18 个测试，但均为纯函数/schema，无 DB 集成 |
| UA-19/20/21 | 未修复 | 死代码、兼容 shim、单函数过长仍在 |
| UA-22 | 部分修复 | keyword 限长；无归集频控 |
| UA-23/24 | 未修复 | 字符串时间、过期注释 |

### 9.3 新增问题

| ID | 严重度 | 类别 | 位置 | 结论 |
|---|---|---|---|---|
| UA-25 | P0 | 功能正确性 | `sources.py` | **已修复**：拒绝零/广播/组播 MAC，遍历取下一张网卡 |
| UA-26 | P0 | 功能正确性 | `reconcile.py` | **已修复**：名称基数 + `elastic_ip` 禁 name |
| UA-27 | P1 | 性能 | `reconcile.py` | **已修复**：临时 ID + 500 批 flush + link 映射 |
| UA-28 | P1 | 验证 | `rehearsal.md` | **待重跑**：干净库 dry/real 未记录 |
| UA-29 | P2 | 审计 | `trigger.py#L68-L76`、`unified_asset_tasks.py#L19-L24` | 异步归集仍以 system 记账，丢失操作人 |
| UA-30 | P2 | 匹配质量 | `reconcile.py` | **已修复**：MAC 基数歧义跳过 |
| UA-31 | P2 | 性能 | `read.py#L130-L140`、`models/unified_asset.py#L45-L52` | keyword ILIKE 无 trgm 索引，复合 B-tree 不生效 |
| UA-32 | P2 | 前端性能 | `UnifiedAssets.jsx#L90-L129` | 输入框每次按键触发一遍列表请求 |
| UA-33 | P2 | 运维安全 | `scripts/reconcile_unified_assets_cli.py#L25-L29` | CLI 复用轻量迁移，可能 DROP/TRUNCATE 政务云分表 |
| UA-34 | P2 | 建表一致性 | `main.py#L80-L82` | `create_all` 不会给已存在表补新索引 |
| UA-35 | P2 | 测试 | `tests/test_unified_asset_*.py` | 无归集主流程、无 API 权限、无 dry-run 持久化测试 |
| UA-36 | P3 | 输入 | `schemas/unified_asset.py#L13-L20` | source_types 未去重，重复传入会重复遍历 |
| UA-37 | P3 | 语义 | `reconcile.py#L41-L47` | `create` 置信度为 high，缺乏匹配证据 |
| UA-38 | P3 | 语义 | `reconcile.py#L154-L155` | `agent_version` 被多产品最后写入者覆盖 |
| UA-39 | P3 | 性能 | `read.py#L42-L44` | 列表仍先 `to_dict()` 再裁字段，JSONB 全量物化 |

### 9.4 UA-25：零 MAC 导致青藤主机合并

证据：
- `extract_mac_from_raw()` 返回 `network_cards` 中第一个非空 MAC。
- 青藤网卡数组第一项通常是 `lo`，MAC 为 `00:00:00:00:00:00`；`normalize_mac()` 将其视为合法值。
- 数据核查：3,215 / 3,241 台青藤主机首网卡为零 MAC；实际可用 MAC 有 3,223 个不同值。
- 行为验证：`extract_mac_from_raw({"network_cards":[lo零, eth真实]}, "qingteng_host")` 返回零 MAC。

影响：首次真实归集时，3,215 台青藤主机会因同一个零 MAC 被合并为 1 个资产；天擎 71 条零 MAC 也会并入同一资产，直接破坏资产口径和后续漏洞影响面。

修正：

```python
_UNUSABLE_MACS = {
    "00:00:00:00:00:00",
    "FF:FF:FF:FF:FF:FF",
    "EE:EE:EE:EE:EE:EE",
}

def normalize_mac(value):
    ...
    if raw in _UNUSABLE_MACS or raw.startswith("01:00:5E"):
        return ""
    return raw
```

- `normalize_mac` 拒绝零/广播/组播 MAC 后，`extract_mac_from_raw` 会自动继续到下一张网卡，拿到真实 MAC。
- 增加单测：首网卡零、第二网卡真实；零 MAC 字符串；全零数组。
- 增加 MAC 歧义保护（UA-30）：同一来源内被多条记录选中的 MAC 不作为匹配键。

### 9.5 UA-26：同名来源被顺序合并

证据：
- `candidates_name()` 返回同名资产列表；主循环在候选数恰好为 1 时直接合并。
- 顺序处理时，第一条记录创建资产，后续同名记录每次都只看到这 1 个候选，因此不断并入，永远不会触发“多候选冲突”。
- 数据核查：天擎 `kylin-pc` 2,553 台；EIP 15,252 行在重名组；云主机 3,015 行在重名组；青藤 `localhost.localdomain` 67 台；椒图 `localhost.localdomain` 107 台。
- 行为验证：一个 `kylin-pc` 资产（10.0.0.1）对另一台 `kylin-pc`（10.0.0.2）的 `name_candidates` 返回 `[1]`。

影响：2,553 台天擎终端、上万条 EIP 会被合并为少量资产；这比重复 IP 更隐蔽，且 `conflicts` 不会增加。

修正（推荐基数法，与 IP 同口径）：
1. 将 `_build_ambiguous_ips` 扩展为 `_build_ambiguous_keys`，一次遍历同时统计 `(source_type, ip)`、`(source_type, mac)`、`(source_type, normalized_name)` 的基数。
2. `candidates_name()` 跳过同名基数 > 1 的键。
3. `candidates_mac()` 跳过 MAC 基数 > 1 的键。
4. 名称基数 > 1 时计入 `name_ambiguous_skipped`，不创建合并，按新建资产处理。
5. 对 `elastic_ip` 建议直接禁用名称匹配：EIP 名称不是身份键。

验证：
- 重跑 dry-run，`kylin-pc` 不再形成单一资产；天擎 `created` 接近 25,322。
- SQL：`select max(cnt) ... where source_type='tianqing_endpoint'` 不超过阈值。
- 新增单测：3 条同名、不同 IP 的终端不得全部指向同一资产。

### 9.6 UA-27/UA-28：真实归集性能与演练有效性

证据：
- `_ensure_asset_persisted()` 对每个新资产调用 `_flush_pending_new(force=True)`，`pending_new` 每次只有 1 条，500 条批量从未生效。
- 首次 dry-run 有 192,984 个 `created`，真实执行意味着接近 19 万次单行 INSERT + flush。
- `rehearsal.md` 记录 `networks=201,335` 但 `created=192,984`，在不考虑既有关联的前提下自相矛盾；说明演练可能基于旧代码、旧数据或已有关联，不能作为验收基线。

修正：
- 新资产先分配临时负数 ID，link payload 暂存临时 `asset_id`；每 500 条 `add_all` + `flush` 后建立临时 ID → 真实 ID 映射，再改写 link payload 并批量 upsert。
- 或使用 PostgreSQL `INSERT ... RETURNING id` 批量插入并按返回顺序映射。
- 演练前清空统一资产表（或使用独立库），分别记录 dry-run 与真实执行的 `created/matched/conflicts/duration_ms/peak_rss_mb`。
- 真实首次归集目标 < 10 分钟，二次 < 3 分钟，峰值内存 < 2 GB。

### 9.7 更新后的上线准入门槛

在原第 7 节基础上增加：

1. UA-25、UA-26 修复并有单测；首次 real 归集后 `max(links_per_asset)` 不超过阈值（建议 50）。
2. 青藤零 MAC 不再进入匹配；天擎/EIP 同名不再合并。
3. 真实全量归集在干净库上完成一次，二次执行 `created=0`；记录真实耗时与内存。
4. UA-27 批写改造完成；否则首次归集不允许上线。
5. UA-29 异步审计、UA-31 查询索引、UA-32 前端防抖可作为 P2 紧随修复。

### 9.8 二次审核结论（工作区复核后修订）

UA-25、UA-26 已在工作区修复并通过单测；**UA-27 批写改造未完成**，且新增 `drop_id` O(n²) 与逐资产 flush，真实首次归集不可执行。上线仍需完成 §9.9 的 UA-40 与干净库演练。

## 9.9 未提交改动复核（工作区，2026-12-01）

### 9.9.1 暂存区与工作区状态

- `git diff --cached` 为空：**没有已暂存改动**。
- 工作区 8 个文件未提交：`reconcile.py`、`sources.py`、两个单测、三个审核文档、`frontend/vite.config.js`。
- `git stash list` 有 3 条历史 stash（`main` / `modular-decoupling`），与本分支无关，未触碰。
- `frontend/vite.config.js` 是本地局域网访问配置（`host: true`），与统一资产无关，不应随本次修复提交。

### 9.9.2 已验证的修复

| 项 | 验证结果 |
|---|---|
| 零 MAC 过滤 | `normalize_mac("00:00:00:00:00:00") == ""` |
| 首网卡跳零 | `lo` 零 + `eth0` 真实时返回 `FA:16:3E:FE:DD:D8` |
| 单测 | 23 passed（含零 MAC、MAC/名称歧义、EIP 禁用名称匹配） |
| dry-run 口径 | `matched 9,930 + created 316,847 = 326,777`，与来源行数一致 |
| MAC 歧义指标 | 3,497 与归一化后重复行（天擎 3,544 + 椒图 22 + 青藤 18）同量级 |
| 名称歧义指标 | 160,720 主要来自网络 `inst_name` 是 IP，`normalize_hostname` 截断为首段（`192`/`10`/`19`） |

结论：UA-25/UA-26 的修复方向和效果已验证；dry-run 不再出现同名/零 MAC 的顺序合并。

### 9.9.3 UA-40（P0）：批写未生效，且 `drop_id` 为 O(n²)

证据：
- `reconcile.py#L526-L533` 将新资产加入 `pending_new`，达到 500 条才批量 flush。
- 但 `reconcile.py#L550-L552` 在每条新资产后立即 `_flush_pending_new(force=True)`，`pending_new` 永远只有 1 条，500 条批量不可达。
- `reconcile.py#L236-L241` 的 `drop_id()` 为移除临时负数 ID，遍历 `self.mac/self.ip/self.name` 的**全部** bucket；每个新资产都调用一次，整体为 O(n²)。
- 实测：500 次 `drop_id` 扫描 20,000 个 bucket 耗时 **10.8 秒**；首次全量约 316k 新资产，按此推算需要数小时，必然触发 Celery 超时。

影响：真实首次归集无法完成；dry-run 不经过 `pending_new`/`drop_id`，所以 138 秒的 dry-run 不能证明真实写入性能。

修正：
1. `drop_id` 不再全量扫描：在 `register()` 时记录 `asset_id -> [(bucket, key), ...]`，`drop_id()` 只清理该资产的键；或使用独立的 pending 索引，flush 后整体迁移。
2. 删除 `reconcile.py#L550-L552` 的立即 flush；link payload 暂存临时 `asset_id`，由 `_flush_links_resolved()` 在批量 flush 后统一解析。
3. `_flush_links_resolved()` 对未解析的负数 ID 必须抛 `ReconcileError`，不能静默写入负数外键。
4. `_flush_pending_new()` 使用 `add_all`，并断言每个临时 ID 都映射到真实 ID。
5. 增加测试：mock `Session.flush` 计数，断言 10,000 条新资产的 flush 次数约为 20 次，而不是 10,000 次；`drop_id` 单次为 O(该资产键数)。

### 9.9.4 UA-41（P2）：网络名称本质是 IP，名称匹配仍有潜在误合并

证据：
- `govcloud_networks.instance_name` 全部为空，`inst_name` 是 IP（如 `10.215.3.51`）。
- `normalize_hostname("10.215.3.51")` 截断为 `"10"`；数据中 `192.*` 49,764 行、`10.*` 25,552 行、`19.*` 5,263 行。
- 名称基数保护当前把这些键标为歧义，阻止了全量合并；但在**小库/单来源 scoped 归集**中，若首段名称唯一，仍可能把不同网络按 `"192"` 等合并。
- `candidates_name()` 目前只对 `elastic_ip` 禁用名称匹配，`network` 仍启用。

修正：
- 对 `network`、`elastic_ip` 禁用名称匹配。
- `normalize_hostname` 或 `candidates_name` 拒绝可解析为 IP/CIDR、或纯数字/无字母的名称，避免把 IP 当作主机名。
- `mac_ambiguous_skipped` / `name_ambiguous_skipped` 分开统计“歧义跳过”和“按设计禁用”，避免指标误导。

### 9.9.5 UA-42（P3）：未提交改动中的其他问题

- `link_updates` 列表仍只 append、不消费（ORM 自动跟踪），属于死变量。
- `drop_id` 清理后保留空 bucket，长跑可积累空键；可在列表为空时删除键。
- `from datetime import timedelta` 写在 `from dataclasses import dataclass` 之前，导入顺序不符合常规规范。
- `rehearsal.md` 第 84 行声称“UA-27 已实现”，与 9.9.3 不符，需改为“UA-27 未完成”。
- `test_unified_asset_reconcile.py` 末尾缺少换行；不影响运行。

### 9.9.6 更新后的结论

- UA-25/UA-26：工作区修复有效，23 个单测通过。
- UA-27：**未完成**，且新增 `drop_id` O(n²) 与逐资产 flush，真实首次归集不可执行。
- 在 UA-40 修复并完成干净库 real → 二次 real 前，禁止执行生产归集；dry-run 结果仅能证明匹配口径，不证明写入性能。
