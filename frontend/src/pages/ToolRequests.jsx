import { useEffect, useState, useCallback } from 'react'
import {
  ClipboardList, Check, X, RefreshCw, Inbox, Loader2,
} from 'lucide-react'
import { request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { toast } from '../store/toastStore'
import { DataTable, PillTabs } from '../components/ui'
import { inputCls, labelCls } from '../components/property/FormControls'

const STATUS_META = {
  pending: { label: '待审批', cls: 'border-warning/40 bg-warning/10 text-warning' },
  approved: { label: '已通过', cls: 'border-success/40 bg-success/10 text-success' },
  rejected: { label: '已驳回', cls: 'border-destructive/40 bg-destructive/10 text-destructive' },
}

export default function ToolRequests() {
  const [loading, setLoading] = useState(false)
  const [requests, setRequests] = useState([])
  const [filter, setFilter] = useState('pending')
  const [reviewOpen, setReviewOpen] = useState(false)
  const [reviewing, setReviewing] = useState(null) // { id, action, note, tool_name }

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const q = filter === 'all' ? '' : `?status=${filter}&limit=200`
      const r = await apiRequest(`/tools/requests${q}`)
      setRequests((r && r.requests) || [])
    } catch (e) {
      toast.error('加载申请列表失败: ' + (e.message || e))
    } finally {
      setLoading(false)
    }
  }, [filter])

  useEffect(() => { load() }, [load])

  async function submitReview() {
    if (!reviewing) return
    try {
      const endpoint = reviewing.action === 'approve' ? 'approve' : 'reject'
      const q = reviewing.note ? `?note=${encodeURIComponent(reviewing.note)}` : ''
      await apiRequest(`/tools/requests/${reviewing.id}/${endpoint}${q}`, { method: 'PUT' })
      toast.success(reviewing.action === 'approve' ? '已通过并下发到智能体' : '已驳回')
      setReviewOpen(false)
      setReviewing(null)
      load()
    } catch (e) {
      toast.error('操作失败: ' + (e.message || e))
    }
  }

  const columns = [
    {
      key: 'id', header: 'ID', width: '60px',
      render: (r) => <span className="font-mono text-xs text-muted-foreground">#{r.id}</span>,
    },
    {
      key: 'tool_name', header: '工具名', width: '200px',
      render: (r) => (
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-foreground">{r.tool_name || '-'}</span>
          {r.tool_exists ? (
            <span className="rounded border border-primary/30 bg-primary/10 px-1.5 py-0.5 text-[11px] text-primary">平台已有</span>
          ) : (
            <span className="rounded border border-warning/30 bg-warning/10 px-1.5 py-0.5 text-[11px] text-warning">需新建</span>
          )}
        </div>
      ),
    },
    {
      key: 'agent_name', header: '申请智能体', width: '150px',
      render: (r) => r.agent_name || `#${r.agent_id ?? '-'}`,
    },
    {
      key: 'status', header: '状态', width: '90px',
      render: (r) => {
        const m = STATUS_META[r.status] || STATUS_META.pending
        return <span className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ${m.cls}`}>{m.label}</span>
      },
    },
    {
      key: 'reason', header: '申请理由', width: '260px',
      render: (r) => <span className="inline-block max-w-[260px] align-bottom truncate text-muted-foreground" title={r.reason || ''}>{r.reason || '-'}</span>,
    },
    {
      key: 'created_at', header: '申请时间', width: '160px',
      render: (r) => <span className="text-xs text-muted-foreground">{r.created_at ? String(r.created_at).slice(0, 19).replace('T', ' ') : '-'}</span>,
    },
    {
      key: 'review_note', header: '审批备注', width: '160px',
      render: (r) => <span className="inline-block max-w-[160px] align-bottom truncate text-xs text-muted-foreground" title={r.review_note || ''}>{r.review_note || '-'}</span>,
    },
    {
      key: 'actions', header: '操作', width: '140px',
      render: (r) => r.status === 'pending' ? (
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => { setReviewing({ id: r.id, action: 'approve', note: '', tool_name: r.tool_name }); setReviewOpen(true) }}
            className="btn-primary btn-sm"
            title="通过并下发到智能体"
          >
            <Check className="h-3 w-3" /> 通过
          </button>
          <button
            type="button"
            onClick={() => { setReviewing({ id: r.id, action: 'reject', note: '', tool_name: r.tool_name }); setReviewOpen(true) }}
            className="btn-secondary btn-sm"
            title="驳回申请"
          >
            <X className="h-3 w-3" /> 驳回
          </button>
        </div>
      ) : (
        <span className="text-xs text-muted-foreground">-</span>
      ),
    },
  ]

  return (
    <div className="w-full">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h1 className="flex items-center gap-2 text-lg font-semibold text-foreground">
            <ClipboardList className="h-5 w-5 text-primary" /> 工具申请单
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">智能体主动申请使用平台工具，审批通过后下发到智能体</p>
        </div>
        <button type="button" onClick={load} className="btn-secondary btn-sm">
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新
        </button>
      </div>

      <div className="mb-3">
        <PillTabs
          items={[
            { key: 'pending', label: '待审批' },
            { key: 'approved', label: '已通过' },
            { key: 'rejected', label: '已驳回' },
            { key: 'all', label: '全部' },
          ]}
          value={filter}
          onChange={setFilter}
        />
      </div>

      <DataTable
        className="table-stagger"
        columns={columns}
        data={requests}
        loading={loading}
        rowKey="id"
        emptyIcon={Inbox}
        emptyText="没有申请单"
        emptyDescription="智能体提交的工具申请会出现在这里"
      />

      {/* 审批弹窗 */}
      <Modal
        open={reviewOpen}
        title={reviewing?.action === 'approve' ? `通过申请：${reviewing?.tool_name || ''}` : `驳回申请：${reviewing?.tool_name || ''}`}
        onClose={() => setReviewOpen(false)}
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setReviewOpen(false)} className="btn-secondary btn-sm">取消</button>
            <button
              type="button"
              onClick={submitReview}
              className={reviewing?.action === 'approve' ? 'btn-primary btn-sm' : 'btn-danger btn-sm'}
            >
              {reviewing?.action === 'approve' ? '通过并下发' : '确认驳回'}
            </button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <p className="text-sm text-muted-foreground">
            {reviewing?.action === 'approve' ? '通过后该工具将下发到申请智能体（平台已有则直接挂载，没有则需先建好工具）。' : '驳回后智能体可重新申请。'}
          </p>
          <div>
            <label className={labelCls}>审批备注（可选）</label>
            <input
              className={inputCls}
              value={reviewing?.note || ''}
              onChange={(e) => setReviewing({ ...reviewing, note: e.target.value })}
              placeholder="填写备注，例如审批原因"
              autoFocus
            />
          </div>
        </div>
      </Modal>
    </div>
  )
}
