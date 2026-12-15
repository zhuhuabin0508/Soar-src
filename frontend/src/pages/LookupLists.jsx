// L4 名单库：可复用的 IP/域名/字符串名单，供规则/事件策略 in_list 引用
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Download, Eye, History, ListChecks, Pencil, Plus, RefreshCw, RotateCcw, Trash2, Upload } from 'lucide-react'

import { lookupLists } from '../api/client'
import { confirm } from '../components/ConfirmDialog'
import { Drawer, Modal } from '../components/Dialog'
import { CheckRow, SelectInput, TextArea, TextInput } from '../components/property/FormControls'
import { Badge, Button, Card, DataTable, PageContainer, PageHeader, SearchInput } from '../components/ui'
import { toast } from '../store/toastStore'
import { hasPermission } from '../utils/permissions'

const TYPE_OPTIONS = [
  { value: 'ip', label: 'IP / CIDR 网段' },
  { value: 'domain', label: '域名' },
  { value: 'string', label: '字符串' },
]
const TYPE_LABEL = Object.fromEntries(TYPE_OPTIONS.map((o) => [o.value, o.label]))
const TYPE_VARIANT = { ip: 'info', domain: 'primary', string: 'neutral' }

const EMPTY_FORM = {
  name: '',
  list_type: 'ip',
  description: '',
  valuesText: '',
  enabled: 1,
}

