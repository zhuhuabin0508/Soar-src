import { useEffect, useState, useMemo, useRef, useCallback } from 'react'
import {
  Wrench,
  Webhook, Shuffle, Globe, Bot, MessageSquare, Ban, Shield, Megaphone,
  User, Code2, Repeat, RefreshCw, CircleStop, LogOut, Clock,
  AlertTriangle,
  Play, Copy, Check, Plus, Trash2, ChevronDown, Settings,
} from 'lucide-react'
import { useWorkflowStore } from '../store/workflowStore'
import { getNodeDefinition } from '../constants/nodeCatalog'
import NodeLibrary from './NodeLibrary'
import { getNodeSchema } from '../constants/nodeSchemas'
import { NODE_TYPE_LABELS } from '../constants/nodeOutputs'
import { workflows as workflowsApi, tools as toolsApi, llmConfigs as llmApi, devices as devicesApi, agents as agentsApi, knowledgeBases } from '../api/client'
import { usersApi } from '../api/users'
import {
  Section,
  TextInput,
  NumberInput,
  SelectInput,
  TextArea,
  CheckRow,
  SwitchRow,
  CheckboxGroup,
  KeyValueEditor,
  TypedParamEditor,
  ConditionEditor,
  SwitchEditor,
  VariableIOEditor,
  inputBaseCls,
  inputCls,
  textareaCls,
  labelCls,
  hintCls,
} from './property/FormControls'
import { JsonInputDialog } from './Dialog'
import { VariablePicker, VariableBindField, SlashVarInput, FileAttachmentField, ToolStringParamField } from './VariablePicker'
import ExpressionEditor from './ExpressionEditor'
import { CompactSelect } from './ui'

// 节点图标名 → lucide 组件映射（nodeCatalog.icon 存的是组件名字符串）
// Dify 同款「输出」图标（箭头 + 托盘，白字）
function WorkflowEndIcon({ className = 'h-4 w-4' }) {
  return (
    <svg viewBox="0 0 14 14" fill="none" xmlns="http://www.w3.org/2000/svg" className={className}>
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        fill="currentColor"
        d="M6.67315 1.18094C6.87691 1.0639 7.12769 1.06475 7.33067 1.18315L10.8307 3.22481C11.0323 3.34242 11.1562 3.55826 11.1562 3.79167C11.1562 4.02507 11.0323 4.24091 10.8307 4.35852L7.65625 6.21026V9.91667C7.65625 10.2791 7.36244 10.5729 7 10.5729C6.63756 10.5729 6.34375 10.2791 6.34375 9.91667V5.84577C6.34361 5.83788 6.34361 5.83 6.34375 5.82213V1.75C6.34375 1.51502 6.46939 1.29797 6.67315 1.18094ZM7.65625 4.69078L9.19758 3.79167L7.65625 2.89256V4.69078ZM5.31099 8.25466C5.37977 8.61051 5.14704 8.95473 4.79119 9.0235C3.97285 9.18165 3.32667 9.41764 2.90374 9.67762C2.45323 9.95454 2.40625 10.1564 2.40625 10.2086C2.40625 10.2448 2.42254 10.3508 2.60674 10.5202C2.79151 10.6901 3.09509 10.8732 3.52555 11.0406C4.38229 11.3738 5.61047 11.594 7 11.594C8.38954 11.594 9.61773 11.3738 10.4745 11.0406C10.9049 10.8732 11.2085 10.6901 11.3933 10.5202C11.5775 10.3508 11.5938 10.2448 11.5938 10.2086C11.5938 10.1564 11.5468 9.95454 11.0963 9.67762C10.6733 9.41764 10.0271 9.18165 9.20881 9.0235C8.85296 8.95473 8.62023 8.61051 8.68901 8.25465C8.75778 7.8988 9.102 7.66608 9.45786 7.73485C10.3682 7.91077 11.1803 8.18867 11.7836 8.55947C12.3592 8.91331 12.9062 9.45912 12.9062 10.2086C12.9062 10.7361 12.6287 11.1672 12.2816 11.4864C11.935 11.805 11.4698 12.0618 10.9502 12.2639C9.90679 12.6696 8.50997 12.9065 7 12.9065C5.49004 12.9065 4.09322 12.6696 3.04983 12.2639C2.53023 12.0618 2.06497 11.805 1.7184 11.4864C1.37128 11.1672 1.09375 10.7361 1.09375 10.2086C1.09375 9.45913 1.64077 8.91332 2.21642 8.55947C2.81966 8.18867 3.63181 7.91077 4.54215 7.73485C4.898 7.66608 5.24222 7.8988 5.31099 8.25466Z"
      />
    </svg>
  )
}

const ICON_MAP = {
  WorkflowEnd: WorkflowEndIcon,
  Webhook, Shuffle, Globe, Bot, MessageSquare, Ban, Shield, Megaphone,
  Wrench, User, Code2, Repeat, RefreshCw, CircleStop, LogOut, Clock,
}

// 根据 icon 字段渲染 lucide 图标，未命中时回退到 Wrench
function renderNodeIcon(iconName, className = 'h-5 w-5') {
  const Icon = ICON_MAP[iconName] || Wrench
  return <Icon className={className} />
}



// 输出变量列表：每个变量独立卡片展示，便于区分
// vars: [{ name, desc }] 或字符串数组（自动按首个冒号拆分为 name/desc）
function OutputVarList({ vars, hint }) {
  const items = (vars || []).map((v) =>
    typeof v === 'string'
      ? (() => {
          const idx = v.indexOf(':')
          if (idx < 0) return { name: v, desc: '' }
          return { name: v.slice(0, idx).trim(), desc: v.slice(idx + 1).trim() }
        })()
      : v
  )
  return (
    <div className="flex flex-col gap-1.5">
      {items.map((v, idx) => (
        <div
          key={idx}
          className="rounded-md border border-border bg-muted px-2.5 py-1.5 font-mono text-[11px]"
        >
          <span className="text-primary">{v.name}</span>
          {v.desc && (
            <>
              <span className="text-muted-foreground"> : </span>
              <span className="text-muted-foreground">{v.desc}</span>
            </>
          )}
        </div>
      ))}
      {hint && <div className="text-[11px] text-muted-foreground">{hint}</div>}
    </div>
  )
}

// ===== 折叠面板（CollapsibleSection）=====
// 可复用的折叠区块，默认折叠，点击标题展开
function CollapsibleSection({ title, children, defaultOpen = false, hint }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="rounded-md border border-border bg-muted">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-foreground hover:bg-accent"
      >
        <ChevronDown
          className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-0' : '-rotate-90'}`}
        />
        <span>{title}</span>
        {hint && <span className="ml-auto text-[10px] font-normal normal-case text-muted-foreground">{hint}</span>}
      </button>
      {open && <div className="flex flex-col gap-2.5 border-t border-border p-3">{children}</div>}
    </div>
  )
}

// ===== 错误处理配置（共享组件）=====
// 用于动作节点：ai_agent / llm / http_request / device_action / block_ip / send_notification / tool / code_execute
// 字段：timeout / retry / retry_interval / on_failure / continue_on_error
function ErrorHandlingSection({ data, update, showTimeout = true }) {
  const setField = (field) => (value) => update({ [field]: value })
  return (
    <CollapsibleSection title="错误处理">
      <div className="grid grid-cols-3 gap-2">
        {showTimeout && (
          <NumberInput
            label="超时(秒)"
            value={data.timeout ?? 30}
            onChange={setField('timeout')}
            min={1}
            max={3600}
          />
        )}
        <NumberInput
          label="重试次数"
          value={data.retry ?? 0}
          onChange={setField('retry')}
          min={0}
          max={10}
        />
        <NumberInput
          label="重试间隔(秒)"
          value={data.retry_interval ?? 5}
          onChange={setField('retry_interval')}
          min={0}
          max={600}
        />
      </div>
      <SelectInput
        label="失败时"
        value={data.on_failure ?? 'stop'}
        onChange={setField('on_failure')}
        options={[
          { value: 'continue', label: '继续 (continue)' },
          { value: 'stop', label: '停止 (stop)' },
        ]}
      />
    </CollapsibleSection>
  )
}

// 递归查找节点的所有上游节点（通过 edges 连线关系）
// 返回去重后的上游节点列表（按拓扑顺序）
function getUpstreamNodes(nodeId, nodes, edges) {
  const visited = new Set()
  const result = []
  const queue = [nodeId]
  while (queue.length > 0) {
    const current = queue.shift()
    // 找到所有指向 current 的边的 source
    const sources = edges
      .filter((e) => e.target === current)
      .map((e) => e.source)
    for (const src of sources) {
      if (!visited.has(src)) {
        visited.add(src)
        const node = nodes.find((n) => n.id === src)
        if (node) result.push(node)
        queue.push(src)
      }
    }
  }
  return result
}

// ===== Webhook 触发器增强表单 =====
// 含：完整 URL 一键复制 / 签名验证配置 / 示例 Payload / 测试 Webhook / 失败重试
function WebhookTriggerForm({ node, update, workflowId }) {
  const setField = (field) => (value) => update(node.id, { [field]: value })
  const [copied, setCopied] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState(null) // { status, duration_ms, error }

  // 完整 Webhook URL：优先用 workflowId，否则回退到 node_id 派生
  const webhookUrl = useMemo(() => {
    const base = '/api/v1/webhook'
    if (workflowId) return `${base}/${workflowId}`
    return `${base}/wf_${node.id.replace('node_', '')}`
  }, [workflowId, node.id])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(webhookUrl)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // 忽略剪贴板权限错误
    }
  }

  const handleTestWebhook = async () => {
    setTesting(true)
    setTestResult(null)
    const start = performance.now()
    try {
      const body =
        node.data.sample_payload ||
        JSON.stringify({ event: 'test', timestamp: new Date().toISOString() })
      const resp = await fetch(webhookUrl, {
        method: node.data.method || 'POST',
        headers: { 'Content-Type': node.data.content_type || 'application/json' },
        body,
      })
      const duration = Math.round(performance.now() - start)
      setTestResult({ status: resp.status, duration_ms: duration, ok: resp.ok })
    } catch (err) {
      const duration = Math.round(performance.now() - start)
      setTestResult({ status: 0, duration_ms: duration, error: err.message || String(err) })
    } finally {
      setTesting(false)
    }
  }

  return (
    <>
      <Section title="触发地址" hint="将此 URL 配置到外部系统，事件推送至此即可触发本工作流。">
        <div className="flex items-center gap-1.5">
          <span className="rounded bg-primary/20 px-2 py-1 text-[11px] font-semibold text-primary">
            {node.data.method || 'POST'}
          </span>
          <input
            className="w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-muted-foreground"
            readOnly
            value={webhookUrl}
          />
          <button
            type="button"
            onClick={handleCopy}
            title="复制 URL"
            className="flex h-[30px] w-8 shrink-0 items-center justify-center rounded-md border border-border bg-secondary text-muted-foreground transition hover:bg-muted hover:text-primary"
          >
            {copied ? <Check className="h-3.5 w-3.5 text-success" /> : <Copy className="h-3.5 w-3.5" />}
          </button>
        </div>
      </Section>

      <Section title="请求设置">
        <SelectInput
          label="内容类型 Content-Type"
          value={node.data.content_type}
          onChange={setField('content_type')}
          options={[
            'application/json',
            'application/x-www-form-urlencoded',
            'text/plain',
            'multipart/form-data',
          ]}
        />
      </Section>

      <Section title="Query Parameters">
        <TypedParamEditor value={node.data.query_params} onChange={setField('query_params')} />
      </Section>

      <Section title="Header Parameters">
        <KeyValueEditor
          value={node.data.header_params}
          onChange={setField('header_params')}
          keyPlaceholder="Header 名"
          valuePlaceholder="是否必填（true/false）"
        />
      </Section>

      <Section title="Request Body Parameters">
        <TypedParamEditor value={node.data.body_params} onChange={setField('body_params')} />
      </Section>

      {/* 鉴权提示 */}
      <div className="rounded-md border border-border bg-muted p-2 text-[11px] leading-relaxed text-muted-foreground">
        鉴权请在工作流 Webhook 密钥配置（请求头 X-Webhook-Secret）
      </div>

      {/* 请求示例 Payload */}
      <Section title="请求示例 Payload">
        <TextArea
          label="示例 Payload"
          value={node.data.sample_payload || ''}
          onChange={setField('sample_payload')}
          rows={4}
          placeholder='{"event": "test", "data": {"key": "value"}}'
        />
      </Section>

      {/* 测试 Webhook */}
      <Section title="测试 Webhook">
        <button
          type="button"
          onClick={handleTestWebhook}
          disabled={testing}
          className="flex w-full items-center justify-center gap-1.5 rounded-md border border-primary bg-primary/20 px-3 py-2 text-sm font-medium text-primary transition hover:bg-primary/30 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          {testing ? '测试中…' : '测试 Webhook'}
        </button>
        {testResult && (
          <div className="rounded-md border border-border bg-muted p-2 text-[11px]">
            <div className="flex items-center gap-2">
              <span className="text-muted-foreground">状态：</span>
              {testResult.error ? (
                <span className="text-destructive">失败</span>
              ) : (
                <span className={testResult.ok ? 'text-success' : 'text-warning'}>
                  {testResult.status}
                </span>
              )}
              <span className="ml-auto text-muted-foreground">
                耗时 {testResult.duration_ms}ms
              </span>
            </div>
            {testResult.error && (
              <div className="mt-1 break-all text-destructive">{testResult.error}</div>
            )}
          </div>
        )}
      </Section>

      <Section title="输出变量">
        <OutputVarList vars={['payload : object（触发数据，含 body/query/headers）']} />
      </Section>
    </>
  )
}

