import { useEffect, useState, useCallback, useMemo, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  FileText, Shield, ClipboardList, Clock, Brain, Monitor,
  HelpCircle, ListChecks, Send, Package, Trash2,
  Code as CodeIcon, Globe, Puzzle,
  Power, Play, Pencil, Eye, Copy, Check, Share2, Loader2,
  Radar, Bug, Zap, Network, Plus, RefreshCw, Download, Upload,
  KeyRound, ShieldCheck, ShieldOff, Activity,
} from 'lucide-react'
import { tools as toolsApi, request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { HoverTip } from '../components/InfoTip'
import { inputCls } from '../components/property/FormControls'
import { TutorialButton, TutorialDrawer } from '../components/TutorialDrawer'
import { TOOL_TUTORIAL } from '../components/tutorialContent'
import { CATEGORY_META, UNCATEGORIZED } from '../constants/toolCategories'
import { toast } from '../store/toastStore'
import { confirm } from '../components/ConfirmDialog'
import {DataTable, Pagination, CompactSelect, AutoGrowTextarea, PillTabs } from '../components/ui'
import FilterBar from '../components/FilterBar'
import BatchActions from '../components/BatchActions'
import ToolVersions from './ToolVersions'
import ToolEval from './ToolEval'
import { usePagination } from '../hooks/usePagination'
import { useSelection } from '../hooks/useSelection'
import { usePersistedFilters } from '../hooks/usePersistedFilters'
import { hasPermission, canEditResource, canManageShare } from '../utils/permissions'
import ShareDialog from '../components/ShareDialog'
import BatchShareDialog from '../components/BatchShareDialog'
// 工具分类 lucide 图标映射
const CATEGORY_ICON_MAP = {
  FileText, Shield, ClipboardList, Clock, Brain, Monitor,
  HelpCircle, ListChecks, Send, Package,
  Radar, Bug, Zap, Network,
}

// 分类筛选下拉选项（供 FilterBar 使用）
const CATEGORY_OPTIONS = [
  { value: '', label: '全部分类' },
  ...Object.entries(CATEGORY_META).map(([k, v]) => ({ value: k, label: v.label })),
  { value: '_uncategorized', label: UNCATEGORIZED.label },
]

// 工具类型元数据：图标 + 中文标签 + 样式 + 悬停说明
// 三种类型用差异化的语义色，避免 framework 与 http 同色看不出来
const TOOL_TYPE_META = {
  code: {
    icon: CodeIcon,
    label: 'Code',
    cls: 'border-border bg-secondary text-muted-foreground',
    title: 'Python 代码工具（用户可编辑 run 函数）',
  },
  http: {
    icon: Globe,
    label: 'HTTP',
    cls: 'border-primary/40 bg-primary/10 text-primary',
    title: 'HTTP 接口工具（声明式配置，无需编码）',
  },
  framework: {
    icon: Puzzle,
    label: '框架内置',
    cls: 'border-purple-500/40 bg-purple-500/10 text-purple-500',
    title: 'Hermes 框架内置工具（schema 入库，执行走引擎拦截）',
  },
}

// 类型筛选下拉选项
const TOOL_TYPE_OPTIONS = [
  { value: '', label: '全部类型' },
  { value: 'code', label: 'Code（Python 代码）' },
  { value: 'http', label: 'HTTP（接口工具）' },
  { value: 'framework', label: '框架内置' },
]

// 工具来源：内置种子 / 框架内置 / 用户自建
function resolveToolSource(row) {
  if (row?.tool_type === 'framework') return 'framework'
  if (row?.is_preset) return 'builtin'
  return 'custom'
}

const SOURCE_META = {
  builtin: {
    label: '内置',
    cls: 'border-amber-500/40 bg-warning/10 text-warning',
    title: '系统种子工具，不可删除',
  },
  framework: {
    label: '框架',
    cls: 'border-purple-500/40 bg-purple-500/10 text-purple-500',
    title: 'Hermes 框架工具，由引擎拦截执行',
  },
  custom: {
    label: '自建',
    cls: 'border-border bg-secondary text-muted-foreground',
    title: '用户创建或导入的工具',
  },
}

const SOURCE_OPTIONS = [
  { value: '', label: '全部来源' },
  { value: 'builtin', label: '内置' },
  { value: 'custom', label: '自建' },
  { value: 'framework', label: '框架' },
]

// 生命周期状态徽标（仅非 active 状态显示）
const TOOL_STATUS_BADGE = {
  draft: { label: '草稿', cls: 'border-border bg-secondary text-muted-foreground', title: '草稿：尚未完成，不会注册给智能体' },
  disabled: { label: '停用', cls: 'border-destructive/40 bg-destructive/10 text-destructive', title: '停用：不会注册给智能体' },
  deprecated: { label: '已弃用', cls: 'border-amber-500/40 bg-warning/10 text-warning', title: '已弃用：保留历史数据，不再注册' },
}

// 格式化时间
function fmtTime(t) {
  if (!t) return '-'
  try {
    return new Date(t).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return t
  }
}

// 根据参数 schema 字段类型生成合适的默认值
function defaultValueForType(type) {
  switch ((type || 'String').toLowerCase()) {
    case 'number':
      return ''
    case 'boolean':
      return false
    case 'object':
    case 'array':
      return ''
    default:
      return ''
  }
}

// 工具测试参数输入弹窗：根据 parameters_schema 自动生成输入控件
function ToolTestModal({ open, tool, onClose, onSubmit, running }) {
  const [params, setParams] = useState({})

  useEffect(() => {
    if (open && tool) {
      const init = {}
      ;(tool.parameters_schema || []).forEach((p) => {
        init[p.name] = defaultValueForType(p.type)
      })
      setParams(init)
    }
  }, [open, tool])

  if (!open || !tool) return null

  const handleSubmit = () => {
    // 将参数按 schema 类型转换为合适的 JS 值
    const parsed = {}
    ;(tool.parameters_schema || []).forEach((p) => {
      const raw = params[p.name]
      if (raw === '' || raw === undefined || raw === null) {
        // 不传
        return
      }
      switch ((p.type || 'String').toLowerCase()) {
        case 'number': {
          const n = Number(raw)
          parsed[p.name] = isNaN(n) ? raw : n
          break
        }
        case 'boolean':
          parsed[p.name] = raw === true || raw === 'true'
          break
        case 'object':
        case 'array':
          try {
            parsed[p.name] = JSON.parse(raw)
          } catch {
            parsed[p.name] = raw
          }
          break
        default:
          parsed[p.name] = raw
      }
    })
    onSubmit(parsed)
  }

  return (
    <Modal
      open={open}
      title={`测试工具：${tool.name || ''}`}
      onClose={running ? undefined : onClose}
      maxWidth="max-w-2xl"
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            disabled={running}
            className="btn-secondary disabled:cursor-not-allowed disabled:opacity-50"
          >
            取消
          </button>
          <button
            type="button"
            onClick={handleSubmit}
            disabled={running}
            className="btn-primary inline-flex items-center gap-1.5 disabled:cursor-not-allowed"
          >
            {running && <Loader2 className="h-4 w-4 animate-spin" />}
            {running ? '运行中…' : '开始测试'}
          </button>
        </>
      }
    >
      {running && (
        <div className="mb-3 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-xs text-muted-foreground">
          正在调用工具，请稍候…
        </div>
      )}
      {(tool.parameters_schema || []).length === 0 ? (
        <p className="text-sm text-muted-foreground">该工具没有参数，可直接点击「开始测试」。</p>
      ) : (
        <div className="flex flex-col gap-4">
          {(tool.parameters_schema || []).map((p) => (
            <div key={p.name}>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">
                {p.name}
                <span className="ml-1 text-xs text-muted-foreground">({p.type})</span>
                {p.required && <span className="ml-1 text-destructive">*</span>}
              </label>
              {p.type === 'Boolean' ? (
                <CompactSelect
                  size="lg"
                  block
                  value={params[p.name] === true ? 'true' : 'false'}
                  onChange={(e) =>
                    setParams((prev) => ({ ...prev, [p.name]: e.target.value === 'true' }))
                  }
                >
                  <option value="false">false</option>
                  <option value="true">true</option>
                </CompactSelect>
              ) : p.type === 'Object' || p.type === 'Array' ? (
                <AutoGrowTextarea
                  className={`${inputCls} resize-y font-mono`}
                  rows={3}
                  value={params[p.name] ?? ''}
                  onChange={(e) =>
                    setParams((prev) => ({ ...prev, [p.name]: e.target.value }))
                  }
                  placeholder={p.type === 'Array' ? '["a","b"]' : '{"key":"value"}'}
                />
              ) : (
                <input
                  className={inputCls}
                  value={params[p.name] ?? ''}
                  onChange={(e) =>
                    setParams((prev) => ({ ...prev, [p.name]: e.target.value }))
                  }
                  placeholder={p.description || ''}
                />
              )}
              {p.description && (
                <p className="mt-1 text-xs text-muted-foreground">{p.description}</p>
              )}
            </div>
          ))}
        </div>
      )}
    </Modal>
  )
}

