import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CheckCircle2, RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { Modal } from '../../components/Dialog'
import { useAuthStore } from '../../store/authStore'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SegmentedTabs, SearchInput,
} from '../../components/ui'

const TABS = [
  { key: 'pending', label: '待入库' },
  { key: 'rejected', label: '已退回' },
  { key: 'approved', label: '已通过' },
  { key: 'all', label: '全部' },
]

const STATUS_VARIANT = {
  PENDING: 'warning',
  APPROVED: 'success',
  REJECTED: 'danger',
  CANCELLED: 'neutral',
}

export default function InboundOrders() {
  const canConfirm = hasPermission('asset_list', 'edit')
  const navigate = useNavigate()
  const currentUserId = useAuthStore((s) => s.user?.id)
  const [tab, setTab] = useState('pending')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [selected, setSelected] = useState([])
  const [batchBusy, setBatchBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [showMore, setShowMore] = useState(false)
  const [rejectRow, setRejectRow] = useState(null)
  const [rejectReason, setRejectReason] = useState('')
  const [rejecting, setRejecting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.inboundOrders({ tab, keyword, page, page_size: pageSize })
      setRows(res.items || [])
      setTotal(res.total || 0)
      setSelected((prev) => prev.filter((no) => (res.items || []).some((row) => row.order_no === no)))
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [tab, keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  const batchApprove = useCallback(async () => {
    if (!selected.length) return
    const ok = await confirm({
      title: '批量确认入库',
      message: `确认将选中的 ${selected.length} 条待入库单入库？逐条独立处理，失败项会单独列出。`,
      confirmText: '批量确认',
    })
    if (!ok) return
    setBatchBusy(true)
    try {
      const orders = selected
        .map((no) => rows.find((row) => row.order_no === no))
        .filter(Boolean)
        .map((row) => ({ order_no: row.order_no, version: row.version }))
      const res = await assetV7Api.batchApproveInbound(orders)
      const success = res.success?.length || 0
      const failed = res.failed || []
      if (success) toast.success(`已入库 ${success} 条`)
      if (failed.length) toast.error(`${failed.length} 条失败：${failed[0].reason}`)
      setSelected([])
      load()
    } catch (e) {
      toast.error(e.message || '批量确认失败')
    } finally {
      setBatchBusy(false)
    }
  }, [selected, rows, load])

  const approve = useCallback(async (row) => {
    const ok = await confirm({
      title: '确认入库',
      message: `确认将「${row.asset_name}」（${row.asset_code}）入库？确认后该资产进入台账统计口径。`,
      confirmText: '确认入库',
    })
    if (!ok) return
    try {
      const res = await assetV7Api.approveInbound(row.order_no, { version: row.version })
      toast.success(`已入库，资产编号 ${res.asset_code}`)
      load()
    } catch (e) {
      toast.error(e.message || '确认失败')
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
    // 退回原因必填 5–200 字（V7 §4.6.4）
    if (reason.length < 5) {
      toast.error('退回原因至少 5 个字')
      return
    }
    setRejecting(true)
    try {
      await assetV7Api.rejectInbound(rejectRow.order_no, { version: rejectRow.version, reason })
      toast.success('已退回，等待提交人修改')
      setRejectRow(null)
      setRejectReason('')
      load()
    } catch (e) {
      toast.error(e.message || '退回失败')
    } finally {
      setRejecting(false)
    }
  }, [rejectRow, rejectReason, load])

  const resubmit = useCallback(async (row) => {
    const ok = await confirm({
      title: '重新提交入库',
      message: `「${row.asset_name}」（${row.asset_code}）改好后重新提交？这张入库单会回到待入库，由其他运维人员确认。`,
      confirmText: '重新提交',
    })
    if (!ok) return
    try {
      await assetV7Api.resubmitInbound(row.order_no, { version: row.version })
      toast.success('已重新提交，回到待入库')
      load()
    } catch (e) {
      toast.error(e.message || '重新提交失败')
    }
  }, [load])

  const columns = useMemo(() => {
    const cols = [
      { key: 'ip', header: 'IP', width: '132px', sticky: 'left', stickyOffset: tab === 'pending' && canConfirm ? 44 : 0, className: '!px-2 font-mono', render: (r) => r.ip || '—' },
      { key: 'asset_name', header: '资产名称', width: '160px', render: (r) => r.asset_name || '—' },
      { key: 'org_name', header: '部门', width: '140px', render: (r) => r.org_name || '—' },
      {
        key: 'status',
        header: '状态',
        width: '90px',
        render: (r) => <Badge variant={STATUS_VARIANT[r.status] || 'neutral'}>{r.status_label}</Badge>,
      },
    ]
    if (showMore) {
      cols.push(
        { key: 'order_no', header: '入库单号', width: '150px', className: 'font-mono text-xs', render: (r) => r.order_no },
        { key: 'asset_code', header: '资产编号', width: '130px', className: 'font-mono text-xs', render: (r) => r.asset_code || '—' },
        { key: 'category', header: '资产类别', width: '100px', render: (r) => r.category_l1_name || '—' },
        { key: 'category_l2', header: '细分类型', width: '110px', render: (r) => r.category_l2 || '—' },
        { key: 'owner', header: '责任负责人', width: '110px', render: (r) => r.owner || '—' },
        { key: 'remark', header: '备注', width: '180px', render: (r) => r.remark || '—' },
        { key: 'inbound_mode', header: '入库方式', width: '100px', render: (r) => r.inbound_mode_name || '—' },
        { key: 'applicant', header: '提交人', width: '90px', render: (r) => r.applicant_name || '—' },
        { key: 'applied_at', header: '提交时间', width: '150px', render: (r) => r.applied_at || '—' },
      )
      if (tab === 'rejected') {
        cols.push({ key: 'review_comment', header: '退回原因', width: '200px', render: (r) => r.review_comment || '—' })
      }
      if (tab === 'approved') {
        cols.push({ key: 'reviewed_at', header: '确认时间', width: '150px', render: (r) => r.reviewed_at || '—' })
      }
    }
    cols.push({
      key: '_actions',
      header: '操作',
      width: '190px',
      sticky: 'right',
      render: (r) => (
        <div className="flex gap-2 whitespace-nowrap">
          {canConfirm && r.status === 'PENDING' && (
            <>
              {Number(r.applicant_id) === Number(currentUserId) ? (
                <span className="text-xs text-muted-foreground">待他人确认</span>
              ) : (
                <button type="button" className="text-xs text-brand hover:underline" onClick={() => approve(r)}>
                  确认入库
                </button>
              )}
              <button type="button" className="text-xs text-muted-foreground hover:underline" onClick={() => openReject(r)}>
                退回
              </button>
            </>
          )}
          {canConfirm && r.status === 'REJECTED' && (
            <>
              <button
                type="button"
                className="text-xs text-muted-foreground hover:underline"
                onClick={() => navigate(`/assets/center/entry-v7?mode=edit&asset=${encodeURIComponent(r.asset_code)}`)}
              >
                修改
              </button>
              {/* 只有原提交人能重新提交；改完后回到本页点「重新提交」 */}
              {r.applicant_id === currentUserId && (
                <button type="button" className="text-xs text-brand hover:underline" onClick={() => resubmit(r)}>
                  重新提交
                </button>
              )}
            </>
          )}
        </div>
      ),
    })
    return cols
  }, [tab, canConfirm, approve, openReject, resubmit, navigate, currentUserId, showMore])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="入库确认"
        extra={<span className="text-xs text-muted-foreground">待入库 → 运维确认 → 已入库；提交人不能确认本人提交；被退回的改好后可以重新提交</span>}
        actions={
          <>
            {canConfirm && tab === 'pending' && selected.length > 0 && (
              <button type="button" className="btn-primary btn-sm" onClick={batchApprove} disabled={batchBusy}>
                <CheckCircle2 className="mr-1 h-4 w-4" /> 批量确认（{selected.length}）
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={(next) => { setTab(next); setPage(1) }} />}
      />

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[260px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索入库单号 / 资产编号 / 名称 / IP"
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
          selectable={tab === 'pending' && canConfirm}
          selectedKeys={selected}
          onSelectChange={setSelected}
          emptyText={tab === 'pending' ? '暂无待入库资产' : '暂无记录'}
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
        title="退回修改"
        onClose={closeReject}
        size="sm"
        footer={(
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={closeReject} disabled={rejecting}>
              取消
            </button>
            <button type="button" className="btn-primary btn-sm" onClick={submitReject} disabled={rejecting}>
              {rejecting ? '提交中…' : '确认退回'}
            </button>
          </>
        )}
      >
        {rejectRow && (
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">
              将「{rejectRow.asset_name || rejectRow.ip}」（{rejectRow.ip || '—'}）退回给提交人修改。
            </p>
            <label className="block space-y-1.5">
              <span className="text-xs text-muted-foreground">退回原因</span>
              <textarea
                className="min-h-[96px] w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-brand"
                maxLength={200}
                placeholder="至少 5 个字，说明需要改什么"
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
