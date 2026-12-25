// 节点输出字段统一定义（含类型）
// 合并 PropertyPanel / FormControls / VariablePicker / VariablePanel 中重复的 NODE_OUTPUT_FIELDS，
// 并给每个字段补充 type，供前端变量选择器显示类型提示。
// 类型枚举：string / number / boolean / object / array[string] / array[number] / array[object] / file / array[file] / any

export const NODE_OUTPUT_FIELDS = {
  tool: [{ field: 'result', label: 'result (工具返回值)', type: 'any' }],
  ai_agent: [
    { field: 'response', label: 'response (LLM 响应)', type: 'string' },
    { field: 'decision', label: 'decision (决策)', type: 'string' },
  ],
  llm: [{ field: 'text', label: 'text (生成的文本)', type: 'string' }],
  knowledge_retrieval: [
    { field: 'results', label: 'results (命中分段数组)', type: 'array[object]' },
    { field: 'count', label: 'count (命中数量)', type: 'number' },
    { field: 'context', label: 'context (拼接好的上下文文本)', type: 'string' },
  ],
  http_request: [
    { field: 'status', label: 'status (HTTP 状态码)', type: 'number' },
    { field: 'headers', label: 'headers (响应头)', type: 'object' },
    { field: 'body', label: 'body (响应体)', type: 'any' },
  ],
  condition_branch: [
    { field: '_route', label: '_route (分支路由)', type: 'string' },
    { field: '_satisfied', label: '_satisfied (条件是否满足)', type: 'boolean' },
  ],
  send_notification: [{ field: 'sent', label: 'sent (发送状态)', type: 'boolean' }],
  block_ip: [
    { field: 'status', label: 'status (封禁状态)', type: 'string' },
    { field: 'success', label: 'success (是否成功)', type: 'boolean' },
  ],
  device_action: [
    { field: 'output', label: 'output (设备响应)', type: 'any' },
    { field: 'status_code', label: 'status_code (HTTP 状态码)', type: 'number' },
    { field: 'success', label: 'success (是否成功)', type: 'boolean' },
  ],
  human_review: [{ field: 'status', label: 'status (审批状态)', type: 'string' }],
  code_execute: [{ field: 'output', label: 'output (代码执行结果)', type: 'any' }],
  loop: [
    { field: 'loop_mode', label: 'loop_mode (循环模式)', type: 'string' },
    { field: 'output', label: 'output (每轮子图的循环结果)', type: 'any' },
    { field: 'iterations', label: 'iterations (实际循环轮数)', type: 'number' },
  ],
  iteration: [
    { field: 'iteration_count', label: 'iteration_count (迭代次数)', type: 'number' },
    { field: 'items', label: 'items (迭代数据)', type: 'array[object]' },
    { field: 'output', label: 'output (迭代结果数组)', type: 'any' },
  ],
  webhook_trigger: [{ field: 'payload', label: 'payload (触发数据)', type: 'object' }],
}

// 节点类型中文标签（合并 4 处的并集，避免各自定义丢失标签）
export const NODE_TYPE_LABELS = {
  webhook_trigger: 'Webhook触发',
  tool: '工具',
  ai_agent: 'AI智能体',
  llm: 'LLM',
  knowledge_retrieval: '知识库检索',
  http_request: 'HTTP请求',
  condition_branch: '条件分支',
  block_ip: 'IP封禁',
  device_action: '设备动作',
  send_notification: '发送通知',
  human_review: '人工介入',
  code_execute: '代码执行',
  loop: '循环',
  iteration: '迭代',
  manual_trigger: '手动触发',
  schedule_trigger: '定时触发',
  event_trigger: '事件触发',
  start: '开始',
  end: '结束',
  variable_assign: '变量赋值',
  wait: '等待',
  extract_data: '数据提取',
  llm_extract: 'AI抽取',
}
