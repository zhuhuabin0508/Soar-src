import { useCallback, useEffect, useMemo, useState } from 'react'
import { Plus, RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { Modal } from '../../components/Dialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SegmentedTabs, SearchInput,
} from '../../components/ui'

const TABS = [
  { key: 'pending', label: '待审批' },
  { key: 'approved', label: '已通过' },
  { key: 'rejected', label: '已驳回' },
  { key: 'cancelled', label: '已撤回' },
  { key: 'all', label: '全部' },
]

const REASON_TYPES = [
  { value: 'OFFLINE', label: '下线' },
  { value: 'RELOCATE', label: '迁移' },
  { value: 'SCRAP', label: '报废' },
  { value: 'OTHER', label: '其他' },
]

const STATUS_VARIANT = {
  PENDING: 'warning',
  APPROVED: 'success',
  REJECTED: 'danger',
  CANCELLED: 'neutral',
}

export default function OutboundOrders() {
  const canApply = hasPermission('asset_list', 'edit')
  const [tab, setTab] = useState('pending')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [showApply, setShowApply] = useState(false)
  const [applyForm, setApplyForm] = useState({ asset_code: '', reason_type: 'OFFLINE', reason: '' })
  const [submitting, setSubmitting] = useState(false)
  const [showMore, setShowMore] = useState(false)
  const [rejectRow, setRejectRow] = useState(null)
  const [rejectReason, setRejectReason] = useState('')
  const [rejecting, setRejecting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.outboundOrders({ tab, keyword, page, page_size: pageSize })
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  const submitApply = useCallback(async () => {
    if (!applyForm.asset_code.trim()) {
      toast.error('请填写资产编号')
      return
    }
    if (applyForm.reason.trim().length < 5) {
      toast.error('请填写退库原因（至少 5 个字）')
      return
    }
    setSubmitting(true)
    try {
      const res = await assetV7Api.applyOutbound({
        asset_code: applyForm.asset_code.trim(),
        reason_type: applyForm.reason_type,
        reason: applyForm.reason.trim(),
      })
      toast.success(`退库申请已提交：${res.order_no}`)
      setShowApply(false)
      setApplyForm({ asset_code: '', reason_type: 'OFFLINE', reason: '' })
      load()
    } catch (e) {
      toast.error(e.message || '提交失败')
    } finally {
      setSubmitting(false)
    }
  }, [applyForm, load])

  const approve = useCallback(async (row) => {
    const ok = await confirm({
      title: '审批通过',
      message: `确认通过「${row.asset_name}」的退库申请？通过后该资产退出在用，不再计入台账总量。`,
      confirmText: '通过',
    })
    if (!ok) return
    try {
      await assetV7Api.approveOutbound(row.order_no, { version: row.version })
      toast.success('退库已通过，资产已退出在用')
      load()
    } catch (e) {
      toast.error(e.message || '审批失败')
    }
  }, [load])

  const openReject = useCallback((row) => {
    setRejectRow(row)
    setRejectReason('')
  }, [])

  const closeReject = useCallback(() => {
    if (rejecting) return
    setRejectRow(null)
    setRejectReason('')
  }, [rejecting])

  const submitReject = useCallback(async () => {
    if (!rejectRow) return
    const reason = rejectReason.trim()
    if (reason.length < 5) {
      toast.error('驳回原因至少 5 个字')
      return
    }
    setRejecting(true)
    try {
      await assetV7Api.rejectOutbound(rejectRow.order_no, { version: rejectRow.version, reason })
      toast.success('已驳回，资产保持在用')
      setRejectRow(null)
      setRejectReason('')
      load()
    } catch (e) {
      toast.error(e.message || '驳回失败')
    } finally {
      setRejecting(false)
    }
  }, [rejectRow, rejectReason, load])

  const cancel = useCallback(async (row) => {
    const ok = await confirm({
      title: '撤回申请',
      message: `确认撤回「${row.asset_name}」的退库申请？`,
      confirmText: '撤回',
    })
    if (!ok) return
    try {
      await assetV7Api.cancelOutbound(row.order_no, { version: row.version })
      toast.success('已撤回')
      load()
    } catch (e) {
      toast.error(e.message || '撤回失败')
    }
  }, [load])

  const columns = useMemo(() => {
    const cols = [
      { key: 'ip', header: 'IP', width: '132px', sticky: 'left', className: '!px-2 font-mono', render: (r) => r.ip || '—' },
      { key: 'asset_name', header: '资产名称', width: '160px', render: (r) => r.asset_name || '—' },
      { key: 'org_name', header: '部门', width: '140px', render: (r) => r.org_name || '—' },
      {
        key: 'status',
        header: '状态',
        width: '90px',
        render: (r) => (
          <span title={r.status_label}>
            <Badge variant={STATUS_VARIANT[r.status] || 'neutral'}>{r.status === 'PENDING' ? '流转中' : r.status_label}</Badge>
          </span>
        ),
      },
    ]
    if (showMore) {
      cols.push(
        { key: 'order_no', header: '退库单号', width: '150px', className: 'font-mono text-xs', render: (r) => r.order_no },
        { key: 'asset_code', header: '资产编号', width: '130px', className: 'font-mono text-xs', render: (r) => r.asset_code || '—' },
        { key: 'category', header: '资产类别', width: '90px', render: (r) => r.category_l1_name || '—' },
        { key: 'reason_type', header: '退库原因类型', width: '110px', render: (r) => r.reason_type_name || '—' },
        { key: 'reason', header: '退库原因', width: '200px', render: (r) => r.reason || '—' },
        { key: 'applicant', header: '申请人', width: '80px', render: (r) => r.applicant_name || '—' },
        { key: 'applied_at', header: '申请时间', width: '150px', render: (r) => r.applied_at || '—' },
        { key: 'reviewed_at', header: '审批时间', width: '150px', render: (r) => r.reviewed_at || '—' },
      )
    }
    cols.push({
      key: '_actions',
      header: '操作',
      width: '140px',
      sticky: 'right',
      render: (r) => (
        <div className="flex gap-2 whitespace-nowrap">
          {canApply && r.status === 'PENDING' && (
            <>
              <button type="button" className="text-xs text-brand hover:underline" onClick={() => approve(r)}>通过</button>
              <button type="button" className="text-xs text-danger hover:underline" onClick={() => openReject(r)}>驳回</button>
              <button type="button" className="text-xs text-muted-foreground hover:underline" onClick={() => cancel(r)}>撤回</button>
            </>
          )}
        </div>
      ),
    })
    return cols
  }, [canApply, approve, openReject, cancel, showMore])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="退库管理"
        extra={<span className="text-xs text-muted-foreground">资产管理员发起 → 系统管理员审批；申请人不能审批本人提交</span>}
        actions={
          <>
            {canApply && (
              <button type="button" className="btn-primary btn-sm" onClick={() => setShowApply((v) => !v)}>
                <Plus className="mr-1 h-4 w-4" /> 发起退库
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
      />

      {showApply && (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <input
              className="input"
              placeholder="资产编号（ZA-...）"
              value={applyForm.asset_code}
              onChange={(e) => setApplyForm((f) => ({ ...f, asset_code: e.target.value }))}
            />
            <CompactSelect
              value={applyForm.reason_type}
              onChange={(e) => setApplyForm((f) => ({ ...f, reason_type: e.target.value }))}
            >
              {REASON_TYPES.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </CompactSelect>
            <textarea
              className="input md:col-span-2"
              rows={2}
              placeholder="退库原因（至少 5 个字）"
              value={applyForm.reason}
              onChange={(e) => setApplyForm((f) => ({ ...f, reason: e.target.value }))}
            />
          </div>
          <div className="mt-3 flex items-center gap-2">
            <button type="button" className="btn-primary btn-sm" onClick={submitApply} disabled={submitting}>
              提交申请
            </button>
            <button type="button" className="btn-secondary btn-sm" onClick={() => setShowApply(false)}>
              取消
            </button>
            <span className="text-xs text-muted-foreground">报废原因仅作分类，报废凭证流程二期上线</span>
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
            placeholder="搜索退库单号 / 资产编号 / 名称 / IP"
          />
          <button type="button" className="btn-secondary btn-sm" onClick={() => setShowMore((v) => !v)}>
            {showMore ? '收起字段' : '更多字段'}
          </button>
          <span className="text-xs text-muted-foreground">共 {total} 条</span>
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="order_no"
          emptyText={tab === 'pending' ? '暂无待审批退库申请' : '暂无记录'}
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />

      <Modal
        open={Boolean(rejectRow)}
        title="驳回退库"
        onClose={closeReject}
        size="sm"
        footer={(
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={closeReject} disabled={rejecting}>
              取消
            </button>
            <button type="button" className="btn-primary btn-sm" onClick={submitReject} disabled={rejecting}>
              {rejecting ? '提交中…' : '确认驳回'}
            </button>
          </>
        )}
      >
        {rejectRow && (
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">
              驳回「{rejectRow.asset_name || rejectRow.ip}」的退库申请后，资产保持在用。
            </p>
            <label className="block space-y-1.5">
              <span className="text-xs text-muted-foreground">驳回原因</span>
              <textarea
                className="min-h-[96px] w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-brand"
                maxLength={200}
                placeholder="至少 5 个字"
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
              />
            </label>
          </div>
        )}
      </Modal>
    </PageContainer>
  )
}
