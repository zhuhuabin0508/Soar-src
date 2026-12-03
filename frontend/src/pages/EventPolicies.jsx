// 事件策略（R2）：过滤/抑制/标签/优先级 + 决策可解释
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Info, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'

import { eventPolicyApi } from '../api/alert'
import ConditionGroupBuilder, { normalizeConditionValues } from '../components/ConditionGroupBuilder'
import { confirm } from '../components/ConfirmDialog'
import { Modal } from '../components/Dialog'
import { TextArea, TextInput, SelectInput } from '../components/property/FormControls'
import { Badge, Button, Card, DataTable, PageContainer, PageHeader, SearchInput } from '../components/ui'
import { toast } from '../store/toastStore'
import { hasPermission } from '../utils/permissions'

const ACTION_META = {
  drop: { label: '丢弃', variant: 'danger' },
  suppress: { label: '抑制', variant: 'warning' },
  tag: { label: '打标', variant: 'info' },
  priority: { label: '调优先级', variant: 'primary' },
}

const SCOPE_OPTIONS = [
  { value: 'global', label: '全局' },
  { value: 'device_type', label: '按设备类型' },
  { value: 'source', label: '按来源' },
]

const ACTION_OPTIONS = [
  { value: 'tag', label: '打标（追加 risk_tag）' },
  { value: 'priority', label: '调优先级（risk_level）' },
  { value: 'suppress', label: '抑制（不生成事件）' },
  { value: 'drop', label: '丢弃（不生成事件）' },
]

const EMPTY_FORM = {
  name: '',
  description: '',
  enabled: 1,
  priority: 100,
  scope: 'global',
  scope_value: '',
  action: 'tag',
  reason: '',
  conditions: { logic: 'all', items: [] },
  action_config: '{"tags": ["重点关注"]}',
}

function actionHint(action) {
  if (action === 'tag') return 'JSON：{"tags": ["标签1", "标签2"]}'
  if (action === 'priority') return 'JSON：{"risk_level": 1}（0 严重 / 1 高危 / 2 中危 / 3 低危 / 4 信息）'
  return 'JSON：可为空 {}；丢弃/抑制必须填写原因'
}

function condSummary(conditions) {
  if (!conditions || (Array.isArray(conditions) && conditions.length === 0)) return '全部事件'
  if (Array.isArray(conditions)) return `${conditions.length} 条条件（AND）`
  if (Array.isArray(conditions.items)) {
    if (conditions.items.length === 0) return '全部事件'
    return `${conditions.logic === 'any' ? '任一' : '全部'}满足，共 ${conditions.items.length} 项`
  }
  return '自定义条件'
}