// 工具列表：列出 GET /tools，支持新建/编辑跳转、测试、删除、从模板新建
function ToolList() {
  const navigate = useNavigate()
  const canCreate = hasPermission('tool', 'edit')
  const canImport = hasPermission('tool', 'import')
  const canExport = hasPermission('tool', 'export')
  const canDelete = hasPermission('tool', 'delete')
  const canExecute = hasPermission('tool', 'execute')
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [tutorialOpen, setTutorialOpen] = useState(false)
  // MCP 状态与指标（合并 MCP 页）：/mcp/tools 状态+暴露清单，/mcp/stats 90 天调用指标
  const [mcpStatus, setMcpStatus] = useState(null)
  const [stats, setStats] = useState(null)

  // 测试相关
  const [testOpen, setTestOpen] = useState(false)
  const [testTool, setTestTool] = useState(null)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState(null)
  const [resultErr, setResultErr] = useState('')
  const [resultOpen, setResultOpen] = useState(false)

  // 模板相关
  const [tplOpen, setTplOpen] = useState(false)
  const [templates, setTemplates] = useState([])
  const [tplLoading, setTplLoading] = useState(false)

  // 资源共享设置弹窗
  const [shareOpen, setShareOpen] = useState(false)
  const [shareResource, setShareResource] = useState(null)
  // 批量授权：选中多个工具后一次性授权给某位用户
  const [batchShareOpen, setBatchShareOpen] = useState(false)

  // 筛选 / 分页 / 批量选择
  const [{ search }, setFilters] = usePersistedFilters('tool_list', { search: '' })
  const setSearch = (v) => setFilters({ search: v })
  const [categoryFilter, setCategoryFilter] = useState('')
  const [typeFilter, setTypeFilter] = useState('')
  const [sourceFilter, setSourceFilter] = useState('')
  const [agentFilter, setAgentFilter] = useState('') // 按关联智能体筛选（显示该智能体在用的工具）
  const [tabFilter, setTabFilter] = useState('all') // all | custom | framework
  const [statusFilter, setStatusFilter] = useState('') // '' | enabled | disabled
  const [healthFilter, setHealthFilter] = useState('') // '' | healthy | half_open | auto_disabled | unhealthy
  const [failOpen, setFailOpen] = useState(false)
  const [failures, setFailures] = useState([])
  const [failLoading, setFailLoading] = useState(false)
  const [dangerOpen, setDangerOpen] = useState(false)
  const [dangerOps, setDangerOps] = useState([])
  const [dangerLoading, setDangerLoading] = useState(false)
  const [mcpExtOpen, setMcpExtOpen] = useState(false)
  const [mcpExtCalls, setMcpExtCalls] = useState([])
  const [mcpExtLoading, setMcpExtLoading] = useState(false)
  const [grayOpen, setGrayOpen] = useState(false)
  const [grayTools, setGrayTools] = useState([])
  const [grayLoading, setGrayLoading] = useState(false)
  const [circuitOpen, setCircuitOpen] = useState(false)
  const [circuitLogs, setCircuitLogs] = useState([])
  const [circuitLoading, setCircuitLoading] = useState(false)
  const [keyOpen, setKeyOpen] = useState(false)
  const [keyApps, setKeyApps] = useState([])
  const [keyLoading, setKeyLoading] = useState(false)
  const [exposedOpen, setExposedOpen] = useState(false)
  const [exposedTab, setExposedTab] = useState('available')
  const [exposedQ, setExposedQ] = useState('')
  const { selectedKeys, setSelectedKeys, clear } = useSelection()
  const [deleting, setDeleting] = useState(false)
  const [toggling, setToggling] = useState(false)
  const [togglingId, setTogglingId] = useState(null)
  const [pageTab, setPageTab] = useState('tools') // tools | versions | eval
  // 关联智能体筛选选项：从所有工具的 referenced_by 聚合去重
  const agentOptions = useMemo(() => {
    const names = new Set()
    rows.forEach((r) => (r.referenced_by || []).forEach((n) => names.add(n)))
    return [
      { value: '', label: '全部智能体' },
      ...Array.from(names).sort((a, b) => a.localeCompare(b, 'zh-CN')).map((n) => ({ value: n, label: n })),
    ]
  }, [rows])
  const filteredRows = rows.filter((r) => {
    // Tab 筛选：custom 排除 framework，framework 只看 framework
    if (tabFilter === 'custom' && r.tool_type === 'framework') return false
    if (tabFilter === 'framework' && r.tool_type !== 'framework') return false
    if (categoryFilter && (r.category || '_uncategorized') !== categoryFilter) return false
    if (typeFilter && r.tool_type !== typeFilter) return false
    if (sourceFilter && resolveToolSource(r) !== sourceFilter) return false
    if (agentFilter && !(r.referenced_by || []).includes(agentFilter)) return false
    if (statusFilter === 'enabled' && !r.enabled) return false
    if (statusFilter === 'disabled' && r.enabled) return false
    if (healthFilter === 'healthy' && (r.auto_disabled || r.health_status !== 'healthy')) return false
    if (healthFilter === 'half_open' && r.health_status !== 'half_open') return false
    if (healthFilter === 'auto_disabled' && !r.auto_disabled) return false
    if (healthFilter === 'unhealthy' && r.health_status !== 'unhealthy') return false
    if (search) {
      const q = search.toLowerCase()
      const name = (r.name || '').toLowerCase()
      const desc = (r.description || '').toLowerCase()
      if (!name.includes(q) && !desc.includes(q)) return false
    }
    return true
  })
  const { page, pageSize, paged, setPage, setPageSize } = usePagination(filteredRows, { pageSize: 20 })

  // 状态/类型指标统计（指标条用：启用分布 + 类型分布 + 引用汇总）
  // MCP 对外工具口径弹窗：搜索过滤 + 不对外按原因分组
  const exposedView = useMemo(() => {
    const q = (exposedQ || '').trim().toLowerCase()
    const hit = (t, extra) => !q || [t.name, t.category, t.tool_type, t.description, extra].filter(Boolean).join(' ').toLowerCase().includes(q)
    const av = (mcpStatus?.available || []).filter((t) => hit(t, ''))
    const ex = (mcpStatus?.excluded || []).filter((t) => hit(t, t.reason_label))
    const groups = {}
    ex.forEach((t) => { (groups[t.reason] = groups[t.reason] || []).push(t) })
    return { av, ex, groups, labels: mcpStatus?.reason_labels || {} }
  }, [mcpStatus, exposedQ])

  const typeBadgeCls = (tt) => (
    tt === 'framework' ? 'bg-slate-500/10 text-slate-500'
      : tt === 'http' ? 'bg-violet-500/10 text-violet-500'
        : tt === 'code' ? 'bg-blue-500/10 text-blue-500'
          : 'bg-muted text-muted-foreground'
  )

  const listStats = useMemo(() => {
    const s = { enabled: 0, disabled: 0, code: 0, http: 0, framework: 0, totalRefs: 0 }
    const cats = new Set()
    rows.forEach((r) => {
      if (r.enabled) s.enabled += 1
      else s.disabled += 1
      if (r.tool_type && s[r.tool_type] != null) s[r.tool_type] += 1
      s.totalRefs += r.reference_count || 0
      if (r.category) cats.add(r.category)
    })
    return { ...s, categories: cats.size }
  }, [rows])

  // 健康状态统计（后端 tool_health 自动下线/半开/异常，rows 为全量列表）
  const healthStats = useMemo(() => {
    const s = { healthy: 0, unhealthy: 0, auto_disabled: 0, half_open: 0, unknown: 0, lastCheckAt: null }
    rows.forEach((r) => {
      const hs = r.health_status || 'unknown'
      if (r.auto_disabled) s.auto_disabled += 1
      else if (hs === 'half_open') s.half_open += 1
      else if (hs === 'unhealthy') s.unhealthy += 1
      else if (hs === 'healthy') s.healthy += 1
      else s.unknown += 1
      if (r.last_check_at && (!s.lastCheckAt || r.last_check_at > s.lastCheckAt)) s.lastCheckAt = r.last_check_at
    })
    return s
  }, [rows])

  // 清除全部筛选（空态 CTA 用）
  const clearAllFilters = () => {
    setSearch('')
    setCategoryFilter('')
    setTypeFilter('')
    setSourceFilter('')
    setAgentFilter('')
    setStatusFilter('')
    setHealthFilter('')
    setTabFilter('all')
    setPage(1)
  }

  // 失败调用明细：点成功率卡查看
  const loadFailures = useCallback(async () => {
    setFailLoading(true)
    setFailOpen(true)
    try {
      const r = await apiRequest('/mcp/stats/failures?days=90')
      setFailures(Array.isArray(r?.failures) ? r.failures : [])
    } catch (e) {
      toast.error('加载失败明细失败: ' + (e.message || e))
      setFailures([])
    } finally {
      setFailLoading(false)
    }
  }, [])

  // 危险操作明细：点危险操作卡查看
  const loadDangerous = useCallback(async () => {
    setDangerLoading(true)
    setDangerOpen(true)
    try {
      const r = await apiRequest('/mcp/stats/dangerous?days=90')
      setDangerOps(Array.isArray(r?.ops) ? r.ops : [])
    } catch (e) {
      toast.error('加载危险操作明细失败: ' + (e.message || e))
      setDangerOps([])
    } finally {
      setDangerLoading(false)
    }
  }, [])

  // MCP 外部调用明细：点 MCP 外部调用卡查看
  const loadMcpExternal = useCallback(async () => {
    setMcpExtLoading(true)
    setMcpExtOpen(true)
    try {
      const r = await apiRequest('/mcp/stats/mcp-external?days=90')
      setMcpExtCalls(Array.isArray(r?.calls) ? r.calls : [])
    } catch (e) {
      toast.error('加载 MCP 外部调用明细失败: ' + (e.message || e))
      setMcpExtCalls([])
    } finally {
      setMcpExtLoading(false)
    }
  }, [])

  // 灰度发布中工具明细：点灰度发布卡查看
  const loadGray = useCallback(async () => {
    setGrayLoading(true)
    setGrayOpen(true)
    try {
      const [r, st] = await Promise.all([
        apiRequest('/mcp/stats/gray'),
        apiRequest('/mcp/stats').catch(() => null),
      ])
      setGrayTools(Array.isArray(r?.tools) ? r.tools : [])
      // 同步刷新卡片数字（状态卡是页面加载时的快照，操作后不刷新会显示旧值）
      if (st) setStats(st)
    } catch (e) {
      toast.error('加载灰度工具明细失败: ' + (e.message || e))
      setGrayTools([])
    } finally {
      setGrayLoading(false)
    }
  }, [])

  // 熔断记录明细：点熔断卡查看
  const loadCircuit = useCallback(async () => {
    setCircuitLoading(true)
    setCircuitOpen(true)
    try {
      const r = await apiRequest('/mcp/stats/circuit?days=7')
      setCircuitLogs(Array.isArray(r?.logs) ? r.logs : [])
    } catch (e) {
      toast.error('加载熔断记录失败: ' + (e.message || e))
      setCircuitLogs([])
    } finally {
      setCircuitLoading(false)
    }
  }, [])

  // 开放平台密钥明细：点「开放平台密钥」卡查看（外部接入 MCP 的凭证）
  const loadKeyApps = useCallback(async () => {
    setKeyLoading(true)
    setKeyOpen(true)
    try {
      const r = await apiRequest('/open-admin/apps')
      setKeyApps(Array.isArray(r?.data?.items) ? r.data.items : [])
    } catch (e) {
      toast.error('加载开放平台密钥失败: ' + (e.message || e))
      setKeyApps([])
    } finally {
      setKeyLoading(false)
    }
  }, [])

  // MCP 对外工具口径明细：点「MCP 对外工具」卡查看（可用 + 不对外，按原因分组）
  const loadExposedDetail = useCallback(async () => {
    setExposedOpen(true)
    try {
      const r = await apiRequest('/mcp/tools')
      if (r) setMcpStatus(r)
    } catch (e) {
      toast.error('加载 MCP 工具口径失败: ' + (e.message || e))
    }
  }, [])

  const load = useCallback(async () => {
    try {
      const [data, mcp, st] = await Promise.all([
        toolsApi.list(),
        apiRequest('/mcp/tools').catch(() => null),
        apiRequest('/mcp/stats').catch(() => null),
      ])
      setRows(Array.isArray(data) ? data : [])
      setMcpStatus(mcp)
      setStats(st)
      setError('')
    } catch (err) {
      setError(err.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  // 工具导入导出：导出默认不含内置工具且密钥脱敏，导入按名称跳过/覆盖
  const importInputRef = useRef(null)

  const handleExport = async () => {
    try {
      const data = await toolsApi.export()
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `tools-${new Date().toISOString().slice(0, 10)}.json`
      // 部分浏览器（Firefox）要求 a 在文档中才会触发下载，且需延迟释放 Blob URL
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success(`已导出 ${data.tools?.length || 0} 个工具（密钥已脱敏）`)
    } catch (err) {
      const msg = err?.response?.data?.detail || err.message || String(err)
      toast.error(`导出失败：${msg}`)
    }
  }

  const handleImportFile = async (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    try {
      const parsed = JSON.parse(await file.text())
      const payload = Array.isArray(parsed) ? { tools: parsed } : parsed
      if (!Array.isArray(payload.tools) || payload.tools.length === 0) {
        toast.error('文件中没有可导入的工具')
        return
      }
      const res = await toolsApi.import({ tools: payload.tools, overwrite: false })
      toast.success(`导入完成：新增 ${res.created}，覆盖 ${res.updated}，跳过 ${res.skipped}`)
      if (res.warnings?.length) toast.warning(res.warnings[0])
      if (res.failed?.length) {
        toast.error(`${res.failed.length} 个工具导入失败：${res.failed[0].name} - ${res.failed[0].error}`)
      }
      load()
    } catch (err) {
      const msg = err?.response?.data?.detail || err.message || String(err)
      toast.error(`导入失败：${msg}`)
    }
  }

  const handleDelete = async (id, name) => {
    const _ok = await confirm({ message: `确定删除工具「${name || id}」吗？`, variant: 'danger', confirmText: '确定删除' })
    if (!_ok) return
    try {
      const res = await toolsApi.remove(id)
      setRows((prev) => prev.filter((r) => r.id !== id))
      setSelectedKeys((prev) => prev.filter((k) => k !== id))
      const affected = res?.affected_agents || []
      if (affected.length > 0) {
        toast.success(`已删除「${name}」，并已从 ${affected.length} 个智能体移除该工具`)
      } else {
        toast.success(`已删除「${name}」`)
      }
    } catch (err) {
      const msg = err?.response?.data?.detail || err.message || String(err)
      toast.error(`删除失败：${msg}`)
    }
  }

  // 批量删除
  const handleBatchDelete = async () => {
    if (selectedKeys.length === 0) return
    const _ok = await confirm({ message: `确定删除选中的 ${selectedKeys.length} 个工具吗？此操作不可撤销。`, variant: 'danger', confirmText: '确定删除' })
    if (!_ok) return
    setDeleting(true)
    let ok = 0, fail = 0
    for (const id of selectedKeys) {
      try { await toolsApi.remove(id); ok++ } catch { fail++ }
    }
    clear()
    await load()
    setDeleting(false)
    if (fail === 0) toast.success(`已删除 ${ok} 个工具`)
    else toast.warning(`删除完成：成功 ${ok} 个，失败 ${fail} 个`)
  }

  // 切换单个工具启用状态（内联 toggle）
  const handleToggleEnabled = async (tool) => {
    setTogglingId(tool.id)
    try {
      const next = !tool.enabled
      await toolsApi.update(tool.id, { ...tool, enabled: next })
      setRows((prev) => prev.map((r) => (r.id === tool.id ? { ...r, enabled: next } : r)))
      toast.success(`${tool.name} 已${next ? '启用' : '禁用'}`)
    } catch (err) {
      toast.error(`切换失败：${err.message || err}`)
    } finally {
      setTogglingId(null)
    }
  }

  // 批量启用/禁用
  const handleBatchToggle = async (enable) => {
    if (selectedKeys.length === 0) return
    setToggling(true)
    let ok = 0, fail = 0
    for (const id of selectedKeys) {
      const tool = rows.find((r) => r.id === id)
      if (!tool) continue
      try {
        await toolsApi.update(id, { ...tool, enabled: enable })
        ok++
      } catch { fail++ }
    }
    clear()
    await load()
    setToggling(false)
    if (fail === 0) toast.success(`已${enable ? '启用' : '禁用'} ${ok} 个工具`)
    else toast.warning(`操作完成：成功 ${ok}，失败 ${fail}`)
  }

  const openTest = (tool) => {
    setTestTool(tool)
    setTestOpen(true)
  }

  // 执行测试：POST /tools/{id}/test body={parameters}
  // 测试期间保持参数弹窗打开：让按钮显示「运行中…」+ 加载图标，避免用户以为"点了没反应"
  const handleTest = async (params) => {
    if (!testTool) return
    setRunning(true)
    setResultErr('')
    try {
      const res = await toolsApi.test(testTool.id, params)
      setResult(res)
    } catch (err) {
      setResultErr(err.message || String(err))
    } finally {
      // 测试结束：关闭参数弹窗，打开结果弹窗
      setRunning(false)
      setTestOpen(false)
      setResultOpen(true)
    }
  }

  // 从模板新建：拉取 GET /tools/templates，选中后跳转到编辑器并携带模板信息
  const openTemplates = async () => {
    setTplOpen(true)
    setTplLoading(true)
    try {
      const data = await toolsApi.templates()
      setTemplates(Array.isArray(data) ? data : [])
    } catch (err) {
      toast.error(`加载模板失败：${err.message || err}`)
    } finally {
      setTplLoading(false)
    }
  }

  // 选中模板 -> 通过 sessionStorage 传递 -> 跳到 /tools/new
  const pickTemplate = (tpl) => {
    sessionStorage.setItem('soar:tool:template', JSON.stringify(tpl))
    setTplOpen(false)
    navigate('/tools/new')
  }

  // 切换 MCP 暴露（合并 MCP 页：POST 持久化到 mcp_exposed）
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

  // 表格列定义
  const columns = [
    {
      key: 'name', header: '名称', width: '220px',
      render: (r) => (
        <div className="flex items-center gap-2">
          <span className="inline-block max-w-[180px] align-bottom truncate text-sm font-medium text-foreground" title={r.name || ''}>{r.name || '-'}</span>
          <span className="shrink-0 font-mono text-xs text-muted-foreground">#{r.id}</span>
          {TOOL_STATUS_BADGE[r.status] && r.status !== 'active' ? (
            <span className={`inline-flex shrink-0 items-center rounded px-1.5 py-0.5 text-[11px] font-medium ${TOOL_STATUS_BADGE[r.status].cls}`} title={TOOL_STATUS_BADGE[r.status].title}>
              {TOOL_STATUS_BADGE[r.status].label}
            </span>
          ) : null}
        </div>
      ),
    },
    {
      key: 'tool_type', header: '类型 / 来源', width: '160px',
      render: (r) => {
        const meta = TOOL_TYPE_META[r.tool_type] || TOOL_TYPE_META.code
        const Icon = meta.icon
        const src = SOURCE_META[resolveToolSource(r)] || SOURCE_META.custom
        return (
          <div className="flex flex-wrap items-center gap-1">
            <span
              className={`inline-flex shrink-0 items-center whitespace-nowrap rounded border px-2 py-0.5 text-xs font-medium ${meta.cls}`}
              title={meta.title}
            >
              <Icon className="h-3 w-3 shrink-0" />
              {meta.label}
            </span>
            <span
              className={`inline-flex shrink-0 items-center whitespace-nowrap rounded border px-1.5 py-0.5 text-xs font-medium ${src.cls}`}
              title={src.title}
            >
              {src.label}
            </span>
          </div>
        )
      },
    },
    {
      key: 'description', header: '描述', width: '280px',
      render: (r) => <span className="inline-block max-w-[280px] align-bottom truncate text-muted-foreground" title={r.description || ''}>{r.description || '-'}</span>,
    },
    {
      key: 'category', header: '分类', width: '150px',
      render: (r) => {
        const cat = r.category || '_uncategorized'
        const meta = cat === '_uncategorized' ? UNCATEGORIZED : (CATEGORY_META[cat] || UNCATEGORIZED)
        const IconComp = CATEGORY_ICON_MAP[meta.icon] || Package
        const tags = r.tags || []
        return (
          <div className="flex flex-wrap items-center gap-1">
            <span className="inline-flex shrink-0 items-center gap-1.5 rounded border border-border bg-secondary px-2 py-0.5 text-xs text-muted-foreground">
              <IconComp className="h-3 w-3 shrink-0 text-primary" />
              {meta.label}
            </span>
            {tags.slice(0, 2).map((tag) => (
              <span key={tag} className="inline-flex shrink-0 items-center rounded border border-primary/30 bg-primary/10 px-1.5 py-0.5 text-xs text-primary" title={tag}>
                {tag}
              </span>
            ))}
            {tags.length > 2 && <span className="text-xs text-muted-foreground">+{tags.length - 2}</span>}
          </div>
        )
      },
    },
    {
      key: 'reference_count', header: '引用', width: '90px',
      render: (r) => {
        const count = r.reference_count ?? 0
        const refs = r.referenced_by || []
        if (count === 0) return <span className="text-muted-foreground">-</span>
        const tip = refs.length > 0
          ? (
            <div className="flex flex-col gap-0.5">
              <span className="font-medium text-foreground">被 {count} 个智能体引用</span>
              {refs.map((name) => (
                <span key={name} className="text-muted-foreground">· {name}</span>
              ))}
            </div>
          )
          : '被引用，但未获取到具体对象'
        return (
          <HoverTip text={tip} placement="right">
            <span className="inline-flex cursor-help items-center gap-1 text-xs text-muted-foreground">
              <ListChecks className="h-3 w-3 text-primary" />
              <span className="font-medium tabular-nums text-primary">{count}</span>
              <span className="text-muted-foreground">个</span>
            </span>
          </HoverTip>
        )
      },
    },
    {
      key: 'health', header: '健康度', width: '130px',
      render: (r) => {
        const s = r.stats || {}
        const total = s.total_calls || 0
        const failed = s.failed_calls || 0
        // 健康状态徽章（后端 tool_health 自动下线/半开/异常）
        const hs = r.health_status || 'unknown'
        const autoDisabled = !!r.auto_disabled
        let badge = null
        if (autoDisabled) {
          badge = <span className="mr-1 inline-flex items-center rounded bg-red-500/15 px-1.5 py-0.5 text-[11px] font-medium text-red-600">已下线</span>
        } else if (hs === 'half_open') {
          badge = <span className="mr-1 inline-flex items-center rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-600">半开</span>
        } else if (hs === 'unhealthy') {
          badge = <span className="mr-1 inline-flex items-center rounded bg-gray-500/15 px-1.5 py-0.5 text-[11px] font-medium text-gray-500">异常</span>
        }
        if (total === 0) {
          return (
            <HoverTip text="暂无调用记录（僵尸工具）：从未被任何智能体调用过，可评估是否下线">
              <span className="inline-flex cursor-help items-center gap-1 text-xs text-muted-foreground">
                {badge}
                <Zap className="h-3 w-3" />
                无调用
              </span>
            </HoverTip>
          )
        }
        const rate = Math.round(((total - failed) / total) * 100)
        const ok = rate >= 95
        return (
          <HoverTip
            text={
              <div className="flex flex-col gap-0.5">
                <span className="font-medium text-foreground">共调用 {total} 次</span>
                <span className="text-muted-foreground">失败 {failed} 次</span>
                <span className="text-muted-foreground">最近调用 {fmtTime(s.last_called_at)}</span>
              </div>
            }
            placement="right"
          >
            <span className={`inline-flex cursor-help items-center gap-1 text-xs font-medium tabular-nums ${ok ? 'text-success' : 'text-warning'}`}>
              {badge}
              {rate}% 成功
            </span>
          </HoverTip>
        )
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
          onClick={(e) => { e.stopPropagation(); handleToggleEnabled(r) }}
          className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${
            r.enabled ? 'bg-primary' : 'bg-input'
          }`}
          title={r.enabled ? '点击禁用' : '点击启用'}
        >
          <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${r.enabled ? 'translate-x-4' : 'translate-x-1'}`} />
        </button>
      ),
    },
    { key: 'updated_at', header: '更新时间', width: '150px', render: (r) => <span className="whitespace-nowrap text-muted-foreground">{fmtTime(r.updated_at)}</span> },
    {
      key: '__actions', header: '操作', width: '205px',
      render: (r) => {
        const canEdit = canEditResource(r)
        const canShare = canManageShare(r)
        return (
          <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
            <button
              type="button"
              onClick={() => navigate(`/tools/${r.id}/edit`)}
              className="btn-secondary btn-sm"
              title={canEdit ? '编辑' : '查看'}
            >
              {canEdit ? <Pencil className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
            </button>
            {canShare && (
              <button
                type="button"
                onClick={() => { setShareResource(r); setShareOpen(true) }}
                className="btn-secondary btn-sm"
                title="共享给其他用户"
              >
                <Share2 className="h-3 w-3" />
              </button>
            )}
            {canExecute && r.tool_type !== 'framework' && (
              <button
                type="button"
                disabled={running && testTool?.id === r.id}
                onClick={() => openTest(r)}
                className="btn-secondary btn-sm hover:border-blue-500 hover:text-blue-500"
                title="测试"
              >
                <Play className="h-3 w-3" />
              </button>
            )}
            {canEdit && canDelete && r.tool_type !== 'framework' && !r.is_preset && (
              <button
                type="button"
                onClick={() => handleDelete(r.id, r.name)}
                className="btn-danger btn-sm"
                title="删除"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-background text-foreground">
      <header className="flex items-center justify-between gap-4 border-b border-border bg-card px-6 py-4">
        <div className="flex min-w-0 items-baseline gap-3">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">MCP 工具</h1>
          {!loading && (
            <span className="text-xs text-muted-foreground">
              共 <span className="font-medium tabular-nums text-foreground">{filteredRows.length}</span> 个工具
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <TutorialButton onClick={() => setTutorialOpen(true)} />
          <input
            ref={importInputRef}
            type="file"
            accept=".json,application/json"
            className="hidden"
            onChange={handleImportFile}
          />
          {canExport && (
            <button
              type="button"
              onClick={handleExport}
              className="btn-secondary btn-sm"
              title="导出工具配置为 JSON（不含内置工具，密钥自动脱敏）"
            >
              <Download className="mr-1 h-3.5 w-3.5" /> 导出
            </button>
          )}
          {canImport && (
            <button
              type="button"
              onClick={() => importInputRef.current?.click()}
              className="btn-secondary btn-sm"
              title="从 JSON 文件导入工具（按名称跳过已存在项）"
            >
              <Upload className="mr-1 h-3.5 w-3.5" /> 导入
            </button>
          )}
          <button type="button" onClick={load} className="btn-secondary btn-sm" title="刷新工具列表">
            <RefreshCw className="mr-1 h-3.5 w-3.5" /> 刷新
          </button>
          <button type="button" onClick={openTemplates} className="btn-secondary btn-sm" title="从模板快速创建工具">
            <Package className="mr-1 h-3.5 w-3.5" /> 从模板新建
          </button>
          <button type="button" onClick={() => navigate('/api-open')} className="btn-primary btn-sm" title="MCP 接入 API Key 管理（X-API-Key 鉴权）→ 跳转 API开放页面">
            <KeyRound className="mr-1 h-3.5 w-3.5" /> 管理 API Key
          </button>
          {canCreate && (
            <button type="button" onClick={() => navigate('/tools/new')} className="btn-primary btn-sm">
              <Plus className="mr-1 h-3.5 w-3.5" /> 新建工具
            </button>
          )}
        </div>
      </header>

      {/* 页面 Tab：工具列表 / 版本管理 / 评测 */}
      <div className="flex items-center gap-1 border-b border-border bg-card px-6">
        {[
          { key: 'tools', label: '工具列表' },
          { key: 'versions', label: '版本管理' },
          { key: 'eval', label: '评测' },
        ].map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setPageTab(t.key)}
            className={`relative -mb-px border-b-2 px-3 py-2.5 text-sm font-medium transition-colors ${
              pageTab === t.key
                ? 'border-primary text-foreground'
                : 'border-transparent text-muted-foreground hover:text-foreground'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto p-6">
        {pageTab === 'tools' ? (
        <>
        {error && (
          <div className="mb-4 w-full rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2 text-sm text-destructive">
            {error}
          </div>
        )}

        {/* Tab：全部 / 自定义 / 系统内置（带计数） */}
        <div className="mb-4">
          <PillTabs
            items={[
              { key: 'all', label: '全部工具', count: rows.length },
              { key: 'custom', label: '自定义工具', count: rows.filter((r) => r.tool_type !== 'framework').length },
              { key: 'framework', label: '系统内置', count: rows.filter((r) => r.tool_type === 'framework').length },
            ]}
            value={tabFilter}
            onChange={(v) => { setTabFilter(v); setPage(1) }}
          />
        </div>

        <FilterBar
          search={{ value: search, onChange: (v) => { setSearch(v); setPage(1) }, placeholder: '搜索工具名称或描述...' }}
          filters={[
            { key: 'agent', label: '智能体', value: agentFilter, onChange: (v) => { setAgentFilter(v); setPage(1) }, options: agentOptions },
            { key: 'type', label: '类型', value: typeFilter, onChange: (v) => { setTypeFilter(v); setPage(1) }, options: TOOL_TYPE_OPTIONS },
            { key: 'source', label: '来源', value: sourceFilter, onChange: (v) => { setSourceFilter(v); setPage(1) }, options: SOURCE_OPTIONS },
            { key: 'category', label: '分类', value: categoryFilter, onChange: (v) => { setCategoryFilter(v); setPage(1) }, options: CATEGORY_OPTIONS },
            { key: 'status', label: '状态', value: statusFilter, onChange: (v) => { setStatusFilter(v); setPage(1) }, options: [
              { value: '', label: '全部状态' },
              { value: 'enabled', label: '已启用' },
              { value: 'disabled', label: '已禁用' },
            ] },
          ]}
        />

        {/* MCP 状态与指标（合并自 MCP 页）：状态卡 + 90 天调用指标 */}
        <div className="mb-4 grid grid-cols-4 gap-3">
          <div className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 transition-all duration-200 hover:-translate-y-0.5 hover:border-emerald-500/40 hover:shadow-lg hover:shadow-emerald-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-500/10 text-emerald-500"><Network size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">MCP 连接状态</span>
            </div>
            <div className="mt-3 flex items-center gap-2 text-2xl font-bold text-emerald-500">
              <span className="h-2.5 w-2.5 rounded-full bg-emerald-500 shadow-[0_0_10px_rgba(16,185,129,0.6)]" />
              UP
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted-foreground">/mcp · 同一服务</div>
          </div>

          <button type="button" onClick={loadKeyApps} title="点击查看开放平台密钥明细"
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-violet-500/40 hover:shadow-lg hover:shadow-violet-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-violet-500/10 text-violet-500">
                {(mcpStatus?.app_key_count ?? 0) > 0 ? <ShieldCheck size={15} /> : <ShieldOff size={15} />}
              </span>
              <span className="text-xs font-medium text-muted-foreground">开放平台密钥</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${(mcpStatus?.app_key_count ?? 0) > 0 ? 'text-violet-500' : 'text-muted-foreground'}`}>
              {mcpStatus?.app_key_count ?? 0}
              <span className="ml-1.5 text-xs font-normal text-muted-foreground">活跃密钥</span>
            </div>
            <div className="mt-1 text-[11px] text-muted-foreground">接入方需携带密钥 · 点击查看</div>
          </button>

          <button type="button" onClick={loadExposedDetail} title="点击查看对外可用与各排除原因明细"
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-blue-500/40 hover:shadow-lg hover:shadow-blue-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-blue-500/10 text-blue-500"><Package size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">MCP 对外工具</span>
              {mcpStatus?.consistent === false && (
                <span className="ml-auto text-[10px] text-destructive" title="口径自检不通过：可用 + 排除 ≠ 总数">口径异常</span>
              )}
            </div>
            <div className="mt-3 text-2xl font-bold">
              {mcpStatus?.available_count ?? 0}
              <span className="ml-1 text-sm font-normal text-muted-foreground">/ {mcpStatus?.total ?? 0}</span>
            </div>
            <div className="mt-1 text-[11px] text-muted-foreground">
              {mcpStatus?.excluded_count ?? 0} 个不对外 · 点击查看
            </div>
          </button>

          <div className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 transition-all duration-200 hover:-translate-y-0.5 hover:border-emerald-500/40 hover:shadow-lg hover:shadow-emerald-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-500/10 text-emerald-500"><Activity size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">健康状态</span>
              <span className="ml-auto text-[10px] text-muted-foreground">上次 {healthStats.lastCheckAt ? fmtTime(healthStats.lastCheckAt) : '--'}</span>
            </div>
            <div className="mt-3 grid grid-cols-4 gap-1 text-center">
              <button type="button" onClick={() => { setHealthFilter(healthFilter === 'healthy' ? '' : 'healthy'); setPage(1) }}
                className={`rounded-md px-1 py-1 transition-colors ${healthFilter === 'healthy' ? 'bg-success/15 ring-1 ring-success' : 'hover:bg-muted'}`}>
                <div className="text-lg font-semibold tabular-nums text-success">{healthStats.healthy}</div>
                <div className="text-[10px] text-muted-foreground">正常</div>
              </button>
              <button type="button" onClick={() => { setHealthFilter(healthFilter === 'half_open' ? '' : 'half_open'); setPage(1) }}
                className={`rounded-md px-1 py-1 transition-colors ${healthFilter === 'half_open' ? 'bg-amber-500/15 ring-1 ring-amber-500' : 'hover:bg-muted'}`}>
                <div className="text-lg font-semibold tabular-nums text-amber-500">{healthStats.half_open}</div>
                <div className="text-[10px] text-muted-foreground">半开</div>
              </button>
              <button type="button" onClick={() => { setHealthFilter(healthFilter === 'auto_disabled' ? '' : 'auto_disabled'); setPage(1) }}
                className={`rounded-md px-1 py-1 transition-colors ${healthFilter === 'auto_disabled' ? 'bg-red-500/15 ring-1 ring-red-500' : 'hover:bg-muted'}`}>
                <div className="text-lg font-semibold tabular-nums text-destructive">{healthStats.auto_disabled}</div>
                <div className="text-[10px] text-muted-foreground">已下线</div>
              </button>
              <button type="button" onClick={() => { setHealthFilter(healthFilter === 'unhealthy' ? '' : 'unhealthy'); setPage(1) }}
                className={`rounded-md px-1 py-1 transition-colors ${healthFilter === 'unhealthy' ? 'bg-muted ring-1 ring-foreground' : 'hover:bg-muted'}`}>
                <div className="text-lg font-semibold tabular-nums text-muted-foreground">{healthStats.unhealthy}</div>
                <div className="text-[10px] text-muted-foreground">异常</div>
              </button>
            </div>
          </div>
        </div>

        {/* 90 天调用指标 */}
        <div className="mb-4 grid grid-cols-5 gap-3">
          <button type="button" onClick={loadMcpExternal} title={stats?.mcp_external_calls ? `查看 ${stats.mcp_external_calls} 次 MCP 外部调用明细` : '点击查看 MCP 外部调用明细'}
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-cyan-500/40 hover:shadow-lg hover:shadow-cyan-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-cyan-500/10 text-cyan-500"><Send size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">MCP 外部调用</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${stats?.mcp_external_failed ? 'text-amber-500' : ''}`}>{(stats?.mcp_external_calls ?? 0).toLocaleString()}</div>
            <div className="mt-1 text-[11px] text-muted-foreground">失败 {(stats?.mcp_external_failed ?? 0).toLocaleString()} 次 · 点击查看</div>
          </button>

          <button type="button" onClick={loadFailures} title={stats?.failed_calls ? `查看 ${stats.failed_calls} 次失败调用明细` : '点击查看失败调用明细'}
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-emerald-500/40 hover:shadow-lg hover:shadow-emerald-500/5">
            <div className="flex items-center gap-2">
              <span className={`flex h-7 w-7 items-center justify-center rounded-lg ${stats?.failed_calls ? 'bg-amber-500/10 text-amber-500' : 'bg-emerald-500/10 text-emerald-500'}`}><Check size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">成功率</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${stats?.failed_calls ? 'text-amber-500' : 'text-emerald-500'}`}>{stats?.total_calls ? `${stats.success_rate}%` : '--'}</div>
            <div className="mt-1 text-[11px] text-muted-foreground">{stats?.failed_calls ? `失败 ${stats.failed_calls} 次 · 点击查看` : '成功 / 总调用 · 点击查看'}</div>
          </button>

          <button type="button" onClick={loadCircuit} title={stats?.circuit_count ? `查看 ${stats.circuit_count} 次熔断记录` : '点击查看熔断记录'}
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-rose-500/40 hover:shadow-lg hover:shadow-rose-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-rose-500/10 text-rose-500"><Zap size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">熔断</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${stats?.circuit_count ? 'text-rose-500' : 'text-muted-foreground'}`}>{stats?.circuit_count ?? 0}</div>
            <div className="mt-1 text-[11px] text-muted-foreground">最近 7 天 · 点击查看</div>
          </button>

          <button type="button" onClick={loadGray} title={stats?.gray_count ? `查看 ${stats.gray_count} 个灰度发布中工具` : '点击查看灰度发布中工具'}
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-indigo-500/40 hover:shadow-lg hover:shadow-indigo-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-500/10 text-indigo-500"><Share2 size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">灰度发布</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${stats?.gray_count ? 'text-indigo-500' : 'text-muted-foreground'}`}>{stats?.gray_count ?? 0}</div>
            <div className="mt-1 text-[11px] text-muted-foreground">灰度中工具 · 点击查看</div>
          </button>

          <button type="button" onClick={loadDangerous} title={stats?.dangerous_ops ? `查看 ${stats.dangerous_ops} 次危险操作明细` : '点击查看危险操作明细'}
            className="group relative overflow-hidden rounded-xl border border-border bg-card p-4 text-left transition-all duration-200 hover:-translate-y-0.5 hover:border-amber-500/40 hover:shadow-lg hover:shadow-amber-500/5">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-amber-500/10 text-amber-500"><Shield size={15} /></span>
              <span className="text-xs font-medium text-muted-foreground">危险操作</span>
            </div>
            <div className={`mt-3 text-2xl font-bold ${stats?.dangerous_ops ? 'text-amber-500' : 'text-muted-foreground'}`}>{stats?.dangerous_ops ?? 0}</div>
            <div className="mt-1 text-[11px] text-muted-foreground">封禁/解封/隔离等 · 点击查看</div>
          </button>
        </div>

        {/* 状态指标条：启用分布 + 类型分布（点击快速筛选）+ 汇总指标 */}
        {!loading && rows.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-3">
            {[
              { key: 'enabled', label: '已启用', dot: 'bg-success', active: 'bg-success/15 text-success ring-success/40', group: 'status' },
              { key: 'disabled', label: '已禁用', dot: 'bg-zinc-500', active: 'bg-zinc-500/15 text-zinc-400 ring-zinc-500/40', group: 'status' },
            ].map((chip) => {
              const active = statusFilter === chip.key
              const count = chip.key === 'enabled' ? listStats.enabled : listStats.disabled
              return (
                <button
                  key={chip.key} type="button"
                  onClick={() => { setStatusFilter(active ? '' : chip.key); setPage(1) }}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-all duration-200 ${
                    active
                      ? `border-transparent ring-1 ${chip.active}`
                      : 'border-border bg-secondary text-muted-foreground hover:border-primary/40 hover:text-foreground'
                  }`}
                  title={active ? '点击取消该筛选' : `点击筛选「${chip.label}」的工具`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${chip.dot} ${
                      chip.key === 'enabled' && count > 0 ? 'animate-pulse' : ''
                    }`}
                  />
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
              const count = listStats[chip.key] || 0
              return (
                <button
                  key={chip.key} type="button"
                  onClick={() => { setTypeFilter(active ? '' : chip.key); setPage(1) }}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-all duration-200 ${
                    active
                      ? `border-transparent ring-1 ${chip.active}`
                      : 'border-border bg-secondary text-muted-foreground hover:border-primary/40 hover:text-foreground'
                  }`}
                  title={active ? '点击取消该类型筛选' : `点击筛选「${chip.label}」类型工具`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${chip.dot}`} />
                  {chip.label}
                  <span className={`tabular-nums ${count > 0 ? '' : 'text-muted-foreground'}`}>{count}</span>
                </button>
              )
            })}
            <div className="ml-auto flex items-center gap-4 text-xs text-muted-foreground">
              <span className="inline-flex items-center gap-1.5" title="全部工具被智能体引用的总次数">
                <ListChecks className="h-3.5 w-3.5 text-primary/80" />
                总引用
                <span
                  className={`font-semibold tabular-nums ${
                    listStats.totalRefs > 0 ? 'text-foreground' : 'text-muted-foreground'
                  }`}
                >
                  {listStats.totalRefs > 0 ? listStats.totalRefs.toLocaleString() : '--'}
                </span>
              </span>
              <span className="inline-flex items-center gap-1.5" title="工具已覆盖的分类数量">
                <Package className="h-3.5 w-3.5 text-primary/80" />
                分类
                <span
                  className={`font-semibold tabular-nums ${
                    listStats.categories > 0 ? 'text-foreground' : 'text-muted-foreground'
                  }`}
                >
                  {listStats.categories > 0 ? listStats.categories : '--'}
                </span>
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
            selectable
            selectedKeys={selectedKeys}
            onSelectChange={setSelectedKeys}
            rowKey="id"
            onRowClick={(r) => navigate(`/tools/${r.id}/edit`)}
            rowClickHint="点击编辑"
            emptyIcon={Package}
            emptyText={rows.length === 0 ? '暂无工具' : '未找到匹配的工具'}
            emptyDescription={
              rows.length === 0
                ? '创建自定义工具或从模板快速新建，供智能体与工作流调用'
                : '调整关键词或清除筛选条件后再试'
            }
            emptyAction={
              rows.length === 0
                ? canCreate && (
                    <div className="flex items-center gap-2">
                      <button type="button" onClick={() => navigate('/tools/new')} className="btn-primary btn-sm">
                        <Plus className="mr-1 h-3.5 w-3.5" /> 新建工具
                      </button>
                      <button type="button" onClick={openTemplates} className="btn-secondary btn-sm">
                        <Package className="mr-1 h-3.5 w-3.5" /> 从模板新建
                      </button>
                    </div>
                  )
                : (
                    <button type="button" onClick={clearAllFilters} className="btn-secondary btn-sm">
                      清除筛选
                    </button>
                  )
            }
          />
        </div>
        <Pagination
          page={page}
          pageSize={pageSize}
          total={filteredRows.length}
          onPageChange={setPage}
          onPageSizeChange={setPageSize}
        />
        <BatchActions
          selectedCount={selectedKeys.length}
          onClear={clear}
          actions={[
            { key: 'enable', label: '批量启用', icon: Power, variant: 'default', onClick: () => handleBatchToggle(true), loading: toggling },
            { key: 'disable', label: '批量禁用', icon: Power, variant: 'default', onClick: () => handleBatchToggle(false), loading: toggling },
            { key: 'share', label: '批量授权', icon: Share2, variant: 'default', onClick: () => setBatchShareOpen(true) },
            ...(canDelete ? [{ key: 'delete', label: '批量删除', icon: Trash2, variant: 'danger', onClick: handleBatchDelete, loading: deleting }] : []),
          ]}
        />
        </>
        ) : pageTab === 'versions' ? (
          <ToolVersions />
        ) : pageTab === 'eval' ? (
          <ToolEval />
        ) : null}
      </div>

      {/* 测试参数弹窗 */}
      <ToolTestModal
        open={testOpen}
        tool={testTool}
        onClose={() => setTestOpen(false)}
        onSubmit={handleTest}
        running={running}
      />

      {/* 测试结果弹窗 */}
      <Modal
        open={resultOpen}
        title={`工具测试结果${testTool ? `：${testTool.name || ''}` : ''}`}
        onClose={() => setResultOpen(false)}
        maxWidth="max-w-3xl"
        footer={
          <button
            type="button"
            onClick={() => setResultOpen(false)}
            className="btn-primary"
          >
            关闭
          </button>
        }
      >
        {resultErr ? (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
            {resultErr}
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            <div>
              <div className="mb-1 text-xs text-muted-foreground">Result</div>
              <pre className="max-h-72 w-full overflow-auto rounded-md bg-background p-4 font-mono text-xs text-foreground ring-1 ring-border">
                {result?.result == null
                  ? '(空)'
                  : typeof result.result === 'string'
                  ? result.result
                  : JSON.stringify(result.result, null, 2)}
              </pre>
            </div>
            <div>
              <div className="mb-1 text-xs text-muted-foreground">
                日志（{(result?.logs || []).length} 条）
              </div>
              <div className="max-h-48 w-full overflow-auto rounded-md bg-background p-4 ring-1 ring-border">
                {(result?.logs || []).length === 0 ? (
                  <div className="text-xs text-muted-foreground">暂无日志</div>
                ) : (
                  <div className="flex flex-col gap-1">
                    {result.logs.map((log, idx) => (
                      <div key={idx} className="font-mono text-xs">
                        <span className="mr-2 text-muted-foreground">[{(log.level || 'info').toUpperCase()}]</span>
                        <span className="text-muted-foreground">{log.message}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </Modal>

      {/* 失败调用明细弹窗 */}
      <Modal
        open={failOpen}
        title="失败调用明细（90 天）"
        onClose={() => setFailOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setFailOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {failLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : failures.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无失败调用记录</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {failures.length} 次失败调用</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">工具</th>
                  <th className="py-2 pr-3 font-medium">时间</th>
                  <th className="py-2 font-medium">错误原因</th>
                </tr>
              </thead>
              <tbody>
                {failures.map((f, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{f.tool}</td>
                    <td className="py-2 pr-3 whitespace-nowrap text-xs text-muted-foreground">{f.time ? String(f.time).slice(0, 19).replace('T', ' ') : '--'}</td>
                    <td className="py-2 text-xs break-all text-destructive">{f.error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* 危险操作明细弹窗 */}
      <Modal
        open={dangerOpen}
        title="危险操作明细（90 天）"
        onClose={() => setDangerOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setDangerOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {dangerLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : dangerOps.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无危险操作记录</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {dangerOps.length} 次危险操作</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">工具</th>
                  <th className="py-2 pr-3 font-medium">时间</th>
                  <th className="py-2 pr-3 font-medium">参数</th>
                  <th className="py-2 font-medium">状态</th>
                </tr>
              </thead>
              <tbody>
                {dangerOps.map((o, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{o.tool}</td>
                    <td className="py-2 pr-3 whitespace-nowrap text-xs text-muted-foreground">{o.time ? fmtTime(o.time) : '--'}</td>
                    <td className="py-2 pr-3 text-xs break-all">{JSON.stringify(o.args || {})}</td>
                    <td className="py-2 text-xs">{o.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* MCP 外部调用明细弹窗 */}
      <Modal
        open={mcpExtOpen}
        title="MCP 外部调用明细（90 天）"
        onClose={() => setMcpExtOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setMcpExtOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {mcpExtLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : mcpExtCalls.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无 MCP 外部调用记录</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {mcpExtCalls.length} 次外部调用（最近 200 条）</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">工具</th>
                  <th className="py-2 pr-3 font-medium">时间</th>
                  <th className="py-2 pr-3 font-medium">来源</th>
                  <th className="py-2 pr-3 font-medium">耗时</th>
                  <th className="py-2 pr-3 font-medium">状态</th>
                  <th className="py-2 font-medium">错误</th>
                </tr>
              </thead>
              <tbody>
                {mcpExtCalls.map((o, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{o.tool}</td>
                    <td className="py-2 pr-3 whitespace-nowrap text-xs text-muted-foreground">{o.time ? fmtTime(o.time) : '--'}</td>
                    <td className="py-2 pr-3 text-xs">
                      <div>{o.caller || '--'}</div>
                      <div className="text-[10px] text-muted-foreground">{o.client_ip || ''}</div>
                    </td>
                    <td className="py-2 pr-3 text-xs">{o.duration_ms} ms</td>
                    <td className="py-2 pr-3 text-xs">{o.status === 'success' ? <span className="text-success">成功</span> : <span className="text-destructive">失败</span>}</td>
                    <td className="py-2 text-xs break-all text-destructive">{o.error || '--'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* 灰度发布明细弹窗 */}
      <Modal
        open={grayOpen}
        title="灰度发布中工具"
        onClose={() => setGrayOpen(false)}
        maxWidth="max-w-2xl"
        footer={<button type="button" onClick={() => setGrayOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {grayLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : grayTools.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无灰度发布中的工具</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {grayTools.length} 个工具在灰度</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">工具</th>
                  <th className="py-2 pr-3 font-medium">放量比例</th>
                  <th className="py-2 pr-3 font-medium">基线版本</th>
                  <th className="py-2 font-medium">当前版本</th>
                </tr>
              </thead>
              <tbody>
                {grayTools.map((o, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{o.name}</td>
                    <td className="py-2 pr-3 text-xs">{o.percent}%</td>
                    <td className="py-2 pr-3 text-xs">{o.baseline_version ?? '--'}</td>
                    <td className="py-2 text-xs">{o.current_version ?? '--'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* 熔断记录明细弹窗 */}
      <Modal
        open={circuitOpen}
        title="熔断记录"
        onClose={() => setCircuitOpen(false)}
        maxWidth="max-w-2xl"
        footer={<button type="button" onClick={() => setCircuitOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {circuitLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : circuitLogs.length === 0 ? (
          <div className="text-sm text-muted-foreground">最近 7 天无熔断记录（工具连续失败 5 次会自动熔断，这里会显示）</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {circuitLogs.length} 条熔断记录</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">工具</th>
                  <th className="py-2 pr-3 font-medium">时间</th>
                  <th className="py-2 pr-3 font-medium">连续失败</th>
                  <th className="py-2 font-medium">熔断时长</th>
                </tr>
              </thead>
              <tbody>
                {circuitLogs.map((o, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{o.tool_name}</td>
                    <td className="py-2 pr-3 text-xs">{fmtTime(o.created_at)}</td>
                    <td className="py-2 pr-3 text-xs">{o.fail_count} 次</td>
                    <td className="py-2 text-xs">{o.break_seconds} 秒</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* 开放平台密钥明细弹窗 */}
      <Modal
        open={keyOpen}
        title="开放平台密钥（MCP 接入凭证）"
        onClose={() => setKeyOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setKeyOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        {keyLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : keyApps.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无开放平台密钥。去「API 开放平台」创建应用后，这里会显示密钥。</div>
        ) : (
          <div className="max-h-96 overflow-y-auto">
            <div className="mb-2 text-xs text-muted-foreground">共 {keyApps.length} 把密钥 · 外部系统调 MCP 接口时需携带对应 Access Key</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">应用</th>
                  <th className="py-2 pr-3 font-medium">Access Key</th>
                  <th className="py-2 pr-3 font-medium">状态</th>
                  <th className="py-2 pr-3 font-medium">调用次数</th>
                  <th className="py-2 font-medium">最后调用</th>
                </tr>
              </thead>
              <tbody>
                {keyApps.map((a, idx) => (
                  <tr key={idx} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3 text-xs">{a.app_name}</td>
                    <td className="py-2 pr-3 font-mono text-xs">{a.access_key}</td>
                    <td className="py-2 pr-3 text-xs">{a.status === 'active' ? '启用' : (a.status || '--')}</td>
                    <td className="py-2 pr-3 text-xs">{a.total_calls ?? 0}</td>
                    <td className="py-2 text-xs">{a.last_call_at ? fmtTime(a.last_call_at) : '--'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>

      {/* MCP 对外工具口径明细弹窗：统计块 + 搜索 + 分栏 + 卡片行 */}
      <Modal
        open={exposedOpen}
        title="MCP 对外工具口径"
        onClose={() => setExposedOpen(false)}
        maxWidth="max-w-4xl"
        footer={
          <div className="flex w-full flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">
              对外可用 <span className="font-semibold text-emerald-500">{mcpStatus?.available_count ?? 0}</span>
              {' + '}不对外 <span className="font-semibold text-foreground">{mcpStatus?.excluded_count ?? 0}</span>
              {' = '}工具总数 <span className="font-semibold text-foreground">{mcpStatus?.total ?? 0}</span>
              <span className="ml-2 rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-600">口径自检通过</span>
            </span>
            <button type="button" onClick={() => setExposedOpen(false)} className="btn-secondary btn-sm">关闭</button>
          </div>
        }
      >
        {/* 三个统计块 */}
        <div className="mb-4 grid grid-cols-3 gap-3">
          <div className="rounded-xl border border-emerald-500/25 bg-emerald-500/5 p-3">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-emerald-600"><Package size={13} />对外可用</div>
            <div className="mt-1 text-2xl font-bold tabular-nums text-emerald-500">{mcpStatus?.available_count ?? 0}</div>
          </div>
          <div className="rounded-xl border border-border bg-muted/30 p-3">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"><ShieldOff size={13} />不对外</div>
            <div className="mt-1 text-2xl font-bold tabular-nums text-foreground">{mcpStatus?.excluded_count ?? 0}</div>
          </div>
          <div className="rounded-xl border border-border bg-muted/30 p-3">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"><ListChecks size={13} />工具总数</div>
            <div className="mt-1 text-2xl font-bold tabular-nums text-foreground">{mcpStatus?.total ?? 0}</div>
          </div>
        </div>

        <div className="mb-3 rounded-lg border border-border bg-muted/20 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
          「对外可用」= 已启用 + 状态正常 + 已开启暴露 + 非高危 + 调用者有权限；其余按原因归入「不对外」。数字随调用者身份变化，此处为当前登录账号视角。
        </div>

        {/* 搜索 + 分栏 */}
        <div className="mb-3 flex items-center gap-3">
          <div className="flex-1">
            <input
              className={inputCls}
              value={exposedQ}
              onChange={(e) => setExposedQ(e.target.value)}
              placeholder="搜索工具名 / 分类 / 说明..."
            />
          </div>
          <PillTabs
            items={[
              { key: 'available', label: '对外可用', count: exposedView.av.length },
              { key: 'excluded', label: '不对外', count: exposedView.ex.length },
            ]}
            value={exposedTab}
            onChange={setExposedTab}
          />
        </div>

        <div className="max-h-[46vh] space-y-1.5 overflow-y-auto pr-0.5">
          {exposedTab === 'available' ? (
            exposedView.av.length === 0 ? (
              <div className="py-8 text-center text-sm text-muted-foreground">没有匹配的工具</div>
            ) : (
              exposedView.av.map((t) => (
                <div key={t.name} className="flex items-start gap-2.5 rounded-lg border border-border/60 px-3 py-2 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/5">
                  <span className={`mt-0.5 shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${typeBadgeCls(t.tool_type)}`}>{t.tool_type || 'code'}</span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-xs font-medium text-foreground">{t.name}</span>
                      {t.category && <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">{t.category}</span>}
                    </div>
                    <div className="mt-0.5 truncate text-[11px] text-muted-foreground" title={t.description || ''}>{t.description || '—'}</div>
                  </div>
                </div>
              ))
            )
          ) : exposedView.ex.length === 0 ? (
            <div className="py-8 text-center text-sm text-muted-foreground">没有匹配的工具</div>
          ) : (
            Object.entries(exposedView.groups).map(([reason, items]) => (
              <div key={reason} className="mb-3 last:mb-0">
                <div className="mb-1.5 sticky top-0 z-10 flex items-center gap-2 bg-card py-1">
                  <span className="text-xs font-medium text-foreground">{(exposedView.labels[reason] || reason).split('（')[0]}</span>
                  <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] tabular-nums text-muted-foreground">{items.length}</span>
                  <span className="truncate text-[10px] text-muted-foreground">{(exposedView.labels[reason] || '').includes('（') ? (exposedView.labels[reason]).slice(exposedView.labels[reason].indexOf('（')) : ''}</span>
                </div>
                <div className="space-y-1.5">
                  {items.map((t) => (
                    <div key={t.name} className="flex items-start gap-2.5 rounded-lg border border-border/60 px-3 py-2 transition-colors hover:border-amber-500/40 hover:bg-amber-500/5">
                      <span className={`mt-0.5 shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${typeBadgeCls(t.tool_type)}`}>{t.tool_type || 'code'}</span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-xs font-medium text-foreground">{t.name}</span>
                          {t.category && <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">{t.category}</span>}
                        </div>
                        <div className="mt-0.5 truncate text-[11px] text-muted-foreground" title={t.description || ''}>{t.description || '—'}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))
          )}
        </div>
      </Modal>

      {/* 模板选择弹窗 */}
      <Modal
        open={tplOpen}
        title="从模板新建工具"
        onClose={() => setTplOpen(false)}
        maxWidth="max-w-2xl"
        footer={
          <button
            type="button"
            onClick={() => setTplOpen(false)}
            className="btn-secondary"
          >
            取消
          </button>
        }
      >
        {tplLoading ? (
          <div className="text-sm text-muted-foreground">加载中...</div>
        ) : templates.length === 0 ? (
          <div className="text-sm text-muted-foreground">暂无模板</div>
        ) : (
          <div className="flex flex-col gap-2">
            {templates.map((tpl, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => pickTemplate(tpl)}
                className="w-full rounded-md border border-border bg-card p-4 text-left transition hover:border-primary hover:bg-card"
              >
                <div className="text-sm font-medium text-foreground">{tpl.name}</div>
                {tpl.description && (
                  <div className="mt-1 text-xs text-muted-foreground">{tpl.description}</div>
                )}
              </button>
            ))}
          </div>
        )}
      </Modal>

      {/* 使用教程 */}
      <TutorialDrawer
        open={tutorialOpen}
        onClose={() => setTutorialOpen(false)}
        title="工具管理使用教程"
        subtitle="了解如何创建、配置和测试工具"
        sections={TOOL_TUTORIAL}
      />

      {/* 资源共享设置弹窗 */}
      <ShareDialog
        open={shareOpen}
        onClose={() => setShareOpen(false)}
        resourceType="tool"
        resourceId={shareResource?.id}
        resourceName={shareResource?.name}
        ownerUserId={shareResource?.created_by}
      />

      {/* 批量授权弹窗：把选中的多个工具一次性授权给某位用户 */}
      <BatchShareDialog
        open={batchShareOpen}
        onClose={() => setBatchShareOpen(false)}
        resourceType="tool"
        resources={selectedKeys
          .map((id) => rows.find((r) => r.id === id))
          .filter(Boolean)
          .map((r) => ({ id: r.id, name: r.name }))}
        onDone={() => clear()}
      />
    </div>
  )
}

export default ToolList
