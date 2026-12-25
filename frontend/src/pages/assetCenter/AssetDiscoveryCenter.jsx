// 资产发现中心：直接展示四张清洗表（主机/终端、组件、明细、测绘），一行一个来源，不按 IP 合并
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import {
  Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
  SegmentedTabs,
} from '../../components/ui'

const TABS = [
  { key: 'host', label: '主机/终端' },
  { key: 'component', label: '组件' },
  { key: 'item', label: '明细' },
  { key: 'surface', label: '测绘' },
]

// 资产总览「查看明细」带过来的来源：原始来源名 → 清洗表来源编码
const URL_SOURCE_CODE = { qingteng: 'QT', jiaotu: 'JT', tianqing: 'TQ', intranet_mapping: 'FY' }

const SOURCE_LABELS = { QT: '青藤', JT: '椒图', TQ: '天擎', FY: '测绘' }
const TYPE_LABELS = { server: '服务器', terminal: '终端' }
const STATUS_LABELS = { online: '在线', offline: '离线', disabled: '停用', unknown: '未知' }
const SURFACE_KIND_LABELS = { ip: 'IP 行', service: '端口行' }

const text = (v) => (v === '' || v == null ? '' : String(v))
const label = (map, v) => (v ? (map[v] || v) : '')
const mono = { className: '!px-2 font-mono' }

function statusBadge(value, kind) {
  const tone = value === 'online' ? 'success' : value === 'offline' ? 'warning' : 'muted'
  return (
    <span className={`inline-flex rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${
      tone === 'success' ? 'bg-success/15 text-success' : tone === 'warning' ? 'bg-warning/15 text-warning' : 'bg-muted text-muted-foreground'
    }`}>
      {kind[value] || value || ''}
    </span>
  )
}

function sourceTag(code) {
  if (!code) return ''
  return (
    <span className="inline-flex rounded-full bg-primary/15 px-2 py-0.5 text-xs whitespace-nowrap text-primary">
      {label(SOURCE_LABELS, code)}
    </span>
  )
}

// 流转状态只有待认领 / 流转中 / 入库 / 退库；不进入流转的行（测绘端口行、缺 IPv4、缺真实 MAC）留空
const FLOW_VARIANT = {
  PENDING_CLAIM: 'bg-warning/15 text-warning',
  IN_FLOW: 'bg-primary/15 text-primary',
  IN_STORAGE: 'bg-success/15 text-success',
  OUT_OF_USE: 'bg-muted text-muted-foreground',
}

const FLOW_COLUMN = {
  key: 'flow_status',
  header: '状态',
  width: '90px',
  render: (r) => (r.flow_status
    ? <span className={`inline-flex rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${FLOW_VARIANT[r.flow_status] || 'bg-muted text-muted-foreground'}`}>{r.flow_status_label}</span>
    : ''),
}

const SURFACE_KIND_COLUMN = {
  key: 'surface_kind', header: 'IP 行 / 端口行', width: '150px',
  render: (r) => (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      {label(SURFACE_KIND_LABELS, r.surface_kind)}
      {r.surface_kind === 'service' && (r.port != null || r.protocol) && (
        <span className="font-mono text-xs text-muted-foreground">
          {[r.protocol, r.port].filter((v) => v !== '' && v != null).join(':')}
        </span>
      )}
    </span>
  ),
}

const COLUMNS = {
  host: {
    base: [
      { key: 'ip', header: 'IPv4', width: '132px', sticky: 'left', ...mono, render: (r) => text(r.ip) },
      { key: 'mac', header: 'MAC', width: '148px', ...mono, render: (r) => text(r.mac) },
      FLOW_COLUMN,
      { key: 'asset_name', header: '资产名称', width: '160px', render: (r) => text(r.asset_name) },
      { key: 'source_code', header: '来源', width: '80px', render: (r) => sourceTag(r.source_code) },
    ],
    extra: [
      { key: 'ipv6', header: 'IPv6', width: '220px', ...mono, render: (r) => text(r.ipv6) },
      { key: 'asset_type', header: '类型', width: '80px', render: (r) => label(TYPE_LABELS, r.asset_type) },
      { key: 'status', header: '在线状态', width: '90px', render: (r) => statusBadge(r.status, STATUS_LABELS) },
      { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => text(r.updated_at) },
    ],
  },
  surface: {
    base: [
      { key: 'ip', header: 'IPv4', width: '132px', sticky: 'left', ...mono, render: (r) => text(r.ip) },
      { key: 'mac', header: 'MAC', width: '148px', ...mono, render: (r) => text(r.mac) },
      FLOW_COLUMN,
      SURFACE_KIND_COLUMN,
      { key: 'source_code', header: '来源', width: '80px', render: (r) => sourceTag(r.source_code) },
    ],
    extra: [
      { key: 'ipv6', header: 'IPv6', width: '220px', ...mono, render: (r) => text(r.ipv6) },
      { key: 'state', header: '在线状态', width: '90px', render: (r) => statusBadge(r.state, STATUS_LABELS) },
      { key: 'discover_way', header: '探测方式', width: '110px', render: (r) => text(r.discover_way) },
      { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => text(r.updated_at) },
    ],
  },
  component: {
    base: [
      { key: 'host_ip', header: 'IP', width: '132px', sticky: 'left', ...mono, render: (r) => text(r.host_ip) },
      { key: 'name', header: '名称', width: '180px', render: (r) => text(r.name) },
      { key: 'source_code', header: '来源', width: '80px', render: (r) => sourceTag(r.source_code) },
    ],
    extra: [
      { key: 'component_kind', header: '组件类型', width: '120px', render: (r) => text(r.component_kind) },
      { key: 'version', header: '版本', width: '120px', render: (r) => text(r.version) },
      { key: 'hostname', header: '所属主机', width: '160px', render: (r) => text(r.hostname) },
    ],
  },
  item: {
    base: [
      { key: 'host_ip', header: 'IP', width: '132px', sticky: 'left', ...mono, render: (r) => text(r.host_ip) },
      { key: 'name', header: '名称', width: '180px', render: (r) => text(r.name) },
      { key: 'source_code', header: '来源', width: '80px', render: (r) => sourceTag(r.source_code) },
    ],
    extra: [
      { key: 'item_kind', header: '明细类型', width: '130px', render: (r) => text(r.item_kind) },
      { key: 'hostname', header: '所属主机', width: '160px', render: (r) => text(r.hostname) },
    ],
  },
}

