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

export const NODE_SCHEMAS = nodeCatalog.map((n) => ({
  type: n.type,
  label: n.label,
  category: n.category,
  description: n.description,
  fields: Object.entries(n.defaultData || {}).map(([name, def]) => ({
    name,
    type: inferType(def),
    default: def,
    required: (REQUIRED_FIELDS[n.type] || []).includes(name),
  })),
}))

// 按类型取 Schema
export function getNodeSchema(type) {
  return NODE_SCHEMAS.find((s) => s.type === type)
}
