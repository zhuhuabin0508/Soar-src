import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'

const BATCH_META = {
  success: { label: '完整', cls: 'bg-success/15 text-success' },
  partial: { label: '数据不全', cls: 'bg-warning/15 text-warning' },
  failed: { label: '同步失败', cls: 'bg-destructive/15 text-destructive' },
  running: { label: '同步中', cls: 'bg-primary/15 text-primary' },
}

export default function AssetDiscoveryCenter() {
  const canExport = hasPermission('asset_discovery', 'export')
  const [summary, setSummary] = useState(null)
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [source, setSource] = useState('')
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [exporting, setExporting] = useState(false)

  const loadSummary = useCallback(async () => {
    try {
      setSummary(await assetCenterApi.discoverySummary())
    } catch {
      setSummary(null)
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetCenterApi.discoveryAssets({
        source, keyword, page, page_size: pageSize,
      })
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [source, keyword, page, pageSize])

  useEffect(() => { loadSummary() }, [loadSummary])
  useEffect(() => { load() }, [load])

  const columns = useMemo(() => [
    { key: 'name', header: '资产名称', width: '240px', render: (r) => r.name || '—' },
    { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
    { key: 'asset_type_label', header: '资产类型', width: '100px', render: (r) => r.asset_type_label || '—' },
    { key: 'status_label', header: '在线状态', width: '90px', render: (r) => (
      <span className={`rounded-full px-2 py-0.5 text-xs ${
        r.status === 'online'
          ? 'bg-success/15 text-success'
          : r.status === 'offline'
            ? 'bg-warning/15 text-warning'
            : 'bg-muted text-muted-foreground'
      }`}>
        {r.status_label || '未知'}
      </span>
    ) },
    { key: 'os', header: '操作系统', width: '110px', render: (r) => r.os || '—' },
    { key: 'mac', header: 'MAC', width: '150px', className: 'font-mono', render: (r) => r.mac || '—' },
    { key: 'component_count', header: '组件数', width: '80px', numeric: true, render: (r) => r.component_count ?? 0 },
    { key: 'port_count', header: '开放端口数', width: '100px', numeric: true, render: (r) => r.port_count ?? 0 },
    { key: 'source_label', header: '同步来源', width: '140px', render: (r) => (
      <span className="rounded-full bg-primary/15 px-2 py-0.5 text-xs text-primary">{r.source_label || '—'}</span>
    ) },
    { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
  ], [])

  const handleExport = async () => {
    setExporting(true)
    try {
      await assetCenterApi.exportDiscovery({ source, keyword })
    } catch (e) {
      toast.error(e.message || '导出失败')
    } finally {
      setExporting(false)
    }
  }

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="资产发现中心"
        extra={<span className="text-xs text-muted-foreground">跨来源资产发现 · 按同步来源分门别类 · 不合并跨源实体</span>}
        actions={
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={() => { loadSummary(); load() }} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            {canExport && (
              <button type="button" className="btn-secondary btn-sm" onClick={handleExport} disabled={exporting}>
                <Download className="mr-1 h-4 w-4" /> {exporting ? '导出中…' : '导出'}
              </button>
            )}
          </>
        }
      />

      <div className="mt-4 grid grid-cols-2 gap-3 xl:grid-cols-3">
        {(summary?.sources || []).map((s) => {
          const meta = BATCH_META[s.batch_status] || { label: s.batch_status || '未知', cls: 'bg-muted text-muted-foreground' }
          return (
            <Card key={s.source} className="p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium text-foreground">{s.label}</span>
                <span className={`rounded-full px-2 py-0.5 text-xs ${meta.cls}`}>{meta.label}</span>
              </div>
              <div className="mt-2 text-2xl font-bold tabular-nums text-foreground">{Number(s.count || 0).toLocaleString()}</div>
              <div className="mt-1 text-xs text-muted-foreground">最近同步：{s.last_sync || '—'}</div>
            </Card>
          )
        })}
      </div>

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[240px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索 IP / 名称 / 厂商"
          />
          <CompactSelect value={source} onChange={(e) => { setSource(e.target.value); setPage(1) }}>
            <option value="">全部来源</option>
            {(summary?.sources || []).map((s) => <option key={s.source} value={s.source}>{s.label}</option>)}
          </CompactSelect>
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="asset_id"
          emptyText="暂无资产发现数据"
          emptyDescription="请先在资产发现页同步各来源数据"
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />
    </PageContainer>
  )
}
