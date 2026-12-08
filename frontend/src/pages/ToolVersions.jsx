import { useEffect, useState, useCallback } from 'react'
import { History, Inbox, Loader2, RotateCcw } from 'lucide-react'
import { tools as toolsApi, request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { toast } from '../store/toastStore'
import { DataTable } from '../components/ui'
import { confirm } from '../components/ConfirmDialog'
import { fmtTime } from '../utils/feedback'

export default function ToolVersions() {
  const [loading, setLoading] = useState(false)
  const [rows, setRows] = useState([])
  const [histOpen, setHistOpen] = useState(false)
  const [histTool, setHistTool] = useState(null)
  const [versions, setVersions] = useState([])
  const [histLoading, setHistLoading] = useState(false)
  const [rolling, setRolling] = useState(false)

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

  async function openHistory(t) {
    setHistTool(t)
    setHistOpen(true)
    setHistLoading(true)
    setVersions([])
    try {
      const r = await apiRequest(`/tools/${t.id}/versions`)
      setVersions((r && r.items) || [])
    } catch (e) {
      toast.error('加载版本历史失败: ' + (e.message || e))
    } finally {
      setHistLoading(false)
    }
  }

  async function rollback(v) {
    if (!histTool) return
    const ok = await confirm({
      title: '回滚版本',
      message: `确定回滚「${histTool.name}」到 v${v.version} 吗？当前内容将被覆盖。`,
      confirmText: '回滚',
    })
    if (!ok) return
    setRolling(true)
    try {
      await apiRequest(`/tools/${histTool.id}/versions/${v.version}/rollback`, { method: 'POST' })
      toast.success(`已回滚到 v${v.version}`)
      setHistOpen(false)
      load()
    } catch (e) {
      toast.error('回滚失败: ' + (e.message || e))
    } finally {
      setRolling(false)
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
      key: 'latest_version', header: '版本', width: '80px',
      render: (r) => <span className="tabular-nums">{r.latest_version || 0}</span>,
    },
    {
      key: '__actions', header: '操作', width: '180px',
      render: (r) => (
        <button type="button" onClick={() => openHistory(r)} className="btn-secondary btn-sm">
          <History className="h-3.5 w-3.5" /> 版本历史
        </button>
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
        open={histOpen}
        title={`版本历史：${histTool?.name || ''}`}
        onClose={() => setHistOpen(false)}
        maxWidth="max-w-2xl"
        footer={
          <button type="button" onClick={() => setHistOpen(false)} className="btn-secondary btn-sm">关闭</button>
        }
      >
        {histLoading ? (
          <div className="flex items-center justify-center py-8 text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
          </div>
        ) : versions.length === 0 ? (
          <p className="py-8 text-center text-sm text-muted-foreground">暂无版本记录（每次编辑保存会自动生成版本快照）</p>
        ) : (
          <div className="flex flex-col gap-2">
            {versions.map((v) => (
              <div key={v.version} className="flex items-center justify-between rounded-md border border-border bg-card px-3 py-2">
                <div>
                  <div className="text-sm font-medium">v{v.version}</div>
                  <div className="text-[11px] text-muted-foreground">{fmtTime(v.created_at)} · {v.created_by || '系统'}</div>
                </div>
                <button type="button" onClick={() => rollback(v)} disabled={rolling} className="btn-secondary btn-sm" title="回滚到该版本（覆盖当前内容）">
                  <RotateCcw className="h-3.5 w-3.5" /> 回滚
                </button>
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}
