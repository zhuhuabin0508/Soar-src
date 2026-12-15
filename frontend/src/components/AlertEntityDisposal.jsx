// 告警详情「实体处置」：参考 XDR 实体处置页
// - 外网IP / 主机 两个实体 Tab
// - 表格展示 AI 封禁结论、误封分析、威胁情报、归属地、活跃时间、处置状态
// - 支持选择后批量封禁、复制 IP、导出 CSV
// - 封禁走封禁工作台手动封禁接口（只对有 ban_workflow:edit 权限的用户展示）
import { useCallback, useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Ban, Copy, Download, ExternalLink, Globe, RefreshCw, Search, Server,
  ShieldAlert, ShieldCheck, ScrollText, X,
} from 'lucide-react'
import { toast } from '../store/toastStore'
import { Badge, Button, CompactSelect } from './ui'
import { inputBaseCls, labelCls } from './property/FormControls'
import ticketApi from '../api/tickets'
import banWorkflowApi from '../api/banWorkflow'
import { hasPermission } from '../utils/permissions'

const PAGE_SIZE = 20
const BAN_LEVELS = [
  { value: 'low', label: '低' },
  { value: 'medium', label: '中' },
  { value: 'high', label: '高' },
  { value: 'critical', label: '紧急' },
]
const BAN_DURATIONS = [
  { value: '1h', label: '1 小时', seconds: 3600 },
  { value: '24h', label: '24 小时', seconds: 86400 },
  { value: '7d', label: '7 天', seconds: 7 * 86400 },
  { value: '30d', label: '30 天', seconds: 30 * 86400 },
  { value: 'permanent', label: '永久', seconds: 0 },
]

const fmtTime = (value) => {
  if (!value) return '--'
  const text = String(value).replace('T', ' ')
  return text.slice(0, 19)
}

// JSON 数组字符串/单值 → 数组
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

