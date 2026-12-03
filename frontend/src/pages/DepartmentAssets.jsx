import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Building2, Download, FileSpreadsheet, Pencil, Plus, RefreshCw, Trash2, Upload, X,
} from 'lucide-react'
import { departmentAssetsApi } from '../api/departmentAssets'
import { Modal } from '../components/Dialog'
import { confirm } from '../components/ConfirmDialog'
import { toast } from '../store/toastStore'
import {
  PageContainer, PageHeader, Card, DataTable, Pagination, SearchInput, CompactSelect,
} from '../components/ui'
import { inputCls, labelCls } from '../components/property/FormControls'
import { hasPermission } from '../utils/permissions'

// 字段定义：顺序与需求表格一致（序号由前端生成，不入库）
const FIELDS = [
  { key: 'system_name', label: '系统名称' },
  { key: 'subsystem_name', label: '子系统名称' },
  { key: 'deploy_env', label: '部署环境' },
  { key: 'asset_name', label: '资产名称' },
  { key: 'ip', label: 'IP' },
  { key: 'category_l1', label: '资产一级分类' },
  { key: 'category_l2', label: '资产二级分类' },
  { key: 'app_ops_dept', label: '应用运维单位/部门' },
  { key: 'app_ops_owner', label: '运维负责人' },
  { key: 'network_security_dept', label: '网络资产安全责任单位/部门' },
  { key: 'security_owner', label: '安全责任人' },
  { key: 'cloud', label: '所属云' },
  { key: 'network_segment', label: '网段' },
  { key: 'remark', label: '备注', full: true, textarea: true },
]

const EMPTY_FORM = {
  org_node_id: null,
  ...Object.fromEntries(FIELDS.map((field) => [field.key, ''])),
}

// 组织节点按 parent_id 展开成带层级的扁平列表，便于在导入弹窗里选择下级节点。
// 父节点不在范围内的节点（如仅授权了某个下级）兜底按根层级追加。
function flattenOrgNodes(items) {
  const byParent = new Map()
  for (const item of items || []) {
    const key = item.parent_id ?? null
    if (!byParent.has(key)) byParent.set(key, [])
    byParent.get(key).push(item)
  }
  const result = []
  const seen = new Set()
  const walk = (parentId, depth) => {
    for (const node of byParent.get(parentId) || []) {
      if (seen.has(node.id)) continue
      seen.add(node.id)
      result.push({ ...node, depth })
      walk(node.id, depth + 1)
    }
  }
  walk(null, 0)
  for (const item of items || []) {
    if (!seen.has(item.id)) result.push({ ...item, depth: 0 })
  }
  return result
}

