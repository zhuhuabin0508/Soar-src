import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { RefreshCw, Tag } from 'lucide-react'
import request from '../../api/client'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import ClaimConfigDrawer from './ClaimConfigDrawer'
import {
  Badge, Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'

const RISK_LABEL = { HIGH: '高', MEDIUM: '中', LOW: '低' }
const RISK_VARIANT = { HIGH: 'danger', MEDIUM: 'warning', LOW: 'success' }
const STATUS_VARIANT = {
  PENDING_CLAIM: 'warning',
  IN_FLOW: 'info',
  IN_STORAGE: 'success',
  OUT_OF_USE: 'neutral',
}
// 认领池只收清洗后有 IP+MAC 的主机、终端、测绘；综合运管、政务云不进认领池
const SOURCE_OPTIONS = [
  { value: 'QT', label: '青藤万相' },
  { value: 'JT', label: '椒图云锁' },
  { value: 'TQ', label: '奇安信天擎' },
  { value: 'FY', label: '内网测绘' },
]

const EMPTY_MARK_FORM = { risk: '', owner_org_id: '', reason: '' }

function CellText({ value, mono = false }) {
  const text = value == null || value === '' ? '—' : String(value)
  return (
    <span className={`block truncate ${mono ? 'font-mono tabular-nums' : ''}`} title={text === '—' ? undefined : text}>
      {text}
    </span>
  )
}

export default function AssetCenterList() {
  const navigate = useNavigate()
  const canEdit = hasPermission('asset_list', 'edit')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [source, setSource] = useState('')
  const [claimStatus, setClaimStatus] = useState('unclaimed')
  const [risk, setRisk] = useState('')
  const [assetType, setAssetType] = useState('')
  const [onlineStatus, setOnlineStatus] = useState('')
  const [selectedKeys, setSelectedKeys] = useState([])
  const [orgOptions, setOrgOptions] = useState([])
  const [showMark, setShowMark] = useState(false)
  const [markForm, setMarkForm] = useState(EMPTY_MARK_FORM)
  const [marking, setMarking] = useState(false)
  const [busyKey, setBusyKey] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [showMore, setShowMore] = useState(false)
  const [claimRow, setClaimRow] = useState(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.discoveryPool({
        keyword,
        source,
        claim_status: claimStatus,
        risk,
        asset_type: assetType,
        online_status: onlineStatus,
        page,
        page_size: pageSize,
      })
      const items = res.items || []
      setRows(items)
      setTotal(res.total || 0)
      const validKeys = new Set(items.map((item) => item.discovery_key))
      setSelectedKeys((prev) => prev.filter((key) => validKeys.has(key)))
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [keyword, source, claimStatus, risk, assetType, onlineStatus, page, pageSize])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    request('/asset/v7/org-options')
      .then((res) => setOrgOptions(res.items || []))
      .catch(() => setOrgOptions([]))
  }, [])

  const claim = useCallback((row) => {
    if (!canEdit || !row) return
    // 先打开认领配置，填完归属单位、负责人、类型后再提交入库确认
    setClaimRow(row)
  }, [canEdit])

  const register = useCallback(async (row) => {
    if (!canEdit || !row) return
    setBusyKey(row.discovery_key)
    try {
      // 带着发现键去登记页，填好资产信息后提交入库单；提交入库单时才算认领
      const params = new URLSearchParams({
        mode: 'claim',
        claim_key: row.discovery_key,
      })
      // 资产名称先用清洗后的名称；之后有人导入或编辑时以人工填写的值为准
      if (row.ip) params.set('ip', row.ip)
      if (row.host_name) params.set('name', row.host_name.slice(0, 64))
      // 登记时带上清洗记录里的 MAC；终端类别带终端
      if (row.mac) params.set('mac', row.mac)
      if (row.asset_type === 'terminal') params.set('category', 'TERMINAL')
      navigate(`/assets/center/entry-v7?${params.toString()}`)
    } catch (e) {
      toast.error(e.message || '操作失败')
    } finally {
      setBusyKey('')
    }
  }, [canEdit, navigate])

  const submitBatchMark = useCallback(async () => {
    if (!selectedKeys.length) {
      toast.error('请先选择资产')
      return
    }
    if (!markForm.risk && !markForm.owner_org_id) {
      toast.error('请至少选择一项要修改的标记')
      return
    }
    if (markForm.reason.trim().length < 2) {
      toast.error('请填写标记原因（至少 2 个字）')
      return
    }
    const ok = await confirm({
      title: '批量标记',
      message: `将对 ${selectedKeys.length} 条发现记录更新标记，确认提交？`,
      confirmText: '提交',
    })
    if (!ok) return
    setMarking(true)
    try {
      const res = await assetV7Api.batchMark({
        keys: selectedKeys,
        risk: markForm.risk || null,
        owner_org_id: markForm.owner_org_id ? Number(markForm.owner_org_id) : null,
        reason: markForm.reason.trim(),
      })
      const failed = res.failed || []
      toast.success(`成功 ${res.success} 条，跳过 ${res.skipped} 条，失败 ${failed.length} 条`)
      if (failed.length) {
        toast.error(`${failed.length} 条失败，如：${failed[0].reason || '未知原因'}`)
      }
      setSelectedKeys([])
      setShowMark(false)
      setMarkForm(EMPTY_MARK_FORM)
      load()
    } catch (e) {
      toast.error(e.message || '批量标记失败')
    } finally {
      setMarking(false)
    }
  }, [selectedKeys, markForm, load])

  const handleSelectChange = useCallback((keys) => {
    // 仅「待认领 / 流转中」行可勾选；跨页已选保留
    const allowedNow = new Set(
      rows
        .filter((row) => row.pool_status === 'PENDING_CLAIM' || row.pool_status === 'IN_FLOW')
        .map((row) => row.discovery_key),
    )
    setSelectedKeys((prev) => {
      const prevSet = new Set(prev)
      return (keys || []).filter((key) => prevSet.has(key) || allowedNow.has(key))
    })
  }, [rows])

  const columns = useMemo(() => {
    const cols = [
      {
        key: 'ip',
        header: 'IP',
        width: '132px',
        sticky: 'left',
        stickyOffset: canEdit ? 44 : 0,
        className: '!px-2 font-mono tabular-nums',
        render: (r) => <CellText value={r.ip} mono />,
      },
      { key: 'mac', header: 'MAC', width: '148px', className: '!px-2 font-mono tabular-nums', render: (r) => <CellText value={r.mac} mono /> },
      // 归属单位只认 VDC 网段反查出的部门；VDC 给不出部门就留空，不猜
      { key: 'owner_org_name', header: '部门', width: '100px', render: (r) => <CellText value={r.vdc_org_name} /> },
      {
        key: 'claim_status_label',
        header: '状态',
        width: '72px',
        render: (r) => (
          <Badge variant={STATUS_VARIANT[r.pool_status] || 'neutral'}>{r.claim_status_label || '待认领'}</Badge>
        ),
      },
    ]
    if (showMore) {
      cols.push(
        { key: 'host_name', header: '资产名称', width: '180px', render: (r) => <CellText value={r.host_name} /> },
        { key: 'ipv6', header: 'IPv6', width: '220px', className: 'font-mono tabular-nums', render: (r) => <CellText value={r.ipv6} mono /> },
        { key: 'asset_type_label', header: '类型', width: '90px', render: (r) => <CellText value={r.asset_type_label} /> },
        { key: 'source_label', header: '来源', width: '110px', render: (r) => <CellText value={r.source_label} /> },
        {
          key: 'risk_level',
          header: '风险',
          width: '70px',
          render: (r) => (r.risk_level
            ? <Badge variant={RISK_VARIANT[r.risk_level] || 'neutral'}>{RISK_LABEL[r.risk_level] || r.risk_level}</Badge>
            : '—'),
        },
        { key: 'online_status_label', header: '在线状态', width: '90px', render: (r) => <CellText value={r.online_status_label} /> },
      )
    }
    if (canEdit) {
      cols.push({
        key: '_actions',
        header: '操作',
        width: '120px',
        sticky: showMore ? 'right' : undefined,
        render: (r) => {
          const busy = busyKey === r.discovery_key
          if (r.pool_status === 'IN_STORAGE' || r.pool_status === 'OUT_OF_USE') {
            return r.ledger_asset_code ? (
              <button
                type="button"
                className="whitespace-nowrap text-xs text-brand hover:underline"
                onClick={() => navigate(`/assets/center?asset=${encodeURIComponent(r.ledger_asset_code)}`)}
              >
                查看台账
              </button>
            ) : '—'
          }
          // 流转中（审批中或被退回）的记录不再提供「认领」「登记资产」：
          // 被退回的去修改原资产，改完由原提交人在入库确认页重新提交；审批中的没有可做的操作
          if (r.pool_status === 'IN_FLOW') {
            return r.ledger_review_status === 'REJECTED' && r.ledger_asset_code ? (
              <button
                type="button"
                className="whitespace-nowrap text-xs text-brand hover:underline"
                onClick={() => navigate(`/assets/center/entry-v7?mode=edit&asset=${encodeURIComponent(r.ledger_asset_code)}`)}
              >
                修改
              </button>
            ) : '—'
          }
          return (
            <div className="flex flex-nowrap gap-2 whitespace-nowrap">
              <button
                type="button"
                className="text-xs text-brand hover:underline"
                disabled={busy}
                onClick={() => claim(r)}
              >
                认领
              </button>
              {/* 补充 MAC、补充 IPv6 的记录只认领，不另开登记表单；其余记录可以先填资产信息再提交入库单 */}
              {!['FILL_MAC', 'FILL_IPV6'].includes(r.match_kind) && (
              <button
                type="button"
                className="text-xs text-brand hover:underline"
                disabled={busy}
                onClick={() => register(r)}
              >
                登记资产
              </button>
              )}
            </div>
          )
        },
      })
    }
    return cols
  }, [busyKey, canEdit, claim, register, navigate, showMore])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="待认领资产"
        extra={<span className="text-xs text-muted-foreground">认领池（清洗后有 IP 和 MAC 的主机、终端、测绘）· 认领时先补归属单位、负责人和类型，提交后进入入库确认</span>}
        actions={
          <>
            {canEdit && (
              <button
                type="button"
                className="btn-primary btn-sm"
                onClick={() => setShowMark((v) => !v)}
                disabled={!selectedKeys.length}
              >
                <Tag className="mr-1 h-4 w-4" /> 批量标记{selectedKeys.length ? `（${selectedKeys.length}）` : ''}
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      {showMark && (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <CompactSelect
              value={markForm.risk}
              onChange={(e) => setMarkForm((f) => ({ ...f, risk: e.target.value }))}
            >
              <option value="">风险：不修改</option>
              <option value="HIGH">高</option>
              <option value="MEDIUM">中</option>
              <option value="LOW">低</option>
            </CompactSelect>
            <CompactSelect
              value={markForm.owner_org_id}
              onChange={(e) => setMarkForm((f) => ({ ...f, owner_org_id: e.target.value }))}
            >
              <option value="">归属单位：不修改</option>
              {orgOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </CompactSelect>
            <input
              className="input md:col-span-2"
              placeholder="标记原因（必填，至少 2 个字）"
              value={markForm.reason}
              onChange={(e) => setMarkForm((f) => ({ ...f, reason: e.target.value }))}
            />
          </div>
          <div className="mt-3 flex items-center gap-2">
            <button type="button" className="btn-primary btn-sm" onClick={submitBatchMark} disabled={marking}>
              {marking ? '提交中…' : '提交标记'}
            </button>
            <button type="button" className="btn-secondary btn-sm" onClick={() => setShowMark(false)}>
              取消
            </button>
          </div>
        </Card>
      )}

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[240px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索 IP / 主机名 / 发现键"
          />
          <CompactSelect value={source} onChange={(e) => { setSource(e.target.value); setPage(1) }}>
            <option value="">全部来源</option>
            {SOURCE_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </CompactSelect>
          <CompactSelect value={claimStatus} onChange={(e) => { setClaimStatus(e.target.value); setPage(1) }}>
            <option value="unclaimed">待认领</option>
            <option value="claimed">流转中</option>
            <option value="registered">入库</option>
            <option value="out_of_use">退库</option>
            <option value="all">全部状态</option>
          </CompactSelect>
          <CompactSelect value={risk} onChange={(e) => { setRisk(e.target.value); setPage(1) }}>
            <option value="">全部风险</option>
            <option value="HIGH">高</option>
            <option value="MEDIUM">中</option>
            <option value="LOW">低</option>
            <option value="NONE">未标记</option>
          </CompactSelect>
          <CompactSelect value={assetType} onChange={(e) => { setAssetType(e.target.value); setPage(1) }}>
            <option value="">全部类型</option>
            <option value="host">主机</option>
            <option value="terminal">终端</option>
            <option value="ip">IP 资产</option>
          </CompactSelect>
          <CompactSelect value={onlineStatus} onChange={(e) => { setOnlineStatus(e.target.value); setPage(1) }}>
            <option value="">全部在线状态</option>
            <option value="online">在线</option>
            <option value="offline">离线</option>
            <option value="unknown">未知</option>
          </CompactSelect>
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => setShowMore((v) => !v)}
          >
            {showMore ? '收起字段' : '更多字段'}
          </button>
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          selectable={canEdit}
          selectedKeys={selectedKeys}
          onSelectChange={handleSelectChange}
          rowKey="discovery_key"
          emptyText="暂无发现记录"
          emptyDescription="清洗后同时有 IP 和 MAC 的记录会出现在这里，也可调整筛选条件"
        />
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
      />
      <ClaimConfigDrawer
        open={Boolean(claimRow)}
        row={claimRow}
        orgOptions={orgOptions}
        onClose={() => setClaimRow(null)}
        onSubmitted={() => {
          setClaimRow(null)
          load()
        }}
      />
    </PageContainer>
  )
}
