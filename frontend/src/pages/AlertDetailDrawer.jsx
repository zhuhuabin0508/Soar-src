// 告警详情抽屉：60% 宽，Tab 分组展示标准模型全部字段
// - 基础信息：名称/描述/处置建议/等级/置信度/阶段/ATT&CK/标签/威胁定性/策略名/设备类型
// - 源目的信息：IP/端口/区域/国家省市（含多值数组）
// - 资产与主体：主机 IP/资产 ID/分组/主体/账号（容器字段仅 relate_asset_type=1 显示）
// - 举证信息：proof_description / base_content 代码块（可复制）
// - 扩展字段：extensions JSON 格式化（按策略不同内容不同）
// - 原始数据：raw_data 格式化高亮（可复制/下载）
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { createPortal } from 'react-dom'
import { X, Copy, Download, Info, ArrowRight, Server, Braces, FileCode, ShieldCheck, GitBranch, Bot, RefreshCw, Wrench, ShieldAlert, Eye, ScrollText, Sparkles, TicketCheck, Pencil, UserCheck } from 'lucide-react'
import { toast } from '../store/toastStore'
import { alertApi, alertCorrectionApi } from '../api/alert'
import { inputBaseCls } from '../components/property/FormControls'
import {CompactSelect, AutoGrowTextarea, Badge, Button, Pagination, PillTabs } from '../components/ui'
import { hasPermission, guardNavPermission } from '../utils/permissions'
import usersApi from '../api/users'
import useLockBackgroundScroll from '../hooks/useLockBackgroundScroll'
import AlertEntityDisposal from '../components/AlertEntityDisposal'
import AlertTicketLaunch from '../components/AlertTicketLaunch'
import AlertGptCorrection, {
  CORRECTION_STATUS_META,
  CorrectionTranscript,
  ExperienceRuleCard,
  Paragraphs,
  isCorrectionActive,
} from '../components/AlertGptCorrection'

// 应用层标准字段：登录结果枚举、报文类字段
const LOGIN_RESULT = { 1: '成功', 0: '失败' }
const PAYLOAD_LABELS = [
  ['request_head', '请求头'], ['request_body', '请求体'],
  ['response_head', '响应头'], ['response_body', '响应体'], ['packet_data', '数据包'],
]

// Tab 定义（字段类信息合并到「告警字段」，减少切换）
const TABS = [
  { key: 'gpt', label: '安全GPT分析', icon: Sparkles },
  { key: 'fields', label: '告警字段', icon: Info },
  { key: 'logs', label: '关联日志', icon: ScrollText },
  { key: 'entity', label: '实体处置', icon: ShieldAlert },
  { key: 'ticket', label: '工单发起', icon: TicketCheck },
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
  { v: 0, label: '未处置' }, { v: 10, label: '生成事件' }, { v: 20, label: '已完成' },
  { v: 30, label: '已加白' }, { v: 40, label: '已驳回' }, { v: 50, label: '已忽略' },
  { v: 60, label: '已遏制' }, { v: 70, label: '处置中' }, { v: 80, label: '误报' },
]
const STATUS_LABELS = Object.fromEntries(DEAL_STATUS_OPTS.map((o) => [o.v, o.label]))
const ACTION_LABELS = {
  status_change: '状态变更', assign: '指派', comment: '备注',
  reopen: '重新打开', close: '关闭', create_ticket: '发起工单',
}

const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 19) : '--')

// 数组 IP（["1.2.3.4","5.6.7.8"]）→ 去重后逗号串；非数组原样返回
function fmtIpList(v) {
  let list = null
  if (Array.isArray(v)) list = v
  else if (typeof v === 'string' && v.startsWith('[')) {
    try { list = JSON.parse(v) } catch { return v }
  }
  if (Array.isArray(list)) {
    const uniq = [...new Set(list.map((x) => (x == null ? '' : String(x).trim())).filter(Boolean))]
    return uniq.length ? uniq.join(', ') : '--'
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

// ===== 安全GPT分析结论配色 =====
const AGENT_RISK_VARIANT = { 严重: 'danger', 高危: 'danger', 中危: 'warning', 低危: 'info', 低: 'info', 信息: 'neutral' }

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

function firstIpValue(value) {
  if (Array.isArray(value)) return value.find(Boolean) || ''
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try {
      const arr = JSON.parse(value)
      return Array.isArray(arr) ? (arr.find(Boolean) || '') : value
    } catch {
      return value
    }
  }
  return value || ''
}

function fmtEpoch(value) {
  const n = Number(value)
  if (!Number.isFinite(n) || n <= 0) return '--'
  return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false })
}

function tryPrettyJson(text) {
  if (typeof text !== 'string' || !text.trim()) return ''
  try {
    return JSON.stringify(JSON.parse(text), null, 2)
  } catch {
    return text
  }
}

function copyValue(text) {
  try {
    navigator.clipboard?.writeText(String(text || ''))
  } catch {
    // 剪贴板不可用时忽略
  }
}

