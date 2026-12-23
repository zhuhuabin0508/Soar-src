import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { FilePlus2, RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'
import AssetDetailDrawer from './AssetDetailDrawer'

const STATUS_OPTIONS = [
  { value: 'IN_USE', label: '已入库' },
  { value: 'PENDING_INBOUND', label: '待入库' },
  { value: 'REJECTED', label: '已退回' },
  { value: 'OUTBOUND_PENDING', label: '退库审批中' },
  { value: 'OUT_OF_USE', label: '已退库' },
  { value: 'ALL', label: '全部' },
]

const CATEGORY_OPTIONS = [
  ['VM', '虚拟服务器'], ['PHYSICAL', '实体服务器'], ['SECURITY', '安全设备'],
  ['NETWORK', '网络设备'], ['TERMINAL', '终端资产'], ['STORAGE', '存储设备'],
  ['PERIPHERAL', '办公外设'], ['IOT', '物联网设备'], ['UNKNOWN', '未知'],
]

const STATUS_VARIANT = {
  IN_USE: 'success',
  PENDING_INBOUND: 'warning',
  REJECTED: 'warning',
  OUTBOUND_PENDING: 'info',
  OUT_OF_USE: 'neutral',
}

const PROTECTION_LABEL = { installed: '已安装', uninstalled: '未安装', offline: '离线', unknown: '未知' }

export default function AssetLedger() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const canCreate = hasPermission('asset_list', 'edit')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [stats, setStats] = useState(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [status, setStatus] = useState('IN_USE')
  const [categoryGroup, setCategoryGroup] = useState('')
  const [risk, setRisk] = useState('')
  const [deployEnv, setDeployEnv] = useState('')
  const [layerBusiness, setLayerBusiness] = useState('')
  const [layerDatabase, setLayerDatabase] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [detailCode, setDetailCode] = useState(searchParams.get('asset') || '')

  const queryParams = useMemo(() => ({
    keyword, lifecycle_status: status, risk, deploy_env: deployEnv,
    layer_business: layerBusiness, layer_database: layerDatabase,
  }), [keyword, status, risk, deployEnv, layerBusiness, layerDatabase])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [list, stat] = await Promise.all([
        assetV7Api.ledger({ ...queryParams, category_group: categoryGroup, page, page_size: pageSize }),
        assetV7Api.ledgerStats(queryParams).catch(() => null),
      ])
      setRows(list.items || [])
      setTotal(list.total || 0)
      setStats(stat)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [queryParams, categoryGroup, page, pageSize])

  useEffect(() => { load() }, [load])

  const columns = useMemo(() => ([
    {
      key: 'asset_code',
      header: '资产编号',
      width: '130px',
      render: (r) => (
        <button
          type="button"
          className="font-mono text-xs text-brand hover:underline"
          onClick={() => setDetailCode(r.asset_code)}
        >
          {r.asset_code}
        </button>
      ),
    },
    {
      key: 'asset_name',
      header: '资产名称',
      width: '200px',
      render: (r) => (
        <button type="button" className="truncate text-left hover:underline" onClick={() => setDetailCode(r.asset_code)}>
          {r.asset_name || '—'}
        </button>
      ),
    },
    { key: 'ip', header: 'IP', width: '130px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
    {
      key: 'mac',
      header: 'MAC',
      width: '170px',
      className: 'font-mono tabular-nums',
      // 多个候选、没有自动选定：只显示「MAC 待选定」和数量，候选在详情里看
      // 待重选：原选定来源没了或又冲突，等人工重新选定，不自动改成另一个 MAC
      render: (r) => {
        if (r.mac_status === 'RESELECT') {
          return <Badge variant="danger">MAC 待重选</Badge>
        }
        return r.mac || (r.mac_status === 'PENDING_SELECT'
          ? <Badge variant="warning">MAC 待选定（{r.mac_candidate_count}）</Badge>
          : <span className="text-muted-foreground">—</span>)
      },
    },
    { key: 'org_name', header: '所属单位/部门', width: '170px', render: (r) => r.org_name || '—' },
    { key: 'system_name', header: '关联信息系统', width: '170px', render: (r) => r.system_name || '—' },
    { key: 'category', header: '资产类别', width: '100px', render: (r) => r.category_l1_name || '—' },
    { key: 'category_l2', header: '二级分类', width: '100px', render: (r) => r.category_l2 || '—' },
    { key: 'inbound_mode', header: '入库方式', width: '90px', render: (r) => r.inbound_mode_name || '—' },
    { key: 'deploy_env', header: '部署环境', width: '90px', render: (r) => r.deploy_env_name || '—' },
    {
      key: 'status',
      header: '生命周期状态',
      width: '110px',
      render: (r) => <Badge variant={STATUS_VARIANT[r.status_code] || 'neutral'}>{r.status_label}</Badge>,
    },
    { key: 'host_protection', header: '主机防护', width: '90px', render: (r) => PROTECTION_LABEL[r.host_protection] || '未知' },
    { key: 'terminal_protection', header: '终端防护', width: '90px', render: (r) => PROTECTION_LABEL[r.terminal_protection] || '未知' },
    {
      key: 'risk',
      header: '风险标签',
      width: '90px',
      render: (r) => {
        if (!r.risk_code) return '—'
        const variant = r.risk_code === 'RISK_HIGH' ? 'danger' : r.risk_code === 'RISK_MEDIUM' ? 'warning' : 'success'
        return <Badge variant={variant}>{r.risk_name}</Badge>
      },
    },
    { key: 'owner', header: '责任人', width: '100px', render: (r) => r.owner || '—' },
    { key: 'updated_at', header: '更新时间', width: '150px', render: (r) => r.updated_at || '—' },
    {
      key: '_actions',
      header: '操作',
      width: '120px',
      sticky: 'right',
      render: (r) => (
        <div className="flex gap-2">
          <button type="button" className="text-xs text-brand hover:underline" onClick={() => setDetailCode(r.asset_code)}>
            查看
          </button>
          {canCreate && (r.lifecycle_status === 'IN_USE' || r.review_status === 'REJECTED')
            && r.status_code !== 'OUTBOUND_PENDING' && (
            <button
              type="button"
              className="text-xs text-muted-foreground hover:underline"
              onClick={() => navigate(`/assets/center/entry-v7?mode=edit&asset=${r.asset_code}`)}
            >
              编辑
            </button>
          )}
        </div>
      ),
    },
  ]), [canCreate, navigate])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="真资产台账"
        extra={<span className="text-xs text-muted-foreground">唯一台账口径：部门维护并完成入库确认的资产</span>}
        actions={
          <>
            {canCreate && (
              <button type="button" className="btn-primary btn-sm" onClick={() => navigate('/assets/center/entry-v7')}>
                <FilePlus2 className="mr-1 h-4 w-4" /> 新增资产
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      {stats && status === 'REJECTED' && (
        <Card className="mt-4">
          <div className="text-sm text-foreground">
            当前筛选：已退回 {total} 条
            <span className="ml-2 text-xs text-muted-foreground">已退回的资产不在已入库台账里，改好后由原提交人在入库确认页重新提交</span>
          </div>
        </Card>
      )}
      {stats && status !== 'REJECTED' && (
        <Card className="mt-4">
          <div className="text-sm text-foreground">
            当前口径：已入库真资产 <span className="font-medium">{stats.total}</span> 条
            <span className="ml-2 text-xs text-muted-foreground">（统计时间 {stats.as_of}）</span>
            <span className="ml-4 text-xs text-muted-foreground">
              待入库 {stats.pending_inbound} 条 / 已退库 {stats.out_of_use} 条 / 退库审批中 {stats.outbound_pending} 条不计入
            </span>
          </div>
        </Card>
      )}

      {stats?.cards && (
        <div className="mt-4 grid grid-cols-2 gap-2 md:grid-cols-5">
          {stats.cards.map((card) => (
            <button
              key={card.key}
              type="button"
              onClick={() => { setCategoryGroup(categoryGroup === card.key ? '' : card.key); setPage(1) }}
              className={`rounded-lg border p-3 text-left transition ${
                categoryGroup === card.key ? 'border-brand bg-brand/5' : 'border-border bg-card hover:border-brand/40'
              }`}
            >
              <div className="text-xs text-muted-foreground">{card.label}</div>
              <div className="mt-1 text-xl font-medium tabular-nums">{card.count}</div>
            </button>
          ))}
        </div>
      )}

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[260px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索资产编号 / 名称 / IP / MAC / 系统名称 / 责任人"
          />
          <CompactSelect value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}>
            {STATUS_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </CompactSelect>
          <CompactSelect value={risk} onChange={(e) => { setRisk(e.target.value); setPage(1) }}>
            <option value="">全部风险</option>
            <option value="HIGH">高</option>
            <option value="MEDIUM">中</option>
            <option value="LOW">低</option>
            <option value="NONE">未评级</option>
          </CompactSelect>
          <CompactSelect value={deployEnv} onChange={(e) => { setDeployEnv(e.target.value); setPage(1) }}>
            <option value="">全部部署环境</option>
            <option value="PROD">生产</option>
            <option value="TEST">测试</option>
            <option value="DR">灾备</option>
            <option value="RANGE">靶场</option>
          </CompactSelect>
          <CompactSelect value={layerBusiness} onChange={(e) => { setLayerBusiness(e.target.value); setPage(1) }}>
            <option value="">业务层（全部）</option>
            <option value="true">业务层：是</option>
            <option value="false">业务层：否</option>
          </CompactSelect>
          <CompactSelect value={layerDatabase} onChange={(e) => { setLayerDatabase(e.target.value); setPage(1) }}>
            <option value="">数据库层（全部）</option>
            <option value="true">数据库层：是</option>
            <option value="false">数据库层：否</option>
          </CompactSelect>
        </div>
        {categoryGroup && (
          <div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
            <span>已按统计卡筛选：{stats?.cards?.find((c) => c.key === categoryGroup)?.label}</span>
            <button type="button" className="text-brand hover:underline" onClick={() => setCategoryGroup('')}>清除</button>
          </div>
        )}
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="id"
          emptyText="暂无真资产"
          emptyDescription="请通过资产录入或认领登记建立台账"
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />

      {detailCode && (
        <AssetDetailDrawer assetCode={detailCode} onClose={() => setDetailCode('')} onChanged={load} />
      )}
    </PageContainer>
  )
}
