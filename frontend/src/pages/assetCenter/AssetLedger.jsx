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
  { value: 'IN_USE', label: '入库' },
  { value: 'PENDING_INBOUND', label: '流转中（待入库确认）' },
  { value: 'REJECTED', label: '流转中（已退回）' },
  { value: 'OUTBOUND_PENDING', label: '流转中（退库审批中）' },
  { value: 'OUT_OF_USE', label: '退库' },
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

const STATUS_HINT = {
  PENDING_INBOUND: '待入库确认',
  REJECTED: '已退回',
  OUTBOUND_PENDING: '退库审批中',
}

const PROTECTION_LABEL = { installed: '已安装', uninstalled: '未安装', offline: '离线', unknown: '未知' }

function CellText({ value, mono = false }) {
  const text = value == null || value === '' ? '—' : String(value)
  return (
    <span className={`block truncate ${mono ? 'font-mono tabular-nums' : ''}`} title={text === '—' ? undefined : text}>
      {text}
    </span>
  )
}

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
  const [showMore, setShowMore] = useState(false)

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

  const columns = useMemo(() => {
    const base = [
      {
        key: 'ip',
        header: 'IP',
        width: '132px',
        sticky: 'left',
        className: '!px-2 font-mono tabular-nums',
        render: (r) => <CellText value={r.ip} mono />,
      },
      {
        key: 'mac',
        header: 'MAC',
        width: '148px',
        className: '!px-2 font-mono tabular-nums',
        // 多个候选、没有自动选定：只显示「MAC 待选定」和数量，候选在详情里看
        // 待重选：原选定来源没了或又冲突，等人工重新选定，不自动改成另一个 MAC
        render: (r) => {
          if (r.mac_status === 'RESELECT') {
            return <span title="原选定来源已失效或再次冲突，需重新选定"><Badge variant="danger">MAC 待重选</Badge></span>
          }
          if (r.mac) return <CellText value={r.mac} mono />
          if (r.mac_status === 'PENDING_SELECT') {
            return (
              <span title={`有 ${r.mac_candidate_count} 个候选 MAC，请在详情里选定`}>
                <Badge variant="warning">MAC 待选定（{r.mac_candidate_count}）</Badge>
              </span>
            )
          }
          return <span className="text-muted-foreground">—</span>
        },
      },
      {
        key: 'ipv6',
        header: 'IPv6',
        width: '220px',
        className: '!px-2 font-mono tabular-nums',
        render: (r) => <CellText value={r.ipv6} mono />,
      },
      { key: 'org_name', header: '部门', width: '140px', render: (r) => <CellText value={r.org_name} /> },
      {
        key: 'status',
        header: '状态',
        width: '80px',
        render: (r) => (
          <span title={STATUS_HINT[r.status_code] || r.status_label}>
            <Badge variant={STATUS_VARIANT[r.status_code] || 'neutral'}>{r.status_label}</Badge>
          </span>
        ),
      },
    ]
    const extra = [
      {
        key: 'asset_name',
        header: '资产名称',
        width: '180px',
        render: (r) => (
          <button
            type="button"
            className="block max-w-full truncate text-left hover:underline"
            title={r.asset_name || ''}
            onClick={() => setDetailCode(r.asset_code)}
          >
            {r.asset_name || '—'}
          </button>
        ),
      },
      {
        key: 'asset_code',
        header: '资产编号',
        width: '130px',
        render: (r) => (
          <button
            type="button"
            className="font-mono text-xs text-brand hover:underline"
            title={r.asset_code}
            onClick={() => setDetailCode(r.asset_code)}
          >
            {r.asset_code}
          </button>
        ),
      },
      { key: 'system_name', header: '关联信息系统', width: '170px', render: (r) => <CellText value={r.system_name} /> },
      { key: 'category', header: '资产类别', width: '100px', render: (r) => <CellText value={r.category_l1_name} /> },
      { key: 'category_l2', header: '二级分类', width: '100px', render: (r) => <CellText value={r.category_l2} /> },
      { key: 'inbound_mode', header: '入库方式', width: '90px', render: (r) => <CellText value={r.inbound_mode_name} /> },
      { key: 'deploy_env', header: '部署环境', width: '90px', render: (r) => <CellText value={r.deploy_env_name} /> },
      { key: 'room_name', header: '机房名称', width: '120px', render: (r) => <CellText value={r.room_name} /> },
      { key: 'host_protection', header: '主机防护', width: '90px', render: (r) => PROTECTION_LABEL[r.host_protection] || '未安装' },
      { key: 'terminal_protection', header: '终端防护', width: '90px', render: (r) => PROTECTION_LABEL[r.terminal_protection] || '未安装' },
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
      { key: 'owner', header: '责任人', width: '100px', render: (r) => <CellText value={r.owner} /> },
      { key: 'updated_at', header: '更新时间', width: '150px', render: (r) => <CellText value={r.updated_at} /> },
    ]
    return [
      ...base,
      ...(showMore ? extra : []),
      {
        key: '_actions',
        header: '操作',
        width: '108px',
        sticky: 'right',
        render: (r) => (
          <div className="flex gap-2 whitespace-nowrap">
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
    ]
  }, [canCreate, navigate, showMore])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  const inFlowCount = stats
    ? (stats.in_flow ?? ((stats.pending_inbound || 0) + (stats.rejected || 0) + (stats.outbound_pending || 0)))
    : 0
  const summaryItems = stats ? [
    { key: 'in_use', label: '入库', value: stats.total },
    { key: 'in_flow', label: '流转中', value: inFlowCount, hint: '含待入库确认、已退回、退库审批中' },
    { key: 'out', label: '退库', value: stats.out_of_use },
  ] : []

  return (
    <PageContainer>
      <PageHeader
        title="资产信息总览"
        extra={<span className="text-xs text-muted-foreground">入库的资产都在这里</span>}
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

      {status === 'REJECTED' ? (
        <div className="mt-4 rounded-xl border border-warning/30 bg-warning/5 px-4 py-3 text-sm text-foreground">
          当前筛选：流转中（已退回） {total} 条
          <span className="ml-2 text-xs text-muted-foreground">被退回的资产不在入库列表里，改好后由原提交人在入库确认页重新提交</span>
        </div>
      ) : stats && (
        <div className="mt-4 grid grid-cols-3 gap-3">
          {summaryItems.map((item) => (
            <div key={item.key} className="rounded-xl border border-border bg-card px-4 py-3" title={item.hint}>
              <div className="text-xs text-muted-foreground">{item.label}</div>
              <div className="mt-1 text-xl font-semibold tabular-nums text-foreground">{item.value ?? 0}</div>
            </div>
          ))}
        </div>
      )}

      {stats?.cards && (
        <div className="mt-4 flex gap-2 overflow-x-auto pb-1">
          {stats.cards.map((card) => (
            <button
              key={card.key}
              type="button"
              onClick={() => { setCategoryGroup(categoryGroup === card.key ? '' : card.key); setPage(1) }}
              className={`shrink-0 rounded-full border px-3 py-1.5 text-xs transition ${
                categoryGroup === card.key
                  ? 'border-brand bg-brand/10 text-brand'
                  : 'border-border bg-card text-muted-foreground hover:border-brand/40 hover:text-foreground'
              }`}
            >
              {card.key === 'terminal' ? '终端资产' : card.label}
              <span className="ml-1.5 tabular-nums text-foreground">{card.count}</span>
            </button>
          ))}
        </div>
      )}

      <Card className="mt-4 overflow-hidden" bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <SearchInput
            className="min-w-[240px] flex-1"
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
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => setShowMore((v) => !v)}
          >
            {showMore ? '收起字段' : '更多字段'}
          </button>
        </div>
        {categoryGroup && (
          <div className="flex items-center gap-2 border-b border-border px-4 py-2 text-xs text-muted-foreground">
            <span>已按类别筛选：{stats?.cards?.find((c) => c.key === categoryGroup)?.label}</span>
            <button type="button" className="text-brand hover:underline" onClick={() => setCategoryGroup('')}>清除</button>
          </div>
        )}
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="id"
          stickyHeader
          emptyText="暂无资产"
          emptyDescription="导入成功或入库确认通过后，资产会出现在这里"
        />
        <div className="border-t border-border px-4 py-2">
          <Pagination
            page={page}
            pageSize={pageSize}
            total={total}
            onPageChange={setPage}
            onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
          />
        </div>
      </Card>

      {detailCode && (
        <AssetDetailDrawer assetCode={detailCode} onClose={() => setDetailCode('')} onChanged={load} />
      )}
    </PageContainer>
  )
}
