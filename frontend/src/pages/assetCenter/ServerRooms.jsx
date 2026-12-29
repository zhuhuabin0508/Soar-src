import { useCallback, useEffect, useMemo, useState } from 'react'
import { Plus, RefreshCw } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { confirm } from '../../components/ConfirmDialog'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, CompactSelect, DataTable, ErrorState, PageContainer, PageHeader, Pagination, SearchInput,
} from '../../components/ui'

const STATUS_OPTIONS = [
  { value: 'ACTIVE', label: '在用' },
  { value: 'DISABLED', label: '停用' },
]

const EMPTY_FORM = { id: null, room_name: '', location: '', status: 'ACTIVE', remark: '', version: null }

export default function ServerRooms() {
  const canEdit = hasPermission('asset_list', 'edit')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [form, setForm] = useState(null)
  const [submitting, setSubmitting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.rooms({ keyword, page, page_size: pageSize })
      setRows(res.items || [])
      setTotal(res.total || 0)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  const openCreate = () => setForm({ ...EMPTY_FORM })
  const openEdit = (row) => setForm({
    id: row.id,
    room_name: row.room_name || '',
    location: row.location || '',
    status: row.status === 'DISABLED' ? 'DISABLED' : 'ACTIVE',
    remark: row.remark || '',
    version: row.version,
  })

  const submitForm = async () => {
    const name = form.room_name.trim()
    if (!name) {
      toast.error('请填写机房名称')
      return
    }
    setSubmitting(true)
    const body = {
      room_name: name,
      location: form.location.trim() || null,
      remark: form.remark.trim() || null,
      version: form.version,
    }
    try {
      if (form.id) {
        // 编辑可改名称、物理位置、状态、备注；新增固定在用
        await assetV7Api.updateRoom(form.id, { ...body, status: form.status })
        toast.success('机房已保存')
      } else {
        await assetV7Api.createRoom(body)
        toast.success('机房已新增，导入模板的「所属机房」可以填它')
      }
      setForm(null)
      load()
    } catch (e) {
      toast.error(e.message || '保存失败')
    } finally {
      setSubmitting(false)
    }
  }

  const removeRoom = async (row) => {
    const ok = await confirm({
      title: '删除机房',
      message: `确认删除机房「${row.room_name}」？还绑定资产时无法删除。`,
      confirmText: '删除',
    })
    if (!ok) return
    try {
      await assetV7Api.deleteRoom(row.id)
      toast.success('机房已删除')
      load()
    } catch (e) {
      toast.error(e.message || '删除失败')
    }
  }

  const columns = useMemo(() => {
    const cols = [
      {
        key: '_index',
        header: '序号',
        width: '60px',
        render: (r) => <span className="tabular-nums text-muted-foreground">{(page - 1) * pageSize + rows.indexOf(r) + 1}</span>,
      },
      { key: 'room_name', header: '机房名称', width: '200px', render: (r) => r.room_name || '—' },
      { key: 'location', header: '物理位置', width: '260px', render: (r) => r.location || '—' },
      {
        key: 'status',
        header: '状态',
        width: '80px',
        render: (r) => (
          <Badge variant={r.status === 'DISABLED' ? 'neutral' : 'success'}>{r.status_label || (r.status === 'DISABLED' ? '停用' : '在用')}</Badge>
        ),
      },
      { key: 'created_by_name', header: '添加人', width: '120px', render: (r) => r.created_by_name || '—' },
      { key: 'created_at', header: '添加时间', width: '160px', render: (r) => r.created_at || '—' },
    ]
    if (canEdit) {
      cols.push({
        key: 'actions',
        header: '操作',
        width: '100px',
        sticky: 'right',
        render: (r) => (
          <div className="flex gap-2 whitespace-nowrap">
            <button type="button" className="text-brand hover:underline" onClick={() => openEdit(r)}>编辑</button>
            <button type="button" className="text-danger hover:underline" onClick={() => removeRoom(r)}>删除</button>
          </div>
        ),
      })
    }
    return cols
  }, [canEdit, page, pageSize, rows])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="机房信息管理"
        extra={<span className="text-xs text-muted-foreground">导入模板「所属机房」按这里维护且在用的机房名称对应</span>}
        actions={
          <>
            {canEdit && (
              <button type="button" className="btn-primary btn-sm" onClick={openCreate}>
                <Plus className="mr-1 h-4 w-4" /> 新增机房
              </button>
            )}
            <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
              <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </>
        }
      />

      {form && (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <input
              className="input"
              placeholder="机房名称（必填）"
              maxLength={64}
              value={form.room_name}
              onChange={(e) => setForm((f) => ({ ...f, room_name: e.target.value }))}
            />
            <input
              className="input"
              placeholder="物理位置"
              maxLength={200}
              value={form.location}
              onChange={(e) => setForm((f) => ({ ...f, location: e.target.value }))}
            />
            {form.id && (
              <CompactSelect
                value={form.status}
                onChange={(e) => setForm((f) => ({ ...f, status: e.target.value }))}
              >
                {STATUS_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </CompactSelect>
            )}
            <input
              className="input"
              placeholder="备注"
              maxLength={500}
              value={form.remark}
              onChange={(e) => setForm((f) => ({ ...f, remark: e.target.value }))}
            />
          </div>
          <div className="mt-3 flex gap-2">
            <button type="button" className="btn-primary btn-sm" onClick={submitForm} disabled={submitting}>
              {submitting ? '保存中…' : '保存'}
            </button>
            <button type="button" className="btn-secondary btn-sm" onClick={() => setForm(null)}>取消</button>
          </div>
        </Card>
      )}

      <Card className="mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <SearchInput
            className="min-w-[260px] flex-1"
            value={keyword}
            onChange={(value) => { setKeyword(value); setPage(1) }}
            onClear={() => { setKeyword(''); setPage(1) }}
            placeholder="搜索机房名称 / 物理位置"
          />
        </div>
      </Card>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card">
        <DataTable
          columns={columns}
          data={rows}
          loading={loading}
          rowKey="id"
          emptyText="暂无机房"
          emptyDescription="新增机房后，导入模板的「所属机房」才能对应到这里"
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
