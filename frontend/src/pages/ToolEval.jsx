import { useEffect, useState, useCallback } from 'react'
import { FlaskConical, ShieldCheck, Inbox, Loader2 } from 'lucide-react'
import { tools as toolsApi, request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { toast } from '../store/toastStore'
import { DataTable } from '../components/ui'

export default function ToolEval() {
  const [loading, setLoading] = useState(false)
  const [rows, setRows] = useState([])
  const [evalOpen, setEvalOpen] = useState(false)
  const [evalInfo, setEvalInfo] = useState(null)
  const [evalRunning, setEvalRunning] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await toolsApi.list()
      setRows(Array.isArray(data) ? data : [])
    } catch (e) {
      toast.error('加载工具列表失败: ' + (e.message || e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  async function runEval(t) {
    setEvalRunning(true)
    try {
      await apiRequest(`/tools/${t.id}/eval`, { method: 'POST' })
      const r = await apiRequest(`/tools/${t.id}/eval/report`)
      setEvalInfo(r)
      setEvalOpen(true)
    } catch (e) {
      toast.error('评测失败: ' + (e.message || e))
    } finally {
      setEvalRunning(false)
    }
  }

  async function loadReport(t) {
    try {
      const r = await apiRequest(`/tools/${t.id}/eval/report`)
      setEvalInfo(r)
      setEvalOpen(true)
    } catch (e) {
      toast.error('加载评测报告失败: ' + (e.message || e))
    }
  }

  const columns = [
    {
      key: 'name', header: '名称', width: '220px',
      render: (r) => <span className="font-medium">{r.name}</span>,
    },
    {
      key: 'tool_type', header: '类型', width: '100px',
      render: (r) => <span className="text-muted-foreground">{r.tool_type}</span>,
    },
    {
      key: '__actions', header: '操作', width: '200px',
      render: (r) => (
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => runEval(r)} disabled={evalRunning} className="btn-secondary btn-sm" title="跑评测集回归 + 幻觉检测">
            <FlaskConical className="h-3.5 w-3.5" /> {evalRunning ? '评测中…' : '评测'}
          </button>
          <button type="button" onClick={() => loadReport(r)} className="btn-secondary btn-sm" title="查看最近一次评测报告">
            <ShieldCheck className="h-3.5 w-3.5" /> 评测报告
          </button>
        </div>
      ),
    },
  ]

  return (
    <div>
      {loading ? (
        <div className="flex items-center justify-center py-10 text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
        </div>
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center gap-2 py-16 text-muted-foreground">
          <Inbox className="h-8 w-8" />
          <span>暂无工具</span>
        </div>
      ) : (
        <DataTable columns={columns} data={rows} rowKey="id" />
      )}

      <Modal
        open={evalOpen}
        title={`评测报告：${evalInfo?.tool || ''}`}
        onClose={() => setEvalOpen(false)}
        maxWidth="max-w-2xl"
        footer={<div className="flex items-center gap-2">
          <button type="button" onClick={() => setEvalOpen(false)} className="btn-secondary btn-sm">关闭</button>
        </div>}
      >
        {evalInfo && !evalInfo.has_run ? (
          <p className="text-sm text-muted-foreground">该工具还没有评测记录，点击「评测」跑一次回归集。</p>
        ) : evalInfo ? (
          <div className="flex flex-col gap-3 text-sm">
            <div className="flex flex-wrap gap-4">
              <span>通过率：<span className="font-semibold text-success">{evalInfo.pass_rate}%</span></span>
              <span>通过 {evalInfo.passed} / 失败 {evalInfo.failed} / 共 {evalInfo.total}</span>
              <span>耗时 {evalInfo.duration_ms}ms</span>
            </div>
            <div className="max-h-72 overflow-auto rounded border border-border p-2">
              {Array.isArray(evalInfo.results) && evalInfo.results.map((r, i) => (
                <div key={i} className="border-b border-border py-1.5 text-xs">
                  <span className={r.passed ? 'text-success' : 'text-destructive'}>{r.passed ? '✓' : '✗'}</span>
                  <span className="ml-2 text-muted-foreground">{r.name || r.case || `用例 ${i + 1}`}</span>
                  {r.error && <span className="ml-2 text-destructive">{r.error}</span>}
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  )
}
