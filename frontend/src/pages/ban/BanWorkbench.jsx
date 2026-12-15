// 封禁工作台（已封禁 IP 模块）：状态筛选 + 来源标识 + 手动封禁 + 解封 + 删除/批量删除（ban_workflow:delete）
// + CSV/Excel 导入（仅入库待同步）+ 同步安博通封禁（单条/批量，资产匹配预览后确认）
// + 导出（全部/当前筛选/选中 + 字段选择）
// 详情含封禁方案、智能体研判结论、审批记录、关联告警（点击跳转安全告警分析按 IP 过滤）
import { useState, useEffect, useCallback, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  ShieldBan, ShieldCheck, Search, Inbox, LockOpen, Loader2, RotateCw, RotateCcw, ExternalLink, Plus, Trash2,
  Upload, Download, Info, CheckCircle2, AlertTriangle, SkipForward, XCircle, X, Database,
  ChevronDown, ChevronUp, Pencil,
} from 'lucide-react'
import { toast } from '../../store/toastStore'
import { confirm } from '../../components/ConfirmDialog'
import {Button, PageContainer, PageHeader, Card, DataTable, Badge, Pagination, CompactSelect, AutoGrowTextarea, SearchInput, DatePicker } from '../../components/ui'
import { Modal, Drawer } from '../../components/Dialog'
import { inputBaseCls } from '../../components/property/FormControls'
import { hasPermission, guardNavPermission } from '../../utils/permissions'
import banWorkflowApi from '../../api/banWorkflow'
import { validateBanEntry, validateSingleIP, splitIPExpression, isBanDomain } from '../../utils/ipValidation'

const STATUS_OPTIONS = [
  { v: 'pending_sync', label: '待同步' }, { v: 'syncing', label: '同步中' },
  { v: 'active', label: '生效中' },
  { v: 'pending_approval', label: '待审批' }, { v: 'expired', label: '已解封' },
  { v: 'unbanned', label: '已解封' }, { v: 'cancelled', label: '已取消' },
]
// 封禁方式（与后端 _BAN_SOURCE_LABELS 对齐）
const SOURCE_OPTIONS = [
  { v: 'auto', label: '自动封禁' }, { v: 'approval', label: '审批封禁' },
  { v: 'manual', label: '手动封禁' }, { v: 'chat', label: '聊天封禁' },
  { v: 'ticket', label: '工单同步' }, { v: 'import', label: '导入封禁' },
]
// 封禁等级（critical 为最高级）
const LEVEL_OPTIONS = [
  { v: 'critical', label: '严重' }, { v: 'high', label: '高' },
  { v: 'medium', label: '中' }, { v: 'low', label: '低' },
]
// 筛选草稿/已应用的统一结构（点击「查询」后才写入 filters）
const EMPTY_FILTERS = {
  status: '', keyword: '', banSource: '', banLevel: '', banDevice: '',
  createdFrom: '', createdTo: '', expireFrom: '', expireTo: '', operator: '',
}
// 用于生成筛选值签名，避免仅因对象引用变化就清空勾选
const FILTER_KEYS = Object.keys(EMPTY_FILTERS)

const STATUS_VARIANT = {
  active: 'danger', pending_sync: 'warning', syncing: 'warning', pending_approval: 'warning',
  expired: 'neutral', unbanned: 'neutral', cancelled: 'neutral',
}
const LEVEL_LABELS = { critical: '严重', high: '高', medium: '中', low: '低' }
// 封禁来源徽章：自动 / 审批 / 手动 / 聊天 / 工单同步 / 导入
const SOURCE_VARIANT = {
  auto: 'danger', approval: 'warning', manual: 'info', chat: 'neutral', ticket: 'primary', import: 'info',
}
// 封禁时长快捷天数（天；也支持小数自定义输入，如 0.5 = 12 小时）
// 注意：安博通黑名单生命周期上限 30 天（2592000 秒），超限会被设备静默丢弃，
// 因此快捷项最高只提供 30 天，更长周期请勾选「永久」。
const MAX_BAN_DAYS = 30
const DURATION_PRESETS = [1, 7, 14, 30]
// 导出可选字段（与后端 _WB_EXPORT_FIELDS 对应）
const EXPORT_FIELDS = [
  { key: 'ip', label: 'IP地址' }, { key: 'ban_level', label: '封禁等级' },
  { key: 'ban_duration_days', label: '封禁时长(天)' }, { key: 'is_permanent', label: '是否永久' },
  { key: 'reason', label: '封禁原因' }, { key: 'region', label: '归属地区' },
  { key: 'ban_source', label: '封禁方式' }, { key: 'ban_operator', label: '操作人' },
  { key: 'status', label: '当前状态' },
  { key: 'created_at', label: '开始封禁时间' }, { key: 'expire_time', label: '解封时间' },
  { key: 'ban_device', label: '封堵设备' }, { key: 'record_id', label: '封禁工具记录' },
]

const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 19) : '--')
// 封禁时长展示（后端存秒；永久封禁直接标记）
const fmtDuration = (seconds, permanent) => {
  if (permanent) return '永久'
  const s = Number(seconds || 0)
  if (!s) return '--'
  const days = s / 86400
  if (days >= 1) return `${Number(days.toFixed(2))} 天`
  return `${Number((s / 3600).toFixed(2))} 小时`
}
// 设备侧时长（秒，-1 为永久）→ 中文（预检抽屉展示设备黑名单条目用；与安博通黑名单页一致）
// 设备对永久条目的 leftTime 返回 uint64 最大值（18446744073709551615，即"无限"）：
// 超过 1e12 秒（约 3 万年）按永久展示，避免换算出天文数字
const fmtDeviceDuration = (sec) => {
  if (sec == null || sec === '') return '--'
  const n = Number(sec)
  if (Number.isNaN(n)) return String(sec)
  if (n < 0 || n > 1e12) return '永久'
  const d = Math.floor(n / 86400)
  const h = Math.floor((n % 86400) / 3600)
  const m = Math.floor((n % 3600) / 60)
  if (d > 0) return `${d}天${h}小时`
  if (h > 0) return `${h}小时${m}分`
  if (m > 0) return `${m}分钟`
  return '不足1分钟'
}
// 资产匹配详情字段中文名（与后端 _ASSET_BRIEF_KEYS 对应）
const ASSET_DETAIL_LABELS = {
  resource_type: '资源类型', resource_label: '资源标签', instance_name: '实例名称', inst_name: '实例名称',
  name: '资产名称', hostname: '主机名', cmdb_id: 'CMDB ID', department: '所属部门', owner: '负责人',
  status: '状态', criticality: '重要性', ip: 'IP', identifier: '标识', asset_type: '资产类型',
  os: '操作系统', company: '公司', using_unit: '使用单位', using_dept: '使用部门', tags: '标签',
}
const fmtRemaining = (ms) => {
  if (ms == null) return '--'
  if (ms <= 0) return '已到期'
  const d = Math.floor(ms / 86400000)
  const h = Math.floor((ms % 86400000) / 3600000)
  const m = Math.floor((ms % 3600000) / 60000)
  if (d > 0) return `${d}天${h}小时`
  if (h > 0) return `${h}小时${m}分`
  return `${m}分钟`
}
// 安博通黑名单面板已拆分为独立 Tab 页（pages/ban/AnbotongBlacklist.jsx）：
// 常量、分页/自动刷新/精确查询逻辑随组件整体迁移，本文件不再保留。
const riskVariant = (level) => (
  { 严重: 'danger', 高危: 'danger', 中危: 'warning', 低危: 'info' }[level] || 'neutral'
)

const fmtSize = (bytes) => {
  const n = Number(bytes || 0)
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1)
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

// 导入进度条（与资产导入一致：上传百分比 → 服务器解析 → 完成/失败）
function ImportProgressBar({ progress, fileName }) {
  const { phase, percent, loaded, total } = progress
  let icon, label, percentText
  if (phase === 'uploading') {
    icon = <Upload className="h-4 w-4 text-primary" />
    label = `上传中${fileName ? ` · ${fileName}` : ''}${total ? ` · ${fmtSize(loaded)} / ${fmtSize(total)}` : ''}`
    percentText = `${percent}%`
  } else if (phase === 'processing') {
    icon = <Loader2 className="h-4 w-4 animate-spin text-primary" />
    label = '上传完成，服务器正在校验字段并写入待同步记录...'
    percentText = ''
  } else if (phase === 'done') {
    icon = <CheckCircle2 className="h-4 w-4 text-success" />
    label = '导入完成'
    percentText = '100%'
  } else {
    icon = <XCircle className="h-4 w-4 text-destructive" />
    label = '导入失败'
    percentText = ''
  }
  const width = phase === 'uploading' ? `${percent}%` : '100%'
  const barColor = phase === 'done' ? 'bg-success' : phase === 'error' ? 'bg-destructive' : 'bg-primary'
  const isProcessing = phase === 'processing'
  return (
    <div className="rounded-md border border-border bg-muted p-3">
      <div className="mb-2 flex items-center justify-between gap-2 text-xs">
        <span className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
          {icon}
          <span className="truncate">{label}</span>
        </span>
        {percentText && <span className="shrink-0 font-medium text-foreground">{percentText}</span>}
      </div>
      <div className="relative h-2 w-full overflow-hidden rounded-full bg-muted">
        <div
          className={`h-full rounded-full transition-all duration-300 ease-out ${barColor} ${isProcessing ? 'animate-pulse opacity-80' : ''}`}
          style={{ width }}
        />
        {isProcessing && (
          <div className="animate-indeterminate absolute inset-y-0 left-0 w-1/3 rounded-full bg-primary/40" />
        )}
      </div>
    </div>
  )
}

function DetailSection({ title, data, maxH = 'max-h-52' }) {
  if (!data) return null
  return (
    <div className="min-w-0">
      <div className="mb-1.5 text-xs font-medium text-muted-foreground">{title}</div>
      <pre className={`${maxH} overflow-auto whitespace-pre-wrap break-all rounded-lg border border-border bg-muted p-3 font-mono text-xs leading-relaxed text-foreground`}>
        {typeof data === 'string' ? data : JSON.stringify(data, null, 2)}
      </pre>
    </div>
  )
}

