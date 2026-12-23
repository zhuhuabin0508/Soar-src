import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import ReactECharts from 'echarts-for-react'
import {
  Activity, Boxes, HelpCircle, Layers, Network, RefreshCw, WifiOff,
} from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { assetV7Api } from '../../api/assetV7'
import { PageContainer, PageHeader, Card, ErrorState, SearchInput } from '../../components/ui'

const LEDGER_COLUMNS = [
  { key: 'asset_name', label: '资产名称' },
  { key: 'ip', label: 'IP' },
  { key: 'mac', label: 'MAC' },
  { key: 'category', label: '资产类别' },
  { key: 'category_l2', label: '二级分类' },
  { key: 'org_name', label: '所属单位' },
  { key: 'inbound_mode_name', label: '入库方式' },
  { key: 'updated_at', label: '更新时间' },
]

function cellText(row, key) {
  if (key === 'category') return row.category_l1_name || '—'
  if (key === 'mac') {
    if (row.mac_status === 'RESELECT') return 'MAC 待重选'
    if (row.mac) return row.mac
    return row.mac_status === 'PENDING_SELECT' ? `MAC 待选定（${row.mac_candidate_count}）` : '—'
  }
  return row[key] || '—'
}

// 总览里的已入库台账：导入或审批通过后的资产在这里能看到，点行进入台账详情
function LedgerSnapshot() {
  const navigate = useNavigate()
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const list = await assetV7Api.ledger({ keyword, lifecycle_status: 'IN_USE', page: 1, page_size: 10 })
      setRows(list.items || [])
      setTotal(list.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [keyword])

  useEffect(() => { load() }, [load])

  return (
    <Card className="mt-4">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-3">
        <h3 className="text-sm font-semibold text-foreground">已入库台账</h3>
        <span className="text-xs text-muted-foreground">共 {total} 条</span>
        <SearchInput
          className="ml-auto min-w-[220px]"
          value={keyword}
          onChange={setKeyword}
          onClear={() => setKeyword('')}
          placeholder="搜索资产编号 / 名称 / IP / MAC"
        />
        <button type="button" className="btn-secondary btn-sm" onClick={() => navigate('/assets/center/ledger')}>
          查看全部台账
        </button>
      </div>
      {error && <div className="px-5 py-6 text-sm text-muted-foreground">{error}</div>}
      {!error && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                {LEDGER_COLUMNS.map((column) => (
                  <th key={column.key} className="whitespace-nowrap px-5 py-2 font-normal">{column.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {loading && (
                <tr><td colSpan={LEDGER_COLUMNS.length} className="px-5 py-6 text-xs text-muted-foreground">加载中…</td></tr>
              )}
              {!loading && rows.length === 0 && (
                <tr><td colSpan={LEDGER_COLUMNS.length} className="px-5 py-6 text-xs text-muted-foreground">暂无已入库资产</td></tr>
              )}
              {!loading && rows.map((row) => (
                <tr
                  key={row.id}
                  className="cursor-pointer border-t border-border hover:bg-muted/40"
                  onClick={() => navigate(`/assets/center/ledger?asset=${encodeURIComponent(row.asset_code)}`)}
                >
                  {LEDGER_COLUMNS.map((column) => (
                    <td key={column.key} className="whitespace-nowrap px-5 py-2 text-xs">
                      {cellText(row, column.key)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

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

function BarChart({ rows, name = '数量', color = '#6366f1' }) {
  const option = {
    grid: { left: 40, right: 16, top: 16, bottom: 48 },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category',
      data: rows.map((row) => row.label || '未知'),
      axisLabel: { color: '#94a3b8', rotate: rows.length > 6 ? 28 : 0, width: 90, overflow: 'truncate' },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#94a3b8' },
      splitLine: { lineStyle: { color: 'rgba(148,163,184,.16)' } },
    },
    series: [{ type: 'bar', name, data: rows.map((row) => row.count), barMaxWidth: 34, itemStyle: { color } }],
  }
  return <ReactECharts option={option} style={{ height: 250 }} notMerge lazyUpdate />
}

export default function AssetCenterOverview() {
  const navigate = useNavigate()
  const [findings, setFindings] = useState(null)
  const [freshness, setFreshness] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      // 口径：资产发现按来源分门别类统计；数据新鲜度由同一接口一并返回
      const overview = await assetCenterApi.findingsOverview()
      setFindings(overview)
      setFreshness(overview?.freshness || [])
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

  const total = findings?.total ?? null
  const sources = findings?.sources || []
  const types = findings?.types || []
  const statuses = findings?.statuses || []
  const statusMap = Object.fromEntries(statuses.map((item) => [item.status, item.total]))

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
      data: sources.map((item) => ({ name: item.source_label, value: item.total })),
    }],
  }

  return (
    <PageContainer>
      <PageHeader
        title="资产信息总览"
        extra={<span className="text-xs text-muted-foreground">已入库台账 · 资产发现口径按同步来源分门别类</span>}
        actions={
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            <button type="button" className="btn-primary btn-sm" onClick={() => navigate('/assets/center/discovery')}>
              <Network className="mr-1 h-4 w-4" /> 资产发现中心
            </button>
          </>
        }
      />

      <LedgerSnapshot />

      <h2 className="mt-6 text-sm font-semibold text-foreground">资产发现看板</h2>
      <div className="mt-3 grid grid-cols-2 gap-3 xl:grid-cols-3">
        <KpiCard icon={Boxes} label="资产发现总数" value={total} sub={`${sources.length} 个同步来源`} color="#6366f1" />
        <KpiCard icon={Activity} label="在线" value={statusMap.online} sub="各来源在线状态归一后" color="#10b981" />
        <KpiCard icon={WifiOff} label="离线" value={statusMap.offline} sub="各来源离线状态归一后" color="#f59e0b" />
        <KpiCard icon={HelpCircle} label="未知" value={statusMap.unknown} sub="来源无在线字段" color="#94a3b8" />
        <KpiCard icon={Layers} label="资产类型" value={types.length} sub={types.map((item) => item.asset_type_label).join(' / ') || '—'} color="#8b5cf6" />
        <KpiCard icon={Network} label="同步来源" value={sources.length} sub={sources.map((item) => item.source_label).join(' / ') || '—'} color="#06b6d4" />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ChartCard title="按来源分布">
          {sources.length
            ? <ReactECharts option={pieOption} style={{ height: 280 }} notMerge lazyUpdate />
            : <div className="py-16 text-center text-sm text-muted-foreground">暂无数据</div>}
        </ChartCard>
        <ChartCard title="按资产类型分布">
          {types.length
            ? <BarChart rows={types.map((item) => ({ label: item.asset_type_label, count: item.total }))} />
            : <div className="py-16 text-center text-sm text-muted-foreground">暂无数据</div>}
        </ChartCard>
      </div>

      <Card className="mt-4">
        <div className="border-b border-border px-5 py-3">
          <h3 className="text-sm font-semibold text-foreground">来源明细</h3>
        </div>
        <div className="divide-y divide-border">
          {sources.length === 0 && <div className="px-5 py-8 text-center text-sm text-muted-foreground">暂无同步来源</div>}
          {sources.map((item) => (
            <div key={item.source} className="flex flex-wrap items-center gap-3 px-5 py-3 text-sm">
              <span className="min-w-[140px] font-medium text-foreground">{item.source_label}</span>
              <span className="rounded-full bg-primary/15 px-2 py-0.5 text-xs text-primary">
                {Number(item.total).toLocaleString()} 条
              </span>
              <span className="text-xs text-muted-foreground">
                在线 {Number(item.online).toLocaleString()} · 离线 {Number(item.offline).toLocaleString()} · 未知 {Number(item.unknown).toLocaleString()}
              </span>
              <button
                type="button"
                className="ml-auto text-xs text-primary hover:underline"
                onClick={() => navigate(`/assets/center/discovery?source=${encodeURIComponent(item.source)}`)}
              >
                查看明细
              </button>
            </div>
          ))}
        </div>
      </Card>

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
