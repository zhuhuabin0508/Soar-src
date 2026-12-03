// 告警详情抽屉：60% 宽，Tab 分组展示标准模型全部字段
// - 基础信息：名称/描述/处置建议/等级/置信度/阶段/ATT&CK/标签/威胁定性/策略名/设备类型
// - 源目的信息：IP/端口/区域/国家省市（含多值数组）
// - 资产与主体：主机 IP/资产 ID/分组/主体/账号（容器字段仅 relate_asset_type=1 显示）
// - 举证信息：proof_description / base_content 代码块（可复制）
// - 扩展字段：extensions JSON 格式化（按策略不同内容不同）
// - 原始数据：raw_data 格式化高亮（可复制/下载）
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { createPortal } from 'react-dom'
import { X, Copy, Download, Info, ArrowRight, Server, Braces, FileCode, ShieldCheck, GitBranch, Bot, RefreshCw, Wrench, ShieldAlert, Eye } from 'lucide-react'
import { toast } from '../store/toastStore'
import { alertApi } from '../api/alert'
import { inputBaseCls } from '../components/property/FormControls'
import {CompactSelect, AutoGrowTextarea, Badge, Button, PillTabs } from '../components/ui'
import { hasPermission, guardNavPermission } from '../utils/permissions'
import usersApi from '../api/users'
import useLockBackgroundScroll from '../hooks/useLockBackgroundScroll'

// Tab 定义（字段类信息合并到「告警字段」，减少切换）
const TABS = [
  { key: 'fields', label: '告警字段', icon: Info },
  { key: 'chain', label: '进程链', icon: GitBranch },
  { key: 'analysis', label: 'Agent 分析', icon: Bot },
  { key: 'handle', label: '处置记录', icon: ShieldCheck },
]

// 状态机流转规则
const TRANSITIONS = {
  0: [0, 10, 70, 20, 30, 40, 50, 60, 80],
  10: [10, 70, 0, 20, 30, 40, 50, 60, 80],
  70: [70, 0, 10, 20, 30, 40, 50, 60, 80],
  20: [20, 70],
  30: [30, 70, 0], 40: [40, 70, 0], 50: [50, 70, 0], 60: [60, 70, 0], 80: [80, 70, 0],
}
const DEAL_STATUS_OPTS = [
  { v: 0, label: '未处置' }, { v: 10, label: '生成事件' }, { v: 20, label: '已关闭' },
  { v: 30, label: '已加白' }, { v: 40, label: '已驳回' }, { v: 50, label: '已忽略' },
  { v: 60, label: '已遏制' }, { v: 70, label: '处置中' }, { v: 80, label: '误报' },
]
const STATUS_LABELS = Object.fromEntries(DEAL_STATUS_OPTS.map((o) => [o.v, o.label]))
const ACTION_LABELS = {
  status_change: '状态变更', assign: '指派', comment: '备注',
  reopen: '重新打开', close: '关闭',
}

const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 19) : '--')

// 数组 IP（["1.2.3.4","5.6.7.8"]）→ 逗号串；非数组原样返回
function fmtIpList(v) {
  if (Array.isArray(v)) return v.join(', ')
  if (typeof v === 'string' && v.startsWith('[')) {
    try { return JSON.parse(v).join(', ') } catch { return v }
  }
  return v || '--'
}

// 宽松 JSON 解析：对象原样返回，字符串尝试解析，失败返回 null
function parseMaybeJson(value) {
  if (value == null) return null
  if (typeof value === 'object') return value
  if (typeof value !== 'string') return null
  try { return JSON.parse(value) } catch { return null }
}

// ===== Agent 分析结果展示元数据 =====
const AGENT_ACTION_META = {
  block_ip: { label: '建议封禁', variant: 'danger', icon: ShieldAlert },
  need_human_approval: { label: '需人工确认', variant: 'warning', icon: Info },
  monitor: { label: '持续监控', variant: 'info', icon: Eye },
  ignore: { label: '忽略', variant: 'success', icon: ShieldCheck },
  already_banned: { label: '已封禁', variant: 'neutral', icon: ShieldCheck },
}
const AGENT_RISK_VARIANT = { 严重: 'danger', 高危: 'danger', 中危: 'warning', 低危: 'info', 低: 'info', 信息: 'neutral' }
const AGENT_TRIGGER_LABEL = {
  ban_workflow: '封禁工作流',
  ticket_analyst: '工单研判',
  manual: '手动',
  test: '测试',
  api: 'API',
}
const AGENT_TOOL_META = {
  query_banned_ip: { label: '封禁状态', icon: ShieldCheck },
  check_whitelist: { label: '白名单', icon: ShieldCheck },
  get_threat_互联网: { label: '威胁情报', icon: ShieldAlert },
  'get_threat_intel': { label: '威胁情报', icon: ShieldAlert },
  search_assets: { label: '资产匹配', icon: Server },
  calculate_ban_duration: { label: '封禁时长', icon: Eye },
}

function parseAgentConclusion(raw) {
  const parsed = parseMaybeJson(raw)
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed
  return null
}

function splitAgentReason(reason) {
  const text = String(reason || '')
  const match = text.match(/^【([^】]+)】([\s\S]*)$/)
  return match ? { prefix: `【${match[1]}】`, text: match[2].trim() } : { prefix: '', text }
}

function prettyJson(value) {
  if (value == null) return ''
  if (typeof value === 'string') {
    const parsed = parseMaybeJson(value)
    return parsed == null ? value : JSON.stringify(parsed, null, 2)
  }
  try { return JSON.stringify(value, null, 2) } catch { return String(value) }
}

// 攻击路径结论配色（复用 Badge 语义色）
const AGENT_VERDICT_TONE = {
  danger: 'border-destructive/40 bg-destructive/10 text-destructive',
  warning: 'border-warning/40 bg-warning/10 text-warning',
  info: 'border-info/40 bg-info/10 text-info',
  success: 'border-success/40 bg-success/10 text-success',
  neutral: 'border-border bg-muted text-muted-foreground',
}

// IP 字段（JSON 数组字符串/单值）→ 数组
function toIpList(value) {
  if (Array.isArray(value)) return value.filter(Boolean).map(String)
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try {
      const parsed = JSON.parse(value)
      if (Array.isArray(parsed)) return parsed.filter(Boolean).map(String)
    } catch { /* 非法 JSON 按单值处理 */ }
  }
  return value ? [String(value)] : []
}

