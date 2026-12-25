// 节点字段清单（Schema）—— 字段定义集中处
// 从 nodeCatalog.js 导入字段名/默认值（唯一事实源），这里补充字段的 类型/必填 标注，
// 供后端硬校验与后续前端表单自动渲染使用。
// 加字段流程：改 nodeCatalog.js 的 defaultData + 在 REQUIRED_FIELDS 补充必填标注。
import { nodeCatalog } from './nodeCatalog.js'

// 根据默认值推断字段类型
function inferType(def) {
  if (def === null || def === undefined) return 'string'
  if (typeof def === 'boolean') return 'boolean'
  if (typeof def === 'number') return 'number'
  if (Array.isArray(def)) return 'array'
  if (typeof def === 'object') return 'object'
  return 'string'
}

// 硬必填字段（缺失会明显导致执行失败）；与后端 node_executors.HARD_REQUIRED_FIELDS 保持一致
export const REQUIRED_FIELDS = {
  http_request: ['url'],
  send_notification: ['recipients'],
  tool: ['tool_name'],
  device_action: ['device_id', 'action_id'],
  webhook_trigger: ['method'],
  block_ip: ['target_ip'],
  llm: ['user_prompt'],
  ai_agent: ['user_prompt'],
}


// 字段元数据：中文标签 + select 选项 + 类型覆盖（自动渲染用）
// 目前覆盖 12 个"无手写表单"节点（自动渲染）；其他节点字段默认用字段名作为 label。
export const FIELD_META = {
  wait: {
    wait_mode: { label: '等待模式', type: 'select', options: [{ value: 'duration', label: '持续时长' }, { value: 'until', label: '等待到时间' }] },
    duration: { label: '等待时长（秒）', type: 'number' },
    until_time: { label: '等待到时间', type: 'string' },
  },
  schedule_trigger: {
    cron: { label: 'Cron 表达式', type: 'string', hint: '例：0 * * * *（每小时）' },
    timezone: { label: '时区', type: 'string' },
  },
  event_trigger: {
    event_source: { label: '事件来源', type: 'select', options: [{ value: 'alert', label: '告警' }, { value: 'asset', label: '资产' }, { value: 'system', label: '系统' }] },
    event_type: { label: '事件类型', type: 'string' },
  },
  manual_trigger: {
    entry_form: { label: '启动表单', type: 'array' },
  },
  parallel: {
    branches: { label: '并行分支数', type: 'number' },
    wait_all: { label: '是否等待全部完成', type: 'boolean' },
  },
  sub_workflow: {
    sub_workflow_id: { label: '子流程 ID', type: 'number' },
    input_mapping: { label: '输入映射', type: 'object' },
  },
  intent_recognition: {
    query: { label: '查询变量', type: 'string' },
    intents: { label: '意图列表', type: 'array' },
    fallback_intent: { label: '兜底意图', type: 'string' },
  },
  json_parse: {
    source: { label: '输入 JSON 字符串', type: 'textarea' },
    extract_fields: { label: '提取字段', type: 'array' },
  },
  variable_assign: {
    assignments: { label: '变量赋值列表', type: 'array' },
  },
  ticket_create: {
    title: { label: '标题', type: 'string' },
    priority: { label: '优先级', type: 'select', options: [{ value: 'low', label: '低' }, { value: 'medium', label: '中' }, { value: 'high', label: '高' }, { value: 'critical', label: '紧急' }] },
    assignee: { label: '处理人', type: 'string' },
    description_content: { label: '描述内容', type: 'textarea' },
  },
  annotation: {
    content: { label: '内容', type: 'textarea' },
    color: { label: '颜色', type: 'select', options: [
      { value: '#fbbf24', label: '黄' },
      { value: '#f97316', label: '橙' },
      { value: '#ef4444', label: '红' },
      { value: '#22c55e', label: '绿' },
      { value: '#3b82f6', label: '蓝' },
      { value: '#a855f7', label: '紫' },
      { value: '#94a3b8', label: '灰' },
    ] },
  },
  group: {
    group_title: { label: '分组标题', type: 'string' },
    group_color: { label: '分组颜色', type: 'select', options: [
      { value: '#6366f1', label: '靛' },
      { value: '#3b82f6', label: '蓝' },
      { value: '#22c55e', label: '绿' },
      { value: '#f59e0b', label: '橙' },
      { value: '#ef4444', label: '红' },
      { value: '#94a3b8', label: '灰' },
    ] },
  },
}

export const NODE_SCHEMAS = nodeCatalog.map((n) => ({
  type: n.type,
  label: n.label,
  category: n.category,
  description: n.description,
  fields: Object.entries(n.defaultData || {}).map(([name, def]) => {
    const meta = FIELD_META[n.type]?.[name] || {}
    return {
      name,
      type: meta.type || inferType(def),
      label: meta.label || name,
      hint: meta.hint,
      options: meta.options,
      default: def,
      required: (REQUIRED_FIELDS[n.type] || []).includes(name),
    }
  }),
}))

// 按类型取 Schema
export function getNodeSchema(type) {
  return NODE_SCHEMAS.find((s) => s.type === type)
}
