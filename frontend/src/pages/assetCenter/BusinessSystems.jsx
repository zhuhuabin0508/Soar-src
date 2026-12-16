import { useCallback, useEffect, useMemo, useState } from 'react'
import { Plus, RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, CompactSelect, DataTable, EmptyState, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'

const MLPS_OPTIONS = [
  { value: '', label: '全部等保级别' },
  { value: '1', label: '一级' },
  { value: '2', label: '二级' },
  { value: '3', label: '三级' },
  { value: '4', label: '四级' },
  { value: 'NONE', label: '未定级' },
]

const SOURCE_LABELS = { VDC_SEED: 'VDC 种子', MANUAL: '手工录入', IMPORT: '台账导入' }

export default function BusinessSystems() {
  const canEdit = hasPermission('asset_list', 'edit')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [mlps, setMlps] = useState('')
  const [sourceType, setSourceType] = useState('')
  const [incomplete, setIncomplete] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [detail, setDetail] = useState(null)
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState({ system_name: '', category_l1: '', mlps_level: '', net_sec_owner: '', remark: '' })
  const [submitting, setSubmitting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.systems({
        keyword, mlps_level: mlps, source_type: sourceType,
        incomplete: incomplete ? 'true' : '', page, page_size: pageSize,
      })
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [keyword, mlps, sourceType, incomplete, page, pageSize])

  useEffect(() => { load() }, [load])

  const openDetail = useCallback(async (id) => {
    try {
      setDetail(await assetV7Api.systemDetail(id))
    } catch (e) {
      toast.error(e.message || '详情加载失败')
    }
  }, [])

  const submitForm = useCallback(async () => {
    if (!form.system_name.trim()) {
      toast.error('请填写系统名称')
      return
    }
    setSubmitting(true)
    try {
      const res = await assetV7Api.createSystem({
        system_name: form.system_name.trim(),
        category_l1: form.category_l1 || null,
        mlps_level: form.mlps_level || null,
        net_sec_owner: form.net_sec_owner || null,
        remark: form.remark || null,
      })
      toast.success(`已新增系统 ${res.system_code}`)
      setShowForm(false)
      setForm({ system_name: '', category_l1: '', mlps_level: '', net_sec_owner: '', remark: '' })
      load()
    } catch (e) {
      toast.error(e.message || '保存失败')
    } finally {
      setSubmitting(false)
    }
  }, [form, load])

  const removeRelation = useCallback(async (relId) => {
    const ok = await confirm({ title: '移除关联', message: '确认移除该资产与系统的关联？' })
    if (!ok) return
    try {
      await assetV7Api.removeRelation(relId)
      toast.success('已移除关联')
      if (detail?.system?.id) openDetail(detail.system.id)
      load()
    } catch (e) {
      toast.error(e.message || '移除失败')
    }
  }, [detail, openDetail, load])

  const columns = useMemo(() => ([
    { key: 'system_name', header: '系统名称', width: '220px', render: (r) => (
      <button type="button" className="text-left hover:underline" onClick={() => openDetail(r.id)}>{r.system_name}</button>
    ) },
    { key: 'system_code', header: '系统编码', width: '130px', className: 'font-mono text-xs', render: (r) => r.system_code || '—' },
    { key: 'category', header: '系统分类', width: '110px', render: (r) => r.category_l1 || '—' },
    { key: 'mlps', header: '等保级别', width: '90px', render: (r) => (r.mlps_level ? `${r.mlps_level} 级` : '—') },
    { key: 'critical', header: '是否关基', width: '90px', render: (r) => (r.is_critical_infra ? <Badge variant="danger">是</Badge> : '否') },
    { key: 'net_sec_org', header: '安全责任单位', width: '170px', render: (r) => r.net_sec_org_name || '—' },
    { key: 'biz_owner', header: '业务负责人', width: '110px', render: (r) => r.biz_owner || '—' },
    { key: 'ops_owner', header: '运维负责人', width: '110px', render: (r) => r.ops_owner || '—' },
    { key: 'developer', header: '开发商', width: '140px', render: (r) => r.developer_name || '—' },
    { key: 'asset_count', header: '关联资产数', width: '100px', className: 'tabular-nums', render: (r) => r.asset_count ?? 0 },
    {
      key: 'source_type',
      header: '数据来源',
      width: '120px',
      render: (r) => (
        <span className="flex items-center gap-1">
          {SOURCE_LABELS[r.source_type] || r.source_type}
          {r.source_type === 'VDC_SEED' && !r.net_sec_org_id && <Badge variant="warning">待完善</Badge>}
        </span>
      ),
    },
  ]), [openDetail])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="信息系统管理"
        extra={<span className="text-xs text-muted-foreground">业务系统主数据 · VDC 种子仅名称，其余字段待完善</span>}
        actions={
          <>
            {canEdit && (
              <button type="button" className="btn-primary btn-sm" onClick={() => setShowForm((v) => !v)}>
                <Plus className="mr-1 h-4 w-4" /> 新增系统
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      {showForm && (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <input
              className="input"
              placeholder="系统名称（必填）"
              value={form.system_name}
              onChange={(e) => setForm((f) => ({ ...f, system_name: e.target.value }))}
            />
            <input
              className="input"
              placeholder="系统分类"
              value={form.category_l1}
              onChange={(e) => setForm((f) => ({ ...f, category_l1: e.target.value }))}
            />
            <CompactSelect value={form.mlps_level} onChange={(e) => setForm((f) => ({ ...f, mlps_level: e.target.value }))}>
              <option value="">未定级</option>
              <option value="1">一级</option>
              <option value="2">二级</option>
              <option value="3">三级</option>
              <option value="4">四级</option>
            </CompactSelect>
            <input
              className="input"
              placeholder="网络安全责任人"
              value={form.net_sec_owner}
              onChange={(e) => setForm((f) => ({ ...f, net_sec_owner: e.target.value }))}
            />
            <input
              className="input md:col-span-2"
              placeholder="备注"
              value={form.remark}
              onChange={(e) => setForm((f) => ({ ...f, remark: e.target.value }))}
            />
          </div>
          <div className="mt-3 flex gap-2">
            <button type="button" className="btn-primary btn-sm" onClick={submitForm} disabled={submitting}>保存</button>
            <button type="button" className="btn-secondary btn-sm" onClick={() => setShowForm(false)}>取消</button>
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
            placeholder="搜索系统名称 / 编码"
          />
          <CompactSelect value={mlps} onChange={(e) => { setMlps(e.target.value); setPage(1) }}>
            {MLPS_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </CompactSelect>
          <CompactSelect value={sourceType} onChange={(e) => { setSourceType(e.target.value); setPage(1) }}>
            <option value="">全部来源</option>
            <option value="VDC_SEED">VDC 种子</option>
            <option value="MANUAL">手工录入</option>
            <option value="IMPORT">台账导入</option>
          </CompactSelect>
          <label className="flex items-center gap-1 text-xs text-muted-foreground">
            <input type="checkbox" checked={incomplete} onChange={(e) => { setIncomplete(e.target.checked); setPage(1) }} />
            仅看待完善
          </label>
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="id"
          emptyText="暂无信息系统"
          emptyDescription="新增系统或从导入中心导入信息系统主数据"
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />

      {detail && (
        <div className="fixed inset-0 z-40 flex justify-end bg-black/30" onMouseDown={() => setDetail(null)}>
          <div className="flex h-full w-full max-w-[720px] flex-col overflow-hidden bg-card" onMouseDown={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between border-b border-border px-5 py-4">
              <div>
                <div className="text-base font-medium">{detail.system.system_name}</div>
                <div className="mt-1 font-mono text-xs text-muted-foreground">{detail.system.system_code || '—'}</div>
              </div>
              <button type="button" className="btn-secondary btn-sm" onClick={() => setDetail(null)}>关闭</button>
            </div>
            <div className="flex-1 overflow-auto px-5 py-4">
              <div className="grid grid-cols-2 gap-4 text-sm">
                <div><span className="text-muted-foreground">系统分类：</span>{detail.system.category_l1 || '—'}</div>
                <div><span className="text-muted-foreground">等保级别：</span>{detail.system.mlps_level ? `${detail.system.mlps_level} 级` : '—'}</div>
                <div><span className="text-muted-foreground">安全责任单位：</span>{detail.system.net_sec_org_name || '—'}</div>
                <div><span className="text-muted-foreground">安全责任人：</span>{detail.system.net_sec_owner || '—'}</div>
                <div><span className="text-muted-foreground">业务负责人：</span>{detail.system.biz_owner || '—'}</div>
                <div><span className="text-muted-foreground">运维负责人：</span>{detail.system.ops_owner || '—'}</div>
                <div><span className="text-muted-foreground">开发商：</span>{detail.system.developer_name || '—'}</div>
                <div><span className="text-muted-foreground">关联资产数：</span>{detail.system.asset_count}</div>
              </div>
              <div className="mt-6 text-sm font-medium">关联资产</div>
              {(detail.assets || []).length === 0 && (
                <EmptyState title="暂无关联资产" description="可在资产录入时关联本系统，或在此新增关联" bordered />
              )}
              <div className="mt-2 space-y-2">
                {(detail.assets || []).map((item) => (
                  <div key={item.rel_id} className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-sm">
                    <div className="min-w-0">
                      <div className="truncate">{item.asset_name} <span className="font-mono text-xs text-muted-foreground">{item.asset_code}</span></div>
                      <div className="text-xs text-muted-foreground">{item.ip || '—'} · {item.category_l1_name || '—'} {item.is_primary ? '· 主系统' : ''}</div>
                    </div>
                    {canEdit && (
                      <button type="button" className="text-xs text-danger hover:underline" onClick={() => removeRelation(item.rel_id)}>
                        移除
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </PageContainer>
  )
}
