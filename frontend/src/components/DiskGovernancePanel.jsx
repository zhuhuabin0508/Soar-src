import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { HardDrive, RefreshCw, Save, Eye, Play, Loader2 } from 'lucide-react'
import { diskGovernanceApi } from '../api/diskGovernance'
import { toast } from '../store/toastStore'
import { confirm } from './ConfirmDialog'
import { ErrorState } from './ui'
import { inputBaseCls, labelCls } from './property/FormControls'

// 清理触发原因 → 展示文案
const REASON_LABELS = {
  retention: '按保留天数',
  capacity: '按容量',
  module_threshold: '模块磁盘阈值',
  global_threshold: '全局磁盘阈值',
}
const ACTION_LABELS = { update: '修改配置', execute: '手动清理', cleanup: '自动清理' }
const FIELD_LABELS = {
  enabled: '自动清理',
  retention_days: '保留天数',
  max_storage_mb: '最大容量',
  disk_threshold_pct: '磁盘阈值',
  'global.enabled': '全局自动清理',
  'global.disk_threshold_pct': '全局磁盘阈值',
  'global.target_pct': '目标使用率',
}

// 字节数自动换算为易读单位
function formatBytes(bytes) {
  const n = Number(bytes) || 0
  if (n >= 1024 ** 4) return `${(n / 1024 ** 4).toFixed(2)} TB`
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`
  if (n >= 1024) return `${(n / 1024).toFixed(0)} KB`
  return `${n} B`
}

const formatTime = (iso) => (iso ? String(iso).replace('T', ' ').slice(0, 16) : '—')

// 行内数字输入（宽度固定，避免挤占其他列）
function NumInput({ value, onChange, placeholder, disabled, min = 0, max, suffix }) {
  return (
    <div className="flex items-center gap-1">
      <input
        type="number"
        min={min}
        max={max}
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        className={`${inputBaseCls} h-8 w-[88px] px-2 py-1 text-xs disabled:opacity-60`}
      />
      {suffix && <span className="shrink-0 text-xs text-muted-foreground">{suffix}</span>}
    </div>
  )
}

// 开关（与安全设置页风格一致）
function Toggle({ checked, onChange, disabled }) {
  return (
    <button
      type="button"
      disabled={disabled}
      aria-checked={checked}
      role="switch"
      onClick={() => onChange(!checked)}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-all hover:ring-2 hover:ring-primary/30 disabled:opacity-60 disabled:hover:ring-0 ${checked ? 'bg-primary' : 'bg-input'}`}
    >
      <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${checked ? 'left-[18px]' : 'left-0.5'}`} />
    </button>
  )
}

// 占用进度条（颜色随占用率变化）
function UsageBar({ percent, threshold }) {
  const cls = percent >= 90 ? 'bg-destructive' : percent >= 75 ? 'bg-warning' : 'bg-primary'
  return (
    <div className="relative h-2 w-full overflow-visible rounded-full bg-muted">
      <div className={`h-2 rounded-full transition-all duration-500 ${cls}`} style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
      {threshold > 0 && (
        <span className="absolute -top-1 h-4 w-0.5 rounded bg-foreground/60" style={{ left: `${threshold}%` }} title={`阈值 ${threshold}%`} />
      )}
    </div>
  )
}

const thCls = 'px-3 py-2 text-left text-xs font-medium text-muted-foreground whitespace-nowrap'
const tdCls = 'px-3 py-2 text-xs text-foreground whitespace-nowrap'

/**
 * 磁盘管控面板（系统设置 Tab）。
 * - 各模块独立配置保留天数 / 最大容量 / 磁盘阈值，保存后立即生效；
 * - 配置修改与每次清理均可在「操作日志」中追溯。
 */
export default function DiskGovernancePanel({ canEdit, onDirtyChange }) {
  const [status, setStatus] = useState(null)
  const [logs, setLogs] = useState({ total: 0, logs: [] })
  const [draft, setDraft] = useState(null)
  const [orig, setOrig] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [busyKey, setBusyKey] = useState('')
  // 最新的「是否有未保存修改」标记（异步请求返回时读取，避免用到过期的闭包值）
  const dirtyRef = useRef(false)
  // 手动清理后的延时刷新定时器（组件卸载时清除）
  const refreshTimerRef = useRef(null)

  const applyStatus = useCallback((data) => {
    setStatus(data)
    const next = {
      global: { ...data.global },
      modules: Object.fromEntries(data.modules.map((m) => [m.key, { ...m.config }])),
    }
    setDraft(next)
    setOrig(JSON.stringify(next))
  }, [])

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const [data, logData] = await Promise.all([diskGovernanceApi.getStatus(), diskGovernanceApi.logs(20)])
      // 响应返回时再次判断：请求在途期间产生未保存修改时，不用服务端数据覆盖表单（仅刷新状态与日志）
      if (dirtyRef.current) setStatus(data)
      else applyStatus(data)
      setLogs(logData)
      setError('')
    } catch (err) {
      setError(err.message || '加载磁盘管控数据失败')
    } finally {
      setLoading(false)
    }
  }, [applyStatus])

  useEffect(() => { load() }, [load])

  const dirty = draft ? JSON.stringify(draft) !== orig : false
  dirtyRef.current = dirty
  useEffect(() => { onDirtyChange?.(dirty) }, [dirty, onDirtyChange])

  // 面板数据定时刷新（有未保存修改时不覆盖表单）
  useEffect(() => {
    const timer = setInterval(() => { if (!dirty) load(true) }, 30000)
    return () => clearInterval(timer)
  }, [dirty, load])

  // 手动清理后的延时刷新定时器：组件卸载时清除，避免离开页面后仍发起请求
  useEffect(() => () => clearTimeout(refreshTimerRef.current), [])

  // 尚未加载到配置（draft 为空）时不修改，避免读取空数据报错
  const setGlobal = (field) => (value) =>
    setDraft((d) => (d ? { ...d, global: { ...d.global, [field]: value } } : d))
  const setModule = (key) => (field) => (value) =>
    setDraft((d) => (d ? { ...d, modules: { ...d.modules, [key]: { ...d.modules[key], [field]: value } } } : d))

  const handleSave = async () => {
    const body = {
      global_config: { ...draft.global },
      modules: Object.fromEntries(Object.entries(draft.modules).map(([k, v]) => [k, { ...v }])),
    }
    setSaving(true)
    try {
      const res = await diskGovernanceApi.update(body)
      applyStatus(res.status)
      const n = Object.keys(res.changes || {}).length
      toast.success(n ? `已保存 ${n} 项配置并立即生效` : '配置无变化')
      load(true)
    } catch (err) {
      toast.error(`保存失败：${err.message || err}`)
    } finally {
      setSaving(false)
    }
  }

  const handlePreview = async (m) => {
    setBusyKey(`preview:${m.key}`)
    try {
      const res = await diskGovernanceApi.preview(m.key)
      const days = res.retention_days
      toast.info(
        days === 0
          ? `「${m.name}」未启用按时间清理`
          : res.expired_rows > 0
            ? `「${m.name}」预计清理 ${res.expired_rows} 行（${formatBytes(res.estimated_bytes)}）`
            : `「${m.name}」没有超过 ${days} 天的数据`,
      )
    } catch (err) {
      toast.error(`预估失败：${err.message || err}`)
    } finally {
      setBusyKey('')
    }
  }

  const handleCleanup = async (m) => {
    const ok = await confirm({
      title: '立即清理',
      message: `将按「${m.name}」当前配置的规则立即清理最早的数据，该操作不可恢复，是否继续？`,
      confirmText: '立即清理',
      cancelText: '取消',
      variant: 'danger',
    })
    if (!ok) return
    setBusyKey(`cleanup:${m.key}`)
    try {
      await diskGovernanceApi.cleanup(m.key)
      toast.success('已提交后台执行，稍后自动刷新结果')
      clearTimeout(refreshTimerRef.current)
      refreshTimerRef.current = setTimeout(() => load(true), 5000)
    } catch (err) {
      toast.error(`清理失败：${err.message || err}`)
    } finally {
      setBusyKey('')
    }
  }

  const disk = status?.disk
  const diskPercent = disk?.percent ?? 0
  const threshold = draft?.global?.disk_threshold_pct ?? 0

  const renderLog = (row) => {
    let detail = row.detail
    try { detail = JSON.parse(row.detail) } catch { /* 保留原文本 */ }
    let text = ''
    if (row.action === 'cleanup' && detail && typeof detail === 'object') {
      const reason = String(detail.reason || '').split('+').filter(Boolean).map((r) => REASON_LABELS[r] || r).join('、')
      text = `${detail.module}：删除 ${detail.deleted_rows} 行，释放约 ${formatBytes((detail.released_mb || 0) * 1024 ** 2)}${reason ? `（${reason}）` : ''}`
    } else if (row.action === 'update' && detail?.changes) {
      text = Object.entries(detail.changes)
        .map(([k, v]) => {
          const label = FIELD_LABELS[k] || k
          const fmt = (x) => (typeof x === 'boolean' ? (x ? '开启' : '关闭') : x)
          return `${label}：${fmt(v.from)} → ${fmt(v.to)}`
        })
        .join('；')
    } else if (detail?.module) {
      text = `触发模块：${detail.module}`
    } else {
      text = typeof detail === 'string' ? detail : ''
    }
    return (
      <div className="flex items-start gap-3 border-b border-border px-4 py-2 last:border-b-0">
        <span className="w-32 shrink-0 truncate text-xs text-muted-foreground">{formatTime(row.created_at)}</span>
        <span className="w-16 shrink-0 truncate text-xs text-foreground">{row.username || 'system'}</span>
        <span className="w-20 shrink-0">
          <span className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">{ACTION_LABELS[row.action] || row.action}</span>
        </span>
        <span className="min-w-0 flex-1 truncate text-xs text-foreground" title={text}>{text}</span>
      </div>
    )
  }

  if (loading && !status) {
    return <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">加载中...</div>
  }

  // 首次加载失败（尚未拿到配置数据）：只显示错误状态与重试按钮，不渲染可编辑表单
  if (!draft) {
    return <ErrorState description={error || '加载磁盘管控数据失败'} onRetry={() => load()} />
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4">
      {error && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2 text-sm text-destructive">{error}</div>
      )}

      {/* 磁盘概览 + 全局设置 */}
      <div className="rounded-lg border border-border bg-card p-4 shadow-sm">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <HardDrive className="h-4 w-4 shrink-0 text-primary" />
            <h3 className="text-sm font-semibold text-foreground">磁盘概览</h3>
            <span className="text-xs text-muted-foreground">
              {disk ? `已用 ${formatBytes(disk.used_bytes)} / ${formatBytes(disk.total_bytes)}，可用 ${formatBytes(disk.free_bytes)}` : ''}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">
              {status?.last_run?.last_run_at ? `上次检查 ${formatTime(status.last_run.last_run_at)}` : '等待首次检查'}
            </span>
            <button type="button" onClick={() => load()} className="btn-secondary btn-sm inline-flex items-center">
              <RefreshCw className={`mr-1 h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />刷新
            </button>
            {canEdit && (
              <button type="button" onClick={handleSave} disabled={saving || !dirty}
                className={`btn-primary btn-sm inline-flex items-center ${dirty ? 'ring-2 ring-primary/30' : ''}`}>
                <Save className="mr-1 h-3.5 w-3.5" />{saving ? '保存中…' : '保存变更'}
              </button>
            )}
          </div>
        </div>
        <UsageBar percent={diskPercent} threshold={threshold} />
        <div className="mt-3 flex flex-wrap items-center gap-x-8 gap-y-3">
          <div className="flex items-center gap-2">
            <span className={labelCls}>磁盘使用率</span>
            <span className={`text-sm font-semibold ${diskPercent >= 90 ? 'text-destructive' : diskPercent >= 75 ? 'text-warning' : 'text-foreground'}`}>
              {diskPercent}%
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className={labelCls}>全局自动清理</span>
            <Toggle checked={!!draft?.global?.enabled} onChange={setGlobal('enabled')} disabled={saving || !canEdit} />
          </div>
          <div className="flex items-center gap-2">
            <span className={labelCls}>全局磁盘阈值</span>
            <NumInput value={draft?.global?.disk_threshold_pct} onChange={setGlobal('disk_threshold_pct')} min={50} max={99} suffix="%" disabled={saving || !canEdit} />
          </div>
          <div className="flex items-center gap-2">
            <span className={labelCls}>触发后回落至</span>
            <NumInput value={draft?.global?.target_pct} onChange={setGlobal('target_pct')} min={10} max={98} suffix="%" disabled={saving || !canEdit} />
          </div>
          {dirty && canEdit && (
            <span className="rounded bg-warning/15 px-2 py-0.5 text-xs text-warning">有未保存的更改，保存后立即生效</span>
          )}
        </div>
      </div>

      {/* 模块规则 */}
      <div className="rounded-lg border border-border bg-card shadow-sm">
        <div className="flex items-center gap-2 border-b border-border px-4 py-3">
          <h3 className="text-sm font-semibold text-foreground">模块清理规则</h3>
          <span className="text-xs text-muted-foreground">各模块互不影响；填写 0 表示不启用该项规则</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse">
            <thead>
              <tr className="border-b border-border bg-muted/40">
                <th className={thCls}>模块</th>
                <th className={thCls}>当前占用</th>
                <th className={thCls}>最早数据</th>
                <th className={thCls}>自动清理</th>
                <th className={thCls}>保留天数</th>
                <th className={thCls}>最大容量 (MB)</th>
                <th className={thCls}>磁盘阈值</th>
                <th className={thCls}>上次清理</th>
                <th className={thCls}>操作</th>
              </tr>
            </thead>
            <tbody>
              {(status?.modules || []).map((m) => {
                const cfg = draft?.modules?.[m.key] || m.config
                const pending = m.storage_bytes - m.effective_bytes
                const moduleDiskPct = disk?.total_bytes ? (m.effective_bytes / disk.total_bytes) * 100 : 0
                return (
                  <tr key={m.key} className="border-b border-border last:border-b-0 hover:bg-muted/20">
                    <td className={tdCls}>
                      <div className="font-medium">{m.name}</div>
                      <div className="text-xs text-muted-foreground">{m.table}</div>
                    </td>
                    <td className={tdCls}>
                      <div title={`物理占用 ${formatBytes(m.storage_bytes)}`}>{formatBytes(m.effective_bytes)}</div>
                      {pending > 0 && <div className="text-xs text-muted-foreground">物理 {formatBytes(m.storage_bytes)}</div>}
                    </td>
                    <td className={`${tdCls} text-muted-foreground`}>{formatTime(m.oldest_at)}</td>
                    <td className={tdCls}><Toggle checked={!!cfg.enabled} onChange={setModule(m.key)('enabled')} disabled={saving || !canEdit} /></td>
                    <td className={tdCls}>
                      <div className="flex items-center gap-1">
                        <NumInput value={cfg.retention_days} onChange={setModule(m.key)('retention_days')} placeholder="0" min={m.shared_retention ? 7 : 0} max={m.shared_retention ? 365 : 3650} suffix="天" disabled={saving || !canEdit} />
                        {m.shared_retention && <span className="text-xs text-muted-foreground" title="与日志中心共用同一配置">共用</span>}
                      </div>
                    </td>
                    <td className={tdCls}><NumInput value={cfg.max_storage_mb} onChange={setModule(m.key)('max_storage_mb')} placeholder="0" min={0} suffix="MB" disabled={saving || !canEdit} /></td>
                    <td className={tdCls}>
                      <div className="flex items-center gap-2">
                        <NumInput value={cfg.disk_threshold_pct} onChange={setModule(m.key)('disk_threshold_pct')} placeholder="0" min={0} max={99} suffix="%" disabled={saving || !canEdit} />
                        <span className="text-xs text-muted-foreground" title="模块有效占用 / 磁盘总容量">({moduleDiskPct.toFixed(1)}%)</span>
                      </div>
                    </td>
                    <td className={`${tdCls} text-muted-foreground`}>
                      {m.last_cleanup_at ? (
                        <div title={REASON_LABELS[m.last_reason] || m.last_reason}>
                          {formatTime(m.last_cleanup_at)}
                          <div>删除 {m.last_deleted} 行</div>
                        </div>
                      ) : '—'}
                    </td>
                    <td className={tdCls}>
                      <div className="flex items-center gap-1">
                        <button type="button" onClick={() => handlePreview(m)} disabled={busyKey === `preview:${m.key}`}
                          className="btn-secondary btn-sm inline-flex items-center" title="预估按保留天数会清理的数据量">
                          {busyKey === `preview:${m.key}` ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Eye className="mr-1 h-3.5 w-3.5" />}预估
                        </button>
                        {canEdit && (
                          <button type="button" onClick={() => handleCleanup(m)} disabled={busyKey === `cleanup:${m.key}`}
                            className="btn-secondary btn-sm inline-flex items-center hover:!border-destructive/40 hover:!text-destructive" title="按当前规则立即清理">
                            <Play className="mr-1 h-3.5 w-3.5" />立即清理
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* 操作日志 */}
      <div className="rounded-lg border border-border bg-card shadow-sm">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-foreground">操作日志</h3>
            <span className="text-xs text-muted-foreground">配置修改、手动触发与每次自动清理均会记录</span>
          </div>
          <span className="text-xs text-muted-foreground">共 {logs.total} 条</span>
        </div>
        {logs.logs.length === 0 ? (
          <div className="px-4 py-6 text-center text-xs text-muted-foreground">暂无操作记录</div>
        ) : (
          <div>{logs.logs.map((row) => <Fragment key={row.id}>{renderLog(row)}</Fragment>)}</div>
        )}
      </div>
    </div>
  )
}
