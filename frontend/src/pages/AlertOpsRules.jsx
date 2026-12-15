// 运营规则（威胁分析）：告警运营规则，三个页签
// - GPT研判结论微调：命中的告警不调用大模型，研判结论直接取规则设定值
// - 告警白名单：命中的新告警自动置为「已加白」，安全GPT分析短路为白名单结论
// - 经验规则：安全专家人工纠正安全GPT分析结果后沉淀的规则，后续告警分析时自动调用
// 条件构建器复用告警规则编辑页（标准告警模型字段 + 嵌套条件组）
import { useCallback, useEffect, useMemo, useState } from 'react'
import { BookMarked, Eye, Pencil, Plus, RefreshCw, Wand2, ShieldCheck, Trash2 } from 'lucide-react'

import { alertOpsRuleApi } from '../api/alert'
import { confirm } from '../components/ConfirmDialog'
import { Modal } from '../components/Dialog'
import { inputBaseCls } from '../components/property/FormControls'
import { Badge, Button, Card, DataTable, PageContainer, PageHeader, Pagination, SearchInput, SegmentedTabs } from '../components/ui'
import { toast } from '../store/toastStore'
import { hasPermission } from '../utils/permissions'
import AlertExperienceRules from './AlertExperienceRules'
import { CondGroup, newCondLeaf } from './AlertRuleEditPage'
import { IP_FIELDS, NO_VALUE_OPS, OPS, coerceValue, fieldLabel, fmtCondValue, opLabel } from './alertRuleMeta'
import { validateCidrList, validateIPExpression } from '../utils/ipValidation'

const TABS = [
  { key: 'gpt_tune', label: 'GPT研判结论微调', icon: Wand2 },
  { key: 'whitelist', label: '告警白名单', icon: ShieldCheck },
  { key: 'experience', label: '经验规则', icon: BookMarked },
]
const KIND_LABEL = { gpt_tune: 'GPT研判结论微调规则', whitelist: '告警白名单' }
const VERDICTS = [
  { value: 'attack_success', label: '真实攻击成功' },
  { value: 'attack_failed', label: '真实攻击未成功' },
  { value: 'insufficient', label: '数据不足' },
]
const DURATIONS = [{ value: 7, label: '7天' }, { value: 14, label: '14天' }, { value: 0, label: '永久' }]

const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 19) : '--')

// 条件树 → 人类可读规则内容（组加括号）
function condText(tree) {
  const node = (n) => {
    if (n?.type === 'group') return `(${(n.items || []).map(node).join(n.logic === 'any' ? ' 或 ' : ' 且 ')})`
    if (!n?.field) return ''
    return `${fieldLabel(n.field)} ${opLabel(n.op)}${NO_VALUE_OPS.includes(n.op) ? '' : ` ${fmtCondValue(n.field, n.op, n.value)}`}`
  }
  return (tree?.items || []).map(node).join(tree?.logic === 'any' ? ' 或 ' : ' 且 ')
}

// 条件树值归一（多值转数组、数字转数字）
function cleanTree(node) {
  if (node.type === 'group') {
    return { type: 'group', logic: node.logic, items: node.items.map(cleanTree).filter(Boolean) }
  }
  if (!node.field) return null
  return {
    field: node.field,
    op: node.op,
    value: NO_VALUE_OPS.includes(node.op) ? null : coerceValue(node.op, node.value),
  }
}

// 运营规则的条件只支持告警表字段。条件构建器与告警规则编辑页共用，字段下拉里的「设备名称」
// 不是告警表字段（后端保存时会拒绝）：选中后立即清空该条件的字段，保存时同样拦截
const OPS_UNSUPPORTED_FIELDS = ['device_name']

function dropUnsupportedFields(node) {
  if (node.type === 'group') return { ...node, items: node.items.map(dropUnsupportedFields) }
  if (!OPS_UNSUPPORTED_FIELDS.includes(node.field)) return node
  return { ...node, field: '', value: '' }
}

