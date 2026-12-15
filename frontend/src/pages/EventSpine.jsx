// 事件脊柱（L2）：原始事件持久化状态、DLQ 与重放
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, Clock4, Database, Loader2, Play, RefreshCw, RotateCw,
} from 'lucide-react'

import { eventSpine } from '../api/client'
import { confirm } from '../components/ConfirmDialog'
import { Badge, Button, Card, DataTable, PageContainer, PageHeader, SearchInput } from '../components/ui'
import { useAutoRefresh } from '../hooks/useAutoRefresh'
import { toast } from '../store/toastStore'
import { hasPermission } from '../utils/permissions'

const STATUS_META = {
  pending: { label: '待处理', variant: 'info', icon: Clock4 },
  processing: { label: '处理中', variant: 'primary', icon: Loader2 },
  done: { label: '已完成', variant: 'success', icon: CheckCircle2 },
  failed: { label: '失败（DLQ）', variant: 'danger', icon: AlertTriangle },
}

const MAX_ATTEMPTS = 3

export default function EventSpine() {
  const canEdit = hasPermission('device', 'edit')
  const [stats, setStats] = useState({})
  const [items, setItems] = useState([])
  const [status, setStatus] = useState('')
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(false)
  const [replayingId, setReplayingId] = useState(null)
  const [batchReplaying, setBatchReplaying] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [s, list] = await Promise.all([
        eventSpine.stats(),
        eventSpine.events(status),
      ])
      setStats(s || {})
      setItems(list.items || [])
    } catch (err) {
      toast.error(err.message || '加载事件脊柱失败')
    } finally {
      setLoading(false)
    }
  }, [status])

  useEffect(() => { load() }, [load])
  const { enabled: auto, toggle } = useAutoRefresh(load, { interval: 10000 })

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return items
    return items.filter((row) => [
      row.id, row.event_id, row.receiver_id, row.device_id,
      row.source_type, row.source_ip, row.transport, row.error,
    ].some((v) => String(v ?? '').toLowerCase().includes(q)))
  }, [items, search])

  const replayOne = async (row) => {
    setReplayingId(row.id)
    try {
      await eventSpine.replay(row.id)
      toast.success(`事件 #${row.id} 已重新入队`)
      load()
    } catch (err) {
      toast.error(err.message || '重放失败')
    } finally {
      setReplayingId(null)
    }
  }

  const batchReplay = async (target = 'failed') => {
    const label = STATUS_META[target]?.label || target
    const ok = await confirm({
      title: '批量重放',
      message: `将最早一批「${label}」事件重置为待处理并重新入队（单次最多 50 条），是否继续？`,
    })
    if (!ok) return
    setBatchReplaying(true)
    try {
      const res = await eventSpine.replayBatch(target, 50)
      toast.success(`已重新入队 ${res.replayed ?? 0} 条（${label}）`)
      load()
    } catch (err) {
      toast.error(err.message || '批量重放失败')
    } finally {
      setBatchReplaying(false)
    }
  }

  const cards = [
    { key: '', label: '全部事件', value: stats.total ?? 0, icon: Database, tone: 'text-primary' },
    { key: 'pending', label: '待处理', value: stats.pending ?? 0, icon: Clock4, tone: 'text-info' },
    { key: 'processing', label: '处理中', value: stats.processing ?? 0, icon: Loader2, tone: 'text-primary' },
    { key: 'done', label: '已完成', value: stats.done ?? 0, icon: CheckCircle2, tone: 'text-success' },
    { key: 'failed', label: '失败（DLQ）', value: stats.failed ?? 0, icon: AlertTriangle, tone: 'text-destructive' },
  ]

  const columns = [
    { key: 'id', header: 'ID', width: '80px', render: (row) => <span className="tabular-nums">#{row.id}</span> },
    {
      key: 'status', header: '状态', width: '120px',
      render: (row) => {
        const meta = STATUS_META[row.status] || { label: row.status, variant: 'neutral' }
        return <Badge variant={meta.variant}>{meta.label}</Badge>
      },
    },
    { key: 'source', header: '来源', width: '200px', render: (row) => (
      <div className="min-w-0">
        <div className="truncate font-mono text-xs text-foreground" title={row.source_ip || '--'}>{row.source_ip || '--'}</div>
        <div className="mt-0.5 text-xs text-muted-foreground">
          {row.source_type || '--'} / {row.transport || '--'}
        </div>
      </div>
    ) },
    {
      key: 'receiver_id', header: '接收器 / 设备', width: '130px',
      render: (row) => (
        <span className="font-mono text-xs text-muted-foreground">
          {row.receiver_id ?? '--'} / {row.device_id ?? '--'}
        </span>
      ),
    },
    {
      key: 'attempts', header: '尝试次数', width: '100px', numeric: true,
      render: (row) => (
        <span className={`tabular-nums ${row.attempts >= MAX_ATTEMPTS ? 'font-medium text-destructive' : 'text-muted-foreground'}`}>
          {row.attempts ?? 0}
        </span>
      ),
    },
    { key: 'received_at', header: '接收时间', width: '160px', render: (row) => <span className="font-mono text-xs text-muted-foreground">{row.received_at || '--'}</span> },
    { key: 'processed_at', header: '完成时间', width: '160px', render: (row) => <span className="font-mono text-xs text-muted-foreground">{row.processed_at || '--'}</span> },
    {
      key: 'error', header: '失败原因 / 备注', width: '220px',
      render: (row) => (
        <span className="block max-w-[220px] truncate text-xs text-muted-foreground" title={row.error || ''}>
          {row.error || '--'}
        </span>
      ),
    },
    {
      key: 'event_id', header: '事件 ID', width: '130px',
      render: (row) => <span className="block max-w-[120px] truncate font-mono text-xs text-muted-foreground" title={row.event_id}>{row.event_id || '--'}</span>,
    },
    {
      key: 'ops', header: '操作', width: '100px',
      render: (row) => (
        <Button
          size="sm"
          variant="ghost"
          disabled={!canEdit || replayingId === row.id}
          onClick={() => replayOne(row)}
        >
          <RotateCw size={14} className={replayingId === row.id ? 'animate-spin' : ''} />重放
        </Button>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        title="事件脊柱"
        extra="原始事件持久化、处理状态追踪；失败事件进入 DLQ，可单条或批量重放"
        actions={(
          <div className="flex items-center gap-2">
            <button
              className={`flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs transition ${
                auto ? 'border-primary/60 text-primary' : 'border-border text-muted-foreground hover:text-foreground'
              }`}
              onClick={toggle}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${auto ? 'animate-pulse bg-primary' : 'bg-muted-foreground'}`} />
              自动刷新 {auto ? '开' : '关'}
            </button>
            <Button variant="secondary" onClick={load} disabled={loading}>
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新
            </Button>
            <Button
              variant="secondary"
              disabled={!canEdit || batchReplaying}
              onClick={() => batchReplay('pending')}
            >
              <Play size={16} />重放待处理
            </Button>
            <Button
              disabled={!canEdit || batchReplaying}
              onClick={() => batchReplay('failed')}
            >
              <Play size={16} />重放失败
            </Button>
          </div>
        )}
      />

      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        {cards.map(({ key, label, value, icon: Icon, tone }) => {
          const active = status === key
          return (
            <button
              key={label}
              type="button"
              onClick={() => setStatus(key)}
              className={`card card-hover px-5 py-4 text-left transition-colors ${
                active ? 'border-primary/60 ring-1 ring-primary/40' : 'hover:border-primary/40'
              }`}
            >
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Icon className={`h-4 w-4 ${tone}`} /> {label}
              </div>
              <div className={`mt-1.5 text-2xl font-semibold tabular-nums ${active ? tone : 'text-foreground'}`}>
                {Number(value).toLocaleString('zh-CN')}
              </div>
            </button>
          )
        })}
      </div>

      <Card className="mt-4" bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <SearchInput value={search} onChange={setSearch} placeholder="搜索来源 IP / 接收器 / 失败原因" className="w-72" />
          <span className="text-xs text-muted-foreground">
            {status ? `筛选：${STATUS_META[status]?.label || status}` : '全部状态'} · 共 {filtered.length} 条（最多显示 100 条）
          </span>
        </div>
        <DataTable
          columns={columns}
          data={filtered}
          loading={loading}
          rowKey="id"
          emptyText="暂无事件"
          emptyDescription="事件经总线接入后会先写入事件脊柱，在此可查看处理状态并重放失败事件。"
        />
      </Card>
    </PageContainer>
  )
}
