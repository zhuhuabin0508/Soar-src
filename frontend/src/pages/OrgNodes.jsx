import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  Ban,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  UserPlus,
} from 'lucide-react'
import { orgNodesApi } from '../api/orgNodes'
import { usersApi } from '../api/users'
import { Modal } from '../components/Dialog'
import { confirm } from '../components/ConfirmDialog'
import { toast } from '../store/toastStore'

const inputCls =
  'w-full rounded-md border border-border bg-background px-3 py-2 text-sm text-foreground outline-none transition-colors focus:border-primary'
const labelCls = 'mb-1 block text-xs font-medium text-muted-foreground'

function collectIds(items, result = []) {
  for (const item of items || []) {
    result.push(item.id)
    collectIds(item.children, result)
  }
  return result
}

function flattenTree(items, depth = 0, result = []) {
  for (const item of items || []) {
    result.push({ ...item, depth })
    flattenTree(item.children, depth + 1, result)
  }
  return result
}

function findFirstCreatable(items) {
  for (const item of items || []) {
    if (item.can_create_child) return item
    const found = findFirstCreatable(item.children)
    if (found) return found
  }
  return null
}

function StatusPill({ status }) {
  const active = status === 'active'
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
        active
          ? 'bg-success/10 text-success'
          : 'bg-muted text-muted-foreground'
      }`}
    >
      {active ? '启用' : '停用'}
    </span>
  )
}

function AccessTag({ children, tone = 'default' }) {
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
        tone === 'danger' ? 'bg-destructive/10 text-destructive' : 'bg-muted text-muted-foreground'
      }`}
    >
      {children}
    </span>
  )
}

function OrgNodeModal({
  open,
  editing,
  form,
  setForm,
  parentOptions,
  scopeAll,
  saving,
  error,
  onClose,
  onSave,
}) {
  const isCreate = !editing
  const allowParentEdit = isCreate || scopeAll
  return (
    <Modal
      open={open}
      title={isCreate ? '新增组织节点' : `编辑「${editing?.name || ''}」`}
      onClose={onClose}
      maxWidth="max-w-xl"
      footer={
        <>
          <button type="button" onClick={onClose} className="btn-secondary">取消</button>
          <button type="button" onClick={onSave} disabled={saving} className="btn-primary btn-sm">
            {saving ? '保存中...' : '保存'}
          </button>
        </>
      }
    >
      {error && (
        <div className="mb-3 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      )}
      <div className="space-y-3">
        <div>
          <label className={labelCls}>节点名称 <span className="text-destructive">*</span></label>
          <input
            className={inputCls}
            value={form.name}
            onChange={(e) => setForm((prev) => ({ ...prev, name: e.target.value }))}
            placeholder="如：安全运营部 / 政务云"
            autoFocus
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className={labelCls}>节点编码</label>
            <input
              className={inputCls}
              value={form.code}
              onChange={(e) => setForm((prev) => ({ ...prev, code: e.target.value }))}
              placeholder="不填则自动生成，导入时优先匹配"
            />
          </div>
          <div>
            <label className={labelCls}>同级排序</label>
            <input
              type="number"
              className={inputCls}
              value={form.sort_order}
              onChange={(e) => setForm((prev) => ({ ...prev, sort_order: e.target.value }))}
            />
          </div>
        </div>
        <div>
          <label className={labelCls}>上级节点</label>
          {allowParentEdit ? (
            <select
              className={inputCls}
              value={form.parent_id ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, parent_id: e.target.value }))}
            >
              <option value="">无（根节点）</option>
              {parentOptions.map((node) => (
                <option key={node.id} value={node.id}>
                  {'　'.repeat(node.depth)}{node.name}
                </option>
              ))}
            </select>
          ) : (
            <div className="rounded-md border border-border bg-muted px-3 py-2 text-sm text-muted-foreground">
              子树维护者不能调整上级节点
            </div>
          )}
        </div>
        <div>
          <label className={labelCls}>状态</label>
          <select
            className={inputCls}
            value={form.status}
            onChange={(e) => setForm((prev) => ({ ...prev, status: e.target.value }))}
          >
            <option value="active">启用</option>
            <option value="disabled">停用</option>
          </select>
        </div>
      </div>
    </Modal>
  )
}

