import { useEffect, useState, useCallback } from 'react'
import {
  History, Inbox, Loader2, RotateCcw, Eye, GitCompareArrows, CheckCircle2,
  GitBranch, FlaskConical, Tag, Clock, User, MessageSquareText, GitCommitHorizontal,
  Search, Wrench, Boxes, FileCode2,
} from 'lucide-react'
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

// 相对时间：刚刚 / N 分钟前 / N 小时前 / N 天前 / 具体时间
function timeAgo(iso) {
  if (!iso) return ''
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return fmtTime(iso)
  const diff = Date.now() - t
  const m = Math.floor(diff / 60000)
  if (m < 1) return '刚刚'
  if (m < 60) return `${m} 分钟前`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h} 小时前`
  const d = Math.floor(h / 24)
  if (d < 30) return `${d} 天前`
  return fmtTime(iso)
}

export default function ToolVersions() {
    const TYPE_LABEL = {
    code: ['代码', 'text-blue-600 bg-blue-500/10'],
    http: ['HTTP', 'text-emerald-600 bg-emerald-500/10'],
    openapi: ['OpenAPI', 'text-violet-600 bg-violet-500/10'],
  }

  const [loading, setLoading] = useState(false)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('all') // all | versionsed | gray | none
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
  // 主列表统计
  const versionsToolCount = rows.filter((r) => r.latest_version).length
  const grayToolCount = rows.filter((r) => r.gray_config?.enabled).length
  const filteredRows = (() => {
    let list = rows
    if (filter === 'versionsed') list = list.filter((r) => r.latest_version)
    if (filter === 'gray') list = list.filter((r) => r.gray_config?.enabled)
    if (search) list = list.filter((r) => r.name.toLowerCase().includes(search.toLowerCase()))
    return list
  })()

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
      key: 'name', header: '名称', width: '240px',
      render: (r) => (
        <span className="flex items-center gap-2 font-medium">
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
            <Wrench className="h-3.5 w-3.5" />
          </span>
          <span className="truncate">{r.name}</span>
          {r.gray_config?.enabled && (
            <span className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-violet-500/10 px-1.5 py-0.5 text-[10px] font-medium text-violet-600">
              <FlaskConical className="h-2.5 w-2.5" /> 灰度
            </span>
          )}
        </span>
      ),
    },
    {
      key: 'tool_type', header: '类型', width: '90px',
      render: (r) => {
        const t = TYPE_LABEL[r.tool_type] || [r.tool_type || '—', 'text-muted-foreground bg-muted']
        return (
          <span className={`inline-flex items-center rounded-md px-1.5 py-0.5 text-[11px] font-medium ${t[1]}`}>
            {t[0]}
          </span>
        )
      },
    },
    {
      key: 'latest_version', header: '版本', width: '80px',
      render: (r) => (
         r.latest_version ? (
          <span className="inline-flex h-5 min-w-8 items-center justify-center rounded-md bg-primary/10 px-1.5 font-mono text-[11px] font-semibold text-primary">
            v{r.latest_version}
          </span>
        ) : (
          <span className="text-[11px] text-muted-foreground">—</span>
        )
      ),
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
      {/* 顶部统计卡（可点击筛选） */}
      <div className="mb-4 grid grid-cols-3 gap-3">
        <button
          type="button"
          onClick={() => setFilter('all')}
          className={`flex items-center gap-3 rounded-xl border p-3.5 text-left transition hover:shadow-md ${
            filter === 'all' ? 'border-primary/50 bg-primary/5' : 'border-border bg-card'
          }`}
          title="显示全部工具"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-blue-500/10 text-blue-500">
            <Boxes className="h-4 w-4" />
          </span>
          <div>
            <div className="text-[11px] text-muted-foreground">工具总数</div>
            <div className="text-2xl font-bold tabular-nums">{rows.length}</div>
          </div>
          <span className="ml-auto text-[10px] text-muted-foreground">{filter === 'all' ? '全部' : '点击查看全部'}</span>
        </button>
        <button
          type="button"
          onClick={() => setFilter(filter === 'versionsed' ? 'all' : 'versionsed')}
          className={`flex items-center gap-3 rounded-xl border p-3.5 text-left transition hover:shadow-md ${
            filter === 'versionsed' ? 'border-violet-500/50 bg-violet-500/5' : 'border-border bg-card'
          }`}
          title="查看有版本的工具"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-500/10 text-violet-500">
            <GitCommitHorizontal className="h-4 w-4" />
          </span>
          <div>
            <div className="text-[11px] text-muted-foreground">有版本的工具</div>
            <div className="text-2xl font-bold tabular-nums">{versionsToolCount}</div>
          </div>
          <span className="ml-auto text-[10px] text-muted-foreground">{filter === 'versionsed' ? '已筛选' : '点击查看'}</span>
        </button>
        <button
          type="button"
          onClick={() => setFilter(filter === 'gray' ? 'all' : 'gray')}
          className={`flex items-center gap-3 rounded-xl border p-3.5 text-left transition hover:shadow-md ${
            filter === 'gray' ? 'border-amber-500/50 bg-amber-500/5' : 'border-border bg-card'
          }`}
          title="查看灰度中的工具"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-amber-500/10 text-amber-500">
            <FlaskConical className="h-4 w-4" />
          </span>
          <div>
            <div className="text-[11px] text-muted-foreground">灰度中</div>
            <div className="text-2xl font-bold tabular-nums">{grayToolCount}</div>
          </div>
          <span className="ml-auto text-[10px] text-muted-foreground">{filter === 'gray' ? '已筛选' : '点击查看'}</span>
        </button>
      </div>

      {/* 搜索框 */}
      <div className="mb-3 flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-2">
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="搜索工具名称..."
          className="w-full bg-transparent text-sm outline-none placeholder:text-muted-foreground"
        />
        {search && (
          <button type="button" onClick={() => setSearch('')} className="text-xs text-muted-foreground hover:text-foreground">
            清除
          </button>
        )}
      </div>

      {loading ? (
        <div className="flex items-center justify-center py-10 text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
        </div>
      ) : filteredRows.length === 0 ? (
        <div className="flex flex-col items-center gap-2 py-16 text-muted-foreground">
          <Inbox className="h-8 w-8" />
          <span>{search ? `没有匹配「${search}」的工具` : '暂无工具'}</span>
        </div>
      ) : (
        <DataTable columns={columns} data={filteredRows} rowKey="id" />
      )}

      <Modal
        open={histOpen}
        title={`版本历史 · ${histTool?.name || ''}`}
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
          <>
            {/* 顶部统计条 */}
            <div className="mb-4 flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs">
              <span className="inline-flex items-center gap-1 font-medium text-primary">
                <Tag className="h-3.5 w-3.5" /> 当前 v{currentVersion}
              </span>
              <span className="inline-flex items-center gap-1 text-muted-foreground">
                <GitCommitHorizontal className="h-3.5 w-3.5" /> 共 {versions.length} 个版本
              </span>
              {grayConfig?.enabled && (
                <span className="inline-flex items-center gap-1 text-violet-600">
                  <FlaskConical className="h-3.5 w-3.5" /> 灰度放量中 {grayConfig.percent}%
                </span>
              )}
              {!grayConfig?.enabled && (
                <span className="inline-flex items-center gap-1 text-muted-foreground">
                  <GitBranch className="h-3.5 w-3.5" /> 未灰度
                </span>
              )}
            </div>

            {/* 时间线 */}
            <div className="relative">
              <div className="absolute bottom-4 left-[15px] top-1 w-px bg-gradient-to-b from-primary/40 via-border to-transparent" />
              <div className="flex flex-col gap-3">
                {versions.map((v) => {
                  const isCurrent = v.version === currentVersion
                  const isBaseline = grayConfig?.enabled && grayConfig.baseline_version === v.version
                  const isGrayActive = grayConfig?.enabled && v.version === currentVersion
                  return (
                    <div key={v.version} className="relative flex gap-3">
                      {/* 时间线圆点 */}
                      <div className="relative z-10 flex w-8 shrink-0 flex-col items-center pt-3">
                        <span className={`flex h-4 w-4 items-center justify-center rounded-full transition ${
                          isCurrent
                            ? 'bg-primary ring-4 ring-primary/20'
                            : isBaseline
                              ? 'bg-amber-500 ring-4 ring-amber-500/20'
                              : 'bg-muted-foreground/40 ring-4 ring-border'
                        }`}>
                          {isCurrent && <span className="h-1.5 w-1.5 rounded-full bg-white" />}
                        </span>
                      </div>
                      {/* 版本卡片 */}
                      <div className={`group flex-1 rounded-lg border p-3 transition-all duration-150 ${
                        isCurrent
                          ? 'border-primary/50 bg-gradient-to-br from-primary/[0.07] via-transparent to-transparent shadow-[0_1px_8px_rgba(99,102,241,0.10)]'
                          : 'border-border bg-card hover:border-primary/30 hover:shadow-sm'
                      }`}>
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex items-center gap-2">
                            {/* 版本对比勾选框 */}
                            <input
                              type="checkbox"
                              checked={checked.includes(v.version)}
                              onChange={() => toggleCheck(v.version)}
                              className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
                              title="勾选用于版本对比"
                            />
                            {/* 版本号徽章 */}
                            <span className={`inline-flex h-7 min-w-[2.6rem] items-center justify-center rounded-lg px-2 font-mono text-sm font-bold ${
                              isCurrent
                                ? 'bg-gradient-to-br from-primary to-primary/75 text-white shadow-sm'
                                : isBaseline
                                  ? 'bg-amber-500/15 text-amber-600'
                                  : 'bg-muted text-muted-foreground'
                            }`}>
                              v{v.version}
                            </span>
                            <div className="flex flex-wrap items-center gap-1.5">
                              {isCurrent && (
                                <span className="inline-flex items-center gap-0.5 rounded-full bg-primary/15 px-2 py-0.5 text-[10px] font-medium text-primary">
                                  <CheckCircle2 className="h-3 w-3" /> 当前
                                </span>
                              )}
                              {isBaseline && (
                                <span className="inline-flex items-center gap-0.5 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-600">
                                  <GitBranch className="h-3 w-3" /> 灰度基线
                                </span>
                              )}
                              {isGrayActive && (
                                <span className="inline-flex items-center gap-0.5 rounded-full bg-violet-500/15 px-2 py-0.5 text-[10px] font-medium text-violet-600">
                                  <FlaskConical className="h-3 w-3" /> 灰度放量
                                </span>
                              )}
                            </div>
                          </div>
                          {/* 操作按钮 */}
                          <div className="flex shrink-0 items-center gap-1 opacity-60 transition group-hover:opacity-100">
                            <button
                              type="button"
                              onClick={() => viewDetail(v)}
                              className="rounded-md p-1.5 text-muted-foreground transition hover:bg-primary/10 hover:text-primary"
                              title="查看该版本完整内容"
                            >
                              <Eye className="h-4 w-4" />
                            </button>
                            <button
                              type="button"
                              onClick={() => rollback(v)}
                              disabled={rolling}
                              className="rounded-md p-1.5 text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive"
                              title="回滚到该版本（覆盖当前内容）"
                            >
                              <RotateCcw className="h-4 w-4" />
                            </button>
                          </div>
                        </div>
                        {/* 备注 */}
                        {v.comment && (
                          <div className="mt-2 flex items-start gap-1.5 rounded-md bg-muted/40 px-2 py-1.5 text-xs text-foreground/80">
                            <MessageSquareText className="mt-0.5 h-3 w-3 shrink-0 text-muted-foreground" />
                            {v.comment}
                          </div>
                        )}
                        {/* 元信息 */}
                        <div className="mt-2 flex items-center gap-3 text-[11px] text-muted-foreground">
                          <span className="inline-flex items-center gap-1">
                            <Clock className="h-3 w-3" /> {timeAgo(v.created_at)}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <User className="h-3 w-3" /> {v.created_by || '系统'}
                          </span>
                          <span className="ml-auto text-[10px] text-muted-foreground/60">{fmtTime(v.created_at)}</span>
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          </>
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
          <span className="inline-flex h-6 min-w-8 items-center justify-center rounded-md bg-primary/10 px-1.5 font-mono text-xs font-bold text-primary">
            v{cmpA ?? ''}
          </span>
          <select value={cmpA ?? ''} onChange={(e) => setCmpA(Number(e.target.value))} className="rounded border border-border bg-background px-2 py-1 text-xs">
            {versions.map((v) => <option key={v.version} value={v.version}>v{v.version}</option>)}
          </select>
          <span className="text-muted-foreground">vs</span>
          <span className="inline-flex h-6 min-w-8 items-center justify-center rounded-md bg-primary/10 px-1.5 font-mono text-xs font-bold text-primary">
            v{cmpB ?? ''}
          </span>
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
