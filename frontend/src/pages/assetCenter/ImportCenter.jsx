import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, FileSpreadsheet, Link2, RefreshCw, Upload } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import OrgTreeSelect from '../../components/OrgTreeSelect'
import {
  Badge, Card, CompactSelect, DataTable, EmptyState, ErrorState, PageContainer, PageHeader, Pagination,
} from '../../components/ui'

const STATUS_LABELS = {
  VALIDATED: '待确认',
  IMPORTING: '导入中',
  COMPLETED: '已完成',
  COMPLETED_WITH_ERRORS: '部分完成',
  FAILED: '失败',
}
const STATUS_VARIANT = {
  VALIDATED: 'warning',
  IMPORTING: 'info',
  COMPLETED: 'success',
  COMPLETED_WITH_ERRORS: 'warning',
  FAILED: 'danger',
}
const ROW_STATUS_LABELS = {
  VALID: '有效',
  ERROR: '错误',
  DUPLICATE: '重复',
  SKIPPED: '跳过',
  PENDING_ROOM: '机房待确认',
}
const ROW_STATUS_VARIANT = {
  VALID: 'success',
  ERROR: 'danger',
  DUPLICATE: 'warning',
  SKIPPED: 'neutral',
  PENDING_ROOM: 'warning',
}
// 部门名称对应不到组织节点的错误码
const ORG_ERROR_CODES = ['E-ORG-404', 'E-ORG-AMB', 'E-ORG-403']
const ORG_ERROR_LABELS = {
  NOT_FOUND: '组织架构里没有这个名称',
  AMBIGUOUS: '组织架构里有多个同名节点',
  DISABLED: '对应的组织节点已停用',
}