const FETCHERS = {
  host: assetCenterApi.stdHosts,
  component: assetCenterApi.stdComponents,
  item: assetCenterApi.stdItems,
  surface: assetCenterApi.stdSurfaces,
}

const EMPTY_TEXT = {
  host: '清洗主机表暂无数据',
  component: '清洗组件表暂无数据',
  item: '清洗明细表暂无数据',
  surface: '清洗测绘表暂无数据',
}

export default function AssetDiscoveryCenter() {
  const [searchParams] = useSearchParams()
  const urlSource = URL_SOURCE_CODE[searchParams.get('source')] || ''
  const [tab, setTab] = useState(urlSource === 'FY' ? 'surface' : 'host')
  const [summary, setSummary] = useState(null)
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [source, setSource] = useState(urlSource && urlSource !== 'FY' ? urlSource : '')
  const [assetType, setAssetType] = useState('')
  const [surfaceKind, setSurfaceKind] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [showMore, setShowMore] = useState(false)

  const selectTab = (key) => {
    setTab(key)
    setPage(1)
    setKeyword('')
  }

  const loadSummary = useCallback(async () => {
    try {
      setSummary(await assetCenterApi.stdSummary())
    } catch {
      setSummary(null)
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const params = { q: keyword, page, page_size: pageSize }
      if (tab === 'host') {
        params.source_code = source
        params.asset_type = assetType
      }
      if (tab === 'surface') params.surface_kind = surfaceKind
      const res = await FETCHERS[tab](params)
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, source, assetType, surfaceKind, keyword, page, pageSize])

  useEffect(() => { loadSummary() }, [loadSummary])
  useEffect(() => { load() }, [load])

  const counts = useMemo(() => {
    const tables = summary?.tables || {}
    return Object.fromEntries(TABS.map((t) => [t.key, tables[t.key]?.std]))
  }, [summary])

  const columns = useMemo(() => {
    const spec = COLUMNS[tab] || COLUMNS.host
    return showMore ? [...spec.base, ...spec.extra] : spec.base
  }, [tab, showMore])

  return (
    <PageContainer>
      <PageHeader
        title="资产发现中心"
        extra={<span className="text-xs text-muted-foreground">四张清洗表 · 一行一个来源 · 不按 IP 合并</span>}
        actions={
          <button type="button" className="btn-secondary btn-sm" onClick={() => { loadSummary(); load() }} disabled={loading}>
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
      />

      <Card className="mt-4">
        <SegmentedTabs
          items={TABS.map((t) => ({ key: t.key, label: t.label, count: counts[t.key] }))}
          value={tab}
          onChange={selectTab}
        />
      </Card>

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[240px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder={tab === 'host' ? '搜索资产名称 / IPv4 / MAC' : tab === 'surface' ? '搜索 IPv4 / 资产名称 / 域名' : '搜索名称 / IP'}
          />
          {tab === 'host' && (
            <>
              <CompactSelect value={source} onChange={(e) => { setSource(e.target.value); setPage(1) }}>
                <option value="">全部来源</option>
                {Object.entries(SOURCE_LABELS).map(([code, name]) => (
                  <option key={code} value={code}>{name}</option>
                ))}
              </CompactSelect>
              <CompactSelect value={assetType} onChange={(e) => { setAssetType(e.target.value); setPage(1) }}>
                <option value="">全部类型</option>
                <option value="server">服务器</option>
                <option value="terminal">终端</option>
              </CompactSelect>
            </>
          )}
          {tab === 'surface' && (
            <CompactSelect value={surfaceKind} onChange={(e) => { setSurfaceKind(e.target.value); setPage(1) }}>
              <option value="">全部行</option>
              <option value="ip">IP 行</option>
              <option value="service">端口行</option>
            </CompactSelect>
          )}
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => setShowMore((v) => !v)}
          >
            {showMore ? '收起字段' : '更多字段'}
          </button>
        </div>
      </Card>

      {error ? (
        <div className="mt-4">
          <ErrorState description={error} onRetry={load} />
        </div>
      ) : (
        <>
          <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
            <DataTable
              columns={columns}
              data={rows}
              loading={loading}
              rowKey="id"
              emptyText={EMPTY_TEXT[tab]}
              emptyDescription={keyword ? '没有符合当前筛选条件的记录' : '清洗表暂无数据，请先同步来源数据并完成清洗'}
            />
          </div>
          <Pagination
            page={page}
            pageSize={pageSize}
            total={total}
            onPageChange={setPage}
            onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
          />
        </>
      )}
    </PageContainer>
  )
}
