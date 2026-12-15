// XDR 查询游标与预算（D3）：分页续查进度、预算消耗与失败查看
import { useCallback, useEffect, useMemo, useState } from 'react'
import { ListTree, RefreshCw } from 'lucide-react'

import { xdrQueries } from '../api/client'
import { Badge, Button, Card, CompactSelect, PageContainer, PageHeader } from '../components/ui'
import { toast } from '../store/toastStore'

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'active', label: '进行中' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
]

const STATUS_VARIANT = { active: 'info', completed: 'success', failed: 'danger' }
const STATUS_LABEL = { active: '进行中', completed: '已完成', failed: '失败' }

export default function XdrQueries() {
  const [stats, setStats] = useState({})
  const [items, setItems] = useState([])
  const [status, setStatus] = useState('')
  const [loading, setLoading] = useState(false)

  const load = useCallback(() => {
    setLoading(true)
    Promise.all([
      xdrQueries.stats(),
      xdrQueries.cursors({ status, limit: 200 }),
    ]).then(([s, list]) => {
      setStats(s || {})
      setItems(list.items || [])
    }).catch((err) => toast.error(err.message || '查询游标加载失败'))
      .finally(() => setLoading(false))
  }, [status])

  useEffect(() => { load() }, [load])

  const cards = useMemo(() => ([
    { label: '全部游标', value: stats.total },
    { label: '进行中', value: stats.active },
    { label: '已完成', value: stats.completed },
    { label: '失败', value: stats.failed },
    { label: '累计行数', value: stats.rows_retrieved },
  ]), [stats])

  return (
    <PageContainer>
      <PageHeader
        title="XDR 查询游标"
        extra="Agent 查询 XDR 详情日志时的分页续查与单轮预算记录；同一 run + 查询自动续查，不重复拉取"
        actions={(
          <div className="flex items-center gap-2">
            <CompactSelect value={status} onChange={(e) => setStatus(e.target.value)} size="lg" className="w-[130px]">
              {STATUS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </CompactSelect>
            <Button variant="secondary" onClick={load} disabled={loading}>
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新
            </Button>
          </div>
        )}
      />

      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-5">
        {cards.map(({ label, value }) => (
          <div key={label} className="card px-5 py-4">
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <ListTree className="h-4 w-4 text-primary" /> {label}
            </div>
            <div className="mt-1.5 text-2xl font-semibold tabular-nums text-foreground">
              {Number(value || 0).toLocaleString('zh-CN')}
            </div>
          </div>
        ))}
      </div>

      <Card className="mt-4" bodyClassName="p-0">
        <div className="max-h-[62vh] overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-muted">
              <tr>
                <th className="px-3 py-2">ID</th>
                <th className="px-3 py-2">Run</th>
                <th className="px-3 py-2">接口</th>
                <th className="px-3 py-2">状态</th>
                <th className="px-3 py-2">翻页</th>
                <th className="px-3 py-2">累计行数</th>
                <th className="px-3 py-2">更新时间</th>
                <th className="px-3 py-2">备注</th>
              </tr>
            </thead>
            <tbody>
              {loading && items.length === 0 ? (
                <tr><td colSpan={8} className="px-3 py-10 text-center text-muted-foreground">加载中…</td></tr>
              ) : items.length === 0 ? (
                <tr><td colSpan={8} className="px-3 py-10 text-center text-muted-foreground">暂无查询游标</td></tr>
              ) : items.map((row) => (
                <tr key={row.id} className="border-t border-border hover:bg-accent">
                  <td className="px-3 py-2 tabular-nums">#{row.id}</td>
                  <td className="max-w-[150px] truncate px-3 py-2 font-mono text-muted-foreground" title={row.run_id || ''}>{row.run_id || '--'}</td>
                  <td className="max-w-[300px] truncate px-3 py-2 font-mono" title={`${row.method} ${row.path}`}>{row.method} {row.path}</td>
                  <td className="px-3 py-2">
                    <Badge variant={STATUS_VARIANT[row.status] || 'neutral'}>{STATUS_LABEL[row.status] || row.status}</Badge>
                  </td>
                  <td className="px-3 py-2 tabular-nums">{row.pages_done}</td>
                  <td className="px-3 py-2 tabular-nums">{Number(row.rows_retrieved || 0).toLocaleString('zh-CN')}</td>
                  <td className="px-3 py-2 text-muted-foreground">{row.updated_at || '--'}</td>
                  <td className="max-w-[220px] truncate px-3 py-2 text-muted-foreground" title={row.error || ''}>{row.error || '--'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </PageContainer>
  )
}