// 内外网标识：显式标签优先，否则按私网网段判断
function ipScope(ip, tag) {
  if (tag) return tag
  const text = String(ip || '').trim()
  if (!text) return ''
  if (/^(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(text)) return '内网IP'
  return '外网IP'
}

// 攻击路径节点：智能体输出优先，告警字段兜底
function buildAttackNode(raw, fallback) {
  const node = raw && typeof raw === 'object' ? raw : {}
  return {
    ip: String(node.ip || fallback.ip || '').trim(),
    port: String(node.port || fallback.port || '').trim(),
    scope: String(node.scope || fallback.scope || '').trim(),
    asset: String(node.asset || fallback.asset || '').trim(),
  }
}

// ===== 研判关系图谱（紧凑版） =====
const ASSET_CRITICALITY_LABEL = { critical: '严重', high: '高', medium: '中', low: '低' }

// 从工具证据中取 JSON 结果（summary 为 JSON 字符串）
function evidenceJson(evidence, toolNames) {
  const ev = (evidence || []).find((item) => toolNames.includes(item.tool_name))
  return ev ? parseMaybeJson(ev.summary) : null
}

// 资产查询结果：按 IP信息 → 主机资产 → 出口地址 顺序取第一条
function pickAssetInfo(assetJson) {
  if (!assetJson || typeof assetJson !== 'object') return null
  for (const key of ['IP信息', '主机资产', '出口地址']) {
    const list = assetJson[key]
    if (Array.isArray(list) && list.length > 0) return list[0]
  }
  return null
}

// 图谱节点：标题 + 图标 + 键值行
function GraphNode({ icon: Icon, title, rows }) {
  return (
    <div className="min-w-0 rounded-md border border-border bg-muted/30 px-2.5 py-1.5">
      <div className="flex items-center gap-1.5">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10">
          <Icon className="h-3 w-3 text-primary" />
        </span>
        <span className="truncate text-[11px] font-medium text-foreground">{title}</span>
      </div>
      <div className="mt-1 space-y-0.5">
        {rows.map((row) => (
          <div key={row.label} className="flex items-baseline gap-1.5 text-[10px]">
            <span className="w-10 shrink-0 text-muted-foreground">{row.label}</span>
            <span className="min-w-0 truncate text-foreground" title={String(row.value || '')}>{row.value || '未知'}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

// 图谱连接线：两分支 → 竖向主干 → 中心 Agent
function GraphConnector({ side }) {
  const left = side === 'left'
  return (
    <div className="relative w-5 shrink-0">
      <span className={`absolute top-[25%] h-px w-1/2 bg-border ${left ? 'left-0' : 'right-0'}`} />
      <span className={`absolute top-[75%] h-px w-1/2 bg-border ${left ? 'left-0' : 'right-0'}`} />
      <span className={`absolute bottom-[25%] top-[25%] w-px bg-border ${left ? 'left-1/2' : 'right-1/2'}`} />
      <span className={`absolute top-1/2 h-px w-1/2 bg-border ${left ? 'left-1/2' : 'right-1/2'}`} />
    </div>
  )
}

// 键值行
function KV({ label, value, mono, full }) {
  const display = value === undefined || value === null || value === '' ? '--' : value
  return (
    <div className={full ? 'col-span-2' : ''}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`mt-0.5 truncate text-sm text-foreground ${mono ? 'font-mono text-xs' : ''}`} title={String(display)}>{display}</div>
    </div>
  )
}

// ===== 告警字段：多列分组密排（参考安全平台字段页） =====
// 字段行：左侧固定标签 + 右侧值
function FieldRow({ label, value, mono, truncate, children }) {
  const display = children !== undefined && children !== null
    ? children
    : (value === undefined || value === null || value === '' ? '--' : value)
  return (
    <div className="flex gap-3 text-xs leading-5">
      <div className="w-[104px] shrink-0 text-muted-foreground">{label}</div>
      <div
        className={`min-w-0 flex-1 text-foreground ${mono ? 'font-mono text-[11px]' : ''} ${truncate ? 'truncate' : 'break-words'}`}
        title={truncate ? String(display) : undefined}
      >
        {display}
      </div>
    </div>
  )
}

// 字段分组：标题 + 行列表
function FieldGroup({ title, children }) {
  return (
    <section className="break-inside-avoid">
      <h3 className="mb-2 text-sm font-semibold text-foreground">{title}</h3>
      <div className="space-y-1.5">{children}</div>
    </section>
  )
}

// IP 列表：芯片展示，超出折叠为 +N
function IpChips({ value, max = 3 }) {
  const ips = toIpList(value)
  if (ips.length === 0) return '--'
  return (
    <span className="flex flex-wrap items-center gap-1">
      {ips.slice(0, max).map((ip, index) => (
        <span key={`${ip}-${index}`} className="inline-flex items-center gap-1 rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">
          <Server className="h-2.5 w-2.5 text-muted-foreground" />{ip}
        </span>
      ))}
      {ips.length > max && (
        <span className="text-[11px] text-muted-foreground" title={ips.slice(max).join(', ')}>+{ips.length - max}</span>
      )}
    </span>
  )
}

// JSON 代码块（复制按钮）
function CodeBlock({ text, max = 520 }) {
  const copy = () => {
    navigator.clipboard.writeText(text).then(() => toast.success('已复制到剪贴板')).catch(() => toast.error('复制失败'))
  }
  return (
    <div className="group relative rounded-lg border border-border bg-muted">
      <button
        className="absolute right-2 top-2 z-base flex items-center gap-1 rounded-md border border-border bg-background px-2 py-1 text-xs text-muted-foreground opacity-0 transition hover:text-primary group-hover:opacity-100"
        onClick={copy}
      >
        <Copy className="h-3 w-3" /> 复制
      </button>
      <pre className="max-h-[520px] overflow-auto p-3 font-mono text-xs leading-relaxed text-foreground">{text}</pre>
    </div>
  )
}

export default function AlertDetailDrawer({ open, alertId, onClose, onHandled }) {
  const navigate = useNavigate()
  const [detail, setDetail] = useState(null)
  const [loading, setLoading] = useState(false)
  const [tab, setTab] = useState('fields')
  const [handleLogs, setHandleLogs] = useState([])
  const [analysis, setAnalysis] = useState(null)
  const [analysisLoading, setAnalysisLoading] = useState(false)
  const [users, setUsers] = useState([])
  const [handleForm, setHandleForm] = useState({ to_status: 70, assignee_id: '', comment: '' })
  const [submitting, setSubmitting] = useState(false)
  const canHandle = hasPermission('alert', 'handle')

  useEffect(() => {
    if (!open || !alertId) return
    setLoading(true)
    setDetail(null)
    setTab('fields')
    alertApi.detail(alertId)
      .then(setDetail)
      .catch((e) => toast.error(e.message || '详情加载失败'))
      .finally(() => setLoading(false))
    if (canHandle) {
      alertApi.handleLogs(alertId).then(setHandleLogs).catch(() => {})
      usersApi.list().then((items) => setUsers((items || []).filter((u) => u.is_active !== false))).catch(() => {})
    }
  }, [open, alertId])

  // 当切换到处置 Tab 时刷新日志
  useEffect(() => {
    if (tab === 'handle' && alertId && canHandle) {
      alertApi.handleLogs(alertId).then(setHandleLogs).catch(() => {})
    }
  }, [tab, alertId])

  // Agent 分析：切到该 Tab 时加载 run → 证据时间线；支持手动刷新
  const loadAnalysis = () => {
    if (!alertId) return
    setAnalysisLoading(true)
    setAnalysis(null)
    alertApi.analysisTimeline(alertId)
      .then(setAnalysis)
      .catch((e) => toast.error(e.message || 'Agent 分析加载失败'))
      .finally(() => setAnalysisLoading(false))
  }

  useEffect(() => {
    if (tab === 'analysis' && alertId) loadAnalysis()
  }, [tab, alertId])

  // 根据当前状态计算可选目标状态
  const currentStatus = detail?.deal_status ?? 0
  const allowedTargets = TRANSITIONS[currentStatus] || []

  // Agent 分析汇总
  const analysisRuns = analysis?.runs || []
  const analysisEvidenceCount = analysisRuns.reduce((n, r) => n + (r.evidence || []).length, 0)
  const analysisTokenTotal = analysisRuns.reduce((n, r) => n + (Number(r.token_cost) || 0), 0)

  // 锚点跳转（内容位于抽屉滚动容器内）
  const scrollToAgentSection = (id) => {
    const el = document.getElementById(id)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const submitHandle = () => {
    setSubmitting(true)
    alertApi.handle(alertId, {
      to_status: handleForm.to_status,
      assignee_id: handleForm.assignee_id ? Number(handleForm.assignee_id) : null,
      comment: handleForm.comment,
    }).then(() => {
      toast.success('处置操作成功')
      setHandleForm({ to_status: 70, assignee_id: '', comment: '' })
      // 刷新详情+日志
      alertApi.detail(alertId).then(setDetail).catch(() => {})
      alertApi.handleLogs(alertId).then(setHandleLogs).catch(() => {})
      onHandled?.()
    }).catch((e) => toast.error(e.message || '处置失败'))
    .finally(() => setSubmitting(false))
  }

  // ESC 关闭
  useEffect(() => {
    if (!open) return
    const handler = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  }, [open, onClose])

  useLockBackgroundScroll(open)

  if (!open) return null

  const isContainer = detail?.relate_asset_type === 1
  const rawJson = detail?.raw_data ? JSON.stringify(detail.raw_data, null, 2) : ''
  const extJson = detail?.extensions ? JSON.stringify(detail.extensions, null, 2) : ''
  const attckList = Array.isArray(detail?.attck_technique) ? detail.attck_technique : []
  const riskTags = Array.isArray(detail?.risk_tag) ? detail.risk_tag : []

  // XDR 进程链/子告警：优先取独立字段（若策略已映射），否则从原始数据/扩展字段回退
  const rawObject = parseMaybeJson(detail?.raw_data)
  const processChain = (
    parseMaybeJson(detail?.process_chain)
    || parseMaybeJson(detail?.extensions?.processChain)
    || rawObject?.data?.processChain
    || null
  )
  const chainDetails = Array.isArray(processChain?.alertDetails) ? processChain.alertDetails : []
  const chainEdges = Array.isArray(processChain?.chainInfo?.edges) ? processChain.chainInfo.edges : []
  const xdrLogIds = Array.isArray(rawObject?.data?.logIds) ? rawObject.data.logIds : []
  const chainProofs = chainDetails.flatMap((d) => (
    (Array.isArray(d.proofHighlight) ? d.proofHighlight : []).map((p) => ({ ...p, alertName: d.alertName }))
  ))
  const chainRules = chainDetails.flatMap((d) => (
    (Array.isArray(d.rules) ? d.rules : []).map((r) => ({ ...r, alertName: d.alertName }))
  ))

  const downloadAnalysisPack = () => {
    const token = localStorage.getItem('soar_token')
    fetch(alertApi.analysisExportUrl(alertId), { headers: { Authorization: `Bearer ${token}` } })
      .then(async (r) => {
        if (!r.ok) {
          const d = await r.json().catch(() => ({}))
          throw new Error(d.detail || '导出失败')
        }
        return r.blob()
      })
      .then((blob) => {
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `event-analysis-${alertId}.json`
        a.click()
        URL.revokeObjectURL(url)
        toast.success('分析包已导出')
      })
      .catch((e) => toast.error(e.message || '导出失败'))
  }

  const downloadRaw = () => {
    if (!rawJson) return
    const blob = new Blob([rawJson], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `alert_${detail?.uuid || alertId}.json`
    a.click()
    URL.revokeObjectURL(url)
  }

  return createPortal(
    <div className="fixed inset-0 z-[110] flex justify-end">
      <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" onClick={onClose} />
      <div className="relative flex h-full w-3/5 min-w-[720px] flex-col border-l border-border bg-card shadow-2xl animate-[adSlideIn_0.2s_ease-out]">
        <style>{`@keyframes adSlideIn { from { transform: translateX(100%); } to { transform: translateX(0); } }`}</style>

        {/* 标题栏 */}
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-border px-6 py-4">
          <div className="min-w-0">
            <h2 className="truncate text-base font-semibold text-foreground" title={detail?.alert_name}>
              {detail?.alert_name || (loading ? '加载中…' : '--')}
            </h2>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="font-mono">{detail?.uuid || '--'}</span>
              <span>· v{detail?.event_version || 1}</span>
              {detail?.device_type && <span>· {detail.device_type}</span>}
              {detail?.occur_timestamp && <span>· {fmtTime(detail.occur_timestamp)}</span>}
            </div>
          </div>
          <button className="rounded-md p-1.5 text-muted-foreground transition hover:bg-accent hover:text-foreground" onClick={onClose}>
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Tab 栏 */}
        <div className="shrink-0 px-4 py-3">
          <PillTabs items={TABS} value={tab} onChange={setTab} />
        </div>

        {/* 内容区 */}
        <div data-allow-scroll className="flex-1 overflow-y-auto overscroll-contain p-6">
          {loading ? (
            <div className="py-16 text-center text-sm text-muted-foreground">加载中…</div>
          ) : !detail ? (
            <div className="py-16 text-center text-sm text-muted-foreground">未找到告警数据</div>
          ) : (
            <>
              {tab === 'fields' && (
                <div className="space-y-6">
                  <div className="grid items-start gap-x-10 gap-y-6 lg:grid-cols-2">
                    {/* 左列：常规 / 分类 / 处置状态 */}
                    <div className="space-y-6">
                      <FieldGroup title="常规">
                        <FieldRow label="告警名称" value={detail.alert_name} />
                        <FieldRow label="最早发生时间" value={fmtTime(detail.first_timestamp)} mono />
                        <FieldRow label="最近发生时间" value={fmtTime(detail.last_timestamp)} mono />
                        <FieldRow label="上报时间" value={fmtTime(detail.upload_time || detail.upload_timestamp)} mono />
                        <FieldRow label="告警 ID" value={detail.uuid} mono truncate />
                        <FieldRow label="XDR 告警 ID" value={detail.xdr_alert_id} mono truncate />
                        <FieldRow label="告警等级" value={detail.risk_level_name || '未知'} />
                        <FieldRow label="严重度" value={detail.severity >= 0 ? `${detail.severity} / 100` : '--'} mono />
                        <FieldRow label="置信度" value={detail.confidence >= 0 ? `${detail.confidence}%` : '--'} mono />
                        <FieldRow label="解析状态" value={detail.parse_status} />
                        <FieldRow label="事件版本" value={`v${detail.event_version || 1}`} mono />
                        <FieldRow label="事件模型" value={detail.event_schema_version || '1.0'} mono />
                        <FieldRow label="设备类型">
                          {detail.device_type ? (
                            detail.device_type
                          ) : (
                            <span className="flex items-center gap-1.5">
                              <span className="text-muted-foreground">未识别</span>
                              <button
                                type="button"
                                className="text-xs text-primary transition hover:underline"
                                title="打开设备接入指引，完成设备接入与解析模板配置"
                                onClick={() => navigate('/device-onboard')}
                              >
                                去配置
                              </button>
                            </span>
                          )}
                        </FieldRow>
                        <FieldRow label="租户 / 客户" value={[detail.tenant, detail.customer].filter(Boolean).join(' / ')} />
                      </FieldGroup>

                      <FieldGroup title="告警分类">
                        <FieldRow label="一级分类" value={detail.threat_class} />
                        <FieldRow label="二级分类" value={detail.threat_type} />
                        <FieldRow label="三级分类" value={detail.threat_sub_type} />
                        <FieldRow label="攻击阶段" value={detail.stage_name} />
                        <FieldRow label="攻击状态" value={detail.attack_state_name} />
                        <FieldRow label="主体类型" value={detail.actor_kind} />
                        <FieldRow label="主体" value={detail.actor_name} />
                        <FieldRow label="动作" value={detail.action} />
                        <FieldRow label="资源" value={detail.resource_name} />
                        <FieldRow label="资源类型" value={detail.resource_type} />
                        <FieldRow label="结果" value={detail.outcome} />
                        <FieldRow label="ATT&CK 技术">
                          {attckList.length === 0 ? '--' : (
                            <span className="flex flex-wrap gap-1">
                              {attckList.map((t, i) => (
                                <span key={i} className="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10px] text-foreground">
                                  {typeof t === 'string' ? t : JSON.stringify(t)}
                                </span>
                              ))}
                            </span>
                          )}
                        </FieldRow>
                        <FieldRow label="风险标签">
                          {riskTags.length === 0 ? '--' : (
                            <span className="flex flex-wrap gap-1">
                              {riskTags.map((t, i) => (
                                <span key={i} className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] text-primary">{t}</span>
                              ))}
                            </span>
                          )}
                        </FieldRow>
                      </FieldGroup>

                      <FieldGroup title="处置状态">
                        <FieldRow label="处置状态" value={detail.deal_status_name} />
                        <FieldRow label="处理人" value={detail.assignee_name || '未指派'} />
                        <FieldRow label="最近处置时间" value={fmtTime(detail.handled_at)} mono />
                      </FieldGroup>
                    </div>

                    {/* 右列：源目的 / 资产与主体 */}
                    <div className="space-y-6">
                      <FieldGroup title="源目的信息">
                        {fmtIpList(detail.src_ip) === '--' && fmtIpList(detail.dst_ip) === '--' && (
                          <div className="mb-1 flex items-start gap-2 rounded-md border border-border bg-muted px-2.5 py-1.5 text-[11px] text-muted-foreground">
                            <Info className="mt-0.5 h-3 w-3 shrink-0" />
                            <span>
                              该告警由终端/主机侧引擎产生，XDR 原始数据未提供源 IP / 目的 IP。
                              {fmtIpList(detail.host_ip) !== '--' && ` 源主机 IP：${fmtIpList(detail.host_ip)}。`}
                            </span>
                          </div>
                        )}
                        <FieldRow label="源 IP"><IpChips value={detail.src_ip} /></FieldRow>
                        <FieldRow label="源端口" value={fmtIpList(detail.src_port)} mono truncate />
                        <FieldRow label="源 IP 标签" value={detail.src_ip_tag_name} />
                        <FieldRow label="源区域" value={[detail.src_region_name, detail.src_region_id].filter(Boolean).join(' / ')} truncate />
                        <FieldRow label="源国家省市" value={[detail.src_country, detail.src_province, detail.src_city].filter(Boolean).join(' / ')} />
                        <FieldRow label="目的 IP"><IpChips value={detail.dst_ip} /></FieldRow>
                        <FieldRow label="目的端口" value={fmtIpList(detail.dst_port)} mono truncate />
                        <FieldRow label="目的区域" value={[detail.dst_region_name, detail.dst_region_id].filter(Boolean).join(' / ')} truncate />
                        <FieldRow label="主机 IP"><IpChips value={detail.host_ip} max={2} /></FieldRow>
                        <FieldRow label="访问方向" value={detail.direction_name} />
                        <FieldRow label="协议" value={detail.protocol} mono />
                        <FieldRow label="XFF 客户端 IP" value={fmtIpList(detail.xff_client_ip)} mono truncate />
                      </FieldGroup>

                      <FieldGroup title="资产与主体">
                        <FieldRow label="资产类型" value={detail.relate_asset_type_name || (isContainer ? '容器' : '主机')} />
                        <FieldRow label="关联资产">
                          {detail.relate_asset_id ? (
                            <button
                              className="max-w-full truncate text-left text-primary underline-offset-2 hover:underline"
                              title={`点击查看资产：${detail.relate_asset_ip || detail.relate_asset_name}`}
                              onClick={() => { if (!guardNavPermission('asset_list', 'view', '资产清单')) return; navigate(`/assets/list?keyword=${encodeURIComponent(detail.relate_asset_ip || detail.relate_asset_name || '')}`) }}
                            >
                              {detail.relate_asset_name || `资产 #${detail.relate_asset_id}`}
                              {detail.relate_asset_ip && <span className="ml-1 font-mono text-[11px] text-muted-foreground">({detail.relate_asset_ip})</span>}
                            </button>
                          ) : '--'}
                        </FieldRow>
                        <FieldRow label="资产 ID" value={detail.asset_id} mono />
                        <FieldRow label="区域 ID" value={detail.region_id} mono />
                        <FieldRow label="分组 ID" value={detail.group_id} mono />
                        <FieldRow label="主体类型" value={detail.subject_type} />
                        <FieldRow label="用户名" value={detail.user_name} />
                        <FieldRow label="账号" value={[detail.account_name, detail.account_id].filter(Boolean).join(' / ')} />
                        <FieldRow label="Agent ID" value={detail.agent_id} mono />
                        {isContainer && (
                          <>
                            <FieldRow label="容器名称" value={detail.extensions?.container_name || detail.extensions?.containerName} />
                            <FieldRow label="镜像" value={detail.extensions?.image_name || detail.extensions?.imageName} truncate />
                            <FieldRow label="Pod" value={detail.extensions?.pod_name || detail.extensions?.podName} />
                            <FieldRow label="命名空间" value={detail.extensions?.namespace} />
                          </>
                        )}
                      </FieldGroup>
                    </div>
                  </div>

                  {/* 描述与建议 */}
                  <div className="grid gap-5 lg:grid-cols-2">
                    <section>
                      <h3 className="mb-2 text-sm font-semibold text-foreground">告警描述</h3>
                      <p className="whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">{detail.description || '--'}</p>
                    </section>
                    <section>
                      <h3 className="mb-2 text-sm font-semibold text-foreground">处置建议</h3>
                      <p className="whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">{detail.recommendation || '--'}</p>
                    </section>
                  </div>

                  {/* 举证信息 */}
                  <section>
                    <h3 className="mb-2 text-sm font-semibold text-foreground">举证信息</h3>
                    <div className="space-y-3">
                      <FieldRow label="举证类型" value={fmtIpList(detail.proof_type)} />
                      {detail.proof_description && (
                        <div>
                          <div className="mb-1 text-xs text-muted-foreground">举证描述</div>
                          <CodeBlock text={detail.proof_description} max={320} />
                        </div>
                      )}
                      {detail.base_content && (
                        <div>
                          <div className="mb-1 text-xs text-muted-foreground">基础内容</div>
                          <CodeBlock text={detail.base_content} max={320} />
                        </div>
                      )}
                      {!detail.proof_description && !detail.base_content && chainProofs.length > 0 && (
                        <div className="space-y-3 rounded-lg border border-border p-3">
                          <div className="text-xs font-medium text-muted-foreground">
                            来自进程链子告警的举证（{chainProofs.length} 条）
                          </div>
                          {chainProofs.map((p, i) => (
                            <div key={i} className="space-y-1.5">
                              <div className="text-xs text-foreground">
                                <span className="text-muted-foreground">{p.alertName || '子告警'}：</span>
                                {p.proofDescription || '--'}
                              </div>
                              {p.baseContent && <CodeBlock text={String(p.baseContent)} max={260} />}
                            </div>
                          ))}
                        </div>
                      )}
                      {!detail.proof_description && !detail.base_content && chainProofs.length === 0 && chainRules.length > 0 && (
                        <div className="rounded-lg border border-border p-3">
                          <div className="mb-1 text-xs font-medium text-muted-foreground">来自进程链的规则说明</div>
                          {chainRules.slice(0, 10).map((r, i) => (
                            <div key={i} className="mt-1 text-xs text-foreground">
                              <span className="text-muted-foreground">{r.alertName || '子告警'}：</span>
                              {r.description || r.name || r.id || '--'}
                            </div>
                          ))}
                        </div>
                      )}
                      {!detail.proof_description && !detail.base_content && chainProofs.length === 0 && chainRules.length === 0 && (
                        <div className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-muted-foreground">
                          暂无举证信息
                        </div>
                      )}
                    </div>
                  </section>

                  {/* 扩展字段 / 原始数据（折叠，不再单独占 Tab） */}
                  <details className="rounded-lg border border-border bg-card">
                    <summary className="flex cursor-pointer items-center gap-1.5 px-3 py-2 text-xs font-medium text-foreground">
                      <Braces className="h-3.5 w-3.5 text-muted-foreground" />扩展字段
                    </summary>
                    <div className="border-t border-border p-2">
                      {extJson && extJson !== '{}'
                        ? <CodeBlock text={extJson} max={360} />
                        : <div className="py-3 text-center text-xs text-muted-foreground">该告警无扩展字段</div>}
                    </div>
                  </details>

                  <details className="rounded-lg border border-border bg-card">
                    <summary className="flex cursor-pointer items-center gap-1.5 px-3 py-2 text-xs font-medium text-foreground">
                      <FileCode className="h-3.5 w-3.5 text-muted-foreground" />原始数据
                      <span className="text-[11px] font-normal text-muted-foreground">设备推送的原始日志全文</span>
                    </summary>
                    <div className="border-t border-border p-2">
                      {rawJson ? (
                        <>
                          <div className="mb-2 flex justify-end">
                            <button className="flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground transition hover:text-primary" onClick={downloadRaw}>
                              <Download className="h-3 w-3" /> 下载 JSON
                            </button>
                          </div>
                          <CodeBlock text={rawJson} max={480} />
                        </>
                      ) : (
                        <div className="py-3 text-center text-xs text-muted-foreground">原始数据为空</div>
                      )}
                    </div>
                  </details>
                </div>
              )}

              {tab === 'chain' && (
                <div className="space-y-4">
                  {!processChain ? (
                    <div className="flex flex-col items-center justify-center gap-2 py-16 text-muted-foreground">
                      <GitBranch className="h-10 w-10 opacity-40" />
                      <span className="text-sm">该告警无进程链数据</span>
                    </div>
                  ) : (
                    <>
                      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                        <div className="rounded-lg border border-border bg-muted p-3">
                          <div className="text-xs text-muted-foreground">子告警数</div>
                          <div className="mt-1 text-lg font-semibold tabular-nums text-foreground">{chainDetails.length}</div>
                        </div>
                        <div className="rounded-lg border border-border bg-muted p-3">
                          <div className="text-xs text-muted-foreground">链路节点边</div>
                          <div className="mt-1 text-lg font-semibold tabular-nums text-foreground">{chainEdges.length}</div>
                        </div>
                        <div className="rounded-lg border border-border bg-muted p-3">
                          <div className="text-xs text-muted-foreground">Agent ID</div>
                          <div className="mt-1 truncate font-mono text-xs text-foreground" title={processChain.agentId || ''}>{processChain.agentId || '--'}</div>
                        </div>
                        <div className="rounded-lg border border-border bg-muted p-3">
                          <div className="text-xs text-muted-foreground">日志 ID</div>
                          <div className="mt-1 truncate font-mono text-xs text-foreground" title={xdrLogIds.join(', ')}>{xdrLogIds.length > 0 ? `${xdrLogIds.length} 个` : '--'}</div>
                        </div>
                      </div>

                      {xdrLogIds.length > 0 && (
                        <div>
                          <div className="mb-1.5 text-xs font-medium text-muted-foreground">关联日志 ID</div>
                          <div className="flex flex-wrap gap-1.5">
                            {xdrLogIds.slice(0, 30).map((id, i) => (
                              <span key={i} className="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">{String(id)}</span>
                            ))}
                            {xdrLogIds.length > 30 && <span className="text-xs text-muted-foreground">等 {xdrLogIds.length} 个</span>}
                          </div>
                        </div>
                      )}

                      <div>
                        <div className="mb-2 text-xs font-medium text-muted-foreground">子告警明细</div>
                        {chainDetails.length === 0 ? (
                          <div className="rounded-lg border border-border px-3 py-6 text-center text-xs text-muted-foreground">进程链中无子告警</div>
                        ) : (
                          <div className="overflow-x-auto rounded-lg border border-border">
                            <table className="w-full text-left text-xs">
                              <thead className="bg-muted">
                                <tr>
                                  <th className="px-3 py-2">告警名称</th>
                                  <th className="px-3 py-2">级别</th>
                                  <th className="px-3 py-2">分数</th>
                                  <th className="px-3 py-2">次数</th>
                                  <th className="px-3 py-2">标签</th>
                                  <th className="px-3 py-2">告警 ID</th>
                                  <th className="px-3 py-2">时间</th>
                                </tr>
                              </thead>
                              <tbody>
                                {chainDetails.map((d, i) => (
                                  <tr key={d.alertId || i} className="border-t border-border">
                                    <td className="max-w-[220px] truncate px-3 py-2 text-foreground" title={d.alertName}>{d.alertName || '--'}</td>
                                    <td className="px-3 py-2 tabular-nums">{d.alertLevel ?? '--'}</td>
                                    <td className="px-3 py-2 tabular-nums">{d.alertScore ?? '--'}</td>
                                    <td className="px-3 py-2 tabular-nums">{d.count ?? '--'}</td>
                                    <td className="max-w-[180px] truncate px-3 py-2 text-muted-foreground" title={(d.tags || []).join(', ')}>{(d.tags || []).join(', ') || '--'}</td>
                                    <td className="max-w-[160px] truncate px-3 py-2 font-mono text-muted-foreground" title={d.alertId}>{d.alertId || '--'}</td>
                                    <td className="px-3 py-2 text-muted-foreground">{fmtTime(d.foundTime || d.opTimeAgent)}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </div>

                      {(chainRules.length > 0 || chainProofs.length > 0) && (
                        <div>
                          <div className="mb-2 text-xs font-medium text-muted-foreground">子告警规则与举证</div>
                          <div className="space-y-2">
                            {chainDetails.map((d, idx) => {
                              const rules = Array.isArray(d.rules) ? d.rules : []
                              const proofs = Array.isArray(d.proofHighlight) ? d.proofHighlight : []
                              if (rules.length === 0 && proofs.length === 0) return null
                              return (
                                <details key={d.alertId || idx} className="rounded-lg border border-border">
                                  <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-foreground">
                                    {d.alertName || `子告警 #${idx + 1}`}
                                    <span className="ml-2 text-muted-foreground">规则 {rules.length} · 举证 {proofs.length}</span>
                                  </summary>
                                  <div className="space-y-2 border-t border-border px-3 py-2">
                                    {rules.map((r, ri) => (
                                      <div key={`r-${ri}`} className="text-xs">
                                        <span className="text-muted-foreground">{r.id || r.name || '规则'}：</span>
                                        {r.description || '--'}
                                        {r.mitreid && <span className="ml-2 font-mono text-muted-foreground">{r.mitreid}</span>}
                                      </div>
                                    ))}
                                    {proofs.map((p, pi) => (
                                      <div key={`p-${pi}`} className="space-y-1">
                                        <div className="text-xs text-muted-foreground">{p.proofDescription || `举证 #${pi + 1}`}</div>
                                        {p.baseContent && <CodeBlock text={String(p.baseContent)} max={260} />}
                                      </div>
                                    ))}
                                  </div>
                                </details>
                              )
                            })}
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}

              {tab === 'analysis' && (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                        <Bot className="h-4 w-4 text-primary" /> Agent 研判记录
                      </div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        每次研判的结论、工具证据与 Token 成本（按 run 归集）
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <Button size="sm" variant="secondary" onClick={loadAnalysis} disabled={analysisLoading}>
                        <RefreshCw className={`h-3.5 w-3.5 ${analysisLoading ? 'animate-spin' : ''}`} />刷新
                      </Button>
                      <Button size="sm" variant="secondary" onClick={downloadAnalysisPack}>
                        <Download className="h-3.5 w-3.5" />导出分析包
                      </Button>
                    </div>
                  </div>

                  {!analysisLoading && analysisRuns.length > 0 && (
                    <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                      <div className="rounded-lg border border-border bg-muted px-3 py-2">
                        <div className="text-xs text-muted-foreground">研判次数</div>
                        <div className="mt-0.5 text-lg font-semibold tabular-nums text-foreground">{analysisRuns.length}</div>
                      </div>
                      <div className="rounded-lg border border-border bg-muted px-3 py-2">
                        <div className="text-xs text-muted-foreground">工具证据</div>
                        <div className="mt-0.5 text-lg font-semibold tabular-nums text-foreground">{analysisEvidenceCount}</div>
                      </div>
                      <div className="rounded-lg border border-border bg-muted px-3 py-2">
                        <div className="text-xs text-muted-foreground">Token 成本</div>
                        <div className="mt-0.5 text-lg font-semibold tabular-nums text-foreground">{analysisTokenTotal || '--'}</div>
                      </div>
                      <div className="rounded-lg border border-border bg-muted px-3 py-2">
                        <div className="text-xs text-muted-foreground">最近研判</div>
                        <div className="mt-0.5 truncate text-xs text-foreground" title={analysisRuns[0]?.finished_at || analysisRuns[0]?.started_at || ''}>
                          {analysisRuns[0]?.finished_at || analysisRuns[0]?.started_at || '--'}
                        </div>
                      </div>
                    </div>
                  )}
                  {analysisLoading ? (
                    <div className="py-12 text-center text-sm text-muted-foreground">加载中…</div>
                  ) : !analysis || analysisRuns.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-border px-4 py-12 text-center">
                      <Bot className="mx-auto h-9 w-9 text-muted-foreground/40" />
                      <div className="mt-2 text-sm text-foreground">暂无 Agent 分析记录</div>
                      <div className="mt-1 text-xs text-muted-foreground">
                        告警进入「封禁研判」工作流的 agent_analyze 节点后，将在此展示结构化研判结论与工具证据
                      </div>
                    </div>
                  ) : (
                    analysisRuns.map((run) => {
                      const decision = parseAgentConclusion(run.conclusion)
                      const actionMeta = decision ? AGENT_ACTION_META[decision.action] : null
                      const ActionIcon = actionMeta?.icon
                      const riskVariant = AGENT_RISK_VARIANT[decision?.risk_level] || 'neutral'
                      const reasons = Array.isArray(decision?.reasons) ? decision.reasons : []
                      const banPlan = decision?.ban_plan && typeof decision.ban_plan === 'object' ? decision.ban_plan : null
                      const hasBanPlan = banPlan && (banPlan.target || banPlan.duration || banPlan.scope || banPlan.reason)
                      const evidence = run.evidence || []

                      // 攻击路径：智能体 attack_path 优先，告警字段兜底
                      const alertSrcIps = toIpList(detail?.src_ip)
                      const alertDstIps = toIpList(detail?.dst_ip)
                      const rawPath = decision?.attack_path && typeof decision.attack_path === 'object' ? decision.attack_path : null
                      const srcNode = buildAttackNode(rawPath?.src, {
                        ip: alertSrcIps[0] || '',
                        port: detail?.src_port || '',
                        scope: ipScope(alertSrcIps[0], detail?.src_ip_tag_name),
                        asset: detail?.src_region_name || '',
                      })
                      const dstNode = buildAttackNode(rawPath?.dst, {
                        ip: alertDstIps[0] || '',
                        port: detail?.dst_port || '',
                        scope: ipScope(alertDstIps[0]),
                        asset: detail?.relate_asset_name || detail?.dst_region_name || '',
                      })
                      const pathVerdict = String(rawPath?.verdict || '').trim() || actionMeta?.label || ''
                      const pathProtocol = String(rawPath?.protocol || detail?.protocol || '').trim()
                      const verdictTone = AGENT_VERDICT_TONE[actionMeta?.variant] || AGENT_VERDICT_TONE.neutral
                      const narrative = String(decision?.summary || '').trim()

                      // 关系图谱数据：资产/情报/封禁来自工具证据，缺失时回退到告警与结论
                      const evBannedJson = evidenceJson(evidence, ['query_banned_ip'])
                      const evWhitelistJson = evidenceJson(evidence, ['check_whitelist'])
                      const evAssetJson = evidenceJson(evidence, ['search_assets'])
                      const evThreatJson = evidenceJson(evidence, ['get_threat_互联网', 'get_threat_intel'])
                      const assetInfo = pickAssetInfo(evAssetJson)
                      const threatTags = Array.isArray(evThreatJson?.data?.tags) ? evThreatJson.data.tags : []
                      const threatTagText = threatTags
                        .map((tag) => (typeof tag === 'string' ? tag : tag?.name || tag?.tag || ''))
                        .filter(Boolean)
                        .join(' / ')
                      const portPair = srcNode.port && dstNode.port ? `${srcNode.port}→${dstNode.port}` : (dstNode.port || srcNode.port || '')
                      const graphAlertRows = [
                        { label: '攻击方向', value: detail?.direction_name || '未知' },
                        { label: '协议端口', value: [pathProtocol, portPair].filter(Boolean).join(' ') || '未知' },
                        { label: '研判结论', value: pathVerdict || '未知' },
                      ]
                      const graphAssetRows = [
                        { label: 'IP', value: dstNode.ip || assetInfo?.ip || '' },
                        { label: '资产名称', value: assetInfo?.name || detail?.relate_asset_name || '' },
                        { label: '重要程度', value: ASSET_CRITICALITY_LABEL[assetInfo?.criticality] || assetInfo?.criticality || '' },
                        { label: '所属部门', value: assetInfo?.department || '' },
                      ]
                      const graphThreatRows = [
                        { label: '判定', value: threatTagText || (evThreatJson ? '无情报记录' : '未采集') },
                        { label: '归属', value: [evThreatJson?.data?.basic?.country_code, evThreatJson?.data?.basic?.isp].filter(Boolean).join(' ') || '' },
                        {
                          label: '攻击次数',
                          value: evThreatJson?.data?.history_perform?.attack_total != null
                            ? String(evThreatJson.data.history_perform.attack_total)
                            : '',
                        },
                      ]
                      const graphBanRows = [
                        { label: '封禁', value: (evBannedJson?.banned ?? decision?.is_banned) ? '已封禁' : '未封禁' },
                        { label: '白名单', value: evWhitelistJson ? (evWhitelistJson.in_whitelist ? '已命中' : '未命中') : '未采集' },
                        { label: '处置', value: actionMeta?.label || '' },
                      ]
                      const showGraph = Boolean(decision) && Boolean(srcNode.ip || dstNode.ip || assetInfo)

                      const sectionId = (key) => `agent-${run.run_id}-${key}`
                      const sectionNav = decision ? [
                        { key: 'summary', label: '研判总结' },
                        ...(srcNode.ip || dstNode.ip ? [{ key: 'path', label: '攻击路径' }] : []),
                        ...(showGraph ? [{ key: 'graph', label: '关系图谱' }] : []),
                        ...(reasons.length > 0 ? [{ key: 'analysis', label: '研判分析' }] : []),
                        ...(hasBanPlan ? [{ key: 'plan', label: '封禁方案' }] : []),
                        ...(decision.monitoring_advice ? [{ key: 'monitor', label: '监控建议' }] : []),
                        { key: 'evidence', label: '工具证据' },
                      ] : []

                      return (
                        <div key={run.run_id} className="overflow-hidden rounded-lg border border-border">
                          <div className="flex flex-wrap items-center gap-2 border-b border-border bg-muted px-3 py-2">
                            <Badge variant={run.status === 'success' ? 'success' : run.status === 'failed' ? 'danger' : 'info'}>
                              {run.status === 'success' ? '成功' : run.status === 'failed' ? '失败' : '进行中'}
                            </Badge>
                            <span className="text-xs font-medium text-foreground">
                              {AGENT_TRIGGER_LABEL[run.trigger_source] || run.trigger_source || '--'}
                            </span>
                            {run.model_name && <span className="text-xs text-muted-foreground">· {run.model_name}</span>}
                            <span className="font-mono text-[11px] text-muted-foreground" title={run.run_id}>
                              {String(run.run_id).slice(0, 12)}…
                            </span>
                            <span className="ml-auto flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                              <span>{run.started_at || '--'} → {run.finished_at || '进行中'}</span>
                              {run.token_cost != null && <span>· {run.token_cost} tokens</span>}
                            </span>
                          </div>

                          <div className="flex gap-3 px-3 py-3">
                            <div className="min-w-0 flex-1 space-y-3">
                              {run.error && (
                                <div className="rounded-md border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">{run.error}</div>
                              )}

                              {!decision ? (
                                <div>
                                  <div className="mb-1 text-xs text-muted-foreground">研判结论（未按结构化契约返回，展示原始文本）</div>
                                  <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-xs text-foreground">{run.conclusion || '--'}</pre>
                                </div>
                              ) : (
                                <>
                                  {/* 研判总结：叙事化结论 */}
                                  <div id={sectionId('summary')} className="scroll-mt-2 rounded-lg border border-border bg-muted/50 px-3 py-3">
                                    <div className="flex gap-2.5">
                                      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10">
                                        <Bot className="h-4 w-4 text-primary" />
                                      </div>
                                      <div className="min-w-0">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                          {actionMeta ? (
                                            <Badge variant={actionMeta.variant}>
                                              <ActionIcon className="h-3 w-3" />{actionMeta.label}
                                            </Badge>
                                          ) : (
                                            <Badge variant="neutral">{decision.action || '未给出处置动作'}</Badge>
                                          )}
                                          <Badge variant={riskVariant}>风险 {decision.risk_level || '--'}</Badge>
                                          <Badge variant={decision.is_banned ? 'neutral' : 'info'}>
                                            {decision.is_banned ? '当前已封禁' : '当前未封禁'}
                                          </Badge>
                                          <Badge variant={decision.need_confirm ? 'warning' : 'neutral'}>
                                            {decision.need_confirm ? '需人工确认' : '无需人工确认'}
                                          </Badge>
                                        </div>
                                        <p className="mt-2 text-[13px] leading-relaxed text-foreground">
                                          {narrative || (
                                            <>
                                              于 <span className="font-mono text-primary">{fmtTime(detail?.occur_timestamp)}</span>，我收到告警
                                              <span className="mx-0.5 font-medium text-destructive">「{detail?.alert_name || '--'}」</span>
                                              {(srcNode.ip || dstNode.ip) && (
                                                <>，源 <span className="font-mono">{srcNode.ip || '--'}</span> → 目的 <span className="font-mono">{dstNode.ip || '--'}</span></>
                                              )}
                                              。经过研判，<span className="font-medium text-foreground">{actionMeta?.label || '已完成分析'}</span>
                                              {decision.risk_level ? <>，风险等级 <span className="font-medium text-foreground">{decision.risk_level}</span></> : null}。
                                            </>
                                          )}
                                        </p>
                                      </div>
                                    </div>
                                  </div>

                                  {/* 攻击路径 */}
                                  {(srcNode.ip || dstNode.ip) && (
                                    <div id={sectionId('path')} className="scroll-mt-2">
                                      <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                        <span className="h-1.5 w-1.5 rounded-full bg-primary" />攻击路径
                                      </div>
                                      <div className="rounded-lg border border-border bg-card px-3 py-3">
                                        <div className="grid grid-cols-[minmax(0,1fr)_84px_minmax(0,1fr)] items-center gap-2">
                                          <div className="min-w-0 rounded-lg border border-border bg-muted/40 p-2.5">
                                            <div className="flex items-center justify-between gap-2">
                                              <span className="text-[11px] text-muted-foreground">源 IP</span>
                                              {srcNode.scope && <Badge variant="info">{srcNode.scope}</Badge>}
                                            </div>
                                            <div className="mt-1 flex min-w-0 items-center gap-1.5">
                                              <Server className="h-3.5 w-3.5 shrink-0 text-primary" />
                                              <span className="truncate font-mono text-sm font-medium text-foreground" title={srcNode.ip}>{srcNode.ip || '--'}</span>
                                              {alertSrcIps.length > 1 && (
                                                <span className="shrink-0 text-[10px] text-muted-foreground">+{alertSrcIps.length - 1}</span>
                                              )}
                                            </div>
                                            <div className="mt-1.5 space-y-0.5 text-[11px] text-muted-foreground">
                                              <div className="truncate">端口 <span className="font-mono text-foreground">{srcNode.port || '--'}</span></div>
                                              <div className="truncate" title={srcNode.asset}>归属 {srcNode.asset || '未知'}</div>
                                            </div>
                                          </div>

                                          <div className="flex flex-col items-center gap-1">
                                            {pathVerdict && (
                                              <span className={`max-w-full truncate rounded-full border px-2 py-0.5 text-[10px] font-medium ${verdictTone}`} title={pathVerdict}>
                                                {pathVerdict}
                                              </span>
                                            )}
                                            <div className="flex w-full items-center">
                                              <span className="h-px flex-1 bg-border" />
                                              <ArrowRight className="h-3.5 w-3.5 text-muted-foreground" />
                                            </div>
                                            <span className="text-[10px] text-muted-foreground">{pathProtocol || '--'}</span>
                                          </div>

                                          <div className="min-w-0 rounded-lg border border-border bg-muted/40 p-2.5">
                                            <div className="flex items-center justify-between gap-2">
                                              <span className="text-[11px] text-muted-foreground">目的 IP</span>
                                              {dstNode.scope && <Badge variant="info">{dstNode.scope}</Badge>}
                                            </div>
                                            <div className="mt-1 flex min-w-0 items-center gap-1.5">
                                              <Server className="h-3.5 w-3.5 shrink-0 text-primary" />
                                              <span className="truncate font-mono text-sm font-medium text-foreground" title={dstNode.ip}>{dstNode.ip || '--'}</span>
                                              {alertDstIps.length > 1 && (
                                                <span className="shrink-0 text-[10px] text-muted-foreground">+{alertDstIps.length - 1}</span>
                                              )}
                                            </div>
                                            <div className="mt-1.5 space-y-0.5 text-[11px] text-muted-foreground">
                                              <div className="truncate">端口 <span className="font-mono text-foreground">{dstNode.port || '--'}</span></div>
                                              <div className="truncate" title={dstNode.asset}>归属 {dstNode.asset || '未知'}</div>
                                            </div>
                                          </div>
                                        </div>
                                      </div>
                                    </div>
                                  )}

                                  {/* 研判关系图谱（紧凑版） */}
                                  {showGraph && (
                                    <div id={sectionId('graph')} className="scroll-mt-2">
                                      <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                        <span className="h-1.5 w-1.5 rounded-full bg-primary" />研判关系图谱
                                      </div>
                                      <div className="rounded-lg border border-border bg-card px-3 py-3">
                                        <div className="flex items-stretch">
                                          <div className="grid min-w-0 flex-1 grid-rows-2 gap-2">
                                            <GraphNode icon={Info} title="告警信息" rows={graphAlertRows} />
                                            <GraphNode icon={Server} title="目的IP资产" rows={graphAssetRows} />
                                          </div>
                                          <GraphConnector side="left" />
                                          <div className="flex w-[68px] shrink-0 flex-col items-center justify-center gap-1">
                                            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-primary/30 bg-primary/10 ring-4 ring-primary/5">
                                              <Bot className="h-5 w-5 text-primary" />
                                            </div>
                                            <div className="text-[10px] font-medium text-foreground">Agent</div>
                                            {actionMeta && (
                                              <span className={`rounded-full border px-1.5 py-0.5 text-[9px] font-medium ${verdictTone}`}>
                                                {actionMeta.label}
                                              </span>
                                            )}
                                          </div>
                                          <GraphConnector side="right" />
                                          <div className="grid min-w-0 flex-1 grid-rows-2 gap-2">
                                            <GraphNode icon={ShieldAlert} title="威胁情报分析" rows={graphThreatRows} />
                                            <GraphNode icon={ShieldCheck} title="封禁与白名单" rows={graphBanRows} />
                                          </div>
                                        </div>
                                      </div>
                                    </div>
                                  )}

                                {hasBanPlan && (
                                  <div id={sectionId('plan')} className="scroll-mt-2">
                                    <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                      <span className="h-1.5 w-1.5 rounded-full bg-primary" />封禁方案
                                    </div>
                                    <div className="rounded-lg border border-border bg-card px-3 py-2.5">
                                      <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
                                        <KV label="封禁对象" value={banPlan.target} mono />
                                        <KV label="封禁时长" value={banPlan.duration} />
                                        <KV label="封禁范围" value={banPlan.scope} />
                                      </div>
                                      {banPlan.reason && (
                                        <div className="mt-2 text-xs leading-relaxed text-muted-foreground">
                                          <span className="text-foreground">封禁依据：</span>{banPlan.reason}
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                )}

                                {decision.monitoring_advice && (
                                  <div id={sectionId('monitor')} className="scroll-mt-2">
                                    <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                      <span className="h-1.5 w-1.5 rounded-full bg-primary" />监控建议
                                    </div>
                                    <div className="flex items-start gap-2 rounded-lg border border-border bg-card px-3 py-2.5">
                                      <Eye className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
                                      <div className="text-xs leading-relaxed text-muted-foreground">{decision.monitoring_advice}</div>
                                    </div>
                                  </div>
                                )}

                                {reasons.length > 0 && (
                                  <div id={sectionId('analysis')} className="scroll-mt-2">
                                    <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                      <span className="h-1.5 w-1.5 rounded-full bg-primary" />研判分析
                                    </div>
                                    <div className="space-y-1.5">
                                      {reasons.map((reason, i) => {
                                        const { prefix, text } = splitAgentReason(reason)
                                        const title = prefix ? prefix.replace(/^【|】$/g, '') : `分析要点 ${i + 1}`
                                        return (
                                          <div key={i} className="rounded-lg border border-border bg-card px-3 py-2.5">
                                            <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                                              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-primary/10 text-[10px] font-semibold text-primary">
                                                {i + 1}
                                              </span>
                                              {title}
                                            </div>
                                            <p className="mt-1 pl-[22px] text-xs leading-relaxed text-muted-foreground">{text}</p>
                                          </div>
                                        )
                                      })}
                                    </div>
                                  </div>
                                )}

                                <details className="rounded-lg border border-border bg-card">
                                  <summary className="cursor-pointer px-3 py-2 text-xs text-muted-foreground">原始结论 JSON</summary>
                                  <div className="border-t border-border p-2">
                                    <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-[11px] leading-relaxed text-foreground">{prettyJson(decision)}</pre>
                                  </div>
                                </details>
                              </>
                            )}

                            <div id={sectionId('evidence')} className="scroll-mt-2">
                              <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                                <span className="h-1.5 w-1.5 rounded-full bg-primary" />工具证据（{evidence.length}）
                              </div>
                              {evidence.length === 0 ? (
                                <div className="rounded-lg border border-dashed border-border px-3 py-3 text-xs text-muted-foreground">
                                  本次分析未记录工具调用
                                </div>
                              ) : (
                                <div className="space-y-1.5">
                                  {evidence.map((ev) => {
                                    const toolMeta = AGENT_TOOL_META[ev.tool_name]
                                    const ToolIcon = toolMeta?.icon || Wrench
                                    const logIds = ev.log_ids || []
                                    return (
                                      <details key={ev.id} className="rounded-lg border border-border bg-card">
                                        <summary className="flex cursor-pointer flex-wrap items-center gap-2 px-2.5 py-1.5 text-xs">
                                          <ToolIcon className={`h-3.5 w-3.5 ${ev.is_error ? 'text-destructive' : 'text-primary'}`} />
                                          <span className="font-medium text-foreground">{toolMeta?.label || ev.tool_name}</span>
                                          {toolMeta && <span className="font-mono text-[11px] text-muted-foreground">{ev.tool_name}</span>}
                                          <Badge variant={ev.is_error ? 'danger' : 'success'}>{ev.is_error ? '失败' : '成功'}</Badge>
                                          <span className="text-muted-foreground">{ev.retrieved_at || '--'}</span>
                                          {ev.duration_ms != null && <span className="text-muted-foreground">· {ev.duration_ms}ms</span>}
                                          {logIds.length > 0 && <span className="text-muted-foreground">· {logIds.length} 条日志</span>}
                                        </summary>
                                        <div className="border-t border-border px-2.5 py-2">
                                          {logIds.length > 0 && (
                                            <div className="mb-1.5 flex flex-wrap items-center gap-1">
                                              <span className="text-[11px] text-muted-foreground">日志 ID</span>
                                              {logIds.slice(0, 6).map((id) => (
                                                <span key={id} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                                                  {String(id).slice(0, 12)}
                                                </span>
                                              ))}
                                              {logIds.length > 6 && <span className="text-[10px] text-muted-foreground">+{logIds.length - 6}</span>}
                                            </div>
                                          )}
                                          <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-[11px] leading-relaxed text-foreground">{prettyJson(ev.summary) || '--'}</pre>
                                        </div>
                                      </details>
                                    )
                                  })}
                                </div>
                              )}
                            </div>
                            </div>

                            {sectionNav.length > 0 && (
                              <nav className="sticky top-0 hidden w-[72px] shrink-0 flex-col gap-0.5 self-start pt-0.5 xl:flex">
                                {sectionNav.map((s) => (
                                  <button
                                    key={s.key}
                                    type="button"
                                    onClick={() => scrollToAgentSection(sectionId(s.key))}
                                    className="rounded border-l-2 border-transparent px-2 py-1 text-left text-[11px] leading-tight text-muted-foreground transition hover:border-primary hover:text-primary"
                                  >
                                    {s.label}
                                  </button>
                                ))}
                              </nav>
                            )}
                          </div>
                        </div>
                      )
                    })
                  )}
                </div>
              )}

              {tab === 'handle' && (
                <div className="space-y-4">
                  {/* 当前状态摘要 */}
                  <div className="grid grid-cols-3 gap-4 rounded-lg border border-border bg-muted p-4">
                    <div>
                      <div className="text-xs text-muted-foreground">当前处置状态</div>
                      <div className="mt-1 text-sm font-medium text-foreground">
                        {STATUS_LABELS[detail.deal_status] || detail.deal_status_name || '--'}
                      </div>
                    </div>
                    <div>
                      <div className="text-xs text-muted-foreground">指派处理人</div>
                      <div className="mt-1 text-sm text-foreground">{detail.assignee_name || '未指派'}</div>
                    </div>
                    <div>
                      <div className="text-xs text-muted-foreground">最近处置时间</div>
                      <div className="mt-1 font-mono text-xs text-foreground">{fmtTime(detail.handled_at)}</div>
                    </div>
                  </div>

                  {/* 处置表单 */}
                  {canHandle ? (
                    <div className="rounded-lg border border-border p-4">
                      <div className="mb-3 text-sm font-medium text-foreground">处置操作</div>
                      <div className="space-y-4">
                        <div>
                          <label className="mb-1 block text-xs text-muted-foreground">目标状态</label>
                          <CompactSelect
                            size="lg"
                            block
                            value={handleForm.to_status}
                            onChange={(e) => setHandleForm((f) => ({ ...f, to_status: Number(e.target.value) }))}
                          >
                            {DEAL_STATUS_OPTS
                              .filter((o) => allowedTargets.includes(o.v))
                              .map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
                          </CompactSelect>
                          {allowedTargets.length === 0 && (
                            <span className="text-xs text-muted-foreground">当前状态无可用流转</span>
                          )}
                        </div>
                        <div>
                          <label className="mb-1 block text-xs text-muted-foreground">指派处理人（可选）</label>
                          <CompactSelect
                            size="lg"
                            block
                            value={handleForm.assignee_id}
                            onChange={(e) => setHandleForm((f) => ({ ...f, assignee_id: e.target.value }))}
                          >
                            <option value="">不指派</option>
                            {users.map((u) => <option key={u.id} value={u.id}>{u.display_name || u.username}</option>)}
                          </CompactSelect>
                        </div>
                        <div>
                          <label className="mb-1 block text-xs text-muted-foreground">处置备注</label>
                          <AutoGrowTextarea
                            className={`${inputBaseCls} min-h-[60px] w-full resize-none`}
                            placeholder="输入处置备注..."
                            value={handleForm.comment}
                            onChange={(e) => setHandleForm((f) => ({ ...f, comment: e.target.value }))}
                          />
                        </div>
                        <div className="flex justify-end">
                          <button
                            className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-white transition hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
                            disabled={submitting || allowedTargets.length === 0}
                            onClick={submitHandle}
                          >
                            {submitting ? '提交中...' : '提交处置'}
                          </button>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <div className="rounded-lg border border-border bg-muted p-4 text-center text-sm text-muted-foreground">
                      无处置权限
                    </div>
                  )}

                  {/* 处置时间线 */}
                  <div>
                    <div className="mb-3 text-sm font-medium text-foreground">处置时间线</div>
                    {handleLogs.length === 0 ? (
                      <div className="py-8 text-center text-sm text-muted-foreground">暂无处置记录</div>
                    ) : (
                      <div className="space-y-3">
                        {handleLogs.map((log) => (
                          <div key={log.id} className="flex gap-3 rounded-lg border border-border bg-muted p-3">
                            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
                              <ShieldCheck className="h-3.5 w-3.5" />
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-2">
                                <span className="text-sm font-medium text-foreground">
                                  {ACTION_LABELS[log.action] || log.action}
                                </span>
                                {log.from_status_name && log.to_status_name && (
                                  <span className="text-xs text-muted-foreground">
                                    {log.from_status_name} → {log.to_status_name}
                                  </span>
                                )}
                              </div>
                              {log.to_assignee && (
                                <div className="mt-0.5 text-xs text-muted-foreground">
                                  指派: {log.to_assignee}
                                  {log.from_assignee && log.from_assignee !== log.to_assignee && `（原: ${log.from_assignee}）`}
                                </div>
                              )}
                              {log.comment && (
                                <div className="mt-1 text-sm text-foreground">{log.comment}</div>
                              )}
                              <div className="mt-1 text-xs text-muted-foreground">
                                {log.operator_name} · {fmtTime(log.created_at)}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}
