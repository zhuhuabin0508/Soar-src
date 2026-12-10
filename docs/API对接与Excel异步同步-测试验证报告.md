# API 对接与 Excel 数据同步 测试验证报告

- 报告日期：2026-12-02
- 验证环境：Windows + Docker Desktop（dev 编排）
- 服务组件：`soar-backend-dev`（FastAPI）、`soar-worker-dev`（Celery）、`soar-beat-dev`、`soar-postgres`、`soar-redis`
- 验证范围：资产发现（政务云）API 异步同步、Excel/CSV 静默异步导入、前端请求闸门与无阻塞交互

## 一、需求与实现映射

| 需求 | 实现 |
| --- | --- |
| 后端数据同步异步化，前端无阻塞 | 新增 `POST /govcloud/import-async`；`/qingteng/sync`、`/tianqing/sync` 支持 `async_run=true` 后台执行并立即返回 `task_id` |
| 请求防抖与重复请求拦截 | 前端 `createRequestGate()`：同步按钮用 `runLatest`（防抖 300ms、仅保留最后一次），导入用 `runOnce`（完成前复用同一 Promise）；后端 Redis `SET NX EX 120` 幂等锁 + 活跃批次文件哈希去重 |
| 请求状态标识与加载反馈 | 同步按钮 `syncing` 状态 + Spinner + “同步中”；导入提交成功/重复提交使用 toast 提示 |
| 断点续传，避免整体回滚 | 导入任务每 500 行执行一次 upsert 并 `commit`，`batch.stats.processed_rows` 作为检查点；失败重试从检查点继续，全量删除仅在全部行处理完后执行 |
| Excel 前端隐藏进度与中间状态 | 提交后立即关闭导入弹窗，不展示上传进度条/全局 Loading；仅提交结果 toast |
| 后端静默异步处理 | 接口只做文件落盘 + 建 `pending` 批次 + 派发 Celery，解析/入库在 Worker 完成，不占用主接口 |
| 异常捕获与失败重试 | 导入任务非业务异常最多重试 3 次（指数退避 5/10/20s），最终失败标记 `failed` 并清理文件；同步任务逐设备隔离异常，整批异常最多重试 2 次 |
| 数据一致性 | upsert 按 `source_id` 唯一键；`processed_rows` 检查点；全量模式完成后才删除旧记录；批次记录 `live_count/consistent/note` |

## 二、实现文件

后端：

- `backend/app/api/v1/govcloud.py`
  - `_prepare_import_rows`：文件内按唯一 ID 去重，统计跳过/重复行；
  - `_run_govcloud_import`：分块 upsert、逐块提交、检查点回写、全量删除与一致性统计；
  - `POST /govcloud/import-async`：扩展名校验、200MB 限制、流式落盘、SHA-256、活跃批次去重、批次创建与任务派发；
  - `/qingteng/sync`、`/tianqing/sync`：`async_run` 分支 + Redis 幂等锁。
- `backend/app/tasks/govcloud_import_tasks.py`
  - `import_govcloud_excel`：解析 → 去重 → 从 `processed_rows` 续跑 → 入库 → 派发统一资产归集 → 清理文件；
  - 失败重试与最终失败状态回写。
- `backend/app/tasks/govcloud_sync_tasks.py`
  - `sync_qingteng_hosts` / `sync_tianqing_endpoints`：整批设备后台同步，单设备失败不影响其它设备。
- `backend/app/tasks/__init__.py`
  - 注册上述 3 个 Celery 任务，确保 Worker 启动时加载任务名。
- `backend/tests/test_govcloud_csv_import.py`
  - 新增 `_prepare_import_rows` 去重/跳过用例、异步导入扩展名与空文件拒绝对例。

前端：

- `frontend/src/utils/asyncGate.js`：`runOnce` / `runLatest` / `isPending` / `cancel`；
- `frontend/src/utils/asyncGate.test.js`：3 个 node:test 用例；
- `frontend/src/api/govcloud.js`：新增 `importExcelAsync`（FormData，600s 超时），同步接口默认 `async_run: true`，移除旧 XHR 上传实现；
- `frontend/src/pages/GovCloudAssets.jsx`：导入静默提交、同步按钮防抖、异步结果提示。

### 2.1 公共复用封装

异步任务能力已抽到项目级公共层，其它模块可直接复用：

