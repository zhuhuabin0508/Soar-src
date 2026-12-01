# 统一资产首次归集演练（本地）

## 前置

1. 发现来源表已有数据（政务云 / 青藤 / 天擎 / 椒图等）。
2. 后端连接 **同一套** `DATABASE_URL`（与 UI 导入一致）。
3. 轻量迁移已执行：`run_lightweight_migrations`（补 `tianqing_endpoints.row_hash` 等）。

## 命令（推荐在 `soar-backend-dev` 容器）

```bash
cd /app
python scripts/reconcile_unified_assets_cli.py --dry-run
python scripts/reconcile_unified_assets_cli.py
python scripts/reconcile_unified_assets_cli.py
```

第二次正式归集期望 `created=0`（来源未变时）。

## 前端

菜单 **资产管理 → 统一资产**（`/assets/unified`）：可查看概览、列表、演练/执行归集。

## 演练记录（Docker `soar-backend-dev`，dry-run）

| 指标 | 值 |
|------|-----|
| hosts | 41,500 |
| terminals | 25,322 |
| networks | 201,335 |
| eips | 58,620 |
| matched | 133,793 |
| created | 192,984 |
| conflicts | 85 |
| ip_ambiguous_skipped | 24,112 |
| duration_ms | 104,831 (~105s) |
| peak_rss_mb | 716 |

命令：`cd /app && PYTHONPATH=/app python scripts/reconcile_unified_assets_cli.py --dry-run`

**待做**：正式归集 → 立即二次归集（`created≈0`）→ SQL 抽查（见下）。

## 演练记录（UA-25/26/27 后 dry-run）

环境：`soar-backend-dev`，`unified_assets` / `unified_asset_links` 仍为空（仅 dry-run）。

| 指标 | 值 |
|------|-----|
| hosts | 41,500 |
| terminals | 25,322 |
| networks | 201,335 |
| eips | 58,620 |
| matched | 9,930 |
| created | 316,847 |
| conflicts | 357 |
| ip_ambiguous_skipped | 25,735 |
| mac_ambiguous_skipped | 3,497 |
| name_ambiguous_skipped | 160,720 |
| duration_ms | 138,387 (~138s) |
| peak_rss_mb | 1,036 |
| matched+created | 326,777（= 四类来源行数之和） |

对比修复前 dry-run：`matched` 从 133,793 降至 9,930，`created` 从 192,984 升至 316,847（同名/EIP 等不再顺序合并）；`name_ambiguous_skipped` 体现 UA-26 生效。

命令：同上（容器内 `2026-12-01` 自测通过）。

**待做**：清空或独立库上 real → 二次 real，并补 SQL 阈值验收。

## 核对 SQL（示例）

```sql
SELECT count(*) FROM unified_assets;
SELECT source_type, count(*) FROM unified_asset_links WHERE is_active GROUP BY 1;
SELECT max(cnt) FROM (
  SELECT asset_id, count(*) cnt FROM unified_asset_links
  WHERE source_type='tianqing_endpoint' AND is_active GROUP BY asset_id
) t;
```

## 二次审核复核（2026-12-01）

- 下列 dry-run 在 **UA-25/UA-26 修复前** 跑通（HEAD `f18092b`），仅作性能参考，**不能**作为合并口径验收。
- 指标口径：`hosts + terminals + networks + eips ≈ matched + created`（分项为来源行数，不是“每行必 created”）。
- **UA-25/UA-26 已在当前工作区实现并通过 23 个单测**（零/广播 MAC、MAC/名称基数、EIP 禁 name 匹配）；需在干净库重跑 dry-run，对比 `mac_ambiguous_skipped` / `name_ambiguous_skipped` 与 `created` 变化后，再执行 real。
- **UA-27 未完成**：每个新资产仍立即 `_flush_pending_new(force=True)`，`drop_id()` 全量扫描索引 bucket 为 O(n²)；实测 500 次 / 20,000 bucket = 10.8 秒。dry-run 不经过写入路径，138 秒不能证明真实性能。
- 在 UA-27 修复并完成 `real` 演练前，**禁止执行真实全量归集**；否则可能数小时不结束并触发 Celery 超时。
- 网络 `inst_name` 是 IP，`normalize_hostname` 会截断为 `192`/`10`/`19`；当前靠名称基数歧义保护避免合并，后续仍需按 UA-41 对 network/EIP 禁用名称匹配。
- 干净库步骤：dry-run → real → 二次 real，并记录：
  - `created/matched/conflicts/ip_ambiguous_skipped/name_ambiguous_skipped`
  - `duration_ms/peak_rss_mb`
  - `max(links_per_asset)` 与青藤 MAC 覆盖率
- 二次 real 期望 `created=0`；首次 real 目标 < 10 分钟，二次 < 3 分钟。