import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import {
  Card, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs,
} from '../../components/ui'

const TABS = [
  { key: 'components', label: '组件' },
  { key: 'databases', label: '数据库' },
  { key: 'os', label: '操作系统' },
  { key: 'ports', label: '端口协议' },
  { key: 'services', label: '开放服务' },
  { key: 'duties', label: '权责' },
]

const EMPTY_TEXT = {
  components: '暂无组件数据',
  databases: '暂无数据库数据',
  os: '暂无操作系统数据',
  ports: '暂无端口数据',
  services: '暂无开放服务数据',
  duties: '暂无权责数据（需 VDC 网段数据）',
}

export default function AssetRelations() {
  const navigate = useNavigate()
  const [tab, setTab] = useState('components')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetCenterApi.relations(tab, { keyword, page, page_size: pageSize })
      setRows((res.items || []).map((row, index) => ({
        ...row,
        _key: `${tab}-${index}-${row.ip || ''}-${row.port || ''}-${row.name || row.os || ''}`,
      })))
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  // V7 §4.16：点击「真资产编号」跳真资产台账并打开详情抽屉
  const assetCodeCol = useMemo(() => ({
    key: 'asset_code',
    header: '真资产编号',
    width: '140px',
    render: (r) => (r.asset_code ? (
      <button
        type="button"
        className="font-mono text-xs text-brand hover:underline"
        onClick={() => navigate(`/assets/center/ledger?asset=${encodeURIComponent(r.asset_code)}`)}
      >
        {r.asset_code}
      </button>
    ) : '—'),
  }), [navigate])

  const columns = useMemo(() => {
    if (tab === 'components') {
      return [
        { key: 'name', header: '组件名称', width: '200px', render: (r) => r.name || '—' },
        { key: 'version', header: '版本', width: '120px', render: (r) => r.version || '—' },
        { key: 'type', header: '组件类型', width: '120px', render: (r) => r.type || '—' },
        { key: 'vendor', header: '服务商', width: '150px', render: (r) => r.vendor || '—' },
        { key: 'port', header: '端口', width: '80px', render: (r) => r.port || '—' },
        { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
        { key: 'hostname', header: '主机名', width: '170px', render: (r) => r.hostname || '—' },
        assetCodeCol,
        { key: 'api_source_platform', header: 'API 来源平台', width: '130px', render: (r) => r.api_source_platform || '—' },
        { key: 'api_fetch_mode', header: '获取方式', width: '100px', render: (r) => r.api_fetch_mode || '—' },
        { key: 'sync_batch', header: '同步批次', width: '100px', render: (r) => r.sync_batch || '—' },
        { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
      ]
    }
    if (tab === 'databases') {
      return [
        { key: 'name', header: '数据库', width: '200px', render: (r) => r.name || '—' },
        { key: 'version', header: '版本', width: '120px', render: (r) => r.version || '—' },
        { key: 'vendor', header: '服务商', width: '150px', render: (r) => r.vendor || '—' },
        { key: 'port', header: '端口', width: '80px', render: (r) => r.port || '—' },
        { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
        assetCodeCol,
        { key: 'api_source_platform', header: 'API 来源平台', width: '130px', render: (r) => r.api_source_platform || '—' },
        { key: 'api_fetch_mode', header: '获取方式', width: '100px', render: (r) => r.api_fetch_mode || '—' },
        { key: 'sync_batch', header: '同步批次', width: '100px', render: (r) => r.sync_batch || '—' },
      ]
    }
    if (tab === 'os') {
      return [
        { key: 'os', header: '操作系统', width: '260px', render: (r) => r.os || '—' },
        { key: 'count', header: '资产数', width: '100px', numeric: true, render: (r) => r.count ?? 0 },
      ]
    }
    if (tab === 'duties') {
      return [
        { key: 'business_system', header: '业务系统', width: '220px', render: (r) => r.business_system || '—' },
        { key: 'level1_unit', header: '一级单位', width: '240px', render: (r) => r.level1_unit || '—' },
        { key: 'level2_unit', header: '二级单位', width: '220px', render: (r) => r.level2_unit || '—' },
        { key: 'level3_unit', header: '三级单位', width: '160px', render: (r) => r.level3_unit || '—' },
        { key: 'cidr', header: 'VDC 网段', width: '160px', className: 'font-mono', render: (r) => r.cidr || '—' },
        { key: 'cloud_type', header: '云类型', width: '100px', render: (r) => r.cloud_type || '—' },
      ]
    }
    return [
      { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
      assetCodeCol,
      { key: 'port', header: '端口', width: '80px', render: (r) => r.port || '—' },
      { key: 'protocol', header: '协议', width: '80px', render: (r) => r.protocol || '—' },
      { key: 'domain', header: '域名', width: '180px', render: (r) => r.domain || '—' },
      { key: 'subdomain', header: '子域名', width: '180px', render: (r) => r.subdomain || '—' },
      { key: 'title', header: '标题', width: '200px', render: (r) => r.title || '—' },
      { key: 'server', header: '服务', width: '140px', render: (r) => r.server || '—' },
      { key: 'product', header: '产品指纹', width: '160px', render: (r) => r.product || '—' },
      { key: 'api_source_platform', header: 'API 来源平台', width: '130px', render: (r) => r.api_source_platform || '—' },
      { key: 'api_fetch_mode', header: '获取方式', width: '100px', render: (r) => r.api_fetch_mode || '—' },
      { key: 'sync_batch', header: '同步批次', width: '100px', render: (r) => r.sync_batch || '—' },
      { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
    ]
  }, [tab, assetCodeCol])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="资产关联分析"
        extra={<span className="text-xs text-muted-foreground">组件 / 数据库 / OS / 端口 / 开放服务 / 权责</span>}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
        actions={
          <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
      />

      {tab !== 'os' && (
        <Card className="mt-4">
          <SearchInput
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索名称 / IP / 域名 / 产品"
          />
        </Card>
      )}

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="_key"
          emptyText={EMPTY_TEXT[tab]}
        />
      </div>
      {tab !== 'os' && (
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={setPage}
          onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
        />
      )}
    </PageContainer>
  )
}
