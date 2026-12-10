import { useEffect, useState, useCallback } from 'react'
import { History, Inbox, Loader2, RotateCcw, Eye, GitCompareArrows, CheckCircle2, GitBranch, FlaskConical } from 'lucide-react'
import { tools as toolsApi, request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { toast } from '../store/toastStore'
import { DataTable } from '../components/ui'
import { confirm } from '../components/ConfirmDialog'
import { fmtTime } from '../utils/feedback'

const DIFF_FIELDS = [
  { key: 'description', label: '描述' },
  { key: 'parameters_schema', label: '参数' },
  { key: 'tool_type', label: '类型' },
  { key: 'category', label: '分类' },
  { key: 'tags', label: '标签' },
  { key: 'enabled', label: '启用' },
  { key: 'http_config', label: 'HTTP 配置' },
  { key: 'code', label: '代码' },
]

export default function ToolVersions() {
  const [loading, setLoading] = useState(false)
  const [rows, setRows] = useState([])
  const [histOpen, setHistOpen] = useState(false)
  const [histTool, setHistTool] = useState(null)
  const [versions, setVersions] = useState([])
  const [histLoading, setHistLoading] = useState(false)
  const [rolling, setRolling] = useState(false)
  // 勾选对比
  const [checked, setChecked] = useState([])
  // 查看版本详情
  const [viewOpen, setViewOpen] = useState(false)
  const [viewVersion, setViewVersion] = useState(null)
  const [viewSnap, setViewSnap] = useState(null)
  const [viewLoading, setViewLoading] = useState(false)
  // 版本对比
  const [cmpOpen, setCmpOpen] = useState(false)
  const [cmpA, setCmpA] = useState(null)
  const [cmpB, setCmpB] = useState(null)
  const [cmpSnaps, setCmpSnaps] = useState({})
  const [cmpLoading, setCmpLoading] = useState(false)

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
    setChecked([])
    try {
      const r = await apiRequest(`/tools/${t.id}/versions`)
      setVersions((r && r.items) || [])
    } catch (e) {
      toast.error('加载版本历史失败: ' + (e.message || e))
    } finally {
      setHistLoading(false)
    }
  }

  const currentVersion = versions.length > 0 ? versions[0].version : null
  const grayConfig = histTool?.gray_config || {}

  function toggleCheck(v) {
    setChecked((c) => (c.includes(v) ? c.filter((x) => x !== v) : [...c, v]))
  }

  async function viewDetail(v) {
    if (!histTool) return
    setViewVersion(v.version)
    setViewOpen(true)
    setViewLoading(true)
    setViewSnap(null)
    try {
      const r = await apiRequest(`/tools/${histTool.id}/versions/${v.version}`)
      setViewSnap(r.snapshot || {})
    } catch (e) {
      toast.error('加载版本详情失败: ' + (e.message || e))
    } finally {
      setViewLoading(false)
    }
  }

  async function openCompare() {
    if (checked.length < 2) return
    const a = Math.min(...checked)
    const b = Math.max(...checked)
    setCmpA(a)
    setCmpB(b)
    setCmpOpen(true)
    setCmpSnaps({})
  }

  // 拉取对比版本快照
  useEffect(() => {
    if (!cmpOpen || !histTool || cmpA == null || cmpB == null) return
    setCmpLoading(true)
    const targets = [cmpA, cmpB]
    Promise.all(targets.map((ver) => apiRequest(`/tools/${histTool.id}/versions/${ver}`)))
      .then((res) => {
        const map = {}
        res.forEach((r, i) => { map[targets[i]] = (r && r.snapshot) || {} })
        setCmpSnaps(map)
      })
      .catch((e) => toast.error('对比加载失败: ' + (e.message || e)))
      .finally(() => setCmpLoading(false))
  }, [cmpOpen, histTool, cmpA, cmpB])

  const diffs = (() => {
    if (!cmpSnaps[cmpA] || !cmpSnaps[cmpB]) return []
    const out = []
    for (const f of DIFF_FIELDS) {
      const a = JSON.stringify(cmpSnaps[cmpA][f.key] ?? '', null, 1)
      const b = JSON.stringify(cmpSnaps[cmpB][f.key] ?? '', null, 1)
      if (a !== b) out.push({ ...f, a, b })
    }
    return out
  })()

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
        maxWidth="max-w-3xl"
        footer={
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => setHistOpen(false)} className="btn-secondary btn-sm">关闭</button>
            <button type="button" onClick={openCompare} disabled={checked.length < 2} className="btn-primary btn-sm" title="勾选两个版本后对比差异">
              <GitCompareArrows className="h-3.5 w-3.5" /> 对比所选版本（已选 {checked.length}）
            </button>
          </div>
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
              <div key={v.version} className={`flex items-center justify-between rounded-md border px-3 py-2 ${v.version === currentVersion ? 'border-primary/40 bg-primary/5' : 'border-border bg-card'}`}>
                <div className="flex items-center gap-2">
                  <input type="checkbox" checked={checked.includes(v.version)} onChange={() => toggleCheck(v.version)} title="勾选用于对比" />
                  <div>
                    <div className="flex flex-wrap items-center gap-1.5 text-sm font-medium">
                      v{v.version}
                      {v.version === currentVersion && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-primary/15 px-1.5 py-0.5 text-[10px] text-primary">
                          <CheckCircle2 className="h-3 w-3" /> 当前
                        </span>
                      )}
                      {grayConfig?.enabled && grayConfig.baseline_version === v.version && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-600">
                          <GitBranch className="h-3 w-3" /> 灰度基线
                        </span>
                      )}
                      {grayConfig?.enabled && v.version === currentVersion && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-violet-500/15 px-1.5 py-0.5 text-[10px] text-violet-600">
                          <FlaskConical className="h-3 w-3" /> 灰度放量
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] text-muted-foreground">{fmtTime(v.created_at)} · {v.created_by || '系统'}</div>
                    {v.comment && <div className="mt-0.5 text-[11px] text-muted-foreground">💬 {v.comment}</div>}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <button type="button" onClick={() => viewDetail(v)} className="btn-secondary btn-sm" title="查看该版本的完整内容">
                    <Eye className="h-3.5 w-3.5" /> 查看
                  </button>
                  <button type="button" onClick={() => rollback(v)} disabled={rolling} className="btn-secondary btn-sm" title="回滚到该版本（覆盖当前内容）">
                    <RotateCcw className="h-3.5 w-3.5" /> 回滚
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>

      {/* 查看版本详情 */}
      <Modal
        open={viewOpen}
        title={`版本详情：${histTool?.name || ''} v${viewVersion ?? ''}`}
        onClose={() => setViewOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setViewOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {viewLoading ? (
          <div className="flex items-center justify-center py-8 text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
          </div>
        ) : (
          <div className="flex flex-col gap-3 text-xs">
            {DIFF_FIELDS.map((f) => (
              <div key={f.key} className="rounded border border-border p-2">
                <div className="mb-1 font-medium text-muted-foreground">{f.label}</div>
                <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px]">
                  {f.key === 'code' ? (viewSnap?.code || '（无）') : JSON.stringify(viewSnap?.[f.key] ?? '', null, 2)}
                </pre>
              </div>
            ))}
          </div>
        )}
      </Modal>

      {/* 版本对比 */}
      <Modal
        open={cmpOpen}
        title={`版本对比：${histTool?.name || ''}`}
        onClose={() => setCmpOpen(false)}
        maxWidth="max-w-4xl"
        footer={<button type="button" onClick={() => setCmpOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        <div className="mb-3 flex items-center gap-2 text-sm">
          <select value={cmpA ?? ''} onChange={(e) => setCmpA(Number(e.target.value))} className="rounded border border-border bg-background px-2 py-1 text-xs">
            {versions.map((v) => <option key={v.version} value={v.version}>v{v.version}</option>)}
          </select>
          <span className="text-muted-foreground">vs</span>
          <select value={cmpB ?? ''} onChange={(e) => setCmpB(Number(e.target.value))} className="rounded border border-border bg-background px-2 py-1 text-xs">
            {versions.map((v) => <option key={v.version} value={v.version}>v{v.version}</option>)}
          </select>
        </div>
        {cmpLoading ? (
          <div className="flex items-center justify-center py-8 text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
          </div>
        ) : diffs.length === 0 ? (
          <p className="py-8 text-center text-sm text-muted-foreground">两个版本没有差异。</p>
        ) : (
          <div className="flex flex-col gap-3 text-xs">
            <div className="text-[11px] text-muted-foreground">共 {diffs.length} 个字段有差异：</div>
            {diffs.map((f) => (
              <div key={f.key} className="rounded border border-border p-2">
                <div className="mb-1 font-medium text-muted-foreground">{f.label}</div>
                {f.key === 'code' ? (
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <div className="mb-1 text-[10px] text-primary">v{cmpA}</div>
                      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px]">{f.a}</pre>
                    </div>
                    <div>
                      <div className="mb-1 text-[10px] text-primary">v{cmpB}</div>
                      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px]">{f.b}</pre>
                    </div>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 gap-2">
                    <div className="max-h-32 overflow-auto rounded bg-muted/40 p-2 text-muted-foreground">v{cmpA}：{f.a}</div>
                    <div className="max-h-32 overflow-auto rounded bg-muted/40 p-2 text-muted-foreground">v{cmpB}：{f.b}</div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}