export default function EventPolicies() {
  const canEdit = hasPermission('alert_rule', 'edit')
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(false)
  const [search, setSearch] = useState('')
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [decisionsOpen, setDecisionsOpen] = useState(false)
  const [decisions, setDecisions] = useState([])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await eventPolicyApi.list()
      setItems(data.items || [])
    } catch (err) {
      toast.error(err.message || '加载事件策略失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return items
    return items.filter((row) => [row.name, row.description, row.reason, row.action, row.scope]
      .some((v) => String(v || '').toLowerCase().includes(q)))
  }, [items, search])

  const openCreate = () => {
    setEditing(null)
    setForm({ ...EMPTY_FORM })
    setModalOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setForm({
      name: row.name || '',
      description: row.description || '',
      enabled: row.enabled ? 1 : 0,
      priority: row.priority ?? 100,
      scope: row.scope || 'global',
      scope_value: row.scope_value || '',
      action: row.action || 'tag',
      reason: row.reason || '',
      conditions: row.conditions ?? { logic: 'all', items: [] },
      action_config: JSON.stringify(row.action_config ?? {}, null, 2),
    })
    setModalOpen(true)
  }

  const save = async () => {
    if (!form.name.trim()) {
      toast.error('请填写策略名称')
      return
    }
    let actionConfig
    try {
      actionConfig = JSON.parse(form.action_config || '{}')
    } catch {
      toast.error('动作参数不是合法 JSON')
      return
    }
    const conditions = normalizeConditionValues(form.conditions)
    if ((form.action === 'drop' || form.action === 'suppress') && !form.reason.trim()) {
      toast.error('丢弃/抑制策略必须填写原因')
      return
    }
    setSaving(true)
    try {
      const body = {
        name: form.name.trim(),
        description: form.description,
        enabled: form.enabled ? 1 : 0,
        priority: Number(form.priority) || 100,
        scope: form.scope,
        scope_value: form.scope === 'global' ? '' : form.scope_value.trim(),
        action: form.action,
        reason: form.reason,
        conditions,
        action_config: actionConfig,
      }
      if (editing) {
        await eventPolicyApi.update(editing.id, body)
        toast.success('策略已更新')
      } else {
        await eventPolicyApi.create(body)
        toast.success('策略已创建')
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
      await eventPolicyApi.toggle(row.id)
      load()
    } catch (err) {
      toast.error(err.message || '操作失败')
    }
  }

  const remove = async (row) => {
    if (!(await confirm({ title: '删除事件策略', message: `确定删除「${row.name}」？`, variant: 'danger' }))) return
    try {
      await eventPolicyApi.remove(row.id)
      toast.success('已删除')
      load()
    } catch (err) {
      toast.error(err.message || '删除失败')
    }
  }

  const openDecisions = async () => {
    setDecisionsOpen(true)
    try {
      const data = await eventPolicyApi.decisions({ limit: 100 })
      setDecisions(data.items || [])
    } catch (err) {
      toast.error(err.message || '加载决策记录失败')
    }
  }

  const columns = [
    {
      key: 'name', header: '策略名称', width: '220px',
      render: (row) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground" title={row.name}>{row.name}</div>
          {row.description && <div className="mt-0.5 truncate text-xs text-muted-foreground" title={row.description}>{row.description}</div>}
        </div>
      ),
    },
    {
      key: 'scope', header: '作用域', width: '130px',
      render: (row) => (
        <span className="text-xs">
          {row.scope === 'global' ? '全局' : `${row.scope === 'device_type' ? '设备类型' : '来源'}：${row.scope_value || '--'}`}
        </span>
      ),
    },
    { key: 'conditions', header: '条件', width: '150px', render: (row) => <span className="text-xs text-muted-foreground">{condSummary(row.conditions)}</span> },
    {
      key: 'action', header: '动作', width: '100px',
      render: (row) => <Badge variant={ACTION_META[row.action]?.variant || 'neutral'}>{ACTION_META[row.action]?.label || row.action}</Badge>,
    },
    { key: 'priority', header: '优先级', width: '80px', numeric: true, render: (row) => <span className="font-mono text-xs">{row.priority}</span> },
    { key: 'reason', header: '原因', width: '180px', render: (row) => <span className="line-clamp-2 text-xs text-muted-foreground" title={row.reason}>{row.reason || '--'}</span> },
    {
      key: 'enabled', header: '状态', width: '80px',
      render: (row) => <Badge variant={row.enabled ? 'success' : 'neutral'}>{row.enabled ? '启用' : '停用'}</Badge>,
    },
    { key: 'updated_at', header: '更新时间', width: '150px', render: (row) => <span className="text-xs text-muted-foreground">{row.updated_at || '--'}</span> },
    {
      key: 'ops', header: '操作', width: '150px',
      render: (row) => (
        <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => openEdit(row)}><Pencil size={14} />编辑</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => toggle(row)}>{row.enabled ? '停用' : '启用'}</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => remove(row)}><Trash2 size={14} /></Button>
        </div>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        title="事件策略"
        extra="过滤、抑制、打标与优先级调整；命中原因可追溯"
        actions={(
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={openDecisions}><Info size={16} />决策记录</Button>
            <Button variant="secondary" onClick={load} disabled={loading}><RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新</Button>
            <Button disabled={!canEdit} onClick={openCreate}><Plus size={16} />新建策略</Button>
          </div>
        )}
      />
      <Card className="mt-4" bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <SearchInput value={search} onChange={setSearch} placeholder="搜索名称 / 原因 / 动作" className="w-72" />
          <span className="text-xs text-muted-foreground">共 {filtered.length} 条策略</span>
        </div>
        <DataTable
          columns={columns}
          data={filtered}
          loading={loading}
          rowKey="id"
          emptyText="暂无事件策略"
          emptyDescription="新建策略后，可在事件进入告警规则前进行过滤、抑制、打标或调整等级。"
        />
      </Card>

      <Modal
        open={modalOpen}
        size="lg"
        title={editing ? `编辑策略：${editing.name}` : '新建事件策略'}
        onClose={() => setModalOpen(false)}
        footer={(
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setModalOpen(false)}>取消</Button>
            <Button onClick={save} disabled={saving}>{saving ? '保存中…' : '保存'}</Button>
          </div>
        )}
      >
        <div className="grid grid-cols-2 gap-4">
          <TextInput label="策略名称" value={form.name} onChange={(v) => setForm((f) => ({ ...f, name: v }))} required />
          <TextInput label="描述" value={form.description} onChange={(v) => setForm((f) => ({ ...f, description: v }))} />
          <SelectInput label="作用域" value={form.scope} onChange={(v) => setForm((f) => ({ ...f, scope: v }))} options={SCOPE_OPTIONS} />
          <TextInput
            label="作用域取值"
            value={form.scope_value}
            onChange={(v) => setForm((f) => ({ ...f, scope_value: v }))}
            placeholder="如 sangfor_xdr"
            disabled={form.scope === 'global'}
          />
          <SelectInput label="动作" value={form.action} onChange={(v) => setForm((f) => ({ ...f, action: v }))} options={ACTION_OPTIONS} />
          <TextInput label="优先级（越小越先）" value={String(form.priority)} onChange={(v) => setForm((f) => ({ ...f, priority: v }))} placeholder="100" />
          <div className="col-span-2">
            <TextInput label="原因" value={form.reason} onChange={(v) => setForm((f) => ({ ...f, reason: v }))} placeholder="丢弃/抑制必填；其他建议填写" />
          </div>
          <div className="col-span-2">
            <ConditionGroupBuilder
              label="匹配条件"
              value={form.conditions}
              onChange={(v) => setForm((f) => ({ ...f, conditions: v }))}
            />
          </div>
          <div className="col-span-2">
            <TextArea
              label="动作参数（JSON）"
              value={form.action_config}
              onChange={(v) => setForm((f) => ({ ...f, action_config: v }))}
              rows={4}
              hint={actionHint(form.action)}
            />
          </div>
        </div>
      </Modal>

      <Modal open={decisionsOpen} size="xl" title="事件策略决策记录（最近 100 条）" onClose={() => setDecisionsOpen(false)}>
        <div className="max-h-[60vh] overflow-auto rounded border border-border">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-muted">
              <tr>
                <th className="px-3 py-2">时间</th>
                <th className="px-3 py-2">策略</th>
                <th className="px-3 py-2">动作</th>
                <th className="px-3 py-2">事件 UUID</th>
                <th className="px-3 py-2">XDR 告警 ID</th>
                <th className="px-3 py-2">原因</th>
              </tr>
            </thead>
            <tbody>
              {decisions.length === 0 ? (
                <tr><td colSpan={6} className="px-3 py-8 text-center text-muted-foreground">暂无决策记录</td></tr>
              ) : decisions.map((row) => (
                <tr key={row.id} className="border-t border-border">
                  <td className="px-3 py-2 text-muted-foreground">{row.created_at || '--'}</td>
                  <td className="px-3 py-2">{row.policy_name || row.policy_id || '--'}</td>
                  <td className="px-3 py-2">{ACTION_META[row.action]?.label || row.action}</td>
                  <td className="px-3 py-2 font-mono">{row.event_uuid || '--'}</td>
                  <td className="px-3 py-2 font-mono">{row.xdr_alert_id || '--'}</td>
                  <td className="px-3 py-2">{row.reason || '--'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Modal>
    </PageContainer>
  )
}
