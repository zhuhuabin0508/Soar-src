// 告警详情「工单发起」：内嵌首节点表单，自动带告警上下文并按字段映射预填
// - 仅展示当前用户可发起的已发布流程
// - 支持工单标题/优先级/首节点字段/备注
// - 提交后跳转工单详情；也可跳转工单中心使用完整发起弹窗
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle, Check, ChevronRight, ClipboardList, Clock, ExternalLink, FileText,
  GitBranch, MessageSquare, Paperclip, RefreshCw, Rocket, ShieldAlert, Sparkles, TicketCheck,
} from 'lucide-react'
import { toast } from '../store/toastStore'
import { Badge, Button, ComboInput, CompactSelect } from './ui'
import { hintCls, inputBaseCls, inputCls, labelCls } from './property/FormControls'
import ticketApi from '../api/tickets'
import {
  collectRefOptions, durationFromParts, durationToParts, DURATION_UNITS,
  evalRoutes, flatFieldDefs, matchedRuleFields, pickPrefillFlow,
} from '../utils/ticketFlow'
import { validateIPExpression } from '../utils/ipValidation'
import { hasPermission } from '../utils/permissions'

const PRIORITIES = [
  { value: 'low', label: '低' },
  { value: 'medium', label: '中' },
  { value: 'high', label: '高' },
  { value: 'critical', label: '紧急' },
]

const RISK_PRIORITY = { 严重: 'critical', 高危: 'high', 中危: 'medium', 低危: 'low', 信息: 'low' }

// 地址取值（数组 / JSON 数组字符串 / 单值）→ 地址列表
function toIpList(value) {
  let list = value
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try { list = JSON.parse(value) } catch { list = null }
    if (!Array.isArray(list)) return [value]
  }
  if (Array.isArray(list)) return list.map((item) => String(item ?? '').trim()).filter(Boolean)
  const text = value === undefined || value === null ? '' : String(value).trim()
  return text ? [text] : []
}

// 表单预填取第一个地址（与工单中心 selectFlow 对数组取值的处理一致），始终返回字符串
function pickIp(value) {
  return toIpList(value)[0] || ''
}

// 多个地址展示：用「, 」连接
const fmtIps = (value) => toIpList(value).join(', ')