function MetaSection({ title, rows }) {
  return (
    <div className="min-w-0">
      <div className="mb-2 text-sm font-semibold text-foreground">{title}</div>
      <dl className="space-y-1.5">
        {rows.map(([label, value]) => (
          <div key={label} className="grid grid-cols-[88px_1fr] gap-2 text-xs leading-relaxed">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="break-all text-foreground">{value === undefined || value === null || value === '' ? '--' : String(value)}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

function FlowIpCard({ label, ip, port, region }) {
  return (
    <div className="min-w-0 flex-1 rounded-lg border border-border bg-muted/30 px-4 py-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 flex items-center gap-2">
        <span className="truncate font-mono text-sm font-semibold text-foreground">{ip || '--'}</span>
        {ip && (
          <button type="button" onClick={() => copyValue(ip)} className="text-muted-foreground hover:text-primary" title="复制">
            <Copy className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
      <div className="mt-1 text-xs text-muted-foreground">端口：{port ?? '--'}{region ? ` · ${region}` : ''}</div>
    </div>
  )
}

// 参考 XDR「日志详情」：源/目的 IP 流向 + 详情/JSON/检测信息三个页签
// 告警关联日志 ID 列表：优先取详情 payload 的 logIds / traceBackId（完整），
// 回退落库的 log_id（逗号分隔，超长会截断）
function logIdList(log) {
  const p = log?.payload && typeof log.payload === 'object' ? log.payload : {}
  const ids = [
    ...(Array.isArray(p.logIds) ? p.logIds : []),
    ...(Array.isArray(p.traceBackId) ? p.traceBackId : []),
  ].map((v) => String(v || '').trim()).filter(Boolean)
  if (ids.length) return [...new Set(ids)]
  return String(log?.log_id || '').split(',').map((v) => v.trim()).filter(Boolean)
}

// 进程链（XDR 终端告警）：并入「告警字段」Tab 折叠展示，无数据时不显示
function ProcessChainSection({ processChain, logIds }) {
  const chainDetails = Array.isArray(processChain.alertDetails) ? processChain.alertDetails : []
  const chainEdges = Array.isArray(processChain.chainInfo?.edges) ? processChain.chainInfo.edges : []
  // 子告警规则/举证：在本组件内汇总（此前误用了父组件作用域的变量导致报错）
  const chainProofs = chainDetails.flatMap((d) => (
    (Array.isArray(d.proofHighlight) ? d.proofHighlight : []).map((p) => ({ ...p, alertName: d.alertName }))
  ))
  const chainRules = chainDetails.flatMap((d) => (
    (Array.isArray(d.rules) ? d.rules : []).map((r) => ({ ...r, alertName: d.alertName }))
  ))
  return (
    <details className="rounded-lg border border-border bg-card">
      <summary className="flex cursor-pointer items-center gap-1.5 px-3 py-2 text-xs font-medium text-foreground">
        <GitBranch className="h-3.5 w-3.5 text-muted-foreground" />进程链
        <span className="text-[11px] font-normal text-muted-foreground">子告警 {chainDetails.length} · 链路节点边 {chainEdges.length}{logIds.length > 0 ? ` · 日志 ID ${logIds.length}` : ''}</span>
      </summary>
      <div className="space-y-4 border-t border-border p-3">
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
            <div className="mt-1 truncate font-mono text-xs text-foreground" title={logIds.join(', ')}>{logIds.length > 0 ? `${logIds.length} 个` : '--'}</div>
          </div>
        </div>

        {logIds.length > 0 && (
          <div>
            <div className="mb-1.5 text-xs font-medium text-muted-foreground">关联日志 ID</div>
            <div className="flex flex-wrap gap-1.5">
              {logIds.slice(0, 30).map((id, i) => (
                <span key={i} className="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">{String(id)}</span>
              ))}
              {logIds.length > 30 && <span className="text-xs text-muted-foreground">等 {logIds.length} 个</span>}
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
                      <td className="max-w-[180px] truncate px-3 py-2 text-muted-foreground" title={Array.isArray(d.tags) ? d.tags.join(', ') : String(d.tags || '')}>{(Array.isArray(d.tags) ? d.tags.join(', ') : String(d.tags || '')) || '--'}</td>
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
      </div>
    </details>
  )
}

// 关键标识高亮：URL、接口路径、IP（可带端口）、CVE 编号、HTTP 状态码、报文中的引号字段值
const IDENTIFIER_RE = new RegExp(String.raw`https?:\/\/[^\s，。；、）」,;]+|/(?=[A-Za-z0-9_.~-]*[A-Za-z])[A-Za-z0-9_.~-]+(?:\/[A-Za-z0-9_.~-]+)+|(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])|CVE-\d{4}-\d{4,}|HTTP(?:\/\d(?:\.\d)?)?\s\d{3}\b|\b[1-5]\d{2}\s+OK\b|"[^"\n]{1,80}"`, 'g')

// 文本中的 IP、接口路径、状态码等用等宽字体突出显示
function RichText({ text }) {
  const raw = String(text ?? '')
  if (!raw) return null
  const nodes = []
  let last = 0
  for (const match of raw.matchAll(IDENTIFIER_RE)) {
    const start = match.index
    if (start > last) nodes.push(raw.slice(last, start))
    nodes.push(
      <code key={nodes.length} className="break-all rounded bg-muted px-1 font-mono text-[11px] text-foreground">{match[0]}</code>
    )
    last = start + match[0].length
  }
  if (!nodes.length) return raw
  if (last < raw.length) nodes.push(raw.slice(last))
  return nodes
}

// 分析文字排版：模型未换行时按句末标点（。！？；）拆成短句，避免整段挤在一起
function splitAnalysisText(text) {
  const raw = String(text || '').trim()
  if (!raw) return []
  if (raw.includes('\n')) {
    return raw.split(/\n+/).map((s) => s.trim()).filter(Boolean)
  }
  return raw.split(/(?<=[。！？；;])\s*/).map((s) => s.trim()).filter(Boolean)
}

// 分节正文按「结论短语：证据说明」两级展示；冒号前过长或为编号行时按普通文本处理
function splitSectionLine(line) {
  const text = String(line || '').trim()
  const index = text.indexOf('：')
  if (index > 0 && index <= 30 && !/^\d+[.、）)]/.test(text)) {
    return { conclusion: text.slice(0, index), evidence: text.slice(index + 1).trim() }
  }
  return { conclusion: '', evidence: text }
}

// bullet：每条一行并带项目符号；group=N：每 N 句合成一段；muted：弱化文字颜色
function AnalysisParagraphs({ text, bullet = false, group = 1, muted = false, fallback, className = '' }) {
  const sentences = splitAnalysisText(text)
  const color = muted ? 'text-muted-foreground' : 'text-foreground'
  if (!sentences.length) return fallback ? <p className={`text-xs leading-relaxed ${color} ${className}`}>{fallback}</p> : null
  if (bullet) {
    return (
      <ul className={`space-y-1 break-words text-xs leading-relaxed ${color} ${className}`}>
        {sentences.map((item, i) => (
          <li key={i} className="flex gap-1.5">
            {sentences.length > 1 && <span className="shrink-0 text-muted-foreground">•</span>}
            <span className="min-w-0 flex-1"><RichText text={item} /></span>
          </li>
        ))}
      </ul>
    )
  }
  const paragraphs = []
  for (let i = 0; i < sentences.length; i += group) paragraphs.push(sentences.slice(i, i + group).join(''))
  return (
    <div className={`space-y-2 break-words ${className}`}>
      {paragraphs.map((item, i) => <p key={i}><RichText text={item} /></p>)}
    </div>
  )
}

function RelatedLogDetailDialog({ log, alert, onClose }) {
  const [tab, setTab] = useState('detail')
  const p = log.payload && typeof log.payload === 'object' ? log.payload : {}
  const srcIp = firstIpValue(p.srcIps || p.srcIp) || firstIpValue(alert?.src_ip)
  const dstIp = firstIpValue(p.dstIps || p.dstIp) || firstIpValue(alert?.dst_ip)
  const srcPort = p.srcPort ?? alert?.src_port
  const dstPort = p.dstPort ?? alert?.dst_port
  const srcRegion = alert?.src_region_name || [alert?.src_country, alert?.src_province].filter(Boolean).join(' ')
  const dstRegion = alert?.dst_region_name
  const logIds = logIdList(log)
  const ruleIds = Array.isArray(p.ruleIds) ? p.ruleIds.join(', ') : (p.ruleIds || '--')
  const recordTime = p.lastTime ? fmtEpoch(p.lastTime) : fmtEpoch(p.firstTime)
  const packetText = [p.requestHead, p.requestBody, p.responseHead, p.responseBody].filter(Boolean).join('\n\n')

  return createPortal(
    <div className="fixed inset-0 z-[120] bg-black/35" onMouseDown={onClose}>
      <div
        className="absolute inset-y-0 right-0 flex w-full max-w-5xl flex-col overflow-hidden border-l border-border bg-background shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="text-sm font-semibold text-foreground">日志详情</div>
          <button type="button" onClick={onClose} className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground" title="关闭">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-4">
          <FlowIpCard label="源IP" ip={srcIp} port={srcPort} region={srcRegion} />
          <div className="flex shrink-0 flex-col items-center gap-1 text-xs text-muted-foreground">
            <span>{p.protocol || '--'}</span>
            <ArrowRight className="h-4 w-4" />
          </div>
          <FlowIpCard label="目的IP" ip={dstIp} port={dstPort} region={dstRegion} />
        </div>

        <div className="flex items-center gap-1 border-b border-border px-4">
          {[['detail', '详情'], ['json', 'JSON'], ['inspect', '检测信息']].map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setTab(key)}
              className={`border-b-2 px-3 py-2 text-xs font-medium transition-colors ${tab === key ? 'border-primary text-primary' : 'border-transparent text-muted-foreground hover:text-foreground'}`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="min-h-0 flex-1 overflow-auto p-5" data-allow-scroll>
          {tab === 'detail' && (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="text-sm font-semibold text-foreground">数据包</div>
                <Button size="sm" variant="outline" onClick={() => copyValue(packetText)}>
                  <Copy className="mr-1 h-3.5 w-3.5" />复制
                </Button>
              </div>
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <section className="min-w-0 overflow-hidden rounded-lg border border-border">
                  <div className="border-b border-border bg-muted/40 px-3 py-2 text-xs font-semibold text-foreground">请求</div>
                  <div className="space-y-3 p-3">
                    <div>
                      <div className="mb-1 text-xs text-muted-foreground">请求头</div>
                      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-muted/20 p-2 font-mono text-[11px] leading-relaxed">{p.requestHead || '--'}</pre>
                    </div>
                    <div>
                      <div className="mb-1 text-xs text-muted-foreground">请求体</div>
                      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-muted/20 p-2 font-mono text-[11px] leading-relaxed">{tryPrettyJson(p.requestBody) || '--'}</pre>
                    </div>
                  </div>
                </section>
                <section className="min-w-0 overflow-hidden rounded-lg border border-border">
                  <div className="border-b border-border bg-muted/40 px-3 py-2 text-xs font-semibold text-foreground">响应</div>
                  <div className="space-y-3 p-3">
                    <div>
                      <div className="mb-1 text-xs text-muted-foreground">响应头</div>
                      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-muted/20 p-2 font-mono text-[11px] leading-relaxed">{p.responseHead || '--'}</pre>
                    </div>
                    <div>
                      <div className="mb-1 text-xs text-muted-foreground">响应体</div>
                      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-muted/20 p-2 font-mono text-[11px] leading-relaxed">{tryPrettyJson(p.responseBody) || '--'}</pre>
                    </div>
                  </div>
                </section>
              </div>
            </div>
          )}

          {tab === 'json' && (
            <pre className="max-h-[62vh] overflow-auto rounded-lg border border-border bg-muted/20 p-3 font-mono text-[11px] leading-relaxed">
              {JSON.stringify(p, null, 2)}
            </pre>
          )}

          {tab === 'inspect' && (
            <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 xl:grid-cols-4">
              <MetaSection title="常规" rows={[
                ['数据来源', p.devices?.[0]?.productType || p.devSourceName],
                ['规则ID', ruleIds],
                ['记录时间', recordTime],
                ['七层协议', p.protocol],
                ['四层协议', p.transport],
                ['日志ID', logIds.length > 1 ? `共 ${logIds.length} 个` : (logIds[0] || '--')],
                ['成功状态', p.attackResult],
                ['动作', p.dealAction],
                ['请求域名', p.host],
                ['规则名称', p.name],
                ['引擎名称', p.engineName || p.devices?.[0]?.productVer],
                ['响应状态码', p.respStatus],
                ['关联告警数', 1],
              ]} />
              <MetaSection title="威胁" rows={[
                ['威胁一级分类', alert?.threat_class],
                ['威胁二级分类', alert?.threat_type],
                ['威胁三级分类', alert?.threat_sub_type],
                ['七层协议', p.protocol],
                ['攻击结果', p.attackResult],
                ['白名单状态', p.whiteStatus],
                ['严重性', alert?.severity],
                ['置信度', alert?.confidence],
              ]} />
              <MetaSection title="源" rows={[
                ['源IP', srcIp],
                ['源端口', srcPort],
                ['归属地', srcRegion],
                ['MAC', p.srcMac],
                ['资产类型', p.srcAssetType],
                ['国家', alert?.src_country],
                ['省份', alert?.src_province],
              ]} />
              <MetaSection title="目的" rows={[
                ['目的IP', dstIp],
                ['目的端口', dstPort],
                ['归属地', dstRegion],
                ['MAC', p.dstMac],
                ['资产类型', p.dstAssetType],
              ]} />
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}

// ===== 安全GPT综合分析（XDR 安全GPT分析风格） =====

// 手动触发分析后的宽限期（ms）：期间接口返回的「未分析 / 已结束」视为上一次的旧结论，不覆盖等待态
const GPT_TRIGGER_GRACE_MS = 5000
// 分析中每 5 秒轮询一次，最长自动刷新 30 分钟（约 360 次），之后提示手动刷新
const GPT_POLL_MAX = 360
const LOGS_PAGE_SIZE = 20
const PARSE_STATUS_LABELS = { success: '成功', partial: '部分解析', fail: '失败' }

const GPT_STATUS_META = {
  pending: { label: '排队中', variant: 'warning' },
  running: { label: '分析中', variant: 'warning' },
  success: { label: '已完成', variant: 'success' },
  failed: { label: '分析失败', variant: 'danger' },
  none: { label: '未分析', variant: 'neutral' },
}

// 举证报文脱敏：姓名/账号/联系方式/证件/密码类字段的值、手机号、邮箱、证件号，以及令牌与 Cookie 凭据
const SENSITIVE_FIELD_RE = /("(?:[\w.]*?(?:userName|realName|loginName|nickName|mobile|phone|telephone|email|identityId|idCard|password|passwd|pwd)[\w.]*?)"\s*:\s*")([^"]*)(")/gi

function maskValue(value) {
  const text = String(value ?? '')
  const keep = Math.min(2, Math.floor(text.length / 3))
  return text.length <= 2 ? '***' : `${text.slice(0, keep)}***`
}

function maskSensitive(text) {
  return String(text ?? '')
    .replace(SENSITIVE_FIELD_RE, (all, prefix, value, quote) => (value ? `${prefix}${maskValue(value)}${quote}` : all))
    .replace(/(Bearer\s+)[A-Za-z0-9._~-]{8,}/gi, '$1***')
    .replace(/\b(JSESSIONID|SESSIONID|ISESSIONID|SESSION|TOKEN|Token)=[^;\s]+/g, '$1=***')
    .replace(/([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})/g, '$1***@$2')
    .replace(/(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)/g, '$1****$3')
    .replace(/(?<!\d)(\d{6})(\d{8})(\d{3}[\dXx])(?!\d)/g, '$1********$3')
}

// 取关联日志中首条带请求/响应报文的详情
function gptEvidenceLog(relatedLogs) {
  const hasPacket = (log) => {
    const payload = log?.payload && typeof log.payload === 'object' ? log.payload : parseMaybeJson(log?.payload)
    return payload && ['requestHead', 'requestBody', 'responseHead', 'responseBody'].some((key) => payload[key])
  }
  return relatedLogs.find(hasPacket) || relatedLogs[0]
}

// 关联日志报文 → 原始报文格式（头 + 空行 + 体），展示前脱敏
function gptPacketText(payload, side) {
  const head = payload?.[`${side}Head`]
  const body = payload?.[`${side}Body`]
  const headText = head ? (typeof head === 'string' ? head : prettyJson(head)) : ''
  let bodyText = ''
  if (body && typeof body === 'object') bodyText = prettyJson(body)
  else if (typeof body === 'string') bodyText = tryPrettyJson(body)
  return maskSensitive([headText, bodyText].filter(Boolean).join('\r\n\r\n'))
}

// 关联日志获取状态（分析结果 result.related_log_status）：标注本次分析所基于的日志完整性
const GPT_LOG_STATUS_VARIANT = {
  complete: 'success',
  partial: 'warning',
  timeout: 'warning',
}

function GptMiniCard({ icon: Icon, title, rows = [], text }) {
  return (
    <div className="min-w-0 rounded-md border border-border bg-muted/30 px-3 py-2">
      <div className="flex items-center gap-1.5">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10">
          <Icon className="h-3 w-3 text-primary" />
        </span>
        <span className="truncate text-xs font-medium text-foreground">{title}</span>
      </div>
      {rows.length > 0 && (
        <div className="mt-1.5 space-y-1">
          {rows.map(([label, value]) => (
            <div key={label} className="flex items-baseline gap-2 text-[11px]">
              <span className="w-14 shrink-0 text-muted-foreground">{label}</span>
              <span className="min-w-0 break-words text-foreground">{value || '未知'}</span>
            </div>
          ))}
        </div>
      )}
      {text !== undefined && (
        <p className="mt-1.5 whitespace-pre-wrap break-words text-[11px] leading-relaxed text-foreground">
          {text || '未知'}
        </p>
      )}
    </div>
  )
}

// 模型未取到的值统一按空处理
const knownValue = (value) => (value && value !== '未知' ? value : '')

function GptFlow({ evidence, riskLevel, alertName, protocol }) {
  const src = evidence?.src || {}
  const dst = evidence?.dst || {}
  const tone = AGENT_VERDICT_TONE[AGENT_RISK_VARIANT[riskLevel] || 'neutral'] || AGENT_VERDICT_TONE.neutral
  const node = (label, data, icon) => {
    const Icon = icon
    const carrier = [knownValue(data.carrier), knownValue(data.asn) && `ASN ${data.asn}`].filter(Boolean).join(' · ')
    return (
      <div className="min-w-0 flex-1 rounded-md border border-border bg-muted/30 p-3">
        <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <Icon className="h-3.5 w-3.5" /> {label}
        </div>
        <div className="mt-1 break-all font-mono text-sm font-medium text-foreground">{data.ip || '未知'}</div>
        <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-[11px]">
          <div><span className="text-muted-foreground">端口 </span>{data.port || '未知'}</div>
          {/* 内外网标识由程序按 IP 网段判断，不采信模型输出，避免与资产归属矛盾 */}
          <div><span className="text-muted-foreground">区域 </span>{ipScope(data.ip) || '未知'}</div>
          <div className="col-span-2"><span className="text-muted-foreground">归属地 </span>{data.region || '未知'}</div>
          {carrier && <div className="col-span-2"><span className="text-muted-foreground">运营商 </span>{carrier}</div>}
          <div className="col-span-2"><span className="text-muted-foreground">资产 </span>{data.asset || '未知'}</div>
        </div>
      </div>
    )
  }
  return (
    <div className="rounded-lg border border-border bg-background p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-semibold text-foreground">访问关系</div>
        <span className={`rounded border px-2 py-0.5 text-[11px] ${tone}`}>{evidence?.verdict || '未知'}</span>
      </div>
      <div className="flex items-center gap-2">
        {node('源 IP', src, ShieldAlert)}
        <div className="flex w-28 shrink-0 flex-col items-center gap-0.5 text-[11px] text-muted-foreground">
          <span className="max-w-full truncate text-center" title={alertName}>{alertName || '访问'}</span>
          <span>{protocol || ''}</span>
          <ArrowRight className="h-4 w-4" />
        </div>
        {node('目的 IP', dst, Server)}
      </div>
    </div>
  )
}

function GptMindmap({ mindmap }) {
  const asset = mindmap?.asset || {}
  const basic = mindmap?.basic || {}
  const intel = mindmap?.threat_intel || {}
  const periodic = mindmap?.periodic || {}
  return (
    <div className="rounded-lg border border-border bg-background p-3">
      <div className="mb-2 text-sm font-semibold text-foreground">研判思维导图</div>
      <div className="grid items-start gap-2 md:grid-cols-2">
        <GptMiniCard
          icon={Server}
          title="目的 IP 资产"
          rows={[
            ['资产类型', asset.type],
            ['操作系统', asset.os],
            ['主机名', asset.hostname],
            ['资产名称', asset.name],
            ['网络权限', asset.network_permission],
            ['重要程度', asset.criticality],
            ['IP', asset.ip],
            ['责任人', asset.owner],
          ]}
        />
        <div className="space-y-2">
          <GptMiniCard
            icon={GitBranch}
            title="基础信息分析"
            rows={[['攻击方向', basic.direction], ['研判结论', basic.verdict]]}
          />
          <GptMiniCard icon={ShieldAlert} title="威胁情报分析" text={intel.result} />
          <GptMiniCard icon={Eye} title="周期检测" text={periodic.result} />
        </div>
      </div>
    </div>
  )
}

// 举证信息：按证据类型分块，左侧锚点导航；报文展示前脱敏
function GptEvidence({ evidence, relatedLogs, relatedAlerts, relatedAlertCount }) {
  const endpointRows = (node) => (
    [['IP', node.ip], ['归属地', node.region], ['ASN', knownValue(node.asn)], ['运营商', knownValue(node.carrier)], ['资产', node.asset]]
      .filter(([, value]) => value)
  )
  const payloadOf = (log) => (log?.payload && typeof log.payload === 'object' ? log.payload : parseMaybeJson(log?.payload))
  const log = gptEvidenceLog(relatedLogs)
  const payload = log ? payloadOf(log) : null
  const packetData = payload?.packetData
  const blocks = [
    { key: 'src', label: '源 IP 信息', icon: ShieldAlert, rows: endpointRows(evidence?.src) },
    { key: 'dst', label: '目的 IP 信息', icon: Server, rows: endpointRows(evidence?.dst) },
    {
      key: 'context', label: '情报与封禁', icon: ShieldCheck,
      texts: [['威胁情报', evidence?.threat_intel], ['封禁与白名单', evidence?.ban_status], ['资产归属', evidence?.asset]],
    },
    {
      key: 'request', label: '请求包', icon: FileCode,
      code: gptPacketText(payload, 'request') || (packetData ? maskSensitive(String(packetData)) : ''),
    },
    { key: 'response', label: '响应包', icon: FileCode, code: gptPacketText(payload, 'response') },
    { key: 'alerts', label: '关联告警', icon: ScrollText, alerts: relatedAlerts },
  ].filter((block) => block.rows?.length || block.texts?.some(([, value]) => value) || block.code || block.alerts?.length)

  if (!blocks.length) return null
  const jumpTo = (key) => {
    document.getElementById(`gpt-evidence-${key}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  return (
    <div className="rounded-lg border border-border bg-muted/20">
      <div className="px-3 py-2 text-xs font-medium text-foreground">
        举证信息
        <span className="ml-1 text-muted-foreground">（报文中的个人信息与凭据已脱敏）</span>
      </div>
      <div className="flex items-stretch border-t border-border">
        <nav className="w-28 shrink-0 space-y-0.5 border-r border-border p-2">
          {blocks.map((block) => (
            <button
              key={block.key}
              type="button"
              onClick={() => jumpTo(block.key)}
              className="block w-full truncate rounded px-2 py-1 text-left text-xs text-muted-foreground transition hover:bg-muted hover:text-foreground"
            >
              {block.label}
            </button>
          ))}
        </nav>
        <div className="min-w-0 flex-1 space-y-4 p-3">
          {blocks.map((block) => {
            const Icon = block.icon
            return (
              <section key={block.key} id={`gpt-evidence-${block.key}`} className="scroll-mt-2">
                <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <Icon className="h-3.5 w-3.5 text-primary" /> {block.label}
                  {block.alerts?.length > 0 && (
                    <span className="font-normal text-muted-foreground">近 24 小时同一资产的其他告警，共 {relatedAlertCount ?? block.alerts.length} 条</span>
                  )}
                </div>
                {block.rows && (
                  <div className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
                    {block.rows.map(([label, value]) => (
                      <div key={label} className="flex gap-2">
                        <span className="w-12 shrink-0 text-muted-foreground">{label}</span>
                        <span className="min-w-0 break-all"><RichText text={value} /></span>
                      </div>
                    ))}
                  </div>
                )}
                {block.texts?.filter(([, value]) => value).map(([label, value]) => (
                  <p key={label} className="mb-1 text-xs leading-relaxed text-foreground">
                    <span className="mr-1.5 text-muted-foreground">{label}</span>
                    <RichText text={value} />
                  </p>
                ))}
                {block.code && <CodeBlock text={block.code} max={256} />}
                {block.alerts?.length > 0 && (
                  <div className="overflow-x-auto rounded-md border border-border bg-background">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="text-left text-muted-foreground">
                          {['时间', '源 IP', '告警名称', '风险等级', '研判结论'].map((label) => (
                            <th key={label} className="whitespace-nowrap px-2 py-1.5 font-normal">{label}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {block.alerts.map((item, index) => (
                          <tr key={`${item.alert_id || ''}-${index}`} className="border-t border-border text-foreground">
                            <td className="whitespace-nowrap px-2 py-1.5">{item.time || '--'}</td>
                            <td className="whitespace-nowrap px-2 py-1.5 font-mono">{item.src_ip || '--'}</td>
                            <td className="max-w-[260px] truncate px-2 py-1.5" title={item.alert_name}>{item.alert_name || '--'}</td>
                            <td className="whitespace-nowrap px-2 py-1.5">{item.risk_level || '--'}</td>
                            <td className="max-w-[160px] truncate px-2 py-1.5" title={item.verdict}>{item.verdict || '--'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            )
          })}
        </div>
      </div>
    </div>
  )
}

// 人工纠正记录：安全专家的纠正结论、生成的经验规则，以及可展开的完整澄清交互过程
function GptCorrectionSection({ corrections = [], canCorrect, onCorrect }) {
  if (!corrections.length) return null
  const active = corrections.find(isCorrectionActive)
  const completed = corrections.filter((item) => item.status === 'completed' && item.rule)
  const others = corrections.filter((item) => item !== active && !completed.includes(item))
  const latest = completed[0]
  const correction = latest?.correction || {}
  return (
    <section className="rounded-lg border border-border bg-background p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
          <UserCheck className="h-4 w-4 text-primary" />人工纠正
          <span className="text-xs font-normal text-muted-foreground">由安全专家纠正，共 {corrections.length} 次</span>
        </div>
        {canCorrect && (
          <Button size="sm" onClick={onCorrect}>
            <Pencil className="h-3.5 w-3.5" />{active ? '继续补充' : '人工纠正'}
          </Button>
        )}
      </div>

      {active && (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-foreground">
          <span>
            {active.status === 'processing'
              ? `安全GPT正在处理人工纠正提交的内容（第 ${active.round_count + 1} 轮），完成后会自动更新。`
              : `有进行中的人工纠正：安全GPT待补充信息（已完成 ${active.round_count} 轮）。`}
          </span>
          {canCorrect && (
            <button type="button" className="text-primary hover:underline" onClick={onCorrect}>继续回答</button>
          )}
        </div>
      )}

      {latest && (
        <div className="mt-2 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground">专家纠正结论</span>
            <span className="text-sm font-semibold text-foreground">{correction.correct_verdict || latest.rule?.verdict}</span>
            {(correction.risk_level || latest.rule?.risk_level) && (
              <span className={`rounded border px-1.5 py-0.5 text-xs font-medium ${AGENT_VERDICT_TONE[AGENT_RISK_VARIANT[correction.risk_level || latest.rule?.risk_level] || 'neutral']}`}>
                {correction.risk_level || latest.rule?.risk_level}
              </span>
            )}
          </div>
          {correction.error_description && (
            <div className="text-xs leading-relaxed text-foreground"><Paragraphs value={correction.error_description} /></div>
          )}
          <ExperienceRuleCard rule={latest.rule} compact />
        </div>
      )}

      {(completed.length > 1 || others.length > 0) && (
        <details className="mt-2">
          <summary className="cursor-pointer list-none text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1"><Eye className="h-3.5 w-3.5" />其他纠正记录（{completed.length - 1 + others.length} 条）</span>
          </summary>
          <div className="mt-2 space-y-2">
            {completed.slice(1).map((item) => (
              <ExperienceRuleCard key={item.id} rule={item.rule} compact />
            ))}
          </div>
        </details>
      )}

      <details className="mt-2">
        <summary className="cursor-pointer list-none text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1"><ScrollText className="h-3.5 w-3.5" />纠正与澄清交互记录</span>
        </summary>
        <div className="mt-2 space-y-3">
          {corrections.map((item) => (
            <div key={item.id} className="rounded-lg border border-border bg-muted/20 p-2">
              <div className="mb-2 flex flex-wrap items-center gap-2 px-1 text-xs">
                <Badge variant={CORRECTION_STATUS_META[item.status]?.variant || 'neutral'}>
                  {CORRECTION_STATUS_META[item.status]?.label || item.status}
                </Badge>
                <span className="text-muted-foreground">{item.created_by || '--'} · {fmtTime(item.created_at)}</span>
                {item.status === 'failed' && <span className="text-destructive">{item.error_msg}</span>}
              </div>
              <CorrectionTranscript session={item} />
            </div>
          ))}
        </div>
      </details>
    </section>
  )
}

const METRIC_SECTION_LABELS = {
  system_prompt: '提示词',
  alert: '告警字段',
  related_logs: '关联日志',
  prefetched: '代查取证',
  related_alerts: '关联告警',
  experience_rules: '经验规则',
  previous_analysis: '上次结论',
}

function formatMs(ms) {
  if (ms == null) return null
  return ms >= 1000 ? `${Math.round(ms / 1000)} 秒` : `${ms} 毫秒`
}

// 单条分析的运行指标：排队/预取/模型请求次数与上下文构成（服务端未采集时不展示）
function AnalysisMetricsLine({ metrics }) {
  if (!metrics || typeof metrics !== 'object') return null
  const items = []
  if (metrics.queue_wait_ms != null) items.push(`排队 ${formatMs(metrics.queue_wait_ms)}`)
  if (metrics.prefetch_ms != null) items.push(`预查 ${formatMs(metrics.prefetch_ms)}`)
  if (metrics.llm_calls != null) items.push(`模型请求 ${metrics.llm_calls} 次`)
  if (metrics.gate_retries > 0) items.push(`并发等待重投 ${metrics.gate_retries} 次`)
  const context = metrics.context || {}
  const sections = Object.entries(context.sections || {})
    .filter(([, item]) => item && item.est_tokens)
    .sort((a, b) => b[1].est_tokens - a[1].est_tokens)
  if (context.est_tokens) {
    const detail = sections
      .slice(0, 3)
      .map(([name, item]) => `${METRIC_SECTION_LABELS[name] || name} ${Math.round(item.est_tokens)}`)
      .join('、')
    items.push(`上下文约 ${Math.round(context.est_tokens)} tokens（${detail}）`)
  }
  if (!items.length) return null
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
      {items.map((text) => (
        <span key={text}>{text}</span>
      ))}
    </div>
  )
}

function GptAnalysisPanel({ analysis, detail, loading, triggering, onRefresh, onTrigger, corrections, canCorrect, onCorrect, logs = [], pollExhausted = false }) {
  const status = analysis?.status || 'none'
  const result = analysis?.result || {}
  const appliedRules = Array.isArray(result.experience_rules) ? result.experience_rules : []
  const logStatus = result.related_log_status || null
  const statusMeta = GPT_STATUS_META[status] || GPT_STATUS_META.none
  const riskLevel = result.risk_level || ''
  const riskTone = AGENT_VERDICT_TONE[AGENT_RISK_VARIANT[riskLevel] || 'neutral'] || AGENT_VERDICT_TONE.neutral
  const relatedLogs = logs.filter((log) => log.log_type !== 'xdr_alert_detail_missing')
  const pollHint = pollExhausted
    ? '已暂停自动刷新，请点击「刷新状态」查看最新结果'
    : '页面会自动刷新'
  const thinking = analysis?.thinking || result.thinking || ''
  const seconds = analysis?.duration_ms ? Math.max(1, Math.round(analysis.duration_ms / 1000)) : null

  if (loading && !analysis) {
    return <div className="py-12 text-center text-sm text-muted-foreground">加载中…</div>
  }

  if (!analysis || status === 'none') {
    return (
      <div className="rounded-lg border border-dashed border-border px-4 py-12 text-center">
        <Sparkles className="mx-auto h-9 w-9 text-muted-foreground/40" />
        <div className="mt-2 text-sm text-foreground">暂无安全GPT综合分析</div>
        <div className="mt-1 text-xs text-muted-foreground">
          告警入库后将自动调用智能体，综合分析资产、威胁情报、封禁状态与关联日志
        </div>
        <Button className="mt-3" size="sm" onClick={onTrigger} disabled={triggering}>
          <Sparkles className={`h-3.5 w-3.5 ${triggering ? 'animate-pulse' : ''}`} />
          {triggering ? '提交中…' : '立即分析'}
        </Button>
      </div>
    )
  }

  if (status === 'pending') {
    return (
      <div className="rounded-lg border border-border bg-muted/20 px-4 py-12 text-center">
        <RefreshCw className="mx-auto h-8 w-8 animate-spin text-primary" />
        <div className="mt-3 text-sm font-medium text-foreground">智能体准备中</div>
        <div className="mt-1 text-xs text-muted-foreground">
          正在准备告警关联日志，日志就绪或等待超时后将自动开始综合分析，{pollHint}
        </div>
        <Button className="mt-3" size="sm" variant="secondary" onClick={onRefresh}>
          <RefreshCw className="h-3.5 w-3.5" /> 刷新状态
        </Button>
      </div>
    )
  }

  if (status === 'running') {
    return (
      <div className="rounded-lg border border-border bg-muted/20 px-4 py-12 text-center">
        <RefreshCw className="mx-auto h-8 w-8 animate-spin text-primary" />
        <div className="mt-3 text-sm font-medium text-foreground">智能体正在综合分析</div>
        <div className="mt-1 text-xs text-muted-foreground">
          正在核对资产、威胁情报、封禁状态与关联日志，通常需要数十秒，{pollHint}
        </div>
        <Button className="mt-3" size="sm" variant="secondary" onClick={onRefresh}>
          <RefreshCw className="h-3.5 w-3.5" /> 刷新状态
        </Button>
      </div>
    )
  }

  if (status === 'failed') {
    return (
      <div className="rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-12 text-center">
        <ShieldAlert className="mx-auto h-9 w-9 text-destructive/60" />
        <div className="mt-2 text-sm font-medium text-foreground">安全GPT分析失败</div>
        <div className="mx-auto mt-1 max-w-lg break-words text-xs text-muted-foreground">
          {analysis.error_msg || '未返回错误详情'}
        </div>
        <Button className="mt-3" size="sm" onClick={onTrigger} disabled={triggering}>
          <RefreshCw className={`h-3.5 w-3.5 ${triggering ? 'animate-spin' : ''}`} />
          {triggering ? '提交中…' : '重新分析'}
        </Button>
      </div>
    )
  }

  const sections = Array.isArray(result.sections) ? result.sections : []
  const attackChain = Array.isArray(result.attack_chain) ? result.attack_chain : []
  const riskBasis = Array.isArray(result.risk_basis) ? result.risk_basis : []
  const relatedAlerts = Array.isArray(result.related_alerts) ? result.related_alerts : []
  const headline = result.headline || splitAnalysisText(result.summary)[0] || ''
  return (
    <div className="space-y-4">
      {/* 结论区：研判结论、风险等级与一句话总结置顶，操作按钮靠右 */}
      <div className="rounded-lg border border-border bg-background p-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-muted-foreground">研判结论</span>
              <span className="text-base font-semibold text-foreground">{result.verdict || riskLevel || '未知'}</span>
              {riskLevel && <span className={`rounded border px-1.5 py-0.5 text-xs font-medium ${riskTone}`}>{riskLevel}</span>}
              {result.rule_applied && (
                <Badge variant="info" className="max-w-[260px] truncate" title={`由运营规则直接研判，未调用大模型`}>
                  {result.rule_applied.kind === 'whitelist' ? '命中告警白名单' : '运营规则研判'}：{result.rule_applied.rule_name}
                </Badge>
              )}
              {appliedRules.map((rule) => (
                <Badge key={rule.id} variant="info" className="max-w-[260px] truncate" title="本次分析参考了人工纠正沉淀的经验规则">
                  参考经验规则：{rule.name}
                </Badge>
              ))}
            </div>
            {headline && <p className="mt-1.5 text-sm leading-relaxed text-foreground"><RichText text={headline} /></p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
            {GPT_LOG_STATUS_VARIANT[logStatus?.status] && (
              <Badge
                variant={GPT_LOG_STATUS_VARIANT[logStatus.status]}
                title={
                  logStatus.status === 'timeout'
                    ? '等待关联日志超时，本次分析未基于完整关联日志，建议稍后重新分析'
                    : '本次分析所基于的关联日志获取状态'
                }
              >
                关联日志：{logStatus.status_label}
              </Badge>
            )}
            {canCorrect && (
              <Button size="sm" variant="primary" onClick={onCorrect} title="安全专家纠正本次分析结论，并沉淀为可复用的经验规则">
                <Pencil className="h-3.5 w-3.5" />人工纠正
              </Button>
            )}
            <Button size="sm" variant="secondary" onClick={onTrigger} disabled={triggering}>
              <RefreshCw className={`h-3.5 w-3.5 ${triggering ? 'animate-spin' : ''}`} />重新分析
            </Button>
          </div>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {analysis.finished_at && <span>最新分析时间：{fmtTime(analysis.finished_at)}</span>}
          {seconds && <span>耗时 {seconds} 秒</span>}
          {analysis.model_name && <span>模型：{analysis.model_name}</span>}
          {result.confidence != null && <span>置信度：{Math.round(result.confidence * 100)}%</span>}
        </div>
        <AnalysisMetricsLine metrics={analysis.metrics} />
      </div>

      <GptCorrectionSection corrections={corrections} canCorrect={canCorrect} onCorrect={onCorrect} />

      <details className="rounded-lg border border-border bg-muted/30" open={false}>
        <summary className="cursor-pointer list-none px-3 py-2 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Bot className="h-3.5 w-3.5" />
            已深度思考{seconds ? `（耗时 ${seconds} 秒）` : ''}
          </span>
        </summary>
        <div className="border-t border-border px-3 py-2 text-xs leading-relaxed text-foreground">
          <AnalysisParagraphs text={thinking} group={2} fallback="未返回深度思考过程" />
        </div>
      </details>

      {result.narrative && (
        <div className="rounded-lg border border-border bg-background p-3 text-sm leading-relaxed text-foreground">
          <AnalysisParagraphs text={result.narrative} group={2} />
        </div>
      )}

      {attackChain.length > 0 && (
        <section className="rounded-lg border border-border bg-background p-3">
          <div className="text-sm font-semibold text-foreground">行为链</div>
          <ol className="mt-2 space-y-2">
            {attackChain.map((item, index) => (
              <li key={index} className="flex gap-2 text-xs leading-relaxed">
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-[11px] font-semibold text-primary">
                  {index + 1}
                </span>
                <div className="min-w-0 flex-1 text-foreground">
                  <div>
                    {item.step && <span className="mr-1.5 rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">{item.step}</span>}
                    <span className="font-medium">{item.action}</span>
                  </div>
                  {item.evidence && <div className="mt-0.5 break-words"><RichText text={item.evidence} /></div>}
                </div>
              </li>
            ))}
          </ol>
        </section>
      )}

      {/* 旧结果没有 root_cause 字段时不展示，新结果缺失时明确提示 */}
      {'root_cause' in result && (
        <section className="rounded-lg border border-border bg-background p-3">
          <div className="text-sm font-semibold text-foreground">根因</div>
          <AnalysisParagraphs className="mt-1" text={result.root_cause} bullet fallback="模型未给出根因，需人工复核" />
        </section>
      )}

      <GptFlow
        evidence={{ ...(result.evidence || {}), verdict: result.verdict }}
        riskLevel={riskLevel}
        alertName={detail?.alert_name}
        protocol={detail?.protocol}
      />

      {sections.length > 0 && (
        <div>
          <div className="mb-2 text-sm font-semibold text-foreground">告警分析</div>
          <div className="space-y-2">
            {sections.map((section, index) => (
              <div key={`${section.title}-${index}`} className="rounded-lg border border-border bg-background p-3">
                <div className="flex items-center gap-2">
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-[11px] font-semibold text-primary">
                    {index + 1}
                  </span>
                  <span className="text-sm font-medium text-foreground">{section.title || '分析'}</span>
                </div>
                {/* 每行按「结论：证据」两级展示：结论加粗，证据紧随其后 */}
                <ul className="mt-1.5 space-y-1.5">
                  {splitAnalysisText(section.content).map((line, lineIndex) => {
                    const { conclusion, evidence } = splitSectionLine(line)
                    return (
                      <li key={lineIndex} className="flex gap-1.5 text-xs leading-relaxed text-foreground">
                        <span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-primary" />
                        <span className="min-w-0 flex-1 break-words">
                          {conclusion && <span className="font-semibold">{conclusion}</span>}
                          {conclusion && '：'}
                          <RichText text={evidence} />
                        </span>
                      </li>
                    )
                  })}
                </ul>
              </div>
            ))}
          </div>
        </div>
      )}

      {riskBasis.length > 0 && (
        <section className="rounded-lg border border-border bg-background p-3">
          <div className="text-sm font-semibold text-foreground">风险等级依据</div>
          <div className="mt-2 divide-y divide-border">
            {riskBasis.map((item, index) => (
              <div key={index} className="flex items-start gap-3 py-1.5 text-xs first:pt-0 last:pb-0">
                <span className="w-20 shrink-0 text-muted-foreground">{item.factor}</span>
                <span className="min-w-0 flex-1 break-words text-foreground"><RichText text={item.finding} /></span>
                <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[11px] ${AGENT_VERDICT_TONE[{ 高: 'danger', 中: 'warning', 低: 'info' }[item.weight] || 'neutral']}`}>
                  {item.weight}
                </span>
              </div>
            ))}
          </div>
        </section>
      )}

      {result.summary && (
        <div className="rounded-lg border border-primary/20 bg-primary/5 p-3">
          <div className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
            <Info className="h-4 w-4 text-primary" /> 总结
          </div>
          <AnalysisParagraphs className="mt-1" text={result.summary} bullet />
        </div>
      )}

      {result.recommendation && (
        <div className="rounded-lg border border-warning/30 bg-warning/5 p-3">
          <div className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
            <ShieldCheck className="h-4 w-4 text-warning" /> 处置建议（仅建议，不自动执行）
          </div>
          <GptRecommendation text={result.recommendation} />
        </div>
      )}

      <GptEvidence
        evidence={result.evidence}
        relatedLogs={relatedLogs}
        relatedAlerts={relatedAlerts}
        relatedAlertCount={result.related_alert_count}
      />
      <GptMindmap mindmap={result.mindmap} />
    </div>
  )
}

// 处置建议：【分组标题】单独成行加粗，其余每条一行
function GptRecommendation({ text }) {
  return (
    <div className="mt-1 space-y-1 text-xs leading-relaxed text-foreground">
      {splitAnalysisText(text).map((line, index) => (
        /^【.+】$/.test(line.trim())
          ? <div key={index} className="pt-1 font-semibold">{line.trim()}</div>
          : (
            <div key={index} className="flex gap-1.5">
              <span className="shrink-0 text-muted-foreground">•</span>
              <span className="min-w-0 flex-1 break-words"><RichText text={line} /></span>
            </div>
          )
      ))}
    </div>
  )
}

export default function AlertDetailDrawer({ open, alertId, onClose, onHandled }) {
  const navigate = useNavigate()
  const [detail, setDetail] = useState(null)
  const [loading, setLoading] = useState(false)
  const [tab, setTab] = useState('gpt')
  const [handleLogs, setHandleLogs] = useState([])
  const [gptAnalysis, setGptAnalysis] = useState(null)
  const [ticketHint, setTicketHint] = useState(null)
  const [gptLoading, setGptLoading] = useState(false)
  const [gptTriggering, setGptTriggering] = useState(false)
  const [users, setUsers] = useState([])
  const [handleForm, setHandleForm] = useState({ to_status: 70, assignee_id: '', comment: '' })
  const [submitting, setSubmitting] = useState(false)
  const [activeLog, setActiveLog] = useState(null)
  const canHandle = hasPermission('alert', 'handle')
  // 实体处置内嵌抽屉的打开 / 封禁下发状态（由 AlertEntityDisposal 同步），用于 ESC 分层关闭
  const [entityOverlay, setEntityOverlay] = useState({ open: false, busy: false })
  // 安全GPT分析轮询：点击「刷新状态」时递增，让轮询重新从头计数（达到次数上限后可恢复自动刷新）
  const [gptPollTick, setGptPollTick] = useState(0)
  // 安全GPT分析结果的人工纠正记录（纠正输入、澄清交互、生成的经验规则）
  const [corrections, setCorrections] = useState([])
  const [correctionOpen, setCorrectionOpen] = useState(false)
  // 最近一次手动触发分析的时间戳（ms），0 表示未触发
  const gptTriggerAtRef = useRef(0)
  const gptRefetchTimerRef = useRef(null)

  // 自动刷新达到次数上限后停止轮询，页面上提示手动刷新
  const [gptPollExhausted, setGptPollExhausted] = useState(false)
  // 关联日志按页懒加载（详情接口不再携带报文，体积大）
  const [relatedLogItems, setRelatedLogItems] = useState([])
  const [relatedLogTotal, setRelatedLogTotal] = useState(0)
  const [logsPage, setLogsPage] = useState(1)
  const [logsLoading, setLogsLoading] = useState(false)
  // 「工单发起」页签首次打开后保持挂载，切换页签再回来不丢已填写的表单
  const [ticketVisited, setTicketVisited] = useState(false)
  // 当前打开的告警 ID；切换告警后，之前发出的请求响应一律丢弃
  const currentIdRef = useRef(null)
  const isStale = (id) => currentIdRef.current !== id

  useEffect(() => {
    currentIdRef.current = open && alertId ? alertId : null
    if (!open || !alertId) return
    const id = alertId
    setLoading(true)
    setDetail(null)
    setTab('gpt')
    setGptAnalysis(null)
    setTicketHint(null)
    setTicketVisited(false)
    setRelatedLogItems([])
    setRelatedLogTotal(0)
    setLogsPage(1)
    gptTriggerAtRef.current = 0
    clearTimeout(gptRefetchTimerRef.current)
    alertApi.detail(id)
      .then((data) => { if (!isStale(id)) setDetail(data) })
      .catch((e) => { if (!isStale(id)) toast.error(e.message || '详情加载失败') })
      .finally(() => { if (!isStale(id)) setLoading(false) })
    // 处置时间线只需查看权限：只读用户同样展示处置记录；指派下拉才需要处置权限
    refreshHandleLogs()
    if (canHandle) {
      usersApi.options().then((items) => {
        if (!isStale(id)) setUsers((items || []).filter((u) => u.is_active !== false))
      }).catch(() => {})
    }
  }, [open, alertId])

  const refreshDetail = () => {
    const id = alertId
    if (!id) return
    alertApi.detail(id).then((data) => { if (!isStale(id)) setDetail(data) }).catch(() => {})
  }
  const refreshHandleLogs = () => {
    const id = alertId
    if (!id) return
    alertApi.handleLogs(id).then((logs) => { if (!isStale(id)) setHandleLogs(logs) }).catch(() => {})
  }

  // 当切换到处置 Tab 时刷新日志
  useEffect(() => {
    if (tab === 'handle' && alertId) refreshHandleLogs()
  }, [tab, alertId])

  const loadCorrections = () => {
    const id = alertId
    if (!id) return
    alertCorrectionApi.list(id)
      .then((res) => { if (!isStale(id)) setCorrections(res.items || []) })
      .catch(() => {})
  }

  useEffect(() => {
    setCorrections([])
    if (open && alertId) loadCorrections()
  }, [open, alertId])

  // 有后台处理中的纠正轮次时轮询，完成后在「人工纠正」区域展示澄清状态或生成的规则
  useEffect(() => {
    if (!open || !corrections.some((item) => item.status === 'processing')) return undefined
    const id = alertId
    const timer = setInterval(() => alertCorrectionApi.list(id)
      .then((res) => { if (!isStale(id)) setCorrections(res.items || []) })
      .catch(() => {}), 5000)
    return () => clearInterval(timer)
  }, [open, alertId, corrections.some((item) => item.status === 'processing')])

  // 分析记录写入：手动触发后的宽限期内，接口可能仍返回上一次的结论（任务排队中、记录尚未更新）；
  // 这段时间内的「未分析 / 已结束」不覆盖等待态，避免页面停在旧结果并停止轮询
  const applyGptAnalysis = (res, requestedTriggerAt) => {
    const settled = res?.status !== 'pending' && res?.status !== 'running'
    const triggeredAgo = Date.now() - gptTriggerAtRef.current
    if (settled && (requestedTriggerAt !== gptTriggerAtRef.current || triggeredAgo < GPT_TRIGGER_GRACE_MS)) return false
    setGptAnalysis(res)
    return true
  }

  const loadGptAnalysis = () => {
    if (!alertId) return Promise.resolve(false)
    const id = alertId
    const requestedTriggerAt = gptTriggerAtRef.current
    setGptLoading(true)
    return alertApi.agentAnalysis(id)
      .then((res) => (isStale(id) ? false : applyGptAnalysis(res, requestedTriggerAt)))
      .catch((e) => { if (!isStale(id)) toast.error(e.message || '安全GPT分析加载失败'); return false })
      .finally(() => { if (!isStale(id)) setGptLoading(false) })
  }

  useEffect(() => {
    if (tab === 'gpt' && alertId) loadGptAnalysis()
    if (tab === 'ticket') setTicketVisited(true)
  }, [tab, alertId])

  // 关联日志：「关联日志」页签按页加载；「安全GPT分析」页签的举证取首页日志（首条带报文的日志）
  const loadRelatedLogs = (page) => {
    const id = alertId
    if (!id) return
    setLogsLoading(true)
    alertApi.relatedLogs(id, page, LOGS_PAGE_SIZE)
      .then((res) => {
        if (isStale(id)) return
        setRelatedLogItems(res.items || [])
        setRelatedLogTotal(res.total || 0)
        setLogsPage(page)
      })
      .catch((e) => { if (!isStale(id)) toast.error(e.message || '关联日志加载失败') })
      .finally(() => { if (!isStale(id)) setLogsLoading(false) })
  }
  useEffect(() => { if (tab === 'logs') loadRelatedLogs(logsPage) }, [tab, logsPage])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (tab === 'gpt') loadRelatedLogs(1) }, [tab])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (tab !== 'gpt' || !alertId) return undefined
    const status = gptAnalysis?.status
    if (status !== 'pending' && status !== 'running') return undefined
    const id = alertId
    setGptPollExhausted(false)
    let count = 0
    const timer = setInterval(() => {
      count += 1
      if (count > GPT_POLL_MAX) {
        clearInterval(timer)
        setGptPollExhausted(true)
        return
      }
      const requestedTriggerAt = gptTriggerAtRef.current
      alertApi.agentAnalysis(id)
        .then((res) => { if (!isStale(id)) applyGptAnalysis(res, requestedTriggerAt) })
        .catch(() => {})
    }, 5000)
    return () => clearInterval(timer)
  }, [tab, alertId, gptAnalysis?.status, gptPollTick])

  // 「刷新状态」：立即读取一次，并让轮询从头计数（轮询达到 60 次上限后可再次自动刷新）
  const refreshGptAnalysis = () => {
    setGptPollTick((tick) => tick + 1)
    loadGptAnalysis()
  }

  const triggerGptAnalysis = () => {
    if (!alertId || gptTriggering) return
    setGptTriggering(true)
    alertApi.analyzeAgent(alertId)
      .then(() => {
        toast.success('已提交安全GPT综合分析任务')
        gptTriggerAtRef.current = Date.now()
        setGptAnalysis((prev) => ({ ...(prev || {}), status: 'pending' }))
        // 1 秒后重读分析记录；宽限期内读到旧结论则每秒重试（最多 5 次），之后的响应按接口实际状态展示
        const triggerAt = gptTriggerAtRef.current
        let attempt = 0
        const refetch = () => {
          loadGptAnalysis().then((applied) => {
            if (applied || attempt >= 5 || gptTriggerAtRef.current !== triggerAt) return
            attempt += 1
            gptRefetchTimerRef.current = setTimeout(refetch, 1000)
          })
        }
        gptRefetchTimerRef.current = setTimeout(refetch, 1000)
      })
      .catch((e) => toast.error(e.message || '分析任务提交失败'))
      .finally(() => setGptTriggering(false))
  }

  // 根据当前状态计算可选目标状态
  // -1 / null 为新入库的未处置状态，与 0 使用同一组流转规则
  const currentStatus = detail?.deal_status == null || detail.deal_status === -1 ? 0 : detail.deal_status
  const allowedTargets = TRANSITIONS[currentStatus] || []

  const openLogDetail = (log) => setActiveLog(log)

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
      refreshDetail()
      refreshHandleLogs()
      onHandled?.()
    }).catch((e) => toast.error(e.message || '处置失败'))
    .finally(() => setSubmitting(false))
  }

  // ESC 关闭：只关闭最上层的内嵌层——封禁下发中不响应；有下拉菜单展开时由菜单自身处理；
  // 日志详情弹层打开时关闭它；实体处置内嵌抽屉 / 人工纠正抽屉打开时由其自身处理；以上都没有时才关闭告警详情
  useEffect(() => {
    if (!open) return
    const handler = (e) => {
      if (e.key !== 'Escape') return
      if (entityOverlay.busy) return
      if (document.querySelector('[data-compact-select-menu], [data-combo-menu]')) return
      if (activeLog) { setActiveLog(null); return }
      if (entityOverlay.open || correctionOpen) return
      onClose()
    }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  }, [open, onClose, activeLog, entityOverlay, correctionOpen])

  // 组件卸载时清理「触发后重读分析记录」的定时器
  useEffect(() => () => clearTimeout(gptRefetchTimerRef.current), [])

  useLockBackgroundScroll(open)

  if (!open) return null

  // 「工单发起」需要工单编辑权限（POST /tickets），与告警列表的「发起工单」入口使用同一权限
  const canStartTicket = hasPermission('ticket', 'edit')
  const tabItems = canStartTicket ? TABS : TABS.filter((item) => item.key !== 'ticket')

  const isContainer = detail?.relate_asset_type === 1
  const rawJson = detail?.raw_data ? JSON.stringify(detail.raw_data, null, 2) : ''
  // XDR 关联日志：入库后由周期任务主动从 XDR OpenAPI 拉取（过滤“接口未返回”占位记录）
  const relatedLogs = relatedLogItems.filter((log) => log.log_type !== 'xdr_alert_detail_missing')
  // XDR 按告警返回一份聚合详情（logIds 为该告警命中的多条原始日志），此处统计日志 ID 总数
  const relatedLogIdCount = relatedLogs.reduce((sum, log) => sum + logIdList(log).length, 0)
  const extJson = detail?.extensions ? JSON.stringify(detail.extensions, null, 2) : ''
  // 应用层标准字段：有值才展示对应分组，避免空字段占位
  const hasHttp = ['url', 'domain', 'http_uri', 'http_method', 'referer', 'user_agent', 'request_content_type', 'response_content_type']
    .some((k) => detail?.[k]) || detail?.http_status >= 0
  const hasFile = ['file_name', 'file_path', 'virus_name'].some((k) => detail?.[k])
  const hasLogin = ['login_user', 'login_type'].some((k) => detail?.[k]) || detail?.login_success >= 0
  const hasPayload = PAYLOAD_LABELS.some(([key]) => detail?.[key])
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
  const xdrLogIds = Array.isArray(rawObject?.data?.logIds) ? rawObject.data.logIds : []
  const chainProofs = chainDetails.flatMap((d) => (
    (Array.isArray(d.proofHighlight) ? d.proofHighlight : []).map((p) => ({ ...p, alertName: d.alertName }))
  ))
  const chainRules = chainDetails.flatMap((d) => (
    (Array.isArray(d.rules) ? d.rules : []).map((r) => ({ ...r, alertName: d.alertName }))
  ))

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
      <div className="relative flex h-full w-full flex-col border-l border-border bg-card shadow-2xl animate-[adSlideIn_0.2s_ease-out] md:w-3/5 md:min-w-[720px]">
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
          <PillTabs items={tabItems} value={tab} onChange={setTab} className="flex-wrap" />
        </div>

        {/* 内容区 */}
        <div data-allow-scroll className="flex-1 overflow-y-auto overscroll-contain p-4 md:p-6">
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
                        {detail.aggregation_count > 1 && (
                          <FieldRow
                            label="聚合告警"
                            value={`${detail.aggregation_count} 条合并${toIpList(detail.src_ip).length > 1 ? ` · ${toIpList(detail.src_ip).length} 个源 IP` : ''}`}
                          />
                        )}
                        <FieldRow label="告警等级" value={detail.risk_level_name || '未知'} />
                        <FieldRow label="严重度" value={detail.severity >= 0 ? `${detail.severity} / 100` : '--'} mono />
                        <FieldRow label="置信度" value={detail.confidence >= 0 ? `${detail.confidence}%` : '--'} mono />
                        <FieldRow label="解析状态" value={PARSE_STATUS_LABELS[detail.parse_status] || detail.parse_status} />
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

                      {hasHttp && (
                        <FieldGroup title="HTTP 请求">
                          <FieldRow label="URL" value={detail.url} mono truncate />
                          <FieldRow label="域名" value={detail.domain} mono truncate />
                          <FieldRow label="URI" value={detail.http_uri} mono truncate />
                          <FieldRow label="请求方法" value={detail.http_method} mono />
                          <FieldRow label="响应状态码" value={detail.http_status >= 0 ? detail.http_status : '--'} mono />
                          <FieldRow label="Referer" value={detail.referer} mono truncate />
                          <FieldRow label="User-Agent" value={detail.user_agent} truncate />
                          <FieldRow label="请求类型" value={detail.request_content_type} truncate />
                          <FieldRow label="响应类型" value={detail.response_content_type} truncate />
                        </FieldGroup>
                      )}

                      {(hasFile || hasLogin) && (
                        <FieldGroup title="文件与登录">
                          {hasFile && (
                            <>
                              <FieldRow label="文件名" value={detail.file_name} truncate />
                              <FieldRow label="文件路径" value={detail.file_path} mono truncate />
                              <FieldRow label="病毒名" value={detail.virus_name} truncate />
                            </>
                          )}
                          {hasLogin && (
                            <>
                              <FieldRow label="登录用户" value={detail.login_user} mono />
                              <FieldRow label="登录类型" value={detail.login_type} />
                              <FieldRow label="登录结果" value={LOGIN_RESULT[detail.login_success] || '--'} />
                            </>
                          )}
                        </FieldGroup>
                      )}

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
                  {/* 请求/响应报文（应用层标准字段，折叠展示；有内容才显示） */}
                  {hasPayload && (
                    <details className="rounded-lg border border-border bg-card">
                      <summary className="flex cursor-pointer items-center gap-1.5 px-3 py-2 text-xs font-medium text-foreground">
                        <ScrollText className="h-3.5 w-3.5 text-muted-foreground" />请求与响应报文
                      </summary>
                      <div className="space-y-3 border-t border-border p-3">
                        {PAYLOAD_LABELS.map(([key, label]) => (
                          detail[key] ? (
                            <div key={key}>
                              <div className="mb-1 text-xs text-muted-foreground">{label}</div>
                              <CodeBlock text={String(detail[key])} max={320} />
                            </div>
                          ) : null
                        ))}
                      </div>
                    </details>
                  )}
                  {processChain && <ProcessChainSection processChain={processChain} logIds={xdrLogIds} />}
                </div>
              )}

              {tab === 'gpt' && (
                <GptAnalysisPanel
                  analysis={gptAnalysis}
                  detail={detail}
                  loading={gptLoading}
                  triggering={gptTriggering}
                  onRefresh={refreshGptAnalysis}
                  onTrigger={triggerGptAnalysis}
                  corrections={corrections}
                  canCorrect={canHandle}
                  logs={relatedLogs}
                  pollExhausted={gptPollExhausted}
                  onCorrect={() => setCorrectionOpen(true)}
                />
              )}

              {tab === 'entity' && (
                <AlertEntityDisposal
                  detail={detail}
                  gptAnalysis={gptAnalysis || detail?.agent_analysis}
                  onOpenGpt={() => setTab('gpt')}
                  onOpenTicket={canStartTicket ? (entity) => {
                    setTicketHint({ entity, flowName: '主机安全处置流程' })
                    setTab('ticket')
                  } : undefined}
                  onOverlayChange={setEntityOverlay}
                />
              )}

              {/* 工单表单：首次打开后保持挂载（隐藏而非卸载），切换页签再回来不丢内容 */}
              {(tab === 'ticket' || ticketVisited) && canStartTicket && (
                <div hidden={tab !== 'ticket'}>
                  <AlertTicketLaunch
                    detail={detail}
                    hint={ticketHint}
                    onCreated={() => {
                      refreshDetail()
                      if (canHandle) refreshHandleLogs()
                      onHandled?.()
                    }}
                  />
                </div>
              )}

              {tab === 'logs' && (
                <div className="space-y-3">
                  {relatedLogs.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-border bg-card px-4 py-10 text-center text-xs text-muted-foreground">
                      {logsLoading ? '关联日志加载中…' : '暂无关联日志。XDR 新告警入库后 1-2 分钟内会自动拉取日志与报文证据，稍后刷新查看。'}
                    </div>
                  ) : (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                          <ScrollText className="h-4 w-4 text-primary" />
                          关联日志
                          <span className="text-xs font-normal text-muted-foreground">
                            共 {relatedLogTotal.toLocaleString('zh-CN')} 条{logsLoading ? ' · 加载中…' : ''}
                          </span>
                          {relatedLogIdCount > relatedLogs.length && (
                            <span className="text-xs font-normal text-muted-foreground">含 {relatedLogIdCount} 个日志 ID，XDR 按告警聚合返回详情</span>
                          )}
                        </div>
                        <span className="text-xs text-muted-foreground">点击行查看日志详情</span>
                      </div>
                      <div className="overflow-hidden rounded-xl border border-border bg-card">
                        <div className="overflow-x-auto">
                          <table className="w-full min-w-[980px] text-xs">
                            <thead className="bg-muted/40 text-muted-foreground">
                              <tr>
                                {['序号', '记录时间', '规则名称', '规则ID', '日志ID', '上级设备', '威胁一级分类', '威胁二级分类', '源IP', '目的IP'].map((head) => (
                                  <th key={head} className="whitespace-nowrap px-3 py-2.5 text-left font-medium">{head}</th>
                                ))}
                              </tr>
                            </thead>
                            <tbody>
                              {relatedLogs.map((log, index) => {
                                const p = log.payload && typeof log.payload === 'object' ? log.payload : {}
                                return (
                                  <tr
                                    key={log.id}
                                    onClick={() => setActiveLog(log)}
                                    className="cursor-pointer border-t border-border transition-colors hover:bg-muted/40"
                                  >
                                    <td className="px-3 py-2 text-muted-foreground">{(logsPage - 1) * LOGS_PAGE_SIZE + index + 1}</td>
                                    <td className="whitespace-nowrap px-3 py-2">
                                      {p.lastTime ? fmtEpoch(p.lastTime) : fmtTime(detail.occur_timestamp)}
                                    </td>
                                    <td className="max-w-[240px] truncate px-3 py-2" title={p.name || ''}>{p.name || '--'}</td>
                                    <td className="whitespace-nowrap px-3 py-2 font-mono text-[11px]">
                                      {Array.isArray(p.ruleIds) ? p.ruleIds.join(', ') : (p.ruleIds || '--')}
                                    </td>
                                    <td className="whitespace-nowrap px-3 py-2 font-mono text-[11px]">
                                      {logIdList(log).length > 1
                                        ? `共 ${logIdList(log).length} 个`
                                        : (logIdList(log)[0] || '--')}
                                    </td>
                                    <td className="px-3 py-2">
                                      {p.devices?.[0]?.productType || firstIpValue(p.devSourceName) || '--'}
                                    </td>
                                    <td className="px-3 py-2">{detail.threat_class || '--'}</td>
                                    <td className="px-3 py-2">{detail.threat_type || '--'}</td>
                                    <td className="px-3 py-2 font-mono">{firstIpValue(p.srcIps || p.srcIp) || '--'}</td>
                                    <td className="px-3 py-2 font-mono">{firstIpValue(p.dstIps || p.dstIp) || '--'}</td>
                                  </tr>
                                )
                              })}
                            </tbody>
                          </table>
                        </div>
                      </div>
                      {relatedLogTotal > LOGS_PAGE_SIZE && (
                        <Pagination
                          page={logsPage}
                          pageSize={LOGS_PAGE_SIZE}
                          total={relatedLogTotal}
                          onPageChange={loadRelatedLogs}
                          showPageSize={false}
                          showJumper={false}
                          showDensity={false}
                        />
                      )}
                    </>
                  )}
                  {activeLog && (
                    <RelatedLogDetailDialog log={activeLog} alert={detail} onClose={() => setActiveLog(null)} />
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
      <AlertGptCorrection
        open={correctionOpen}
        alertId={alertId}
        analysis={gptAnalysis}
        initial={corrections.find(isCorrectionActive) || null}
        onClose={() => { setCorrectionOpen(false); loadCorrections() }}
        onCompleted={() => loadCorrections()}
      />
    </div>,
    document.body,
  )
}
