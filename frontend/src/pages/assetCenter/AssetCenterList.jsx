import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CheckCircle2, ListChecks, RefreshCw } from 'lucide-react'
import { assetCenterApi } from '../../api/assetCenter'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'

export default function AssetCenterList() {
  const navigate = useNavigate()
  const canEdit = hasPermission('asset_list', 'edit')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [options, setOptions] = useState(null)
  const [source, setSource] = useState('')
  const [status, setStatus] = useState('')
  const [keyword, setKeyword] = useState('')
  const [claimStatus, setClaimStatus] = useState('unclaimed')
  const [hostProtection, setHostProtection] = useState('')
  const [terminalProtection, setTerminalProtection] = useState('')
  const [deployEnv, setDeployEnv] = useState('')
  const [assetCategory, setAssetCategory] = useState('')
  const [selectedKeys, setSelectedKeys] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [claiming, setClaiming] = useState(false)

  const loadOptions = useCallback(async () => {
    try {
      setOptions(await assetCenterApi.options())
    } catch {
      setOptions(null)
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetCenterApi.listAssets({
        source, status, keyword, claim_status: claimStatus,
        host_protection: hostProtection, terminal_protection: terminalProtection,
        deploy_env: deployEnv, asset_category: assetCategory,
        page, page_size: pageSize,
      })
      setRows(res.items || [])
      setTotal(res.total || 0)
      setSelectedKeys((prev) => prev.filter((key) => (res.items || []).some((row) => row.asset_id === key)))
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [source, status, keyword, claimStatus, hostProtection, terminalProtection, deployEnv, assetCategory, page, pageSize])

  useEffect(() => { loadOptions() }, [loadOptions])
  useEffect(() => { load() }, [load])

  const claim = useCallback(async (assetIds) => {
    if (!canEdit || !assetIds.length) return
    setClaiming(true)
    try {
      const res = await assetCenterApi.claimAssets(assetIds)
      const created = res.created?.length || 0
      const skipped = res.skipped?.length || 0
      const errors = res.errors?.length || 0
      if (created) toast.success(`已认领 ${created} 条${skipped ? `，跳过 ${skipped} 条` : ''}`)
      else if (skipped) toast.info(`已跳过 ${skipped} 条（台账已存在或 IP 已被网段覆盖）`)
      if (errors) toast.error(`${errors} 条认领失败`)
      setSelectedKeys([])
      load()
    } catch (e) {
      toast.error(e.message || '认领失败')
    } finally {
      setClaiming(false)
    }
  }, [canEdit, load])

  const handleBatchClaim = async () => {
    if (!canEdit || !selectedKeys.length) return
    const ok = await confirm({
      title: '批量认领',
      message: `确认把选中的 ${selectedKeys.length} 条发现资产登记到台账？已存在或已覆盖的 IP 会自动跳过。`,
      confirmText: '确认认领',
    })
    if (ok) claim(selectedKeys)
  }

  const columns = useMemo(() => {
    const cols = [
    { key: 'name', header: '资产名称', width: '180px', render: (r) => r.name || '—' },
    { key: 'ip', header: 'IP', width: '140px', className: 'font-mono tabular-nums', render: (r) => r.ip || '—' },
    { key: 'asset_type_label', header: '类型', width: '90px', render: (r) => r.asset_type_label || '—' },
    { key: 'department', header: '归属单位', width: '160px', render: (r) => r.department || '—' },
    { key: 'source_label', header: '来源', width: '130px', render: (r) => r.source_label || '—' },
    { key: 'claim_status_label', header: '认领状态', width: '100px', render: (r) => (
      <span className={`rounded-full px-2 py-0.5 text-xs ${r.claim_status === 'claimed' ? 'bg-success/15 text-success' : 'bg-warning/15 text-warning'}`}>
        {r.claim_status_label || '待认领'}
      </span>
    ) },
    { key: 'risk_level', header: '风险', width: '80px', render: () => '—' },
    { key: 'status_label', header: '状态', width: '80px', render: (r) => r.status_label || '—' },
    { key: 'os', header: '操作系统', width: '180px', render: (r) => r.os || '—' },
    { key: 'owner', header: '负责人', width: '110px', render: (r) => r.owner || '—' },
    { key: 'updated_at', header: '更新时间', width: '160px', render: (r) => r.updated_at || '—' },
    ]
    if (canEdit) {
      cols.push({
        key: '_actions',
        header: '操作',
        width: '90px',
        sticky: 'right',
        render: (r) => (
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={r.claim_status === 'claimed' || claiming}
            onClick={(e) => { e.stopPropagation(); claim([r.asset_id]) }}
          >
            <CheckCircle2 className="mr-1 h-3.5 w-3.5" /> 认领
          </button>
        ),
      })
    }
    return cols
  }, [claiming, claim, canEdit])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="待认领资产"
        extra={<span className="text-xs text-muted-foreground">5 张主机表 · 认领后写入现有台账</span>}
        actions={
          <>
            <button type="button" className="btn-secondary btn-sm" onClick={() => navigate('/assets/center/discovery')}>
              <ListChecks className="mr-1 h-4 w-4" /> 资产发现
            </button>
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            {canEdit && (
              <button type="button" className="btn-primary btn-sm" onClick={handleBatchClaim} disabled={!selectedKeys.length || claiming}>
                <CheckCircle2 className="mr-1 h-4 w-4" /> 批量认领{selectedKeys.length ? `（${selectedKeys.length}）` : ''}
              </button>
            )}
          </>
        }
      />

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[240px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索资产名称 / IP"
          />
          <CompactSelect value={source} onChange={(e) => { setSource(e.target.value); setPage(1) }}>
            <option value="">全部来源</option>
            {(options?.sources || []).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </CompactSelect>
          <CompactSelect value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}>
            <option value="">全部在线状态</option>
            {(options?.statuses || []).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </CompactSelect>
          <CompactSelect value={claimStatus} onChange={(e) => { setClaimStatus(e.target.value); setPage(1) }}>
            <option value="">全部认领状态</option>
            <option value="claimed">已认领</option>
            <option value="unclaimed">待认领</option>
          </CompactSelect>
          <CompactSelect value={hostProtection} onChange={(e) => { setHostProtection(e.target.value); setPage(1) }}>
            <option value="">全部防护状态</option>
            <option value="installed">已安装主机防护</option>
            <option value="uninstalled">未安装主机防护</option>
          </CompactSelect>
          <CompactSelect value={terminalProtection} onChange={(e) => { setTerminalProtection(e.target.value); setPage(1) }}>
            <option value="">全部终端防护</option>
            <option value="installed">已安装终端防护</option>
            <option value="uninstalled">未安装终端防护</option>
          </CompactSelect>
          <CompactSelect value={deployEnv} onChange={(e) => { setDeployEnv(e.target.value); setPage(1) }}>
            <option value="">全部部署环境</option>
            {(options?.deploy_envs || []).map((item) => <option key={item} value={item}>{item}</option>)}
          </CompactSelect>
          <CompactSelect value={assetCategory} onChange={(e) => { setAssetCategory(e.target.value); setPage(1) }}>
            <option value="">全部资产类别</option>
            {(options?.asset_categories || []).map((item) => <option key={item} value={item}>{item}</option>)}
          </CompactSelect>
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          selectable
          selectedKeys={selectedKeys}
          onSelectChange={setSelectedKeys}
          rowKey="asset_id"
          emptyText="暂无资产"
          emptyDescription="请先在资产发现页同步来源数据"
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />
    </PageContainer>
  )
}
