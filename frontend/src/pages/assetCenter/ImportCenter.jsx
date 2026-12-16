import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, FileSpreadsheet, RefreshCw, Upload } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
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
}
const ROW_STATUS_VARIANT = {
  VALID: 'success',
  ERROR: 'danger',
  DUPLICATE: 'warning',
  SKIPPED: 'neutral',
}

export default function ImportCenter() {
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

  useEffect(() => {
    setLoading(true)
    Promise.all([loadTemplates(), loadHistory()]).finally(() => setLoading(false))
  }, [loadTemplates, loadHistory])

  const openBatch = useCallback(async (batchNo) => {
    setRowPage(1)
    setRowStatus('')
    await loadBatchRows(batchNo, '', 1)
  }, [loadBatchRows])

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
      toast.success(`校验完成：共 ${res.total_rows} 行，有效 ${res.valid_rows}，错误 ${res.error_rows}`)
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
    const ok = await confirm({
      title: '确认导入',
      message: `将写入 ${batch.valid_rows} 条有效数据到业务表，确认继续？`,
      confirmText: '确认导入',
    })
    if (!ok) return
    setConfirming(true)
    try {
      const res = await assetV7Api.confirmImport(batch.batch_no)
      toast.success(`导入完成：成功 ${res.imported_rows} 行，失败 ${res.error_rows} 行`)
      await loadBatchRows(batch.batch_no, rowStatus, rowPage)
      loadHistory()
    } catch (e) {
      toast.error(e.message || '导入失败')
    } finally {
      setConfirming(false)
    }
  }, [batch, rowStatus, rowPage, loadBatchRows, loadHistory])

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
      await assetV7Api.downloadTemplate(code)
    } catch (e) {
      toast.error(e.message || '下载失败')
    }
  }, [])

  const historyColumns = useMemo(() => ([
    { key: 'batch_no', header: '批次号', width: '150px', className: 'font-mono text-xs', render: (r) => r.batch_no },
    { key: 'template_name', header: '模板', width: '170px', render: (r) => r.template_name || r.template_code },
    { key: 'file_name', header: '文件名', width: '200px', render: (r) => r.file_name },
    { key: 'total_rows', header: '总行数', width: '80px', className: 'tabular-nums', render: (r) => r.total_rows },
    { key: 'valid_rows', header: '有效', width: '70px', className: 'tabular-nums', render: (r) => r.valid_rows },
    { key: 'error_rows', header: '错误', width: '70px', className: 'tabular-nums', render: (r) => r.error_rows },
    { key: 'imported_rows', header: '已导入', width: '80px', className: 'tabular-nums', render: (r) => r.imported_rows },
    {
      key: 'status',
      header: '状态',
      width: '100px',
      render: (r) => <Badge variant={STATUS_VARIANT[r.status] || 'neutral'}>{STATUS_LABELS[r.status] || r.status}</Badge>,
    },
    { key: 'created_at', header: '上传时间', width: '150px', render: (r) => r.created_at || '—' },
    {
      key: '_actions',
      header: '操作',
      width: '80px',
      sticky: 'right',
      render: (r) => (
        <button type="button" className="text-xs text-brand hover:underline" onClick={() => openBatch(r.batch_no)}>
          查看
        </button>
      ),
    },
  ]), [openBatch])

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
    { key: 'error_message', header: '错误原因', width: '260px', render: (r) => r.error_message || '—' },
    {
      key: 'summary',
      header: '数据摘要',
      width: '300px',
      render: (r) => {
        const values = Object.values(r.raw_data || {}).filter((v) => v).slice(0, 4)
        return <span className="text-xs text-muted-foreground">{values.join(' / ') || '—'}</span>
      },
    },
    {
      key: 'target',
      header: '写入结果',
      width: '140px',
      render: (r) => (r.target_table ? `${r.target_table}#${r.target_id ?? '—'}` : '—'),
    },
  ]), [])

  if (error && !templates.length) {
    return <PageContainer><ErrorState description={error} onRetry={() => { setError(''); loadTemplates(); loadHistory() }} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="批量导入中心"
        extra={<span className="text-xs text-muted-foreground">7 个导入模板 · 上传校验 → 确认写入 · 支持 CSV / Excel</span>}
        actions={
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => { loadTemplates(); loadHistory() }}
            disabled={loading}
          >
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
      />

      <Card className="mt-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">导入模板</span>
            <CompactSelect value={templateCode} onChange={(e) => setTemplateCode(e.target.value)}>
              {templates.map((item) => (
                <option key={item.template_code} value={item.template_code}>
                  {item.template_code} · {item.template_name}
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
              <Download className="mr-1 h-4 w-4" /> 下载模板
            </button>
          )}
          {canImport && (
            <label className={`btn-primary btn-sm cursor-pointer ${uploading || !templateCode ? 'pointer-events-none opacity-60' : ''}`}>
              <Upload className="mr-1 h-4 w-4" /> {uploading ? '校验中…' : '上传并校验'}
              <input type="file" accept=".csv,.xlsx,.xls" className="hidden" onChange={handleUpload} disabled={uploading || !templateCode} />
            </label>
          )}
        </div>
        {currentTemplate && (
          <div className="mt-3 text-xs text-muted-foreground">
            模板 {currentTemplate.template_version} · 目标：{currentTemplate.target} · 单次上限 {currentTemplate.max_rows} 行
            {currentTemplate.sheets.length > 1 ? ` · ${currentTemplate.sheets.length} 个工作表：${currentTemplate.sheets.join(' / ')}` : ''}
            {' '}· 必填：{currentTemplate.required.join('、')}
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
              {canImport && batch.status === 'VALIDATED' && batch.valid_rows > 0 && (
                <button type="button" className="btn-primary btn-sm" onClick={handleConfirm} disabled={confirming}>
                  <FileSpreadsheet className="mr-1 h-4 w-4" /> {confirming ? '导入中…' : `确认导入（${batch.valid_rows}）`}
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
          </div>
          {batch.error_summary && Object.keys(batch.error_summary).length > 0 && (
            <div className="mt-2 text-xs text-muted-foreground">
              错误分布：{Object.entries(batch.error_summary).map(([code, count]) => `${code}×${count}`).join('，')}
            </div>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <CompactSelect value={rowStatus} onChange={(e) => {
              const next = e.target.value
              setRowStatus(next)
              setRowPage(1)
              loadBatchRows(batch.batch_no, next, 1)
            }}>
              <option value="">全部行</option>
              <option value="VALID">有效</option>
              <option value="ERROR">错误</option>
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
        <div className="mb-3 text-sm font-medium">导入记录</div>
        {history.length === 0 ? (
          <EmptyState title="暂无导入记录" description="选择模板并上传文件后，记录会显示在这里" bordered />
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
    </PageContainer>
  )
}