export default function ImportCenter({ embedded = false }) {
  const canImport = hasPermission('asset_list', 'edit')
  const [templates, setTemplates] = useState([])
  const [templateCode, setTemplateCode] = useState('')
  const [strategy, setStrategy] = useState('ERROR')
  const [uploading, setUploading] = useState(false)
  const [batch, setBatch] = useState(null)
  const [rows, setRows] = useState([])
  const [rowTotal, setRowTotal] = useState(0)
  const [rowPage, setRowPage] = useState(1)
  const [rowStatus, setRowStatus] = useState('')
  const [history, setHistory] = useState([])
  const [historyTotal, setHistoryTotal] = useState(0)
  const [historyPage, setHistoryPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [revalidating, setRevalidating] = useState(false)
  // 部门名称 → 组织节点 的对应关系
  const [orgOptions, setOrgOptions] = useState([])
  const [bindings, setBindings] = useState([])
  const [unmatched, setUnmatched] = useState([])
  const [drafts, setDrafts] = useState({})
  const [showMoreHistory, setShowMoreHistory] = useState(false)

  const currentTemplate = useMemo(
    () => templates.find((item) => item.template_code === templateCode),
    [templates, templateCode],
  )


  const loadTemplates = useCallback(async () => {
    try {
      const res = await assetV7Api.importTemplates()
      const list = res.items || []
      setTemplates(list)
      if (list.length && !templateCode) setTemplateCode(list[0].template_code)
    } catch (e) {
      setError(e.message || '加载模板失败')
    }
  }, [templateCode])

  const loadHistory = useCallback(async () => {
    try {
      const res = await assetV7Api.imports({ page: historyPage, page_size: 10 })
      setHistory(res.items || [])
      setHistoryTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载导入记录失败')
    }
  }, [historyPage])

  const loadBatchRows = useCallback(async (batchNo, status = rowStatus, page = rowPage) => {
    if (!batchNo) return
    try {
      const res = await assetV7Api.importDetail(batchNo, { status, page, page_size: 20 })
      setBatch(res.batch)
      setRows(res.rows || [])
      setRowTotal(res.total || 0)
    } catch (e) {
      toast.error(e.message || '加载批次详情失败')
    }
  }, [rowStatus, rowPage])

  const loadDeptBindings = useCallback(async (batchNo) => {
    try {
      const res = await assetV7Api.importDeptBindings(batchNo ? { batch_no: batchNo } : {})
      setBindings(res.bindings || [])
      setUnmatched(res.unmatched || [])
    } catch (e) {
      // 对应关系只是辅助信息，加载失败不影响导入主流程
    }
  }, [])

  useEffect(() => {
    setLoading(true)
    Promise.all([
      loadTemplates(),
      loadHistory(),
      loadDeptBindings(''),
      assetV7Api.orgOptions().then((res) => setOrgOptions(res.items || [])).catch(() => {}),
    ]).finally(() => setLoading(false))
  }, [loadTemplates, loadHistory, loadDeptBindings])

  const openBatch = useCallback(async (batchNo) => {
    setRowPage(1)
    setRowStatus('')
    setDrafts({})
    await Promise.all([loadBatchRows(batchNo, '', 1), loadDeptBindings(batchNo)])
  }, [loadBatchRows, loadDeptBindings])

  const handleUpload = useCallback(async (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || !templateCode) return
    setUploading(true)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const res = await assetV7Api.uploadImport(formData, {
        template_code: templateCode,
        duplicate_strategy: strategy,
      })
      toast.success(`校验完成：共 ${res.total_rows} 行，有效 ${res.valid_rows}，错误 ${res.error_rows}${res.pending_room_rows ? `，机房待确认 ${res.pending_room_rows}` : ''}`)
      await openBatch(res.batch_no)
      loadHistory()
    } catch (e) {
      toast.error(e.message || '上传失败')
    } finally {
      setUploading(false)
    }
  }, [templateCode, strategy, openBatch, loadHistory])

  const handleConfirm = useCallback(async () => {
    if (!batch?.batch_no) return
    // 停用机房按机房去重后逐个确认：不继续的只跳过该机房对应的行，其他行照常导入
    const confirmedRoomIds = []
    for (const room of batch.disabled_rooms || []) {
      const go = await confirm({
        title: '停用机房确认',
        message: `机房「${room.room_name}」已停用，是否继续导入？`,
        confirmText: '继续导入',
        cancelText: '跳过该机房',
        variant: 'warning',
      })
      if (go) confirmedRoomIds.push(room.room_id)
    }
    const pending = batch.pending_room_rows || 0
    const total = batch.valid_rows + pending
    const summary = pending > 0
      ? `将写入最多 ${total} 条数据到业务表（其中 ${pending} 条属于停用机房，未确认继续的机房行会跳过），确认导入？`
      : `将写入 ${total} 条有效数据到业务表，确认继续？`
    const ok = await confirm({ title: '确认导入', message: summary, confirmText: '确认导入' })
    if (!ok) return
    setConfirming(true)
    try {
      const res = await assetV7Api.confirmImport(
        batch.batch_no,
        confirmedRoomIds.length ? { confirmed_room_ids: confirmedRoomIds } : undefined,
      )
      const skippedNote = res.skipped_pending_rooms ? `，跳过 ${res.skipped_pending_rooms} 行` : ''
      toast.success(`导入完成：成功 ${res.imported_rows} 行，失败 ${res.error_rows} 行${skippedNote}`)
      await loadBatchRows(batch.batch_no, rowStatus, rowPage)
      loadHistory()
    } catch (e) {
      toast.error(e.message || '导入失败')
    } finally {
      setConfirming(false)
    }
  }, [batch, rowStatus, rowPage, loadBatchRows, loadHistory])

  const handleRevalidate = useCallback(async () => {
    if (!batch?.batch_no) return
    setRevalidating(true)
    try {
      const res = await assetV7Api.revalidateImport(batch.batch_no)
      toast.success(`重新校验完成：共 ${res.total_rows} 行，有效 ${res.valid_rows}，错误 ${res.error_rows}`)
      await openBatch(batch.batch_no)
    } catch (e) {
      toast.error(e.message || '重新校验失败')
    } finally {
      setRevalidating(false)
    }
  }, [batch, openBatch])

  const handleSaveBinding = useCallback(async (deptName, orgNodeId) => {
    try {
      await assetV7Api.saveImportDeptBinding(deptName, orgNodeId)
      toast.success(orgNodeId ? `已把「${deptName}」对应到组织节点，重新校验后生效` : `已取消「${deptName}」的对应关系`)
      await loadDeptBindings(batch?.batch_no)
    } catch (e) {
      toast.error(e.message || '保存失败')
    }
  }, [batch, loadDeptBindings])

  const handleDownloadErrors = useCallback(async () => {
    if (!batch?.batch_no) return
    try {
      await assetV7Api.downloadImportErrors(batch.batch_no)
    } catch (e) {
      toast.error(e.message || '下载失败')
    }
  }, [batch])

  const handleDownloadTemplate = useCallback(async (code) => {
    try {
      const current = templates.find((item) => item.template_code === code)
      await assetV7Api.downloadTemplate(code, current?.template_name)
    } catch (e) {
      toast.error(e.message || '下载失败')
    }
  }, [templates])

  // 当前批次里因为部门对应不上而出错的行数
  const orgErrorRows = useMemo(() => {
    if (!batch?.error_summary) return 0
    return ORG_ERROR_CODES.reduce((sum, code) => sum + (batch.error_summary[code] || 0), 0)
  }, [batch])

  const historyColumns = useMemo(() => {
    const cols = [
      { key: 'batch_no', header: '批次号', width: '150px', sticky: 'left', className: 'font-mono text-xs', render: (r) => r.batch_no },
      { key: 'template_name', header: '导入类型', width: '160px', render: (r) => r.template_name || r.template_code },
      {
        key: 'status',
        header: '状态',
        width: '100px',
        render: (r) => <Badge variant={STATUS_VARIANT[r.status] || 'neutral'}>{STATUS_LABELS[r.status] || r.status}</Badge>,
      },
      { key: 'error_rows', header: '错误', width: '70px', className: 'tabular-nums', render: (r) => r.error_rows },
    ]
    if (showMoreHistory) {
      cols.push(
        { key: 'file_name', header: '文件名', width: '200px', render: (r) => r.file_name },
        { key: 'total_rows', header: '总行数', width: '80px', className: 'tabular-nums', render: (r) => r.total_rows },
        { key: 'valid_rows', header: '有效', width: '70px', className: 'tabular-nums', render: (r) => r.valid_rows },
        { key: 'imported_rows', header: '已导入', width: '80px', className: 'tabular-nums', render: (r) => r.imported_rows },
        { key: 'created_at', header: '上传时间', width: '150px', render: (r) => r.created_at || '—' },
      )
    }
    cols.push({
      key: '_actions',
      header: '操作',
      width: '80px',
      sticky: showMoreHistory ? 'right' : undefined,
      render: (r) => (
        <button type="button" className="text-xs text-brand hover:underline" onClick={() => openBatch(r.batch_no)}>
          查看
        </button>
      ),
    })
    return cols
  }, [openBatch, showMoreHistory])

  const rowColumns = useMemo(() => ([
    { key: 'sheet_name', header: '工作表', width: '110px', render: (r) => r.sheet_name },
    { key: 'row_no', header: '行号', width: '64px', className: 'tabular-nums', render: (r) => r.row_no },
    {
      key: 'validation_status',
      header: '状态',
      width: '80px',
      render: (r) => (
        <Badge variant={ROW_STATUS_VARIANT[r.validation_status] || 'neutral'}>
          {ROW_STATUS_LABELS[r.validation_status] || r.validation_status}
        </Badge>
      ),
    },
    { key: 'error_code', header: '错误码', width: '110px', className: 'font-mono text-xs', render: (r) => r.error_code || '—' },
    {
      key: 'error_message',
      header: '错误原因 / 提示',
      width: '300px',
      render: (r) => {
        if (!r.error_message) return '—'
        // 有效行 / 机房待确认行带有 W- 开头的说明：个别内容被忽略或按原样保存，不影响导入
        const isHint = r.validation_status === 'VALID' || r.validation_status === 'PENDING_ROOM'
        return (
          <span className={isHint ? 'text-xs text-amber-600' : ''} title={r.error_message}>
            {isHint ? '提示：' : ''}{r.error_message}
          </span>
        )
      },
    },
    {
      key: 'summary',
      header: '数据摘要',
      width: '280px',
      render: (r) => {
        const values = Object.values(r.raw_data || {}).filter((v) => v).slice(0, 4)
        return <span className="text-xs text-muted-foreground">{values.join(' / ') || '—'}</span>
      },
    },
    {
      key: 'target',
      header: '写入结果',
      width: '150px',
      render: (r) => (r.target_table ? `${r.target_table}#${r.target_id ?? '—'}` : '—'),
    },
  ]), [])

  const detectionEntries = useMemo(() => Object.entries(batch?.detection || {}), [batch])

  if (error && !templates.length) {
    const body = <ErrorState description={error} onRetry={() => { setError(''); loadTemplates(); loadHistory() }} />
    return embedded ? body : <PageContainer>{body}</PageContainer>
  }

  const refreshButton = (
    <button
      type="button"
      className="btn-secondary btn-sm"
      onClick={() => { loadTemplates(); loadHistory() }}
      disabled={loading}
    >
      <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
    </button>
  )
  const body = (
    <>
      {embedded && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">业务方维护的 Excel 可直接上传：自动识别工作表与列名 · 上传校验 → 确认写入</span>
          {refreshButton}
        </div>
      )}

      <Card className="mt-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">要导入的数据</span>
            <CompactSelect value={templateCode} onChange={(e) => setTemplateCode(e.target.value)}>
              {templates.map((item) => (
                <option key={item.template_code} value={item.template_code}>
                  {item.template_name}
                </option>
              ))}
            </CompactSelect>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">重复策略</span>
            <CompactSelect value={strategy} onChange={(e) => setStrategy(e.target.value)}>
              <option value="ERROR">报错（重复行标为错误）</option>
              <option value="SKIP">跳过（重复行跳过）</option>
            </CompactSelect>
          </label>
          {templateCode && (
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={() => handleDownloadTemplate(templateCode)}
            >
              <Download className="mr-1 h-4 w-4" /> 下载空白模板
            </button>
          )}
          {canImport && (
            <label className={`btn-primary btn-sm cursor-pointer ${uploading || !templateCode ? 'pointer-events-none opacity-60' : ''}`}>
              <Upload className="mr-1 h-4 w-4" /> {uploading ? '校验中…' : '上传 Excel 并校验'}
              <input type="file" accept=".csv,.xlsx,.xls" className="hidden" onChange={handleUpload} disabled={uploading || !templateCode} />
            </label>
          )}
        </div>
        {currentTemplate && (
          <div className="mt-3 text-xs text-muted-foreground">
            {currentTemplate.hint ? `${currentTemplate.hint} · ` : ''}
            单次上限 {currentTemplate.max_rows} 行
            {currentTemplate.sheets.length > 1 ? ` · 可包含 ${currentTemplate.sheets.length} 个工作表：${currentTemplate.sheets.join(' / ')}` : ''}
            {' '}· 必填：{currentTemplate.required.join('、')}
            {(currentTemplate.required_any || []).map((group) => `；${group.join(' 或 ')}`)}
          </div>
        )}
      </Card>

      {batch && (
        <Card className="mt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="font-mono text-sm">{batch.batch_no}</span>
              <Badge variant={STATUS_VARIANT[batch.status] || 'neutral'}>{STATUS_LABELS[batch.status] || batch.status}</Badge>
              <span className="text-xs text-muted-foreground">{batch.template_name} · {batch.file_name}</span>
            </div>
            <div className="flex items-center gap-2">
              {batch.error_rows > 0 && (
                <button type="button" className="btn-secondary btn-sm" onClick={handleDownloadErrors}>
                  <Download className="mr-1 h-4 w-4" /> 下载错误行
                </button>
              )}
              {canImport && batch.can_revalidate && (
                <button type="button" className="btn-secondary btn-sm" onClick={handleRevalidate} disabled={revalidating}>
                  <RefreshCw className={`mr-1 h-4 w-4 ${revalidating ? 'animate-spin' : ''}`} /> {revalidating ? '校验中…' : '重新校验'}
                </button>
              )}
              {canImport && batch.status === 'VALIDATED' && (batch.valid_rows > 0 || (batch.pending_room_rows || 0) > 0) && (
                <button type="button" className="btn-primary btn-sm" onClick={handleConfirm} disabled={confirming}>
                  <FileSpreadsheet className="mr-1 h-4 w-4" /> {confirming ? '导入中…' : `确认导入（${batch.valid_rows + (batch.pending_room_rows || 0)}）`}
                </button>
              )}
            </div>
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-5">
            <div><span className="text-muted-foreground">总行数：</span>{batch.total_rows}</div>
            <div><span className="text-muted-foreground">有效：</span>{batch.valid_rows}</div>
            <div><span className="text-muted-foreground">错误：</span>{batch.error_rows}</div>
            <div><span className="text-muted-foreground">已导入：</span>{batch.imported_rows}</div>
            <div><span className="text-muted-foreground">跳过：</span>{batch.skipped_rows}</div>
            {batch.pending_room_rows > 0 && (
              <div className="text-amber-600">
                <span>机房待确认：</span>{batch.pending_room_rows}
                <span className="ml-1 text-xs text-muted-foreground">
                  （{(batch.disabled_rooms || []).map((room) => `「${room.room_name}」×${room.row_count}`).join('、')}，确认导入时逐个选择）
                </span>
              </div>
            )}
          </div>
          {batch.error_summary && Object.keys(batch.error_summary).length > 0 && (
            <div className="mt-2 text-xs text-muted-foreground">
              错误分布：{Object.entries(batch.error_summary).map(([code, count]) => `${code}×${count}`).join('，')}
            </div>
          )}

          {/* 识别结果：文件里的哪张表、哪些列被当成了什么 */}
          {detectionEntries.length > 0 && (
            <div className="mt-3 rounded-lg border border-border bg-muted/30 p-3">
              <div className="mb-2 text-xs font-medium">识别结果</div>
              <ul className="space-y-1.5">
                {detectionEntries.map(([sheet, info]) => (
                  <li key={sheet} className="text-xs">
                    <span className="font-medium">{sheet}</span>
                    {!info.source_sheet ? (
                      <span className="ml-2 text-muted-foreground">文件里没有找到这张表（已跳过）</span>
                    ) : (
                      <>
                        <span className="ml-2 text-muted-foreground">
                          取自「{info.source_sheet}」第 {info.header_row} 行的列名 · {info.rows} 行数据
                        </span>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {Object.entries(info.mapped || {}).map(([source, target]) => (
                            <span key={source} className="rounded border border-border bg-background px-1.5 py-0.5 text-muted-foreground">
                              {source === target ? source : `${source} → ${target}`}
                            </span>
                          ))}
                        </div>
                        {(info.unrecognized || []).length > 0 && (
                          <div className="mt-1 text-muted-foreground">未识别、已忽略的列：{info.unrecognized.join('、')}</div>
                        )}
                      </>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* 部门对应关系 */}
          <div className="mt-3 rounded-lg border border-border p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-medium">
              <Link2 className="h-4 w-4" /> 部门对应关系
              <span className="font-normal text-muted-foreground">
                （Excel 里的部门优先按编码或完整路径对应到组织架构；对应不到的在下面指定一次，之后的导入都会沿用）
              </span>
            </div>
            {orgErrorRows > 0 && (
              <div className="mb-2 text-xs text-amber-600">
                这个批次有 {orgErrorRows} 行因为部门名称对应不到组织节点而无法导入。
              </div>
            )}
            {unmatched.length === 0 ? (
              <div className="text-xs text-muted-foreground">
                {batch.status === 'VALIDATED' ? '这个批次里的部门名称都能对应上组织节点。' : '没有对应不到的部门名称。'}
              </div>
            ) : (
              <ul className="space-y-1.5">
                {unmatched.map((item) => (
                  <li key={item.dept_name} className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-medium">{item.dept_name}</span>
                    <span className="text-muted-foreground">
                      {item.row_count} 行 · {ORG_ERROR_LABELS[item.reason] || '对应不到组织节点'}
                    </span>
                    <OrgTreeSelect
                      items={orgOptions}
                      block={false}
                      className="min-w-[240px]"
                      value={drafts[item.dept_name] ?? ''}
                      onChange={(e) => setDrafts((prev) => ({ ...prev, [item.dept_name]: e.target.value }))}
                      placeholder="选择组织节点…"
                      emptyLabel="选择组织节点…"
                    />
                    <button
                      type="button"
                      className="btn-secondary btn-sm"
                      disabled={!drafts[item.dept_name]}
                      onClick={() => handleSaveBinding(item.dept_name, Number(drafts[item.dept_name]))}
                    >
                      保存
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {bindings.length > 0 && (
              <ul className="mt-2 space-y-1 border-t border-border pt-2">
                {bindings.map((item) => (
                  <li key={item.dept_name} className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-medium">{item.dept_name}</span>
                    <span className="text-muted-foreground">→ {item.org_path || item.org_name || `组织节点 #${item.org_node_id}`}</span>
                    {!item.org_active && <Badge variant="danger">组织节点已停用</Badge>}
                    {canImport && (
                      <button
                        type="button"
                        className="text-xs text-muted-foreground hover:text-danger hover:underline"
                        onClick={() => handleSaveBinding(item.dept_name, null)}
                      >
                        取消对应
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <CompactSelect value={rowStatus} onChange={(e) => {
              const next = e.target.value
              setRowStatus(next)
              setRowPage(1)
              loadBatchRows(batch.batch_no, next, 1)
            }}>
              <option value="">全部行</option>
              <option value="VALID">有效</option>
              <option value="PENDING_ROOM">机房待确认</option>
              <option value="ERROR">错误</option>
              <option value="DUPLICATE">重复</option>
              <option value="SKIPPED">跳过</option>
            </CompactSelect>
            <span className="text-xs text-muted-foreground">共 {rowTotal} 行</span>
          </div>
          <div className="mt-2 overflow-hidden rounded-lg border border-border">
            <DataTable columns={rowColumns} data={rows} rowKey="id" emptyText="暂无数据行" />
          </div>
          <Pagination
            page={rowPage}
            pageSize={20}
            total={rowTotal}
            onPageChange={(next) => {
              setRowPage(next)
              loadBatchRows(batch.batch_no, rowStatus, next)
            }}
            onPageSizeChange={() => setRowPage(1)}
          />
        </Card>
      )}

      <Card className="mt-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <div className="text-sm font-medium">导入记录</div>
          <button type="button" className="btn-secondary btn-sm" onClick={() => setShowMoreHistory((v) => !v)}>
            {showMoreHistory ? '收起字段' : '更多字段'}
          </button>
        </div>
        {history.length === 0 ? (
          <EmptyState title="暂无导入记录" description="选择要导入的数据并上传文件后，记录会显示在这里" bordered />
        ) : (
          <div className="overflow-hidden rounded-lg border border-border">
            <DataTable columns={historyColumns} data={history} loading={loading} rowKey="batch_no" />
          </div>
        )}
        <Pagination
          page={historyPage}
          pageSize={10}
          total={historyTotal}
          onPageChange={setHistoryPage}
          onPageSizeChange={() => setHistoryPage(1)}
        />
      </Card>
    </>
  )

  if (embedded) return body
  return (
    <PageContainer>
      <PageHeader
        title="批量导入中心"
        extra={<span className="text-xs text-muted-foreground">业务方维护的 Excel 可直接上传：自动识别工作表与列名 · 上传校验 → 确认写入</span>}
        actions={refreshButton}
      />
      {body}
    </PageContainer>
  )
}
