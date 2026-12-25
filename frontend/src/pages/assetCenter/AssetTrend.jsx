import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { Badge, Card, ErrorState, PageContainer, PageHeader, Skeleton } from '../../components/ui'

const SYNC_VARIANT = { SUCCESS: 'success', PARTIAL: 'warning', FAILED: 'danger', UNKNOWN: 'neutral' }
const SYNC_LABELS = { SUCCESS: '成功', PARTIAL: '部分成功', FAILED: '失败', UNKNOWN: '未知' }

export default function AssetTrend() {
  const [data, setData] = useState(null)
  const [months, setMonths] = useState(12)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setData(await assetV7Api.trend({ months }))
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [months])

  useEffect(() => { load() }, [load])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  const kpi = data?.kpi || {}
  const series = data?.series || []
  const maxCategory = Math.max(1, ...(data?.categories || []).map((c) => c.count))
  const maxOrg = Math.max(1, ...(data?.orgs || []).map((o) => o.count))
  const maxMode = Math.max(1, ...(data?.inbound_modes || []).map((m) => m.count))

  return (
    <PageContainer>
      <PageHeader
        title="资产趋势看板"
        extra={<span className="text-xs text-muted-foreground">只统计资产信息总览里的已入库资产，发现池数字单独标注</span>}
        actions={
          <div className="flex items-center gap-2">
            <select className="input" value={months} onChange={(e) => setMonths(Number(e.target.value))}>
              <option value={6}>近 6 个月</option>
              <option value={12}>近 12 个月</option>
              <option value={24}>近 24 个月</option>
            </select>
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </div>
        }
      />

      {loading && !data && <Skeleton lines={8} className="mt-4" />}

      {data && (
        <>
          <div className="mt-4 grid grid-cols-2 gap-2 md:grid-cols-6">
            {[
              { label: '期末真资产总量', value: kpi.total_in_use },
              { label: '本月新增入库', value: kpi.current_month_inbound },
              { label: '本月退库', value: kpi.current_month_outbound },
              { label: '本月净增', value: kpi.current_month_net },
              { label: '流转中（待入库确认）', value: kpi.pending_inbound },
              { label: '数据完整率', value: kpi.completeness == null ? '—' : `${kpi.completeness}%` },
            ].map((item) => (
              <Card key={item.label}>
                <div className="text-xs text-muted-foreground">{item.label}</div>
                <div className="mt-1 text-xl font-medium tabular-nums">{item.value ?? '—'}</div>
              </Card>
            ))}
          </div>

          <Card className="mt-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="text-sm font-medium">月度入库 / 退库 / 净增</div>
              <span className="text-xs text-muted-foreground">统计时间 {data.as_of}</span>
            </div>
            <div className="overflow-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="py-2 pr-4">月份</th>
                    <th className="py-2 pr-4">新增入库</th>
                    <th className="py-2 pr-4">退库</th>
                    <th className="py-2 pr-4">净增</th>
                    <th className="py-2 pr-4">期末总量</th>
                  </tr>
                </thead>
                <tbody>
                  {series.map((row) => (
                    <tr key={row.month} className="border-t border-border/60">
                      <td className="py-2 pr-4 font-mono text-xs">{row.month}</td>
                      <td className="py-2 pr-4 tabular-nums">{row.inbound}</td>
                      <td className="py-2 pr-4 tabular-nums">{row.outbound}</td>
                      <td className={`py-2 pr-4 tabular-nums ${row.net > 0 ? 'text-danger' : row.net < 0 ? 'text-success' : ''}`}>
                        {row.net > 0 ? `+${row.net}` : row.net}
                      </td>
                      <td className="py-2 pr-4 tabular-nums">{row.period_end}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Card>
              <div className="mb-3 text-sm font-medium">资产类别分布</div>
              {(data.categories || []).length === 0 && <div className="text-sm text-muted-foreground">暂无数据</div>}
              <div className="space-y-2">
                {(data.categories || []).map((item) => (
                  <div key={item.code} className="flex items-center gap-2 text-xs">
                    <span className="w-24 shrink-0 text-muted-foreground">{item.name}</span>
                    <div className="h-2 flex-1 rounded-full bg-muted">
                      <div className="h-2 rounded-full bg-brand" style={{ width: `${(item.count / maxCategory) * 100}%` }} />
                    </div>
                    <span className="w-10 text-right tabular-nums">{item.count}</span>
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <div className="mb-3 text-sm font-medium">所属单位 Top10</div>
              {(data.orgs || []).length === 0 && <div className="text-sm text-muted-foreground">暂无数据</div>}
              <div className="space-y-2">
                {(data.orgs || []).map((item) => (
                  <div key={`${item.org_node_id}-${item.org_name}`} className="flex items-center gap-2 text-xs">
                    <span className="w-28 shrink-0 truncate text-muted-foreground" title={item.org_name}>{item.org_name}</span>
                    <div className="h-2 flex-1 rounded-full bg-muted">
                      <div className="h-2 rounded-full bg-brand" style={{ width: `${(item.count / maxOrg) * 100}%` }} />
                    </div>
                    <span className="w-10 text-right tabular-nums">{item.count}</span>
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <div className="mb-3 text-sm font-medium">入库方式构成</div>
              {(data.inbound_modes || []).length === 0 && <div className="text-sm text-muted-foreground">暂无数据</div>}
              <div className="space-y-2">
                {(data.inbound_modes || []).map((item) => (
                  <div key={item.code} className="flex items-center gap-2 text-xs">
                    <span className="w-24 shrink-0 text-muted-foreground">{item.name}</span>
                    <div className="h-2 flex-1 rounded-full bg-muted">
                      <div className="h-2 rounded-full bg-brand" style={{ width: `${(item.count / maxMode) * 100}%` }} />
                    </div>
                    <span className="w-10 text-right tabular-nums">{item.count}</span>
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <div className="mb-3 text-sm font-medium">数据质量</div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-muted-foreground">待补归属单位</span><span className="tabular-nums">{data.quality?.missing_org ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">待补资产类别</span><span className="tabular-nums">{data.quality?.missing_category ?? 0}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">待补关联系统</span><span className="tabular-nums">{data.quality?.missing_system ?? 0}</span></div>
              </div>
            </Card>
          </div>

          <Card className="mt-4">
            <div className="mb-3 text-sm font-medium">发现来源同步状态（数据不全会在此标注）</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-4">来源</th>
                  <th className="py-2 pr-4">最近状态</th>
                  <th className="py-2 pr-4">最近成功时间</th>
                  <th className="py-2 pr-4">影响对象</th>
                  <th className="py-2 pr-4">说明</th>
                </tr>
              </thead>
              <tbody>
                {(data.sync_states || []).map((row) => (
                  <tr key={row.source_code} className="border-t border-border/60">
                    <td className="py-2 pr-4">{row.source_name}</td>
                    <td className="py-2 pr-4">
                      <Badge variant={SYNC_VARIANT[row.last_status] || 'neutral'}>
                        {SYNC_LABELS[row.last_status] || row.last_status}
                      </Badge>
                    </td>
                    <td className="py-2 pr-4 text-xs">{row.last_success_at || '—'}</td>
                    <td className="py-2 pr-4 font-mono text-xs">{row.affected_entity || '—'}</td>
                    <td className="py-2 pr-4 text-xs text-muted-foreground">{row.message || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}
    </PageContainer>
  )
}