// 条件树保存前逐条校验叶子（与告警规则编辑页 validateForm 口径一致）：
// 操作符需合法；需要取值的操作符不能是空字符串 / null / 空列表；IP 类条件与网段条件校验格式。
// 入参为 cleanTree 归一后的条件，返回第一条不合法条件的提示，全部合法返回 ''
function condTreeError(items) {
  for (const node of items || []) {
    if (node.type === 'group') {
      const err = condTreeError(node.items)
      if (err) return err
      continue
    }
    const name = `条件「${fieldLabel(node.field)} ${opLabel(node.op)}」`
    if (OPS_UNSUPPORTED_FIELDS.includes(node.field)) return '运营规则的条件不支持「设备名称」字段，请更换条件字段'
    if (!OPS.some((o) => o.value === node.op)) return `${name}的操作符不合法，请重新选择`
    const value = node.value
    if (!NO_VALUE_OPS.includes(node.op)
      && (value === undefined || value === null || value === '' || (Array.isArray(value) && !value.length))) {
      return `${name}未填写取值，请补充后再保存`
    }
    const raw = Array.isArray(value) ? value.join(',') : value
    if (raw?.toString().trim()) {
      const ipError = node.op === 'in_cidr'
        ? validateCidrList(raw, fieldLabel(node.field))
        : IP_FIELDS.includes(node.field) ? validateIPExpression(raw, fieldLabel(node.field)) : null
      if (ipError) return ipError
    }
  }
  return ''
}

function treeToForm(conditions) {
  if (conditions && Array.isArray(conditions.items) && conditions.items.length) {
    return JSON.parse(JSON.stringify({ logic: conditions.logic || 'all', items: conditions.items }))
  }
  return { logic: 'all', items: [newCondLeaf()] }
}

function rowToForm(row) {
  return {
    name: row.name || '',
    enabled: !!row.enabled,
    priority: row.priority ?? 100,
    condTree: treeToForm(row.conditions),
    scope: row.scope || 'all',
    hostText: (row.host_ips || []).join('\n'),
    verdict: row.verdict || 'attack_success',
    retuneHistory: !!row.retune_history,
    duration: row.duration_days ?? 0,
    triggerTypes: [...(row.trigger_types || [])],
    remark: row.remark || '',
  }
}

const newForm = () => ({
  name: '', enabled: true, priority: 100,
  condTree: { logic: 'all', items: [newCondLeaf()] },
  scope: 'all', hostText: '',
  verdict: 'attack_success', retuneHistory: false,
  duration: 0, triggerTypes: [], remark: '',
})

