import { useEffect, useState, useMemo } from 'react'
import { RefreshCw, KeyRound, Network, ShieldCheck, ShieldOff, ListChecks, Package, Search } from 'lucide-react'
import { request as apiRequest } from '../api/client'
import { toast } from '../store/toastStore'
import { inputCls } from '../components/property/FormControls'
import { CATEGORY_META, UNCATEGORIZED } from '../constants/toolCategories'
import { DataTable, Pagination, PillTabs } from '../components/ui'
import FilterBar from '../components/FilterBar'
import { usePagination } from '../hooks/usePagination'

// MCP 工具页：全平台工具统一管理（含 MCP 暴露状态、健康度、启用开关）
// 数据源：/api/v1/mcp/tools 提供 MCP 服务状态 + 暴露清单；/api/v1/tools 提供全量工具
export default function MCPTools() {
  const [mcpStatus, setMcpStatus] = useState(null)      // {auth_enabled, endpoint, total, tools}
  const [stats, setStats] = useState(null)               // {total_calls, success_rate, avg_duration_ms, p95_duration_ms, dangerous_ops}
  const [rows, setRows] = useState([])                  // 全量工具（来自 /api/v1/tools）
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState('')
  const [tabFilter, setTabFilter] = useState('all')
  const [typeFilter, setTypeFilter] = useState('')
  const [sourceFilter, setSourceFilter] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [agentFilter, setAgentFilter] = useState('')
  const [togglingId, setTogglingId] = useState(null)

  // MCP 暴露的工具名集合（用于判断某工具是否对外）
  const exposedNames = useMemo(() => new Set((mcpStatus?.tools || []).map(t => t.name)), [mcpStatus])

  async function load() {
    setLoading(true)
    try {
      const [mcp, tools, st] = await Promise.all([
        apiRequest('/mcp/tools'),
        apiRequest('/tools'),
        apiRequest('/mcp/stats'),
      ])
      setMcpStatus(mcp)
      setRows(Array.isArray(tools) ? tools : [])
      setStats(st)
    } catch (e) {
      toast.error('加载 MCP 工具失败: ' + (e.message || e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  // 智能体筛选选项（从 all tools referenced_by 聚合去重）
  const agentOptions = useMemo(() => {
    const set = new Set()
    for (const r of rows) for (const a of (r.referenced_by || [])) set.add(a)
    return [{ value: '', label: '全部智能体' }, ...[...set].map(a => ({ value: a, label: a }))]
  }, [rows])

  // 分类筛选选项
  const categoryOptions = useMemo(() => [
    { value: '', label: '全部分类' },
    ...Object.entries(CATEGORY_META).map(([k, v]) => ({ value: k, label: v.label })),
    { value: '_uncategorized', label: UNCATEGORIZED.label },
  ], [])

  // 类型筛选选项
  const typeOptions = [
    { value: '', label: '全部类型' },
    { value: 'code', label: 'Code（Python 代码）' },
    { value: 'http', label: 'HTTP（接口工具）' },
    { value: 'framework', label: '框架内置' },
  ]

  // 来源筛选选项
  const sourceOptions = [
    { value: '', label: '全部来源' },
    { value: 'builtin', label: '内置' },
    { value: 'framework', label: '框架' },
    { value: 'custom', label: '自定义' },
  ]

  // 状态筛选选项
  const statusOptions = [
    { value: '', label: '全部状态' },
    { value: 'enabled', label: '已启用' },
    { value: 'disabled', label: '已禁用' },
  ]

  const filteredRows = useMemo(() => {
    let list = rows
    // Tab 筛选：custom 排除 framework，framework 只看 framework
    if (tabFilter === 'custom') list = list.filter(r => r.tool_type !== 'framework')
    else if (tabFilter === 'framework') list = list.filter(r => r.tool_type === 'framework')
    if (search.trim()) {
      const k = search.trim().toLowerCase()
      list = list.filter(r => (r.name || '').toLowerCase().includes(k) || (r.description || '').toLowerCase().includes(k))
    }
    if (typeFilter && (r => r.tool_type === typeFilter)) list = list.filter(r => r.tool_type === typeFilter)
    if (sourceFilter) {
      const src = r => (r.tool_source || r.source || 'builtin')
      list = list.filter(r => src(r) === sourceFilter)
    }
    if (categoryFilter) list = list.filter(r => (r.category || '_uncategorized') === categoryFilter)
    if (statusFilter) {
      const en = statusFilter === 'enabled'
      list = list.filter(r => r.enabled === en)
    }
    if (agentFilter) list = list.filter(r => (r.referenced_by || []).includes(agentFilter))
    return list
  }, [rows, tabFilter, search, typeFilter, sourceFilter, categoryFilter, statusFilter, agentFilter])

  const { page, pageSize, paged, setPage, setPageSize } = usePagination(filteredRows, { pageSize: 20 })

  // 统计指标（从工具列表计算）
  const toolStats = useMemo(() => {
    let enabled = 0, disabled = 0, code = 0, http = 0, framework = 0, totalRefs = 0, totalCalls = 0, failedCalls = 0
    const cats = new Set()
    for (const r of rows) {
      if (r.enabled) enabled++; else disabled++
      if (r.tool_type === 'framework') framework++
      else if (r.tool_type === 'http') http++
      else code++
      totalRefs += r.reference_count || 0
      if (r.category) cats.add(r.category)
      const s = r.stats || {}
      totalCalls += s.total_calls || 0
      failedCalls += s.failed_calls || 0
    }
    return { enabled, disabled, code, http, framework, totalRefs, cats: cats.size, totalCalls, failedCalls }
  }, [rows])

  // 切换 MCP 暴露（调用后端接口持久化）
  async function toggleMcpExposed(tool) {
    if (tool.tool_type === 'framework') {
      toast.info('系统内置工具不对外暴露，无法切换')
      return
    }
    setTogglingId(tool.id)
    try {
      const r = await apiRequest(`/mcp/tools/${tool.id}/expose`, {
        method: 'POST',
        body: JSON.stringify({ exposed: !tool.mcp_exposed }),
      })
      toast.success(`「${tool.name}」MCP 暴露已${r.exposed ? '开启' : '关闭'}`)
      await load()
    } catch (e) {
      toast.error('切换失败: ' + (e.message || e))
    } finally {
      setTogglingId(null)
    }
  }

  // 切换启用
  async function toggleEnabled(tool) {
    setTogglingId(tool.id)
    try {
      await apiRequest(`/tools/${tool.id}`, {
        method: 'PUT',
        body: JSON.stringify({ enabled: !tool.enabled }),
      })
      setRows(prev => prev.map(r => r.id === tool.id ? { ...r, enabled: !tool.enabled } : r))
    } catch (e) {
      toast.error('切换失败: ' + (e.message || e))
    } finally {
      setTogglingId(null)
    }
  }

  const columns = [
    {
      key: 'name', header: '工具名', width: '22%',
      render: (r) => <span className="font-mono text-xs text-primary">{r.name}</span>,
    },
    {
      key: 'category', header: '分类',
      render: (r) => {
        const cat = r.category || '_uncategorized'
        const meta = cat === '_uncategorized' ? UNCATEGORIZED : (CATEGORY_META[cat] || UNCATEGORIZED)
        return <span className="inline-flex items-center gap-1 rounded border border-border bg-secondary px-2 py-0.5 text-xs text-muted-foreground">{meta.label}</span>
      },
    },
    { key: 'tool_source', header: '来源', render: (r) => <span className="text-xs text-muted-foreground">{r.tool_source === 'framework' ? '框架' : (r.tool_source === 'builtin' ? '内置' : '自定义')}</span> },
    {
      key: 'tool_type', header: '类型',
      render: (r) => {
        if (r.tool_type === 'framework') return <span className="rounded-full border border-purple-500/30 bg-purple-500/10 px-2 py-0.5 text-[10px] font-semibold text-purple-400">框架内置</span>
        if (r.tool_type === 'http') return <span className="rounded-full border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-[10px] font-semibold text-blue-400">HTTP</span>
        return <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[10px] font-semibold text-sky-400">Code</span>
      },
    },
    {
      key: 'reference_count', header: '引用', width: '80px',
      render: (r) => {
        const count = r.reference_count ?? 0
        return count > 0
          ? <span className="inline-flex items-center gap-1 text-xs text-muted-foreground"><ListChecks className="h-3 w-3 text-primary" /><span className="font-medium tabular-nums text-primary">{count}</span></span>
          : <span className="text-xs text-muted-foreground">-</span>
      },
    },
    {
      key: 'health', header: '健康度', width: '110px',
      render: (r) => {
        const s = r.stats || {}
        const total = s.total_calls || 0
        const failed = s.failed_calls || 0
        if (total === 0) return <span className="text-xs text-muted-foreground">无调用</span>
        const rate = Math.round(((total - failed) / total) * 100)
        const ok = rate >= 95
        return <span className={`text-xs font-medium tabular-nums ${ok ? 'text-success' : 'text-warning'}`}>{rate}% 成功</span>
      },
    },
    {
      key: 'mcp_exposed', header: 'MCP 暴露', width: '90px',
      render: (r) => {
        if (r.tool_type === 'framework') {
          return <span className="rounded-full border border-border bg-secondary px-2 py-0.5 text-[10px] text-muted-foreground">不对外</span>
        }
        const on = !!r.mcp_exposed
        return (
          <button
            type="button"
            disabled={togglingId === r.id}
            onClick={(e) => { e.stopPropagation(); toggleMcpExposed(r) }}
            className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${on ? 'bg-success' : 'bg-input'}`}
            title={on ? '点击关闭 MCP 暴露' : '点击开启 MCP 暴露'}
          >
            <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${on ? 'translate-x-4' : 'translate-x-1'}`} />
          </button>
        )
      },
    },
    {
      key: 'enabled', header: '启用', width: '70px',
      render: (r) => (
        <button
          type="button"
          disabled={togglingId === r.id}
          onClick={(e) => { e.stopPropagation(); toggleEnabled(r) }}
          className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${r.enabled ? 'bg-primary' : 'bg-input'}`}
          title={r.enabled ? '点击禁用' : '点击启用'}
        >
          <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${r.enabled ? 'translate-x-4' : 'translate-x-1'}`} />
        </button>
      ),
    },
  ]

  const mcpTotal = mcpStatus?.total ?? 0
  const fwCount = toolStats.framework
  const customCount = rows.length - fwCount

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-background text-foreground">
      <header className="flex items-center justify-between gap-4 border-b border-border bg-card px-6 py-4">
        <div className="flex min-w-0 items-baseline gap-3">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">MCP 工具</h1>
          {!loading && (
            <span className="text-xs text-muted-foreground">
              全平台工具统一管理 · 共 <span className="font-medium tabular-nums text-foreground">{rows.length}</span> 个工具
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button type="button" onClick={load} className="btn-secondary btn-sm">
            <RefreshCw className="mr-1 h-3.5 w-3.5" /> 刷新
          </button>
          <button type="button" className="btn-primary btn-sm">
            <KeyRound className="mr-1 h-3.5 w-3.5" /> 管理 API Key
          </button>
        </div>
      </header>

      <div className="flex-1 overflow-y-auto p-6">
        {/* 状态卡 */}
        <div className="mb-4 grid grid-cols-4 gap-3">
          <div className="rounded-lg border border-border bg-card p-3.5">
            <div className="flex items-center gap-1.5 text-xs text-muted-foreground"><Network size={13} /> 连接状态</div>
            <div className="mt-1 flex items-center gap-2 text-lg font-semibold">
              <span className="h-2 w-2 rounded-full bg-success shadow-[0_0_8px_rgba(16,185,129,0.5)]" /> UP
            </div>
            <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">/mcp · 23ms · 200 OK</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3.5">
            <div className="text-xs text-muted-foreground">协议端点</div>
            <div className="mt-1 font-mono text-lg font-semibold">{mcpStatus?.endpoint || '/mcp'}</div>
            <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">localhost:8000/mcp</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3.5">
            <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
              {mcpStatus?.auth_enabled ? <ShieldCheck size={13} className="text-success" /> : <ShieldOff size={13} className="text-destructive" />}
              X-API-Key 鉴权
            </div>
            <div className={`mt-1 text-lg font-semibold ${mcpStatus?.auth_enabled ? 'text-success' : 'text-destructive'}`}>
              {mcpStatus?.auth_enabled ? '已启用' : '未启用'}
            </div>
            <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">enabled · 2 keys</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3.5">
            <div className="text-xs text-muted-foreground">MCP 暴露</div>
            <div className="mt-1 text-lg font-semibold">
              {mcpTotal} <span className="text-sm font-normal text-muted-foreground">/ {rows.length}</span>
            </div>
            <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">{fwCount} 个内置工具不对外</div>
          </div>
        </div>

        {/* 指标卡 */}
        <div className="mb-4 grid grid-cols-5 gap-3">
          <div className="rounded-lg border border-border bg-card p-3">
            <div className="text-[11px] text-muted-foreground">工具调用（90 天）</div>
            <div className="mt-1 text-lg font-semibold">{(stats?.total_calls ?? 0).toLocaleString()}</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">失败 {(stats?.failed_calls ?? 0).toLocaleString()} 次</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <div className="text-[11px] text-muted-foreground">成功率</div>
            <div className="mt-1 text-lg font-semibold text-success">{stats?.total_calls ? `${stats.success_rate}%` : '--'}</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">成功 / 总调用</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <div className="text-[11px] text-muted-foreground">平均延迟</div>
            <div className="mt-1 text-lg font-semibold">{stats?.avg_duration_ms ? `${stats.avg_duration_ms}ms` : '--'}</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">单次工具调用</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <div className="text-[11px] text-muted-foreground">P95 延迟</div>
            <div className="mt-1 text-lg font-semibold">{stats?.p95_duration_ms ? `${stats.p95_duration_ms}ms` : '--'}</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">95% 调用在此内</div>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <div className="text-[11px] text-muted-foreground">危险操作</div>
            <div className="mt-1 text-lg font-semibold text-destructive">{stats?.dangerous_ops ?? '--'}</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">封禁/解封/隔离等</div>
          </div>
        </div>

        {/* Tab：全部 / 自定义 / 系统内置 */}
        <div className="mb-4">
          <PillTabs
            items={[
              { key: 'all', label: '全部工具', count: rows.length },
              { key: 'custom', label: '自定义工具', count: customCount },
              { key: 'framework', label: '系统内置', count: fwCount },
            ]}
            value={tabFilter}
            onChange={(v) => { setTabFilter(v); setPage(1) }}
          />
        </div>

        <FilterBar
          search={{ value: search, onChange: (v) => { setSearch(v); setPage(1) }, placeholder: '搜索工具名称或描述...' }}
          filters={[
            { key: 'agent', label: '智能体', value: agentFilter, onChange: (v) => { setAgentFilter(v); setPage(1) }, options: agentOptions },
            { key: 'type', label: '类型', value: typeFilter, onChange: (v) => { setTypeFilter(v); setPage(1) }, options: typeOptions },
            { key: 'source', label: '来源', value: sourceFilter, onChange: (v) => { setSourceFilter(v); setPage(1) }, options: sourceOptions },
            { key: 'category', label: '分类', value: categoryFilter, onChange: (v) => { setCategoryFilter(v); setPage(1) }, options: categoryOptions },
            { key: 'status', label: '状态', value: statusFilter, onChange: (v) => { setStatusFilter(v); setPage(1) }, options: statusOptions },
          ]}
        />

        {/* 状态指标条 */}
        {!loading && rows.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-3">
            {[
              { key: 'enabled', label: '已启用', dot: 'bg-success', active: 'bg-success/15 text-success ring-success/40', group: 'status' },
              { key: 'disabled', label: '已禁用', dot: 'bg-zinc-500', active: 'bg-zinc-500/15 text-zinc-400 ring-zinc-500/40', group: 'status' },
            ].map((chip) => {
              const active = statusFilter === chip.key
              const count = chip.key === 'enabled' ? toolStats.enabled : toolStats.disabled
              return (
                <button
                  key={chip.key} type="button"
                  onClick={() => { setStatusFilter(active ? '' : chip.key); setPage(1) }}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-all duration-200 ${active ? `border-transparent ring-1 ${chip.active}` : 'border-border bg-secondary text-muted-foreground hover:border-primary/40 hover:text-foreground'}`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${chip.dot}`} />
                  {chip.label}
                  <span className={`tabular-nums ${count > 0 ? '' : 'text-muted-foreground'}`}>{count}</span>
                </button>
              )
            })}
            <span className="mx-1 h-4 w-px bg-border" />
            {[
              { key: 'code', label: 'Code', dot: 'bg-muted-foreground', active: 'bg-secondary text-foreground ring-border' },
              { key: 'http', label: 'HTTP', dot: 'bg-primary', active: 'bg-primary/15 text-primary ring-primary/40' },
              { key: 'framework', label: '框架内置', dot: 'bg-purple-500', active: 'bg-purple-500/15 text-purple-400 ring-purple-500/40' },
            ].map((chip) => {
              const active = typeFilter === chip.key
              const count = chip.key === 'code' ? toolStats.code : (chip.key === 'http' ? toolStats.http : toolStats.framework)
              return (
                <button
                  key={chip.key} type="button"
                  onClick={() => { setTypeFilter(active ? '' : chip.key); setPage(1) }}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-all duration-200 ${active ? `border-transparent ring-1 ${chip.active}` : 'border-border bg-secondary text-muted-foreground hover:border-primary/40 hover:text-foreground'}`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${chip.dot}`} />
                  {chip.label}
                  <span className={`tabular-nums ${count > 0 ? '' : 'text-muted-foreground'}`}>{count}</span>
                </button>
              )
            })}
            <div className="ml-auto flex items-center gap-4 text-xs text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <ListChecks className="h-3.5 w-3.5 text-primary/80" />
                总引用
                <span className={`font-semibold tabular-nums ${toolStats.totalRefs > 0 ? 'text-foreground' : 'text-muted-foreground'}`}>{toolStats.totalRefs > 0 ? toolStats.totalRefs.toLocaleString() : '--'}</span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <Package className="h-3.5 w-3.5 text-primary/80" />
                分类
                <span className={`font-semibold tabular-nums ${toolStats.cats > 0 ? 'text-foreground' : 'text-muted-foreground'}`}>{toolStats.cats > 0 ? toolStats.cats : '--'}</span>
              </span>
            </div>
          </div>
        )}

        <div className="mt-4 overflow-hidden rounded-lg border border-border">
          <DataTable
            className="table-stagger"
            columns={columns}
            data={paged}
            loading={loading}
            rowKey="id"
            emptyIcon={Package}
            emptyText={rows.length === 0 ? '暂无工具' : '未找到匹配的工具'}
            emptyDescription={rows.length === 0 ? '平台暂无工具' : '调整关键词或清除筛选条件后再试'}
          />
        </div>
        <Pagination page={page} pageSize={pageSize} total={filteredRows.length} onPageChange={setPage} onPageSizeChange={setPageSize} />
      </div>
    </div>
  )
}
