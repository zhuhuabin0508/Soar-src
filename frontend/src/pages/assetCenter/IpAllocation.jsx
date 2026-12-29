import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertCircle, Plus, RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import OrgTreeSelect from '../../components/OrgTreeSelect'
import {
  Badge, Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs,
} from '../../components/ui'

const TABS = [
  { key: 'vdc', label: 'VDC网段' },
  { key: 'org', label: '组织架构' },
  { key: 'business', label: '业务域' },
  { key: 'public', label: '公网地址' },
]

const EMPTY_TEXT = {
  vdc: '暂无 VDC 网段',
  org: '暂无组织架构网段数据',
  business: '暂无业务域数据',
  public: '暂无公网地址数据',
}

const EMPTY_FORM = {
  id: null,
  segment_name: '',
  cidr: '',
  org_node_id: '',
  remark: '',
  version: null,
}

const SOURCE_LABELS = { VDC_MIGRATION: 'VDC 迁移', MANUAL: '手工维护', IMPORT: '导入' }

export default function IpAllocation() {
  const canEdit = hasPermission('asset_list', 'edit')
  const [tab, setTab] = useState('vdc')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [summary, setSummary] = useState({ total: 0, bound: 0, unbound: 0 })
  const [note, setNote] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [bindStatus, setBindStatus] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [orgOptions, setOrgOptions] = useState([])
  const [form, setForm] = useState(null)
  const [submitting, setSubmitting] = useState(false)
  const [lookupIp, setLookupIp] = useState('')
  const [lookupResult, setLookupResult] = useState(null)
  const [showMore, setShowMore] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      if (tab === 'vdc') {
        const res = await assetV7Api.segments({
          segment_type: 'VDC_SAFETY',
          keyword,
          bind_status: bindStatus,
          page,
          page_size: pageSize,
        })
        setRows(res.items || [])
        setTotal(res.total || 0)
        setSummary(res.summary || { total: 0, bound: 0, unbound: 0 })
        setNote('')
      } else {
        const res = await assetCenterApi.ipAllocation(tab, { keyword, page, page_size: pageSize })
        setRows((res.items || []).map((row, index) => ({ ...row, _key: `${tab}-${index}` })))
        setTotal(res.total || 0)
        setNote(res.note || '')
      }
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, bindStatus, page, pageSize])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (tab !== 'vdc') return
    assetV7Api.orgOptions()
      .then((res) => setOrgOptions(res.items || []))
      .catch(() => setOrgOptions([]))
  }, [tab])

  const openCreate = () => setForm({ ...EMPTY_FORM, segment_name: '' })
  const openEdit = (row) => setForm({
    id: row.id,
    segment_name: row.segment_name || '',
    cidr: row.cidr || '',
    org_node_id: row.org_node_id ? String(row.org_node_id) : '',
    remark: row.remark || '',
    version: row.version,
  })

  const submitForm = async () => {
    if (!form.segment_name.trim() || !form.cidr.trim()) {
      toast.error('请填写网段名称和 CIDR')
      return
    }
    setSubmitting(true)
    const body = {
      segment_name: form.segment_name.trim(),
      segment_type: 'VDC_SAFETY',
      cidr: form.cidr.trim(),
      org_node_id: form.org_node_id ? Number(form.org_node_id) : null,
      remark: form.remark.trim() || null,
      version: form.version,
    }
    try {
      if (form.id) {
        await assetV7Api.updateSegment(form.id, body)
        toast.success('已保存 VDC 网段')
      } else {
        await assetV7Api.createSegment(body)
        toast.success('已新增 VDC 网段')
      }
      setForm(null)
      load()
    } catch (e) {
      toast.error(e.message || '保存失败')
    } finally {
      setSubmitting(false)
    }
  }

  const removeRow = async (row) => {
    const ok = await confirm({ title: '停用网段', message: `确认停用 ${row.cidr}？停用后认领不再用这条网段反查部门。` })
    if (!ok) return
    try {
      await assetV7Api.deleteSegment(row.id)
      toast.success('已停用网段')
      load()
    } catch (e) {
      toast.error(e.message || '停用失败')
    }
  }

  const runLookup = async () => {
    const ip = lookupIp.trim()
    if (!ip) {
      toast.error('请填写要反查的 IPv4')
      return
    }
    try {
      setLookupResult(await assetV7Api.segmentDeptByIp(ip))
    } catch (e) {
      setLookupResult(null)
      toast.error(e.message || '反查失败')
    }
  }

  const columns = useMemo(() => {
    if (tab === 'vdc') {
      const cols = [
        { key: 'cidr', header: 'VDC 网段', width: '160px', sticky: 'left', className: '!px-2 font-mono', render: (r) => r.cidr || '—' },
        {
          key: 'bind_status',
          header: '状态',
          width: '90px',
          render: (r) => (
            <Badge variant={r.bind_status === 'bound' ? 'success' : 'warning'}>
              {r.bind_status_name || (r.org_node_id ? '已绑定' : '未绑定')}
            </Badge>
          ),
        },
        { key: 'org_name', header: '部门', width: '180px', render: (r) => r.org_name || '—' },
      ]
      if (showMore) {
        cols.push(
          { key: 'level3_unit', header: '三级单位', width: '160px', render: (r) => r.level3_unit || '—' },
          { key: 'level2_unit', header: '二级单位', width: '180px', render: (r) => r.level2_unit || '—' },
          { key: 'level1_unit', header: '一级单位', width: '200px', render: (r) => r.level1_unit || '—' },
          { key: 'business_system', header: '业务系统', width: '180px', render: (r) => r.business_system || '—' },
          { key: 'source', header: '来源', width: '100px', render: (r) => SOURCE_LABELS[r.source] || r.source || '—' },
        )
      }
      cols.push({
        key: 'actions',
        header: '操作',
        width: '120px',
        sticky: showMore ? 'right' : undefined,
        render: (r) => (canEdit ? (
          <div className="flex gap-2 whitespace-nowrap">
            <button type="button" className="text-brand hover:underline" onClick={() => openEdit(r)}>维护</button>
            <button type="button" className="text-danger hover:underline" onClick={() => removeRow(r)}>停用</button>
          </div>
        ) : '—'),
      })
      return cols
    }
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
  }, [tab, canEdit, showMore])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="IP 段配发管理"
        extra={<span className="text-xs text-muted-foreground">VDC 网段按认领反查使用的安全域维护</span>}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1); setKeyword(''); setBindStatus(''); setForm(null); setLookupResult(null) }} />}
        actions={
          <>
            {tab === 'vdc' && canEdit && (
              <button type="button" className="btn-primary btn-sm" onClick={openCreate}>
                <Plus className="mr-1 h-4 w-4" /> 新增网段
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      {tab === 'vdc' && (
        <div className="mt-4 grid grid-cols-3 gap-3">
          <Card><div className="text-xs text-muted-foreground">VDC 网段</div><div className="mt-1 text-2xl tabular-nums">{summary.total}</div></Card>
          <Card><div className="text-xs text-muted-foreground">已绑定部门</div><div className="mt-1 text-2xl tabular-nums">{summary.bound}</div></Card>
          <Card><div className="text-xs text-muted-foreground">未绑定部门</div><div className="mt-1 text-2xl tabular-nums">{summary.unbound}</div></Card>
        </div>
      )}

      {note && (
        <Card className="mt-4 flex items-start gap-2 border-warning/40 p-3">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
          <span className="text-xs text-muted-foreground">{note}</span>
        </Card>
      )}

      {tab === 'vdc' && form && (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <input className="input" placeholder="网段名称（必填）" value={form.segment_name} onChange={(e) => setForm((f) => ({ ...f, segment_name: e.target.value }))} />
            <input className="input font-mono" placeholder="CIDR，例如 10.255.250.0/24" value={form.cidr} onChange={(e) => setForm((f) => ({ ...f, cidr: e.target.value }))} />
            <OrgTreeSelect
              items={orgOptions}
              value={form.org_node_id}
              onChange={(e) => setForm((f) => ({ ...f, org_node_id: e.target.value }))}
              placeholder="未绑定部门"
              emptyLabel="未绑定部门"
            />
            <input className="input" placeholder="备注" value={form.remark} onChange={(e) => setForm((f) => ({ ...f, remark: e.target.value }))} />
          </div>
          <div className="mt-3 flex gap-2">
            <button type="button" className="btn-primary btn-sm" onClick={submitForm} disabled={submitting}>保存</button>
            <button type="button" className="btn-secondary btn-sm" onClick={() => setForm(null)}>取消</button>
          </div>
        </Card>
      )}

      {tab === 'vdc' && (
        <Card className="mt-4">
          <div className="flex flex-wrap items-center gap-2">
            <input
              className="input max-w-xs font-mono"
              placeholder="输入 IPv4 反查部门和网段"
              value={lookupIp}
              onChange={(e) => setLookupIp(e.target.value)}
            />
            <button type="button" className="btn-secondary btn-sm" onClick={runLookup}>反查</button>
            {lookupResult && (
              <span className="text-xs text-muted-foreground">
                {lookupResult.matched
                  ? `命中 ${(lookupResult.segments || []).map((item) => item.cidr).join('、') || '网段'}，部门 ${lookupResult.org_name || '未绑定'}`
                  : '没有命中 VDC 网段'}
              </span>
            )}
          </div>
        </Card>
      )}

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[260px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder={tab === 'vdc' ? '搜索网段 / 绑定部门 / VDC 单位' : '搜索单位 / IP / 网段 / 业务系统'}
          />
          {tab === 'vdc' && (
            <CompactSelect value={bindStatus} onChange={(e) => { setBindStatus(e.target.value); setPage(1) }}>
              <option value="">全部绑定状态</option>
              <option value="bound">已绑定</option>
              <option value="unbound">未绑定</option>
            </CompactSelect>
          )}
          {tab === 'vdc' && (
            <button type="button" className="btn-secondary btn-sm" onClick={() => setShowMore((v) => !v)}>
              {showMore ? '收起字段' : '更多字段'}
            </button>
          )}
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey={tab === 'vdc' ? 'id' : '_key'}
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
