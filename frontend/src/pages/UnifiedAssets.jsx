import { useCallback, useEffect, useState } from 'react'
import {
  Boxes, RefreshCw, Search, Server, Monitor, Network, Globe, Loader2, Play, FlaskConical,
} from 'lucide-react'
import { unifiedAssetsApi } from '../api/unifiedAssets'
import { toast } from '../store/toastStore'
import { confirm } from '../components/ConfirmDialog'
import { hasPermission } from '../utils/permissions'
import {
  PageContainer, PageHeader, Card, Button, Badge, Pagination, LoadingState, SearchInput,
  CompactSelect, EmptyState, ErrorState,
} from '../components/ui'
import { Drawer } from '../components/Dialog'

const KIND_ICONS = {
  host: Server,
  terminal: Monitor,
  network: Network,
  elastic_ip: Globe,
}

const STATUS_BADGE = {
  online: 'success',
  offline: 'neutral',
  unknown: 'neutral',
}

function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString()
}

function StatCard({ icon: Icon, label, value, sub }) {
  return (
    <Card className="flex items-center gap-3 p-4">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-muted/40">
        <Icon className="h-5 w-5 text-muted-foreground" />
      </div>
      <div>
        <div className="text-xs text-muted-foreground">{label}</div>
        <div className="text-xl font-semibold tabular-nums">{value ?? '—'}</div>
        {sub && <div className="text-xs text-muted-foreground">{sub}</div>}
      </div>
    </Card>
  )
}