// refOptions：引用联动字段的可选项；error：必填校验未通过时的红框
function FieldControl({ field, value, onChange, onUpload, uploading, refOptions = [], error = false }) {
  const label = field.label || field.key
  const control = (() => {
    if (field.type === 'textarea' || field.type === 'richtext') {
      return (
        <textarea
          className={`${inputCls} min-h-[140px] resize-y leading-relaxed`}
          value={value ?? ''}
          placeholder={field.placeholder || ''}
          onChange={(e) => onChange(e.target.value)}
        />
      )
    }
    if (field.type === 'select') {
      return (
        <CompactSelect size="lg" block value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
          <option value="">请选择</option>
          {(field.options || []).map((option) => (
            <option key={String(option)} value={String(option)}>{String(option)}</option>
          ))}
        </CompactSelect>
      )
    }
    if (field.type === 'switch') {
      return (
        <div className="flex h-9 items-center gap-4">
          {[true, false].map((flag) => (
            <label key={String(flag)} className="flex cursor-pointer items-center gap-1.5">
              <input
                type="radio"
                className="h-4 w-4 accent-primary"
                checked={value === flag}
                onChange={() => onChange(flag)}
              />
              <span className="text-sm text-foreground">{flag ? '是' : '否'}</span>
            </label>
          ))}
        </div>
      )
    }
    if (field.type === 'number') {
      return (
        <input
          type="number"
          className={`${inputCls} h-9`}
          value={value ?? ''}
          placeholder={field.placeholder || ''}
          onChange={(e) => onChange(e.target.value)}
        />
      )
    }
    if (field.type === 'datetime') {
      return (
        <input
          type="datetime-local"
          className={`${inputCls} h-9`}
          value={value ?? ''}
          onChange={(e) => onChange(e.target.value)}
        />
      )
    }
    if (field.type === 'file') {
      return (
        <div className="flex flex-wrap items-center gap-2">
          <label className={`flex h-9 cursor-pointer items-center gap-1.5 rounded-md border border-input bg-background px-3 text-sm text-foreground transition hover:border-primary/50 ${uploading ? 'pointer-events-none opacity-60' : ''}`}>
            <Paperclip className="h-3.5 w-3.5" />
            {uploading ? '上传中…' : '上传附件'}
            <input
              type="file"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0]
                if (file) onUpload(file)
                e.target.value = ''
              }}
            />
          </label>
          {value ? (
            <span className="truncate text-xs text-muted-foreground">{decodeURIComponent(String(value).split('/').pop() || '已上传')}</span>
          ) : (
            <span className="text-xs text-muted-foreground">未上传</span>
          )}
        </div>
      )
    }
    if (field.type === 'reference') {
      // 引用联动：从被引用字段已填写的值中选择；allow_custom 时也可自由输入（与工单中心一致）
      if (field.allow_custom) {
        return (
          <ComboInput
            options={refOptions}
            error={error}
            placeholder={field.placeholder || '可输入，或从已填过的值中选择'}
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value)}
          />
        )
      }
      return (
        <CompactSelect size="lg" block value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
          <option value="">{refOptions.length ? '请选择' : '暂无可选项（被引用字段尚未填写）'}</option>
          {refOptions.map((option) => <option key={option} value={option}>{option}</option>)}
        </CompactSelect>
      )
    }
    if (field.type === 'duration') {
      // 时长：数字 + 单位（分钟 / 小时 / 天），或勾选「永久」；存储值如「30分钟」「永久」
      const parts = durationToParts(value)
      return (
        <>
          <div className="flex items-center gap-2">
            {parts.permanent ? (
              <span className="flex h-9 flex-1 items-center rounded-md border border-input bg-muted px-3 text-sm text-muted-foreground">
                永久封禁
              </span>
            ) : (
              <>
                <input
                  type="number"
                  min="0"
                  className={`${inputBaseCls} min-w-0 flex-1 ${error ? '!border-destructive ring-1 !ring-destructive' : ''}`}
                  placeholder="如：30"
                  value={parts.num}
                  onChange={(e) => onChange(durationFromParts({ ...parts, num: e.target.value }))}
                />
                <div className="w-24 shrink-0">
                  <CompactSelect size="lg" block value={parts.unit}
                    onChange={(e) => onChange(durationFromParts({ ...parts, unit: e.target.value }))}>
                    {DURATION_UNITS.map((unit) => <option key={unit} value={unit}>{unit}</option>)}
                  </CompactSelect>
                </div>
              </>
            )}
            <label className="flex shrink-0 cursor-pointer items-center gap-1.5" title="勾选后不设到期时间，需手动解封">
              <input
                type="checkbox"
                className="h-4 w-4 accent-primary"
                checked={parts.permanent}
                onChange={(e) => onChange(durationFromParts({ ...parts, permanent: e.target.checked }))}
              />
              <span className="text-sm text-foreground">永久</span>
            </label>
          </div>
          <p className={hintCls}>格式为「数字 + 分钟 / 小时 / 天」，如 30分钟、12小时、7天；勾选「永久」则不设到期时间</p>
        </>
      )
    }
    return (
      <input
        className={`${inputCls} h-9`}
        value={value ?? ''}
        placeholder={field.placeholder || (field.type === 'ip' ? '如：192.168.1.10' : '')}
        onChange={(e) => onChange(e.target.value)}
      />
    )
  })()

  return (
    <div>
      <label className={labelCls}>
        {label}
        {field.required && <span className="text-destructive">*</span>}
      </label>
      {control}
    </div>
  )
}

