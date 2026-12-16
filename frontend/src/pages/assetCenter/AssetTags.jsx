import { useCallback, useEffect, useMemo, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SegmentedTabs, Skeleton,
} from '../../components/ui'

const TABS = [
  { key: 'dict', label: '标签字典' },
  { key: 'batch', label: '批量打标' },
  { key: 'changes', label: '变更记录' },
]

const DIMENSION_LABELS = { RISK: '风险', ASSET_SUBTYPE: '资产子类' }
const RISK_OPTIONS = [
  { value: '', label: '不修改风险标签' },
  { value: 'HIGH', label: '高' },
  { value: 'MEDIUM', label: '中' },
  { value: 'LOW', label: '低' },
  { value: 'NONE', label: '清除风险标签' },
]

export default function AssetTags() {
  const canEdit = hasPermission('asset_list', 'edit')
  const [tab, setTab] = useState('dict')
  const [tags, setTags] = useState([])
  const [changes, setChanges] = useState([])
  const [changeTotal, setChangeTotal] = useState(0)
  const [changePage, setChangePage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [batchForm, setBatchForm] = useState({ codes: '', risk: '', subtype: '', reason: '' })
  const [submitting, setSubmitting] = useState(false)
  const [result, setResult] = useState(null)

  const loadTags = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.tags()
      setTags(res.items || [])
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  const loadChanges = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.tagChanges({ page: changePage, page_size: 20 })
      setChanges(res.items || [])
      setChangeTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [changePage])

  useEffect(() => {
    if (tab === 'changes') loadChanges()
    else if (tab === 'dict') loadTags()
  }, [tab, loadChanges, loadTags])

  const riskTags = useMemo(() => tags.filter((t) => t.dimension_code === 'RISK'), [tags])
  const subtypeTags = useMemo(
    () => tags.filter((t) => t.dimension_code === 'ASSET_SUBTYPE' && t.status === 'ACTIVE'),
    [tags],
  )

  const submitBatch = useCallback(async () => {
    const codes = batchForm.codes.split(/[\s,;]+/).map((c) => c.trim()).filter(Boolean)
    if (!codes.length) {
      toast.error('请粘贴要打标的资产编号')
      return
    }
    if (!batchForm.risk && !batchForm.subtype) {
      toast.error('请至少选择一项要修改的标签')
      return
    }
    if (batchForm.reason.trim().length < 2) {
      toast.error('请填写变更原因（至少 2 个字）')
      return
    }
    const ok = await confirm({
      title: '批量打标',
      message: `将对 ${codes.length} 条资产执行打标，变更原因：${batchForm.reason.trim()}。确认提交？`,
      confirmText: '提交',
    })
    if (!ok) return
    setSubmitting(true)
    try {
      const res = await assetV7Api.batchTag({
        asset_codes: codes,
        risk: batchForm.risk || null,
        subtype: batchForm.subtype || null,
        reason: batchForm.reason.trim(),
      })
      setResult(res)
      toast.success(`成功 ${res.success} 条，跳过 ${res.skipped} 条，失败 ${res.failed?.length || 0} 条`)
      setBatchForm((f) => ({ ...f, codes: '', reason: '' }))
    } catch (e) {
      toast.error(e.message || '提交失败')
    } finally {
      setSubmitting(false)
    }
  }, [batchForm])

  const dictColumns = useMemo(() => ([
    { key: 'tag_code', header: '标签编码', width: '140px', className: 'font-mono text-xs', render: (r) => r.tag_code },
    { key: 'tag_name', header: '标签名称', width: '120px', render: (r) => r.tag_name },
    { key: 'dimension', header: '维度', width: '100px', render: (r) => DIMENSION_LABELS[r.dimension_code] || r.dimension_code },
    { key: 'applicable', header: '适用资产类别', width: '130px', render: (r) => r.applicable_category || '全部' },
    { key: 'sort_no', header: '排序', width: '80px', className: 'tabular-nums', render: (r) => r.sort_no },
    { key: 'is_system', header: '系统内置', width: '90px', render: (r) => (r.is_system ? '是' : '否') },
    {
      key: 'status',
      header: '状态',
      width: '90px',
      render: (r) => <Badge variant={r.status === 'ACTIVE' ? 'success' : 'neutral'}>{r.status === 'ACTIVE' ? '启用' : '停用'}</Badge>,
    },
  ]), [])

  const changeColumns = useMemo(() => ([
    { key: 'created_at', header: '时间', width: '150px', render: (r) => r.created_at },
    { key: 'asset_code', header: '资产编号', width: '130px', className: 'font-mono text-xs', render: (r) => r.asset_code || '—' },
    { key: 'asset_name', header: '资产名称', width: '180px', render: (r) => r.asset_name || '—' },
    { key: 'dimension', header: '标签维度', width: '110px', render: (r) => DIMENSION_LABELS[r.dimension] || r.dimension },
    { key: 'before_value', header: '原值', width: '100px', render: (r) => r.before_value || '—' },
    { key: 'after_value', header: '新值', width: '100px', render: (r) => r.after_value || '—' },
    { key: 'reason', header: '变更原因', width: '200px', render: (r) => r.reason || '—' },
    { key: 'operator_name', header: '操作人', width: '100px', render: (r) => r.operator_name || '—' },
    { key: 'source', header: '来源', width: '80px', render: (r) => r.source },
  ]), [])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={() => (tab === 'changes' ? loadChanges() : loadTags())} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="分类标签"
        extra={<span className="text-xs text-muted-foreground">五维标签：风险与子类可写，类型/认领状态/来源/归属单位自动派生</span>}
        actions={
          <button type="button" className="btn-secondary btn-sm" onClick={() => (tab === 'changes' ? loadChanges() : loadTags())} disabled={loading}>
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={setTab} />}
      />

      {tab === 'dict' && (
        <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
          <DataTable columns={dictColumns} data={tags} loading={loading} rowKey="id" emptyText="暂无标签" />
        </div>
      )}

      {tab === 'batch' && (
        <Card className="mt-4 space-y-3">
          <div>
            <div className="mb-1 text-sm font-medium">资产范围</div>
            <textarea
              className="input"
              rows={4}
              placeholder="粘贴资产编号（每行一个或用逗号分隔，最多 1000 个）"
              value={batchForm.codes}
              onChange={(e) => setBatchForm((f) => ({ ...f, codes: e.target.value }))}
            />
          </div>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <select
              className="input"
              value={batchForm.risk}
              onChange={(e) => setBatchForm((f) => ({ ...f, risk: e.target.value }))}
            >
              {RISK_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
            </select>
            <select
              className="input"
              value={batchForm.subtype}
              onChange={(e) => setBatchForm((f) => ({ ...f, subtype: e.target.value }))}
            >
              <option value="">不修改资产子类</option>
              {subtypeTags.map((item) => (
                <option key={item.id} value={item.tag_code}>
                  {item.tag_name}（{item.applicable_category === 'IOT' ? '物联网' : '终端'}）
                </option>
              ))}
            </select>
            <input
              className="input"
              placeholder="变更原因（必填，2–200 字）"
              value={batchForm.reason}
              onChange={(e) => setBatchForm((f) => ({ ...f, reason: e.target.value }))}
            />
          </div>
          <div className="flex items-center gap-3">
            <button type="button" className="btn-primary btn-sm" onClick={submitBatch} disabled={submitting || !canEdit}>
              预览并提交
            </button>
            <span className="text-xs text-muted-foreground">
              终端子类仅适用于终端资产，物联网子类仅适用于物联网设备；不匹配行会计入失败
            </span>
          </div>
          {result && (
            <div className="rounded-lg border border-border p-3 text-sm">
              <div>成功 {result.success} 条，跳过 {result.skipped} 条，失败 {result.failed?.length || 0} 条</div>
              {(result.failed || []).length > 0 && (
                <ul className="mt-2 space-y-1 text-xs text-danger">
                  {result.failed.slice(0, 10).map((item) => (
                    <li key={item.asset_code}>{item.asset_code}：{item.reason}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </Card>
      )}

      {tab === 'changes' && (
        <>
          <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
            <DataTable
              columns={changeColumns}
              data={changes}
              loading={loading}
              rowKey="id"
              emptyText="暂无标签变更记录"
            />
          </div>
          <Pagination
            page={changePage}
            pageSize={20}
            total={changeTotal}
            onPageChange={setChangePage}
            onPageSizeChange={() => setChangePage(1)}
          />
        </>
      )}

      {loading && tab === 'dict' && tags.length === 0 && <Skeleton lines={6} className="mt-4" />}
    </PageContainer>
  )
}