export default function BanWorkbench({ embedded = false }) {
  const navigate = useNavigate()
  const canView = hasPermission('ban_workflow', 'view')
  const canEdit = hasPermission('ban_workflow', 'edit')
  const canDelete = hasPermission('ban_workflow', 'delete')
  const canExport = hasPermission('ban_workflow', 'export')
  const canImport = hasPermission('ban_workflow', 'import')
  // 筛选：draft 为表单草稿，filters 为点击「查询」后真正应用的条件
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [draftFilters, setDraftFilters] = useState(EMPTY_FILTERS)
  const [moreOpen, setMoreOpen] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const hasActiveFilters = Object.values(filters).some(Boolean)
  const hasDraftFilters = Object.values(draftFilters).some(Boolean)
  // 仅筛选值真正变化时才清空跨页勾选；重复点击查询（引用变化）不丢勾选
  const filterSignature = FILTER_KEYS.map((key) => filters[key] || '').join('\u0000')
  const advancedActiveCount = [
    filters.banSource, filters.banLevel, filters.banDevice,
    filters.expireFrom, filters.expireTo, filters.operator,
  ].filter(Boolean).length
  const setDraft = (key, value) => setDraftFilters((prev) => ({ ...prev, [key]: value }))
  const applyFilters = () => {
    // 每次查询都应用一个新对象，确保重复点击查询也能刷新结果
    setFilters({ ...draftFilters })
    setPage(1)
  }
  const resetFilters = () => {
    setDraftFilters(EMPTY_FILTERS)
    setFilters(EMPTY_FILTERS)
    setPage(1)
  }
  const [list, setList] = useState({ total: 0, items: [] })
  const [loading, setLoading] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [unbanTarget, setUnbanTarget] = useState(null)
  const [unbanReason, setUnbanReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  // 编辑封禁记录（仅原因/等级元数据）
  const [editTarget, setEditTarget] = useState(null)
  const [editForm, setEditForm] = useState({ reason: '', banLevel: 'medium' })
  const [editSaving, setEditSaving] = useState(false)
  // 手动封禁弹窗
  const [manualOpen, setManualOpen] = useState(false)
  const [manualForm, setManualForm] = useState({
    ip: '', ban_level: 'medium', ban_duration_days: '1', is_permanent: false, reason: '', region: '',
  })
  const [manualSubmitting, setManualSubmitting] = useState(false)
  const [manualIpTouched, setManualIpTouched] = useState(false)
  const [manualReasonTouched, setManualReasonTouched] = useState(false)
  // 即时校验：封禁目标（单 IP / CIDR / 范围 / 域名 / 多值，不允许通配）
  const manualIpError = validateBanEntry(manualForm.ip, '封禁目标')
  // 即时校验：封禁原因必填
  const manualReasonError = manualForm.reason.trim() ? '' : '请填写封禁原因'
  // ===== 归属地区自动识别：输入单个/多个 IPv4 时查询 IP 地址库 =====
  // 仅当全部目标都是单 IPv4 时查询（网段/范围/域名没有单一归属地区）；
  // 结果一致且用户未手动修改「归属地区」时才回填，避免覆盖人工填写。
  const [regionAuto, setRegionAuto] = useState({
    loading: false, checked: false, region: '', label: '', mixed: false, error: '',
  })
  const [regionTouched, setRegionTouched] = useState(false)
  const regionTouchedRef = useRef(false)
  regionTouchedRef.current = regionTouched
  const regionAutoRef = useRef(regionAuto)
  regionAutoRef.current = regionAuto
  const regionSeq = useRef(0)
  useEffect(() => {
    if (!manualOpen || !canView) {
      regionSeq.current += 1
      setRegionAuto({ loading: false, checked: false, region: '', label: '', mixed: false, error: '' })
      return undefined
    }
    const tokens = splitIPExpression(manualForm.ip.trim())
    // 仅单 IPv4 可识别（IPv6 / CIDR / 范围 / 域名无单一归属地区）
    const ips = tokens.filter((t) => !validateSingleIP(t, 'IP') && !t.includes(':'))
    if (!tokens.length || ips.length !== tokens.length || ips.length > 20) {
      regionSeq.current += 1
      setRegionAuto({ loading: false, checked: false, region: '', label: '', mixed: false, error: '' })
      // 输入从可识别 IP 变为网段/域名/空值时，清掉上一轮自动回填的地区，
      // 避免把旧 IP 的地区带到新目标上（手工填写的内容不受影响）
      const autoRegion = regionAutoRef.current.region
      if (autoRegion && !regionTouchedRef.current) {
        setManualForm((f) => (f.region === autoRegion ? { ...f, region: '' } : f))
      }
      return undefined
    }
    const seq = ++regionSeq.current
    const timer = setTimeout(() => {
      setRegionAuto((s) => ({ ...s, loading: true, error: '' }))
      banWorkflowApi.ipRegion(ips)
        .then((res) => {
          if (seq !== regionSeq.current) return
          const regions = Array.from(new Set(
            (res?.items || []).map((i) => i.region).filter(Boolean),
          ))
          const mixed = Boolean(res?.mixed) || regions.length > 1
          // 多目标地区不一致时汇总为「美国、德国…」填入字段用于展示；
          // 提交时若用户未手动修改，该汇总不会提交，由后端逐目标识别落库
          const region = res?.region || (mixed ? regions.slice(0, 8).join('、').slice(0, 50) : '')
          const labels = Array.from(new Set(
            (res?.items || []).map((i) => i.library_label).filter(Boolean),
          ))
          setRegionAuto({
            loading: false, checked: true, region,
            label: labels.join(' / '), mixed, error: '',
          })
          if (!regionTouchedRef.current) {
            setManualForm((f) => (f.region === region ? f : { ...f, region }))
          }
        })
        .catch((e) => {
          if (seq !== regionSeq.current) return
          setRegionAuto({
            loading: false, checked: false, region: '', label: '', mixed: false,
            error: e?.message || 'IP地址库查询失败',
          })
        })
    }, 400)
    return () => clearTimeout(timer)
  }, [manualOpen, manualForm.ip, canView])
  // 打开手动封禁弹窗：重置校验状态，避免上次残留的报错提示
  const openManualBan = () => {
    setManualIpTouched(false)
    setManualReasonTouched(false)
    setRegionTouched(false)
    setRegionAuto({ loading: false, checked: false, region: '', label: '', mixed: false, error: '' })
    setManualOpen(true)
  }

  // ===== 手动封禁 IP 预检：输入合法封禁目标后，自动逐 IP 查询设备黑名单 =====
  // 命中（found）→ 弹窗加宽、右侧内嵌面板滑出条目详情（形式同「发起工单」的相似工单推荐）；
  // 未命中 → 面板不滑出，仅在输入框下给弱提示。用户可收起面板（IP 变化后有新命中会重新滑出）。
  // 查询时机：防抖 700ms + 整个表达式校验通过才查（避免输入半截 IP 就打设备接口）；
  // 多值时只对「单 IP」目标逐个精确查询（设备黑名单按精确条目查询，CIDR/范围跳过）。
  const [dupCheck, setDupCheck] = useState({ loading: false, results: [], fetchedAt: null })
  const [dupHidden, setDupHidden] = useState(false)
  const dupSeq = useRef(0)
  useEffect(() => {
    // 弹窗关闭 / 无查看权限（预检接口需 ban_workflow:view，无权限轮询会 403）：清空预检状态
    if (!manualOpen || !canView) {
      setDupCheck({ loading: false, results: [], fetchedAt: null })
      setDupHidden(false)
      return undefined
    }
    const raw = manualForm.ip.trim()
    // 输入为空 / 表达式非法（多半是还在输入）：不打设备接口，收起面板
    if (!raw || validateBanEntry(raw, '封禁目标')) {
      setDupCheck((s) => ({ ...s, loading: false }))
      return undefined
    }
    // 精确条目（单 IP / 域名）可预检；CIDR / 范围设备按精确条目查询，跳过
    const singleIps = splitIPExpression(raw).filter((t) => !validateSingleIP(t, 'IP') || isBanDomain(t))
    if (!singleIps.length) {
      setDupCheck((s) => ({ ...s, loading: false }))
      return undefined
    }
    const seq = ++dupSeq.current
    const timer = setTimeout(() => {
      setDupCheck((s) => ({ ...s, loading: true }))
      Promise.all(singleIps.slice(0, 20).map(async (target) => {
        try {
          // 404（未封禁）后端已归一为 found=false 业务结果，不会 reject
          const res = await banWorkflowApi.anbotongBlacklistQuery(target)
          return {
            ip: target, found: Boolean(res?.found), entry: res?.entry || null,
            note: res?.note || '', device: res?.device || null, error: '',
          }
        } catch (e) {
          return { ip: target, found: false, entry: null, note: '', device: null, error: e?.message || '查询失败' }
        }
      })).then((results) => {
        // 竞态保护：输入已再次变化时丢弃本次结果
        if (seq !== dupSeq.current) return
        const hasFound = results.some((r) => r.found)
        // 查到新命中时自动重新滑出（用户上次手动收起后 IP 已变化）
        if (hasFound) setDupHidden(false)
        setDupCheck({ loading: false, results, fetchedAt: new Date().toISOString() })
      })
    }, 700)
    return () => clearTimeout(timer)
  }, [manualOpen, manualForm.ip, canView])
  // 预检结果派生：命中条目 / 未命中 IP / 查询失败 IP（弱提示 + 右侧面板共用）
  const dupFound = dupCheck.results.filter((r) => r.found)
  const dupMissed = dupCheck.results.filter((r) => !r.found && !r.error).map((r) => r.ip)
  const dupQueryErrors = dupCheck.results.filter((r) => r.error)
  // 右侧预检面板：有命中且未被用户收起时展示（发起弹窗同步加宽为 xl 容纳面板）
  const showDupPanel = dupFound.length > 0 && !dupHidden

  // ===== 手动封禁资产匹配预检：双数据源并行查询（资产发现全量 + 资产清单已录入）=====
  // 展示形式同上方安博通黑名单预检（右侧内嵌面板平滑滑出）；匹配逻辑复用
  // 工单安全上下文的资产匹配规则（后端同口径：两来源都查、资产发现优先、
  // 按来源去重）。查询时机与黑名单预检一致：防抖 700ms + 表达式整体合法；
  // 仅对「单 IP」匹配（安全上下文按 IP 精确匹配），CIDR / 范围 / 域名不做资产匹配。
  const [assetCheck, setAssetCheck] = useState({ loading: false, items: [], error: '', fetchedAt: null })
  const [assetHidden, setAssetHidden] = useState(false)
  const assetSeq = useRef(0)
  useEffect(() => {
    // 弹窗关闭 / 无查看权限：清空匹配状态，避免下次打开残留旧结果
    if (!manualOpen || !canView) {
      setAssetCheck({ loading: false, items: [], error: '', fetchedAt: null })
      setAssetHidden(false)
      return undefined
    }
    const raw = manualForm.ip.trim()
    // 输入为空 / 表达式非法（多半是还在输入）：不打资产接口，收起面板
    if (!raw || validateBanEntry(raw, '封禁目标')) {
      setAssetCheck((s) => ({ ...s, loading: false }))
      return undefined
    }
    // 仅单 IP 参与匹配（与安全上下文口径一致）；同 IP 去重避免重复查询
    const singleIps = Array.from(new Set(
      splitIPExpression(raw).filter((t) => !validateSingleIP(t, 'IP')),
    ))
    if (!singleIps.length) {
      setAssetCheck((s) => ({ ...s, loading: false }))
      return undefined
    }
    const seq = ++assetSeq.current
    const timer = setTimeout(() => {
      setAssetCheck((s) => ({ ...s, loading: true }))
      banWorkflowApi.assetMatch(singleIps.slice(0, 20))
        .then((res) => {
          // 竞态保护：输入已再次变化时丢弃本次结果
          if (seq !== assetSeq.current) return
          const items = res?.items || []
          // 查到新命中时自动重新滑出（用户上次手动收起后 IP 已变化）
          if (items.some((it) => it.matched)) setAssetHidden(false)
          setAssetCheck({ loading: false, items, error: '', fetchedAt: res?.fetched_at || null })
        })
        .catch((e) => {
          if (seq !== assetSeq.current) return
          // 匹配失败不阻断封禁流程：清空结果，输入框下弱提示
          setAssetCheck({ loading: false, items: [], error: e?.message || '资产匹配查询失败', fetchedAt: null })
        })
    }, 700)
    return () => clearTimeout(timer)
  }, [manualOpen, manualForm.ip, canView])
  // 资产匹配派生：命中条目 / 未命中 IP / 单 IP 匹配异常
  const assetMatched = assetCheck.items.filter((it) => it.matched)
  const assetMissedIps = assetCheck.items.filter((it) => !it.matched && !it.error).map((it) => it.ip)
  const assetQueryErrors = assetCheck.items.filter((it) => it.error)
  // 右侧资产匹配面板：有命中且未被用户收起时展示
  const showAssetPanel = assetMatched.length > 0 && !assetHidden

  // ===== 手动封禁安博通白名单匹配预检：与黑名单、资产匹配并行发起 =====
  // 待封禁目标（IP / CIDR / 范围 / 域名）整体提交后端，由本地 5 秒同步的白名单
  // 索引做匹配：单 IP/域名精确命中，CIDR/范围展开判断白名单 IP 是否落在网段内
  // （避免整段封禁漏掉白名单对象）。命中 → 右侧面板滑出完整条目详情。
  const [whitelistCheck, setWhitelistCheck] = useState({
    loading: false, items: [], tookMs: null, syncedAt: null, totalWhitelist: null,
    error: '', fetchedAt: null,
  })
  const [whitelistHidden, setWhitelistHidden] = useState(false)
  const whitelistSeq = useRef(0)
  useEffect(() => {
    // 弹窗关闭 / 无查看权限：失效在途请求并清空匹配状态，避免下次打开残留旧结果
    if (!manualOpen || !canView) {
      whitelistSeq.current += 1
      setWhitelistCheck({
        loading: false, items: [], tookMs: null, syncedAt: null, totalWhitelist: null,
        error: '', fetchedAt: null,
      })
      setWhitelistHidden(false)
      return undefined
    }
    const raw = manualForm.ip.trim()
    // 输入为空 / 表达式非法（多半是还在输入）：失效在途请求并清空旧结果，
    // 否则已发出的请求返回后仍会按旧目标回填并滑出面板
    if (!raw || validateBanEntry(raw, '封禁目标')) {
      whitelistSeq.current += 1
      setWhitelistCheck({
        loading: false, items: [], tookMs: null, syncedAt: null, totalWhitelist: null,
        error: '', fetchedAt: null,
      })
      return undefined
    }
    // 白名单匹配支持 IP / CIDR / 范围 / 域名，多值去重后最多 20 个
    const targets = Array.from(new Set(splitIPExpression(raw))).slice(0, 20)
    if (!targets.length) {
      whitelistSeq.current += 1
      setWhitelistCheck({
        loading: false, items: [], tookMs: null, syncedAt: null, totalWhitelist: null,
        error: '', fetchedAt: null,
      })
      return undefined
    }
    const seq = ++whitelistSeq.current
    const timer = setTimeout(() => {
      setWhitelistCheck((s) => ({ ...s, loading: true }))
      banWorkflowApi.anbotongWhitelistMatch(targets)
        .then((res) => {
          // 竞态保护：输入已再次变化时丢弃本次结果
          if (seq !== whitelistSeq.current) return
          const items = res?.items || []
          // 查到新命中时自动重新滑出（用户上次手动收起后目标已变化）
          if (items.some((it) => it.matched)) setWhitelistHidden(false)
          setWhitelistCheck({
            loading: false,
            items,
            tookMs: res?.took_ms ?? null,
            syncedAt: res?.last_success_at || res?.synced_at || null,
            totalWhitelist: res?.total_whitelist ?? null,
            error: '',
            fetchedAt: res?.fetched_at || null,
          })
        })
        .catch((e) => {
          if (seq !== whitelistSeq.current) return
          // 匹配失败不阻断封禁流程：清空结果，输入框下弱提示
          setWhitelistCheck({
            loading: false, items: [], tookMs: null, syncedAt: null, totalWhitelist: null,
            error: e?.message || '白名单匹配查询失败', fetchedAt: null,
          })
        })
    }, 700)
    return () => clearTimeout(timer)
  }, [manualOpen, manualForm.ip, canView])
  // 白名单匹配派生：命中目标 / 未命中目标 / 查询异常
  const whitelistMatched = whitelistCheck.items.filter((it) => it.matched)
  const whitelistMissedTargets = whitelistCheck.items
    .filter((it) => !it.matched).map((it) => it.target)
  // 右侧白名单面板：有命中且未被用户收起时展示
  const showWhitelistPanel = whitelistMatched.length > 0 && !whitelistHidden
  // 弹窗宽度：黑名单 / 资产 / 白名单三个面板独立滑出，按实际展开数量平滑加宽
  const manualPanelCount = Number(showDupPanel) + Number(showAssetPanel) + Number(showWhitelistPanel)
  const manualMaxWidth = manualPanelCount >= 3
    ? 'max-w-[96rem]'
    : manualPanelCount === 2
      ? 'max-w-7xl'
      : (manualPanelCount === 1 ? 'max-w-6xl' : 'max-w-xl')

  // 选择（批量同步）
  const [selected, setSelected] = useState([])
  // 跨页勾选行缓存：翻页后仍可还原已选记录的详情（待同步统计、批量同步等）
  const selectedRecordCacheRef = useRef(new Map())
  // 批量删除（需 ban_workflow:delete）
  const [batchDeleteBusy, setBatchDeleteBusy] = useState(false)
  const [batchDeleteResult, setBatchDeleteResult] = useState(null)
  // 同步安博通封禁：预览 / 结果
  const [syncPreview, setSyncPreview] = useState(null)
  const [syncPreviewLoading, setSyncPreviewLoading] = useState(false)
  const [syncSubmitting, setSyncSubmitting] = useState(false)
  const [syncResult, setSyncResult] = useState(null)
  // 预览请求序号（作废关闭弹窗后返回的旧响应）
  const syncPreviewSeq = useRef(0)
  // 导入（CSV/Excel）
  const [importOpen, setImportOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [importFile, setImportFile] = useState(null)
  const [importResult, setImportResult] = useState(null)
  const [importError, setImportError] = useState('')
  const [importProgress, setImportProgress] = useState({ phase: 'idle', percent: 0 })
  // 导出
  const [exportOpen, setExportOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [exportScope, setExportScope] = useState('filtered')
  const [exportFields, setExportFields] = useState([])

  // 安博通黑名单面板已拆分为独立 Tab 页（pages/ban/AnbotongBlacklist.jsx）：
  // 状态、分页/自动刷新/精确查询逻辑随组件整体迁移，本文件不再保留。

  const load = useCallback(() => {
    setLoading(true)
    banWorkflowApi.bannedIps({
      status: filters.status,
      keyword: filters.keyword,
      ban_source: filters.banSource,
      ban_level: filters.banLevel,
      ban_device: filters.banDevice,
      created_from: filters.createdFrom,
      created_to: filters.createdTo,
      expire_from: filters.expireFrom,
      expire_to: filters.expireTo,
      operator: filters.operator,
      page,
      page_size: pageSize,
    })
      .then((res) => setList({ total: res.total || 0, items: res.items || [] }))
      .catch((e) => toast.error(e.message || '封禁列表加载失败'))
      .finally(() => setLoading(false))
  }, [filters, page, pageSize])

  useEffect(() => { load() }, [load])
  // 仅在筛选值真正变化时清空选择；翻页/每页条数变化保留跨页勾选记录
  useEffect(() => {
    setSelected([])
  }, [filterSignature])
  // 缓存已加载过的记录并按选中集合裁剪，保证跨页选中项在翻页后仍可取到详情
  useEffect(() => {
    const cache = selectedRecordCacheRef.current
    list.items.forEach((row) => cache.set(row.id, row))
    if (selected.length === 0) return
    const keep = new Set(selected)
    for (const id of cache.keys()) if (!keep.has(id)) cache.delete(id)
  }, [list.items, selected])

  const openDetail = (id) => {
    setDetailLoading(true)
    setDetail({ id })
    banWorkflowApi.bannedIp(id)
      .then(setDetail)
      .catch((e) => { toast.error(e.message || '详情加载失败'); setDetail(null) })
      .finally(() => setDetailLoading(false))
  }

  const doUnban = () => {
    if (!unbanTarget) return
    if (!unbanReason.trim()) {
      toast.error('请填写解封原因')
      return
    }
    setSubmitting(true)
    banWorkflowApi.unbanIp(unbanTarget.id, unbanReason.trim())
      .then(() => {
        toast.success(`IP ${unbanTarget.ip} 已解封（已同步安博通阻断器）`)
        setUnbanTarget(null); setUnbanReason('')
        load()
        // 设备侧黑名单展示在独立 Tab 页（AnbotongBlacklist），进入该 Tab 时自行拉取
        if (detail && detail.id === unbanTarget.id) openDetail(detail.id)
      })
      .catch((e) => toast.error(e.message || '解封失败'))
      .finally(() => setSubmitting(false))
  }

  // 手动发起封禁
  const doManualBan = () => {
    if (!manualForm.ip.trim()) { setManualIpTouched(true); toast.error('请填写封禁目标'); return }
    const ipMsg = validateBanEntry(manualForm.ip, '封禁目标')
    if (ipMsg) { setManualIpTouched(true); toast.error(ipMsg); return }
    if (!manualForm.reason.trim()) { setManualReasonTouched(true); toast.error('请填写封禁原因'); return }
    // Ban duration in days (decimals allowed, e.g. 0.5 = 12h); permanent bans skip duration
    const days = Number(manualForm.ban_duration_days)
    if (!manualForm.is_permanent && (!Number.isFinite(days) || days <= 0)) {
      toast.error('请填写有效的封禁时长（天）')
      return
    }
    // 安博通黑名单生命周期上限 30 天，超限设备会静默丢弃（不实际建条目）
    if (!manualForm.is_permanent && days > MAX_BAN_DAYS) {
      toast.error(`封禁时长不能超过 ${MAX_BAN_DAYS} 天（安博通黑名单上限），更长周期请勾选「永久封禁」`)
      return
    }
    setManualSubmitting(true)
    banWorkflowApi.createManualBan({
      ip: manualForm.ip.trim(),
      ban_level: manualForm.ban_level,
      ban_duration: manualForm.is_permanent ? 3600 : Math.max(1, Math.round(days * 86400)),
      is_permanent: manualForm.is_permanent,
      reason: manualForm.reason.trim(),
      // 多目标地区不一致时字段里是「美国、德国…」展示用汇总；未手动修改则
      // 不提交该汇总，交由后端按每个 IP 分别识别并落库，避免所有记录共用汇总
      region: regionAuto.mixed && !regionTouched ? '' : manualForm.region.trim(),
    })
      .then((rec) => {
        // 后端自动跳过「生效中」目标：按 created/skipped 分别提示
        const n = rec?.created_count ?? (rec?.ip ? 1 : 0)
        const skippedList = (rec?.skipped_targets || []).map((s) => s.ip)
        const s = rec?.skipped_count || 0
        const skipText = s > 0 ? `，自动跳过已封禁目标 ${s} 个（${skippedList.join('、')}）` : ''
        if (n > 0) {
          toast.success(
            n > 1
              ? `${n} 个目标已全部下发封禁（已同步安博通阻断器，逐目标生成 ${n} 条封禁记录）${skipText}`
              : `目标 ${rec.ip} 已下发封禁（已同步安博通阻断器）${skipText}`,
          )
        } else {
          toast.warning(
            `全部 ${s} 个目标均已在封禁中，已自动跳过（${skippedList.join('、')}），未执行封禁`,
          )
        }
        setManualOpen(false)
        setManualIpTouched(false)
        setManualReasonTouched(false)
        setRegionTouched(false)
        setRegionAuto({ loading: false, checked: false, region: '', label: '', mixed: false, error: '' })
        setManualForm({ ip: '', ban_level: 'medium', ban_duration_days: '1', is_permanent: false, reason: '', region: '' })
        load()
        // 设备侧黑名单展示在独立 Tab 页（AnbotongBlacklist），进入该 Tab 时自行拉取
      })
      .catch((e) => toast.error(e.message || '手动封禁失败'))
      .finally(() => setManualSubmitting(false))
  }

  // 删除封禁记录（需 ban_workflow:delete）
  const doDelete = async (r) => {
    const ok = await confirm({
      title: `删除封禁记录 ${r.ip}`,
      message: '生效中且已下发设备的记录会先联动设备解封，解封失败将保留该记录（避免设备侧黑名单残留）；操作将记录审计日志。确定删除？',
      danger: true,
    })
    if (!ok) return
    try {
      await banWorkflowApi.deleteBannedIp(r.id)
      toast.success(`封禁记录 ${r.ip} 已删除`)
      load()
      if (detail && detail.id === r.id) setDetail(null)
    } catch (e) {
      toast.error(e.message || '删除失败')
    }
  }

  // 编辑封禁记录：仅修改原因/等级元数据，不触发设备重下发
  const openEdit = (r) => {
    setEditTarget(r)
    setEditForm({ reason: r.reason || '', banLevel: r.ban_level || 'medium' })
  }
  const saveEdit = async () => {
    if (!editTarget) return
    setEditSaving(true)
    try {
      await banWorkflowApi.updateBannedIp(editTarget.id, {
        reason: editForm.reason,
        ban_level: editForm.banLevel,
      })
      toast.success('封禁记录已更新')
      setEditTarget(null)
      load()
      if (detail && detail.id === editTarget.id) openDetail(editTarget.id)
    } catch (e) {
      toast.error(e.message || '更新失败')
    } finally {
      setEditSaving(false)
    }
  }

  // 批量删除封禁记录（需 ban_workflow:delete）：逐条独立处理，结果弹窗展示成功/失败明细
  const doBatchDelete = async () => {
    const ids = Array.from(new Set(selected))
    if (!ids.length) return
    const ok = await confirm({
      title: `批量删除 ${ids.length} 条封禁记录`,
      message: '生效中且已下发设备的记录会先联动设备解封，解封失败将保留该记录（避免设备侧黑名单残留）；操作将记录审计日志。确定批量删除？',
      variant: 'danger',
      confirmText: '批量删除',
    })
    if (!ok) return
    setBatchDeleteBusy(true)
    try {
      const res = await banWorkflowApi.batchDeleteBannedIps(ids)
      setBatchDeleteResult(res)
      setSelected([])
      load()
      if (res.failed > 0) toast.warning(`成功 ${res.success} 条，失败 ${res.failed} 条（失败记录已保留）`)
      else toast.success(`批量删除成功 ${res.success} 条`)
    } catch (e) {
      toast.error(e.message || '批量删除失败')
    } finally {
      setBatchDeleteBusy(false)
    }
  }

  // 打开导出弹窗：有选中项时默认导出选中
  const openExport = () => {
    setExportScope(selected.length > 0 ? 'selected' : 'filtered')
    setExportFields([])
    setExportOpen(true)
  }

  // 导出 CSV（需 ban_workflow:export，支持全部/当前筛选/选中 + 字段选择）
  const doExport = async () => {
    setExporting(true)
    try {
      let params = { fields: exportFields }
      if (exportScope === 'selected') params = { ids: selected, fields: exportFields }
      else if (exportScope === 'filtered') {
        params = {
          status: filters.status,
          keyword: filters.keyword,
          ban_source: filters.banSource,
          ban_level: filters.banLevel,
          ban_device: filters.banDevice,
          created_from: filters.createdFrom,
          created_to: filters.createdTo,
          expire_from: filters.expireFrom,
          expire_to: filters.expireTo,
          operator: filters.operator,
          fields: exportFields,
        }
      }
      await banWorkflowApi.exportBannedIpsCsv(params)
      toast.success('封禁记录已导出')
      setExportOpen(false)
    } catch (e) {
      toast.error(e.message || '导出失败')
    } finally {
      setExporting(false)
    }
  }

  // 打开导入弹窗（重置进度与结果）
  const openImport = () => {
    setImportFile(null)
    setImportResult(null)
    setImportError('')
    setImportProgress({ phase: 'idle', percent: 0 })
    setImportOpen(true)
  }

  // 导入 CSV/Excel：仅入库待同步，不自动下发
  const doImport = async () => {
    if (!importFile) {
      toast.error('请选择导入文件')
      return
    }
    setImporting(true)
    setImportError('')
    setImportResult(null)
    setImportProgress({ phase: 'uploading', percent: 0 })
    try {
      const result = await banWorkflowApi.importBannedIpsWithProgress(
        importFile,
        (p) => setImportProgress(p),
      )
      setImportResult(result)
      setImportProgress({ phase: 'done', percent: 100 })
      load()
      if (result.imported > 0) {
        toast.success(`已导入 ${result.imported} 条待同步记录，请勾选后同步安博通封禁`)
      } else {
        toast.warning(result.message || '没有可导入的记录，请查看失败原因')
      }
    } catch (err) {
      setImportError(err.message || '导入失败')
      setImportProgress((p) => ({ ...p, phase: 'error' }))
    } finally {
      setImporting(false)
    }
  }

  const doDownloadTemplate = async () => {
    try {
      await banWorkflowApi.downloadBannedIpTemplate()
    } catch (e) {
      toast.error(e.message || '下载模板失败')
    }
  }

  // 同步安博通封禁：先做资产匹配预览，再让用户确认
  const openSyncPreview = async (ids) => {
    const target = Array.from(new Set((ids || []).filter(Boolean)))
    if (!target.length) {
      toast.info('请先选择待同步的记录')
      return
    }
    if (target.length > 200) {
      toast.error('单次最多同步 200 条，请分批操作')
      return
    }
    // 请求序号：关闭弹窗或发起新请求后，旧响应不得再把弹窗重新打开
    const seq = syncPreviewSeq.current + 1
    syncPreviewSeq.current = seq
    setSyncPreview(null)
    setSyncPreviewLoading(true)
    try {
      const res = await banWorkflowApi.syncPreview(target)
      if (syncPreviewSeq.current !== seq) return
      setSyncPreview(res)
    } catch (e) {
      if (syncPreviewSeq.current === seq) toast.error(e.message || '资产匹配预览失败')
    } finally {
      if (syncPreviewSeq.current === seq) setSyncPreviewLoading(false)
    }
  }

  // 关闭预览：同时作废在途请求，避免响应回来后弹窗又弹出
  const closeSyncPreview = () => {
    syncPreviewSeq.current += 1
    setSyncPreview(null)
    setSyncPreviewLoading(false)
  }

  // 确认封禁：仅提交预览中可同步的记录（设备由后端按记录级「封堵设备」解析）
  const doConfirmSync = async () => {
    const ids = (syncPreview?.items || []).filter((it) => it.syncable).map((it) => it.id)
    if (!ids.length) {
      toast.warning('没有可同步的记录')
      return
    }
    setSyncSubmitting(true)
    try {
      const res = await banWorkflowApi.syncBans(ids)
      setSyncPreview(null)
      setSyncResult(res)
      setSelected([])
      load()
      if (res.success > 0) {
        toast.success(`已同步安博通封禁 ${res.success} 条`)
      } else {
        toast.warning('同步失败，请查看结果中的失败原因')
      }
    } catch (e) {
      toast.error(e.message || '同步安博通封禁失败')
    } finally {
      setSyncSubmitting(false)
    }
  }

  // 跨页选中记录：从缓存按 id 还原，当前页选中项直接用列表数据兜底
  const currentRecordsById = new Map(list.items.map((r) => [r.id, r]))
  const selectedRecords = selected
    .map((id) => selectedRecordCacheRef.current.get(id) || currentRecordsById.get(id))
    .filter(Boolean)
  const pendingSelected = selectedRecords.filter((r) => r.status === 'pending_sync')

  const columns = [
    {
      // 主键识别列冻结在左侧：超宽表格横向滚动时 IP 始终可见（勾选列宽 44px）
      key: 'ip', header: 'IP', width: '150px',
      sticky: 'left', stickyOffset: canEdit || canDelete ? 44 : 0,
      render: (r) => (
        <button className="font-mono text-xs font-medium text-foreground transition hover:text-primary" onClick={(e) => { e.stopPropagation(); openDetail(r.id) }}>
          {r.ip}
        </button>
      ),
    },
    { key: 'risk_level', header: '风险等级', width: '90px', render: (r) => <Badge variant={riskVariant(r.risk_level)}>{r.risk_level || '未知'}</Badge> },
    {
      key: 'ban_source', header: '封禁方式', width: '95px',
      render: (r) => <Badge variant={SOURCE_VARIANT[r.ban_source] || 'neutral'}>{r.ban_source_label || r.ban_source || '--'}</Badge>,
    },
    {
      key: 'ban_operator', header: '操作人', width: '100px',
      render: (r) => <span className="block max-w-[90px] truncate text-muted-foreground" title={r.ban_operator}>{r.ban_operator || '--'}</span>,
    },
    {
      key: 'ban_device', header: '封堵设备', width: '110px',
      render: (r) => <span className="block max-w-[100px] truncate text-muted-foreground" title={r.ban_device}>{r.ban_device || '--'}</span>,
    },
    { key: 'status', header: '当前状态', width: '95px', render: (r) => <Badge variant={STATUS_VARIANT[r.status] || 'neutral'}>{r.status_label}</Badge> },
    { key: 'ban_level', header: '封禁等级', width: '85px', render: (r) => <span>{LEVEL_LABELS[r.ban_level] || r.ban_level || '--'}</span> },
    {
      key: 'ban_duration', header: '封禁时长', width: '100px', numeric: true,
      render: (r) => (
        <span className="font-mono text-xs text-muted-foreground">
          {fmtDuration(r.ban_duration, r.is_permanent)}
        </span>
      ),
    },
    {
      key: 'reason', header: '封禁原因', width: '210px',
      render: (r) => <span className="block max-w-[200px] truncate text-muted-foreground" title={r.reason}>{r.reason || '--'}</span>,
    },
    {
      // 与导出字段对齐：归属地区为封禁台账必填项（无法识别时后端兜底「未知」）
      key: 'region', header: '归属地区', width: '140px',
      render: (r) => <span className="block max-w-[130px] truncate text-muted-foreground" title={r.region}>{r.region || '--'}</span>,
    },
    // 时间戳 / 数值列统一右对齐 + 等宽数字，便于垂直扫读比较
    { key: 'created_at', header: '开始封禁时间', width: '150px', numeric: true, render: (r) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(r.created_at)}</span> },
    { key: 'expire_time', header: '解封时间', width: '150px', numeric: true, render: (r) => <span className="font-mono text-xs text-muted-foreground">{r.is_permanent ? '永久' : fmtTime(r.expire_time)}</span> },
    {
      key: 'remaining', header: '剩余时长', width: '100px', numeric: true,
      render: (r) => (
        r.status === 'active'
          ? <span className={`font-mono text-xs ${r.remaining_ms != null && r.remaining_ms < 3600000 ? 'text-warning' : ''}`}>{r.is_permanent ? '永久' : fmtRemaining(r.remaining_ms)}</span>
          : <span className="text-muted-foreground">--</span>
      ),
    },
    { key: 'alert_count', header: '关联告警', width: '85px', numeric: true, render: (r) => <span className="tabular-nums">{r.alert_count}</span> },
    {
      // 与导出字段对齐：封禁工具记录（设备侧条目 ID，排查封禁状态时使用）
      key: 'record_id', header: '封禁工具记录', width: '150px',
      render: (r) => <span className="block max-w-[140px] truncate font-mono text-xs text-muted-foreground" title={r.record_id}>{r.record_id || '--'}</span>,
    },
    {
      // 操作列冻结在右侧：滚动浏览长行时操作按钮不被挤出视野
      key: 'actions', header: '操作', width: canEdit && canDelete ? '180px' : (canEdit || canDelete ? '150px' : '70px'),
      sticky: 'right',
      render: (r) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <button className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-primary" title="详情" onClick={() => openDetail(r.id)}>
            <Search className="h-4 w-4" />
          </button>
          {canEdit && r.status === 'pending_sync' && (
            <button
              className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-warning"
              title="同步安博通封禁（先预览资产匹配）"
              onClick={() => openSyncPreview([r.id])}
            >
              <ShieldCheck className="h-4 w-4" />
            </button>
          )}
          {canEdit && r.status === 'active' && (
            <button className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-success" title="解封" onClick={() => { setUnbanTarget(r); setUnbanReason('') }}>
              <LockOpen className="h-4 w-4" />
            </button>
          )}
          {canEdit && (
            <button className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-foreground" title="编辑原因/等级" onClick={() => openEdit(r)}>
              <Pencil className="h-4 w-4" />
            </button>
          )}
          {canDelete && (
            <button className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-destructive" title="删除封禁记录" onClick={() => doDelete(r)}>
              <Trash2 className="h-4 w-4" />
            </button>
          )}
        </div>
      ),
    },
  ]

  // 安博通黑名单面板列已随组件迁移至 pages/ban/AnbotongBlacklist.jsx

  const t = detail && detail.id ? detail : null

  // 主体内容（embedded 模式下直接渲染，不套页面容器）
  const content = (
    <>
      {/* 筛选区：常用条件常驻，高级条件折叠；查询按钮固定在尾部 */}
      <Card className="mb-4">
        <div className="space-y-3">
          <div className="flex flex-wrap items-end gap-2.5">
            <label className="flex flex-col gap-1">
              <span className="text-xs text-muted-foreground">封禁状态</span>
              <CompactSelect size="sm" className="w-[130px]" value={draftFilters.status} onChange={(e) => setDraft('status', e.target.value)}>
                <option value="">全部状态</option>
                {STATUS_OPTIONS.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
              </CompactSelect>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-muted-foreground">关键词</span>
              <SearchInput
                className="w-[240px]"
                placeholder="IP / 标识 / 原因 / 工单号"
                value={draftFilters.keyword}
                onChange={(v) => setDraft('keyword', v)}
                onClear={() => setDraft('keyword', '')}
                onKeyDown={(e) => { if (e.key === 'Enter') applyFilters() }}
              />
            </label>
            {/* 开始封禁时间范围：只选一个日期时按当天过滤；结束日期包含当天 */}
            <div className="flex flex-col gap-1">
              <span className="text-xs text-muted-foreground">开始封禁时间</span>
              <div className="flex items-center gap-1.5">
                <DatePicker
                  value={draftFilters.createdFrom}
                  placeholder="开始日期"
                  onChange={(e) => {
                    const v = e.target.value
                    setDraftFilters((prev) => ({
                      ...prev,
                      createdFrom: v,
                      createdTo: v && prev.createdTo && prev.createdTo < v ? '' : prev.createdTo,
                    }))
                  }}
                />
                <span className="text-xs text-muted-foreground">至</span>
                <DatePicker
                  value={draftFilters.createdTo}
                  placeholder="结束日期"
                  onChange={(e) => {
                    const v = e.target.value
                    setDraftFilters((prev) => ({
                      ...prev,
                      createdTo: v,
                      createdFrom: v && prev.createdFrom && prev.createdFrom > v ? '' : prev.createdFrom,
                    }))
                  }}
                />
              </div>
            </div>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <Button size="sm" variant="ghost" onClick={() => setMoreOpen((v) => !v)}>
                {moreOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                更多筛选
                {advancedActiveCount > 0 && (
                  <span className="ml-0.5 rounded-full bg-primary/15 px-1.5 text-[11px] font-medium text-primary">
                    {advancedActiveCount}
                  </span>
                )}
              </Button>
              {(hasActiveFilters || hasDraftFilters) && (
                <Button size="sm" variant="ghost" onClick={resetFilters}>
                  <RotateCcw className="h-3.5 w-3.5" /> 重置
                </Button>
              )}
              <Button size="sm" variant="primary" onClick={applyFilters} loading={loading}>
                <Search className="h-3.5 w-3.5" /> 查询
              </Button>
            </div>
          </div>

          {moreOpen && (
            <div className="grid grid-cols-1 gap-3 border-t border-border pt-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
              <label className="flex flex-col gap-1">
                <span className="text-xs text-muted-foreground">封禁方式</span>
                <CompactSelect size="sm" value={draftFilters.banSource} onChange={(e) => setDraft('banSource', e.target.value)}>
                  <option value="">全部方式</option>
                  {SOURCE_OPTIONS.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
                </CompactSelect>
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-muted-foreground">封禁等级</span>
                <CompactSelect size="sm" value={draftFilters.banLevel} onChange={(e) => setDraft('banLevel', e.target.value)}>
                  <option value="">全部等级</option>
                  {LEVEL_OPTIONS.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
                </CompactSelect>
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-muted-foreground">封堵设备</span>
                <SearchInput
                  placeholder="输入设备名称"
                  value={draftFilters.banDevice}
                  onChange={(v) => setDraft('banDevice', v)}
                  onClear={() => setDraft('banDevice', '')}
                  onKeyDown={(e) => { if (e.key === 'Enter') applyFilters() }}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-muted-foreground">操作人</span>
                <SearchInput
                  placeholder="输入封禁/解封操作人"
                  value={draftFilters.operator}
                  onChange={(v) => setDraft('operator', v)}
                  onClear={() => setDraft('operator', '')}
                  onKeyDown={(e) => { if (e.key === 'Enter') applyFilters() }}
                />
              </label>
              {/* 解封时间范围：与开始封禁时间独立筛选；永久封禁（无解封时间）不参与 */}
              <div className="flex flex-col gap-1 sm:col-span-2" title="永久封禁不参与解封时间筛选">
                <span className="text-xs text-muted-foreground">解封时间</span>
                <div className="flex items-center gap-1.5">
                  <DatePicker
                    value={draftFilters.expireFrom}
                    placeholder="开始日期"
                    onChange={(e) => {
                      const v = e.target.value
                      setDraftFilters((prev) => ({
                        ...prev,
                        expireFrom: v,
                        expireTo: v && prev.expireTo && prev.expireTo < v ? '' : prev.expireTo,
                      }))
                    }}
                  />
                  <span className="text-xs text-muted-foreground">至</span>
                  <DatePicker
                    value={draftFilters.expireTo}
                    placeholder="结束日期"
                    onChange={(e) => {
                      const v = e.target.value
                      setDraftFilters((prev) => ({
                        ...prev,
                        expireTo: v,
                        expireFrom: v && prev.expireFrom && prev.expireFrom > v ? '' : prev.expireFrom,
                      }))
                    }}
                  />
                </div>
              </div>
            </div>
          )}
        </div>
      </Card>

      {/* 操作栏：总数/批量操作 + 常用操作 */}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {selected.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-primary/40 bg-primary/5 px-3 py-2">
            <span className="text-xs text-muted-foreground">
              已选 <span className="font-medium text-primary">{selected.length}</span> 项
              {pendingSelected.length > 0 && (
                <>，其中待同步 <span className="font-medium text-warning">{pendingSelected.length}</span> 条</>
              )}
            </span>
            {canEdit && pendingSelected.length > 0 && (
              <Button size="sm" variant="primary" onClick={() => openSyncPreview(pendingSelected.map((r) => r.id))}>
                <ShieldCheck className="h-3.5 w-3.5" /> 同步安博通封禁（{pendingSelected.length}）
              </Button>
            )}
            {canDelete && (
              <Button size="sm" variant="danger" loading={batchDeleteBusy} onClick={doBatchDelete}>
                <Trash2 className="h-3.5 w-3.5" /> 批量删除（{selected.length}）
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setSelected([])}>取消选择</Button>
          </div>
        ) : (
          <span className="text-xs text-muted-foreground">
            共 <span className="font-medium tabular-nums text-foreground">{list.total}</span> 条记录
          </span>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {canEdit && (
            <Button size="sm" variant="primary" onClick={openManualBan}>
              <Plus className="h-3.5 w-3.5" /> 手动封禁
            </Button>
          )}
          {canImport && (
            <Button size="sm" variant="ghost" onClick={openImport}>
              <Upload className="h-3.5 w-3.5" /> 导入
            </Button>
          )}
          {canExport && (
            <Button size="sm" variant="ghost" onClick={openExport} loading={exporting}>
              <Download className="h-3.5 w-3.5" /> 导出
            </Button>
          )}
          {embedded && (
            <Button size="sm" variant="secondary" onClick={load}>
              <RotateCw className="h-3.5 w-3.5" /> 刷新
            </Button>
          )}
        </div>
      </div>

      {/* 封禁表格 */}
      <Card className="p-0" bodyClassName="p-0">
        <DataTable
          columns={columns}
          data={list.items}
          loading={loading}
          rowKey="id"
          selectable={canEdit || canDelete}
          selectedKeys={selected}
          onSelectChange={setSelected}
          onRowClick={(r) => openDetail(r.id)}
          emptyText="暂无封禁记录"
          emptyDescription="工作流自动封禁、审批通过或导入的 IP 将出现在这里；导入记录需手动同步安博通封禁"
          emptyIcon={Inbox}
          emptyAction={hasActiveFilters ? (
            <Button size="sm" variant="ghost" onClick={resetFilters}>清除筛选条件</Button>
          ) : canEdit ? (
            <Button size="sm" variant="primary" onClick={openManualBan}>
              <Plus className="h-3.5 w-3.5" /> 手动发起封禁
            </Button>
          ) : undefined}
        />
        <div className="px-4">
          <Pagination page={page} pageSize={pageSize} total={list.total} onPageChange={setPage}
            onPageSizeChange={(s) => { setPageSize(s); setPage(1) }} pageSizeOptions={[10, 20, 50, 100]} />
        </div>
      </Card>

      {/* 详情抽屉：侧边滑出保留列表上下文（筛选/翻页状态不丢失），内容按信息亲密度分区 */}
      <Drawer
        open={!!detail}
        width="w-[680px]"
        title={t ? `封禁记录 #${t.id} · ${t.ip}` : '封禁详情'}
        onClose={() => setDetail(null)}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setDetail(null)}>关闭</Button>
            {canEdit && t?.status === 'pending_sync' && (
              <Button variant="primary" onClick={() => { const id = t.id; setDetail(null); openSyncPreview([id]) }}>
                <ShieldCheck className="h-4 w-4" /> 同步安博通封禁
              </Button>
            )}
          </>
        )}
      >
        {detailLoading || !t ? (
          <div className="flex items-center justify-center py-16 text-muted-foreground"><Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中…</div>
        ) : (
          <div className="space-y-4">
            {/* 基本信息：Label 弱化 / Value 强化，3 列自适应栅格 */}
            <section>
              <div className="mb-2 text-xs font-semibold text-muted-foreground">基本信息</div>
              <div className="grid grid-cols-2 gap-x-6 gap-y-2.5 rounded-lg border border-border bg-muted/50 p-3.5 text-sm lg:grid-cols-3">
                <div><span className="text-muted-foreground">状态：</span><Badge variant={STATUS_VARIANT[t.status] || 'neutral'}>{t.status_label}</Badge></div>
                <div><span className="text-muted-foreground">封禁方式：</span><Badge variant={SOURCE_VARIANT[t.ban_source] || 'neutral'}>{t.ban_source_label || t.ban_source || '--'}</Badge></div>
                <div><span className="text-muted-foreground">封禁操作人：</span><span className="font-medium text-foreground">{t.ban_operator || '--'}</span></div>
                <div><span className="text-muted-foreground">风险等级：</span><Badge variant={riskVariant(t.risk_level)}>{t.risk_level || '未知'}</Badge></div>
                <div><span className="text-muted-foreground">封禁等级：</span><span className="font-medium text-foreground">{LEVEL_LABELS[t.ban_level] || t.ban_level || '--'}</span></div>
                <div><span className="text-muted-foreground">封禁时长：</span><span className="font-medium text-foreground">{fmtDuration(t.ban_duration, t.is_permanent)}</span></div>
                <div><span className="text-muted-foreground">剩余时长：</span><span className="font-medium text-foreground">{t.is_permanent ? '永久' : fmtRemaining(t.remaining_ms)}</span></div>
                <div><span className="text-muted-foreground">归属地区：</span><span className="font-medium text-foreground">{t.region || '--'}</span></div>
                <div><span className="text-muted-foreground">开始封禁时间：</span><span className="font-mono text-xs text-foreground">{fmtTime(t.created_at)}</span></div>
                <div><span className="text-muted-foreground">解封时间：</span><span className="font-mono text-xs text-foreground">{t.is_permanent ? '永久' : fmtTime(t.expire_time)}</span></div>
                <div><span className="text-muted-foreground">封堵设备：</span><span className="font-medium text-foreground">{t.ban_device || '--'}</span></div>
                {t.ticket_id && (
                  <div>
                    <span className="text-muted-foreground">来源工单：</span>
                    <button
                      className="inline-flex items-center gap-1 text-primary transition hover:underline"
                      onClick={() => {
                        if (!guardNavPermission('ticket', 'view', '工单详情')) return
                        setDetail(null) // 先关详情抽屉再跳转，保证点击必有反馈
                        navigate(`/tickets/${t.ticket_id}`)
                      }}
                    >
                      <ExternalLink className="h-3 w-3" /> {t.ticket_no || `#${t.ticket_id}`}
                    </button>
                  </div>
                )}
                <div><span className="text-muted-foreground">封禁工具记录：</span><span className="font-mono text-xs text-foreground">{t.record_id || '--'}</span></div>
                {t.unban_time && <div><span className="text-muted-foreground">解封时间：</span><span className="font-mono text-xs text-foreground">{fmtTime(t.unban_time)}</span></div>}
                {t.unban_operator && <div><span className="text-muted-foreground">解封操作人：</span><span className="font-medium text-foreground">{t.unban_operator}</span></div>}
              </div>
            </section>

            {/* 封禁 / 解封原因 */}
            {(t.reason || t.unban_reason) && (
              <section className="space-y-2">
                {t.reason && (
                  <div className="rounded-lg border border-border bg-muted/50 px-3 py-2 text-sm">
                    <span className="text-muted-foreground">封禁原因：</span><span className="text-foreground">{t.reason}</span>
                  </div>
                )}
                {t.unban_reason && (
                  <div className="rounded-lg border border-border bg-muted/50 px-3 py-2 text-sm">
                    <span className="text-muted-foreground">解封原因：</span><span className="text-foreground">{t.unban_reason}</span>
                  </div>
                )}
              </section>
            )}

            {/* 研判与审批 */}
            {(t.agent_decision || t.approval_ticket) && (
              <section>
                <div className="mb-2 text-xs font-semibold text-muted-foreground">研判与审批</div>
                <div className="grid gap-3">
                  <DetailSection title="智能体研判结论" data={t.agent_decision} maxH="max-h-[28rem]" />
                  <DetailSection title="审批记录" data={t.approval_ticket ? {
                    状态: t.approval_ticket.status_label,
                    审批人: t.approval_ticket.approver || '--',
                    意见: t.approval_ticket.approval_comment || '--',
                    时间: fmtTime(t.approval_ticket.approved_at),
                    建议方案: t.approval_ticket.ban_plan,
                  } : null} />
                </div>
              </section>
            )}

            {/* 关联告警 */}
            <section>
              <div className="mb-2 flex items-center justify-between">
                <span className="text-xs font-semibold text-muted-foreground">关联告警（{t.related_alerts?.length || 0}）</span>
                <button
                  className="flex items-center gap-1 text-xs text-primary transition hover:underline"
                  onClick={() => { if (!guardNavPermission('alert', 'view', '安全告警分析')) return; navigate(`/alerts?keyword=${encodeURIComponent(t.ip)}`) }}
                >
                  <ExternalLink className="h-3 w-3" /> 跳转安全告警分析
                </button>
              </div>
              {(t.related_alerts || []).length === 0 ? (
                <div className="rounded-lg border border-border bg-muted/50 py-6 text-center text-sm text-muted-foreground">暂无关联告警</div>
              ) : (
                <div className="max-h-56 space-y-1.5 overflow-y-auto">
                  {t.related_alerts.map((a) => (
                    <div key={a.id} className="flex items-center gap-3 rounded-lg border border-border bg-card px-3 py-2 text-sm">
                      <Badge variant={riskVariant(a.risk_level_name)}>{a.risk_level_name || '未知'}</Badge>
                      <span className="min-w-0 flex-1 truncate" title={a.alert_name}>{a.alert_name || '--'}</span>
                      <span className="shrink-0 font-mono text-xs text-muted-foreground">{fmtTime(a.occur_timestamp)}</span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        )}
      </Drawer>

      {/* 解封二次确认 */}
      <Modal
        open={!!unbanTarget}
        title={`解封 IP ${unbanTarget?.ip || ''}`}
        onClose={() => { setUnbanTarget(null); setUnbanReason('') }}
        footer={(
          <>
            <Button variant="ghost" onClick={() => { setUnbanTarget(null); setUnbanReason('') }}>取消</Button>
            <Button variant="primary" loading={submitting} onClick={doUnban}>
              <ShieldBan className="h-4 w-4" /> 确认解封
            </Button>
          </>
        )}
      >
        <div className="space-y-3 text-sm">
          <div>解封后该 IP 恢复访问；已下发设备的记录会先联动设备移除黑名单条目（失败则保留生效中），操作将记录操作人与时间（<span className="text-destructive">原因必填</span>）。</div>
          <AutoGrowTextarea
            className={`${inputBaseCls} min-h-[72px] w-full`}
            placeholder="解封原因（必填，如：误报、业务需要、白名单申请等）"
            value={unbanReason}
            onChange={(e) => setUnbanReason(e.target.value)}
          />
        </div>
      </Modal>

      {/* 编辑封禁记录：仅修改原因/等级台账元数据，不影响设备侧封禁 */}
      <Modal
        open={!!editTarget}
        title={`编辑封禁记录 ${editTarget?.ip || ''}`}
        onClose={() => { if (!editSaving) setEditTarget(null) }}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setEditTarget(null)} disabled={editSaving}>取消</Button>
            <Button variant="primary" loading={editSaving} onClick={saveEdit}>保存</Button>
          </>
        )}
      >
        <div className="space-y-3 text-sm">
          <div className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            仅修改平台台账中的封禁原因与等级，不改变设备侧封禁状态与到期时间。
          </div>
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">封禁等级</span>
            <CompactSelect
              value={editForm.banLevel}
              onChange={(e) => setEditForm((f) => ({ ...f, banLevel: e.target.value }))}
            >
              {LEVEL_OPTIONS.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
            </CompactSelect>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">封禁原因</span>
            <AutoGrowTextarea
              className={`${inputBaseCls} min-h-[96px] w-full`}
              placeholder="填写封禁原因/备注"
              value={editForm.reason}
              onChange={(e) => setEditForm((f) => ({ ...f, reason: e.target.value }))}
            />
          </label>
        </div>
      </Modal>

      {/* 手动封禁表单：按「封禁目标 → 封禁策略 → 原因与备注」分区；必填项红 * 标识；提交中锁死取消出口。
          黑名单预检 / 资产匹配 / 安博通白名单匹配三路并行预检，有命中时右侧内嵌面板展示
          （同「发起工单」的相似工单推荐形式），弹窗按展开面板数量同步加宽 */}
      <Modal
        open={manualOpen}
        title="手动发起封禁"
        maxWidth={manualMaxWidth}
        onClose={() => { if (!manualSubmitting) setManualOpen(false) }}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setManualOpen(false)} disabled={manualSubmitting}>取消</Button>
            <Button variant="primary" loading={manualSubmitting} onClick={doManualBan}>
              <ShieldBan className="h-4 w-4" /> 下发封禁
            </Button>
          </>
        )}
      >
        <div className="flex min-h-0 flex-1 items-start gap-4">
        <div className="min-w-0 flex-1 space-y-4 py-2 text-sm">
          {/* 封禁目标 */}
          <div>
            <label className="mb-1 block text-xs font-medium text-muted-foreground">
              目标 IP / CIDR / 范围 / 域名 <span className="text-destructive">*</span>
              <span className="ml-1.5 font-normal text-muted-foreground/70">可多值，逗号分隔，最多 20 个</span>
            </label>
            <input
              className={`${inputBaseCls} h-[38px] w-full font-mono${manualIpTouched && manualIpError ? ' !border-destructive ring-1 ring-destructive' : ''}`}
              placeholder="如 203.0.113.50, 10.0.0.0/8, 1.2.3.4-1.2.3.20, evil.com"
              value={manualForm.ip}
              onChange={(e) => setManualForm((f) => ({ ...f, ip: e.target.value }))}
              onBlur={() => setManualIpTouched(true)}
            />
            {manualIpTouched && manualIpError && (
              <div className="mt-1 text-xs text-destructive">{manualIpError}</div>
            )}
            {/* IP 预检弱提示：查询中 / 命中但面板被收起（点击展开，同相似工单）/ 均未命中（不滑出面板） */}
            {manualOpen && dupCheck.loading && (
              <div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" /> 正在查询设备黑名单…
              </div>
            )}
            {manualOpen && !dupCheck.loading && dupFound.length > 0 && dupHidden && (
              <button
                type="button"
                onClick={() => setDupHidden(false)}
                className="mt-1 flex items-center gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/5 px-2.5 py-1.5 text-xs font-medium text-foreground transition hover:border-amber-500/50"
                title="展开右侧 IP 封禁状态预检面板">
                <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
                IP 预检 · {dupFound.length} 个 IP 已在黑名单中（点击展开）
              </button>
            )}
            {manualOpen && !dupCheck.loading && dupFound.length > 0 && !dupHidden && (
              <div className="mt-1 flex items-center gap-1 text-xs text-amber-600">
                <AlertTriangle className="h-3 w-3 shrink-0" />
                {dupFound.length} 个 IP 已在设备黑名单中，详情见右侧
              </div>
            )}
            {manualOpen && !dupCheck.loading && dupCheck.results.length > 0 && dupFound.length === 0 && dupQueryErrors.length === 0 && (
              <div className="mt-1 text-xs text-muted-foreground">
                已查询 {dupCheck.results.length} 个 IP，均不在设备黑名单中
              </div>
            )}
            {/* 资产匹配弱提示：查询中 / 命中但面板被收起（点击展开）/ 命中详情见右侧 /
                空结果（两数据源均未找到）/ 查询失败（不阻断封禁流程） */}
            {manualOpen && assetCheck.loading && (
              <div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" /> 正在匹配资产（资产发现 + 资产清单）…
              </div>
            )}
            {manualOpen && !assetCheck.loading && assetMatched.length > 0 && assetHidden && (
              <button
                type="button"
                onClick={() => setAssetHidden(false)}
                className="mt-1 flex items-center gap-1.5 rounded-md border border-info/30 bg-info/5 px-2.5 py-1.5 text-xs font-medium text-foreground transition hover:border-info/50"
                title="展开右侧资产匹配面板">
                <Database className="h-3.5 w-3.5 text-info" />
                资产匹配 · {assetMatched.length} 个 IP 命中资产（点击展开）
              </button>
            )}
            {manualOpen && !assetCheck.loading && assetMatched.length > 0 && !assetHidden && (
              <div className="mt-1 flex items-center gap-1 text-xs text-info">
                <Database className="h-3 w-3 shrink-0" />
                {assetMatched.length} 个 IP 匹配到资产，详情见右侧
              </div>
            )}
            {manualOpen && !assetCheck.loading && assetCheck.items.length > 0 && assetMatched.length === 0 && (
              <div className="mt-1 text-xs text-muted-foreground">
                已匹配 {assetCheck.items.length} 个 IP，资产发现与资产清单中均未找到相关资产
              </div>
            )}
            {manualOpen && !assetCheck.loading && assetCheck.error && (
              <div className="mt-1 text-xs text-muted-foreground">
                资产匹配暂不可用：{assetCheck.error}（不影响封禁提交）
              </div>
            )}
            {/* 安博通白名单弱提示：查询中 / 命中但面板被收起（点击展开）/ 命中详情见右侧 /
                空结果 / 查询失败（不阻断封禁流程） */}
            {manualOpen && whitelistCheck.loading && (
              <div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" /> 正在匹配安博通白名单…
              </div>
            )}
            {manualOpen && !whitelistCheck.loading && whitelistMatched.length > 0 && whitelistHidden && (
              <button
                type="button"
                onClick={() => setWhitelistHidden(false)}
                className="mt-1 flex items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/5 px-2.5 py-1.5 text-xs font-medium text-foreground transition hover:border-emerald-500/50"
                title="展开右侧安博通白名单匹配面板">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-500" />
                白名单匹配 · {whitelistMatched.length} 个目标命中安博通白名单（点击展开）
              </button>
            )}
            {manualOpen && !whitelistCheck.loading && whitelistMatched.length > 0 && !whitelistHidden && (
              <div className="mt-1 flex items-center gap-1 text-xs text-emerald-600">
                <ShieldCheck className="h-3 w-3 shrink-0" />
                {whitelistMatched.length} 个目标命中安博通白名单，详情见右侧
              </div>
            )}
            {manualOpen && !whitelistCheck.loading && whitelistCheck.items.length > 0 && whitelistMatched.length === 0 && !whitelistCheck.error && (
              <div className="mt-1 text-xs text-muted-foreground">
                已匹配 {whitelistCheck.items.length} 个目标，均未命中安博通白名单
              </div>
            )}
            {manualOpen && !whitelistCheck.loading && whitelistCheck.error && (
              <div className="mt-1 text-xs text-muted-foreground">
                白名单匹配暂不可用：{whitelistCheck.error}（不影响封禁提交）
              </div>
            )}
          </div>

          {/* 封禁策略：等级 + 时长 + 永久开关 */}
          <div className="space-y-3 rounded-lg border border-border p-3.5">
            <div className="text-xs font-semibold text-muted-foreground">封禁策略</div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-xs text-muted-foreground">封禁等级</label>
                <CompactSelect
                  block
                  size="lg"
                  value={manualForm.ban_level}
                  onChange={(e) => setManualForm((f) => ({ ...f, ban_level: e.target.value }))}
                >
                  {Object.entries(LEVEL_LABELS).map(([v, label]) => (
                    <option key={v} value={v}>{label}</option>
                  ))}
                </CompactSelect>
              </div>
              <div>
                <label className={`mb-1 block text-xs ${manualForm.is_permanent ? 'text-muted-foreground/50' : 'text-muted-foreground'}`}>封禁时长（天）</label>
                <input
                  type="number"
                  min="0.0001"
                  max={MAX_BAN_DAYS}
                  step="0.5"
                  className={`${inputBaseCls} h-[38px] w-full ${manualForm.is_permanent ? 'opacity-50' : ''}`}
                  disabled={manualForm.is_permanent}
                  value={manualForm.ban_duration_days}
                  onChange={(e) => setManualForm((f) => ({ ...f, ban_duration_days: e.target.value }))}
                />
                {/* 快捷天数（点击填入，仍可手动输入任意天数/小数） */}
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {DURATION_PRESETS.map((d) => (
                    <button
                      key={d}
                      type="button"
                      disabled={manualForm.is_permanent}
                      onClick={() => setManualForm((f) => ({ ...f, ban_duration_days: String(d) }))}
                      className={`rounded-md border px-2 py-1 text-xs transition disabled:opacity-50 ${
                        Number(manualForm.ban_duration_days) === d
                          ? 'border-primary/60 bg-primary/10 font-medium text-primary'
                          : 'border-border text-muted-foreground hover:bg-accent'
                      }`}
                    >
                      {d}天
                    </button>
                  ))}
                </div>
                {!manualForm.is_permanent && (
                  <div className="mt-1 text-xs text-muted-foreground">支持小数：0.5 天 = 12 小时；最长 30 天，更长请选永久</div>
                )}
              </div>
            </div>
            <label
              className={`flex cursor-pointer items-center gap-2.5 rounded-lg border px-3 py-2 transition ${
                manualForm.is_permanent ? 'border-primary/50 bg-primary/5' : 'border-border hover:bg-accent'
              }`}
            >
              <input
                type="checkbox"
                className="h-4 w-4 accent-primary"
                checked={manualForm.is_permanent}
                onChange={(e) => setManualForm((f) => ({ ...f, is_permanent: e.target.checked }))}
              />
              <span className="text-foreground">
                永久封禁
                <span className="ml-1.5 text-xs text-muted-foreground">不自动解封，后续需手动解封并填写原因</span>
              </span>
            </label>
          </div>

          {/* 原因与备注 */}
          <div>
            <label className="mb-1 block text-xs font-medium text-muted-foreground">
              封禁原因 <span className="text-destructive">*</span>
            </label>
            <AutoGrowTextarea
              className={`${inputBaseCls} min-h-[72px] w-full${manualReasonTouched && manualReasonError ? ' !border-destructive ring-1 ring-destructive' : ''}`}
              placeholder="如：威胁情报确认恶意IP、人工研判攻击源等"
              value={manualForm.reason}
              onChange={(e) => setManualForm((f) => ({ ...f, reason: e.target.value }))}
              onBlur={() => setManualReasonTouched(true)}
            />
            {manualReasonTouched && manualReasonError && (
              <div className="mt-1 text-xs text-destructive">{manualReasonError}</div>
            )}
          </div>
          <div>
            <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <label className="text-xs text-muted-foreground">归属地区（可选）</label>
              {regionAuto.loading && (
                <span className="flex items-center gap-1 text-xs text-muted-foreground">
                  <Loader2 className="h-3 w-3 animate-spin" /> 正在查询 IP 地址库…
                </span>
              )}
              {!regionAuto.loading && regionAuto.region && !regionTouched && (
                <span className="text-xs text-emerald-600">
                  已按 IP 地址库自动识别{regionAuto.label ? `（${regionAuto.label}）` : ''}
                </span>
              )}
              {!regionAuto.loading && regionTouched && manualForm.region.trim() && (
                <span className="text-xs text-muted-foreground">已手动填写，不再自动覆盖</span>
              )}
            </div>
            <input
              className={`${inputBaseCls} h-[38px] w-full`}
              placeholder="输入 IP 后自动识别，也可手动填写（如 美国 / 中国上海）"
              value={manualForm.region}
              onChange={(e) => {
                setRegionTouched(true)
                setManualForm((f) => ({ ...f, region: e.target.value }))
              }}
            />
            {!regionAuto.loading && !regionTouched && regionAuto.mixed && regionAuto.region && (
              <div className="mt-1 text-xs text-muted-foreground">
                多个目标归属地区不一致，已汇总展示；保存时按每个 IP 分别记录归属地区
              </div>
            )}
            {!regionAuto.loading && !regionTouched && regionAuto.checked && !regionAuto.region && (
              <div className="mt-1 text-xs text-muted-foreground">
                {regionAuto.mixed ? '多个目标归属地区不一致，请手动填写' : 'IP 地址库未匹配到归属地区'}
              </div>
            )}
            {!regionAuto.loading && regionAuto.error && !regionTouched && (
              <div className="mt-1 text-xs text-muted-foreground">
                IP 地址库查询失败：{regionAuto.error}（不影响封禁提交）
              </div>
            )}
          </div>
          <div className="flex items-start gap-1.5 rounded-lg border border-border bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>提交后立即通过默认「安博通阻断器」下发设备封禁，目标支持 IP / CIDR / 范围 / 域名（多值拆分逐个下发），记录标记为「手动封禁」；非永久封禁到期由定时任务联动设备自动解封。</span>
          </div>
        </div>
        {/* IP 封禁状态预检面板：有命中且未收起时柔和浮现（弹窗先平滑展宽，面板随后淡入轻滑入） */}
        {showDupPanel && (
          <aside className="panel-enter-soft sticky top-0 h-fit w-80 shrink-0 self-start overflow-hidden rounded-md border border-amber-500/30 bg-amber-500/[0.04]">
            <div className="flex items-center gap-1.5 border-b border-amber-500/20 px-3 py-2">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-500" />
              <span className="text-xs font-medium text-foreground">IP 封禁状态预检</span>
              <span className="text-xs tabular-nums text-muted-foreground">命中 {dupFound.length}/{dupCheck.results.length}</span>
              <button type="button" onClick={() => setDupHidden(true)}
                className="ml-auto rounded p-0.5 text-muted-foreground transition hover:bg-secondary hover:text-foreground"
                title="收起 IP 封禁状态预检面板（IP 变化后有新命中会重新滑出）">
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div data-allow-scroll className="max-h-[62vh] space-y-2 overflow-y-auto overscroll-contain p-2.5">
              {/* 命中条目详情（设备返回的全部字段） */}
              {dupFound.map((r) => (
                <div key={r.ip} className="rounded-md border border-border bg-card p-2.5">
                  <div className="mb-1.5 flex items-center gap-1.5">
                    <span className="font-mono text-xs font-semibold text-foreground">{r.ip}</span>
                    <span className="ml-auto"><Badge variant="danger">已在封禁中</Badge></span>
                  </div>
                  <dl className="space-y-1">
                    {[
                      ['封禁原因', r.entry?.reason],
                      ['生效时间', r.entry?.effectTime],
                      ['封禁时长', fmtDeviceDuration(r.entry?.age)],
                      ['剩余时长', fmtDeviceDuration(r.entry?.leftTime)],
                      ['策略组', r.entry?.policy_group_name],
                      ['状态', r.entry?.state],
                      ['启用', (r.entry?.enable === 1 || r.entry?.enable === '1') ? '启用' : '停用'],
                      ['命中次数', r.entry?.hit_num],
                    ].map(([label, value]) => (
                      <div key={label} className="flex items-center justify-between gap-2">
                        <dt className="shrink-0 text-xs text-muted-foreground">{label}</dt>
                        <dd className="min-w-0 truncate font-mono text-xs text-foreground" title={String(value ?? '')}>
                          {value == null || value === '' ? '--' : String(value)}
                        </dd>
                      </div>
                    ))}
                  </dl>
                  {r.device?.name && (
                    <div className="mt-1.5 border-t border-border pt-1.5 text-xs text-muted-foreground">封堵设备：{r.device.name}</div>
                  )}
                </div>
              ))}
              {/* 查询失败 / 未命中列表：确认知晓「哪些可以封」 */}
              {dupQueryErrors.length > 0 && (
                <div className="rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-2 text-xs text-destructive">
                  {dupQueryErrors.map((r) => `${r.ip}：${r.error}`).join('；')}
                </div>
              )}
              {dupMissed.length > 0 && (
                <div className="px-0.5 text-xs text-muted-foreground">未在黑名单中：{dupMissed.join('、')}</div>
              )}
            </div>
            <div className="border-t border-amber-500/20 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
              预检仅对单 IP / 域名精确查询设备黑名单，CIDR / 范围不做预检{dupCheck.fetchedAt && `；更新于 ${fmtTime(dupCheck.fetchedAt)}`}
            </div>
          </aside>
        )}
        {/* 资产匹配面板：有命中且未收起时柔和浮现（形式同黑名单预检面板：
            弹窗先平滑展宽，面板随后淡入轻滑入）；双数据源并行查询结果并列展示 */}
        {showAssetPanel && (
          <aside className="panel-enter-soft sticky top-0 h-fit w-80 shrink-0 self-start overflow-hidden rounded-md border border-info/30 bg-info/[0.04]">
            <div className="flex items-center gap-1.5 border-b border-info/20 px-3 py-2">
              <Database className="h-3.5 w-3.5 shrink-0 text-info" />
              <span className="text-xs font-medium text-foreground">资产匹配（双数据源）</span>
              <span className="text-xs tabular-nums text-muted-foreground">命中 {assetMatched.length}/{assetCheck.items.length}</span>
              <button type="button" onClick={() => setAssetHidden(true)}
                className="ml-auto rounded p-0.5 text-muted-foreground transition hover:bg-secondary hover:text-foreground"
                title="收起资产匹配面板（IP 变化后有新命中会重新滑出）">
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div data-allow-scroll className="max-h-[62vh] space-y-2 overflow-y-auto overscroll-contain p-2.5">
              {/* 命中 IP 卡片：逐来源展示（资产发现优先、其次资产清单，与安全上下文口径一致） */}
              {assetMatched.map((it) => (
                <div key={it.ip} className="rounded-md border border-border bg-card p-2.5">
                  <div className="mb-1.5 flex items-center gap-1.5">
                    <span className="font-mono text-xs font-semibold text-foreground">{it.ip}</span>
                    <span className="ml-auto"><Badge variant="info">已匹配资产</Badge></span>
                  </div>
                  <div className="space-y-1.5">
                    {(it.assets || []).map((a, i) => (
                      <div key={i} className="rounded border border-border/60 bg-background/60 p-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant="info">{a.source_label || (a.source === 'asset_discovery' ? '资产发现' : '资产清单')}</Badge>
                          <span className="min-w-0 break-all text-xs font-medium text-foreground">{a.asset_name || '--'}</span>
                        </div>
                        {Object.keys(a.details || {}).length > 0 && (
                          <div className="mt-1 space-y-0.5">
                            {Object.entries(a.details).slice(0, 6).map(([k, v]) => (
                              <div key={k} className="flex min-w-0 items-start gap-1 text-xs">
                                <span className="shrink-0 text-muted-foreground">{ASSET_DETAIL_LABELS[k] || k}</span>
                                <span className="min-w-0 break-all text-foreground">{v}</span>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
              {/* 单 IP 匹配异常 / 未命中列表：确认知晓「哪些 IP 没有资产信息」 */}
              {assetQueryErrors.length > 0 && (
                <div className="rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-2 text-xs text-destructive">
                  {assetQueryErrors.map((it) => `${it.ip}：${it.error}`).join('；')}
                </div>
              )}
              {assetMissedIps.length > 0 && (
                <div className="px-0.5 text-xs text-muted-foreground">未匹配到资产：{assetMissedIps.join('、')}</div>
              )}
            </div>
            <div className="border-t border-info/20 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
              同时查询资产发现与资产清单（发现优先）；CIDR / 范围 / 域名不做资产匹配{assetCheck.fetchedAt && `；更新于 ${fmtTime(assetCheck.fetchedAt)}`}
            </div>
          </aside>
        )}
        {/* 安博通白名单匹配面板：有命中且未收起时柔和浮现（形式同黑名单 / 资产匹配面板）。
            展示设备全局白名单完整字段；CIDR / 范围目标会列出网段内命中的全部白名单条目 */}
        {showWhitelistPanel && (
          <aside className="panel-enter-soft sticky top-0 h-fit w-80 shrink-0 self-start overflow-hidden rounded-md border border-emerald-500/30 bg-emerald-500/[0.04]">
            <div className="flex items-center gap-1.5 border-b border-emerald-500/20 px-3 py-2">
              <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-500" />
              <span className="text-xs font-medium text-foreground">安博通白名单匹配</span>
              <span className="text-xs tabular-nums text-muted-foreground">命中 {whitelistMatched.length}/{whitelistCheck.items.length}</span>
              <button type="button" onClick={() => setWhitelistHidden(true)}
                className="ml-auto rounded p-0.5 text-muted-foreground transition hover:bg-secondary hover:text-foreground"
                title="收起白名单匹配面板（目标变化后有新命中会重新滑出）">
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div data-allow-scroll className="max-h-[62vh] space-y-2 overflow-y-auto overscroll-contain p-2.5">
              {/* 命中目标卡片：精确命中 / 网段包含，逐条展示白名单完整信息 */}
              {whitelistMatched.map((it) => (
                <div key={it.target} className="rounded-md border border-border bg-card p-2.5">
                  <div className="mb-1.5 flex items-center gap-1.5">
                    <span className="min-w-0 truncate font-mono text-xs font-semibold text-foreground" title={it.target}>{it.target}</span>
                    <span className="ml-auto shrink-0">
                      <Badge variant="success">{it.match_type === 'contained' ? '网段包含' : '精确命中'}</Badge>
                    </span>
                  </div>
                  <div className="space-y-1.5">
                    {(it.entries || []).map((entry, idx) => (
                      <div key={`${entry.wlist}-${idx}`} className="rounded border border-emerald-500/20 bg-emerald-500/[0.03] p-2">
                        <div className="mb-1 flex items-center gap-1.5">
                          <span className="min-w-0 truncate font-mono text-xs font-medium text-foreground" title={entry.wlist}>{entry.wlist}</span>
                          <span className="ml-auto shrink-0">
                            <Badge variant={(entry.enable === 1 || entry.enable === '1') ? 'success' : 'neutral'}>
                              {(entry.enable === 1 || entry.enable === '1') ? '启用' : '停用'}
                            </Badge>
                          </span>
                        </div>
                        <dl className="space-y-1">
                          {[
                            ['添加方式', entry.reason],
                            ['生效时间', entry.effectTime],
                            ['有效期', fmtDeviceDuration(entry.age)],
                            ['剩余时长', fmtDeviceDuration(entry.leftTime)],
                            ['策略组', entry.policy_group_name],
                            ['状态', (entry.state === 1 || entry.state === '1') ? '生效' : '未生效'],
                            ['命中次数', entry.hit_num],
                            ['节点 ID', entry.node_id],
                          ].map(([label, value]) => (
                            <div key={label} className="flex items-center justify-between gap-2">
                              <dt className="shrink-0 text-xs text-muted-foreground">{label}</dt>
                              <dd className="min-w-0 truncate font-mono text-xs text-foreground" title={String(value ?? '')}>
                                {value == null || value === '' ? '--' : String(value)}
                              </dd>
                            </div>
                          ))}
                        </dl>
                      </div>
                    ))}
                    {it.truncated && (
                      <div className="px-1 pt-0.5 text-xs text-muted-foreground">
                        共 {it.entry_total} 条命中，仅展示前 {it.entries.length} 条
                      </div>
                    )}
                  </div>
                </div>
              ))}
              {/* 未命中目标列表：确认知晓「哪些目标不受白名单保护」 */}
              {whitelistMissedTargets.length > 0 && (
                <div className="px-0.5 text-xs text-muted-foreground">未命中白名单：{whitelistMissedTargets.join('、')}</div>
              )}
            </div>
            <div className="border-t border-emerald-500/20 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
              基于本地每 5 秒自动同步的设备全局白名单{whitelistCheck.tookMs != null && `；匹配耗时 ${whitelistCheck.tookMs}ms`}{whitelistCheck.syncedAt && `；同步于 ${fmtTime(whitelistCheck.syncedAt)}`}
            </div>
            <div className="border-t border-emerald-500/20 bg-emerald-500/[0.04] px-3 py-1.5 text-xs leading-relaxed text-emerald-700">
              命中条目为安博通全局白名单，设备侧白名单通常优先于黑名单；请确认是否仍需对该目标下发封禁。
            </div>
          </aside>
        )}
        </div>
      </Modal>
      {/* 导入封禁记录（CSV/Excel）：逐行校验字段，仅入库为「待同步」，不自动下发 */}
      <Modal
        open={importOpen}
        title="导入封禁记录"
        maxWidth="max-w-2xl"
        onClose={() => { if (!importing) setImportOpen(false) }}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setImportOpen(false)} disabled={importing}>
              {importResult ? '关闭' : '取消'}
            </Button>
            <Button variant="primary" loading={importing} disabled={!importFile || importing} onClick={doImport}>
              <Upload className="h-4 w-4" /> 开始导入
            </Button>
          </>
        )}
      >
        <div className="space-y-3 text-sm">
          <div className="flex items-start gap-1.5 rounded-lg border border-primary/30 bg-primary/10 px-3 py-2.5 text-xs text-primary">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <div className="space-y-0.5">
              <div>
                支持 .csv / .xlsx / .xls；必需列：
                <span className="font-medium">IP地址（可填 IP / CIDR / 范围 / 域名）、封禁原因</span>。
                可选列：封禁等级、封禁时长(天)、是否永久、归属地区、
                <span className="font-medium">封堵设备</span>（留空使用默认安博通阻断器）。
              </div>
              <div>
                导入后记录为「待同步」，<span className="font-medium">不会自动下发安博通</span>；
                请勾选后点击「同步安博通封禁」。
              </div>
              <div>字段不合法、文件内重复或已在封禁中的行会计入失败/跳过，并在下方列出原因。</div>
              <button type="button" onClick={doDownloadTemplate} className="mt-1 underline hover:no-underline">
                下载导入模板查看格式
              </button>
            </div>
          </div>

          {/* 文件选择 */}
          <div className="rounded-lg border border-dashed border-border bg-muted/50 px-3 py-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground transition hover:bg-accent">
                <Upload className="h-3.5 w-3.5" /> 选择文件
                <input
                  type="file"
                  accept=".csv,.xlsx,.xls"
                  className="hidden"
                  onClick={(e) => { e.target.value = '' }}
                  onChange={(e) => {
                    setImportFile(e.target.files?.[0] || null)
                    setImportResult(null)
                    setImportError('')
                    setImportProgress({ phase: 'idle', percent: 0 })
                  }}
                />
              </label>
              {importFile ? (
                <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={importFile.name}>
                  {importFile.name} · {fmtSize(importFile.size)}
                </span>
              ) : (
                <span className="text-xs text-muted-foreground">未选择文件</span>
              )}
            </div>
          </div>

          {importProgress.phase !== 'idle' && (
            <ImportProgressBar progress={importProgress} fileName={importFile?.name} />
          )}

          {importError && (
            <div className="flex items-start gap-1.5 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2.5 text-xs text-destructive">
              <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="break-all">{importError}</span>
            </div>
          )}

          {importResult && (
            <div className="space-y-2.5">
              <div className="grid grid-cols-4 gap-2">
                {[
                  { label: '总计', value: importResult.total ?? 0, tone: 'text-foreground' },
                  { label: '成功', value: importResult.imported ?? 0, tone: 'text-success' },
                  { label: '失败', value: importResult.failed ?? 0, tone: 'text-destructive' },
                  { label: '跳过', value: importResult.skipped ?? 0, tone: 'text-warning' },
                ].map((s) => (
                  <div key={s.label} className="rounded-lg border border-border bg-muted px-2 py-1.5 text-center">
                    <div className={`text-base font-semibold ${s.tone}`}>{s.value}</div>
                    <div className="text-xs text-muted-foreground">{s.label}</div>
                  </div>
                ))}
              </div>

              {importResult.imported > 0 && (
                <div className="flex items-center gap-1.5 rounded-lg border border-success/30 bg-success/10 px-3 py-2 text-xs text-success">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                  <span>已入库为「待同步」{importResult.imported} 条，勾选记录即可同步安博通封禁。</span>
                </div>
              )}

              {importResult.errors?.length > 0 && (
                <div className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-destructive">
                    <AlertTriangle className="h-3.5 w-3.5" /> 失败 {importResult.failed} 条
                    {importResult.errors_truncated && (
                      <span className="font-normal">（仅显示前 {importResult.errors.length} 条）</span>
                    )}
                  </div>
                  <ul className="max-h-40 space-y-1 overflow-y-auto text-xs text-muted-foreground">
                    {importResult.errors.map((e, i) => (
                      <li key={`err-${i}`} className="break-all">
                        第 {e.row} 行{e.ip ? ` · ${e.ip}` : ''}：{e.msg}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {importResult.skipped_items?.length > 0 && (
                <div className="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-warning">
                    <SkipForward className="h-3.5 w-3.5" /> 跳过 {importResult.skipped} 条
                    {importResult.skipped_truncated && (
                      <span className="font-normal">（仅显示前 {importResult.skipped_items.length} 条）</span>
                    )}
                  </div>
                  <ul className="max-h-32 space-y-1 overflow-y-auto text-xs text-muted-foreground">
                    {importResult.skipped_items.map((e, i) => (
                      <li key={`skip-${i}`} className="break-all">
                        第 {e.row} 行{e.ip ? ` · ${e.ip}` : ''}：{e.msg}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {importResult.unknown_headers?.length > 0 && (
                <div className="text-xs text-muted-foreground">
                  未识别的表头（已忽略）：{importResult.unknown_headers.join('、')}
                </div>
              )}
            </div>
          )}
        </div>
      </Modal>

      {/* 同步安博通封禁：资产匹配预览 + 用户确认后下发 */}
      <Modal
        open={syncPreviewLoading || !!syncPreview}
        title="同步安博通封禁"
        size="lg"
        maxWidth="max-w-4xl"
        onClose={() => {
          if (syncSubmitting) return
          closeSyncPreview()
        }}
        footer={syncPreviewLoading ? (
          <Button variant="ghost" onClick={closeSyncPreview}>取消</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={closeSyncPreview} disabled={syncSubmitting}>取消</Button>
            <Button
              variant="primary"
              loading={syncSubmitting}
              disabled={!syncPreview || !syncPreview.syncable}
              onClick={doConfirmSync}
            >
              <ShieldCheck className="h-4 w-4" /> 确认封禁（{syncPreview?.syncable ?? 0}）
            </Button>
          </>
        )}
      >
        {syncPreviewLoading ? (
          <div className="flex flex-col items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="h-5 w-5 animate-spin text-primary" />
            <span>正在匹配资产并校验待封禁 IP...</span>
          </div>
        ) : syncPreview && (
          <div className="space-y-3 text-sm">
            {syncPreview.device_error ? (
              <div className="flex items-start gap-1.5 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2.5 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span className="break-all">
                  默认封堵设备不可用：{syncPreview.device_error}
                  （未指定「封堵设备」的记录将无法同步）
                </span>
              </div>
            ) : (
              <div className="flex items-start gap-1.5 rounded-lg border border-success/30 bg-success/10 px-3 py-2.5 text-xs text-success">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  默认执行设备：{syncPreview.device?.name || '安博通阻断器'}
                  （动作：封禁 IP）；未指定「封堵设备」的记录使用默认设备，已指定则按记录中的设备下发。
                </span>
              </div>
            )}

            <div className="grid grid-cols-5 gap-2">
              {[
                { label: '待处理', value: syncPreview.total ?? 0, tone: 'text-foreground' },
                { label: '资产匹配', value: syncPreview.matched ?? 0, tone: 'text-info' },
                { label: '未匹配', value: syncPreview.unmatched ?? 0, tone: 'text-warning' },
                { label: '可同步', value: syncPreview.syncable ?? 0, tone: 'text-success' },
                { label: '不可同步', value: syncPreview.blocked ?? 0, tone: 'text-destructive' },
              ].map((s) => (
                <div key={s.label} className="rounded-lg border border-border bg-muted px-2 py-1.5 text-center">
                  <div className={`text-base font-semibold ${s.tone}`}>{s.value}</div>
                  <div className="text-xs text-muted-foreground">{s.label}</div>
                </div>
              ))}
            </div>

            <div className="rounded-lg border border-border bg-muted px-3 py-2 text-xs text-muted-foreground">
              已按工单资产匹配逻辑匹配资产（资产发现优先，其次资产清单）。
              未匹配到资产的 IP 仍可封禁，请确认匹配结果后再点击「确认封禁」。
            </div>

            <div className="max-h-[46vh] space-y-2 overflow-y-auto pr-1">
              {syncPreview.items.map((it) => (
                <div
                  key={it.id}
                  className={`rounded-lg border px-3 py-2.5 ${it.syncable ? 'border-border bg-card' : 'border-warning/40 bg-warning/5'}`}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-medium text-foreground">{it.ip || `#${it.id}`}</span>
                    {it.status_label && (
                      <Badge variant={STATUS_VARIANT[it.status] || 'neutral'}>{it.status_label}</Badge>
                    )}
                    {it.ban_level_label && (
                      <Badge variant={it.ban_level === 'critical' || it.ban_level === 'high' ? 'danger' : it.ban_level === 'medium' ? 'warning' : 'info'}>
                        {it.ban_level_label}
                      </Badge>
                    )}
                    <span className="text-xs text-muted-foreground">{fmtDuration(it.ban_duration, it.is_permanent)}</span>
                    <span className="text-xs text-muted-foreground">
                      封堵设备：{it.device_name || '默认'}
                    </span>
                    {!it.syncable && <Badge variant="warning">不可同步</Badge>}
                  </div>
                  {it.reason && (
                    <div className="mt-1 break-all text-xs text-muted-foreground">原因：{it.reason}</div>
                  )}
                  <div className="mt-1.5">
                    {it.asset_match?.matched ? (
                      <div className="space-y-1">
                        {(it.asset_match.assets || []).map((a, i) => (
                          <div key={i} className="rounded-md border border-border bg-muted/60 px-2 py-1.5">
                            <div className="flex flex-wrap items-center gap-1.5 text-xs">
                              <Badge variant="info">{a.source_label}</Badge>
                              <span className="font-medium text-foreground">{a.asset_name || '--'}</span>
                              <span className="font-mono text-muted-foreground">{a.asset_ip}</span>
                            </div>
                            {Object.keys(a.details || {}).length > 0 && (
                              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                                {Object.entries(a.details).slice(0, 10).map(([k, v]) => (
                                  <span key={k} className="break-all">{ASSET_DETAIL_LABELS[k] || k}：{v}</span>
                                ))}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <span className="text-xs text-warning">未匹配到资产（仍可继续封禁）</span>
                    )}
                    {it.asset_match?.error && (
                      <div className="mt-1 text-xs text-destructive">{it.asset_match.error}</div>
                    )}
                  </div>
                  {it.message && (
                    <div className="mt-1 flex items-start gap-1 text-xs text-warning">
                      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" /> <span>{it.message}</span>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 同步结果：成功 / 失败 / 跳过及原因 */}
      <Modal
        open={!!syncResult}
        title="同步安博通封禁结果"
        maxWidth="max-w-2xl"
        onClose={() => setSyncResult(null)}
        footer={<Button variant="primary" onClick={() => setSyncResult(null)}>确定</Button>}
      >
        {syncResult && (
          <div className="space-y-3 text-sm">
            <div className="grid grid-cols-3 gap-2">
              {[
                { label: '成功', value: syncResult.success ?? 0, tone: 'text-success' },
                { label: '失败', value: syncResult.failed ?? 0, tone: 'text-destructive' },
                { label: '跳过', value: syncResult.skipped ?? 0, tone: 'text-warning' },
              ].map((s) => (
                <div key={s.label} className="rounded-lg border border-border bg-muted px-2 py-1.5 text-center">
                  <div className={`text-base font-semibold ${s.tone}`}>{s.value}</div>
                  <div className="text-xs text-muted-foreground">{s.label}</div>
                </div>
              ))}
            </div>

            {syncResult.device_error && (
              <div className="flex items-start gap-1.5 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span className="break-all">{syncResult.device_error}</span>
              </div>
            )}

            <div className="max-h-[46vh] space-y-1.5 overflow-y-auto pr-1">
              {(syncResult.items || []).map((it) => (
                <div
                  key={it.id}
                  className="flex items-start gap-2 rounded-md border border-border bg-card px-2.5 py-1.5 text-xs"
                >
                  {it.success ? (
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" />
                  ) : it.skipped ? (
                    <SkipForward className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" />
                  ) : (
                    <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                  )}
                  <span className="w-32 shrink-0 font-mono text-foreground">{it.ip || `#${it.id}`}</span>
                  <span className="min-w-0 flex-1 break-all text-muted-foreground">{it.message || '--'}</span>
                  {it.success && <span className="shrink-0 text-success">已下发</span>}
                  {!it.success && !it.skipped && <span className="shrink-0 text-destructive">失败</span>}
                  {it.skipped && <span className="shrink-0 text-warning">跳过</span>}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 批量删除结果：成功 / 失败及原因（失败记录已保留） */}
      <Modal
        open={!!batchDeleteResult}
        title="批量删除封禁记录结果"
        maxWidth="max-w-2xl"
        onClose={() => setBatchDeleteResult(null)}
        footer={<Button variant="primary" onClick={() => setBatchDeleteResult(null)}>确定</Button>}
      >
        {batchDeleteResult && (
          <div className="space-y-3 text-sm">
            <div className="grid grid-cols-3 gap-2">
              {[
                { label: '总计', value: batchDeleteResult.total ?? 0, tone: 'text-foreground' },
                { label: '成功', value: batchDeleteResult.success ?? 0, tone: 'text-success' },
                { label: '失败', value: batchDeleteResult.failed ?? 0, tone: 'text-destructive' },
              ].map((s) => (
                <div key={s.label} className="rounded-lg border border-border bg-muted px-2 py-1.5 text-center">
                  <div className={`text-base font-semibold ${s.tone}`}>{s.value}</div>
                  <div className="text-xs text-muted-foreground">{s.label}</div>
                </div>
              ))}
            </div>

            {batchDeleteResult.failed > 0 && (
              <div className="flex items-start gap-1.5 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>失败的记录已保留（生效中记录需先联动设备解封成功后才会删除），可稍后重试。</span>
              </div>
            )}

            <div className="max-h-[46vh] space-y-1.5 overflow-y-auto pr-1">
              {(batchDeleteResult.items || []).map((it) => (
                <div
                  key={it.id}
                  className="flex items-start gap-2 rounded-md border border-border bg-card px-2.5 py-1.5 text-xs"
                >
                  {it.success ? (
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" />
                  ) : (
                    <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                  )}
                  <span className="w-32 shrink-0 font-mono text-foreground">{it.ip || `#${it.id}`}</span>
                  <span className="min-w-0 flex-1 break-all text-muted-foreground">{it.message || '--'}</span>
                  {it.success && <span className="shrink-0 text-success">已删除</span>}
                  {!it.success && <span className="shrink-0 text-destructive">失败</span>}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 导出：范围选择 + 字段选择 */}
      <Modal
        open={exportOpen}
        title="导出封禁记录"
        maxWidth="max-w-lg"
        onClose={() => setExportOpen(false)}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setExportOpen(false)} disabled={exporting}>取消</Button>
            <Button
              variant="primary"
              loading={exporting}
              disabled={exportScope === 'selected' && selected.length === 0}
              onClick={doExport}
            >
              <Download className="h-4 w-4" /> 开始导出
            </Button>
          </>
        )}
      >
        <div className="space-y-4 text-sm">
          <div>
            <div className="mb-1.5 text-xs font-medium text-muted-foreground">导出范围</div>
            <div className="space-y-1.5">
              {[
                {
                  v: 'filtered',
                  label: hasActiveFilters ? '当前筛选结果（应用筛选条件）' : '当前筛选结果（未设置筛选，等同全部记录）',
                },
                {
                  v: 'selected',
                  label: selected.length ? `仅选中项（${selected.length} 条）` : '仅选中项（未选择）',
                  disabled: selected.length === 0,
                },
                { v: 'all', label: '全部记录（忽略筛选）' },
              ].map((o) => (
                <label
                  key={o.v}
                  className={`flex cursor-pointer items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs transition ${
                    exportScope === o.v
                      ? 'border-primary/50 bg-primary/10 text-primary'
                      : 'border-border text-foreground hover:bg-accent'
                  } ${o.disabled ? 'cursor-not-allowed opacity-50' : ''}`}
                >
                  <input
                    type="radio"
                    name="ban-export-scope"
                    className="h-3.5 w-3.5 accent-primary"
                    value={o.v}
                    checked={exportScope === o.v}
                    disabled={o.disabled}
                    onChange={() => setExportScope(o.v)}
                  />
                  {o.label}
                </label>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">导出字段（不选则导出全部字段）</span>
              <div className="flex gap-2 text-xs">
                <button
                  type="button"
                  className="text-primary hover:underline"
                  onClick={() => setExportFields(EXPORT_FIELDS.map((f) => f.key))}
                >
                  全选
                </button>
                <button
                  type="button"
                  className="text-muted-foreground hover:underline"
                  onClick={() => setExportFields([])}
                >
                  清空
                </button>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-1 rounded-lg border border-border bg-muted/40 p-2">
              {EXPORT_FIELDS.map((f) => (
                <label key={f.key} className="flex cursor-pointer items-center gap-1.5 rounded px-1.5 py-1 text-xs hover:bg-accent">
                  <input
                    type="checkbox"
                    className="h-3.5 w-3.5 accent-primary"
                    checked={exportFields.includes(f.key)}
                    onChange={(e) => setExportFields((prev) => (
                      e.target.checked ? [...prev, f.key] : prev.filter((k) => k !== f.key)
                    ))}
                  />
                  <span className="text-foreground">{f.label}</span>
                </label>
              ))}
            </div>
            <div className="mt-1 text-xs text-muted-foreground">
              导出为 CSV（UTF-8 BOM），可直接用 Excel 打开；封禁时长按天。
            </div>
          </div>
        </div>
      </Modal>
    </>
  )

  if (embedded) return content
  return (
    <PageContainer>
      <PageHeader
        title="封禁工作台"

        actions={(
          <Button size="sm" variant="ghost" onClick={load}>
            <RotateCw className="h-3.5 w-3.5" /> 刷新
          </Button>
        )}
      />
      {content}
    </PageContainer>
  )
}
