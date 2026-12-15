// 事件策略可视化条件组（R2）：支持 AND/OR 与一层子组
import { Plus, Trash2 } from 'lucide-react'

import { CompactSelect } from './ui'
import { inputBaseCls } from './property/FormControls'

const OPS = [
  { value: 'eq', label: '等于' },
  { value: 'ne', label: '不等于' },
  { value: 'in', label: '属于（多值）' },
  { value: 'not_in', label: '不属于（多值）' },
  { value: 'contains', label: '包含' },
  { value: 'regex', label: '正则匹配' },
  { value: 'in_cidr', label: 'IP 属于网段' },
  { value: 'in_list', label: '命中名单（LookupList）' },
  { value: 'not_in_list', label: '未命中名单（LookupList）' },
  { value: 'gte', label: '大于等于' },
  { value: 'lte', label: '小于等于' },
  { value: 'gt', label: '大于' },
  { value: 'lt', label: '小于' },
  { value: 'exists', label: '字段存在' },
  { value: 'empty', label: '字段为空' },
]

const NO_VALUE_OPS = new Set(['exists', 'empty'])
const MULTI_OPS = new Set(['in', 'not_in', 'in_cidr'])

function valueText(op, value) {
  if (Array.isArray(value)) return value.join(', ')
  return value == null ? '' : String(value)
}

function toLeaf(item) {
  const op = item?.op || 'eq'
  return {
    field: item?.field || '',
    op,
    value: valueText(op, item?.value),
  }
}

function toGroup(value) {
  if (Array.isArray(value)) {
    return { logic: 'all', items: value.map(toLeaf) }
  }
  if (value && Array.isArray(value.items)) {
    return {
      logic: value.logic === 'any' ? 'any' : 'all',
      items: value.items.map((item) => (
        item?.type === 'group'
          ? { type: 'group', logic: item.logic === 'any' ? 'any' : 'all', items: (item.items || []).map(toLeaf) }
          : toLeaf(item)
      )),
    }
  }
  return { logic: 'all', items: [] }
}

function LogicToggle({ value, onChange }) {
  return (
    <div className="flex items-center gap-1 text-xs">
      <span className="text-muted-foreground">组内关系</span>
      {[['all', '全部满足'], ['any', '任一满足']].map(([key, label]) => (
        <button
          key={key}
          type="button"
          onClick={() => onChange(key)}
          className={`rounded px-1.5 py-0.5 ${value === key ? 'bg-primary text-foreground' : 'bg-secondary text-muted-foreground hover:text-foreground'}`}
        >
          {label}
        </button>
      ))}
    </div>
  )
}

function LeafRow({ item, onChange, onRemove }) {
  const op = item.op || 'eq'
  const noValue = NO_VALUE_OPS.has(op)
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-border bg-card p-2">
      <input
        className={`${inputBaseCls} min-w-[160px] flex-1`}
        placeholder="字段名，如 device_type / src_ip / risk_level"
        value={item.field || ''}
        onChange={(e) => onChange({ ...item, field: e.target.value })}
      />
      <CompactSelect
        size="lg"
        className="min-w-[120px]"
        value={op}
        onChange={(e) => onChange({ ...item, op: e.target.value })}
      >
        {OPS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </CompactSelect>
      {noValue ? (
        <span className="min-w-[140px] flex-1 text-xs text-muted-foreground">无需填写比较值</span>
      ) : (
        <input
          className={`${inputBaseCls} min-w-[180px] flex-1`}
          placeholder={
            op === 'in_list' || op === 'not_in_list'
              ? '名单名称'
              : MULTI_OPS.has(op) ? '多个值用逗号分隔' : op === 'regex' ? '正则表达式' : '比较值'
          }
          value={item.value ?? ''}
          onChange={(e) => onChange({ ...item, value: e.target.value })}
        />
      )}
      <button
        type="button"
        onClick={onRemove}
        className="shrink-0 rounded-md border border-border p-2 text-muted-foreground hover:border-destructive hover:text-destructive"
        title="删除条件"
      >
        <Trash2 size={13} />
      </button>
    </div>
  )
}

function GroupBody({ group, onChange, depth }) {
  const items = group.items || []
  const updateItem = (index, next) => {
    onChange({ ...group, items: items.map((it, i) => (i === index ? next : it)) })
  }
  const removeItem = (index) => {
    onChange({ ...group, items: items.filter((_, i) => i !== index) })
  }
  const addLeaf = () => {
    onChange({ ...group, items: [...items, { field: '', op: 'eq', value: '' }] })
  }
  const addGroup = () => {
    onChange({
      ...group,
      items: [...items, { type: 'group', logic: 'all', items: [{ field: '', op: 'eq', value: '' }] }],
    })
  }

  return (
    <div className={depth > 0 ? 'rounded-md border border-dashed border-border p-2' : ''}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <LogicToggle value={group.logic === 'any' ? 'any' : 'all'} onChange={(logic) => onChange({ ...group, logic })} />
        <div className="flex items-center gap-1.5">
          <button type="button" onClick={addLeaf} className="rounded-md border border-dashed border-border px-2 py-1 text-xs text-muted-foreground hover:border-primary hover:text-primary">
            <Plus size={12} className="mr-1 inline" />添加条件
          </button>
          {depth === 0 && (
            <button type="button" onClick={addGroup} className="rounded-md border border-dashed border-border px-2 py-1 text-xs text-muted-foreground hover:border-primary hover:text-primary">
              <Plus size={12} className="mr-1 inline" />添加子组
            </button>
          )}
        </div>
      </div>
      {items.length === 0 ? (
        <div className="rounded-md border border-dashed border-border px-3 py-3 text-xs text-muted-foreground">
          暂无条件，表示匹配全部事件
        </div>
      ) : (
        <div className="flex flex-col gap-1.5">
          {items.map((item, index) => (
            item?.type === 'group' ? (
              <div key={index} className="relative rounded-md border border-border bg-muted/30 p-2">
                <div className="mb-1 flex items-center justify-between">
                  <span className="text-xs font-medium text-muted-foreground">子组 {index + 1}</span>
                  <button type="button" onClick={() => removeItem(index)} className="text-xs text-muted-foreground hover:text-destructive">
                    删除子组
                  </button>
                </div>
                <GroupBody
                  group={item}
                  depth={depth + 1}
                  onChange={(next) => updateItem(index, next)}
                />
              </div>
            ) : (
              <LeafRow
                key={index}
                item={item}
                onChange={(next) => updateItem(index, next)}
                onRemove={() => removeItem(index)}
              />
            )
          ))}
        </div>
      )}
    </div>
  )
}

/** 可视化条件组；value 可为数组或 {logic, items}。 */
export default function ConditionGroupBuilder({ value, onChange, label = '条件组' }) {
  const group = toGroup(value)
  return (
    <div>
      <div className="mb-1.5 text-xs font-medium text-muted-foreground">{label}</div>
      <GroupBody group={group} depth={0} onChange={onChange} />
    </div>
  )
}

/** 保存前把多值字符串转为数组（in / not_in / in_cidr）。 */
export function normalizeConditionValues(group) {
  if (!group || typeof group !== 'object') return group
  const walk = (node) => {
    if (node?.type === 'group') {
      return { ...node, items: (node.items || []).map(walk) }
    }
    const op = node?.op || 'eq'
    let value = node?.value ?? ''
    if (MULTI_OPS.has(op) && typeof value === 'string') {
      value = value.split(',').map((v) => v.trim()).filter(Boolean)
    }
    return { ...node, value }
  }
  if (Array.isArray(group)) return group.map(walk)
  return { ...group, items: (group.items || []).map(walk) }
}