function StatusToggle({ checked, disabled, onChange, expired }) {
  const on = checked && !expired
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      disabled={disabled}
      onClick={(e) => { e.stopPropagation(); if (!disabled) onChange(!checked) }}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
        on ? 'bg-primary' : 'bg-input'
      } ${disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer hover:opacity-80'}`}
      title={expired ? '规则已到期' : checked ? '点击停用' : '点击启用'}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
          on ? 'translate-x-[18px]' : 'translate-x-0.5'
        }`}
      />
    </button>
  )
}

function scopeText(row) {
  if (row.scope !== 'custom') return '全部主机'
  const ips = row.host_ips || []
  return ips.length ? `${ips[0]}${ips.length > 1 ? ` 等 ${ips.length} 项` : ''}` : '--'
}

// 命中告警数：近 30 天 / 近 90 天 两行
function HitCell({ row }) {
  return (
    <span className="flex flex-col font-mono text-xs leading-tight tabular-nums">
      <span className="text-muted-foreground">近30天 <span className="text-foreground">{row.hit_count_30d ?? 0}</span></span>
      <span className="text-muted-foreground">近90天 <span className="text-foreground">{row.hit_count_90d ?? 0}</span></span>
    </span>
  )
}

function FieldLabel({ children, required, hint }) {
  return (
    <div className="mb-1.5 flex flex-wrap items-baseline gap-x-1.5 text-xs">
      <span className="font-medium text-foreground">{children} {required && <span className="text-destructive">*</span>}</span>
      {hint && <span className="leading-snug text-muted-foreground">{hint}</span>}
    </div>
  )
}

const RADIO_CLS = 'flex cursor-pointer items-center gap-1.5 text-sm text-foreground'
const CHECK_CLS = 'h-4 w-4 rounded border-border bg-secondary text-primary focus:ring-primary'

export default function AlertOpsRules() {
  const canEdit = hasPermission('alert_ops_rule', 'edit')
  const [kind, setKind] = useState('gpt_tune')
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [owner, setOwner] = useState('')
  const [togglingId, setTogglingId] = useState(null)
  const [modalOpen, setModalOpen] = useState(false)
  const [viewMode, setViewMode] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(newForm)
  const [saving, setSaving] = useState(false)
  const [recalcing, setRecalcing] = useState(false)
  const [triggerTypeOptions, setTriggerTypeOptions] = useState([])

  const load = useCallback(async () => {
    // 「经验规则」页签由独立组件加载自己的数据
    if (kind === 'experience') return
    setLoading(true)
    try {
      const data = await alertOpsRuleApi.list({ kind, keyword: keyword.trim(), owner: owner.trim(), page, page_size: pageSize })
      setItems((data.items || []).map((r, i) => ({ ...r, _seq: (page - 1) * pageSize + i + 1 })))
      setTotal(data.total || 0)
    } catch (err) {
      toast.error(err.message || '加载运营规则失败')
    } finally {
      setLoading(false)
    }
  }, [kind, keyword, owner, page, pageSize])

  useEffect(() => { load() }, [load])
  useEffect(() => { setPage(1) }, [kind])

  const switchTab = (key) => {
    setKind(key)
    setKeyword('')
    setOwner('')
  }

  const loadTriggerTypes = async () => {
    if (triggerTypeOptions.length) return
    try {
      const data = await alertOpsRuleApi.triggerTypes()
      setTriggerTypeOptions(data.items || [])
    } catch { /* 可选项加载失败不阻塞 */ }
  }

  const openModal = (row, viewOnly) => {
    setEditing(row || null)
    setViewMode(!!viewOnly)
    setForm(row ? rowToForm(row) : newForm())
    setModalOpen(true)
    if (kind === 'whitelist') loadTriggerTypes()
  }

  const save = async () => {
    const condItems = form.condTree.items.map(cleanTree).filter(Boolean)
    const hostIps = form.scope === 'custom'
      ? form.hostText.split(/[\n,，]/).map((s) => s.trim()).filter(Boolean)
      : []
    if (!form.name.trim()) { toast.error('请填写规则名称'); return }
    if (!condItems.length) { toast.error('请至少配置一条规则条件'); return }
    const condError = condTreeError(condItems)
    if (condError) { toast.error(condError); return }
    if (form.scope === 'custom' && !hostIps.length) { toast.error('请填写生效主机'); return }
    const body = {
      kind,
      name: form.name.trim(),
      enabled: !!form.enabled,
      priority: Number(form.priority) || 0,
      conditions: { logic: form.condTree.logic, items: condItems },
      scope: form.scope,
      host_ips: hostIps,
      trigger_types: kind === 'whitelist' ? form.triggerTypes : [],
      remark: kind === 'whitelist' ? form.remark.trim() : '',
    }
    if (kind === 'gpt_tune') {
      body.verdict = form.verdict
      body.retune_history = !!form.retuneHistory
    } else {
      body.duration_days = form.duration
    }
    setSaving(true)
    try {
      if (editing) {
        await alertOpsRuleApi.update(editing.id, body)
        toast.success('规则已更新')
      } else {
        await alertOpsRuleApi.create(body)
        toast.success('规则已创建')
      }
      setModalOpen(false)
      load()
    } catch (err) {
      toast.error(err.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const doRecalc = async () => {
    if (!editing) return
    setRecalcing(true)
    try {
      const fresh = await alertOpsRuleApi.recalc(editing.id)
      setItems((list) => list.map((r) => (r.id === fresh.id ? { ...fresh, _seq: r._seq } : r)))
      setEditing(fresh)
      toast.success(`已重算：近30天 ${fresh.hit_count_30d} 条，近90天 ${fresh.hit_count_90d} 条`)
    } catch (err) {
      toast.error(err.message || '重算失败')
    } finally {
      setRecalcing(false)
    }
  }

  const toggle = async (row) => {
    setTogglingId(row.id)
    try {
      await alertOpsRuleApi.toggle(row.id)
      load()
    } catch (err) {
      toast.error(err.message || '操作失败')
    } finally {
      setTogglingId(null)
    }
  }

  const remove = async (row) => {
    if (!(await confirm({ title: '删除运营规则', message: `确定删除「${row.name}」？`, variant: 'danger' }))) return
    try {
      await alertOpsRuleApi.remove(row.id)
      toast.success('已删除')
      load()
    } catch (err) {
      toast.error(err.message || '删除失败')
    }
  }

  const columns = useMemo(() => {
    const nameCol = {
      key: 'name', header: '规则名称', width: '200px',
      render: (row) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground" title={row.name}>{row.name}</div>
          {row.expired && <Badge variant="warning">已到期</Badge>}
        </div>
      ),
    }
    const condCol = {
      key: 'conditions', header: '规则内容', width: '340px',
      render: (row) => (
        <span className="line-clamp-2 text-xs leading-snug text-muted-foreground" title={condText(row.conditions)}>
          {condText(row.conditions) || '--'}
        </span>
      ),
    }
    const hitCol = { key: 'hits', header: '命中告警数', width: '104px', render: (row) => <HitCell row={row} /> }
    const enabledCol = {
      key: 'enabled', header: '启用状态', width: '88px',
      render: (row) => (
        <StatusToggle
          checked={!!row.enabled}
          expired={row.expired}
          disabled={!canEdit || togglingId === row.id}
          onChange={() => toggle(row)}
        />
      ),
    }
    const opsCol = {
      key: 'ops', header: '操作', width: '150px',
      render: (row) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <Button size="sm" variant="ghost" onClick={() => openModal(row, true)}><Eye size={14} />查看</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => openModal(row, false)}><Pencil size={14} />编辑</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => remove(row)} title="删除"><Trash2 size={14} /></Button>
        </div>
      ),
    }
    if (kind === 'gpt_tune') {
      return [
        { key: 'priority', header: '优先级', width: '72px', numeric: true, render: (row) => <span className="font-mono text-xs tabular-nums">{row.priority}</span> },
        nameCol, condCol, hitCol,
        { key: 'scope', header: '生效主机', width: '130px', render: (row) => <span className="block truncate text-xs" title={scopeText(row)}>{scopeText(row)}</span> },
        { key: 'created_by', header: '创建人', width: '100px', render: (row) => <span className="text-xs">{row.created_by || '--'}</span> },
        { key: 'updated_by', header: '修改人', width: '100px', render: (row) => <span className="text-xs">{row.updated_by || '--'}</span> },
        enabledCol, opsCol,
      ]
    }
    return [
      { key: 'seq', header: '序号', width: '56px', render: (row) => <span className="text-xs text-muted-foreground">{row._seq}</span> },
      nameCol, condCol, hitCol,
      {
        key: 'duration', header: '加白时长', width: '190px',
        render: (row) => (
          <div className="text-xs leading-tight">
            <div>{fmtTime(row.created_at).slice(0, 10)} 至 {row.duration_days ? `${row.duration_days}天` : '永久'}</div>
            {row.expires_at && <div className="text-[11px] text-muted-foreground">到期 {fmtTime(row.expires_at)}</div>}
          </div>
        ),
      },
      {
        key: 'created', header: '创建人/创建时间', width: '160px',
        render: (row) => (
          <div className="text-xs leading-tight">
            <div className="truncate">{row.created_by || '--'}</div>
            <div className="font-mono text-[11px] text-muted-foreground">{fmtTime(row.created_at)}</div>
          </div>
        ),
      },
      {
        key: 'updated', header: '修改人/修改时间', width: '160px',
        render: (row) => (
          <div className="text-xs leading-tight">
            <div className="truncate">{row.updated_by || '--'}</div>
            <div className="font-mono text-[11px] text-muted-foreground">{fmtTime(row.updated_at)}</div>
          </div>
        ),
      },
      { key: 'remark', header: '备注', width: '140px', render: (row) => <span className="line-clamp-2 text-xs text-muted-foreground" title={row.remark}>{row.remark || '--'}</span> },
      enabledCol, opsCol,
    ]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind, page, pageSize, canEdit, togglingId])

  const readOnly = viewMode || !canEdit
  const setF = (patch) => setForm((f) => ({ ...f, ...patch }))
  const kindLabel = KIND_LABEL[kind]
  const modalTitle = `${viewMode ? '查看' : editing ? '编辑' : '新增'}${kindLabel}${viewMode && form.name ? `：${form.name}` : ''}`

  if (kind === 'experience') {
    return (
      <PageContainer>
        <PageHeader
          title="运营规则"
          extra="人工纠正安全GPT分析结果后沉淀的经验规则：同类告警分析时自动调用，逐步提升研判准确率"
          tabs={<SegmentedTabs items={TABS} value={kind} onChange={switchTab} />}
        />
        <div className="mt-4">
          <AlertExperienceRules />
        </div>
      </PageContainer>
    )
  }

  return (
    <PageContainer>
      <PageHeader
        title="运营规则"
        extra="命中规则的告警直接按规则给出研判结论，不再调用大模型"
        actions={(
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={load} disabled={loading}>
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新
            </Button>
            <Button disabled={!canEdit} onClick={() => openModal(null, false)}><Plus size={16} />新增</Button>
          </div>
        )}
        tabs={<SegmentedTabs items={TABS} value={kind} onChange={switchTab} />}
      />
      <Card className="mt-4" bodyClassName="p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
          <SearchInput value={keyword} onChange={(v) => { setKeyword(v); setPage(1) }} placeholder="搜索规则名称" className="w-64" />
          <div className="flex items-center gap-3">
            <SearchInput value={owner} onChange={(v) => { setOwner(v); setPage(1) }} placeholder="创建人 / 修改人" className="w-56" />
            <span className="text-xs text-muted-foreground">共 {total} 条</span>
          </div>
        </div>
        <DataTable
          columns={columns}
          data={items}
          loading={loading}
          rowKey="id"
          resizable
          columnStorageKey={`alert_ops_rules_${kind}_cols`}
          emptyText={`暂无${kindLabel}`}
          emptyDescription={kind === 'gpt_tune'
            ? '新增微调规则后，命中的告警将按规则设定的研判结论输出，不再调用大模型。'
            : '新增白名单后，命中的新告警将自动加白，不再调用大模型分析。'}
        />
        <div className="px-4">
          <Pagination page={page} pageSize={pageSize} total={total} onPageChange={setPage} onPageSizeChange={(v) => { setPageSize(v); setPage(1) }} />
        </div>
      </Card>

      <Modal
        open={modalOpen}
        size="lg"
        title={modalTitle}
        onClose={() => setModalOpen(false)}
        footer={(
          <div className="flex items-center justify-between gap-2">
            <div>
              {editing && !viewMode && (
                <Button variant="secondary" onClick={doRecalc} disabled={recalcing || saving}>
                  <RefreshCw size={14} className={recalcing ? 'animate-spin' : ''} />重新计算命中告警数
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button variant="secondary" onClick={() => setModalOpen(false)}>{viewMode ? '关闭' : '取消'}</Button>
              {!viewMode && <Button onClick={save} disabled={saving || !canEdit}>{saving ? '保存中…' : '确定'}</Button>}
            </div>
          </div>
        )}
      >
        <div className="space-y-4">
          {!viewMode && (
            <label className="flex cursor-pointer items-center gap-2 text-sm text-foreground">
              <input type="checkbox" className={CHECK_CLS} checked={form.enabled} onChange={(e) => setF({ enabled: e.target.checked })} />
              启用规则
            </label>
          )}

          <div className="grid grid-cols-2 gap-4">
            <div>
              <FieldLabel required>规则名称</FieldLabel>
              <input className={`${inputBaseCls} h-8 w-full`} value={form.name} maxLength={255} disabled={readOnly}
                placeholder="请输入规则名称" onChange={(e) => setF({ name: e.target.value })} />
            </div>
            {kind === 'gpt_tune' ? (
              <div>
                <FieldLabel hint="数值越小越先匹配">优先级</FieldLabel>
                <input type="number" className={`${inputBaseCls} h-8 w-full font-mono`} value={form.priority} disabled={readOnly}
                  onChange={(e) => setF({ priority: e.target.value })} />
              </div>
            ) : (
              <div>
                <FieldLabel>触发类型</FieldLabel>
                {readOnly ? (
                  <input className={`${inputBaseCls} h-8 w-full`} disabled value={form.triggerTypes.join('、') || '不限'} />
                ) : (
                  <select multiple value={form.triggerTypes} className={`${inputBaseCls} h-[68px] w-full py-1 text-xs`}
                    onChange={(e) => setF({ triggerTypes: Array.from(e.target.selectedOptions).map((o) => o.value) })}>
                    {triggerTypeOptions.map((o) => <option key={o.value} value={o.value}>{o.label}（{o.count}）</option>)}
                  </select>
                )}
              </div>
            )}
          </div>

          <div>
            <FieldLabel required={!viewMode}>规则条件</FieldLabel>
            {viewMode ? (
              <div className="whitespace-pre-wrap break-words rounded-lg border border-border bg-muted/30 px-3 py-2 text-sm text-foreground">
                {condText(form.condTree)}
              </div>
            ) : (
              <CondGroup group={form.condTree} depth={1} excludeFields={OPS_UNSUPPORTED_FIELDS} onChange={(next) => {
                const cleaned = dropUnsupportedFields(next)
                if (cleaned !== next) toast.error('运营规则的条件不支持「设备名称」字段，请选择其他字段')
                setF({ condTree: cleaned })
              }} />
            )}
          </div>

          <div>
            <FieldLabel required={!viewMode}>生效主机</FieldLabel>
            <div className="flex flex-wrap items-center gap-4">
              {['all', 'custom'].map((s) => (
                <label key={s} className={readOnly ? RADIO_CLS.replace('cursor-pointer', '') : RADIO_CLS}>
                  <input type="radio" name="ops-scope" className={CHECK_CLS} checked={form.scope === s} disabled={readOnly}
                    onChange={() => setF({ scope: s })} />
                  {s === 'all' ? '全部主机' : '自定义'}
                </label>
              ))}
            </div>
            {form.scope === 'custom' && (
              <textarea
                className={`${inputBaseCls} mt-2 w-full resize-y font-mono text-xs`}
                rows={3}
                disabled={readOnly}
                placeholder={'每行一个主机 IP 或网段，如\n10.1.2.0/24\n192.168.1.10'}
                value={form.hostText}
                onChange={(e) => setF({ hostText: e.target.value })}
              />
            )}
          </div>

          {kind === 'gpt_tune' ? (
            <>
              <div>
                <FieldLabel required={!viewMode}>GPT研判结论</FieldLabel>
                <div className="flex flex-wrap items-center gap-4">
                  {VERDICTS.map((v) => (
                    <label key={v.value} className={readOnly ? RADIO_CLS.replace('cursor-pointer', '') : RADIO_CLS}>
                      <input type="radio" name="ops-verdict" className={CHECK_CLS} checked={form.verdict === v.value} disabled={readOnly}
                        onChange={() => setF({ verdict: v.value })} />
                      {v.label}
                    </label>
                  ))}
                </div>
              </div>
              <div>
                <FieldLabel hint="重新分析该规则近 24 小时内命中的历史告警，结论按本规则覆盖" />
                <label className={`flex items-center gap-2 text-sm text-foreground ${readOnly ? '' : 'cursor-pointer'}`}>
                  <input type="checkbox" className={CHECK_CLS} checked={form.retuneHistory} disabled={readOnly}
                    onChange={(e) => setF({ retuneHistory: e.target.checked })} />
                  保存时同步调整 24h 内历史告警结论
                </label>
              </div>
            </>
          ) : (
            <>
              <div>
                <FieldLabel>加白时长</FieldLabel>
                <div className="flex flex-wrap items-center gap-4">
                  {DURATIONS.map((d) => (
                    <label key={d.value} className={readOnly ? RADIO_CLS.replace('cursor-pointer', '') : RADIO_CLS}>
                      <input type="radio" name="ops-duration" className={CHECK_CLS} checked={form.duration === d.value} disabled={readOnly}
                        onChange={() => setF({ duration: d.value })} />
                      {d.label}
                    </label>
                  ))}
                </div>
                <div className="mt-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-xs text-foreground">
                  仅对规则生效后新产生的告警生效，历史告警不受影响
                </div>
              </div>
              <div>
                <FieldLabel>备注</FieldLabel>
                <textarea className={`${inputBaseCls} w-full resize-y text-sm`} rows={3} maxLength={1000} disabled={readOnly}
                  placeholder="选填，不超过 1000 字" value={form.remark} onChange={(e) => setF({ remark: e.target.value })} />
              </div>
            </>
          )}
        </div>
      </Modal>
    </PageContainer>
  )
}