- `backend/app/core/async_job_utils.py`
  - `save_upload_to_disk`：上传流式落盘 + 大小限制 + 扩展名校验 + SHA-256；
  - `idempotency_lock` / `try_acquire_idempotency_lock` / `release_idempotency_lock`：Redis 幂等锁，异常自动释放、成功保留 TTL；
  - `is_retryable_exception` / `retry_countdown`：统一 Celery 重试口径（业务异常不重试，指数退避）。
- `backend/app/core/asset_upsert.py`
  - `chunked_bulk_upsert`：分块 upsert + 检查点回调 + 逐块/单事务两种提交模式，支持断点续跑；
  - 已接入青藤主机/组件/资产明细、天擎终端/组件、椒图主机/资产明细、政务云 Excel 导入等全部批量入库链路。
- `backend/tests/test_async_job_utils.py`：公共工具单测。
- `frontend/src/hooks/useRequestGate.js`
  - 组件内复用 `createRequestGate` 的 Hook，统一「防重复点击 + 防抖 + 仅保留最后一次」。

## 三、测试执行与结果

### 3.1 后端单元测试

```text
pytest tests/test_govcloud_csv_import.py -q
19 passed, 7 warnings in 17.92s

# 全部相关回归：公共工具 + 导入 + 线程池/API + 青藤/天擎/椒图同步
126 passed, 7 warnings in 17.95s
```

覆盖内容：CSV 解码（UTF-8/UTF-8 BOM/GBK/UTF-16 拒绝）、表头归一化、重复行去重、无唯一标识拒绝、异步导入扩展名与空文件校验、上传流式落盘/大小限制/SHA-256、Redis 幂等锁、分块 upsert 检查点与续跑、线程池与 API 公共层、青藤/天擎/椒图各同步链路。

### 3.2 前端构建与单元测试

```text
node --test src/utils/asyncGate.test.js
# tests 3 / pass 3 / fail 0

npm run build
✓ built in 12.99s
```

覆盖内容：`runOnce` 进行中请求复用、`runLatest` 仅保留最后一次、失败后释放 key 可再次执行；生产构建通过。

### 3.3 异步导入端到端（真实 API + Worker）

测试文件：2 行 CSV（`SMOKE-ASYNC-001` / `smoke-host` / `10.254.254.1`），`resource_type=cloud_host`，`mode=incremental`。

```text
submit1={"batch_id":86,...,"status":"pending","async":true,"deduplicated":false,...}
submit2={"batch_id":87,...,"status":"pending","async":true,"deduplicated":false,...}

batch 86 success 完成 inserted=1 updated=0 processed=1
batch 87 success 完成 inserted=0 updated=1 processed=1
row= {'source_id': 'SMOKE-ASYNC-001', 'instance_name': 'smoke-host', 'ip': '10.254.254.1'}
```

结论：接口在文件上传完成后立即返回，解析与入库由 Worker 异步完成；入库结果与源文件一致；重复提交在首个批次完成后按 upsert 更新，不产生重复记录。

公共层重构后再次复验：batch 92/93 均为 `success`，`processed_rows=1`，入库行内容一致。

### 3.4 活跃批次重复文件去重

构造一个同 SHA-256、状态为 `running` 的活跃批次后再次提交相同文件：

```text
dedup_resp={"batch_id":88,"status":"running","async":true,"deduplicated":true,
            "resource_type":"cloud_host","import_mode":"incremental"}
```

结论：同一文件在后台处理中再次提交时不会重复派发任务，直接复用已有批次。

### 3.5 断点续跑（检查点恢复）

模拟首次尝试已处理 1 行后失败（`stats.processed_rows=1`），再次执行 `import_govcloud_excel`：

```text
task_state= SUCCESS
task_result= {'excel_rows': 2, 'unique_source_ids': 2, 'inserted': 2, 'updated': 0,
              'deleted': 0, 'skipped': 0, 'consistent': True, ...}
db_ids= ['SMOKE-CKPT-002']
batch= success 完成 processed= 2 inserted= 2 updated= 0
```

结论：重试从第 2 行继续，未重新处理第 1 行；`processed_rows` 正确推进到 2；不会因网络中断整批回滚。

### 3.6 失败重试与终态（真实 Worker）

派发一个文件不存在的导入任务，观察批次状态流转：

```text
15:29:15 status= retrying phase= 等待重试 note= 导入失败将重试: [Errno 2] No such file or directory...
15:29:49 status= failed   phase= 失败     note= 导入失败: [Errno 2] No such file or directory...
```

