import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs,
} from '../../components/ui'
import { inputCls } from '../../components/property/FormControls'

const TABS = [
  { key: 'hosts', label: '主机防护' },
  { key: 'terminals', label: '终端防护' },
]

export default function AssetProtection() {
  const canExport = hasPermission('asset_list', 'export')
  const [tab, setTab] = useState('hosts')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [department, setDepartment] = useState('')
  const [installed, setInstalled] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [exporting, setExporting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const params = { keyword, department, installed, page, page_size: pageSize }
      const res = tab === 'hosts'
        ? await assetCenterApi.protectionHosts(params)
        : await assetCenterApi.protectionTerminals(params)
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, department, installed, page, pageSize])

  useEffect(() => { load() }, [load])

  const columns = useMemo(() => {
    if (tab === 'hosts') {
      return [
        { key: 'name', header: '资产名称', width: '170px', render: (r) => r.name || '—' },
        { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
        { key: 'department', header: '部门', width: '180px', render: (r) => r.department || '—' },
        { key: 'asset_category', header: '资产类别', width: '110px', render: (r) => r.asset_category || '—' },
        { key: 'biz_group', header: '业务系统', width: '150px', render: (r) => r.biz_group || '—' },
        { key: 'host_protection', header: '防护状态', width: '100px', render: (r) => (
          <span className={`rounded-full px-2 py-0.5 text-xs ${r.host_protection === '已安装' ? 'bg-success/15 text-success' : 'bg-warning/15 text-warning'}`}>
            {r.host_protection || '—'}
          </span>
        ) },
        { key: 'status_label', header: '状态', width: '80px', render: (r) => r.status_label || '—' },
        { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
      ]
    }
    return [
      { key: 'name', header: '资产名称', width: '170px', render: (r) => r.name || '—' },
      { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
      { key: 'department', header: '部门', width: '160px', render: (r) => r.department || '—' },
      { key: 'asset_category', header: '资产类别', width: '110px', render: (r) => r.asset_category || '—' },
      { key: 'mac', header: 'MAC', width: '140px', className: 'font-mono', render: (r) => r.mac || '—' },
      { key: 'protection', header: '防护状态', width: '100px', render: (r) => (
        <span className={`rounded-full px-2 py-0.5 text-xs ${r.protection === '已安装' ? 'bg-success/15 text-success' : 'bg-warning/15 text-warning'}`}>
          {r.protection || '—'}
        </span>
      ) },
      { key: 'status_label', header: '状态', width: '80px', render: (r) => r.status_label || '—' },
      { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
    ]
  }, [tab])

  const handleExport = async () => {
    setExporting(true)
    try {
      await assetCenterApi.exportProtection(tab, { keyword, department, installed })
    } catch (e) {
      toast.error(e.message || '导出失败')
    } finally {
      setExporting(false)
    }
  }

  return (
    <PageContainer>
      <PageHeader
        title="安全防护"
        extra={<span className="text-xs text-muted-foreground">与资产信息总览一致，按 IP 对照主机/终端清洗表</span>}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
        actions={
          <>
            {canExport && (
              <button type="button" className="btn-secondary btn-sm" onClick={handleExport} disabled={exporting}>
                <Download className="mr-1 h-4 w-4" /> {exporting ? '导出中…' : '导出明细'}
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[240px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索名称 / IP / MAC"
          />
          <input
            className={`${inputCls} h-9 w-[180px]`}
            value={department}
            onChange={(e) => { setDepartment(e.target.value); setPage(1) }}
            placeholder="部门名称或路径"
          />
          <CompactSelect value={installed} onChange={(e) => { setInstalled(e.target.value); setPage(1) }}>
            <option value="">全部防护状态</option>
            <option value="installed">已安装</option>
            <option value="uninstalled">未安装</option>
          </CompactSelect>
        </div>
      </Card>

      {error ? (
        <div className="mt-4"><ErrorState description={error} onRetry={load} /></div>
      ) : (
        <>
          <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
            <DataTable
              columns={columns}
              data={rows}
              loading={loading}
              rowKey="asset_id"
              emptyText="暂无防护数据"
              emptyDescription="资产信息总览里还没有对应类别的入库资产"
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