function isInternalIp(ip) {
  return /^(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(String(ip || '').trim())
}

function parseMaybeJson(value) {
  if (value == null) return null
  if (typeof value === 'object') return value
  if (typeof value !== 'string') return null
  try { return JSON.parse(value) } catch { return null }
}

function joinRegion(...parts) {
  return parts
    .map((part) => (part == null ? '' : String(part).trim()))
    .filter((part) => part && part !== '未知')
    .filter((part, index, list) => list.indexOf(part) === index)
    .join(' ')
}

function riskTagText(detail) {
  const parsed = parseMaybeJson(detail?.risk_tag)
  if (Array.isArray(parsed)) {
    return parsed
      .map((tag) => (typeof tag === 'string' ? tag : tag?.name || tag?.tag || ''))
      .filter(Boolean)
      .join(' / ')
  }
  if (parsed && typeof parsed === 'object') {
    return String(parsed.name || parsed.tag || parsed.label || '').trim()
  }
  return String(detail?.risk_tag || detail?.threat_type || '').trim()
}

function riskLevelToBanLevel(riskLevel) {
  if (riskLevel === '严重' || riskLevel === '高危') return 'high'
  if (riskLevel === '中危') return 'medium'
  return 'medium'
}

// 告警字段 → 实体列表（按 IP 去重，合并角色/归属地/资产）
function buildEntities(detail) {
  const map = new Map()
  const add = (rawIp, patch = {}) => {
    const ip = String(rawIp || '').trim()
    if (!ip) return
    const prev = map.get(ip) || { ip, roles: [], regions: [], assets: [] }
    if (patch.role && !prev.roles.includes(patch.role)) prev.roles.push(patch.role)
    if (patch.region) prev.regions.push(patch.region)
    if (patch.asset) prev.assets.push(patch.asset)
    map.set(ip, prev)
  }

  toIpList(detail?.src_ip).forEach((ip) => add(ip, {
    role: 'src',
    region: detail?.src_region_name || joinRegion(detail?.src_country, detail?.src_province),
  }))
  toIpList(detail?.dst_ip).forEach((ip) => add(ip, {
    role: 'dst',
    region: detail?.dst_region_name || joinRegion(detail?.dst_country, detail?.dst_province),
    asset: detail?.relate_asset_name || '',
  }))
  toIpList(detail?.host_ip).forEach((ip) => add(ip, {
    role: 'host',
    region: detail?.dst_region_name,
    asset: detail?.relate_asset_name || '',
  }))
  toIpList(detail?.relate_asset_ip).forEach((ip) => add(ip, {
    role: 'asset',
    region: detail?.dst_region_name,
    asset: detail?.relate_asset_name || '',
  }))

  const list = [...map.values()].map((entity) => {
    const internal = isInternalIp(entity.ip)
    const roleLabel = entity.roles.includes('src')
      ? '源 IP'
      : entity.roles.includes('dst')
        ? '目的 IP'
        : entity.roles.includes('host')
          ? '主机 IP'
          : '资产 IP'
    return {
      ...entity,
      internal,
      roleLabel,
      region: entity.regions.filter(Boolean)[0] || '',
      asset: entity.assets.filter(Boolean)[0] || '',
    }
  })

  // 资产名称存在但无 IP 时，仍展示一条主机实体
  if (!list.some((item) => item.internal) && (detail?.relate_asset_name || detail?.relate_asset_ip)) {
    const ip = toIpList(detail?.relate_asset_ip)[0] || ''
    list.push({
      ip,
      roles: ['asset'],
      internal: true,
      roleLabel: '资产主机',
      region: detail?.dst_region_name || '',
      asset: detail?.relate_asset_name || '',
      regions: [],
      assets: [],
    })
  }
  return list
}

function csvCell(value) {
  const text = value == null ? '' : String(value)
  return `"${text.replace(/"/g, '""')}"`
}

// 处置状态文案：未查到状态的地址显示「未知」，不按「待处置」（未封禁）展示；
// 设备或查询不可用时统一显示「待确认」
function statusText(entity, banMap, deviceError) {
  if (deviceError) return '待确认'
  const info = banMap[entity.ip]
  if (!info) return '未知'
  return info.banned ? '已封禁' : '待处置'
}

function EntityStatus({ entity, banMap, loading, deviceError }) {
  if (!entity.ip) return <Badge variant="neutral">无 IP</Badge>
  if (loading) return <Badge variant="info">查询中</Badge>
  const text = statusText(entity, banMap, deviceError)
  const variant = text === '已封禁' ? 'success' : text === '待确认' ? 'warning' : 'neutral'
  return <Badge variant={variant}>{text}</Badge>
}

// 右侧抽屉：层级高于告警详情抽屉（z-110）与通用弹窗（z-120）
function EntityDrawer({ open, title, subtitle, width = 'max-w-2xl', onClose, footer, children }) {
  // ESC 只关闭本内嵌抽屉（最上层）；有下拉菜单展开时交给菜单处理。
  // 是否允许关闭由 onClose 决定（封禁下发中不可关闭）
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      if (document.querySelector('[data-compact-select-menu], [data-combo-menu]')) return
      onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])
  if (!open) return null
  return createPortal(
    <div className="fixed inset-0 z-[130] bg-black/35" onMouseDown={onClose} role="presentation">
      <div
        className={`absolute inset-y-0 right-0 flex w-full ${width} flex-col overflow-hidden border-l border-border bg-background shadow-2xl`}
        onMouseDown={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-border px-5 py-3">
          <div>
            <div className="text-sm font-semibold text-foreground">{title}</div>
            {subtitle && <div className="mt-0.5 text-xs text-muted-foreground">{subtitle}</div>}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-muted-foreground transition hover:bg-muted hover:text-foreground"
            title="关闭"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-5" data-allow-scroll>{children}</div>
        {footer && (
          <div className="flex shrink-0 items-center justify-end gap-2 border-t border-border bg-muted/20 px-5 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}

// onOverlayChange({ open, busy })：内嵌抽屉打开 / 封禁下发中时同步给告警详情，
// 告警详情据此让 ESC 只关闭最上层，并在封禁下发中不响应 ESC
export default function AlertEntityDisposal({ detail, gptAnalysis, onOpenGpt, onOpenTicket, onOverlayChange }) {
  const entities = useMemo(() => buildEntities(detail), [detail])
  const gptResult = gptAnalysis?.status === 'success' ? (gptAnalysis.result || {}) : null
  const canBan = hasPermission('ban_workflow', 'edit')

  const [tab, setTab] = useState('external')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState(() => new Set())
  const [banMap, setBanMap] = useState({})
  const [banLoading, setBanLoading] = useState(false)
  const [deviceError, setDeviceError] = useState('')
  const [banTargets, setBanTargets] = useState(null)
  const [banForm, setBanForm] = useState({ level: 'medium', duration: '24h', reason: '' })
  const [banning, setBanning] = useState(false)
  const [intelTarget, setIntelTarget] = useState(null)

  const externalEntities = useMemo(() => entities.filter((e) => !e.internal), [entities])
  const hostEntities = useMemo(() => entities.filter((e) => e.internal), [entities])
  const sourceEntities = tab === 'external' ? externalEntities : hostEntities

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase()
    if (!kw) return sourceEntities
    return sourceEntities.filter((e) => (
      e.ip.toLowerCase().includes(kw)
      || String(e.asset || '').toLowerCase().includes(kw)
      || String(e.region || '').toLowerCase().includes(kw)
    ))
  }, [sourceEntities, keyword])

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const pageItems = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
  const pageIps = pageItems.map((e) => e.ip).filter(Boolean)
  const allPageSelected = pageIps.length > 0 && pageIps.every((ip) => selected.has(ip))
  const selectedEntities = sourceEntities.filter((e) => selected.has(e.ip))

  useEffect(() => {
    setPage(1)
  }, [tab, keyword])
  // 勾选随实体 Tab 重置；仅修改搜索词时保留已勾选的地址
  useEffect(() => {
    setSelected(new Set())
  }, [tab])

  // 封禁状态查询接口单次最多 20 个地址：按 20 个一批查询全部实体后合并结果
  const loadBanStatus = useCallback(async () => {
    const ips = [...new Set(entities.map((e) => e.ip).filter(Boolean))]
    if (!ips.length) {
      setBanMap({})
      setDeviceError('')
      return
    }
    setBanLoading(true)
    setDeviceError('')
    try {
      const next = {}
      let deviceError = ''
      for (let i = 0; i < ips.length; i += 20) {
        const res = await ticketApi.banStatus(ips.slice(i, i + 20))
        Object.entries(res?.results || {}).forEach(([ip, item]) => {
          next[ip] = { banned: Boolean(item?.banned), entry: item?.entry || null }
        })
        if (res?.device_error) deviceError = res.device_error
      }
      setBanMap(next)
      if (deviceError) setDeviceError(deviceError)
    } catch (e) {
      setDeviceError(e.message || '封禁状态查询失败')
    } finally {
      setBanLoading(false)
    }
  }, [entities])

  useEffect(() => {
    loadBanStatus()
  }, [loadBanStatus])

  const overlayOpen = Boolean(banTargets?.length || intelTarget)
  useEffect(() => {
    onOverlayChange?.({ open: overlayOpen, busy: banning })
    return () => onOverlayChange?.({ open: false, busy: false })
  }, [overlayOpen, banning, onOverlayChange])

  const aiConclusion = (entity) => {
    if (!gptAnalysis || gptAnalysis.status !== 'success') return '未分析'
    if (entity.roles.includes('src')) return gptResult?.verdict || '请人工确认'
    return '资产侧，请人工确认'
  }

  const aiFalsePositive = (entity) => {
    if (!gptResult) return '未分析'
    if (entity.roles.includes('src')) {
      return gptResult?.evidence?.ban_status || '未分析'
    }
    return gptResult?.evidence?.asset || gptResult?.evidence?.ban_status || '未分析'
  }

  const toggleOne = (ip) => {
    if (!ip) return
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(ip)) next.delete(ip)
      else next.add(ip)
      return next
    })
  }

  const togglePage = () => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (allPageSelected) pageIps.forEach((ip) => next.delete(ip))
      else pageIps.forEach((ip) => next.add(ip))
      return next
    })
  }

  const openBan = (targets) => {
    if (!canBan) {
      toast.error('您没有封禁权限（ban_workflow:edit）')
      return
    }
    const list = (Array.isArray(targets) ? targets : selectedEntities).filter((e) => e.ip)
    if (!list.length) {
      toast.warning('请先选择要封禁的实体')
      return
    }
    setBanTargets(list)
    setBanForm({
      level: riskLevelToBanLevel(gptResult?.risk_level),
      duration: '24h',
      reason: `告警实体处置：${detail?.alert_name || `#${detail?.id || ''}`}`,
    })
  }

  const submitBan = async () => {
    if (!banTargets?.length) return
    if (!banForm.reason.trim()) {
      toast.error('请填写封禁原因')
      return
    }
    const duration = BAN_DURATIONS.find((item) => item.value === banForm.duration) || BAN_DURATIONS[1]
    setBanning(true)
    const failed = []
    let created = 0
    for (const entity of banTargets) {
      try {
        const res = await banWorkflowApi.createManualBan({
          ip: entity.ip,
          ban_level: banForm.level,
          ban_duration: duration.seconds || 86400,
          is_permanent: duration.value === 'permanent',
          reason: banForm.reason.trim(),
          region: entity.region || '',
        })
        created += Number(res?.created_count || 0)
        if (Number(res?.skipped_count || 0) > 0) {
          toast.warning(`${entity.ip} 已在封禁中，已跳过`)
        }
      } catch (e) {
        failed.push(`${entity.ip}：${e.message || '封禁失败'}`)
      }
    }
    setBanning(false)
    if (created > 0) {
      toast.success(`已下发封禁 ${created} 个地址`)
      setBanTargets(null)
      setSelected(new Set())
      loadBanStatus()
    } else if (!failed.length) {
      toast.info('所选地址均已在封禁中，未重复下发')
      setBanTargets(null)
    }
    if (failed.length) {
      toast.error(`部分封禁失败：${failed.slice(0, 3).join('；')}`)
    }
  }

  const copySelected = async () => {
    const ips = selectedEntities.map((e) => e.ip).filter(Boolean)
    if (!ips.length) {
      toast.warning('请先选择实体')
      return
    }
    try {
      await navigator.clipboard.writeText(ips.join('\n'))
      toast.success(`已复制 ${ips.length} 个 IP`)
    } catch {
      toast.error('复制失败，请手动复制')
    }
  }

  const exportCsv = () => {
    if (!filtered.length) {
      toast.warning('暂无可导出的实体')
      return
    }
    const rows = [
      ['序号', 'IP地址', '角色', 'AI封禁结论', 'AI误封分析', '威胁情报标签', '地理位置', '最近活跃时', '处置状态'],
      ...filtered.map((entity, index) => [
        index + 1,
        entity.ip,
        entity.roleLabel,
        aiConclusion(entity),
        aiFalsePositive(entity),
        riskTagText(detail) || '未知',
        entity.region || '未知',
        fmtTime(detail?.occur_timestamp),
        statusText(entity, banMap, deviceError),
      ]),
    ]
    const csv = `\uFEFF${rows.map((row) => row.map(csvCell).join(',')).join('\n')}`
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `实体处置_${detail?.id || 'alert'}.csv`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  const renderActions = (entity) => {
    const banned = Boolean(banMap[entity.ip]?.banned)
    return (
      <div className="flex items-center gap-2 whitespace-nowrap">
        <button
          type="button"
          className={`text-xs ${banned ? 'cursor-not-allowed text-muted-foreground' : 'text-primary hover:underline'}`}
          disabled={banned || !entity.ip}
          onClick={() => openBan([entity])}
          title={banned ? '该地址已在封禁中' : '封禁该地址'}
        >
          {banned ? '已封禁' : '封禁地址'}
        </button>
        <button
          type="button"
          className="text-xs text-primary hover:underline"
          onClick={() => setIntelTarget(entity)}
        >
          查看情报
        </button>
        {tab === 'host' && onOpenTicket && (
          <button
            type="button"
            className="text-xs text-primary hover:underline"
            onClick={() => onOpenTicket(entity)}
          >
            发起工单
          </button>
        )}
      </div>
    )
  }

  const columns = tab === 'external'
    ? ['序号', 'IP地址', 'AI封禁结论', 'AI误封分析', '威胁情报标签', '地理位置', '最近活跃时', '处置状态', '操作']
    : ['序号', '主机 IP', '主机/资产名称', 'AI封禁结论', '威胁情报标签', '地理位置', '处置状态', '操作']

  return (
    <div className="space-y-3">
      {/* 实体分类 Tab */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border pb-2">
        <button
          type="button"
          onClick={() => setTab('external')}
          className={`rounded-full px-3 py-1 text-xs font-medium transition ${tab === 'external' ? 'bg-primary/10 text-primary ring-1 ring-primary/30' : 'text-muted-foreground hover:bg-muted'}`}
        >
          外网IP地址（{externalEntities.length}）
        </button>
        <button
          type="button"
          onClick={() => setTab('host')}
          className={`rounded-full px-3 py-1 text-xs font-medium transition ${tab === 'host' ? 'bg-primary/10 text-primary ring-1 ring-primary/30' : 'text-muted-foreground hover:bg-muted'}`}
        >
          主机（{hostEntities.length}）
        </button>
      </div>

      {/* 搜索 + 批量操作 */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            className={`${inputBaseCls} h-8 pl-8`}
            placeholder="输入 IP / 资产名称 / 归属地筛选"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        <Button size="sm" variant="secondary" onClick={() => openBan(selectedEntities)} disabled={!selectedEntities.length || !canBan}>
          <Ban className="h-3.5 w-3.5" />封禁地址
        </Button>
        <Button size="sm" variant="secondary" onClick={copySelected} disabled={!selectedEntities.length}>
          <Copy className="h-3.5 w-3.5" />复制IP
        </Button>
        <Button size="sm" variant="secondary" onClick={exportCsv} disabled={!filtered.length}>
          <Download className="h-3.5 w-3.5" />导出
        </Button>
        <Button size="sm" variant="secondary" onClick={loadBanStatus} disabled={banLoading} title="刷新封禁状态">
          <RefreshCw className={`h-3.5 w-3.5 ${banLoading ? 'animate-spin' : ''}`} />
        </Button>
      </div>

      {!canBan && (
        <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-warning">
          当前账号无封禁权限（ban_workflow:edit），仅可查看实体与情报。
        </div>
      )}
      {deviceError && (
        <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-warning">
          封禁状态查询不可用：{deviceError}，处置状态暂显示为「待确认」。
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full min-w-[880px] border-collapse text-xs">
          <thead className="bg-muted/60 text-muted-foreground">
            <tr>
              <th className="w-8 px-2 py-2 text-left">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-primary"
                  checked={allPageSelected}
                  onChange={togglePage}
                  aria-label="全选当前页"
                />
              </th>
              {columns.map((column) => (
                <th key={column} className="whitespace-nowrap px-2 py-2 text-left font-medium">{column}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pageItems.length === 0 ? (
              <tr>
                <td colSpan={columns.length + 1} className="px-3 py-10 text-center text-muted-foreground">
                  暂无实体数据
                </td>
              </tr>
            ) : pageItems.map((entity, index) => {
              const banned = Boolean(banMap[entity.ip]?.banned)
              const status = <EntityStatus entity={entity} banMap={banMap} loading={banLoading} deviceError={deviceError} />
              const common = [
                <input
                  key="check"
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-primary"
                  checked={selected.has(entity.ip)}
                  disabled={!entity.ip}
                  onChange={() => toggleOne(entity.ip)}
                />,
              ]
              return (
                <tr key={entity.ip || `entity-${index}`} className="border-t border-border/60 hover:bg-muted/30">
                  <td className="px-2 py-2">{common}</td>
                  {tab === 'external' ? (
                    <>
                      <td className="px-2 py-2 text-muted-foreground">{(page - 1) * PAGE_SIZE + index + 1}</td>
                      <td className="px-2 py-2 font-mono text-foreground">{entity.ip || '--'}</td>
                      <td className="max-w-[180px] px-2 py-2">
                        <span className="line-clamp-2 text-foreground" title={aiConclusion(entity)}>{aiConclusion(entity)}</span>
                      </td>
                      <td className="max-w-[200px] px-2 py-2">
                        <span className="line-clamp-2 text-muted-foreground" title={aiFalsePositive(entity)}>{aiFalsePositive(entity)}</span>
                      </td>
                      <td className="px-2 py-2">
                        <Badge variant={riskTagText(detail) ? 'warning' : 'neutral'}>{riskTagText(detail) || '未知'}</Badge>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-foreground">
                        <span className="inline-flex items-center gap-1"><Globe className="h-3 w-3 text-muted-foreground" />{entity.region || '未知'}</span>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-muted-foreground">{fmtTime(detail?.occur_timestamp)}</td>
                      <td className="px-2 py-2">{status}</td>
                      <td className="px-2 py-2">{renderActions(entity)}</td>
                    </>
                  ) : (
                    <>
                      <td className="px-2 py-2 text-muted-foreground">{(page - 1) * PAGE_SIZE + index + 1}</td>
                      <td className="px-2 py-2 font-mono text-foreground">{entity.ip || '--'}</td>
                      <td className="max-w-[220px] px-2 py-2">
                        <span className="inline-flex items-center gap-1 text-foreground">
                          <Server className="h-3 w-3 text-muted-foreground" />
                          {entity.asset || detail?.relate_asset_name || '未知'}
                        </span>
                      </td>
                      <td className="max-w-[180px] px-2 py-2">
                        <span className="line-clamp-2 text-foreground" title={aiConclusion(entity)}>{aiConclusion(entity)}</span>
                      </td>
                      <td className="px-2 py-2">
                        <Badge variant={riskTagText(detail) ? 'warning' : 'neutral'}>{riskTagText(detail) || '未知'}</Badge>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-foreground">{entity.region || '未知'}</td>
                      <td className="px-2 py-2">{status}</td>
                      <td className="px-2 py-2">{renderActions(entity)}</td>
                    </>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>共 {filtered.length} 项{selected.size > 0 ? `，已选 ${selected.size} 项` : ''}{banLoading ? '，正在查询封禁状态…' : ''}</span>
        {totalPages > 1 && (
        <div className="flex items-center gap-2">
          <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>上一页</Button>
          <span>{page} / {totalPages}</span>
          <Button size="sm" variant="secondary" disabled={page >= totalPages} onClick={() => setPage((p) => Math.min(totalPages, p + 1))}>下一页</Button>
        </div>
        )}
      </div>

      {/* 封禁抽屉 */}
      <EntityDrawer
        open={Boolean(banTargets?.length)}
        title="封禁地址"
        subtitle={`共 ${banTargets?.length || 0} 个目标 IP · 封禁将立即下发到阻断设备`}
        onClose={() => (banning ? null : setBanTargets(null))}
        footer={(
          <>
            <Button size="sm" variant="secondary" onClick={() => setBanTargets(null)} disabled={banning}>取消</Button>
            <Button size="sm" variant="primary" onClick={submitBan} loading={banning}>
              <Ban className="h-3.5 w-3.5" />确认封禁
            </Button>
          </>
        )}
      >
        <div className="space-y-4">
          <div className="rounded-lg border border-border bg-muted/30 p-3 text-xs">
            <div className="text-muted-foreground">封禁目标（{banTargets?.length || 0}）</div>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {(banTargets || []).map((entity) => (
                <span key={entity.ip} className="rounded border border-border bg-background px-2 py-1 font-mono text-[11px] text-foreground">
                  {entity.ip}
                  {entity.region ? <span className="ml-1 font-sans text-muted-foreground">· {entity.region}</span> : null}
                </span>
              ))}
            </div>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <div>
              <label className={labelCls}>封禁等级</label>
              <CompactSelect size="lg" block value={banForm.level} onChange={(e) => setBanForm((f) => ({ ...f, level: e.target.value }))}>
                {BAN_LEVELS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </CompactSelect>
            </div>
            <div>
              <label className={labelCls}>封禁时长</label>
              <CompactSelect size="lg" block value={banForm.duration} onChange={(e) => setBanForm((f) => ({ ...f, duration: e.target.value }))}>
                {BAN_DURATIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </CompactSelect>
            </div>
          </div>
          <div>
            <label className={labelCls}>封禁原因<span className="text-destructive">*</span></label>
            <textarea
              className={`${inputBaseCls} min-h-[96px] resize-y`}
              value={banForm.reason}
              onChange={(e) => setBanForm((f) => ({ ...f, reason: e.target.value }))}
              placeholder="请填写封禁原因，将写入封禁台账"
            />
          </div>
          <div className="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs leading-relaxed text-warning">
            封禁前请确认目标无误；如需解封，可在封禁工作台操作并保留本次处置记录。
          </div>
        </div>
      </EntityDrawer>

      {/* 情报抽屉 */}
      <EntityDrawer
        open={Boolean(intelTarget)}
        title="IP 情报详情"
        subtitle={intelTarget ? `${intelTarget.ip || '未知 IP'} · ${intelTarget.internal ? '内网IP' : '外网IP'}` : ''}
        width="max-w-3xl"
        onClose={() => setIntelTarget(null)}
        footer={(
          <>
            <Button size="sm" variant="secondary" onClick={() => setIntelTarget(null)}>关闭</Button>
            <Button size="sm" variant="primary" onClick={() => { setIntelTarget(null); onOpenGpt?.() }}>
              <ExternalLink className="h-3.5 w-3.5" />查看安全GPT分析
            </Button>
          </>
        )}
      >
        {intelTarget && (
          <div className="space-y-3 text-xs">
            <div className="grid gap-3 md:grid-cols-2">
              <div className="rounded-lg border border-border bg-muted/30 p-3">
                <div className="flex items-center gap-1.5 text-muted-foreground"><Globe className="h-3.5 w-3.5" />基础信息</div>
                <div className="mt-2 space-y-1.5">
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">IP</span><span className="font-mono text-foreground">{intelTarget.ip || '--'}</span></div>
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">归属地</span><span className="text-foreground">{intelTarget.region || '未知'}</span></div>
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">实体角色</span><span className="text-foreground">{intelTarget.roleLabel}</span></div>
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">内外网</span><span className="text-foreground">{intelTarget.internal ? '内网IP' : '外网IP'}</span></div>
                </div>
              </div>
              <div className="rounded-lg border border-border bg-muted/30 p-3">
                <div className="flex items-center gap-1.5 text-muted-foreground"><ShieldAlert className="h-3.5 w-3.5" />AI 研判</div>
                <div className="mt-2 space-y-1.5">
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">结论</span><span className="text-foreground">{gptResult?.verdict || '未分析'}</span></div>
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">风险等级</span><span className="text-foreground">{gptResult?.risk_level || '未知'}</span></div>
                  <div className="flex justify-between gap-3"><span className="text-muted-foreground">封禁状态</span><span className="text-foreground">{gptResult?.evidence?.ban_status || '未知'}</span></div>
                </div>
              </div>
            </div>
            <div className="rounded-lg border border-border bg-background p-3">
              <div className="flex items-center gap-1.5 text-muted-foreground"><ShieldCheck className="h-3.5 w-3.5" />威胁情报与资产</div>
              <p className="mt-1.5 whitespace-pre-wrap text-foreground">{gptResult?.evidence?.threat_intel || riskTagText(detail) || '暂无情报结论'}</p>
              <p className="mt-2 whitespace-pre-wrap text-muted-foreground">{gptResult?.evidence?.asset || intelTarget.asset || '未匹配到资产信息'}</p>
            </div>
            <div className="rounded-lg border border-border bg-background p-3">
              <div className="flex items-center gap-1.5 text-muted-foreground"><ScrollText className="h-3.5 w-3.5" />关联日志</div>
              <p className="mt-1.5 whitespace-pre-wrap text-foreground">{gptResult?.evidence?.related_log || '暂无关联日志结论'}</p>
            </div>
          </div>
        )}
      </EntityDrawer>
    </div>
  )
}