结论：可重试异常按 5s/10s/20s 退避重试 3 次；超过重试上限后标记 `failed`，并保留失败原因，便于排查与后续人工重试。

### 3.7 大文件上传边界

上传 201MB 的 CSV：

```text
size=210763776
http_status=413
{"detail":"文件超过 200MB"}
```

结论：服务端在流式接收阶段即拦截超限文件，返回 413，不会创建批次或占用 Worker。

### 3.8 青藤异步同步幂等锁

预先写入同步锁 `govcloud:sync:qingteng:incremental:7,10` 后调用异步同步：

```text
device_ids= [7, 10]
lock_key= govcloud:sync:qingteng:incremental:7,10
http_status= 200
body= {"async":true,"deduplicated":true,"mode":"incremental","device_count":2,
       "message":"相同的青藤同步任务正在后台执行"}
```

结论：相同设备、相同模式的重复派发会被 Redis 锁拦截，不会重复启动同步任务。

### 3.9 Celery 任务注册与健康检查

```text
health=200 after 36s
celery@cf5469296316: OK / pong
celery@051a633b4383: OK / pong
2 nodes online.

registered tasks:
  * import_govcloud_excel
  * sync_qingteng_hosts
  * sync_tianqing_endpoints
```

结论：新任务已注册到 Worker，服务重启后健康检查正常。

### 3.10 前端静默交互

- 选择文件并点击「提交后台导入/提交后台增量导入」后，弹窗立即关闭，不展示上传进度条、全局 Loading 或处理中弹窗；
- 提交结果通过 toast 提示「已提交后台导入」或「相同文件已在后台处理中」；
- 同步按钮使用 `runLatest` 防抖 300ms，短时间连续点击仅提交最后一次；提交后按钮进入 `syncing` 状态并展示 Spinner；
- 异步同步返回 `async:true` 时立即提示「已提交后台执行」，不等待远端设备同步完成。

## 四、边界场景验证结论

| 场景 | 结果 | 说明 |
| --- | --- | --- |
| 短时间连续点击同步 | 通过 | 前端 `runLatest` 仅保留最后一次；提交后按钮禁用；后端 Redis 锁兜底 |
| 重复提交同一 Excel | 通过 | 活跃批次按 SHA-256 命中返回 `deduplicated=true`，不重复派发 |
| 网络波动/任务中断 | 通过 | 检查点续跑 + 最多 3 次指数退避重试，已入库分块不回滚 |
| 大文件上传 | 通过 | >200MB 返回 413；流式落盘避免一次性读入内存 |
| 空文件/非法扩展名 | 通过 | 返回 400，不创建批次 |
| 前端无阻塞 | 通过 | 导入弹窗即时关闭；同步提交立即返回；页面可继续搜索/翻页/导出 |

## 五、遗留说明与风险提示

1. 相同文件去重仅在存在活跃（`pending/running/retrying`）批次时生效；若上一次导入已完成，再次上传会按正常流程执行 upsert（幂等，不会产生重复数据）。
2. Redis 同步锁 TTL 为 120 秒，仅用于拦截短时间重复派发；长任务期间的重复触发由前端按钮禁用 + 锁共同约束。
3. 全量导入的删除操作在所有分块处理完成、批次提交成功后执行，避免解析中断导致旧数据提前被删。
4. 本次未对真实青藤/天擎设备执行完整同步（避免对现网平台产生额外压力），已验证任务注册、异步派发分支与幂等锁拦截；设备级同步逻辑由现有单测覆盖。
5. 冒烟测试产生的数据已清理：`leftover_smoke_rows=0`，临时批次（86/87/88/89/92/93 及 `retry_probe.csv`）均已删除。

## 六、复现命令

```bash
# 后端单测（公共工具 + 导入）
docker cp backend/tests/test_async_job_utils.py soar-backend-dev:/app/tests/
docker cp backend/tests/test_govcloud_csv_import.py soar-backend-dev:/app/tests/
docker exec -e PYTHONPATH=/app -w /app soar-backend-dev \
  python -m pytest tests/test_async_job_utils.py tests/test_govcloud_csv_import.py -q

# 前端单测与构建
cd frontend
node --test src/utils/asyncGate.test.js
npm run build

# 任务注册检查
docker exec soar-worker-dev celery -A app.core.celery_app.celery_app inspect registered
```