export default function LookupLists() {
  const canEdit = hasPermission('alert_rule', 'edit')
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(false)
  const [search, setSearch] = useState('')
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [exportingId, setExportingId] = useState(null)
  const [versionTarget, setVersionTarget] = useState(null)
  const [versionsOpen, setVersionsOpen] = useState(false)
  const [versions, setVersions] = useState([])
  const [versionsLoading, setVersionsLoading] = useState(false)
  const [versionDetail, setVersionDetail] = useState(null)
  const [versionDetailLoading, setVersionDetailLoading] = useState(false)
  const [rollingBack, setRollingBack] = useState(null)
  const fileRef = useRef(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await lookupLists.list()
      setItems(data.items || [])
    } catch (err) {
      toast.error(err.message || '加载名单失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return items
    return items.filter((row) => [row.name, row.description, row.list_type, row.updated_by]
      .some((v) => String(v || '').toLowerCase().includes(q)))
  }, [items, search])

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY_FORM)
    setModalOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setForm({ ...EMPTY_FORM, name: row.name, list_type: row.list_type, description: row.description, enabled: row.enabled ? 1 : 0 })
    setModalOpen(true)
    lookupLists.detail(row.id)
      .then((detail) => {
        setForm((f) => ({ ...f, valuesText: (detail.values || []).join('\n') }))
      })
      .catch((err) => toast.error(err.message || '名单详情加载失败'))
  }

  const valuesOf = (text) => String(text || '')
    .split(/[\n,]+/)
    .map((v) => v.trim())
    .filter(Boolean)

  const save = async () => {
    const name = form.name.trim()
    if (!name) {
      toast.error('请填写名单名称')
      return
    }
    const values = valuesOf(form.valuesText)
    if (values.length === 0) {
      toast.error('请至少填写一个名单值')
      return
    }
    setSaving(true)
    try {
      const body = {
        name,
        list_type: form.list_type,
        description: form.description.trim(),
        values,
        enabled: form.enabled ? 1 : 0,
      }
      if (editing) {
        await lookupLists.update(editing.id, body)
        toast.success('名单已更新（新版本已生效）')
      } else {
        await lookupLists.create(body)
        toast.success('名单已创建')
      }
      setModalOpen(false)
      load()
    } catch (err) {
      toast.error(err.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const toggle = async (row) => {
    try {
      await lookupLists.toggle(row.id, !row.enabled)
      load()
    } catch (err) {
      toast.error(err.message || '操作失败')
    }
  }

  const remove = async (row) => {
    if (!(await confirm({ title: '删除名单', message: `确定删除名单「${row.name}」？引用该名单的规则将不再命中。`, variant: 'danger' }))) return
    try {
      await lookupLists.remove(row.id)
      toast.success('已删除')
      load()
    } catch (err) {
      toast.error(err.message || '删除失败')
    }
  }

  const exportOne = async (row) => {
    setExportingId(row.id)
    try {
      const detail = await lookupLists.detail(row.id)
      const payload = {
        name: detail.name,
        list_type: detail.list_type,
        description: detail.description,
        values: detail.values || [],
      }
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `lookup-list-${detail.name}.json`
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      toast.error(err.message || '导出失败')
    } finally {
      setExportingId(null)
    }
  }

  const loadVersions = useCallback((listId) => {
    setVersionsLoading(true)
    lookupLists.versions(listId)
      .then((data) => setVersions(data.items || []))
      .catch((err) => toast.error(err.message || '版本历史加载失败'))
      .finally(() => setVersionsLoading(false))
  }, [])

  const openVersions = (row) => {
    setVersionTarget(row)
    setVersionsOpen(true)
    loadVersions(row.id)
  }

  const viewVersion = (versionNo) => {
    if (!versionTarget) return
    setVersionDetailLoading(true)
    lookupLists.versionDetail(versionTarget.id, versionNo)
      .then(setVersionDetail)
      .catch((err) => toast.error(err.message || '版本详情加载失败'))
      .finally(() => setVersionDetailLoading(false))
  }

  const doRollback = async (versionNo) => {
    if (!versionTarget) return
    if (versionNo === versionTarget.version) {
      toast.info('该版本已是当前版本')
      return
    }
    const ok = await confirm({
      title: '回滚名单版本',
      message: `确定将「${versionTarget.name}」回滚到 v${versionNo}？当前内容会保留为历史版本，回滚会生成新版本并立即生效。`,
      confirmText: '回滚',
    })
    if (!ok) return
    setRollingBack(versionNo)
    try {
      const res = await lookupLists.rollback(versionTarget.id, versionNo, `回滚至 v${versionNo}`)
      toast.success(`已回滚到 v${versionNo}，新版本 v${res.new_version} 已生效`)
      setVersionTarget((t) => (t ? { ...t, version: res.new_version } : t))
      load()
      loadVersions(versionTarget.id)
    } catch (err) {
      toast.error(err.message || '回滚失败')
    } finally {
      setRollingBack(null)
    }
  }

  const onImportFile = (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    file.text().then((text) => {
      let payload
      try {
        payload = JSON.parse(text)
      } catch {
        toast.error('导入文件不是合法 JSON')
        return
      }
      const values = Array.isArray(payload) ? payload : (payload.values || [])
      if (!Array.isArray(values) || values.length === 0) {
        toast.error('导入文件缺少 values 数组')
        return
      }
      setEditing(null)
      setForm({
        name: String(payload.name || '').trim(),
        list_type: ['ip', 'domain', 'string'].includes(payload.list_type) ? payload.list_type : 'ip',
        description: String(payload.description || ''),
        valuesText: values.map((v) => String(v)).join('\n'),
        enabled: 1,
      })
      setModalOpen(true)
      toast.info('已载入导入内容，请确认名称后保存')
    }).catch(() => toast.error('读取导入文件失败'))
  }

  const columns = [
    {
      key: 'name', header: '名单名称', width: '220px',
      render: (row) => (
        <div className="min-w-0">
          <div className="truncate font-mono text-sm font-medium text-foreground" title={row.name}>{row.name}</div>
          {row.description && <div className="mt-0.5 truncate text-xs text-muted-foreground" title={row.description}>{row.description}</div>}
        </div>
      ),
    },
    {
      key: 'list_type', header: '类型', width: '130px',
      render: (row) => <Badge variant={TYPE_VARIANT[row.list_type] || 'neutral'}>{TYPE_LABEL[row.list_type] || row.list_type}</Badge>,
    },
    { key: 'value_count', header: '条目数', width: '90px', numeric: true, render: (row) => <span className="tabular-nums">{Number(row.value_count || 0).toLocaleString('zh-CN')}</span> },
    { key: 'version', header: '版本', width: '70px', numeric: true, render: (row) => <span className="font-mono text-xs text-muted-foreground">v{row.version}</span> },
    {
      key: 'enabled', header: '状态', width: '80px',
      render: (row) => <Badge variant={row.enabled ? 'success' : 'neutral'}>{row.enabled ? '启用' : '停用'}</Badge>,
    },
    { key: 'updated_by', header: '更新人', width: '100px', render: (row) => <span className="text-xs text-muted-foreground">{row.updated_by || '--'}</span> },
    { key: 'updated_at', header: '更新时间', width: '150px', render: (row) => <span className="text-xs text-muted-foreground">{row.updated_at || '--'}</span> },
    {
      key: 'ops', header: '操作', width: '280px',
      render: (row) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => openEdit(row)}><Pencil size={14} />编辑</Button>
          <Button size="sm" variant="ghost" onClick={() => openVersions(row)}><History size={14} />历史</Button>
          <Button size="sm" variant="ghost" loading={exportingId === row.id} onClick={() => exportOne(row)}><Download size={14} /></Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => toggle(row)}>{row.enabled ? '停用' : '启用'}</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => remove(row)}><Trash2 size={14} /></Button>
        </div>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        title="名单库"
        extra="维护 IP/域名/字符串名单；规则与事件策略通过 in_list / not_in_list 按名称引用"
        actions={(
          <div className="flex items-center gap-2">
            <input ref={fileRef} type="file" accept=".json,application/json" className="hidden" onChange={onImportFile} />
            <Button variant="secondary" disabled={!canEdit} onClick={() => fileRef.current?.click()}><Upload size={16} />导入</Button>
            <Button variant="secondary" onClick={load} disabled={loading}><RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新</Button>
            <Button disabled={!canEdit} onClick={openCreate}><Plus size={16} />新建名单</Button>
          </div>
        )}
      />
      <Card className="mt-4" bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <SearchInput value={search} onChange={setSearch} placeholder="搜索名称 / 描述 / 类型" className="w-72" />
          <span className="text-xs text-muted-foreground">共 {filtered.length} 个名单</span>
          <span className="ml-auto text-xs text-muted-foreground">更新后最迟 30 秒在其他进程生效</span>
        </div>
        <DataTable
          columns={columns}
          data={filtered}
          loading={loading}
          rowKey="id"
          emptyText="暂无名单"
          emptyDescription="新建名单后，可在事件策略/告警规则条件中使用「命中名单 / 未命中名单」操作符。"
        />
      </Card>

      <Modal
        open={modalOpen}
        size="lg"
        title={editing ? `编辑名单：${editing.name}` : '新建名单'}
        onClose={() => setModalOpen(false)}
        footer={(
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setModalOpen(false)}>取消</Button>
            <Button onClick={save} disabled={saving}>{saving ? '保存中…' : '保存'}</Button>
          </div>
        )}
      >
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-4">
            <TextInput label="名单名称（条件引用）" value={form.name} onChange={(v) => setForm((f) => ({ ...f, name: v }))} placeholder="如 xdr_bad_ips" required />
            <SelectInput label="类型" value={form.list_type} onChange={(v) => setForm((f) => ({ ...f, list_type: v }))} options={TYPE_OPTIONS} />
          </div>
          <TextInput label="描述" value={form.description} onChange={(v) => setForm((f) => ({ ...f, description: v }))} placeholder="用途、来源、维护人" />
          <TextArea
            label={`名单值（${valuesOf(form.valuesText).length} 条，每行一个）`}
            value={form.valuesText}
            onChange={(v) => setForm((f) => ({ ...f, valuesText: v }))}
            rows={12}
            hint={form.list_type === 'ip'
              ? '支持单个 IP、CIDR（如 10.0.0.0/8）；非法条目会在详情中提示，匹配时自动忽略。'
              : '域名按忽略大小写精确匹配；字符串按原值精确匹配。'}
          />
          <CheckRow label="启用（参与条件匹配与富化）" checked={!!form.enabled} onChange={(v) => setForm((f) => ({ ...f, enabled: v ? 1 : 0 }))} />
          <div className="flex items-center gap-2 rounded-md border border-border bg-muted px-3 py-2 text-xs text-muted-foreground">
            <ListChecks className="h-3.5 w-3.5" />
            条件示例：`src_ip` 「命中名单」 `xdr_bad_ips`；名单不可用或字段缺失时一律不命中（fail-closed）。
          </div>
        </div>
      </Modal>

      <Drawer
        open={versionsOpen}
        width="w-[640px]"
        title={`版本历史${versionTarget ? ` · ${versionTarget.name}` : ''}`}
        onClose={() => setVersionsOpen(false)}
        footer={<div className="flex justify-end"><Button variant="secondary" onClick={() => setVersionsOpen(false)}>关闭</Button></div>}
      >
        <div className="space-y-3">
          <p className="text-xs text-muted-foreground">
            创建、更新与回滚都会生成版本快照；回滚恢复名单值与类型/描述，保留当前名称，避免引用该名单的规则失效。
          </p>
          {versionsLoading ? (
            <div className="py-12 text-center text-sm text-muted-foreground">加载中…</div>
          ) : versions.length === 0 ? (
            <div className="rounded-lg border border-border px-4 py-12 text-center text-sm text-muted-foreground">
              暂无版本快照（存量名单会在下次更新或回滚时自动补录基线）
            </div>
          ) : (
            <div className="overflow-hidden rounded-lg border border-border">
              <table className="w-full text-left text-xs">
                <thead className="bg-muted">
                  <tr>
                    <th className="px-3 py-2">版本</th>
                    <th className="px-3 py-2">条目数</th>
                    <th className="px-3 py-2">类型</th>
                    <th className="px-3 py-2">说明</th>
                    <th className="px-3 py-2">创建人</th>
                    <th className="px-3 py-2">时间</th>
                    <th className="px-3 py-2">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {versions.map((v) => {
                    const isCurrent = versionTarget && Number(v.version_no) === Number(versionTarget.version)
                    return (
                      <tr key={v.id} className="border-t border-border">
                        <td className="px-3 py-2 font-mono">
                          v{v.version_no}
                          {isCurrent && <Badge variant="success" className="ml-1.5">当前</Badge>}
                        </td>
                        <td className="px-3 py-2 tabular-nums">{Number(v.value_count || 0).toLocaleString('zh-CN')}</td>
                        <td className="px-3 py-2 text-muted-foreground">{TYPE_LABEL[v.list_type] || v.list_type}</td>
                        <td className="max-w-[170px] truncate px-3 py-2 text-muted-foreground" title={v.remark}>{v.remark || '--'}</td>
                        <td className="px-3 py-2 text-muted-foreground">{v.created_by || '--'}</td>
                        <td className="px-3 py-2 text-muted-foreground">{v.created_at || '--'}</td>
                        <td className="px-3 py-2">
                          <div className="flex items-center gap-1">
                            <Button size="sm" variant="ghost" onClick={() => viewVersion(v.version_no)}>
                              <Eye className="h-3.5 w-3.5" />查看
                            </Button>
                            {canEdit && !isCurrent && (
                              <Button
                                size="sm"
                                variant="ghost"
                                loading={rollingBack === v.version_no}
                                onClick={() => doRollback(v.version_no)}
                              >
                                <RotateCcw className="h-3.5 w-3.5" />回滚
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </Drawer>

      <Modal
        open={!!versionDetail || versionDetailLoading}
        size="lg"
        title={versionDetail ? `版本详情：v${versionDetail.version_no}` : '版本详情'}
        onClose={() => { setVersionDetail(null); setVersionDetailLoading(false) }}
        footer={<div className="flex justify-end"><Button variant="secondary" onClick={() => { setVersionDetail(null); setVersionDetailLoading(false) }}>关闭</Button></div>}
      >
        {versionDetailLoading ? (
          <div className="py-10 text-center text-sm text-muted-foreground">加载中…</div>
        ) : versionDetail && (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div><span className="text-muted-foreground">名称：</span>{versionDetail.name}</div>
              <div><span className="text-muted-foreground">类型：</span>{TYPE_LABEL[versionDetail.list_type] || versionDetail.list_type}</div>
              <div><span className="text-muted-foreground">条目数：</span>{versionDetail.value_count}</div>
              <div><span className="text-muted-foreground">创建人：</span>{versionDetail.created_by || '--'}</div>
              <div className="col-span-2"><span className="text-muted-foreground">说明：</span>{versionDetail.remark || '--'}</div>
            </div>
            <pre className="max-h-[50vh] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-border bg-muted p-3 font-mono text-xs leading-relaxed text-foreground">
              {(versionDetail.values || []).join('\n')}
            </pre>
          </div>
        )}
      </Modal>
    </PageContainer>
  )
}