export default function UnifiedAssets() {
  const canView = hasPermission('asset_discovery', 'view')
  const canEdit = hasPermission('asset_discovery', 'edit')

  const [overview, setOverview] = useState(null)
  const [loadingOverview, setLoadingOverview] = useState(true)
  const [overviewErr, setOverviewErr] = useState('')

  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize] = useState(20)
  const [listLoading, setListLoading] = useState(false)
  const [listErr, setListErr] = useState('')

  const [assetKind, setAssetKind] = useState('')
  const [status, setStatus] = useState('')
  const [sourceType, setSourceType] = useState('')
  const [keyword, setKeyword] = useState('')

  const [detail, setDetail] = useState(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)

  const [reconcileBusy, setReconcileBusy] = useState(false)
  const [runs, setRuns] = useState([])

  const loadOverview = useCallback(async () => {
    setLoadingOverview(true)
    setOverviewErr('')
    try {
      const data = await unifiedAssetsApi.overview()
      setOverview(data)
    } catch (e) {
      setOverviewErr(e.message || '加载失败')
    } finally {
      setLoadingOverview(false)
    }
  }, [])

  const loadList = useCallback(async () => {
    setListLoading(true)
    setListErr('')
    try {
      const data = await unifiedAssetsApi.list({
        page,
        page_size: pageSize,
        asset_kind: assetKind,
        status,
        source_type: sourceType,
        keyword,
      })
      setItems(data.items || [])
      setTotal(data.total || 0)
    } catch (e) {
      setListErr(e.message || '列表加载失败')
    } finally {
      setListLoading(false)
    }
  }, [page, pageSize, assetKind, status, sourceType, keyword])

  const loadRuns = useCallback(async () => {
    try {
      const data = await unifiedAssetsApi.reconcileRuns(5)
      setRuns(data.items || [])
    } catch {
      setRuns([])
    }
  }, [])

  useEffect(() => {
    if (!canView) return
    loadOverview()
    loadRuns()
  }, [canView, loadOverview, loadRuns])

  useEffect(() => {
    if (!canView) return
    loadList()
  }, [canView, loadList])

  const openDetail = async (id) => {
    setDetailOpen(true)
    setDetailLoading(true)
    setDetail(null)
    try {
      setDetail(await unifiedAssetsApi.get(id))
    } catch (e) {
      toast.error(e.message || '详情加载失败')
      setDetailOpen(false)
    } finally {
      setDetailLoading(false)
    }
  }

  const runReconcile = async (dryRun) => {
    if (!canEdit) return
    if (!dryRun) {
      const ok = await confirm({
        title: '全量归集',
        message: '将按当前发现数据归集写入统一资产表，耗时可能较长。确认执行？',
        confirmText: '执行',
      })
      if (!ok) return
    }
    setReconcileBusy(true)
    try {
      const res = await unifiedAssetsApi.reconcile({
        dry_run: dryRun,
        async_run: !dryRun,
        deactivate_missing_links: false,
      })
      if (dryRun) {
        const st = res.stats || {}
        toast.success(
          `演练完成：created=${st.created} matched=${st.matched} conflicts=${st.conflicts} (${st.duration_ms}ms)`,
        )
      } else if (res.mode === 'async') {
        toast.success(`归集任务已派发：${res.task_id || ''}`)
      } else {
        toast.success(`归集完成：${res.status || 'ok'}`)
      }
      loadOverview()
      loadList()
      loadRuns()
    } catch (e) {
      toast.error(e.message || '归集失败')
    } finally {
      setReconcileBusy(false)
    }
  }

  if (!canView) {
    return (
      <PageContainer>
        <ErrorState message="无资产发现查看权限" />
      </PageContainer>
    )
  }

  const lastRun = overview?.last_reconcile

  return (
    <PageContainer>
      <PageHeader
        title="统一资产"
        description="多来源归集后的主机/终端/网络身份视图（与 Excel 资产清单隔离）"
        actions={(
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => { loadOverview(); loadList(); loadRuns() }}>
              <RefreshCw className="mr-1 h-4 w-4" /> 刷新
            </Button>
            {canEdit && (
              <>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={reconcileBusy}
                  onClick={() => runReconcile(true)}
                >
                  {reconcileBusy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <FlaskConical className="mr-1 h-4 w-4" />}
                  演练归集
                </Button>
                <Button size="sm" disabled={reconcileBusy} onClick={() => runReconcile(false)}>
                  {reconcileBusy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
                  执行归集
                </Button>
              </>
            )}
          </div>
        )}
      />

      {loadingOverview && <LoadingState />}
      {overviewErr && <ErrorState message={overviewErr} onRetry={loadOverview} />}

      {overview && !loadingOverview && (
        <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard icon={Boxes} label="统一资产总数" value={overview.total} />
          <StatCard icon={Server} label="在线" value={overview.online} sub={`离线 ${overview.offline} · 未知 ${overview.unknown}`} />
          <StatCard icon={Boxes} label="多来源资产" value={overview.multi_source_assets} />
          <StatCard
            icon={RefreshCw}
            label="最近归集"
            value={lastRun?.status || '—'}
            sub={lastRun ? fmtTime(lastRun.finished_at || lastRun.started_at) : '尚未执行'}
          />
        </div>
      )}

      <Card className="mb-4 flex flex-wrap items-end gap-3 p-4">
        <div className="min-w-[140px]">
          <div className="mb-1 text-xs text-muted-foreground">资产类型</div>
          <CompactSelect value={assetKind} onChange={(e) => { setPage(1); setAssetKind(e.target.value) }} block>
            <option value="">全部</option>
            <option value="host">主机</option>
            <option value="terminal">终端</option>
            <option value="network">网络资源</option>
            <option value="elastic_ip">弹性 IP</option>
          </CompactSelect>
        </div>
        <div className="min-w-[120px]">
          <div className="mb-1 text-xs text-muted-foreground">状态</div>
          <CompactSelect value={status} onChange={(e) => { setPage(1); setStatus(e.target.value) }} block>
            <option value="">全部</option>
            <option value="online">在线</option>
            <option value="offline">离线</option>
            <option value="unknown">未知</option>
          </CompactSelect>
        </div>
        <div className="min-w-[160px]">
          <div className="mb-1 text-xs text-muted-foreground">来源类型</div>
          <CompactSelect value={sourceType} onChange={(e) => { setPage(1); setSourceType(e.target.value) }} block>
            <option value="">全部</option>
            <option value="cloud_host">云主机</option>
            <option value="qingteng_host">青藤</option>
            <option value="tianqing_endpoint">天擎</option>
            <option value="jiaotu_host">椒图</option>
            <option value="e_government_network">电子政务网</option>
            <option value="elastic_ip">弹性 IP</option>
          </CompactSelect>
        </div>
        <SearchInput
          className="min-w-[200px] flex-1"
          placeholder="名称 / IP / 部门 / 业务组"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onSearch={() => { setPage(1); loadList() }}
        />
        <Button variant="outline" onClick={() => { setPage(1); loadList() }}>
          <Search className="mr-1 h-4 w-4" /> 查询
        </Button>
      </Card>

      <Card className="overflow-hidden">
        {listLoading && <LoadingState />}
        {listErr && <ErrorState message={listErr} onRetry={loadList} />}
        {!listLoading && !listErr && items.length === 0 && (
          <EmptyState
            icon={Boxes}
            title="暂无统一资产"
            description="请先在「资产发现」同步各来源数据，再执行归集。"
          />
        )}
        {!listLoading && !listErr && items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b bg-muted/30 text-left text-xs text-muted-foreground">
                <tr>
                  <th className="px-4 py-2">名称</th>
                  <th className="px-4 py-2">类型</th>
                  <th className="px-4 py-2">主 IP</th>
                  <th className="px-4 py-2">状态</th>
                  <th className="px-4 py-2">部门</th>
                  <th className="px-4 py-2">来源数</th>
                  <th className="px-4 py-2">最近所见</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const Icon = KIND_ICONS[row.asset_kind] || Boxes
                  return (
                    <tr
                      key={row.id}
                      className="cursor-pointer border-b border-border/50 hover:bg-muted/20"
                      onClick={() => openDetail(row.id)}
                    >
                      <td className="px-4 py-2 font-medium">
                        <span className="inline-flex items-center gap-2">
                          <Icon className="h-4 w-4 text-muted-foreground" />
                          {row.name || '—'}
                        </span>
                      </td>
                      <td className="px-4 py-2">{row.asset_kind_label || row.asset_kind}</td>
                      <td className="px-4 py-2 font-mono text-xs">{row.primary_ip || '—'}</td>
                      <td className="px-4 py-2">
                        <Badge variant={STATUS_BADGE[row.status] || 'neutral'}>{row.status || 'unknown'}</Badge>
                      </td>
                      <td className="px-4 py-2">{row.department || '—'}</td>
                      <td className="px-4 py-2 tabular-nums">{row.source_count}</td>
                      <td className="px-4 py-2 text-xs text-muted-foreground">{fmtTime(row.last_seen_at)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {total > pageSize && (
          <div className="border-t p-3">
            <Pagination page={page} pageSize={pageSize} total={total} onChange={setPage} />
          </div>
        )}
      </Card>

      {runs.length > 0 && (
        <Card className="mt-4 p-4">
          <div className="mb-2 text-sm font-medium">最近归集记录</div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {runs.map((r) => (
              <li key={r.id}>
                #{r.id} {r.trigger} · {r.status} · {fmtTime(r.finished_at || r.started_at)}
                {r.stats?.created != null && (
                  <span className="ml-2">
                    created={r.stats.created} matched={r.stats.matched} ({r.stats.duration_ms}ms)
                  </span>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Drawer open={detailOpen} onClose={() => setDetailOpen(false)} title="统一资产详情" width={520}>
        {detailLoading && <LoadingState />}
        {detail && !detailLoading && (
          <div className="space-y-4 text-sm">
            <div className="grid grid-cols-2 gap-2">
              <div><span className="text-muted-foreground">名称</span><div>{detail.name}</div></div>
              <div><span className="text-muted-foreground">主 IP</span><div className="font-mono">{detail.primary_ip || '—'}</div></div>
              <div><span className="text-muted-foreground">状态</span><div>{detail.status}</div></div>
              <div><span className="text-muted-foreground">来源数</span><div>{detail.source_count}</div></div>
              <div><span className="text-muted-foreground">部门</span><div>{detail.department || '—'}</div></div>
              <div><span className="text-muted-foreground">业务组</span><div>{detail.business_group || '—'}</div></div>
            </div>
            <div>
              <div className="mb-2 font-medium">来源关联</div>
              <ul className="max-h-64 space-y-2 overflow-y-auto text-xs">
                {(detail.sources || []).map((s) => (
                  <li key={s.id} className="rounded border border-border/60 p-2">
                    <div className="font-medium">{s.source_type}</div>
                    <div className="text-muted-foreground">device: {s.device_name || s.device_id} · {s.match_method}/{s.match_confidence}</div>
                    <div className="font-mono">{s.source_key || s.source_id}</div>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        )}
      </Drawer>
    </PageContainer>
  )
}