function StepBar({ hasFlow, requiredDone }) {
  const steps = [
    { label: '选择流程', done: hasFlow, active: !hasFlow },
    { label: '填写信息', done: hasFlow && requiredDone, active: hasFlow && !requiredDone },
    { label: '提交流转', done: false, active: hasFlow && requiredDone },
  ]
  return (
    <div className="flex items-center gap-2 rounded-xl border border-border bg-card px-4 py-3">
      {steps.map((step, index) => (
        <Fragment key={step.label}>
          <div className="flex min-w-0 items-center gap-2">
            <span className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold ${
              step.done
                ? 'bg-emerald-500/15 text-emerald-600'
                : step.active
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-muted text-muted-foreground'
            }`}>
              {step.done ? <Check className="h-3.5 w-3.5" /> : index + 1}
            </span>
            <span className={`truncate text-xs ${step.active || step.done ? 'font-medium text-foreground' : 'text-muted-foreground'}`}>
              {step.label}
            </span>
          </div>
          {index < steps.length - 1 && (
            <span className={`h-px flex-1 ${step.done ? 'bg-emerald-500/40' : 'bg-border'}`} />
          )}
        </Fragment>
      ))}
    </div>
  )
}

function SectionCard({ icon: Icon, title, hint, extra, children, className = '' }) {
  return (
    <section className={`overflow-hidden rounded-xl border border-border bg-card ${className}`}>
      <div className="flex flex-wrap items-center gap-2 border-b border-border bg-muted/30 px-4 py-2.5">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-primary/10">
          <Icon className="h-3.5 w-3.5 text-primary" />
        </span>
        <span className="text-sm font-semibold text-foreground">{title}</span>
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
        {extra && <div className="ml-auto flex items-center gap-2">{extra}</div>}
      </div>
      <div className="p-4">{children}</div>
    </section>
  )
}

export default function AlertTicketLaunch({ detail, hint, onCreated }) {
  const navigate = useNavigate()
  const [loading, setLoading] = useState(false)
  const [flows, setFlows] = useState([])
  const [loadError, setLoadError] = useState('')
  const [flowId, setFlowId] = useState('')
  const [title, setTitle] = useState('')
  const [priority, setPriority] = useState('medium')
  const [comment, setComment] = useState('')
  const [values, setValues] = useState({})
  const [routeTo, setRouteTo] = useState('')
  const [routeMissing, setRouteMissing] = useState(false)
  const [missing, setMissing] = useState([])
  const [ipErrors, setIpErrors] = useState({})
  const [submitting, setSubmitting] = useState(false)
  const [uploadingKey, setUploadingKey] = useState('')
  const [created, setCreated] = useState(null)

  const canCreate = hasPermission('ticket', 'edit')
  const currentFlow = flows.find((flow) => Number(flow.id) === Number(flowId))

  const alertTitle = detail?.alert_name || detail?.uuid || `#${detail?.id || ''}`
  const defaultTitle = `处置工单：${alertTitle}`
  const defaultComment = [detail?.description, detail?.recommendation].filter(Boolean).join('\n')

  const selectFlow = (flow) => {
    setFlowId(flow.id)
    const init = {}
    flatFieldDefs(flow.first_node?.fields).forEach((field) => {
      let value = field.default ?? ''
      if (field.alert_field_mapping && detail?.[field.alert_field_mapping] !== undefined
        && detail?.[field.alert_field_mapping] !== null && detail?.[field.alert_field_mapping] !== '') {
        const mapped = detail[field.alert_field_mapping]
        if (field.type === 'ip') value = pickIp(mapped)
        else if (field.type === 'datetime') value = String(mapped).replace(' ', 'T').slice(0, 16)
        else value = String(mapped)
      }
      if (field.type === 'switch') value = value === true || value === 'true' || value === '是'
      // select 映射值不在选项内时不能强行回填，避免原生下拉显示空白且后端校验失败
      if (field.type === 'select') {
        const options = (field.options || []).map(String)
        const deviceAlias = { sangfor_xdr: '深信服XDR', qianxin: '奇安信天眼', anheng: '安恒态势感知' }
        const alias = deviceAlias[String(value).toLowerCase()]
        value = options.includes(String(value)) ? String(value) : (alias && options.includes(alias) ? alias : '')
        // 未配置映射的下拉字段：告警的威胁分类恰好在选项内时作为预填值
        if (!value && !field.alert_field_mapping && detail?.threat_class) {
          const tc = String(detail.threat_class)
          if (options.includes(tc)) value = tc
        }
      }
      init[field.key] = value
    })
    setValues(init)
    // 与工单中心一致：条件命中时去向为条件路由；仅一条去向时自动选中；多条且未命中时留空由用户必选
    const { options, suggested } = evalRoutes(flow.first_node?.routes, init)
    setRouteTo(suggested || (options.length === 1 ? options[0].to : '') || '')
    setMissing([])
    setIpErrors({})
  }

  const loadFlows = (forceSelect = false) => {
    setLoading(true)
    setLoadError('')
    ticketApi.flowOptions()
      .then((res) => {
        const options = (res.items || []).filter((flow) => flow.can_initiate)
        setFlows(options)
        if (!options.length) {
          setLoadError('暂无可发起的工单流程，请先在「工单配置 → 流程模板」发布流程并将您加入发起分组')
        } else if (forceSelect || !flowId) {
          const preferred = hint?.flowName
            ? options.find((flow) => String(flow.name || '').includes(hint.flowName))
            : null
          selectFlow(preferred || pickPrefillFlow(options, detail) || options[0])
        }
      })
      .catch((e) => setLoadError(e.message || '工单流程加载失败'))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    setFlowId('')
    setValues({})
    setCreated(null)
    setMissing([])
    setIpErrors({})
    setTitle(defaultTitle)
    setComment(defaultComment)
    setPriority(RISK_PRIORITY[detail?.risk_level_name] || RISK_PRIORITY[detail?.risk_level] || 'medium')
    loadFlows(true)
    // 告警切换时重置表单
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.id])

  const renderFields = useMemo(() => {
    const fields = []
    ;(currentFlow?.first_node?.fields || []).forEach((field) => {
      fields.push({ field, ext: false })
      matchedRuleFields(field, values[field.key]).forEach((extField) => {
        fields.push({ field: extField, ext: true })
      })
    })
    return fields
  }, [currentFlow, values])

  // 流转去向：随填写内容实时评估条件路由；多条去向且未命中条件时必须由用户选择
  const { options: routeOptions, suggested: routeSuggested } = useMemo(
    () => evalRoutes(currentFlow?.first_node?.routes, values),
    [currentFlow, values],
  )
  // 条件命中时去向锁定为条件路由，条件不再命中时清空已选去向（残留的去向可能不属于新流程）
  useEffect(() => {
    setRouteTo(routeSuggested || (routeOptions.length === 1 ? routeOptions[0]?.to : '') || '')
    setRouteMissing(false)
  }, [currentFlow?.id, routeSuggested, routeOptions.length])

  // 引用联动字段的可选项：发起表单仅有本次填写值（与工单中心、后端口径一致）
  const refOpts = useMemo(
    () => collectRefOptions(
      { nodes: currentFlow?.first_node ? [currentFlow.first_node] : [] },
      [{ field_values: values }],
    ),
    [currentFlow, values],
  )

  const setFieldValue = (key, value) => {
    setValues((prev) => ({ ...prev, [key]: value }))
    setMissing((prev) => prev.filter((item) => item !== key))
    setIpErrors((prev) => ({ ...prev, [key]: '' }))
  }

  const uploadFile = async (key, file) => {
    if (!file) return
    if (file.size > 10 * 1024 * 1024) {
      toast.error('附件不能超过 10MB')
      return
    }
    setUploadingKey(key)
    try {
      const res = await ticketApi.uploadAttachment(file)
      setFieldValue(key, res.url)
      toast.success(`附件「${res.name || file.name}」已上传`)
    } catch (e) {
      toast.error(e.message || '附件上传失败')
    } finally {
      setUploadingKey('')
    }
  }

  const submit = async () => {
    if (!canCreate) {
      toast.error('当前账号无发起工单权限（ticket:edit）')
      return
    }
    if (!flowId) {
      toast.error('请选择流程模板')
      return
    }
    if (!title.trim()) {
      toast.error('请填写工单标题')
      return
    }
    const missingFields = renderFields.filter(({ field }) => {
      if (!field.required) return false
      const value = values[field.key]
      return value === undefined || value === null || value === ''
    })
    if (missingFields.length) {
      setMissing(missingFields.map(({ field }) => field.key))
      toast.error(`请填写必填字段：${missingFields.map(({ field }) => field.label || field.key).join('、')}`)
      return
    }
    const ipErrs = {}
    renderFields.forEach(({ field }) => {
      if (field.type !== 'ip') return
      const value = values[field.key]
      if (value === undefined || value === null || String(value).trim() === '') return
      const message = validateIPExpression(value, field.label || field.key)
      if (message) ipErrs[field.key] = message
    })
    if (Object.keys(ipErrs).length) {
      setIpErrors(ipErrs)
      toast.error(Object.values(ipErrs)[0])
      return
    }
    const fieldValues = Object.fromEntries(renderFields.map(({ field }) => [field.key, values[field.key]]))
    const { suggested, options } = evalRoutes(currentFlow?.first_node?.routes, values)
    // 多条去向且未命中条件时不默认提交到第一条路由，必须明确选择（与工单中心一致）
    if (!suggested && options.length > 1 && !routeTo) {
      setRouteMissing(true)
      toast.error('请选择流转去向')
      return
    }
    const finalRoute = suggested || (options.length > 1 ? routeTo : (options[0]?.to || '')) || ''
    setSubmitting(true)
    try {
      const res = await ticketApi.createTicket({
        flow_id: Number(flowId),
        title: title.trim(),
        priority,
        field_values: fieldValues,
        route_to: finalRoute,
        comment: comment.trim() || null,
        related_alert_id: detail?.id || null,
        related_alert_uuid: detail?.uuid || null,
      })
      setCreated(res)
      toast.success(`工单已发起：${res.ticket_no}`)
      // 通知父级刷新告警详情/处置记录（后端已把未处置告警置为「生成事件」）
      onCreated?.(res)
    } catch (e) {
      toast.error(e.message || '工单发起失败')
    } finally {
      setSubmitting(false)
    }
  }

  const requiredFields = renderFields.filter(({ field }) => field.required)
  const requiredFilled = requiredFields.filter(({ field }) => {
    const value = values[field.key]
    return value !== undefined && value !== null && value !== ''
  }).length
  const prefilledCount = renderFields.filter(({ field }) => field.alert_field_mapping && values[field.key]).length
  const allRequiredDone = requiredFields.length === 0 || requiredFilled >= requiredFields.length

  if (created) {
    return (
      <div className="rounded-xl border border-emerald-500/30 bg-gradient-to-br from-emerald-500/10 via-emerald-500/5 to-transparent px-6 py-12 text-center">
        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-500/15">
          <TicketCheck className="h-7 w-7 text-emerald-600" />
        </div>
        <div className="mt-4 text-base font-semibold text-foreground">工单已发起</div>
        <div className="mt-1 text-xs text-muted-foreground">
          工单编号 <span className="font-mono text-foreground">{created.ticket_no}</span>
          {detail?.id ? ` · 已关联告警 #${detail.id}` : ''}
        </div>
        <div className="mt-5 flex items-center justify-center gap-2">
          <Button size="sm" variant="primary" onClick={() => navigate(`/tickets/${created.id}`)}>
            <ExternalLink className="h-3.5 w-3.5" />查看工单
          </Button>
          <Button size="sm" variant="secondary" onClick={() => { setCreated(null); setFlowId(''); setValues({}) }}>
            再发起一单
          </Button>
        </div>
      </div>
    )
  }

  const goTicketCenter = () => navigate('/tickets', {
    state: {
      alertPrefill: {
        alert: {
          id: detail?.id,
          uuid: detail?.uuid,
          alert_name: detail?.alert_name || '',
          occur_timestamp: detail?.occur_timestamp || '',
          device_type: detail?.device_type || '',
          src_ip: pickIp(detail?.src_ip),
          dst_ip: pickIp(detail?.dst_ip),
          host_ip: pickIp(detail?.host_ip),
          risk_level_name: detail?.risk_level_name || '',
          threat_class: detail?.threat_class || '',
          threat_type: detail?.threat_type || '',
          attack_state_name: detail?.attack_state_name || '',
          description: detail?.description || '',
          recommendation: detail?.recommendation || '',
          src_region_name: detail?.src_region_name || '',
          dst_region_name: detail?.dst_region_name || '',
          protocol: detail?.protocol || '',
        },
        title: defaultTitle,
      },
    },
  })

  return (
    <div className="space-y-3">
      {/* 告警上下文 */}
      <div className="overflow-hidden rounded-xl border border-primary/20 bg-gradient-to-br from-primary/10 via-primary/5 to-transparent p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/15 text-primary">
              <ShieldAlert className="h-5 w-5" />
            </span>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="truncate text-sm font-semibold text-foreground">{alertTitle}</span>
                <Badge variant="warning">{detail?.risk_level_name || detail?.risk_level || '未知风险'}</Badge>
                <span className="inline-flex items-center gap-1 rounded-full border border-border/60 bg-background/70 px-2 py-0.5 text-[11px] text-muted-foreground">
                  <TicketCheck className="h-3 w-3" />自动关联告警 #{detail?.id || '--'}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                <span className="inline-flex items-center gap-1 rounded-md border border-border/60 bg-background/70 px-2 py-1">
                  <span className="text-muted-foreground">源</span>
                  <span className="font-mono text-foreground">{fmtIps(detail?.src_ip) || '--'}</span>
                </span>
                <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
                <span className="inline-flex items-center gap-1 rounded-md border border-border/60 bg-background/70 px-2 py-1">
                  <span className="text-muted-foreground">目的</span>
                  <span className="font-mono text-foreground">{fmtIps(detail?.dst_ip) || '--'}</span>
                </span>
                <span className="inline-flex items-center gap-1 text-muted-foreground">
                  <Clock className="h-3.5 w-3.5" />
                  {detail?.occur_timestamp ? String(detail.occur_timestamp).replace('T', ' ').slice(0, 19) : '--'}
                </span>
                <span className="text-muted-foreground">· {detail?.device_name || detail?.device_type || '--'}</span>
              </div>
            </div>
          </div>
        </div>
        <div className="mt-3 flex items-start gap-1.5 rounded-lg border border-primary/15 bg-background/60 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
          <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
          发起后自动关联当前告警，并按流程字段映射预填；附件与补充说明会同步写入工单。
        </div>
      </div>

      <StepBar hasFlow={Boolean(currentFlow)} requiredDone={allRequiredDone} />

      {!canCreate && (
        <div className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-warning">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          当前账号无发起工单权限（ticket:edit），仅可查看流程配置。
        </div>
      )}

      {loading ? (
        <div className="space-y-3">
          <div className="h-20 animate-pulse rounded-xl border border-border bg-muted/40" />
          <div className="h-40 animate-pulse rounded-xl border border-border bg-muted/30" />
          <div className="h-56 animate-pulse rounded-xl border border-border bg-muted/20" />
        </div>
      ) : loadError ? (
        <div className="rounded-xl border border-dashed border-border px-4 py-10 text-center">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-muted">
            <TicketCheck className="h-6 w-6 text-muted-foreground/50" />
          </div>
          <div className="mt-3 text-sm font-medium text-foreground">暂不能发起工单</div>
          <div className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-muted-foreground">{loadError}</div>
          <div className="mt-4 flex justify-center gap-2">
            <Button size="sm" variant="secondary" onClick={() => loadFlows()}><RefreshCw className="h-3.5 w-3.5" />重试</Button>
            <Button size="sm" variant="secondary" onClick={() => navigate('/ticket-config/flows')}>
              <ExternalLink className="h-3.5 w-3.5" />流程配置
            </Button>
          </div>
        </div>
      ) : (
        <>
          <SectionCard
            icon={TicketCheck}
            title="选择流程模板"
            hint="仅展示已发布且你有权发起的流程"
            extra={<Badge variant="info">{flows.length} 个可用</Badge>}
          >
            <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
              {flows.map((flow) => {
                const selected = Number(flow.id) === Number(flowId)
                return (
                  <button
                    key={flow.id}
                    type="button"
                    onClick={() => selectFlow(flow)}
                    className={`group relative rounded-lg border p-3 text-left transition ${
                      selected
                        ? 'border-primary bg-primary/5 shadow-sm ring-1 ring-primary/20'
                        : 'border-border bg-background hover:border-primary/40 hover:bg-muted/30'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className={`truncate text-sm font-medium ${selected ? 'text-primary' : 'text-foreground'}`}>{flow.name}</div>
                      <span className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                        selected ? 'border-primary bg-primary text-primary-foreground' : 'border-border text-transparent'
                      }`}>
                        <Check className="h-3 w-3" />
                      </span>
                    </div>
                    <p className="mt-1 line-clamp-2 min-h-[32px] text-xs leading-relaxed text-muted-foreground">
                      {flow.description || '暂无流程说明'}
                    </p>
                    <div className="mt-2 flex items-center gap-2 text-[11px] text-muted-foreground">
                      <span>{flow.node_count || 0} 个节点</span>
                      <span className="h-1 w-1 rounded-full bg-border" />
                      <span>v{flow.version || 1}</span>
                    </div>
                  </button>
                )
              })}
            </div>
          </SectionCard>

          <SectionCard icon={FileText} title="基本信息" hint="工单标题与处理优先级">
            <div className="grid gap-3 md:grid-cols-3">
              <div className="md:col-span-2">
                <label className={labelCls}>工单标题<span className="text-destructive">*</span></label>
                <input className={`${inputCls} h-9`} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="简要概括本次处置" />
              </div>
              <div>
                <label className={labelCls}>优先级</label>
                <CompactSelect size="lg" block value={priority} onChange={(e) => setPriority(e.target.value)}>
                  {PRIORITIES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </CompactSelect>
              </div>
            </div>
          </SectionCard>

          {currentFlow ? (
            <SectionCard
              icon={ClipboardList}
              title={currentFlow.first_node?.name || '发起节点'}
              hint="带 * 为必填项"
              extra={(
                <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                  <span className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-primary">
                    <Sparkles className="h-3 w-3" />已预填 {prefilledCount} 项
                  </span>
                  <span>必填 {requiredFilled}/{requiredFields.length}</span>
                </div>
              )}
            >
              <div className="grid gap-4 md:grid-cols-2">
                {renderFields.map(({ field, ext }) => (
                  <div
                    key={`${currentFlow.id}-${field.key}`}
                    className={
                      ext
                        ? 'rounded-lg border border-primary/15 bg-primary/[0.03] p-3 md:col-span-2'
                        : ['textarea', 'file', 'url', 'richtext'].includes(field.type)
                          ? 'md:col-span-2'
                          : ''
                    }
                  >
                    <FieldControl
                      field={field}
                      value={values[field.key]}
                      onChange={(value) => setFieldValue(field.key, value)}
                      uploading={uploadingKey === field.key}
                      onUpload={(file) => uploadFile(field.key, file)}
                      refOptions={refOpts[field.key] || []}
                      error={missing.includes(field.key)}
                    />
                    {ipErrors[field.key] && <div className="mt-1 text-xs text-destructive">{ipErrors[field.key]}</div>}
                    {missing.includes(field.key) && !values[field.key] && <div className="mt-1 text-xs text-destructive">该字段为必填</div>}
                  </div>
                ))}
              </div>
            </SectionCard>
          ) : (
            <div className="rounded-xl border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
              请选择流程模板后填写工单信息
            </div>
          )}

          {/* 流转去向：多条去向时展示选择（与工单中心一致），未命中条件时必选 */}
          {currentFlow && routeOptions.length > 1 && (
            <SectionCard
              icon={GitBranch}
              title={<>流转去向{!routeSuggested && <span className="text-destructive"> *</span>}</>}
              hint={routeSuggested ? '填写内容已命中流转条件' : '请选择工单提交后的处理去向'}
            >
              <div className="flex flex-wrap items-center gap-2">
                {routeOptions.map((route) => {
                  const isSuggested = routeSuggested === route.to
                  const locked = Boolean(routeSuggested)
                  return (
                    <button
                      key={route.to}
                      type="button"
                      disabled={locked && !isSuggested}
                      onClick={() => { if (!locked) { setRouteTo(route.to); setRouteMissing(false) } }}
                      className={`rounded-md border px-3 py-1.5 text-xs font-medium transition ${
                        routeTo === route.to
                          ? 'border-primary bg-primary/10 text-primary'
                          : 'border-border text-foreground hover:border-primary/50'
                      } ${locked && !isSuggested ? 'cursor-not-allowed opacity-40' : ''}`}
                    >
                      {route.label || route.to}
                      {isSuggested && <span className="ml-1.5 rounded bg-emerald-500/10 px-1.5 py-0.5 text-xs text-emerald-500">条件命中·锁定</span>}
                    </button>
                  )
                })}
              </div>
              <p className={hintCls}>
                {routeSuggested
                  ? '填写内容已命中流转条件，去向锁定为条件路由，不可手动调整'
                  : '未命中流转条件，请选择流转去向；仅一条路由时自动流转'}
              </p>
              {routeMissing && !routeSuggested && (
                <p className="mt-1 text-xs text-destructive">请选择流转去向</p>
              )}
            </SectionCard>
          )}

          <SectionCard icon={MessageSquare} title="处置说明" hint="选填">
            <textarea
              className={`${inputCls} min-h-[160px] resize-y leading-relaxed`}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              placeholder="可补充处置背景、影响范围或需要协作的事项"
            />
          </SectionCard>

          <div className="sticky bottom-0 z-10 -mx-1 border-t border-border bg-background/95 px-1 py-3 backdrop-blur">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="text-xs text-muted-foreground">
                {currentFlow ? (
                  <>已选择 <span className="font-medium text-foreground">{currentFlow.name}</span>{detail?.id ? ` · 自动关联告警 #${detail.id}` : ''}</>
                ) : '请选择流程模板'}
              </div>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="secondary" onClick={goTicketCenter}>
                  <ExternalLink className="h-3.5 w-3.5" />在工单中心发起
                </Button>
                <Button size="sm" variant="primary" onClick={submit} loading={submitting} disabled={!canCreate || !currentFlow}>
                  <Rocket className="h-3.5 w-3.5" />发起并流转
                </Button>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