function GrantModal({ open, node, users, form, setForm, saving, error, onClose, onSave }) {
  return (
    <Modal
      open={open}
      title={`添加数据权限${node ? ` · ${node.name}` : ''}`}
      onClose={onClose}
      maxWidth="max-w-lg"
      footer={
        <>
          <button type="button" onClick={onClose} className="btn-secondary">取消</button>
          <button type="button" onClick={onSave} disabled={saving} className="btn-primary btn-sm">
            {saving ? '保存中...' : '保存'}
          </button>
        </>
      }
    >
      {error && (
        <div className="mb-3 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      )}
      <div className="space-y-3">
        <div>
          <label className={labelCls}>用户 <span className="text-destructive">*</span></label>
          <select
            className={inputCls}
            value={form.user_id}
            onChange={(e) => setForm((prev) => ({ ...prev, user_id: e.target.value }))}
            autoFocus
          >
            <option value="">请选择用户</option>
            {users.map((user) => (
              <option key={user.id} value={user.id}>
                {user.display_name ? `${user.display_name}（${user.username}）` : user.username}
                {user.is_active ? '' : '（停用）'}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-2.5 rounded-md border border-border bg-muted/40 p-3">
          <label className="flex items-start gap-2 text-sm text-foreground">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={form.can_view}
              onChange={(e) => setForm((prev) => ({ ...prev, can_view: e.target.checked }))}
            />
            <span>
              查看数据
              <span className="ml-2 text-xs text-muted-foreground">可查看该节点上的资产与部门资产</span>
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm text-foreground">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={form.can_maintain}
              onChange={(e) => setForm((prev) => ({ ...prev, can_maintain: e.target.checked }))}
            />
            <span>
              维护节点
              <span className="ml-2 text-xs text-muted-foreground">可新增下级、改名、排序、启停该节点</span>
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm text-foreground">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={form.include_descendants}
              onChange={(e) => setForm((prev) => ({ ...prev, include_descendants: e.target.checked }))}
            />
            <span>
              包含下级节点
              <span className="ml-2 text-xs text-muted-foreground">按当前组织树实时展开全部下级</span>
            </span>
          </label>
        </div>
      </div>
    </Modal>
  )
}

export default function OrgNodes() {
  const [tree, setTree] = useState({ items: [], total: 0, scope: { all: false, node_ids: [] } })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [expanded, setExpanded] = useState(() => new Set())
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState({ name: '', code: '', parent_id: '', sort_order: 0, status: 'active' })
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState('')
  // 组织树统一管理数据查看权限：选中节点后在右侧面板查看/分配
  const [selectedNodeId, setSelectedNodeId] = useState(null)
  const [access, setAccess] = useState({ own_users: [], grants: [], can_grant: false })
  const [accessLoading, setAccessLoading] = useState(false)
  const [grantOpen, setGrantOpen] = useState(false)
  const [grantSaving, setGrantSaving] = useState(false)
  const [grantError, setGrantError] = useState('')
  const [grantForm, setGrantForm] = useState({
    user_id: '',
    can_view: true,
    can_maintain: false,
    include_descendants: false,
  })
  const [userOptions, setUserOptions] = useState([])

  const scopeAll = !!tree.scope?.all
  const maintainNodeCount = tree.scope?.node_ids?.length ?? 0
  const canCreate = scopeAll || maintainNodeCount > 0
  const flatNodes = useMemo(() => flattenTree(tree.items), [tree.items])
  const selectedNode = useMemo(
    () => flatNodes.find((node) => node.id === selectedNodeId) || null,
    [flatNodes, selectedNodeId],
  )
  const parentOptions = useMemo(
    () => flatNodes.filter((node) => (editing ? node.id !== editing.id : node.can_create_child)),
    [flatNodes, editing],
  )
  const scopeLabel = scopeAll
    ? '全局维护'
    : maintainNodeCount > 0
      ? `按授权维护（${maintainNodeCount} 个节点）`
      : '只读'

  const loadDataAccess = useCallback(async (nodeId) => {
    setAccessLoading(true)
    try {
      const data = await orgNodesApi.dataAccess(nodeId)
      setAccess(data)
    } catch (e) {
      setAccess({ own_users: [], grants: [], can_grant: false })
      toast.error(e.message || '加载数据权限失败')
    } finally {
      setAccessLoading(false)
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await orgNodesApi.tree()
      setTree(data)
      setExpanded(new Set(collectIds(data.items)))
      // 默认选中第一个节点，右侧直接展示其数据权限
      const ids = collectIds(data.items)
      setSelectedNodeId((prev) => (
        prev && ids.includes(prev) ? prev : (ids[0] ?? null)
      ))
    } catch (e) {
      setError(e.message || '加载组织架构失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (selectedNodeId) loadDataAccess(selectedNodeId)
    else setAccess({ own_users: [], grants: [], can_grant: false })
  }, [selectedNodeId, loadDataAccess])

  const toggleExpand = (nodeId) => {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(nodeId)) next.delete(nodeId)
      else next.add(nodeId)
      return next
    })
  }

  const openCreate = (parentId = null) => {
    const fallback = parentId ?? findFirstCreatable(tree.items)?.id ?? ''
    setEditing(null)
    setForm({ name: '', code: '', parent_id: fallback, sort_order: 0, status: 'active' })
    setFormError('')
    setModalOpen(true)
  }

  const openEdit = (node) => {
    setEditing(node)
    setForm({
      name: node.name || '',
      code: node.code || '',
      parent_id: node.parent_id ?? '',
      sort_order: node.sort_order ?? 0,
      status: node.status || 'active',
    })
    setFormError('')
    setModalOpen(true)
  }

  const closeModal = () => {
    if (saving) return
    setModalOpen(false)
    setEditing(null)
    setFormError('')
  }

  const save = async () => {
    if (!form.name.trim()) {
      setFormError('节点名称不能为空')
      return
    }
    setSaving(true)
    setFormError('')
    try {
      const payload = {
        name: form.name.trim(),
        code: form.code.trim() || null,
        sort_order: Number(form.sort_order) || 0,
        status: form.status,
      }
      if (!editing) {
        payload.parent_id = form.parent_id === '' ? null : Number(form.parent_id)
        await orgNodesApi.create(payload)
        toast.success('组织节点已创建')
      } else {
        if (scopeAll) {
          payload.parent_id = form.parent_id === '' ? null : Number(form.parent_id)
        }
        await orgNodesApi.update(editing.id, payload)
        toast.success('组织节点已更新')
      }
      setModalOpen(false)
      setEditing(null)
      await load()
    } catch (e) {
      setFormError(e.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const toggleStatus = async (node) => {
    const next = node.status === 'active' ? 'disabled' : 'active'
    if (next === 'disabled') {
      const ok = await confirm({
        title: '停用组织节点',
        message: `停用「${node.name}」后，新导入和新用户不能再选该节点；已归到该节点的资产仍按原范围可见。`,
        variant: 'danger',
        confirmText: '停用',
      })
      if (!ok) return
    }
    try {
      await orgNodesApi.update(node.id, { status: next })
      toast.success(next === 'active' ? '组织节点已启用' : '组织节点已停用')
      await load()
    } catch (e) {
      toast.error(e.message || '操作失败')
    }
  }

  const removeNode = async (node) => {
    const ok = await confirm({
      title: '删除组织节点',
      message: `确定删除「${node.name}」吗？仅无下级、无用户/授权/资产引用的节点可以删除，删除后不可恢复。`,
      variant: 'danger',
      confirmText: '删除',
    })
    if (!ok) return
    try {
      await orgNodesApi.remove(node.id)
      toast.success('组织节点已删除')
      await load()
    } catch (e) {
      toast.error(e.message || '删除失败')
    }
  }

  const openGrant = () => {
    if (!selectedNode) return
    setGrantForm({ user_id: '', can_view: true, can_maintain: false, include_descendants: false })
    setGrantError('')
    setGrantOpen(true)
    if (userOptions.length === 0) {
      usersApi.options().then(setUserOptions).catch(() => setUserOptions([]))
    }
  }

  const saveGrant = async () => {
    if (!selectedNodeId) return
    if (!grantForm.user_id) {
      setGrantError('请选择用户')
      return
    }
    if (!grantForm.can_view && !grantForm.can_maintain) {
      setGrantError('至少勾选「查看数据」或「维护节点」')
      return
    }
    setGrantSaving(true)
    setGrantError('')
    try {
      await orgNodesApi.addGrant(selectedNodeId, {
        user_id: Number(grantForm.user_id),
        can_view: grantForm.can_view,
        can_maintain: grantForm.can_maintain,
        include_descendants: grantForm.include_descendants,
      })
      toast.success('数据权限已保存')
      setGrantOpen(false)
      await loadDataAccess(selectedNodeId)
    } catch (e) {
      setGrantError(e.message || '保存失败')
    } finally {
      setGrantSaving(false)
    }
  }

  const removeGrant = async (grant) => {
    if (!selectedNode) return
    const ok = await confirm({
      title: '撤销节点授权',
      message: `确定撤销「${grant.display_name || grant.username}」在「${selectedNode.name}」上的数据权限吗？`,
      variant: 'danger',
      confirmText: '撤销',
    })
    if (!ok) return
    try {
      await orgNodesApi.removeGrant(selectedNode.id, grant.id)
      toast.success('节点授权已撤销')
      await loadDataAccess(selectedNode.id)
    } catch (e) {
      toast.error(e.message || '撤销失败')
    }
  }

  const renderNodes = (items, depth = 0) => (items || []).map((node) => {
    const hasChildren = Array.isArray(node.children) && node.children.length > 0
    const isOpen = expanded.has(node.id)
    return (
      <div key={node.id} className="border-b border-border last:border-b-0">
        <div
          onClick={() => setSelectedNodeId(node.id)}
          className={`group flex cursor-pointer items-center gap-2 px-3 py-2.5 transition-colors hover:bg-accent/40 ${
            selectedNodeId === node.id ? 'bg-primary/10' : ''
          }`}
          style={{ paddingLeft: 12 + depth * 22 }}
        >
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); hasChildren && toggleExpand(node.id) }}
            className={`flex h-6 w-6 shrink-0 items-center justify-center rounded text-muted-foreground ${
              hasChildren ? 'hover:bg-accent hover:text-foreground' : 'invisible'
            }`}
            aria-label={isOpen ? '收起' : '展开'}
          >
            {hasChildren && (isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />)}
          </button>
          <Building2 className="h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="truncate text-sm font-medium text-foreground">{node.name}</span>
              {node.code && (
                <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">{node.code}</span>
              )}
              <StatusPill status={node.status} />
              {node.parent_id == null && (
                <span className="text-[11px] text-muted-foreground">根节点</span>
              )}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-1 opacity-100 sm:opacity-0 sm:group-hover:opacity-100">
            {node.can_create_child && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); openCreate(node.id) }}
                className="rounded p-1.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                title="新增下级节点"
              >
                <Plus className="h-3.5 w-3.5" />
              </button>
            )}
            {node.editable && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); openEdit(node) }}
                className="rounded p-1.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                title="编辑"
              >
                <Pencil className="h-3.5 w-3.5" />
              </button>
            )}
            {node.editable && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); toggleStatus(node) }}
                className={`rounded p-1.5 hover:bg-accent ${
                  node.status === 'active' ? 'text-muted-foreground hover:text-destructive' : 'text-success'
                }`}
                title={node.status === 'active' ? '停用' : '启用'}
              >
                {node.status === 'active' ? <Ban className="h-3.5 w-3.5" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
              </button>
            )}
            {node.deletable && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); removeNode(node) }}
                className="rounded p-1.5 text-muted-foreground hover:bg-accent hover:text-destructive"
                title="删除"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>
        {hasChildren && isOpen && renderNodes(node.children, depth + 1)}
      </div>
    )
  })

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-background text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-card px-6 py-4">
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">组织架构</h1>
          <span className="text-xs text-muted-foreground">
            共 <span className="font-medium tabular-nums text-foreground">{tree.total}</span> 个节点
          </span>
          <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
            scopeAll ? 'bg-primary/10 text-primary' : maintainNodeCount > 0 ? 'bg-warning/10 text-warning' : 'bg-muted text-muted-foreground'
          }`}>
            {scopeLabel}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button type="button" onClick={load} className="btn-secondary btn-sm" title="刷新组织架构">
            <RefreshCw className={`mr-1 h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
          {canCreate && (
            <button type="button" onClick={() => openCreate(null)} className="btn-primary btn-sm">
              <Plus className="mr-1 h-3.5 w-3.5" /> {tree.items.length === 0 ? '新建根节点' : '新增节点'}
            </button>
          )}
        </div>
      </header>

      <div className="grid flex-1 grid-cols-1 gap-4 overflow-y-auto p-6 xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0">
          {loading ? (
            <div className="rounded-xl border border-border bg-card p-6">
              <div className="space-y-3">
                {Array.from({ length: 6 }).map((_, index) => (
                  <div key={index} className="h-9 rounded skeleton-shimmer" />
                ))}
              </div>
            </div>
          ) : error ? (
            <div className="rounded-xl border border-destructive/40 bg-destructive/10 p-6 text-sm text-destructive">
              <div className="flex items-center gap-2 font-medium">
                <AlertCircle className="h-4 w-4" /> {error}
              </div>
              <button type="button" onClick={load} className="btn-secondary btn-sm mt-4">重试</button>
            </div>
          ) : tree.items.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border bg-card p-10 text-center">
              <Building2 className="mx-auto h-10 w-10 text-muted-foreground" />
              <h2 className="mt-3 text-base font-medium text-foreground">还没有组织节点</h2>
              <p className="mt-1 text-sm text-muted-foreground">先创建根节点，再按部门或系统逐级维护。</p>
              {canCreate && (
                <button type="button" onClick={() => openCreate(null)} className="btn-primary btn-sm mt-4">
                  <Plus className="mr-1 h-3.5 w-3.5" /> 新建根节点
                </button>
              )}
            </div>
          ) : (
            <div className="overflow-hidden rounded-xl border border-border bg-card">
              {renderNodes(tree.items)}
            </div>
          )}
        </div>

        <aside className="min-w-0 rounded-xl border border-border bg-card p-4">
          {selectedNode ? (
            <>
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <ShieldCheck className="h-4 w-4 shrink-0 text-muted-foreground" />
                    <span className="truncate text-sm font-semibold text-foreground">{selectedNode.name}</span>
                    <StatusPill status={selectedNode.status} />
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">
                    数据查看权限归组织树管理；模块功能权限在角色管理中配置。
                  </p>
                </div>
                {access.can_grant && selectedNode.status === 'active' && (
                  <button type="button" onClick={openGrant} className="btn-secondary btn-sm shrink-0">
                    <UserPlus className="mr-1 h-3.5 w-3.5" /> 添加授权
                  </button>
                )}
              </div>

              {accessLoading ? (
                <div className="mt-4 space-y-2">
                  {Array.from({ length: 4 }).map((_, index) => (
                    <div key={index} className="h-8 rounded skeleton-shimmer" />
                  ))}
                </div>
              ) : (
                <>
                  <section className="mt-4">
                    <h3 className="text-xs font-medium text-muted-foreground">
                      所属用户（{access.own_users?.length || 0}）
                    </h3>
                    {(access.own_users || []).length === 0 ? (
                      <p className="mt-2 text-xs text-muted-foreground">
                        暂无用户归属此节点，可在用户管理中设置所属节点。
                      </p>
                    ) : (
                      <ul className="mt-2 space-y-1.5">
                        {(access.own_users || []).map((user) => (
                          <li
                            key={user.id}
                            className="flex flex-wrap items-center gap-1.5 rounded-md border border-border px-2.5 py-2"
                          >
                            <span className="text-sm text-foreground">{user.display_name || user.username}</span>
                            <span className="text-xs text-muted-foreground">@{user.username}</span>
                            {user.org_include_descendants && <AccessTag>含下级</AccessTag>}
                            {!user.is_active && <AccessTag tone="danger">停用</AccessTag>}
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>

                  <section className="mt-4">
                    <h3 className="text-xs font-medium text-muted-foreground">
                      节点授权（{access.grants?.length || 0}）
                    </h3>
                    {(access.grants || []).length === 0 ? (
                      <p className="mt-2 text-xs text-muted-foreground">
                        暂无额外授权；所属用户默认只看本节点数据。
                      </p>
                    ) : (
                      <ul className="mt-2 space-y-1.5">
                        {(access.grants || []).map((grant) => (
                          <li key={grant.id} className="rounded-md border border-border px-2.5 py-2">
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-sm text-foreground">{grant.display_name || grant.username}</span>
                                  <span className="text-xs text-muted-foreground">@{grant.username}</span>
                                  {!grant.is_active && <AccessTag tone="danger">停用</AccessTag>}
                                </div>
                                <div className="mt-1 flex flex-wrap gap-1">
                                  {grant.can_view && <AccessTag>查看数据</AccessTag>}
                                  {grant.can_maintain && <AccessTag>维护节点</AccessTag>}
                                  {grant.include_descendants && <AccessTag>含下级</AccessTag>}
                                </div>
                              </div>
                              {access.can_grant && (
                                <button
                                  type="button"
                                  onClick={() => removeGrant(grant)}
                                  className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-destructive"
                                  title="撤销授权"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </button>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </>
              )}
            </>
          ) : (
            <p className="text-sm text-muted-foreground">选择左侧组织节点，查看并分配该节点的数据查看权限。</p>
          )}
        </aside>
      </div>

      <OrgNodeModal
        open={modalOpen}
        editing={editing}
        form={form}
        setForm={setForm}
        parentOptions={parentOptions}
        scopeAll={scopeAll}
        saving={saving}
        error={formError}
        onClose={closeModal}
        onSave={save}
      />
      <GrantModal
        open={grantOpen}
        node={selectedNode}
        users={userOptions}
        form={grantForm}
        setForm={setGrantForm}
        saving={grantSaving}
        error={grantError}
        onClose={() => { if (!grantSaving) { setGrantOpen(false); setGrantError('') } }}
        onSave={saveGrant}
      />
    </div>
  )
}
