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

## 核对 SQL（示例）

```sql
SELECT count(*) FROM unified_assets;
SELECT source_type, count(*) FROM unified_asset_links WHERE is_active GROUP BY 1;
SELECT max(cnt) FROM (
  SELECT asset_id, count(*) cnt FROM unified_asset_links
  WHERE source_type='tianqing_endpoint' AND is_active GROUP BY asset_id
) t;
```