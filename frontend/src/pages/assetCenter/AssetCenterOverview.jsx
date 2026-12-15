import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import ReactECharts from 'echarts-for-react'
import {
  Activity, Boxes, Globe, List as ListIcon, RefreshCw, Server, ShieldAlert, Users,
} from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { PageContainer, PageHeader, Card, ErrorState } from '../../components/ui'

const CHART_COLORS = ['#6366f1', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#06b6d4']

const STATUS_META = {
  success: { label: '成功', cls: 'bg-success/15 text-success' },
  partial: { label: '部分完成', cls: 'bg-warning/15 text-warning' },
  failed: { label: '失败', cls: 'bg-destructive/15 text-destructive' },
  running: { label: '同步中', cls: 'bg-primary/15 text-primary' },
}

function KpiCard({ icon: Icon, label, value, sub, color = '#6366f1' }) {
  return (
    <Card className="flex items-center gap-4 p-4">
      <div
        className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl"
        style={{ background: `${color}20`, color }}
      >
        <Icon className="h-5 w-5" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="text-xs text-muted-foreground">{label}</div>
        <div className="mt-0.5 text-2xl font-bold tabular-nums text-foreground">
          {value == null ? '--' : Number(value).toLocaleString()}
        </div>
        {sub && <div className="mt-0.5 text-xs text-muted-foreground">{sub}</div>}
      </div>
    </Card>
  )
}

function ChartCard({ title, children }) {
  return (
    <Card className="flex flex-col">
      <div className="border-b border-border px-5 py-3">
        <h3 className="text-sm font-semibold text-foreground">{title}</h3>
      </div>
      <div className="min-w-0 flex-1 p-3">{children}</div>
    </Card>
  )
}

function BarChart({ rows, labelKey = 'key', name = '数量' }) {
  const option = {
    grid: { left: 40, right: 16, top: 16, bottom: 48 },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category',
      data: rows.map((row) => row[labelKey] || '未知'),
      axisLabel: { color: '#94a3b8', rotate: rows.length > 6 ? 28 : 0, width: 90, overflow: 'truncate' },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#94a3b8' },
      splitLine: { lineStyle: { color: 'rgba(148,163,184,.16)' } },
    },
    series: [{ type: 'bar', name, data: rows.map((row) => row.count), barMaxWidth: 34, itemStyle: { color: '#6366f1' } }],
  }
  return <ReactECharts option={option} style={{ height: 250 }} notMerge lazyUpdate />
}

export default function AssetCenterOverview() {
  const navigate = useNavigate()
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setData(await assetCenterApi.overview())
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  const kpi = data?.kpi || {}
  const bySource = data?.by_source || []
  const byType = data?.by_type || []
  const byOs = data?.by_os || []
  const byDepartment = data?.by_department || []
  const freshness = data?.freshness || []

  const pieOption = {
    tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
    legend: { bottom: 0, type: 'scroll', textStyle: { color: '#94a3b8' } },
    color: CHART_COLORS,
    series: [{
      type: 'pie',
      radius: ['42%', '68%'],
      center: ['50%', '44%'],
      avoidLabelOverlap: true,
      label: { color: '#cbd5e1', formatter: '{b}\n{d}%' },
      data: bySource.map((item) => ({ name: item.label, value: item.count })),
    }],
  }

  return (
    <PageContainer>
      <PageHeader
        title="资产信息总览"
        extra={<span className="text-xs text-muted-foreground">发现资产口径 · 5 张主机表</span>}
        actions={
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            <button type="button" className="btn-primary btn-sm" onClick={() => navigate('/assets/center/list')}>
              <ListIcon className="mr-1 h-4 w-4" /> 待认领资产
            </button>
          </>
        }
      />

      <div className="mt-4 grid grid-cols-2 gap-3 xl:grid-cols-4">
        <KpiCard icon={Boxes} label="资产总数" value={kpi.total} sub="5 张主机表汇总" color="#6366f1" />
        <KpiCard icon={Activity} label="在线资产" value={kpi.online} sub={`离线 ${kpi.offline ?? 0} / 未知 ${kpi.unknown ?? 0}`} color="#10b981" />
        <KpiCard icon={Users} label="部门数" value={kpi.departments} sub="去空去重" color="#8b5cf6" />
        <KpiCard icon={ShieldAlert} label="组件总数" value={kpi.components} sub="青藤/天擎/椒图" color="#f59e0b" />
        <KpiCard icon={Globe} label="暴露 IP" value={kpi.exposure_ips} sub="内网资产测绘" color="#06b6d4" />
        <KpiCard icon={Server} label="暴露端口" value={kpi.exposure_services} sub="测绘端口服务" color="#ef4444" />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ChartCard title="按来源分布">
          {bySource.length ? <ReactECharts option={pieOption} style={{ height: 280 }} notMerge lazyUpdate /> : <div className="py-16 text-center text-sm text-muted-foreground">暂无数据</div>}
        </ChartCard>
        <ChartCard title="按资产类型分布">
          {byType.length ? <BarChart rows={byType.map((item) => ({ key: item.label, count: item.count }))} /> : <div className="py-16 text-center text-sm text-muted-foreground">暂无数据</div>}
        </ChartCard>
        <ChartCard title="按操作系统 Top 10">
          {byOs.length ? <BarChart rows={byOs} /> : <div className="py-16 text-center text-sm text-muted-foreground">暂无数据</div>}
        </ChartCard>
        <ChartCard title="按部门 Top 10">
          {byDepartment.length ? <BarChart rows={byDepartment} /> : <div className="py-16 text-center text-sm text-muted-foreground">暂无部门数据</div>}
        </ChartCard>
      </div>

      <Card className="mt-4">
        <div className="border-b border-border px-5 py-3">
          <h3 className="text-sm font-semibold text-foreground">数据新鲜度</h3>
        </div>
        <div className="divide-y divide-border">
          {freshness.length === 0 && <div className="px-5 py-8 text-center text-sm text-muted-foreground">暂无同步批次</div>}
          {freshness.map((item) => {
            const meta = STATUS_META[item.status] || STATUS_META.success
            return (
              <div key={item.resource_type} className="flex flex-wrap items-center gap-3 px-5 py-3 text-sm">
                <span className="min-w-[160px] font-medium text-foreground">{item.label}</span>
                <span className={`rounded-full px-2 py-0.5 text-xs ${meta.cls}`}>{meta.label}</span>
                <span className="text-xs text-muted-foreground">{item.last_sync || '—'}</span>
                <span className="ml-auto text-xs text-muted-foreground">{Number(item.rows || 0).toLocaleString()} 条</span>
              </div>
            )
          })}
        </div>
      </Card>
    </PageContainer>
  )
}