// ===== 条件分支可视化增强表单 =====
// 规则积木 + AND/OR 切换 + 变量选择器 + 表达式预览
function ConditionBranchForm({ node, update }) {
  const setField = (field) => (value) => update(node.id, { [field]: value })
  const mode = node.data.mode
  const conditions = Array.isArray(node.data.conditions) ? node.data.conditions : []

  const operatorOpts = [
    { value: '==', label: '等于 ==' },
    { value: '!=', label: '不等于 !=' },
    { value: '>', label: '大于 >' },
    { value: '<', label: '小于 <' },
    { value: '>=', label: '大于等于 >=' },
    { value: '<=', label: '小于等于 <=' },
    { value: 'contains', label: '包含 contains' },
    { value: 'not_contains', label: '不包含 not_contains' },
    { value: 'starts_with', label: '以…开头 starts_with' },
    { value: 'ends_with', label: '以…结尾 ends_with' },
    { value: 'is_empty', label: '为空 is_empty' },
    { value: 'is_not_empty', label: '非空 is_not_empty' },
    { value: 'in', label: '在列表/字符串中 in' },
    { value: 'not_in', label: '不在…中 not_in' },
    { value: 'matches', label: '正则匹配 matches' },
    { value: 'type_is', label: '类型是 type_is' },
  ]

  const updateCondition = (idx, patch) => {
    const next = conditions.map((it, i) => (i === idx ? { ...it, ...patch } : it))
    setField('conditions')(next)
  }
  const addCondition = () =>
    setField('conditions')([...conditions, { variable: '', operator: '==', value: '' }])
  const removeCondition = (idx) =>
    setField('conditions')(conditions.filter((_, i) => i !== idx))

  // 组装表达式预览文本
  const expressionPreview = useMemo(() => {
    if (conditions.length === 0) return '(无条件，默认走「否」分支)'
    const opLabel = (op) => {
      const found = operatorOpts.find((o) => o.value === op)
      return found ? found.value : op
    }
    const parts = conditions.map((c) => {
      const val = ['is_empty', 'is_not_empty'].includes(c.operator)
        ? ''
        : ` ${/^\d+(\.\d+)?$/.test(String(c.value)) ? c.value : `'${c.value}'`}`
      return `(${c.variable || '?'} ${opLabel(c.operator)}${val})`
    })
    return parts.join(` ${node.data.logic || 'AND'} `)
  }, [conditions, node.data.logic])

  if (mode === 'switch') {
    return (
      <Section title="分支配置">
        <SwitchEditor value={node.data.cases} onChange={setField('cases')} currentNodeId={node.id} />
      </Section>
    )
  }

  return (
    <>
      <Section title="分支模式">
        <SelectInput
          label="模式"
          value={mode}
          onChange={setField('mode')}
          options={[
            { value: 'if_else', label: 'IF / ELSE（二分支）' },
            { value: 'switch', label: 'SWITCH（多分支）' },
          ]}
          hint={mode === 'if_else' ? '条件满足走「是」分支，否则走「否」分支。' : '依次匹配每条 Case，命中即走对应出口；全部不命中走默认分支。'}
        />
      </Section>

      <Section title="条件配置">
        {/* AND / OR 切换 */}
        <div className="mb-2 flex items-center gap-1.5">
          <span className="text-[11px] text-muted-foreground">连接符：</span>
          {['AND', 'OR'].map((l) => (
            <button
              key={l}
              type="button"
              onClick={() => setField('logic')(l)}
              className={`rounded px-2 py-0.5 text-[11px] font-semibold transition ${
                (node.data.logic || 'AND') === l
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-secondary text-muted-foreground hover:text-foreground'
              }`}
            >
              {l}
            </button>
          ))}
        </div>

        {/* 条件规则积木列表 */}
        <div className="flex flex-col gap-3">
          {conditions.length === 0 && (
            <p className="text-[11px] text-muted-foreground">暂无条件，默认走「否」分支</p>
          )}
          {conditions.map((item, idx) => (
            <div
              key={idx}
              className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3"
            >
              {/* 条件序号 + 删除 */}
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-medium text-muted-foreground">
                  条件 {idx + 1}
                </span>
                <button
                  type="button"
                  onClick={() => removeCondition(idx)}
                  className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive"
                  title="删除条件"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>

              {/* 变量 */}
              <div>
                <label className={labelCls}>变量</label>
                <VariablePicker
                  currentNodeId={node.id}
                  align="left"
                  field={{ value: item.variable, placeholder: '选择变量' }}
                  onPick={(insert) =>
                    updateCondition(idx, {
                      variable: String(insert || '')
                        .replace(/^\{\{\s*|\s*\}\}$/g, '')
                        .replace(/^\$\{\s*|\s*\}$/g, ''),
                    })
                  }
                />
              </div>

              {/* 操作符 */}
              <div>
                <label className={labelCls}>操作符</label>
                <CompactSelect
                  size="lg"
                  block
                  className="w-full"
                  value={item.operator}
                  onChange={(e) => updateCondition(idx, { operator: e.target.value })}
                >
                  {operatorOpts.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </CompactSelect>
              </div>

              {/* 值 */}
              {!['is_empty', 'is_not_empty'].includes(item.operator) && (
                <div>
                  <label className={labelCls}>比较值</label>
                  <VariableBindField
                    value={item.value}
                    onChange={(val) => updateCondition(idx, { value: val })}
                    currentNodeId={node.id}
                    insertStyle="dollar"
                    placeholder="选择变量，或切到固定值"
                  />
                </div>
              )}
            </div>
          ))}
        </div>

        {/* 添加条件按钮 */}
        <button
          type="button"
          onClick={addCondition}
          className="mt-1.5 flex w-full items-center justify-center gap-1 rounded-md border border-dashed border-border py-1 text-xs text-muted-foreground transition hover:border-primary hover:text-primary"
        >
          <Plus className="h-3.5 w-3.5" />
          添加条件
        </button>
      </Section>

      {/* 条件预览 */}
      <Section title="条件预览" hint="组装后的表达式（只读）">
        <pre className="overflow-auto rounded-md border border-border bg-background p-2 font-mono text-[11px] text-foreground">
          {expressionPreview}
        </pre>
      </Section>

      {/* 分支出口说明 */}
      <Section title="分支出口">
        <div className="grid grid-cols-2 gap-2">
          <TextInput label="真分支标签" value={node.data.true_label} onChange={setField('true_label')} />
          <TextInput label="假分支标签" value={node.data.false_label} onChange={setField('false_label')} />
        </div>
        <div className="rounded-md border border-border bg-muted p-2 text-[11px] leading-relaxed text-muted-foreground">
          满足条件时走「{node.data.true_label || '是'}」分支，否则走「{node.data.false_label || '否'}」分支。
        </div>
      </Section>
    </>
  )
}

// ===== 代码执行节点增强表单 =====
// 语言单选 + 行号 + 语法高亮 + 输出变量列表
function CodeExecuteForm({ node, update }) {
  const setField = (field) => (value) => update(node.id, { [field]: value })
  // 输入参数绑定列表操作
  const listVars = () => node.data.variables || []
  const updateVariable = (idx, patch) => {
    setField('variables')(listVars().map((v, i) => (i === idx ? { ...v, ...patch } : v)))
  }
  const addVariable = () => {
    setField('variables')([...listVars(), { name: '', type: 'String', value_selector: '' }])
  }
  const removeVariable = (idx) => {
    setField('variables')(listVars().filter((_, i) => i !== idx))
  }
  const codeRef = useRef(null)
  const [codeScroll, setCodeScroll] = useState({ top: 0, left: 0 })

  // 关键字集合（Python）
  const keywordSet = useMemo(() => new Set(['def', 'if', 'for', 'return', 'import', 'from', 'while', 'class', 'try', 'except', 'finally', 'with', 'lambda', 'yield', 'raise', 'global', 'nonlocal', 'assert', 'del', 'pass', 'break', 'continue']), [])

  // 行号列表
  const lines = useMemo(() => {
    const code = node.data.code || ''
    return code.split('\n').map((_, i) => i + 1)
  }, [node.data.code])

  // 简单语法高亮：返回带 className 的片段数组
  const tokens = useMemo(() => {
    const text = node.data.code || ''
    if (!text) return []
    // 顺序：注释、字符串、数字、关键字、内置对象
    const regex = /(#.*$|\/\/.*$)|('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`(?:[^`\\]|\\.)*`)|(\b\d+(?:\.\d+)?\b)|([a-zA-Z_][a-zA-Z0-9_]*)/gm
    const result = []
    let lastIndex = 0
    let match
    while ((match = regex.exec(text)) !== null) {
      if (match.index > lastIndex) {
        result.push({ text: text.slice(lastIndex, match.index), className: '' })
      }
      if (match[1]) {
        result.push({ text: match[1], className: 'text-muted-foreground italic' })
      } else if (match[2]) {
        result.push({ text: match[2], className: 'text-success' })
      } else if (match[3]) {
        result.push({ text: match[3], className: 'text-info' })
      } else if (match[4]) {
        if (keywordSet.has(match[4])) {
          result.push({ text: match[4], className: 'text-warning font-semibold' })
        } else {
          result.push({ text: match[4], className: '' })
        }
      }
      lastIndex = regex.lastIndex
    }
    if (lastIndex < text.length) {
      result.push({ text: text.slice(lastIndex), className: '' })
    }
    return result
  }, [node.data.code, keywordSet])

  const handleScroll = () => {
    const el = codeRef.current
    if (!el) return
    setCodeScroll({ top: el.scrollTop, left: el.scrollLeft })
  }

  return (
    <>
      <Section title="语言与代码" hint="在受限沙箱中执行 Python3 代码。json / re / math / datetime / hashlib / base64 已预注入为全局名，直接使用即可（不能 import，也不能用 eval/exec/open 等内置）。代码写 def main(参数名, ...)，参数值来自下方「输入参数」；返回值作为节点输出。">
        {/* 语言标签（暂仅支持 Python） */}
        <div>
          <span className="inline-flex items-center rounded-md border border-primary bg-primary/20 px-2.5 py-1 text-xs font-medium text-primary">
            Python
          </span>
        </div>

        {/* 代码编辑器：行号 + textarea + 高亮覆盖层 */}
        <div className="relative overflow-hidden rounded-md border border-border bg-background">
          <div className="flex">
            {/* 行号列 */}
            <div
              className="select-none overflow-hidden border-r border-border bg-muted px-2 py-2 text-right font-mono text-[11px] leading-[1.5] text-muted-foreground"
              style={{ minWidth: '2.5rem' }}
            >
              {lines.map((n) => (
                <div key={n}>{n}</div>
              ))}
            </div>
            {/* 代码区：高亮覆盖层 + 透明 textarea */}
            <div className="relative min-w-0 flex-1">
              <pre
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 overflow-auto whitespace-pre px-2.5 py-2 font-mono text-[11px] leading-[1.5]"
                style={{ transform: `translate(${-codeScroll.left}px, ${-codeScroll.top}px)` }}
              >
                {tokens.map((t, idx) => (
                  <span key={idx} className={t.className}>
                    {t.text}
                  </span>
                ))}
                {'\n'}
              </pre>
              <textarea
                ref={codeRef}
                onScroll={handleScroll}
                className="relative w-full resize-y bg-transparent px-2.5 py-2 font-mono text-[11px] leading-[1.5] text-transparent caret-foreground outline-none"
                style={{ caretColor: 'var(--foreground)', minHeight: '200px' }}
                rows={12}
                value={node.data.code}
                onChange={(e) => setField('code')(e.target.value)}
                spellCheck={false}
                placeholder={'# json/re/math/datetime/hashlib/base64 已预注入，直接用，不能 import\n# 具名参数从 def main(...) 接收，字面值按字符串传入\n# 示例：\n# def main(items):\n#     return {"count": len(items)}'}
              />
            </div>
          </div>
        </div>
      </Section>

      <Section title="输入参数" hint="给代码节点命名参数，代码里 def main(参数名, ...) 可直接接收。">
        {listVars().length === 0 && (
          <p className="text-xs text-muted-foreground">暂无输入参数</p>
        )}
        {listVars().map((v, idx) => (
          <div
            key={idx}
            className="mb-2 flex flex-col gap-1.5 rounded-md border border-border bg-secondary/40 p-2"
          >
            <div className="flex gap-2">
              <input
                className="w-1/2 rounded-md border border-border bg-secondary px-2 py-1 text-xs text-foreground outline-none focus:border-primary"
                placeholder="参数名，如 query_result"
                value={v.name || ''}
                onChange={(e) => updateVariable(idx, { name: e.target.value })}
              />
              <select
                className="w-1/2 rounded-md border border-border bg-secondary px-2 py-1 text-xs text-foreground outline-none focus:border-primary"
                value={v.type || 'String'}
                onChange={(e) => updateVariable(idx, { type: e.target.value })}
              >
                {['String', 'Number', 'Boolean', 'Object', 'Array'].map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <VariablePicker
                  currentNodeId={node.id}
                  align="left"
                  insertStyle="raw"
                  field={{
                    value: Array.isArray(v.value_selector)
                      ? v.value_selector.join('.')
                      : (v.value_selector || ''),
                    placeholder: '选择变量',
                  }}
                  onPick={(path) => updateVariable(idx, { value_selector: path ? String(path).split('.') : [] })}
                />
              </div>
              <button
                type="button"
                title="删除参数"
                onClick={() => removeVariable(idx)}
                className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        ))}
        <button type="button" onClick={addVariable} className="btn-secondary btn-sm w-full">
          + 添加参数
        </button>
      </Section>

      <Section title="可用模块" hint="以下模块已预注入为全局名，直接使用即可；沙箱内不能 import 任何模块。">
        <div className="rounded-md border border-border bg-muted p-2 font-mono text-[11px] text-muted-foreground">
          json · re · math · datetime · hashlib · base64
        </div>
      </Section>

      {/* 输出变量：与 Dify 代码节点一致，必须声明名称和类型 */}
      <Section title="输出变量" hint="必须声明。填写代码 return 里的键名和类型，下游节点只能引用这里声明过的变量。">
        <VariableIOEditor
          value={node.data.output_variables || []}
          onChange={setField('output_variables')}
          direction="output"
          required
        />
      </Section>

      <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
    </>
  )
}

// 变量赋值节点表单：set / initialize / increment / decrement / append
function VariableAssignForm({ node, setField }) {
  const items = Array.isArray(node.data.assignments) ? node.data.assignments : []
  const updateItem = (idx, patch) => {
    setField('assignments')(items.map((it, i) => (i === idx ? { ...it, ...patch } : it)))
  }
  const addItem = () => {
    setField('assignments')([...items, { name: '', operation: 'set', value: '' }])
  }
  const removeItem = (idx) => {
    setField('assignments')(items.filter((_, i) => i !== idx))
  }
  const opOptions = [
    { value: 'set', label: 'set 赋值' },
    { value: 'initialize', label: 'initialize 初始化' },
    { value: 'increment', label: 'increment 自增' },
    { value: 'decrement', label: 'decrement 自减' },
    { value: 'multiply', label: 'multiply 相乘' },
    { value: 'divide', label: 'divide 相除' },
    { value: 'append', label: 'append 追加' },
    { value: 'extend', label: 'extend 扩展（追加整个数组）' },
    { value: 'remove_first', label: 'remove_first 移除第一个' },
    { value: 'remove_last', label: 'remove_last 移除最后一个' },
    { value: 'clear', label: 'clear 清除' },
  ]

  return (
    <>
      <Section
        title="变量赋值"
        hint="变量名 + 操作 + 值。点输入框选择变量，需要固定值时切到「固定值」。"
      >
        {items.length === 0 && (
          <p className="text-xs text-muted-foreground">暂无赋值项</p>
        )}
        {items.map((it, idx) => (
          <div
            key={idx}
            className="mb-2 flex flex-col gap-1.5 rounded-md border border-border bg-secondary/40 p-2"
          >
            <div className="flex gap-2">
              <div className="min-w-0 flex-1">
                <TextInput
                  label="变量名"
                  value={it.name || ''}
                  onChange={(val) => updateItem(idx, { name: val })}
                  placeholder="如 counter"
                />
              </div>
              <div className="w-40">
                <SelectInput
                  label="操作"
                  value={it.operation || 'set'}
                  onChange={(val) => updateItem(idx, { operation: val })}
                  options={opOptions}
                />
              </div>
            </div>
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <VariableBindField
                  value={it.value ?? ''}
                  onChange={(val) => updateItem(idx, { value: val })}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              </div>
              <button
                type="button"
                title="删除赋值"
                onClick={() => removeItem(idx)}
                className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        ))}
        <button type="button" onClick={addItem} className="btn-secondary btn-sm w-full">
          + 添加赋值
        </button>
      </Section>

      <Section title="操作说明">
        <ul className="list-disc space-y-1 pl-4 text-xs text-muted-foreground">
          <li>initialize = 设初值（已存在会覆盖并告警）</li>
          <li>set = 直接赋值</li>
          <li>increment = 数字自增（默认 +1）</li>
          <li>decrement = 数字自减（默认 -1）</li>
          <li>multiply = 数字相乘（value 填乘数）</li>
          <li>divide = 数字相除（value 填除数）</li>
          <li>append = 字符串拼接 或 数组追加单个元素（追加数组用 extend）</li>
          <li>extend = 数组扩展（value 必须是数组，元素逐个加进去）</li>
          <li>remove_first / remove_last = 移除数组第一个/最后一个元素</li>
          <li>clear = 清空（字符串→""、数组→[]、对象→{}、数字等其他→None）</li>
        </ul>
      </Section>
    </>
  )
}

// 知识库检索节点表单：选择知识库 + 查询语句 + top_k / 分数阈值
function KnowledgeRetrievalForm({ node, setField }) {
  const [kbList, setKbList] = useState([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    let alive = true
    setLoading(true)
    ;(async () => {
      try {
        const r = await knowledgeBases.list()
        const list = Array.isArray(r) ? r : r?.items || []
        if (alive) setKbList(list)
      } catch {
        if (alive) setKbList([])
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  return (
    <>
      <Section title="知识库" hint="不选则检索所有启用的知识库">
        {loading ? (
          <p className="text-xs text-muted-foreground">正在加载知识库…</p>
        ) : kbList.length === 0 ? (
          <p className="text-xs text-muted-foreground">暂无知识库，请先到知识库管理创建</p>
        ) : (
          <CheckboxGroup
            label="选择知识库（不选=全部启用库）"
            options={kbList.map((k) => ({ value: String(k.id), label: k.name }))}
            value={(node.data.kb_ids || []).map(String)}
            onChange={(vals) => setField('kb_ids')(vals.map(Number))}
          />
        )}
      </Section>

      <Section title="查询">
        <div>
          <label className={labelCls}>查询语句</label>
          <SlashVarInput
            value={node.data.query || ''}
            onChange={setField('query')}
            currentNodeId={node.id}
            insertStyle="dollar"
            placeholder="输入查询语句，或键入 / 引用变量"
            className={inputCls}
          />
        </div>
        <NumberInput
          label="返回条数 (top_k)"
          value={node.data.top_k ?? 5}
          onChange={setField('top_k')}
          min={1}
          max={50}
        />
        <NumberInput
          label="最低分数 (score_threshold)"
          value={node.data.score_threshold ?? 0}
          onChange={setField('score_threshold')}
          min={0}
          max={1}
          step={0.01}
          hint="0=不过滤"
        />
      </Section>

      <Section title="输出变量">
        <OutputVarList
          vars={[
            'results : array (命中分段数组)',
            'count : number (命中数量)',
            'context : string (拼接好的上下文文本)',
          ]}
        />
      </Section>
    </>
  )
}

// 根据节点类型渲染对应表单（所有输入框宽度 100% 填满面板）
// toolOptions：动态加载的 DB 工具列表 {value:name, label}，供 ai_agent 节点选择
// toolsList：完整工具对象列表（含 id），供 tool 节点查找 id 并推断 schema
// agentOptions：动态加载的智能体列表 {value:id, label}，供 ai_agent 节点选择
// workflowId：当前工作流 ID（webhook URL 用）

// 通用 Schema 渲染器：根据字段类型自动生成表单控件（第 1 项 Schema 化）
function renderSchemaFields(schema, node, setField) {
  if (!schema || !schema.fields || schema.fields.length === 0) {
    return <p className="text-sm text-muted-foreground">该节点暂无字段</p>
  }
  return (
    <>
      {schema.fields.map((f) => {
        // 顶部节点概要已处理名称/描述，跳过
        if (f.name === 'label' || f.name === 'description') return null
        // 空值防护：节点 data 可能为 null/undefined（如手工构造的节点），不能崩
        const data = node.data || {}
        const value = data[f.name]
        switch (f.type) {
          case 'number':
            return <NumberInput key={f.name} label={f.label} value={value} onChange={setField(f.name)} hint={f.hint} />
          case 'boolean':
            return <CheckRow key={f.name} label={f.label} checked={value} onChange={setField(f.name)} hint={f.hint} />
          case 'textarea':
            return <TextArea key={f.name} label={f.label} value={value} onChange={setField(f.name)} rows={4} hint={f.hint} />
          case 'select': {
            const options = Array.isArray(f.options) ? f.options : []
            const hasValue = value != null && value !== '' && !options.some((item) => String(item.value ?? item) === String(value))
            return (
              <SelectInput
                key={f.name}
                label={f.label}
                value={value}
                onChange={setField(f.name)}
                options={hasValue ? [{ value: String(value), label: String(value) }, ...options] : options}
                hint={f.hint}
              />
            )
          }
          case 'array':
          case 'object':
            return (
              <div key={f.name} className="rounded-md border border-border bg-muted px-3 py-2 text-[11px] text-muted-foreground">
                {f.label}：该字段为复杂结构，暂不支持可视化编辑
              </div>
            )
          default:
            return <TextInput key={f.name} label={f.label} value={value} onChange={setField(f.name)} hint={f.hint} />
        }
      })}
    </>
  )
}

function mappingToRows(value) {
  const entries = value && typeof value === 'object' && !Array.isArray(value)
    ? Object.entries(value)
    : []
  return entries.length > 0 ? entries : [['', '']]
}

function JsonExtractEditor({ value, onChange }) {
  const rows = Array.isArray(value) ? value : []
  const commit = (next) => onChange(next)
  return (
    <div>
      <label className={labelCls}>提取字段</label>
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center gap-1.5 px-1 text-[11px] text-muted-foreground">
          <div className="min-w-0 flex-1">路径</div>
          <div className="w-28 shrink-0">别名</div>
          <div className="w-7 shrink-0" />
        </div>
        {rows.map((row, idx) => (
          <div key={idx} className="flex items-center gap-1.5">
            <input
              className={`${inputBaseCls} min-w-0 flex-1`}
              placeholder="如 data.title"
              value={row?.path || ''}
              onChange={(e) => commit(rows.map((item, i) => (i === idx ? { ...item, path: e.target.value } : item)))}
            />
            <input
              className={`${inputBaseCls} w-28 shrink-0`}
              placeholder="别名"
              value={row?.alias || ''}
              onChange={(e) => commit(rows.map((item, i) => (i === idx ? { ...item, alias: e.target.value } : item)))}
            />
            <button
              type="button"
              title="删除"
              onClick={() => commit(rows.filter((_, i) => i !== idx))}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-destructive"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
      <button
        type="button"
        onClick={() => commit([...rows, { path: '', alias: '' }])}
        className="mt-1.5 w-full rounded-md border border-dashed border-border py-1 text-xs text-muted-foreground hover:border-primary hover:text-primary"
      >
        + 添加字段
      </button>
    </div>
  )
}

function SubWorkflowMappingEditor({ value, onChange, currentNodeId }) {
  const [rows, setRows] = useState(() => mappingToRows(value))
  const nodeRef = useRef(currentNodeId)
  useEffect(() => {
    if (nodeRef.current !== currentNodeId) {
      nodeRef.current = currentNodeId
      setRows(mappingToRows(value))
    }
  }, [currentNodeId, value])
  const commit = (nextRows) => {
    setRows(nextRows)
    const mapping = {}
    nextRows.forEach(([key, val]) => {
      const name = String(key || '').trim()
      if (name) mapping[name] = val
    })
    onChange(mapping)
  }
  return (
    <div>
      <label className={labelCls}>输入映射</label>
      <div className="flex flex-col gap-1.5">
        {rows.map(([key, val], idx) => (
          <div key={idx} className="flex items-start gap-1.5">
            <input
              className={`${inputBaseCls} w-[96px] shrink-0`}
              placeholder="参数名"
              value={key}
              onChange={(e) => {
                const next = rows.map((row, i) => (i === idx ? [e.target.value, row[1]] : row))
                commit(next)
              }}
            />
            <div className="min-w-0 flex-1">
              <VariableBindField
                value={val}
                onChange={(nextVal) => {
                  const next = rows.map((row, i) => (i === idx ? [row[0], nextVal] : row))
                  commit(next)
                }}
                currentNodeId={currentNodeId}
                insertStyle="dollar"
                placeholder="选择变量，或切到固定值"
              />
            </div>
            <button
              type="button"
              title="删除"
              onClick={() => commit(rows.filter((_, i) => i !== idx))}
              className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-destructive"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
      <button
        type="button"
        onClick={() => commit([...rows, ['', '']])}
        className="mt-1.5 w-full rounded-md border border-dashed border-border py-1 text-xs text-muted-foreground hover:border-primary hover:text-primary"
      >
        + 添加映射
      </button>
    </div>
  )
}

// 审批人选择器：可添加多行，从平台用户里选（对齐 Dify）
function ApproverPicker({ label = '审批人', value = [], onChange }) {
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await usersApi.options()
        if (alive) setUsers(Array.isArray(r) ? r : r?.items || [])
      } catch {
        /* ignore */
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])
  const list = Array.isArray(value) ? value : []
  const update = (idx, v) => onChange(list.map((x, i) => (i === idx ? v : x)))
  const remove = (idx) => onChange(list.filter((_, i) => i !== idx))
  const add = () => onChange([...list, ''])
  // 老数据兼容提示：早期版本审批人按中文姓名保存，现按用户名校验，
  // 姓名不在用户名列表里的提示用户重选（不自动改值）
  const unmatched = list.filter(
    (u) => u && !users.some((usr) => usr.username === u || usr.display_name === u)
  )

  return (
    <div>
      <label className="mb-1 block text-xs font-medium text-muted-foreground">{label}</label>
      <div className="flex flex-col gap-1.5">
        {list.map((u, idx) => (
          <div key={idx} className="flex items-center gap-1.5">
            <select
              className={`${inputBaseCls} min-w-0 flex-1`}
              value={u || ''}
              onChange={(e) => update(idx, e.target.value)}
            >
              <option value="">{loading ? '加载中…' : '请选择审批人…'}</option>
              {u && !users.some((usr) => usr.username === u) && (
                <option value={u}>{u}</option>
              )}
              {users.map((usr) => (
                <option key={usr.id} value={usr.username}>
                  {usr.display_name ? `${usr.display_name}（${usr.username}）` : usr.username}
                  {usr.is_active === false ? ' · 已停用' : ''}
                </option>
              ))}
            </select>
            <button
              type="button"
              title="删除"
              onClick={() => remove(idx)}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
        <button type="button" onClick={add} className="btn-secondary btn-sm w-full">
          + 添加审批人
        </button>
      </div>
      {unmatched.length > 0 && (
        <p className="mt-1 rounded-md border border-warning/40 bg-warning/10 px-2 py-1.5 text-[11px] text-warning">
          检测到旧版按姓名保存的审批人（{unmatched.join('、')}）：现在按用户名校验，请重新选择后保存，否则这些人的审批会被拒绝。
        </p>
      )}
      <p className="mt-1 text-[11px] text-muted-foreground">只允许名单里的人在工作台点同意/拒绝（管理员除外）</p>
    </div>
  )
}

// 单个用户下拉（用于 超时升级转交给）
function UserSelect({ label, value, onChange, placeholder = '请选择…' }) {
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await usersApi.options()
        if (alive) {
          setUsers(Array.isArray(r) ? r : r?.items || [])
          setLoadErr('')
        }
      } catch (e) {
        if (alive) setLoadErr(e?.message || '人员列表加载失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])
  return (
    <div>
      {label && <label className="mb-1 block text-xs font-medium text-muted-foreground">{label}</label>}
      <select className={`${inputBaseCls} w-full`} value={value || ''} onChange={(e) => onChange(e.target.value)}>
        <option value="">{loading ? '加载中…' : placeholder}</option>
        {value && !users.some((usr) => usr.username === value) && (
          <option value={value}>{value}</option>
        )}
        {users.map((usr) => (
          <option key={usr.id} value={usr.username}>
            {usr.display_name ? `${usr.display_name}（${usr.username}）` : usr.username}
            {usr.is_active === false ? ' · 已停用' : ''}
          </option>
        ))}
      </select>
      {loadErr && <p className="mt-1 text-[11px] text-destructive">{loadErr}</p>}
    </div>
  )
}

const TIMEZONE_OPTIONS = [
  { value: 'Asia/Shanghai', label: '(UTC+08:00) 北京、上海、香港' },
  { value: 'Asia/Tokyo', label: '(UTC+09:00) 东京、首尔' },
  { value: 'Asia/Singapore', label: '(UTC+08:00) 新加坡' },
  { value: 'Europe/London', label: '(UTC+00:00) 伦敦' },
  { value: 'America/New_York', label: '(UTC-05:00) 纽约' },
  { value: 'UTC', label: '(UTC+00:00) UTC' },
]

function choiceOptions(field) {
  const raw = field?.enum || field?.options
  if (!Array.isArray(raw) || raw.length === 0) return null
  const options = raw.map((item) => {
    if (item && typeof item === 'object') {
      const value = item.value ?? item.name ?? ''
      return { value: String(value), label: String(item.label ?? value) }
    }
    return { value: String(item), label: String(item) }
  }).filter((item) => item.value !== '')
  return options.length ? options : null
}

// parameters_schema 双格式兼容：
// - 数组形态：[{ name, type, description, required, ... }] → 原样返回
// - JSON Schema 形态：{ type:'object', properties:{ 名字: { type, description, ... } }, required:[...] }
//   → 转成数组 [{ name, type, description, required }]
// - 其它（null/字符串等）→ []
function normalizeParamSchema(raw) {
  if (Array.isArray(raw)) return raw
  if (raw && typeof raw === 'object' && raw.properties && typeof raw.properties === 'object') {
    const requiredList = Array.isArray(raw.required) ? raw.required.map(String) : []
    return Object.entries(raw.properties).map(([name, def]) => {
      const d = def && typeof def === 'object' ? def : {}
      return {
        name,
        type: d.type || 'string',
        description: d.description || '',
        required: requiredList.includes(name),
      }
    })
  }
  return []
}

function mergeDeclaredChoices(inputs, declared) {
  const byName = new Map(
    (Array.isArray(declared) ? declared : [])
      .filter((item) => item && item.name)
      .map((item) => [item.name, item]),
  )
  return (inputs || []).map((input) => {
    const extra = byName.get(input.name)
    if (!extra) return input
    return {
      ...input,
      description: input.description || extra.description || '',
      enum: input.enum || extra.enum,
      options: input.options || extra.options,
    }
  })
}

function WorkflowSelect({ label, value, onChange, excludeId }) {
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await workflowsApi.list()
        if (alive) setItems(Array.isArray(r) ? r : r?.items || [])
      } catch (e) {
        if (alive) setLoadErr(e?.message || '工作流列表加载失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])
  const choices = items.filter((item) => String(item.id) !== String(excludeId || ''))
  const missing = value && !choices.some((item) => String(item.id) === String(value))
  return (
    <div>
      <SelectInput
        label={label}
        value={value ? String(value) : ''}
        onChange={onChange}
        options={[
          { value: '', label: loading ? '加载中…' : '请选择工作流…' },
          ...(missing ? [{ value: String(value), label: `工作流 #${value}` }] : []),
          ...choices.map((item) => ({
            value: String(item.id),
            label: `${item.name || '未命名'} (#${item.id})`,
          })),
        ]}
      />
      {loadErr && <p className="mt-1 text-[11px] text-destructive">{loadErr}</p>}
    </div>
  )
}

function DeviceIdSelect({ label, value, onChange }) {
  const [devices, setDevices] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const data = await devicesApi.list()
        if (alive) setDevices(Array.isArray(data) ? data : [])
      } catch (e) {
        if (alive) setLoadErr(e?.message || '设备列表加载失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])
  const enabled = devices.filter((device) => device.enabled !== false)
  const missing = value && !enabled.some((device) => String(device.id) === String(value))
  return (
    <div>
      <SelectInput
        label={label}
        value={value ? String(value) : ''}
        onChange={(next) => onChange(next ? Number(next) : null)}
        options={[
          { value: '', label: loading ? '加载中…' : '请选择设备…' },
          ...(missing ? [{ value: String(value), label: `设备 #${value}` }] : []),
          ...enabled.map((device) => ({
            value: String(device.id),
            label: `${device.name || '未命名'} (${device.type || '设备'}${device.vendor ? ` · ${device.vendor}` : ''})`,
          })),
        ]}
      />
      {loadErr && <p className="mt-1 text-[11px] text-destructive">{loadErr}</p>}
      {!loading && !loadErr && enabled.length === 0 && (
        <p className="mt-1 text-[11px] text-muted-foreground">暂无设备，请先到「设备对接」添加。</p>
      )}
    </div>
  )
}

// 多级审批编辑器：每级可选多个审批人（数组），级别顺序即审批顺序
function ApprovalLevelsEditor({ value = [], onChange }) {
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await usersApi.options()
        if (alive) setUsers(Array.isArray(r) ? r : r?.items || [])
      } catch {
        /* ignore */
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])
  const levels = Array.isArray(value) ? value : []
  const setLevel = (li, next) => onChange(levels.map((lv, i) => (i === li ? next : lv)))
  const addLevel = () => onChange([...levels, ['']])
  const removeLevel = (li) => onChange(levels.filter((_, i) => i !== li))

  const UserRow = ({ u, li, idx }) => (
    <div className="flex items-center gap-1.5">
      <select
        className={`${inputBaseCls} min-w-0 flex-1`}
        value={u || ''}
        onChange={(e) => setLevel(li, levels[li].map((x, i) => (i === idx ? e.target.value : x)))}
      >
        <option value="">{loading ? '加载中…' : '请选择审批人…'}</option>
        {u && !users.some((usr) => usr.username === u) && (
          <option value={u}>{u}</option>
        )}
        {users.map((usr) => (
          <option key={usr.id} value={usr.username}>
            {usr.display_name ? `${usr.display_name}（${usr.username}）` : usr.username}
            {usr.is_active === false ? ' · 已停用' : ''}
          </option>
        ))}
      </select>
      <button
        type="button"
        title="删除审批人"
        onClick={() => setLevel(li, levels[li].filter((_, i) => i !== idx))}
        className="flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
      >
        <Trash2 className="h-3.5 w-3.5" />
      </button>
    </div>
  )

  return (
    <div>
      <label className="mb-1 block text-xs font-medium text-muted-foreground">多级审批（按顺序；不配=单级）</label>
      <div className="flex flex-col gap-2">
        {levels.map((lv, li) => (
          <div key={li} className="rounded-md border border-border bg-secondary/30 p-2">
            <div className="mb-1 flex items-center justify-between">
              <span className="text-[11px] font-medium text-muted-foreground">第 {li + 1} 级</span>
              <button
                type="button"
                title="删除这一级"
                onClick={() => removeLevel(li)}
                className="rounded px-1 text-[11px] text-muted-foreground hover:text-destructive"
              >
                删除本级
              </button>
            </div>
            <div className="flex flex-col gap-1.5">
              {(Array.isArray(lv) ? lv : []).map((u, idx) => (
                <UserRow key={idx} u={u} li={li} idx={idx} />
              ))}
              <button
                type="button"
                onClick={() => setLevel(li, [...(Array.isArray(lv) ? lv : []), ''])}
                className="btn-secondary btn-sm w-full"
              >
                + 添加审批人
              </button>
            </div>
          </div>
        ))}
        <button type="button" onClick={addLevel} className="btn-secondary btn-sm w-full">
          + 添加一级
        </button>
      </div>
      <p className="mt-1 text-[11px] text-muted-foreground">点同意时只认当前那一级的名单（管理员除外）；审批通过后才进入下一级</p>
    </div>
  )
}

// 定时触发器表单：Cron + 时区 + 「接下来 5 次执行时间」实时预览
function ScheduleTriggerForm({ node, setField }) {
  const cron = node.data?.cron || ''
  const timezone = node.data?.timezone || 'Asia/Shanghai'
  const [runs, setRuns] = useState([])
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let alive = true
    setLoading(true)
    const t = setTimeout(async () => {
      try {
        const r = await workflowsApi.cronPreview(cron, timezone)
        if (!alive) return
        if (r && r.valid) {
          setRuns(r.next_runs || [])
          setErr('')
        } else {
          setRuns([])
          setErr((r && r.error) || 'Cron 表达式无效')
        }
      } catch (e) {
        if (alive) {
          setRuns([])
          setErr('计算失败：' + (e?.message || e))
        }
      } finally {
        if (alive) setLoading(false)
      }
    }, 300)
    return () => {
      alive = false
      clearTimeout(t)
    }
  }, [cron, timezone])
  return (
    <>
      <Section title="定时触发">
        <TextInput
          label="Cron 表达式"
          value={cron}
          onChange={setField('cron')}
          placeholder="0 * * * *"
          hint="5 段：分 时 日 月 周，例：0 */2 * * * 每 2 小时整点"
        />
        <SelectInput
          label="时区"
          value={timezone}
          onChange={setField('timezone')}
          options={[
            ...(TIMEZONE_OPTIONS.some((item) => item.value === timezone)
              ? []
              : [{ value: timezone, label: timezone || '自定义时区' }]),
            ...TIMEZONE_OPTIONS,
          ]}
        />
      </Section>
      <Section title="接下来 5 次执行时间" hint="根据 Cron 表达式实时计算">
        <div className="rounded-lg border border-border bg-muted/50 px-3 py-2">
          {loading ? (
            <div className="text-xs text-muted-foreground">计算中…</div>
          ) : err ? (
            <div className="text-xs text-destructive">{err}</div>
          ) : runs.length === 0 ? (
            <div className="text-xs text-muted-foreground">暂无</div>
          ) : (
            runs.map((r, i) => (
              <div key={i} className="flex items-center gap-3 py-0.5 font-mono text-xs">
                <span className="text-muted-foreground">{String(i + 1).padStart(2, '0')}</span>
                <span>{r}</span>
              </div>
            ))
          )}
        </div>
      </Section>
    </>
  )
}

// HTTP 键值表格（Dify：键|值手填，键入 '/' 快速插入变量）
function HttpKVGrid({ value = [], onChange, currentNodeId }) {
  const rows = Array.isArray(value) ? value : []
  const displayRows = rows.length > 0 ? rows : [{ key: '', value: '' }]
  const usingPlaceholder = rows.length === 0
  const updateRow = (idx, patch) => {
    const base = usingPlaceholder ? [{ key: '', value: '' }] : rows
    onChange(base.map((r, i) => (i === idx ? { ...r, ...patch } : r)))
  }
  const addRow = () => onChange([...(usingPlaceholder ? [] : rows), { key: '', value: '' }])
  const removeRow = (idx) => onChange(rows.filter((_, i) => i !== idx))
  const cellCls = 'h-9 w-full min-w-0 bg-transparent px-2 text-xs text-foreground outline-none placeholder:text-muted-foreground/55'
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <div className="grid grid-cols-[1fr_1fr_28px] border-b border-border bg-muted/40 text-[11px] text-muted-foreground">
        <div className="px-2 py-1.5">键</div>
        <div className="border-l border-border px-2 py-1.5">值</div>
        <div />
      </div>
      {displayRows.map((row, i) => (
        <div key={i} className="grid grid-cols-[1fr_1fr_28px] border-b border-border">
          <SlashVarInput
            value={row?.key ?? ''}
            onChange={(key) => updateRow(i, { key })}
            currentNodeId={currentNodeId}
            className={cellCls}
          />
          <div className="min-w-0 border-l border-border">
            <SlashVarInput
              value={row?.value ?? ''}
              onChange={(next) => updateRow(i, { value: next })}
              currentNodeId={currentNodeId}
              className={cellCls}
            />
          </div>
          {usingPlaceholder ? (
            <div />
          ) : (
            <button
              type="button"
              onClick={() => removeRow(i)}
              title="删除"
              className="flex items-center justify-center text-muted-foreground transition hover:text-destructive"
            >
              <Trash2 className="h-3 w-3" />
            </button>
          )}
        </div>
      ))}
      <button
        type="button"
        onClick={addRow}
        className="flex w-full items-center justify-center gap-1 bg-muted/20 py-1.5 text-[11px] text-muted-foreground transition hover:bg-muted hover:text-foreground"
      >
        ＋ 添加
      </button>
    </div>
  )
}

// 结束节点「输出变量」编辑器（Dify 风格：变量名 + 选择变量 + 删除，＋ 添加变量）
function EndOutputsEditor({ value = [], onChange, currentNodeId }) {
  const rows = Array.isArray(value) ? value : []
  const update = (idx, patch) => onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)))
  const add = () => onChange([...rows, { name: '', value: '' }])
  const remove = (idx) => onChange(rows.filter((_, i) => i !== idx))
  return (
    <div className="flex flex-col gap-1.5">
      {rows.map((r, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <input
            className={`${inputBaseCls} w-[96px] shrink-0`}
            placeholder="变量名"
            value={r?.name ?? ''}
            onChange={(e) => update(i, { name: e.target.value })}
          />
          <VariablePicker
            currentNodeId={currentNodeId}
            align="left"
            field={{ value: r?.value ?? '', placeholder: '选择要输出的变量' }}
            onPick={(insert) =>
              update(i, {
                value: String(insert || '')
                  .replace(/^\{\{\s*|\s*\}\}$/g, '')
                  .replace(/^\$\{\s*|\s*\}$/g, ''),
              })
            }
          />
          <button
            type="button"
            onClick={() => remove(i)}
            title="删除"
            className="flex h-8 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:text-destructive"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
      <button
        type="button"
        onClick={add}
        className="flex w-full items-center justify-center gap-1 rounded-lg border border-dashed border-border py-1.5 text-[11px] text-muted-foreground transition hover:border-primary hover:text-foreground"
      >
        ＋ 添加变量
      </button>
    </div>
  )
}

function renderForm(node, update, toolOptions, toolsList, llmOptions, agentOptions, workflowId) {
  // setField：更新节点 data 上的某个字段
  const setField = (field) => (value) => update(node.id, { [field]: value })
  // setAuth：更新 http_request 的 auth 子对象
  const setAuth = (field) => (value) =>
    update(node.id, { auth: { ...node.data.auth, [field]: value } })

  switch (node.type) {
    // ============ Webhook 触发器（增强：URL 复制 / 签名验证 / 示例 Payload / 测试 Webhook / 失败重试）============
    case 'webhook_trigger': {
      return <WebhookTriggerForm node={node} update={update} workflowId={workflowId} />
    }

    // ============ HTTP 请求 ============
    case 'http_request': {
      const authType = node.data.auth_type || 'none'
      const bodyType = node.data.body_type || 'none'
      const bodyRadios = [
        { value: 'none', label: 'none' },
        { value: 'form', label: 'form-data' },
        { value: 'urlencoded', label: 'x-www-form-urlencoded' },
        { value: 'json', label: 'JSON' },
        { value: 'raw', label: 'raw' },
      ]
      return (
        <>
          <Section title="API" hint="请求方法、地址与认证">
            <div className="flex items-center gap-1.5">
              <select
                className={`${inputBaseCls} w-[92px] shrink-0`}
                value={node.data.method || 'GET'}
                onChange={(e) => setField('method')(e.target.value)}
              >
                {['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD'].map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
              <div className="min-w-0 flex-1">
                <input
                  className={`${inputBaseCls} w-full`}
                  value={node.data.url || ''}
                  onChange={(e) => setField('url')(e.target.value)}
                  placeholder="https://api.example.com/endpoint"
                />
              </div>
            </div>

            <div className="mt-2.5 flex items-center gap-1.5">
              <span className="shrink-0 text-[11px] text-muted-foreground">认证</span>
              <select
                className={`${inputBaseCls} min-w-0 flex-1`}
                value={authType}
                onChange={(e) => setField('auth_type')(e.target.value)}
              >
                <option value="none">无</option>
                <option value="basic">Basic Auth</option>
                <option value="api_key">API Key (Header)</option>
                <option value="bearer">Bearer Token</option>
              </select>
            </div>
            {authType === 'basic' && (
              <div className="mt-2 grid grid-cols-2 gap-2">
                <VariableBindField
                  label="用户名"
                  value={node.data.auth?.username}
                  onChange={setAuth('username')}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
                <VariableBindField
                  label="密码"
                  value={node.data.auth?.password}
                  onChange={setAuth('password')}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              </div>
            )}
            {authType === 'api_key' && (
              <div className="mt-2 grid grid-cols-2 gap-2">
                <TextInput label="Header 名" value={node.data.auth?.key_name} onChange={setAuth('key_name')} placeholder="X-API-Key" />
                <VariableBindField
                  label="Key 值"
                  value={node.data.auth?.key_value}
                  onChange={setAuth('key_value')}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              </div>
            )}
            {authType === 'bearer' && (
              <div className="mt-2">
                <VariableBindField
                  label="Token"
                  value={node.data.auth?.token}
                  onChange={setAuth('token')}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              </div>
            )}
          </Section>

          <Section title="Headers">
            <HttpKVGrid value={node.data.headers} onChange={setField('headers')} currentNodeId={node.id} />
          </Section>

          <Section title="Params">
            <HttpKVGrid value={node.data.query_params} onChange={setField('query_params')} currentNodeId={node.id} />
          </Section>

          <Section title="Body">
            <div className="grid grid-cols-3 gap-x-2 gap-y-1.5">
              {bodyRadios.map((o) => (
                <label key={o.value} className="flex cursor-pointer items-center gap-1.5 text-xs text-foreground">
                  <input
                    type="radio"
                    name={`http-body-type-${node.id}`}
                    className="h-3.5 w-3.5 accent-primary"
                    checked={bodyType === o.value}
                    onChange={() => setField('body_type')(o.value)}
                  />
                  <span className="truncate">{o.label}</span>
                </label>
              ))}
            </div>
            {(bodyType === 'json' || bodyType === 'raw') && (
              <div className="mt-2">
                <VariableBindField
                  value={node.data.body_content || ''}
                  onChange={setField('body_content')}
                  rows={6}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              </div>
            )}
            {(bodyType === 'form' || bodyType === 'urlencoded') && (
              <div className="mt-2">
                <HttpKVGrid value={node.data.body_form} onChange={setField('body_form')} currentNodeId={node.id} />
              </div>
            )}
          </Section>

          <Section title="高级选项">
            <SwitchRow
              label="验证 SSL 证书"
              checked={node.data.ssl_verify !== false}
              onChange={setField('ssl_verify')}
              hint="关闭后不校验 TLS 证书（仅内网/测试环境用）"
            />
            <CollapsibleSection title="超时设置" defaultOpen={false}>
              <NumberInput label="总超时(秒)" value={node.data.timeout ?? 30} onChange={setField('timeout')} min={1} max={600} />
              <div className="grid grid-cols-3 gap-2">
                <NumberInput label="连接超时(秒)" value={node.data.timeout_connect ?? 0} onChange={setField('timeout_connect')} min={0} />
                <NumberInput label="读取超时(秒)" value={node.data.timeout_read ?? 0} onChange={setField('timeout_read')} min={0} />
                <NumberInput label="写入超时(秒)" value={node.data.timeout_write ?? 0} onChange={setField('timeout_write')} min={0} />
              </div>
              <p className="text-[11px] text-muted-foreground">连接/读取/写入填 0 表示沿用总超时</p>
            </CollapsibleSection>
          </Section>

          <Section title="输出变量">
            <OutputVarList vars={[
              'status : number（HTTP 状态码）',
              'headers : object（响应头）',
              'body : any（响应体）',
            ]} />
          </Section>

          {/* 错误处理折叠面板：重试 / 失败策略（超时改由上方「超时设置」统一配置） */}
          <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} showTimeout={false} />
        </>
      )
    }

    // ============ AI 智能体（选择已创建的智能体，复用其完整配置） ============
    case 'ai_agent': {
      const selectedAgentOpt = (agentOptions || []).find(
        (o) => o.value === String(node.data.agent_id ?? '')
      )
      return (
        <>
          <Section
            title="选择智能体"
            hint="从「智能体管理」中已创建的智能体里选择一个。节点的模型、系统提示词、工具、知识库、技能等配置全部复用该智能体，无需在此重复配置。"
          >
            <SelectInput
              label="智能体"
              value={node.data.agent_id ? String(node.data.agent_id) : ''}
              onChange={(v) => setField('agent_id')(v ? Number(v) : null)}
              options={[{ value: '', label: '— 请选择智能体 —' }, ...(agentOptions || [])]}
            />
            {selectedAgentOpt && (
              <div className="rounded-md border border-border bg-card px-3 py-2 text-xs text-muted-foreground">
                已选：{selectedAgentOpt.label}
                <div className="mt-1 text-[11px] text-muted-foreground">
                  该智能体的模型 / 提示词 / 工具 / 知识库配置将被原样复用。
                </div>
              </div>
            )}
            {!node.data.agent_id && (
              <div className="flex items-start gap-1.5 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>未选择智能体。留空将使用系统配置 WORKFLOW_SOC_AGENT_ID 指定的智能体；未配置时返回 need_human_approval 决策。</span>
              </div>
            )}
          </Section>

          <CollapsibleSection title="高级覆盖（可选）" defaultOpen={false} hint="不填则完全复用所选智能体的配置">
            <div>
              <label className={labelCls}>System Prompt 覆盖</label>
              <SlashVarInput
                value={node.data.system_prompt ?? ''}
                onChange={setField('system_prompt')}
                currentNodeId={node.id}
                insertStyle="dollar"
                className={textareaCls}
                rows={3}
              />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <NumberInput label="温度 Temperature" value={node.data.temperature} onChange={setField('temperature')} min={0} max={2} step={0.1} />
              <NumberInput label="Max Tokens" value={node.data.max_tokens} onChange={setField('max_tokens')} min={1} />
              <NumberInput label="最大迭代次数" value={node.data.max_iterations} onChange={setField('max_iterations')} min={1} />
              <TextInput label="模型名（覆盖）" value={node.data.model} onChange={setField('model')} placeholder="留空则用智能体配置" />
            </div>
          </CollapsibleSection>

          <Section
            title="输入 Prompt"
            hint="作为所选智能体的用户输入。支持用 ${node_id.field} 引用上游节点输出，也可在文本框里键入 / 选择变量。留空则用上游节点的原始输入。"
          >
            <div>
              <label className={labelCls}>User Prompt</label>
              <SlashVarInput
                value={node.data.user_prompt}
                onChange={setField('user_prompt')}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="例如：请分析以下告警数据并给出处置建议：${webhook_xxx.payload}"
                className={textareaCls}
                rows={5}
              />
              <p className={hintCls}>{'支持 ${node_id.field} 引用上游节点输出；留空则透传上游输入。'}</p>
            </div>
          </Section>

          <Section title="输出变量" hint="智能体执行后输出以下变量，可供下游节点通过 ${本节点ID.变量名} 引用。">
            <OutputVarList vars={[
              'response : string（智能体的最终回复文本）',
              'decision : string（SOC 决策模式输出的决策结果，如 block_ip/ignore）',
              'messages : array（推理过程消息列表）',
            ]} />
          </Section>

          {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
          <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
        </>
      )
    }

    // ============ LLM（纯文本生成，对标 Dify） ============
    // ============ 知识库检索 ============
    case 'knowledge_retrieval': {
      return <KnowledgeRetrievalForm node={node} setField={setField} />
    }

    case 'llm': {
      return (
        <>
          <Section title="模型设置" hint="从「模型设置」页面配置的 LLM 中选择，或手动指定模型名覆盖。">
            <SelectInput
              label="LLM 配置"
              value={node.data.model_config_id ? String(node.data.model_config_id) : ''}
              onChange={(v) => setField('model_config_id')(v ? Number(v) : null)}
              options={[{ value: '', label: '使用默认配置' }, ...(llmOptions || [])]}
            />
            <TextInput
              label="模型名（覆盖，可选）"
              value={node.data.model}
              onChange={setField('model')}
              placeholder="留空则用 LLM 配置中的模型名"
            />
            <CollapsibleSection title="高级设置" defaultOpen={false}>
              <div className="grid grid-cols-2 gap-2">
                <NumberInput label="温度 Temperature" value={node.data.temperature} onChange={setField('temperature')} min={0} max={2} step={0.1} hint="0=确定，2=发散" />
                <NumberInput label="Max Tokens" value={node.data.max_tokens} onChange={setField('max_tokens')} min={1} max={8192} />
              </div>
            </CollapsibleSection>
          </Section>

          <Section title="提示词 Prompt" hint="支持用 ${node_id.field} 引用上游节点输出，也可在文本框里键入 / 选择变量。">
            <div>
              <label className={labelCls}>提示词模板</label>
              <SlashVarInput
                value={node.data.user_prompt}
                onChange={setField('user_prompt')}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="输入需要处理的文本：${node_xxx.output}"
                className={textareaCls}
                rows={6}
              />
              <p className={hintCls}>{'支持用 ${node_id.field} 引用上游节点输出'}</p>
            </div>
            <CollapsibleSection title="System Prompt" defaultOpen={false}>
              <div>
                <label className={labelCls}>系统提示词</label>
                <SlashVarInput
                  value={node.data.system_prompt}
                  onChange={setField('system_prompt')}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  className={textareaCls}
                  rows={4}
                />
              </div>
            </CollapsibleSection>
          </Section>

          <Section title="图片输入（多模态）" hint="开启后 user 消息按多模态数组发送（仅 OpenAI 兼容分支生效）。注意：所选模型必须支持视觉输入，否则调用会直接报错（节点判失败）。">
            <CheckRow
              label="启用图片输入（多模态）"
              checked={!!node.data.enable_vision}
              onChange={setField('enable_vision')}
              hint="仅多模态模型可用；普通文本模型开启后执行会失败"
            />
            {node.data.enable_vision && (
              <>
                {(Array.isArray(node.data.image_urls) ? node.data.image_urls : []).map((u, idx) => (
                  <div key={idx} className="flex items-start gap-1.5">
                    <div className="min-w-0 flex-1">
                      <VariableBindField
                        value={u || ''}
                        onChange={(v) =>
                          setField('image_urls')(
                            (Array.isArray(node.data.image_urls) ? node.data.image_urls : []).map(
                              (x, i) => (i === idx ? v : x)
                            )
                          )
                        }
                        currentNodeId={node.id}
                        insertStyle="dollar"
                        placeholder="选择变量，或切到固定值"
                      />
                    </div>
                    <button
                      type="button"
                      onClick={() =>
                        setField('image_urls')(
                          (node.data.image_urls || []).filter((_, i) => i !== idx)
                        )
                      }
                      className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
                      title="删除图片"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  onClick={() =>
                    setField('image_urls')([
                      ...(Array.isArray(node.data.image_urls) ? node.data.image_urls : []),
                      '',
                    ])
                  }
                  className="btn-secondary btn-sm w-full"
                >
                  + 添加图片
                </button>
              </>
            )}
          </Section>

          <Section title="输出变量">
            <OutputVarList vars={[
              'text : string（大模型生成的文本内容）',
            ]} />
          </Section>

          {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
          <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
        </>
      )
    }

    // ============ 定时触发（Cron + 接下来 5 次执行时间预览）============
    case 'schedule_trigger': {
      return <ScheduleTriggerForm node={node} setField={setField} />
    }

    // ============ 条件分支（可视化增强：规则积木 + AND/OR + 变量选择器 + 表达式预览）============
    case 'condition_branch': {
      return <ConditionBranchForm node={node} update={update} />
    }

    // ============ 下发封禁指令 ============
    case 'block_ip': {
      return (
        <>
          <Section title="处置动作">
            <SelectInput
              label="动作类型"
              value={node.data.action}
              onChange={setField('action')}
              options={[
                { value: 'block', label: '封禁 (block)' },
                { value: 'unblock', label: '解封 (unblock)' },
              ]}
            />
            <div>
              <label className={labelCls}>目标 IP</label>
              <SlashVarInput
                value={node.data.target_ip}
                onChange={setField('target_ip')}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="输入目标 IP，如 10.0.0.1，或键入 / 引用变量"
                className={inputCls}
              />
            </div>
          </Section>

          <Section title="封禁参数">
            <div className="grid grid-cols-[1fr_110px] gap-2">
              <NumberInput label="封禁时长" value={node.data.value} onChange={setField('value')} min={1} />
              <SelectInput
                label="单位"
                value={node.data.unit}
                onChange={setField('unit')}
                options={[
                  { value: 'm', label: '分钟' },
                  { value: 'h', label: '小时' },
                  { value: 'd', label: '天' },
                ]}
              />
            </div>
            <div>
              <label className={labelCls}>封禁原因</label>
              <SlashVarInput
                value={node.data.reason}
                onChange={setField('reason')}
                currentNodeId={node.id}
                insertStyle="dollar"
                className={textareaCls}
                rows={3}
              />
            </div>
          </Section>

          <Section title="设备与策略">
            <DeviceIdSelect
              label="目标设备"
              value={node.data.device_id}
              onChange={(id) => update(node.id, { device_id: id })}
            />
          </Section>

          {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
          <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
        </>
      )
    }

    // ============ 发送通知 ============
    case 'send_notification': {
      const channel = node.data.channel
      return (
        <>
          <Section title="通知渠道">
            <SelectInput
              label="渠道"
              value={channel}
              onChange={setField('channel')}
              options={[
                { value: 'email', label: '邮件 (Email)' },
                { value: 'webhook', label: 'Webhook' },
                { value: 'im', label: '即时通讯 (IM)' },
                { value: 'sms', label: '短信 (SMS)' },
              ]}
            />
            <SelectInput
              label="严重级别"
              value={node.data.severity}
              onChange={setField('severity')}
              options={[
                { value: 'info', label: 'Info 提示' },
                { value: 'warning', label: 'Warning 警告' },
                { value: 'error', label: 'Error 错误' },
                { value: 'critical', label: 'Critical 严重' },
              ]}
            />
          </Section>

          {channel === 'email' && (
            <>
              <Section title="收件人">
                <TextInput
                  label="收件人（逗号分隔）"
                  required
                  value={node.data.recipients}
                  onChange={setField('recipients')}
                  placeholder="多个收件邮箱，逗号分隔"
                />
                <div className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                  多个邮箱用英文逗号分隔
                </div>
                <TextInput
                  label="抄送（可选）"
                  value={node.data.cc}
                  onChange={setField('cc')}
                  placeholder="多个抄送邮箱，逗号分隔"
                />
              </Section>

              <CollapsibleSection title="SMTP 发件账号（已配环境变量可不动）" defaultOpen={false}>
                <Section
                  title="SMTP 服务器"
                  hint="QQ 邮箱：smtp.qq.com / 465 / SSL / 密码填授权码；163 邮箱：smtp.163.com / 465 / SSL；Gmail：smtp.gmail.com / 587 / STARTTLS。"
                >
                  <div className="grid grid-cols-[1fr_90px] gap-2">
                    <TextInput
                      label="SMTP 服务器"
                      value={node.data.smtp_host}
                      onChange={setField('smtp_host')}
                      placeholder="smtp.qq.com"
                    />
                    <NumberInput
                      label="端口"
                      value={node.data.smtp_port}
                      onChange={setField('smtp_port')}
                      min={1}
                      max={65535}
                    />
                  </div>
                  <SelectInput
                    label="加密方式"
                    value={node.data.use_ssl ? 'ssl' : 'starttls'}
                    onChange={(v) => setField('use_ssl')(v === 'ssl')}
                    options={[
                      { value: 'ssl', label: 'SSL（端口 465）' },
                      { value: 'starttls', label: 'STARTTLS（端口 587）' },
                    ]}
                  />
                </Section>

                <Section
                  title="发件人认证"
                  hint="QQ 邮箱的密码不是登录密码，而是「设置 → 账户 → SMTP 服务」生成的授权码。"
                >
                  <TextInput
                    label="发件邮箱"
                    value={node.data.smtp_username}
                    onChange={setField('smtp_username')}
                    placeholder="请输入发件邮箱地址"
                  />
                  <VariableBindField
                    label="密码 / 授权码"
                    value={node.data.smtp_password ?? ''}
                    onChange={setField('smtp_password')}
                    currentNodeId={node.id}
                    insertStyle="dollar"
                    placeholder="QQ 邮箱填授权码；推荐用 ${env.变量名} 引用环境变量，避免明文存库"
                    hint="支持 ${env.名称} 引用环境变量（需先在工作流「环境变量」里配置）"
                  />
                  <TextInput
                    label="发件人地址（可选）"
                    value={node.data.from_email}
                    onChange={setField('from_email')}
                    placeholder="留空则用发件邮箱"
                    hint="留空默认用发件邮箱"
                  />
                </Section>
              </CollapsibleSection>
            </>
          )}
          {channel === 'webhook' && (
            <Section title="Webhook 配置">
              <VariableBindField
                label="Webhook URL"
                value={node.data.webhook_url}
                onChange={setField('webhook_url')}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="选择变量，或切到固定值"
              />
            </Section>
          )}
          {(channel === 'im' || channel === 'sms') && (
            <Section title="接收目标">
              <VariableBindField
                label="接收人/群（逗号分隔）"
                value={node.data.recipients}
                onChange={setField('recipients')}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="选择变量，或切到固定值"
              />
              <div className="rounded-md border border-border bg-muted p-2 text-[11px] leading-relaxed text-muted-foreground">
                im/sms 尚未对接企业微信/钉钉/短信网关，运行会失败
              </div>
            </Section>
          )}

          <Section title="通知内容">
            <div>
              <label className={labelCls}>主题</label>
              <SlashVarInput
                value={node.data.subject}
                onChange={setField('subject')}
                currentNodeId={node.id}
                placeholder="键入 '/' 键快速插入变量"
                className={inputCls}
              />
            </div>
            <div>
              <label className={labelCls}>正文</label>
              <SlashVarInput
                value={node.data.body}
                onChange={setField('body')}
                currentNodeId={node.id}
                placeholder="键入 '/' 键快速插入变量"
                className={textareaCls}
                rows={6}
              />
            </div>
            <div>
              <label className={`${labelCls} flex items-center gap-1.5`}>
                附件（可选）
                <span className="font-normal text-muted-foreground">Files</span>
              </label>
              <FileAttachmentField
                value={node.data.attachments}
                onChange={setField('attachments')}
                currentNodeId={node.id}
              />
            </div>
          </Section>

          {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
          <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
        </>
      )
    }

    // ============ 工具调用 ============
    case 'tool': {
      return (
        <ToolNodeForm
          node={node}
          update={update}
          toolOptions={toolOptions}
          toolsList={toolsList}
        />
      )
    }

    // ============ 设备动作（SOAR 设备对接）============
    case 'device_action': {
      return <DeviceActionForm node={node} update={update} />
    }

    // ============ 人工介入 ============
    case 'human_review': {
      // 超时：数值 + 单位（分钟/小时/天），统一换算成 timeout_hours 供后端使用
      const unit = node.data.timeout_unit || 'hour'
      const factor = unit === 'day' ? 24 : unit === 'minute' ? 1 / 60 : 1
      const tv = node.data.timeout_value != null ? node.data.timeout_value : (node.data.timeout_hours ?? 24)
      const setTv = (v) =>
        update(node.id, { timeout_value: v, timeout_unit: unit, timeout_hours: Math.round(v * factor * 1000) / 1000 })
      const setUnit = (u) => {
        const f = u === 'day' ? 24 : u === 'minute' ? 1 / 60 : 1
        update(node.id, { timeout_unit: u, timeout_value: tv, timeout_hours: Math.round(tv * f * 1000) / 1000 })
      }
      return (
        <>
          <Section title="工单标题">
            <TextInput
              label="标题"
              value={node.data.title}
              onChange={setField('title')}
              placeholder="人工审批工单"
            />
          </Section>

          <Section
            title="审批说明"
            hint="展示给工作人员的指引，说明判断依据与可执行操作。"
          >
            <div>
              <label className={labelCls}>审批指引</label>
              <SlashVarInput
                value={node.data.instructions}
                onChange={setField('instructions')}
                currentNodeId={node.id}
                insertStyle="dollar"
                className={textareaCls}
                rows={6}
              />
            </div>
          </Section>

          <Section title="审批与超时" hint="审批人 / 超时自动处理 / 多级审批（任一级拒绝即终止）">
            <ApproverPicker label="审批人" value={node.data.approvers || []} onChange={setField('approvers')} />
            <div>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">超时设置</label>
              <div className="flex items-center gap-1.5">
                <input
                  type="number"
                  min={1}
                  className={`${inputBaseCls} w-24`}
                  value={tv}
                  onChange={(e) => setTv(Number(e.target.value))}
                />
                <div className="flex overflow-hidden rounded-lg border border-border">
                  {[
                    { v: 'minute', l: '分钟' },
                    { v: 'hour', l: '小时' },
                    { v: 'day', l: '天' },
                  ].map((o) => (
                    <button
                      key={o.v}
                      type="button"
                      onClick={() => setUnit(o.v)}
                      className={`px-2.5 py-1.5 text-xs transition ${
                        unit === o.v
                          ? 'bg-primary text-primary-foreground'
                          : 'text-muted-foreground hover:bg-accent hover:text-foreground'
                      }`}
                    >
                      {o.l}
                    </button>
                  ))}
                </div>
              </div>
            </div>
            <SelectInput
              label="超时处理"
              value={node.data.on_timeout || 'approve'}
              onChange={setField('on_timeout')}
              options={[
                { value: 'approve', label: 'approve — 自动通过/继续' },
                { value: 'reject', label: 'reject — 自动拒绝' },
                { value: 'continue', label: 'continue — 继续等待' },
                { value: 'escalate', label: 'escalate — 升级' },
              ]}
            />
            <UserSelect label="超时升级转交给（上级）" value={node.data.escalate_to} onChange={setField('escalate_to')} placeholder="不升级（留空）" />
            <ApprovalLevelsEditor value={node.data.approval_levels || []} onChange={setField('approval_levels')} />
          </Section>

          <Section title="行为说明">
            <div className="rounded-md border border-border bg-muted p-3 text-[11px] leading-relaxed text-muted-foreground">
              执行到此处暂停并生成待审批工单（状态 waiting_for_approval），审批后由恢复流程继续。测试运行（test-run）模式下不阻塞，仅返回 waiting_for_approval 标记。
            </div>
          </Section>

          <Section title="输出变量">
            <OutputVarList vars={[
              'status : string (waiting_for_approval)',
              'message : string',
              'title : string',
              'instructions : string',
              'execution_id : number（审批工单执行 ID）',
              'current_level : number（多级审批进度）',
              'total_levels : number（多级审批进度）',
            ]} />
          </Section>
        </>
      )
    }

    // ============ 代码执行（增强：语言单选 / 行号 / 语法高亮 / 输出变量列表）============
    case 'code_execute': {
      return <CodeExecuteForm node={node} update={update} />
    }

    // ============ 变量赋值 ============
    case 'variable_assign': {
      return <VariableAssignForm node={node} setField={setField} />
    }

    // ============ 循环 ============
    case 'loop': {
      const loopMode = node.data.loop_mode
      return (
        <>
          <Section title="循环设置">
            <SelectInput
              label="循环模式"
              value={loopMode}
              onChange={setField('loop_mode')}
              options={[
                { value: 'count', label: '固定次数 (count)' },
                { value: 'while', label: '条件循环 (while)' },
              ]}
            />
            {loopMode === 'count' ? (
              <NumberInput
                label="循环次数"
                value={node.data.count}
                onChange={setField('count')}
                min={1}
                max={1000}
              />
            ) : (
              <>
                <ExpressionEditor
                  label="条件表达式"
                  value={node.data.loop_condition}
                  onChange={setField('loop_condition')}
                  rows={3}
                  placeholder="如 {{variables.should_continue}} == true 或 contains({{payload.event}}, 'alert')"
                  hint="每轮循环前评估，为 True 继续，为 False 停止。支持 {{变量}} 引用与 contains/length/now 等函数。"
                  currentNodeId={node.id}
                />
                <NumberInput
                  label="最大循环次数"
                  value={node.data.max_iterations}
                  onChange={setField('max_iterations')}
                  min={1}
                  max={10000}
                  hint="防止死循环的兜底上限"
                />
              </>
            )}
            <SelectInput
              label="出错处理"
              value={node.data.error_handle_mode || 'terminated'}
              onChange={setField('error_handle_mode')}
              options={[
                { value: 'terminated', label: 'terminated — 某轮失败即停止' },
                { value: 'continue', label: 'continue — 该轮失败继续下一轮' },
              ]}
            />
          </Section>

          <Section title="输出变量" hint="选择循环体内要收集的字段；不选则收集每轮完整输出">
            <VariablePicker
              currentNodeId={node.id}
              align="left"
              insertStyle="raw"
              varScope="container-children"
              field={{
                value: node.data.output_selector || '',
                placeholder: '选择要收集的变量',
              }}
              onPick={(path) => setField('output_selector')(path ? String(path).split('.') : null)}
            />
            <OutputVarList
              vars={[
                'loop_mode : string (count/while)',
                'count : number (count 模式的次数)',
                'output : array (每轮子图的循环结果)',
                'iterations : number (实际循环轮数)',
              ]}
              hint="循环体内可用 ${循环节点ID.index} 引用当前轮次下标"
            />
          </Section>
        </>
      )
    }

    // ============ 迭代 ============
    case 'iteration': {
      const dataSource = node.data.data_source
      const iteratorValue = node.data.iterator_selector || node.data.ctx_var || ''
      return (
        <>
          <Section title="数据源设置">
            <SelectInput
              label="数据源"
              value={dataSource === 'custom' ? 'custom' : 'variable'}
              onChange={(val) => {
                if (val === 'custom') {
                  update(node.id, { data_source: 'custom', iterator_selector: null })
                } else {
                  update(node.id, { data_source: iteratorValue ? 'ctx' : 'input' })
                }
              }}
              options={[
                { value: 'variable', label: '选择数组变量' },
                { value: 'custom', label: '自定义 JSON 数组' },
              ]}
            />
            {dataSource !== 'custom' && (
              <VariablePicker
                currentNodeId={node.id}
                align="left"
                insertStyle="raw"
                field={{ value: iteratorValue, placeholder: '选择要遍历的数组' }}
                onPick={(path) =>
                  update(node.id, {
                    iterator_selector: path ? String(path).split('.') : null,
                    ctx_var: path || '',
                    data_source: path ? 'ctx' : 'input',
                  })
                }
              />
            )}
            {dataSource === 'custom' && (
              <TextArea
                label="JSON 数组"
                value={node.data.custom_data}
                onChange={setField('custom_data')}
                rows={5}
                placeholder='["item1", "item2", "item3"]'
              />
            )}
            <SelectInput
              label="出错处理"
              value={node.data.error_handle_mode || 'terminated'}
              onChange={setField('error_handle_mode')}
              options={[
                { value: 'terminated', label: 'terminated — 某轮失败即停止' },
                { value: 'continue', label: 'continue — 该轮失败继续下一轮' },
              ]}
            />
            <NumberInput
              label="并行数"
              value={node.data.parallel_nums ?? 1}
              onChange={setField('parallel_nums')}
              min={1}
              max={50}
              hint="1=串行；大于1=同一时间最多同时跑 N 个迭代项"
            />
            <SwitchRow
              label="展开输出 (flatten_output)"
              checked={node.data.flatten_output !== false}
              onChange={setField('flatten_output')}
              hint="开启后：子图输出是数组时展开合并进顶层结果；关闭则每轮结果整体作为一个元素"
            />
          </Section>

          <Section title="输出变量" hint="选择迭代体内要收集的字段；不选则收集每轮完整输出">
            <VariablePicker
              currentNodeId={node.id}
              align="left"
              insertStyle="raw"
              varScope="container-children"
              field={{
                value: node.data.output_selector || '',
                placeholder: '选择要收集的变量',
              }}
              onPick={(path) => setField('output_selector')(path ? String(path).split('.') : null)}
            />
            <OutputVarList
              vars={[
                'iteration_count : number (元素总数)',
                'items : array (待迭代数据)',
                'output : array (每项子图的迭代结果)',
              ]}
              hint="子流程中可用 ${迭代节点ID.item} / ${迭代节点ID.index} 引用当前元素和下标"
            />
          </Section>
        </>
      )
    }

    // ============ 输出（结束节点，可定义输出变量）============
    case 'end': {
      return (
        <>
          <Section title="结束类型">
            <SelectInput
              label="结束类型"
              value={node.data.end_type}
              onChange={setField('end_type')}
              options={[
                { value: 'success', label: '成功 (success)' },
                { value: 'failed', label: '失败 (failed)' },
                { value: 'cancelled', label: '取消 (cancelled)' },
              ]}
              hint="标记工作流的最终结局，用于执行追溯与统计。"
            />
          </Section>

          <Section title="输出变量" hint="工作流结束时交给外部（试运行 / 调用方）的结果：左边写变量名，右边选变量">
            <EndOutputsEditor
              value={node.data.output_variables || []}
              onChange={setField('output_variables')}
              currentNodeId={node.id}
            />
          </Section>

          <Section title="行为说明">
            <div className="rounded-md border border-border bg-muted p-3 text-[11px] leading-relaxed text-muted-foreground">
              <div className="mb-1 text-muted-foreground">运行时行为：</div>
              <div>· 输出节点无出口，工作流走到此节点即终止</div>
              <div>· 「输出变量」会在结束时解析并写入执行结果的 outputs</div>
            </div>
          </Section>
        </>
      )
    }

    case 'wait': {
      const waitMode = node.data.wait_mode || 'duration'
      return (
        <Section title="等待设置">
          <SelectInput
            label="等待模式"
            value={waitMode}
            onChange={setField('wait_mode')}
            options={[
              { value: 'duration', label: '持续时长' },
              { value: 'until', label: '等待到时间' },
            ]}
          />
          {waitMode === 'until' ? (
            <VariableBindField
              label="等待到时间"
              value={node.data.until_time}
              onChange={setField('until_time')}
              currentNodeId={node.id}
              insertStyle="dollar"
              placeholder="选择变量，或切到固定值"
            />
          ) : (
            <NumberInput
              label="等待时长（秒）"
              value={node.data.duration}
              onChange={setField('duration')}
              min={1}
              max={300}
              hint="单次等待上限 300 秒；超过 300 秒按 300 秒执行"
            />
          )}
          <div className="rounded-md border border-border bg-muted p-2 text-[11px] text-muted-foreground">
            等待时长上限 300 秒；「等待到时间」若目标时间超过 300 秒，也只等到 300 秒后继续。
          </div>
        </Section>
      )
    }

    case 'json_parse': {
      return (
        <Section title="JSON 解析">
          <VariableBindField
            label="输入 JSON"
            value={node.data.source}
            onChange={setField('source')}
            rows={4}
            currentNodeId={node.id}
            insertStyle="dollar"
            placeholder="选择要解析的 JSON 变量"
            constantPlaceholder={'粘贴 JSON 字符串，如 {"a":1}'}
          />
          <JsonExtractEditor
            value={node.data.extract_fields}
            onChange={setField('extract_fields')}
          />
        </Section>
      )
    }

    case 'ticket_create': {
      return (
        <Section title="工单" hint="尚未对接真实工单系统。运行会失败，不会生成占位工单号。">
          <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-[11px] text-warning">
            尚未对接：该节点当前不能创建真实工单，运行会失败，也不会生成占位工单号。
          </div>
          <TextInput
            label="标题"
            value={node.data.title}
            onChange={setField('title')}
            placeholder="工单标题"
          />
          <SelectInput
            label="优先级"
            value={node.data.priority || 'medium'}
            onChange={setField('priority')}
            options={[
              { value: 'low', label: '低' },
              { value: 'medium', label: '中' },
              { value: 'high', label: '高' },
              { value: 'critical', label: '紧急' },
            ]}
          />
          <UserSelect
            label="处理人"
            value={node.data.assignee}
            onChange={setField('assignee')}
            placeholder="请选择处理人…"
          />
          <TextArea
            label="描述内容"
            value={node.data.description_content}
            onChange={setField('description_content')}
            rows={4}
            placeholder="描述内容"
          />
        </Section>
      )
    }

    case 'sub_workflow': {
      return (
        <Section title="子流程">
          <WorkflowSelect
            label="子流程"
            value={node.data.sub_workflow_id}
            onChange={(id) => setField('sub_workflow_id')(id ? Number(id) : null)}
            excludeId={workflowId}
          />
          <SubWorkflowMappingEditor
            value={node.data.input_mapping}
            onChange={setField('input_mapping')}
            currentNodeId={node.id}
          />
        </Section>
      )
    }

    case 'intent_recognition': {
      const intents = Array.isArray(node.data.intents) ? node.data.intents : []
      const names = intents
        .map((item) => (typeof item === 'string' ? item : item?.name))
        .map((name) => String(name || '').trim())
        .filter(Boolean)
      const fallback = node.data.fallback_intent || 'unknown'
      const fallbackOptions = [
        { value: 'unknown', label: 'unknown（未识别）' },
        ...names
          .filter((name) => name !== 'unknown')
          .map((name) => ({ value: name, label: name })),
      ]
      if (!fallbackOptions.some((item) => item.value === fallback)) {
        fallbackOptions.push({ value: fallback, label: fallback })
      }
      const setIntents = (next) => setField('intents')(next)
      return (
        <>
          <Section title="查询">
            <VariableBindField
              label="查询变量"
              value={node.data.query}
              onChange={setField('query')}
              currentNodeId={node.id}
              insertStyle="dollar"
              placeholder="选择要识别的文本变量"
            />
          </Section>
          <Section title="意图" hint="先写出本节点要识别的意图，兜底项从这些意图里选。">
            {intents.map((item, idx) => {
              const row = typeof item === 'string' ? { name: item, description: '' } : (item || {})
              return (
                <div key={idx} className="flex items-start gap-1.5">
                  <div className="min-w-0 flex-1">
                    <TextInput
                      label={idx === 0 ? '意图名' : ''}
                      value={row.name || ''}
                      onChange={(name) => setIntents(intents.map((it, i) => (i === idx ? { ...row, name } : it)))}
                      placeholder="如 block"
                    />
                  </div>
                  <div className="min-w-0 flex-1">
                    <TextInput
                      label={idx === 0 ? '说明' : ''}
                      value={row.description || ''}
                      onChange={(description) => setIntents(intents.map((it, i) => (i === idx ? { ...row, description } : it)))}
                      placeholder="什么情况下命中"
                    />
                  </div>
                  <button
                    type="button"
                    title="删除意图"
                    onClick={() => setIntents(intents.filter((_, i) => i !== idx))}
                    className="mt-[22px] flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-destructive"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              )
            })}
            <button
              type="button"
              onClick={() => setIntents([...intents, { name: '', description: '' }])}
              className="btn-secondary btn-sm w-full"
            >
              + 添加意图
            </button>
            <SelectInput
              label="兜底意图"
              value={fallback}
              onChange={setField('fallback_intent')}
              options={fallbackOptions}
            />
          </Section>
        </>
      )
    }

    case 'manual_trigger': {
      const form = Array.isArray(node.data.entry_form) ? node.data.entry_form : []
      const updateField = (idx, patch) =>
        setField('entry_form')(form.map((it, i) => (i === idx ? { ...it, ...patch } : it)))
      const removeField = (idx) =>
        setField('entry_form')(form.filter((_, i) => i !== idx))
      const addField = () =>
        setField('entry_form')([...form, { name: '', type: 'String', required: false, default: '' }])
      return (
        <Section
          title="启动表单"
          hint="触发时这些字段会出现在 payload 里，供下游节点用 ${payload.字段名} 引用"
        >
          {form.length === 0 && (
            <p className="text-xs text-muted-foreground">暂无表单字段</p>
          )}
          {form.map((f, idx) => (
            <div
              key={idx}
              className="mb-2 flex flex-col gap-1.5 rounded-md border border-border bg-secondary/40 p-2"
            >
              <div className="flex gap-2">
                <div className="min-w-0 flex-1">
                  <TextInput
                    label="参数名"
                    value={f.name || ''}
                    onChange={(v) => updateField(idx, { name: v })}
                    placeholder="如 ip_address"
                  />
                </div>
                <div className="w-32">
                  <SelectInput
                    label="类型"
                    value={f.type || 'String'}
                    onChange={(v) => updateField(idx, { type: v })}
                    options={['String', 'Number', 'Boolean']}
                  />
                </div>
              </div>
              <div className="flex items-center gap-2">
                <CheckRow
                  label="必填"
                  checked={!!f.required}
                  onChange={(v) => updateField(idx, { required: v })}
                />
                <button
                  type="button"
                  title="删除字段"
                  onClick={() => removeField(idx)}
                  className="ml-auto flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
          <button type="button" onClick={addField} className="btn-secondary btn-sm w-full">
            + 添加字段
          </button>
        </Section>
      )
    }

    default: {
      // Schema 化：无手写表单的节点由 Schema 自动生成表单（第 1 项）
      const schema = getNodeSchema(node.type)
      if (!schema) return null
      return (
        <>
          <Section title="参数配置">
            {renderSchemaFields(schema, node, setField)}
          </Section>
        </>
      )
    }
  }
}

// 工具节点表单：选择工具后异步拉取 inferredSchema，按 input 类型渲染参数输入
// outputs 只读展示
function ToolNodeForm({ node, update, toolOptions, toolsList }) {
  const [schema, setSchema] = useState(null) // { inputs: [], outputs: [] }
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  const toolName = node.data.tool_name || ''
  // 根据 tool_name 在完整列表中找到工具对象，取其 id
  const toolObj = (Array.isArray(toolsList) ? toolsList : []).find(
    (t) => t.name === toolName
  )
  const toolId = toolObj?.id

  // 选中工具变化时拉取 schema
  useEffect(() => {
    let alive = true
    if (!toolId) {
      setSchema(null)
      setErr('')
      return
    }
    setLoading(true)
    setErr('')
    ;(async () => {
      try {
        const res = await toolsApi.inferredSchema(toolId)
        if (!alive) return
        const declared = normalizeParamSchema(toolObj?.parameters_schema)
        setSchema({
          inputs: mergeDeclaredChoices(Array.isArray(res?.inputs) ? res.inputs : [], declared),
          outputs: Array.isArray(res?.outputs) ? res.outputs : [],
        })
      } catch (e) {
        if (!alive) return
        setErr(e.message || '拉取工具 schema 失败')
        setSchema(null)
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [toolId, toolObj])

  // 更新 parameters[name] = value（保留其它参数）
  const setParam = (name, value) =>
    update(node.id, {
      parameters: { ...(node.data.parameters || {}), [name]: value },
    })

  const inputs = schema?.inputs || []
  const outputs = schema?.outputs || []

  return (
    <>
      <Section title="工具选择" hint="选择已注册工具后，将自动拉取其输入输出参数 schema。">
        <SelectInput
          label="工具"
          value={toolName}
          onChange={(name) => update(node.id, { tool_name: name, parameters: {} })}
          options={[
            { value: '', label: '请选择…' },
            ...(Array.isArray(toolOptions) ? toolOptions : []),
          ]}
        />
        {toolName && toolId == null && (
          <p className="text-[11px] text-warning">
            未在工具列表中找到该工具的 id，无法推断参数 schema。
          </p>
        )}
      </Section>

      {loading && (
        <div className="rounded-md border border-border bg-card p-3 text-center text-[11px] text-muted-foreground">
          正在拉取工具参数…
        </div>
      )}
      {err && (
        <div className="rounded-md border border-danger-700/40 bg-danger-900/20 p-3 text-[11px] text-destructive">
          {err}
        </div>
      )}

      {/* 输入参数表单 */}
      {!loading && !err && inputs.length > 0 && (
        <Section title="输入参数" hint="文字参数可直接输入，键入 '/' 插入变量。数字参数可切到固定值。">
          {inputs.map((inp) => {
            const name = inp.name
            const type = (inp.type || 'string').toLowerCase()
            const cur = (node.data.parameters || {})[name] ?? ''
            const choices = choiceOptions(inp)
            if (choices) {
              return (
                <SelectInput
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'enum'}${inp.required ? ' *' : ''})`}
                  value={String(cur ?? '')}
                  onChange={(v) => setParam(name, v)}
                  options={[{ value: '', label: '请选择…' }, ...choices]}
                />
              )
            }
            // Boolean → 下拉 true/false（「未设置」= 删除该键，不写值）
            if (type === 'boolean' || type === 'bool') {
              return (
                <SelectInput
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'boolean'}${inp.required ? ' *' : ''})`}
                  value={String(cur === '' ? '' : cur)}
                  required={!!inp.required}
                  onChange={(v) => {
                    if (v === '') {
                      update(node.id, {
                        parameters: Object.fromEntries(
                          Object.entries(node.data.parameters || {}).filter(([k]) => k !== name)
                        ),
                      })
                    } else {
                      setParam(name, v === 'true')
                    }
                  }}
                  options={[
                    { value: '', label: '未设置' },
                    { value: 'true', label: 'true' },
                    { value: 'false', label: 'false' },
                  ]}
                />
              )
            }
            // Number → 可填固定数字，也可插入变量
            if (type === 'number' || type === 'int' || type === 'integer' || type === 'float' || type === 'double') {
              return (
                <VariableBindField
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'number'}${inp.required ? ' *' : ''})`}
                  value={cur}
                  onChange={(v) => setParam(name, v)}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  required={!!inp.required}
                  placeholder="选择变量，或切到固定值"
                />
              )
            }
            // Object / Array → 文本里插入变量
            if (type === 'object' || type === 'array') {
              const text = typeof cur === 'string'
                ? cur
                : (() => {
                    try {
                      return JSON.stringify(cur, null, 2)
                    } catch {
                      return ''
                    }
                  })()
              return (
                <VariableBindField
                  key={name}
                  label={`${inp.label || name} (${inp.type || type}${inp.required ? ' *' : ''})`}
                  value={text}
                  onChange={(v) => {
                    let parsed
                    try {
                      parsed = String(v || '').trim() ? JSON.parse(v) : ''
                    } catch {
                      parsed = v
                    }
                    setParam(name, parsed)
                  }}
                  rows={4}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  required={!!inp.required}
                  placeholder="选择变量，或切到固定值"
                />
              )
            }
            return (
              <ToolStringParamField
                key={name}
                label={`${inp.label || name} (${inp.type || 'string'}${inp.required ? ' *' : ''})`}
                value={cur}
                onChange={(v) => setParam(name, v)}
                currentNodeId={node.id}
                required={!!inp.required}
              />
            )
          })}
          {inputs.some((i) => i.description) && (
            <div className="rounded-md border border-border bg-muted p-2 text-[11px] text-muted-foreground">
              {inputs
                .filter((i) => i.description)
                .map((i) => (
                  <div key={i.name}>
                    <span className="text-muted-foreground">{i.name}</span>：{i.description}
                  </div>
                ))}
            </div>
          )}
        </Section>
      )}

      {/* 输出（只读） */}
      {!loading && !err && outputs.length > 0 && (
        <Section title="输出（只读）" hint="工具执行后，下游节点通过 ${节点id.result.<字段名>} 引用结果。">
          <div className="rounded-md border border-border bg-muted p-2 font-mono text-[11px] text-muted-foreground">
            {outputs.map((o, idx) => (
              <div key={idx}>
                <span className="text-primary">{o.name}</span>
                <span className="text-muted-foreground"> : {o.type || 'any'}</span>
              </div>
            ))}
          </div>
        </Section>
      )}

      {!loading && !err && toolId != null && inputs.length === 0 && outputs.length === 0 && (
        <div className="rounded-md border border-border bg-card p-3 text-center text-[11px] text-muted-foreground">
          该工具未提供参数 schema。
        </div>
      )}

      {/* 参数 Schema 声明（可选）：声明后执行前强制校验 */}
      <Section
        title="参数 Schema 声明（可选）"
        hint="声明后执行前会校验：必填缺失/类型不符会报错；不声明则按工具自带 schema"
      >
        {(() => {
          const schemas = Array.isArray(node.data.paramSchemas) ? node.data.paramSchemas : []
          const updateSchemas = (next) => update(node.id, { paramSchemas: next })
          return (
            <>
              {schemas.length === 0 && (
                <p className="text-xs text-muted-foreground">暂无参数声明</p>
              )}
              {schemas.map((sch, idx) => (
                <div
                  key={idx}
                  className="mb-2 flex flex-col gap-1.5 rounded-md border border-border bg-secondary/40 p-2"
                >
                  <div className="flex items-start gap-2">
                    <div className="min-w-0 flex-1">
                      <TextInput
                        label="参数名"
                        value={sch.name || ''}
                        onChange={(v) =>
                          updateSchemas(
                            schemas.map((s, i) => (i === idx ? { ...s, name: v } : s))
                          )
                        }
                        placeholder="如 target_ip"
                      />
                    </div>
                    <div className="w-32">
                      <SelectInput
                        label="类型"
                        value={sch.type || 'string'}
                        onChange={(v) =>
                          updateSchemas(
                            schemas.map((s, i) => (i === idx ? { ...s, type: v } : s))
                          )
                        }
                        options={[
                          { value: 'string', label: 'string' },
                          { value: 'number', label: 'number' },
                          { value: 'boolean', label: 'boolean' },
                          { value: 'object', label: 'object' },
                          { value: 'array', label: 'array' },
                        ]}
                      />
                    </div>
                  </div>
                  <CheckRow
                    label="必填"
                    checked={Boolean(sch.required)}
                    onChange={(v) =>
                      updateSchemas(
                        schemas.map((s, i) => (i === idx ? { ...s, required: v } : s))
                      )
                    }
                  />
                  <div className="flex items-start gap-2">
                    <div className="min-w-0 flex-1">
                      <TextInput
                        label="默认值"
                        value={sch.default ?? ''}
                        onChange={(v) =>
                          updateSchemas(
                            schemas.map((s, i) => (i === idx ? { ...s, default: v } : s))
                          )
                        }
                        placeholder="留空表示无默认值"
                      />
                    </div>
                    <button
                      type="button"
                      title="删除参数声明"
                      onClick={() => updateSchemas(schemas.filter((_, i) => i !== idx))}
                      className="mt-[22px] flex h-7 w-7 shrink-0 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-destructive"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              ))}
              <button
                type="button"
                onClick={() =>
                  updateSchemas([
                    ...schemas,
                    { name: '', type: 'string', required: false, default: '' },
                  ])
                }
                className="btn-secondary btn-sm w-full"
              >
                + 添加参数 Schema
              </button>
            </>
          )
        })()}
      </Section>

      {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
      <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
    </>
  )
}

// 设备动作节点表单：选择设备 → 加载该设备的动作 → 选择动作 → 渲染参数 schema
// 选择设备后异步拉取其动作列表；选择动作后解析 params_schema 渲染参数输入
function DeviceActionForm({ node, update }) {
  const [devicesList, setDevicesList] = useState([])
  const [actionsList, setActionsList] = useState([])
  const [loadingDevices, setLoadingDevices] = useState(true)
  const [loadingActions, setLoadingActions] = useState(false)
  const [actionsErr, setActionsErr] = useState('')

  const deviceId = node.data.device_id
  const actionId = node.data.action_id

  // 初次加载设备列表
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const data = await devicesApi.list()
        if (!alive) return
        setDevicesList(Array.isArray(data) ? data : [])
      } catch {
        // 静默失败
      } finally {
        if (alive) setLoadingDevices(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  // 设备变化时拉取其动作列表
  useEffect(() => {
    let alive = true
    if (!deviceId) {
      setActionsList([])
      setActionsErr('')
      return
    }
    setLoadingActions(true)
    setActionsErr('')
    ;(async () => {
      try {
        const data = await devicesApi.listActions(deviceId)
        if (!alive) return
        setActionsList(Array.isArray(data) ? data : [])
      } catch (e) {
        if (!alive) return
        setActionsErr(e.message || '加载动作失败')
        setActionsList([])
      } finally {
        if (alive) setLoadingActions(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [deviceId])

  // 当前选中的动作对象
  const selectedAction = actionsList.find((a) => a.id === actionId) || null

  // 解析动作的 params_schema
  let paramSchema = []
  if (selectedAction) {
    try {
      paramSchema = JSON.parse(selectedAction.params_schema || '[]')
    } catch {
      paramSchema = []
    }
  }

  const setParam = (name, value) =>
    update(node.id, {
      params: { ...(node.data.params || {}), [name]: value },
    })

  // 设备下拉：enabled 字段缺失视为启用；当前选中设备不在列表时兜底显示
  const enabledDevices = devicesList.filter((d) => d.enabled !== false)
  const deviceMissing =
    deviceId != null && !enabledDevices.some((d) => String(d.id) === String(deviceId))

  return (
    <>
      <Section
        title="设备选择"
        hint="从「设备对接」页面已配置的设备中选择。仅展示已启用的设备。"
      >
        {loadingDevices ? (
          <div className="rounded-md border border-border bg-card p-3 text-center text-[11px] text-muted-foreground">
            加载设备列表…
          </div>
        ) : devicesList.length === 0 ? (
          <div className="rounded-md border border-warning-700/40 bg-warning-900/10 p-3 text-[11px] text-warning">
            暂无可用设备，请先到「设备对接」页面添加设备并配置动作。
          </div>
        ) : (
          <SelectInput
            label="目标设备"
            value={deviceId ? String(deviceId) : ''}
            onChange={(v) => {
              const id = v ? Number(v) : null
              update(node.id, { device_id: id, action_id: null, params: {} })
            }}
            options={[
              { value: '', label: '请选择…' },
              ...(deviceMissing ? [{ value: String(deviceId), label: `设备 #${deviceId}` }] : []),
              ...enabledDevices.map((d) => ({
                value: String(d.id),
                label: `${d.name} (${d.type}${d.vendor ? ` · ${d.vendor}` : ''})`,
              })),
            ]}
          />
        )}
      </Section>

      {deviceId != null && (
        <Section
          title="动作选择"
          hint="选择设备已配置的动作。动作类型对应 SOAR 处置动作（封禁/解封/隔离/IOC 等）。"
        >
          {loadingActions ? (
            <div className="rounded-md border border-border bg-card p-3 text-center text-[11px] text-muted-foreground">
              加载动作列表…
            </div>
          ) : actionsErr ? (
            <div className="rounded-md border border-danger-700/40 bg-danger-900/20 p-3 text-[11px] text-destructive">
              {actionsErr}
            </div>
          ) : actionsList.length === 0 ? (
            <div className="rounded-md border border-warning-700/40 bg-warning-900/10 p-3 text-[11px] text-warning">
              该设备暂无动作配置，请到「设备对接」页面为该设备添加动作。
            </div>
          ) : (
            <SelectInput
              label="动作"
              value={actionId ? String(actionId) : ''}
              onChange={(v) => {
                const id = v ? Number(v) : null
                update(node.id, { action_id: id, params: {} })
              }}
              options={[
                { value: '', label: '请选择…' },
                ...actionsList
                  .filter((a) => a.enabled)
                  .map((a) => ({
                    value: String(a.id),
                    label: `${a.name} (${a.action_type})`,
                  })),
              ]}
            />
          )}
          {selectedAction && (
            <div className="rounded-md border border-border bg-muted p-2 text-[11px] text-muted-foreground">
              <div>
                <span className="text-muted-foreground">HTTP 方法：</span>
                <span className="font-mono text-primary">
                  {selectedAction.http_method}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground">API 路径：</span>
                <span className="font-mono text-primary">
                  {selectedAction.api_path || '(空)'}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground">认证方式：</span>
                <span className="font-mono text-primary">
                  {selectedAction.auth_type}
                </span>
              </div>
              {selectedAction.description && (
                <div className="mt-1 text-muted-foreground">
                  {selectedAction.description}
                </div>
              )}
            </div>
          )}
        </Section>
      )}

      {selectedAction && paramSchema.length > 0 && (
        <Section
          title="动作参数"
          hint="点输入框选择变量。需要固定文字时，把左侧切到「固定值」。"
        >
          {paramSchema.map((inp) => {
            const name = inp.name
            const type = (inp.type || 'string').toLowerCase()
            const cur = (node.data.params || {})[name] ?? ''
            const choices = choiceOptions(inp)
            if (choices) {
              return (
                <SelectInput
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'enum'}${inp.required ? ' *' : ''})`}
                  value={String(cur ?? '')}
                  onChange={(v) => setParam(name, v)}
                  options={[{ value: '', label: '请选择…' }, ...(choices || [])]}
                />
              )
            }
            // Boolean → 下拉 true/false
            if (type === 'boolean' || type === 'bool') {
              return (
                <SelectInput
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'boolean'}${inp.required ? ' *' : ''})`}
                  value={String(cur === '' ? '' : cur)}
                  onChange={(v) => setParam(name, v === 'true')}
                  options={[
                    { value: '', label: '未设置' },
                    { value: 'true', label: 'true' },
                    { value: 'false', label: 'false' },
                  ]}
                />
              )
            }
            if (type === 'number' || type === 'int' || type === 'integer' || type === 'float' || type === 'double') {
              return (
                <VariableBindField
                  key={name}
                  label={`${inp.label || name} (${inp.type || 'number'}${inp.required ? ' *' : ''})`}
                  value={cur}
                  onChange={(v) => setParam(name, v)}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              )
            }
            if (type === 'object' || type === 'array') {
              const text = typeof cur === 'string'
                ? cur
                : (() => {
                    try {
                      return JSON.stringify(cur, null, 2)
                    } catch {
                      return ''
                    }
                  })()
              return (
                <VariableBindField
                  key={name}
                  label={`${inp.label || name} (${inp.type || type}${inp.required ? ' *' : ''})`}
                  value={text}
                  onChange={(v) => {
                    let parsed
                    try {
                      parsed = String(v || '').trim() ? JSON.parse(v) : ''
                    } catch {
                      parsed = v
                    }
                    setParam(name, parsed)
                  }}
                  rows={4}
                  currentNodeId={node.id}
                  insertStyle="dollar"
                  placeholder="选择变量，或切到固定值"
                />
              )
            }
            return (
              <VariableBindField
                key={name}
                label={`${inp.label || name} (${inp.type || 'string'}${inp.required ? ' *' : ''})`}
                value={cur}
                onChange={(v) => setParam(name, v)}
                currentNodeId={node.id}
                insertStyle="dollar"
                placeholder="选择变量，或切到固定值"
              />
            )
          })}
          {paramSchema.some((i) => i.description) && (
            <div className="rounded-md border border-border bg-muted p-2 text-[11px] text-muted-foreground">
              {paramSchema
                .filter((i) => i.description)
                .map((i) => (
                  <div key={i.name}>
                    <span className="text-muted-foreground">{i.name}</span>：{i.description}
                  </div>
                ))}
            </div>
          )}
        </Section>
      )}

      <Section title="输出变量">
        <OutputVarList vars={[
          'output : 设备 API 的响应体',
          'status_code : HTTP 状态码',
          'success : 是否成功（status < 400）',
        ]} />
      </Section>

      {/* 错误处理折叠面板：超时 / 重试 / 失败策略 */}
      <ErrorHandlingSection data={node.data} update={(patch) => update(node.id, patch)} />
    </>
  )
}

// 日志条目颜色
function logLevelColor(level) {
  switch ((level || '').toLowerCase()) {
    case 'error':
      return 'text-destructive'
    case 'warn':
    case 'warning':
      return 'text-warning'
    default:
      return 'text-muted-foreground'
  }
}

// 「下一步」区块：Dify 风格弹层选择器；条件分支节点按分支（IF/ELSE 或 switch 各分支）分开
function NextStepSection({ node }) {
  const nodes = useWorkflowStore((s) => s.nodes)
  const edges = useWorkflowStore((s) => s.edges)
  const addNode = useWorkflowStore((s) => s.addNode)
  const onConnect = useWorkflowStore((s) => s.onConnect)
  const setSelectedNode = useWorkflowStore((s) => s.setSelectedNode)

  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState({ left: 0, top: 0, width: 320 })
  const [activeHandle, setActiveHandle] = useState(null)

  const labelOf = (n) => n.data?.label || n.data?.name || NODE_TYPE_LABELS[n.type] || n.type
  const colorOf = (t) => getNodeDefinition(t)?.color || '#6366f1'

  const isCond = node.type === 'condition_branch'
  const outlets = isCond
    ? node.data?.mode === 'switch'
      ? [
          ...(node.data?.cases || []).map((c, i) => ({ id: `br_${i}`, label: c.label || `分支${i + 1}` })),
          { id: 'default', label: '默认' },
        ]
      : [
          { id: 'true', label: `IF · ${node.data?.true_label || '是'}` },
          { id: 'false', label: `ELSE · ${node.data?.false_label || '否'}` },
        ]
    : null

  const downstreamOf = (handle = null) =>
    edges
      .filter((e) => e.source === node.id && (handle === null || (e.sourceHandle || '') === handle))
      .map((e) => nodes.find((n) => n.id === e.target))
      .filter(Boolean)

  const toggle = (e, handle = null) => {
    const el = e?.currentTarget
    if (!open && el) {
      const r = el.getBoundingClientRect()
      const width = Math.min(360, Math.max(300, r.width))
      const left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8))
      const estH = 480
      const top = r.bottom + 6 + estH > window.innerHeight ? Math.max(8, r.top - estH - 6) : r.bottom + 6
      setPos({ left, top, width })
    }
    setActiveHandle(handle)
    setOpen((o) => !o)
  }

  const handlePick = (type, toolName) => {
    const preset = toolName ? { tool_name: toolName } : null
    createAndConnect(type, preset)
  }

  const createAndConnect = (type, preset = null) => {
    const before = new Set(useWorkflowStore.getState().nodes.map((n) => n.id))
    const p = { x: (node.position?.x ?? 0) + 240, y: node.position?.y ?? 0 }
    addNode(type, p, preset, node.parentId || null)
    const st = useWorkflowStore.getState()
    const created = st.nodes.find((n) => !before.has(n.id))
    if (created) {
      const conn = { source: node.id, target: created.id }
      if (activeHandle) conn.sourceHandle = activeHandle
      onConnect(conn)
      setSelectedNode(created.id)
    }
    setOpen(false)
  }

  // 已连到该出口的下游节点卡片（带彩色图标）
  const nodeCards = (handle = null) =>
    downstreamOf(handle).map((d) => (
      <button
        key={d.id}
        type="button"
        onClick={() => setSelectedNode(d.id)}
        className="mb-1.5 flex w-full items-center gap-2 rounded-lg border border-border bg-background px-2.5 py-2 text-left text-xs text-foreground transition hover:border-primary/60"
      >
        <span
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md"
          style={
            getNodeDefinition(d.type)?.solid
              ? { backgroundColor: colorOf(d.type), color: '#ffffff' }
              : { backgroundColor: `${colorOf(d.type)}22`, color: colorOf(d.type) }
          }
        >
          {renderNodeIcon(getNodeDefinition(d.type)?.icon, 'h-3.5 w-3.5')}
        </span>
        <span className="truncate">{labelOf(d)}</span>
      </button>
    ))

  const addBtn = (handle = null, hasNode = false) => (
    <button
      type="button"
      onClick={(e) => toggle(e, handle)}
      className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-border bg-background/40 px-2 py-2 text-xs text-muted-foreground transition hover:border-primary hover:text-foreground"
    >
      <span className="flex h-5 w-5 items-center justify-center rounded-md bg-background text-sm leading-none">＋</span>
      {hasNode ? '添加并行节点' : '选择下一个节点'}
    </button>
  )

  // 当前节点的彩色图标徽章
  const selfIcon = (
    <span
      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg"
      style={{ backgroundColor: `${colorOf(node.type)}22`, color: colorOf(node.type) }}
    >
      {renderNodeIcon(getNodeDefinition(node.type)?.icon)}
    </span>
  )

  return (
    <div className="rounded-lg border border-border bg-card p-3">
      <div className="text-sm font-semibold text-foreground">下一步</div>
      <div className="mb-3 text-[11px] text-muted-foreground">添加此工作流程中的下一个节点</div>

      {isCond ? (
        <div className="flex gap-2.5">
          <div className="flex flex-col items-center">
            {selfIcon}
            <div className="my-1 w-px flex-1 bg-border" />
          </div>
          <div className="flex min-w-0 flex-1 flex-col gap-2.5">
            {outlets.map((o) => {
              const ds = downstreamOf(o.id)
              return (
                <div key={o.id} className="rounded-xl border border-border bg-muted/40 p-2">
                  <div className="pb-1.5 pl-0.5 text-[11px] font-medium tracking-wide text-muted-foreground">
                    {o.label}
                  </div>
                  {nodeCards(o.id)}
                  {addBtn(o.id, ds.length > 0)}
                </div>
              )
            })}
          </div>
        </div>
      ) : (
        <div className="flex items-start">
          <div className="flex h-9 items-center">
            {selfIcon}
            <div className="h-px w-2 shrink-0 bg-border" />
          </div>
          <div className="min-w-0 flex-1 rounded-xl border border-border bg-muted/40 p-2">
            {nodeCards()}
            {addBtn(null, downstreamOf().length > 0)}
          </div>
        </div>
      )}

      {open && (
        <>
          <div className="fixed inset-0 z-[9998]" onClick={() => setOpen(false)} />
          <div
            className="fixed z-[9999] flex flex-col overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
            style={{ left: pos.left, top: pos.top, width: pos.width, maxHeight: 480 }}
          >
            <div className="min-h-0 flex-1 overflow-y-auto">
              <NodeLibrary onPick={handlePick} hideRegister />
            </div>
          </div>
        </>
      )}
    </div>
  )
}

// 右侧属性面板
function PropertyPanel() {
  const selectedNodeId = useWorkflowStore((s) => s.selectedNodeId)
  const nodes = useWorkflowStore((s) => s.nodes)
  const edges = useWorkflowStore((s) => s.edges)
  const workflowId = useWorkflowStore((s) => s.workflowId)
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const removeNode = useWorkflowStore((s) => s.removeNode)
  const setRunLogs = useWorkflowStore((s) => s.setRunLogs)

  const [testOpen, setTestOpen] = useState(false)
  const [running, setRunning] = useState(false)
  // 试运行结果可折叠面板（内嵌在按钮下方）
  const [inlineResult, setInlineResult] = useState(null) // { input, output, logs, duration_ms, status, error, ts }
  const [inlineResultOpen, setInlineResultOpen] = useState(true)

  // 动态加载 DB 工具列表，供 ai_agent / tool 节点使用（新建工具也会出现）
  // toolOptions: {value:name, label} 供选择控件
  // toolsList: 完整对象（含 id），供 tool 节点查找 id 调 inferredSchema
  const [toolOptions, setToolOptions] = useState([])
  const [toolsList, setToolsList] = useState([])
  // LLM 配置列表，供 ai_agent 节点选择模型
  const [llmOptions, setLlmOptions] = useState([])
  // 智能体列表，供 ai_agent 节点选择已创建的智能体
  const [agentOptions, setAgentOptions] = useState([])
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const tls = await toolsApi.list()
        if (!alive) return
        const arr = Array.isArray(tls) ? tls : []
        setToolsList(arr)
        setToolOptions(
          arr.map((t) => ({
            value: t.name,
            label: `${t.name || `工具 ${t.id}`}${t.enabled === false ? '（已禁用）' : ''}`,
          }))
        )
      } catch {
        // 加载失败时保留空列表，不影响其它节点配置
      }
      // 加载 LLM 配置列表
      try {
        const cfgs = await llmApi.list()
        if (!alive) return
        const arr = Array.isArray(cfgs) ? cfgs : []
        setLlmOptions(
          arr.map((c) => ({
            value: String(c.id),
            label: `${c.name || '未命名'} (${c.provider || '?'}/${c.model_name || '默认'})${c.is_default ? ' ★默认' : ''}`,
          }))
        )
      } catch {
        // 加载失败时保留空列表
      }
      // 加载智能体列表，供 ai_agent 节点选择（复用已创建智能体的完整配置）
      try {
        const ags = await agentsApi.list()
        if (!alive) return
        const arr = Array.isArray(ags) ? ags : []
        setAgentOptions(
          arr.map((a) => ({
            value: String(a.id),
            label: `${a.name || `智能体 ${a.id}`} (${(a.engine || 'hermes') === 'hermes' ? 'Hermes' : 'Legacy'})`,
          }))
        )
      } catch {
        // 加载失败时保留空列表
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null

  // 自动构造模拟输入数据：从上游节点的 output_variables 或默认值生成
  const buildMockInput = useCallback(
    (node) => {
      if (!node) return {}
      const upstream = getUpstreamNodes(node.id, nodes, edges)
      const input = {}
      upstream.forEach((n) => {
        const outputs = Array.isArray(n.data?.output_variables) ? n.data.output_variables : []
        if (outputs.length > 0) {
          const nodeOutput = {}
          outputs.forEach((v) => {
            const name = typeof v === 'string' ? v : v?.name
            if (name) nodeOutput[name] = null
          })
          input[n.id] = { output: nodeOutput }
        } else {
          // 回退：按节点类型给常用默认输出
          input[n.id] = { output: null }
        }
      })
      // 没有上游节点时提供默认 payload
      if (Object.keys(input).length === 0) {
        input.payload = { event: 'test', data: { key: 'value' } }
      }
      return input
    },
    [nodes, edges]
  )

  // 单节点试运行：弹出 JSON 输入弹窗 -> 调 POST /workflows/test-node -> 展示 output + logs
  const handleTestNode = async (inputData) => {
    setTestOpen(false)
    if (!selectedNode) return
    setRunning(true)
    const start = performance.now()
    try {
      // 传给后端的 node 对象只包含干净字段
      const nodePayload = {
        id: selectedNode.id,
        type: selectedNode.type,
        data: selectedNode.data,
      }
      const res = await workflowsApi.testNode(nodePayload, inputData)
      // 同时把日志灌入全局 runLogs，便于底部抽屉查看
      const logs = (res?.logs || []).map((l) => ({
        ...l,
        node_id: l.node_id || selectedNode.id,
        timestamp: l.timestamp || new Date().toISOString(),
      }))
      setRunLogs(logs)
      // 写入内嵌结果面板（status 用后端统一失败判定的结果，不再一律 success）
      setInlineResult({
        input: inputData,
        output: res?.output,
        logs,
        duration_ms: Math.round(performance.now() - start),
        status: res?.status || 'success',
        ts: new Date().toISOString(),
      })
      setInlineResultOpen(true)
    } catch (err) {
      setRunLogs([
        {
          level: 'error',
          node_id: selectedNode.id,
          message: `单节点试运行失败：${err.message || err}`,
          timestamp: new Date().toISOString(),
        },
      ])
      setInlineResult({
        input: inputData,
        output: null,
        logs: [],
        duration_ms: Math.round(performance.now() - start),
        status: 'error',
        error: err.message || String(err),
        ts: new Date().toISOString(),
      })
      setInlineResultOpen(true)
    } finally {
      setRunning(false)
    }
  }

  // 快速试运行：自动构造模拟输入，无需手动填写 JSON
  const handleQuickTest = () => {
    if (!selectedNode || running) return
    const mockInput = buildMockInput(selectedNode)
    handleTestNode(mockInput)
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex-1 min-w-0 overflow-y-auto overflow-x-hidden p-3">
        {!selectedNode ? (
          <div className="flex h-full min-h-[200px] flex-col items-center justify-center gap-2 px-4 text-center">
            <Settings className="h-8 w-8 text-muted-foreground" />
            <p className="text-xs text-muted-foreground">
              点击画布上的节点查看配置
            </p>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {/* 节点概要：节点名称直接显示（无框，点击可编辑），描述跟随下方（Dify 风格） */}
            <div className="rounded-md border border-border bg-muted p-3">
              <div className="flex items-center gap-2.5">
                <span
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md"
                  style={
                    getNodeDefinition(selectedNode.type)?.solid
                      ? { backgroundColor: getNodeDefinition(selectedNode.type)?.color || '#6366f1', color: '#ffffff' }
                      : {
                          backgroundColor: `${getNodeDefinition(selectedNode.type)?.color || '#6366f1'}22`,
                          color: getNodeDefinition(selectedNode.type)?.color || '#6366f1',
                        }
                  }
                >
                  {renderNodeIcon(getNodeDefinition(selectedNode.type)?.icon)}
                </span>
                <div className="min-w-0 flex-1">
                  <input
                    className="w-full bg-transparent text-sm font-semibold text-foreground outline-none placeholder:text-muted-foreground"
                    value={selectedNode.data?.label || ''}
                    onChange={(e) => updateNodeData(selectedNode.id, { label: e.target.value })}
                    placeholder={getNodeDefinition(selectedNode.type)?.label || ''}
                  />
                  <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    ID: {selectedNode.id} · {selectedNode.type}
                  </div>
                </div>
                <button
                  type="button"
                  title="试运行此节点"
                  onClick={handleQuickTest}
                  disabled={running}
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border text-muted-foreground transition hover:border-primary/60 hover:text-primary disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="mt-2">
                <TextInput
                  label="节点描述"
                  value={selectedNode.data?.description || ''}
                  onChange={(v) =>
                    updateNodeData(selectedNode.id, { description: v })
                  }
                  placeholder="可选，备注此节点的用途"
                />
              </div>
            </div>

            {/* 类型对应表单（含各节点专属的输入/输出变量说明）；key 保证切换节点时内部有 state 的组件重置 */}
            <div key={selectedNode.id} className="flex flex-col gap-3">
              {renderForm(selectedNode, updateNodeData, toolOptions, toolsList, llmOptions, agentOptions, workflowId)}
            </div>

            <NextStepSection node={selectedNode} />

            {/* 试运行此节点按钮 + 自定义输入入口 */}
            <div className="flex gap-1.5">
              <button
                type="button"
                onClick={handleQuickTest}
                disabled={running}
                className="flex flex-1 items-center justify-center gap-1.5 rounded-md border border-primary bg-primary/30 px-3 py-2 text-sm font-medium text-primary transition hover:bg-primary/60 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                {running ? '运行中…' : '试运行此节点'}
              </button>
              <button
                type="button"
                onClick={() => setTestOpen(true)}
                disabled={running}
                title="自定义输入 JSON 后试运行"
                className="rounded-md border border-border bg-secondary px-3 py-2 text-xs text-muted-foreground transition hover:bg-muted hover:text-primary disabled:cursor-not-allowed disabled:opacity-50"
              >
                自定义输入
              </button>
            </div>

            {/* 试运行结果可折叠面板 */}
            {inlineResult && (
              <div className="rounded-md border border-border bg-muted">
                <button
                  type="button"
                  onClick={() => setInlineResultOpen((o) => !o)}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-semibold text-foreground hover:bg-accent"
                >
                  <ChevronDown
                    className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform ${inlineResultOpen ? 'rotate-0' : '-rotate-90'}`}
                  />
                  <span>试运行结果</span>
                  <span
                    className={`ml-auto rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      inlineResult.status === 'success'
                        ? 'bg-success/15 text-success'
                        : 'bg-destructive/15 text-destructive'
                    }`}
                  >
                    {inlineResult.status === 'success' ? '成功' : '失败'}
                  </span>
                  <span className="text-[10px] text-muted-foreground">
                    {inlineResult.duration_ms}ms
                  </span>
                </button>
                {inlineResultOpen && (
                  <div className="flex flex-col gap-2 border-t border-border p-3">
                    {/* 输入 */}
                    <div>
                      <div className="mb-1 text-[11px] font-medium text-muted-foreground">输入</div>
                      <pre className="max-h-32 w-full overflow-auto rounded-md bg-background p-2 font-mono text-[11px] text-foreground ring-1 ring-border">
                        {JSON.stringify(inlineResult.input, null, 2)}
                      </pre>
                    </div>
                    {/* 输出 */}
                    <div>
                      <div className="mb-1 text-[11px] font-medium text-muted-foreground">输出</div>
                      {inlineResult.error ? (
                        <div className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-[11px] text-destructive">
                          {inlineResult.error}
                        </div>
                      ) : (
                        <pre className="max-h-48 w-full overflow-auto rounded-md bg-background p-2 font-mono text-[11px] text-foreground ring-1 ring-border">
                          {inlineResult.output == null
                            ? '(空)'
                            : typeof inlineResult.output === 'string'
                            ? inlineResult.output
                            : JSON.stringify(inlineResult.output, null, 2)}
                        </pre>
                      )}
                    </div>
                    {/* 日志 */}
                    {inlineResult.logs && inlineResult.logs.length > 0 && (
                      <div>
                        <div className="mb-1 text-[11px] font-medium text-muted-foreground">
                          日志（{inlineResult.logs.length} 条）
                        </div>
                        <div className="max-h-32 w-full overflow-auto rounded-md bg-background p-2 ring-1 ring-border">
                          {inlineResult.logs.map((log, idx) => (
                            <div key={idx} className="font-mono text-[11px]">
                              <span className={`mr-2 ${logLevelColor(log.level)}`}>
                                [{(log.level || 'info').toUpperCase()}]
                              </span>
                              <span className="text-muted-foreground">{log.message}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 底部删除按钮 */}
      {selectedNode && (
        <div className="shrink-0 border-t border-border p-3">
          <button
            type="button"
            onClick={() => removeNode(selectedNode.id)}
            className="w-full rounded-md border border-danger-800/60 bg-danger-900/20 px-3 py-2 text-sm font-medium text-destructive transition hover:bg-danger-900/40 hover:text-destructive"
          >
            删除节点
          </button>
        </div>
      )}

      {/* 单节点试运行输入弹窗 */}
      <JsonInputDialog
        open={testOpen}
        title={`试运行节点：${selectedNode ? selectedNode.id : ''} · 输入 input_data（JSON）`}
        defaultValue="{}"
        onClose={() => setTestOpen(false)}
        onSubmit={handleTestNode}
        submitText="开始运行"
      />

    </div>
  )
}

export default PropertyPanel
