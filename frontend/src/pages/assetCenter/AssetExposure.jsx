import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, Radar, RefreshCw } from 'lucide-react'
import { govCloudApi } from '../../api/govcloud'
import { toast } from '../../store/toastStore'
import {
  Card, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs,
} from '../../components/ui'

const TABS = [
  { key: 'hosts', label: '暴露资产' },
  { key: 'services', label: '端口服务' },
  { key: 'tasks', label: '探测任务' },
]

export default function AssetExposure() {
  const [tab, setTab] = useState('hosts')
  const [meta, setMeta] = useState(null)
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [exporting, setExporting] = useState(false)

  const group = (meta?.groups || []).find((item) => item.code === 'intranet_mapping')
  const hostTable = group?.tables?.find((item) => String(item.code).startsWith('intranet_mapping_host'))
  const serviceTable = group?.tables?.find((item) => String(item.code).startsWith('intranet_mapping_service'))
  const currentTable = tab === 'services' ? serviceTable : hostTable

  const loadMeta = useCallback(async () => {
    try {
      setMeta(await govCloudApi.meta())
    } catch (e) {
      setError(e.message || '加载测绘来源失败')
    }
  }, [])

  const load = useCallback(async () => {
    if (tab === 'tasks') {
      setRows([])
      setTotal(0)
      setLoading(false)
      return
    }
    if (!currentTable?.code) {
      setRows([])
      setTotal(0)
      setLoading(false)
      return
    }
    setLoading(true)
    setError('')
    try {
      const res = await govCloudApi.list({
        resource_type: currentTable.code,
        keyword,
        page,
        page_size: pageSize,
      })
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, currentTable?.code, keyword, page, pageSize])

  useEffect(() => { loadMeta() }, [loadMeta])
  useEffect(() => { load() }, [load])

  const columns = useMemo(() => {
    if (tab === 'services') {
      return [
        { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
        { key: 'port', header: '端口', width: '80px', numeric: true, render: (r) => r.port ?? '—' },
        { key: 'protocol', header: '协议', width: '80px', render: (r) => r.protocol || '—' },
        { key: 'domain', header: '域名', width: '180px', render: (r) => r.domain || '—' },
        { key: 'subdomain', header: '子域名', width: '180px', render: (r) => r.subdomain || '—' },
        { key: 'title', header: '标题', width: '200px', render: (r) => r.title || '—' },
        { key: 'server', header: '服务', width: '140px', render: (r) => r.server || '—' },
        { key: 'product', header: '产品指纹', width: '160px', render: (r) => r.product || '—' },
        { key: 'lastchecktime', header: '最近测绘', width: '160px', render: (r) => r.lastchecktime || '—' },
      ]
    }
    return [
      { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
      { key: 'name', header: '资产名称', width: '180px', render: (r) => r.name || '—' },
      { key: 'state_label', header: '状态', width: '80px', render: (r) => r.state_label || '—' },
      { key: 'asset_level', header: '资产等级', width: '100px', render: (r) => r.asset_level || '—' },
      { key: 'port_size', header: '端口数', width: '80px', numeric: true, render: (r) => r.port_size ?? '—' },
      { key: 'computer_room', header: '机房', width: '140px', render: (r) => r.computer_room || '—' },
      { key: 'city', header: '城市', width: '100px', render: (r) => r.city || '—' },
      { key: 'province', header: '省份', width: '100px', render: (r) => r.province || '—' },
      { key: 'company', header: '管理单元', width: '160px', render: (r) => r.company || '—' },
      { key: 'business_app', header: '业务系统', width: '160px', render: (r) => r.business_app || '—' },
      { key: 'hostname', header: '主机名', width: '160px', render: (r) => r.hostname || '—' },
      { key: 'mac', header: 'MAC', width: '140px', className: 'font-mono', render: (r) => r.mac || '—' },
    ]
  }, [tab])

  const handleExport = async () => {
    if (!currentTable?.code) return
    setExporting(true)
    try {
      await govCloudApi.exportCsv(currentTable.code, keyword, currentTable.label || 'intranet_mapping')
    } catch (e) {
      toast.error(e.message || '导出失败')
    } finally {
      setExporting(false)
    }
  }

  if (error && tab !== 'tasks') {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="暴露面测绘"
        extra={<span className="text-xs text-muted-foreground">数据来源：内网资产测绘（Foeye3）</span>}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
        actions={
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={() => { loadMeta(); load() }} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            {tab !== 'tasks' && (
              <button type="button" className="btn-secondary btn-sm" onClick={handleExport} disabled={exporting || !currentTable}>
                <Download className="mr-1 h-4 w-4" /> {exporting ? '导出中…' : '导出'}
              </button>
            )}
          </>
        }
      />

      {tab === 'tasks' ? (
        <Card className="mt-4">
          <div className="flex flex-col items-center gap-3 py-16 text-center">
            <Radar className="h-8 w-8 text-muted-foreground" />
            <div className="text-sm font-medium text-foreground">探测任务暂不可用</div>
            <div className="max-w-xl text-xs text-muted-foreground">
              当前测绘平台只提供资产/端口只读查询，没有扫描任务接口。需补数据后方可展示任务列表与发起探测。
            </div>
          </div>
        </Card>
      ) : (
        <>
          <div className="mt-4 grid grid-cols-2 gap-3 xl:grid-cols-4">
            <Card className="p-4">
              <div className="text-xs text-muted-foreground">暴露 IP</div>
              <div className="mt-1 text-2xl font-bold tabular-nums text-foreground">{Number(hostTable?.total || 0).toLocaleString()}</div>
            </Card>
            <Card className="p-4">
              <div className="text-xs text-muted-foreground">端口服务</div>
              <div className="mt-1 text-2xl font-bold tabular-nums text-foreground">{Number(serviceTable?.total || 0).toLocaleString()}</div>
            </Card>
            <Card className="p-4">
              <div className="text-xs text-muted-foreground">当前列表</div>
              <div className="mt-1 text-2xl font-bold tabular-nums text-foreground">{Number(total || 0).toLocaleString()}</div>
            </Card>
            <Card className="p-4">
              <div className="text-xs text-muted-foreground">数据来源</div>
              <div className="mt-1 text-sm font-medium text-foreground">内网资产测绘</div>
            </Card>
          </div>

          <Card className="mt-4">
            <SearchInput
              value={keyword}
              onChange={(value) => { setKeyword(value); setPage(1) }}
              onClear={() => { setKeyword(''); setPage(1) }}
              placeholder="搜索 IP / 名称 / 域名 / 产品"
            />
          </Card>

          <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
            <DataTable
              columns={columns}
              data={rows}
              loading={loading}
              rowKey="id"
              emptyText="暂无测绘数据"
              emptyDescription="请先在资产发现页完成内网测绘同步"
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
