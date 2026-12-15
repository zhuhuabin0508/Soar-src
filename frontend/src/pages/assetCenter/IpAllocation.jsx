import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertCircle, RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import {
  Card, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs,
} from '../../components/ui'

const TABS = [
  { key: 'org', label: '组织架构' },
  { key: 'security', label: '安全域' },
  { key: 'business', label: '业务域' },
  { key: 'public', label: '公网地址' },
]

const EMPTY_TEXT = {
  org: '暂无组织架构网段数据',
  security: '暂无安全域网段数据',
  business: '暂无业务域数据',
  public: '暂无公网地址数据',
}

export default function IpAllocation() {
  const [tab, setTab] = useState('org')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [note, setNote] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetCenterApi.ipAllocation(tab, { keyword, page, page_size: pageSize })
      setRows((res.items || []).map((row, index) => ({ ...row, _key: `${tab}-${index}` })))
      setTotal(res.total || 0)
      setNote(res.note || '')
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  const columns = useMemo(() => {
    if (tab === 'org') {
      return [
        { key: 'department', header: '所属单位/部门', width: '240px', render: (r) => r.department || '—' },
        { key: 'applicant_department', header: '申请单位', width: '200px', render: (r) => r.applicant_department || '—' },
        { key: 'ip_address', header: 'IP 地址', width: '150px', className: 'font-mono tabular-nums', render: (r) => r.ip_address || '—' },
        { key: 'mask', header: '掩码', width: '90px', render: (r) => r.mask || '—' },
        { key: 'network_type', header: '网络类型', width: '120px', render: (r) => r.network_type || '—' },
        { key: 'cloud_env_type', header: '云环境', width: '110px', render: (r) => r.cloud_env_type || '—' },
      ]
    }
    if (tab === 'security') {
      return [
        { key: 'cidr', header: 'VDC 网段', width: '170px', className: 'font-mono', render: (r) => r.cidr || '—' },
        { key: 'level1_unit', header: '一级单位', width: '240px', render: (r) => r.level1_unit || '—' },
        { key: 'level2_unit', header: '二级单位', width: '220px', render: (r) => r.level2_unit || '—' },
        { key: 'level3_unit', header: '三级单位', width: '160px', render: (r) => r.level3_unit || '—' },
        { key: 'business_system', header: '关联业务系统', width: '220px', render: (r) => r.business_system || '—' },
        { key: 'cloud_type', header: '云类型', width: '100px', render: (r) => r.cloud_type || '—' },
      ]
    }
    if (tab === 'business') {
      return [
        { key: 'unit', header: '三级单位', width: '260px', render: (r) => r.unit || '—' },
        { key: 'cidr_count', header: '网段数', width: '110px', numeric: true, render: (r) => r.cidr_count ?? 0 },
        { key: 'system_count', header: '业务系统数', width: '120px', numeric: true, render: (r) => r.system_count ?? 0 },
      ]
    }
    return [
      { key: 'ip_address', header: 'IP 地址', width: '150px', className: 'font-mono tabular-nums', render: (r) => r.ip_address || '—' },
      { key: 'floatip_address', header: '浮动 IP', width: '150px', className: 'font-mono', render: (r) => r.floatip_address || '—' },
      { key: 'bandwidth', header: '带宽', width: '100px', render: (r) => r.bandwidth || '—' },
      { key: 'bind_instance', header: '绑定实例', width: '220px', render: (r) => r.bind_instance || '—' },
      { key: 'department', header: '所属单位', width: '200px', render: (r) => r.department || '—' },
      { key: 'cloud_env_type', header: '云环境', width: '110px', render: (r) => r.cloud_env_type || '—' },
      { key: 'ip_type', header: 'IP 类型', width: '100px', render: (r) => r.ip_type || '—' },
    ]
  }, [tab])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="IP 段配发管理"
        extra={<span className="text-xs text-muted-foreground">组织架构 / 安全域 / 业务域 / 公网地址</span>}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
        actions={
          <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
      />

      {note && (
        <Card className="mt-4 flex items-start gap-2 border-warning/40 p-3">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
          <span className="text-xs text-muted-foreground">{note}</span>
        </Card>
      )}

      <Card className="mt-4">
        <SearchInput
          value={keyword}
          onChange={(value) => { setKeyword(value); setPage(1) }}
          onClear={() => { setKeyword(''); setPage(1) }}
          placeholder="搜索单位 / IP / 网段 / 业务系统"
        />
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="_key"
          emptyText={EMPTY_TEXT[tab]}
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