function DepartmentAssetModal({ open, editing, form, setForm, orgNodes, saving, onClose, onSave }) {
  return (
    <Modal
      open={open}
      title={editing ? '编辑部门资产' : '新增部门资产'}
      onClose={onClose}
      maxWidth="max-w-4xl"
      footer={
        <>
          <button type="button" onClick={onClose} className="btn-secondary">取消</button>
          <button type="button" onClick={onSave} disabled={saving} className="btn-primary btn-sm">
            {saving ? '保存中...' : '保存'}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <div>
          <label className={labelCls}>组织节点</label>
          <select
            className={inputCls}
            value={form.org_node_id ?? ''}
            onChange={(e) => setForm((prev) => ({
              ...prev,
              org_node_id: e.target.value ? Number(e.target.value) : null,
            }))}
          >
            <option value="">默认（当前账号所属节点）</option>
            {(orgNodes || []).map((node) => (
              <option key={node.id} value={node.id}>{node.name}</option>
            ))}
          </select>
        </div>
        <div className="grid grid-cols-2 gap-x-4 gap-y-3">
          {FIELDS.map((field) => (
            <div key={field.key} className={field.full ? 'col-span-2' : ''}>
              <label className={labelCls}>{field.label}</label>
              {field.textarea ? (
                <textarea
                  className={`${inputCls} resize-y`}
                  rows={3}
                  value={form[field.key] || ''}
                  onChange={(e) => setForm((prev) => ({ ...prev, [field.key]: e.target.value }))}
                />
              ) : (
                <input
                  className={inputCls}
                  value={form[field.key] || ''}
                  onChange={(e) => setForm((prev) => ({ ...prev, [field.key]: e.target.value }))}
                />
              )}
            </div>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">资产名称和 IP 至少填写一项。</p>
      </div>
    </Modal>
  )
}

function DepartmentAssetImportModal({
  open, orgNodes, orgNodeId, setOrgNodeId, file, setFile, importing, onClose, onImport,
}) {
  return (
    <Modal
      open={open}
      title="导入部门资产"
      onClose={onClose}
      maxWidth="max-w-lg"
      footer={
        <>
          <button type="button" onClick={onClose} className="btn-secondary">取消</button>
          <button type="button" onClick={onImport} disabled={importing || !file} className="btn-primary btn-sm">
            {importing ? '导入中...' : '开始导入'}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <div>
          <label className={labelCls}>导入到组织节点</label>
          <select
            className={inputCls}
            value={orgNodeId ?? ''}
            onChange={(e) => setOrgNodeId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">默认（当前账号所属节点）</option>
            {(orgNodes || []).map((node) => (
              <option key={node.id} value={node.id}>
                {'　'.repeat(node.depth || 0)}{node.name}
              </option>
            ))}
          </select>
          <p className="mt-1 text-xs text-muted-foreground">
            超管可选择任意部门；部门用户只显示自己有数据权限的节点（含下级）。文件内「组织节点」列优先于此处选择。
          </p>
        </div>
        <div>
          <label className={labelCls}>选择文件</label>
          <input
            type="file"
            accept=".csv,.xlsx,.xls"
            className={inputCls}
            onChange={(e) => setFile(e.target.files?.[0] || null)}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            支持 CSV/XLSX/XLS，表头使用中文列名；可先下载模板填写。
          </p>
        </div>
      </div>
    </Modal>
  )
}

export default function DepartmentAssets() {
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [keyword, setKeyword] = useState('')
  const [orgFilter, setOrgFilter] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [orgNodes, setOrgNodes] = useState([])
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [importing, setImporting] = useState(false)
  const [importResult, setImportResult] = useState(null)
  const [importOpen, setImportOpen] = useState(false)
  const [importNodeId, setImportNodeId] = useState(null)
  const [importFile, setImportFile] = useState(null)
  const [importNodes, setImportNodes] = useState([])

  const canEdit = hasPermission('asset_department', 'edit')
  const canDelete = hasPermission('asset_department', 'delete')
  const canImport = hasPermission('asset_department', 'import')
  const canExport = hasPermission('asset_department', 'export')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await departmentAssetsApi.list({
        keyword: keyword.trim(),
        org_node_id: orgFilter ? Number(orgFilter) : '',
        page,
        page_size: pageSize,
      })
      setItems(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载部门资产失败')
    } finally {
      setLoading(false)
    }
  }, [keyword, orgFilter, page, pageSize])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    // 节点选项按当前用户数据范围返回（多节点授权返回多个，仅本节点则只有本节点）
    departmentAssetsApi.orgOptions()
      .then((res) => setOrgNodes(Array.isArray(res?.items) ? res.items : []))
      .catch(() => {})
  }, [])

  const orgOptions = useMemo(() => flattenOrgNodes(orgNodes), [orgNodes])

  const rows = useMemo(
    () => items.map((item, index) => ({
      ...item,
      _seq: (page - 1) * pageSize + index + 1,
    })),
    [items, page, pageSize],
  )

  const columns = useMemo(() => {
    const cols = [
      { key: '_seq', header: '序号', width: '64px', numeric: true },
      { key: 'system_name', header: '系统名称', width: '150px', render: (row) => row.system_name || '-' },
      { key: 'subsystem_name', header: '子系统名称', width: '130px', render: (row) => row.subsystem_name || '-' },
      { key: 'deploy_env', header: '部署环境', width: '100px', render: (row) => row.deploy_env || '-' },
      { key: 'asset_name', header: '资产名称', width: '160px', render: (row) => row.asset_name || '-' },
      { key: 'ip', header: 'IP', width: '150px', className: 'font-mono tabular-nums', render: (row) => row.ip || '-' },
      { key: 'category_l1', header: '资产一级分类', width: '120px', render: (row) => row.category_l1 || '-' },
      { key: 'category_l2', header: '资产二级分类', width: '120px', render: (row) => row.category_l2 || '-' },
      { key: 'app_ops_dept', header: '应用运维单位/部门', width: '170px', render: (row) => row.app_ops_dept || '-' },
      { key: 'app_ops_owner', header: '运维负责人', width: '110px', render: (row) => row.app_ops_owner || '-' },
      { key: 'network_security_dept', header: '网络资产安全责任单位/部门', width: '210px', render: (row) => row.network_security_dept || '-' },
      { key: 'security_owner', header: '安全责任人', width: '110px', render: (row) => row.security_owner || '-' },
      { key: 'cloud', header: '所属云', width: '100px', render: (row) => row.cloud || '-' },
      { key: 'network_segment', header: '网段', width: '140px', render: (row) => row.network_segment || '-' },
      { key: 'remark', header: '备注', width: '180px', render: (row) => row.remark || '-' },
      { key: 'org_name', header: '组织节点', width: '120px', render: (row) => row.org_name || '-' },
    ]
    if (canEdit || canDelete) {
      cols.push({
        key: '_actions',
        header: '操作',
        width: '90px',
        sticky: 'right',
        render: (row) => (
          <div className="flex items-center gap-1">
            {canEdit && (
              <button
                type="button"
                onClick={() => openEdit(row)}
                className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
                title="编辑"
              >
                <Pencil className="h-3.5 w-3.5" />
              </button>
            )}
            {canDelete && (
              <button
                type="button"
                onClick={() => handleDelete(row)}
                className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-destructive"
                title="删除"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        ),
      })
    }
    return cols
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canEdit, canDelete])

  const openCreate = () => {
    setEditing(null)
    setForm({ ...EMPTY_FORM, org_node_id: orgNodes[0]?.id ?? null })
    setModalOpen(true)
  }

  // 函数声明会提升，供上方 columns 的 render 引用
  function openEdit(row) {
    setEditing(row)
    setForm({
      org_node_id: row.org_node_id ?? null,
      ...Object.fromEntries(FIELDS.map((field) => [field.key, row[field.key] || ''])),
    })
    setModalOpen(true)
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const payload = {
        org_node_id: form.org_node_id || null,
        ...Object.fromEntries(FIELDS.map((field) => [field.key, form[field.key]?.trim() || null])),
      }
      if (editing) {
        await departmentAssetsApi.update(editing.id, payload)
        toast.success('部门资产已更新')
      } else {
        await departmentAssetsApi.create(payload)
        toast.success('部门资产已创建')
      }
      setModalOpen(false)
      await load()
    } catch (e) {
      toast.error(`保存失败：${e.message || e}`)
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete(row) {
    const ok = await confirm({
      message: `确定删除「${row.asset_name || row.ip || '该资产'}」吗？此操作不可撤销。`,
      variant: 'danger',
      confirmText: '删除',
    })
    if (!ok) return
    try {
      await departmentAssetsApi.remove(row.id)
      toast.success('部门资产已删除')
      await load()
    } catch (e) {
      toast.error(`删除失败：${e.message || e}`)
    }
  }

  const openImport = async () => {
    setImportNodeId(null)
    setImportFile(null)
    setImportOpen(true)
    try {
      const res = await departmentAssetsApi.importOptions()
      setImportNodes(flattenOrgNodes(res?.items || []))
    } catch (e) {
      setImportNodes([])
      toast.error(e.message || '加载组织节点失败')
    }
  }

  async function handleImport() {
    if (!importFile) return
    setImporting(true)
    setImportResult(null)
    try {
      const res = await departmentAssetsApi.importFile(importFile, importNodeId)
      setImportResult(res)
      setImportOpen(false)
      if (res.failed > 0) {
        toast.error(`导入完成：成功 ${res.success} 条，失败 ${res.failed} 条`)
      } else {
        toast.success(`导入完成：成功 ${res.success} 条`)
      }
      await load()
    } catch (e) {
      toast.error(`导入失败：${e.message || e}`)
    } finally {
      setImporting(false)
    }
  }

  const handleExport = async () => {
    try {
      await departmentAssetsApi.exportCsv({
        keyword: keyword.trim(),
        org_node_id: orgFilter ? Number(orgFilter) : '',
      })
    } catch (e) {
      toast.error(e.message || '导出失败')
    }
  }

  return (
    <PageContainer>
      <PageHeader
        title="部门资产"
        actions={
          <>
            <button type="button" onClick={load} className="btn-secondary btn-sm" title="刷新">
              <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
            {canImport && (
              <>
                <button
                  type="button"
                  onClick={() => departmentAssetsApi.downloadTemplate().catch((e) => toast.error(e.message))}
                  className="btn-secondary btn-sm"
                >
                  <Download className="h-4 w-4" /> 模板
                </button>
                <button
                  type="button"
                  onClick={openImport}
                  className="btn-secondary btn-sm"
                >
                  <Upload className="h-4 w-4" /> 导入
                </button>
              </>
            )}
            {canExport && (
              <button type="button" onClick={handleExport} className="btn-secondary btn-sm">
                <FileSpreadsheet className="h-4 w-4" /> 导出
              </button>
            )}
            {canEdit && (
              <button type="button" onClick={openCreate} className="btn-primary btn-sm">
                <Plus className="h-4 w-4" /> 新增
              </button>
            )}
          </>
        }
      />

      <Card>
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[260px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索系统/资产名称、IP、负责人、单位"
          />
          <CompactSelect
            size="sm"
            value={orgFilter}
            onChange={(e) => { setOrgFilter(e.target.value); setPage(1) }}
          >
            <option value="">全部组织节点</option>
            {orgOptions.map((node) => (
              <option key={node.id} value={String(node.id)}>
                {'　'.repeat(node.depth || 0)}{node.name}{node.parent_id == null ? '（根）' : ''}
              </option>
            ))}
          </CompactSelect>
        </div>
      </Card>

      {importResult?.failed > 0 && (
        <div className="mt-3 rounded-lg border border-warning/40 bg-warning/10 px-4 py-3 text-xs text-foreground">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="font-medium">
                导入完成：成功 {importResult.success} 条，失败 {importResult.failed} 条
              </div>
              <ul className="mt-1 list-inside list-disc text-muted-foreground">
                {(importResult.errors || []).slice(0, 5).map((item) => (
                  <li key={`${item.row}-${item.message}`}>第 {item.row} 行：{item.message}</li>
                ))}
              </ul>
            </div>
            <button type="button" onClick={() => setImportResult(null)} className="rounded p-1 hover:bg-accent">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {error ? (
        <Card className="mt-4">
          <div className="flex items-center gap-2 text-sm text-destructive">
            <Building2 className="h-4 w-4" /> {error}
          </div>
          <button type="button" onClick={load} className="btn-secondary btn-sm mt-3">重试</button>
        </Card>
      ) : (
        <>
          <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
            <DataTable
              columns={columns}
              data={rows}
              loading={loading}
              emptyText="暂无部门资产"
              emptyDescription="可手工新增，或下载模板后批量导入"
            />
          </div>
          <Pagination
            page={page}
            pageSize={pageSize}
            total={total}
            onPageChange={setPage}
            onPageSizeChange={(size) => { setPageSize(size); setPage(1) }}
          />
        </>
      )}

      <DepartmentAssetModal
        open={modalOpen}
        editing={editing}
        form={form}
        setForm={setForm}
        orgNodes={orgNodes}
        saving={saving}
        onClose={() => setModalOpen(false)}
        onSave={handleSave}
      />

      <DepartmentAssetImportModal
        open={importOpen}
        orgNodes={importNodes}
        orgNodeId={importNodeId}
        setOrgNodeId={setImportNodeId}
        file={importFile}
        setFile={setImportFile}
        importing={importing}
        onClose={() => setImportOpen(false)}
        onImport={handleImport}
      />
    </PageContainer>
  )
}
