import { memo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Handle, Position, NodeToolbar, NodeResizer } from 'reactflow'
import {
  Wrench, Pencil, Copy, Loader2, Play, X,
  Webhook, Shuffle, Globe, Bot, MessageSquare, Ban, Shield, Megaphone,
  User, Code2, Repeat, RefreshCw, CircleStop, LogOut,
  Clock, Radio, Hand, Hourglass, GitMerge, Box, ScanSearch, Braces,
  Variable, StickyNote, SquareStack, FileText, AlertTriangle, Plus,
} from 'lucide-react'
import { getNodeDefinition, nodeCatalog } from '../../constants/nodeCatalog'
import NodeLibrary from '../NodeLibrary'
import { useWorkflowStore } from '../../store/workflowStore'
import { workflows as workflowsApi } from '../../api/client'
import { Modal } from '../Dialog'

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
  Wrench, User, Code2, Repeat, RefreshCw, CircleStop, LogOut,
  Clock, Radio, Hand, Hourglass, GitMerge, Box, ScanSearch, Braces,
  Variable, StickyNote, SquareStack, FileText,
}

// 根据 icon 字段渲染 lucide 图标，未命中时回退到 Wrench
function renderNodeIcon(iconName, className = 'h-4 w-4') {
  const Icon = ICON_MAP[iconName] || Wrench
  return <Icon className={className} />
}

// 迭代容器内不允许作为子节点的类型（触发器/便签等）
// 迭代/循环允许嵌套：内层容器同样自带起始点和「+」，否则嵌套进去就是空壳
const CHILD_EXCLUDED_TYPES = [
  'parallel', 'group', 'annotation',
  'webhook_trigger', 'manual_trigger', 'schedule_trigger', 'event_trigger',
  'start', 'end',
]

// 迭代容器起始入口节点：蓝色圆点 + 悬停显示「+」按钮 + 节点选择菜单
function IterationStartNode({ id, parentId }) {
  const [showAdd, setShowAdd] = useState(false)
  const [showMenu, setShowMenu] = useState(false)
  const [menuPos, setMenuPos] = useState({ x: 0, y: 0 })
  const addChildNode = useWorkflowStore((s) => s.addChildNode)
  const nodes = useWorkflowStore((s) => s.nodes)
  // 容器 id：优先用传入的 parentId，否则按起始点自身反查（ReactFlow 某些场景不传 parentId prop）
  const containerId = parentId ?? nodes.find((n) => n.id === id)?.parentId
  const selectableChildren = nodeCatalog.filter(
    (def) => !CHILD_EXCLUDED_TYPES.includes(def.type)
  )

  const openMenu = (e) => {
    e.stopPropagation()
    const rect = e.currentTarget.getBoundingClientRect()
    setMenuPos({ x: rect.right + 8, y: rect.top })
    setShowMenu(true)
  }

  return (
    <>
      <div
        className="relative"
        style={{ width: 56, height: 56 }}
        onMouseEnter={() => setShowAdd(true)}
        onMouseLeave={() => setShowAdd(false)}
      >
        {/* 蓝色圆点起始点（左下） */}
        <div
          className="absolute bottom-3 left-3 flex h-9 w-9 items-center justify-center rounded-full"
          style={{ background: '#2154ff' }}
        >
          <Play className="h-4 w-4 text-white" />
          <Handle
            type="source"
            position={Position.Right}
            style={{ background: '#2154ff', width: 8, height: 8 }}
          />
        </div>
        {/* 「+」添加节点按钮 */}
        {showAdd && (
          <button
            type="button"
            title="添加节点"
            onClick={openMenu}
            className="absolute right-0 top-0 z-20 flex h-6 w-6 items-center justify-center rounded-full bg-blue-500 text-white shadow hover:bg-blue-600"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      {/* 子节点选择菜单：复用 NodeLibrary（与左侧节点库完全一致），portal 到 body 可独立滚动 */}
      {showMenu &&
        createPortal(
          <div className="fixed inset-0 z-[1000]" onClick={() => setShowMenu(false)}>
            <div
              className="absolute max-h-[70vh] w-64 overflow-y-auto rounded-md border border-border bg-card shadow-xl"
              style={{ left: menuPos.x, top: menuPos.y }}
              onClick={(e) => e.stopPropagation()}
            >
              <NodeLibrary
                onPick={(type) => {
                  addChildNode(containerId, type)
                  setShowMenu(false)
                }}
              />
            </div>
          </div>,
          document.body
        )}
    </>
  )
}

// 根据节点类型与 data 生成简要摘要
function getSummary(type, data) {
  switch (type) {
    case 'webhook_trigger':
      return `${data?.method || 'POST'} · ${data?.content_type || 'application/json'}`
    case 'schedule_trigger':
      return `${data?.cron || '未配置 Cron'} · ${data?.timezone || 'Asia/Shanghai'}`
    case 'event_trigger':
      return `${data?.event_source || 'alert'} · ${data?.event_type || '*'}`
    case 'manual_trigger':
      return `${data?.entry_form?.length || 0} 个表单字段`
    case 'condition_branch': {
      if (data?.mode === 'switch') {
        return `SWITCH · ${data?.cases?.length || 0} 个分支`
      }
      const n = data?.conditions?.length || 0
      return `IF · ${n} 个条件 (${data?.logic || 'AND'})`
    }
    case 'loop':
      return data?.loop_mode === 'while'
        ? `WHILE · ${data?.loop_condition || '未配置条件'}`
        : `COUNT · ${data?.count || 1} 次`
    case 'iteration':
      return `遍历 · ${data?.data_source || 'input'} 源`
    case 'wait':
      return data?.wait_mode === 'until'
        ? `等待至 ${data?.until_time || '未配置'}`
        : `等待 ${data?.duration || 60} 秒`
    case 'parallel':
      return `${data?.branches || 2} 个分支${data?.wait_all ? '（等待全部）' : '（任一完成）'}`
    case 'sub_workflow':
      return `子流程 #${data?.sub_workflow_id || '未选择'}`
    case 'http_request':
      return `${data?.method || 'GET'}  ${data?.url ? data.url : '未配置 URL'}`
    case 'ai_agent':
      return `${data?.agent_id ? '智能体 #' + data.agent_id : '未配置智能体'} · 工具 ${data?.enabled_tools?.length || 0}`
    case 'llm':
      return `${data?.model || '未配置模型'} · temp ${data?.temperature ?? 0.7}`
    case 'intent_recognition':
      return `${data?.intents?.length || 0} 个意图 · 兜底 ${data?.fallback_intent || 'unknown'}`
    case 'json_parse':
      return `解析 · ${data?.extract_fields?.length || 0} 个字段`
    case 'variable_assign':
      return `${data?.assignments?.length || 0} 个赋值`
    case 'block_ip':
      return `${data?.action === 'unblock' ? '解封' : '封禁'} ${data?.target_ip || '{{src_ip}}'} · ${data?.value || 24}${data?.unit || 'h'}`
    case 'device_action':
      return `设备 #${data?.device_id || '?'} · 动作 #${data?.action_id || '?'}`
    case 'send_notification':
      return `${data?.channel || 'email'} · ${data?.severity || 'warning'}`
    case 'tool':
      return `工具: ${data?.tool_name || '未选择'}`
    case 'human_review':
      return `${data?.title || '人工审批工单'}`
    case 'ticket_create':
      return `${data?.priority || 'medium'} · ${data?.title || '未命名工单'}`
    case 'code_execute':
      return `${data?.language || 'python'} · ${data?.code ? data.code.split('\n')[0].slice(0, 40) : '未配置代码'}`
    case 'annotation':
      return ''
    case 'group':
      return ''
    case 'end':
      return `结束 · ${data?.end_type || 'success'}`
    default:
      return ''
  }
}

// 检查节点是否缺少必填配置：返回 true 表示「未配置」需要显示警告角标
function isRequiredMissing(type, data) {
  const d = data || {}
  switch (type) {
    case 'http_request':
      return !d.url
    case 'ai_agent':
      return !d.agent_id
    case 'llm':
      return !d.model && !d.model_config_id
    case 'tool':
      return !d.tool_name
    case 'device_action':
      return !d.device_id || !d.action_id
    case 'sub_workflow':
      return !d.sub_workflow_id
    case 'webhook_trigger':
      return !d.method
    case 'send_notification':
      return !d.recipients && !d.webhook_url
    case 'code_execute':
      return !d.code
    case 'ticket_create':
      return !d.title
    case 'human_review':
      return !(d.approvers && d.approvers.length)
    case 'intent_recognition':
      return !(d.intents && d.intents.length)
    case 'json_parse':
      return !d.source
    default:
      return false
  }
}

// 条件分支的多出口 handle；end 节点无出口 handle
function BranchHandles({ type, data }) {
  // end 节点不渲染出口，标识流程终止
  if (type === 'end') {
    return null
  }
  if (type !== 'condition_branch') {
    return (
      <Handle
        type="source"
        position={Position.Right}
        style={{ background: '#06b6d4', width: 10, height: 10 }}
      />
    )
  }

  // 收集出口列表：[{ id, label }]
  // id 用稳定索引（br_0, br_1...），避免 label 重复或变更导致 Handle ID 冲突
  let outputs = []
  if (data?.mode === 'switch') {
    outputs = (data?.cases || []).map((c, i) => ({ id: `br_${i}`, label: c.label || `分支${i + 1}` }))
    outputs.push({ id: 'default', label: '默认' })
  } else {
    outputs = [
      { id: 'true', label: data?.true_label || '是' },
      { id: 'false', label: data?.false_label || '否' },
    ]
  }

  // 多个 handle 垂直排列在右侧；自适应间距确保不溢出节点边界
  const n = outputs.length
  const maxGap = n > 4 ? Math.min(22, 80 / (n - 1)) : 26
  const start = 50 - ((n - 1) * maxGap) / 2
  return (
    <>
      {outputs.map((o, i) => (
        <div
          key={o.id}
          className="absolute right-0 flex items-center"
          style={{ top: `${start + i * maxGap}%`, transform: 'translateY(-50%)', zIndex: 20 }}
        >
          <span className="mr-1 rounded bg-card px-1 text-xs text-foreground">
            {o.label}
          </span>
          <Handle
            type="source"
            position={Position.Right}
            id={o.id}
            style={{ background: '#06b6d4', width: 10, height: 10 }}
          />
        </div>
      ))}
    </>
  )
}

// 节点 hover 工具栏按钮样式
const toolbarBtnCls =
  'flex items-center gap-1 rounded px-2 py-1 text-xs font-medium transition whitespace-nowrap'

// 未配置警告角标
function ConfigWarningBadge() {
  return (
    <div
      className="absolute -right-1.5 -top-1.5 z-20 flex h-5 w-5 items-center justify-center rounded-full bg-destructive text-destructive-foreground shadow-md ring-2 ring-card"
      title="该节点缺少必填配置，请在右侧属性面板补全"
    >
      <AlertTriangle className="h-3 w-3" />
    </div>
  )
}

function CustomNode({ id, type, data, selected, width, height, parentId }) {
  const def = getNodeDefinition(type)
  // 从 store 获取节点操作 actions（函数引用稳定，不会导致额外重渲染）
  const duplicateNode = useWorkflowStore((s) => s.duplicateNode)
  const removeNode = useWorkflowStore((s) => s.removeNode)
  const setSelectedNode = useWorkflowStore((s) => s.setSelectedNode)
  // 节点级运行状态：idle / running / success / failed / skipped
  const runStatus = useWorkflowStore((s) => s.nodeRunStatus[id]) || 'idle'
  // 容器节点是否有子节点（用于显示空态提示）
  const hasChildren = useWorkflowStore((s) => s.nodes.some((n) => n.parentId === id))
  // ReactFlow 的 parentId prop 有时不传，从 store 兜底查询当前节点的父容器
  const actualParentId = parentId ?? useWorkflowStore((s) => s.nodes.find((n) => n.id === id)?.parentId)
  // 当前节点在 store 里的完整数据（容器用它读取动态 width/height）
  const selfNode = useWorkflowStore((s) => s.nodes.find((n) => n.id === id))

  // 单节点运行状态
  const [running, setRunning] = useState(false)
  const [runResult, setRunResult] = useState(null)
  const [resultOpen, setResultOpen] = useState(false)

  if (!def) {
    // 迭代容器起始入口节点：不在 nodeCatalog 中，单独渲染为蓝色圆点（子流程起点）
    if (type === 'iteration-start') {
      return <IterationStartNode id={id} parentId={actualParentId} />
    }
    return null
  }

  const accent = def.color
  const missingRequired = isRequiredMissing(type, data)

  // 根据运行状态计算边框颜色：运行中(青色脉冲) / 成功(绿色) / 失败(红色)，优先级高于选中态
  let borderColor
  let boxShadow
  if (runStatus === 'running') {
    borderColor = 'oklch(var(--info))'
    boxShadow = `0 0 0 2px oklch(var(--info) / 0.4)`
  } else if (runStatus === 'success') {
    borderColor = 'oklch(var(--success))'
    boxShadow = `0 0 0 2px oklch(var(--success) / 0.35)`
  } else if (runStatus === 'failed') {
    borderColor = 'oklch(var(--destructive))'
    boxShadow = `0 0 0 2px oklch(var(--destructive) / 0.35)`
  } else if (selected) {
    borderColor = accent
    boxShadow = `0 0 0 2px ${accent}40`
  } else {
    borderColor = '#374151'
    boxShadow = '0 4px 12px rgba(0,0,0,0.4)'
  }

  // 运行此步骤：调用后端 POST /test-node
  const handleRunNode = async () => {
    setRunning(true)
    setRunResult(null)
    try {
      const res = await workflowsApi.testNode(
        { id, type, data },
        data?.test_input || {}
      )
      setRunResult(res)
      setResultOpen(true)
    } catch (err) {
      setRunResult({
        output: { error: err.message || String(err) },
        logs: [{ node_id: id, level: 'error', message: err.message || String(err) }],
      })
      setResultOpen(true)
    } finally {
      setRunning(false)
    }
  }

  // ============ 注释便签：黄色便签风格，无连接点 ============
  if (type === 'annotation') {
    const noteColor = data?.color || accent
    return (
      <div
        className="relative rounded-md shadow-lg"
        style={{
          minWidth: 180,
          maxWidth: 280,
          background: noteColor,
          borderColor: selected ? 'oklch(var(--ring))' : 'transparent',
          borderWidth: 2,
          borderStyle: 'solid',
          color: '#1f2937',
        }}
      >
        {missingRequired && <ConfigWarningBadge />}
        <div className="px-3 py-2.5">
          {data?.label && (
            <div className="mb-1 text-sm font-semibold leading-tight">
              {data.label}
            </div>
          )}
          <div className="whitespace-pre-wrap break-words text-xs leading-relaxed">
            {data?.content || '在此输入注释内容…'}
          </div>
        </div>
      </div>
    )
  }

  // ============ 分组容器：半透明背景，可承载其它节点 ============
  if (type === 'group') {
    const groupColor = data?.group_color || accent
    return (
      <div
        className="relative rounded-lg"
        style={{
          minWidth: 320,
          minHeight: 200,
          width: 360,
          height: 240,
          background: `${groupColor}18`,
          border: `2px dashed ${selected ? 'oklch(var(--ring))' : groupColor}`,
          boxShadow: selected ? `0 0 0 2px ${groupColor}40` : 'none',
        }}
      >
        {missingRequired && <ConfigWarningBadge />}
        {/* 分组标题栏 */}
        <div
          className="flex items-center gap-1.5 rounded-t-md px-3 py-1.5 text-xs font-semibold"
          style={{ background: `${groupColor}33`, color: 'oklch(var(--foreground))' }}
        >
          {renderNodeIcon(def.icon, 'h-3.5 w-3.5')}
          <span className="truncate">{data?.group_title || '阶段分组'}</span>
        </div>
      </div>
    )
  }

  const summary = getSummary(type, data)

  // ============ 迭代/循环容器：大框，子节点通过 parentId 画在内部 ============
  if (type === 'iteration' || type === 'loop') {
    return (
      <div
        className="relative rounded-lg"
        style={{
          width: (selfNode?.width || 920),
          height: (selfNode?.height || 336),
          pointerEvents: 'none',
          background: `${accent}10`,
          border: `2px solid ${selected ? accent : `${accent}66`}`,
          boxShadow: selected ? `0 0 0 2px ${accent}40` : 'none',
        }}
      >
        {/* 入口（左）/ 出口（右）连接点 */}
        <Handle type="target" position={Position.Left} style={{ background: accent, width: 10, height: 10 }} />
        <Handle type="source" position={Position.Right} style={{ background: accent, width: 10, height: 10 }} />

        {/* 标题栏 */}
        <div
          className="flex items-center gap-2 rounded-t-md px-3 py-2 text-xs font-semibold"
          style={{ background: `${accent}33`, color: 'oklch(var(--foreground))', pointerEvents: 'auto' }}
        >
          {renderNodeIcon(def.icon, 'h-3.5 w-3.5')}
          <span className="truncate">{data?.label || def.label}</span>
          <span className="ml-auto rounded bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground">
            {type === 'iteration' ? '迭代' : '循环'}
          </span>
        </div>

        {/* 配置摘要 */}
        {summary && (
          <div className="mx-3 mt-2 truncate rounded bg-card px-2 py-1 text-xs text-foreground">
            {summary}
          </div>
        )}

        {/* 空态提示（有子节点时被子节点覆盖） */}
        {!hasChildren && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-xs text-muted-foreground/50">
            拖入子节点
          </div>
        )}
      </div>
    )
  }

  return (
    <>
      {/* hover 工具栏：鼠标移入节点时显示 */}
      <NodeToolbar position={Position.Top} offset={8}>
        <div className="flex items-center gap-0.5 rounded-md border border-border bg-card p-1 shadow-xl backdrop-blur">
          <button
            type="button"
            onClick={handleRunNode}
            disabled={running}
            title="运行此步骤（单节点测试）"
            className={`${toolbarBtnCls} text-success-300 hover:bg-success-900/40 disabled:opacity-50`}
          >
            {running ? <Loader2 className="h-3 w-3 animate-spin" /> : <Play className="h-3 w-3" />} 运行
          </button>
          <button
            type="button"
            onClick={() => setSelectedNode(id)}
            title="更改节点（打开属性面板）"
            className={`${toolbarBtnCls} text-primary hover:bg-primary/40`}
          >
            <Pencil className="h-3 w-3" /> 更改
          </button>
          <button
            type="button"
            onClick={() => duplicateNode(id)}
            title="复制节点"
            className={`${toolbarBtnCls} text-primary hover:bg-primary/40`}
          >
            <Copy className="h-3 w-3" /> 复制
          </button>
          <button
            type="button"
            onClick={() => removeNode(id)}
            title="删除节点"
            className={`${toolbarBtnCls} text-destructive hover:bg-danger-900/40`}
          >
            <X className="h-3 w-3" /> 删除
          </button>
        </div>
      </NodeToolbar>

      <div
        className="relative rounded-lg bg-secondary text-foreground shadow-lg w-full"
        style={{
          minWidth: 220,
          maxWidth: 280,
          borderWidth: 2,
          borderStyle: 'solid',
          borderColor,
          boxShadow,
        }}
      >
        {/* 未配置警告角标 */}
        {missingRequired && <ConfigWarningBadge />}

        {/* 左侧入口连接点 */}
        <Handle
          type="target"
          position={Position.Left}
          style={{ background: accent, width: 10, height: 10 }}
        />

        {/* 顶部彩条（类型标识色） */}
        <div
          className="h-1 w-full rounded-t-lg"
          style={{ background: accent }}
        />

        <div className="px-3 py-2.5">
          <div className="flex items-center gap-2.5">
            {/* 图标徽章 */}
            <div
              className="flex shrink-0 items-center justify-center rounded-md h-8 w-8"
              style={def.solid ? { background: accent, color: '#ffffff' } : { background: `${accent}22`, color: accent }}
            >
              {renderNodeIcon(def.icon)}
            </div>
            {/* 节点名称：优先显示用户自定义 label，回退到类型默认 label */}
            <div className="min-w-0 flex-1">
              <div className="truncate font-semibold leading-tight text-sm">
                {data?.label || def.label}
              </div>
              <div className="truncate text-xs text-muted-foreground leading-tight">
                {type}
                <span className="ml-1 text-muted-foreground">· 双击改名</span>
              </div>
            </div>
          </div>

          {/* 用户自定义描述（若有） */}
          {data?.description && (
            <div
              className="mt-1.5 truncate text-xs italic text-muted-foreground"
              title={data.description}
            >
              {data.description}
            </div>
          )}

          {/* 关键字段摘要 */}
          {summary && (
            <div
              className="mt-2 truncate rounded bg-card px-2 py-1 text-xs text-foreground"
              title={summary}
            >
              {summary}
            </div>
          )}
        </div>

        {/* 右侧出口连接点（条件分支为多出口） */}
        <BranchHandles type={type} data={data} />
      </div>

      {/* 单节点运行结果弹窗 */}
      <Modal
        open={resultOpen}
        title={`节点运行结果：${data?.label || def.label}`}
        onClose={() => setResultOpen(false)}
        maxWidth="max-w-2xl"
        footer={
          <button
            type="button"
            onClick={() => setResultOpen(false)}
            className="rounded-md bg-primary px-4 py-1.5 text-sm font-medium text-foreground hover:bg-primary"
          >
            关闭
          </button>
        }
      >
        <div className="flex flex-col gap-3">
          {/* 运行状态：与后端统一失败判定一致（error 字典 / HTTP>=400 / sent=false → failed） */}
          <div
            className={`inline-flex w-fit items-center rounded px-2 py-0.5 text-xs font-medium ${
              runResult?.status === 'failed'
                ? 'bg-destructive/10 text-destructive'
                : 'bg-emerald-500/10 text-success-300'
            }`}
          >
            {runResult?.status === 'failed' ? '运行失败（详见输出与日志）' : '运行成功'}
          </div>
          {/* 输出 */}
          <div>
            <div className="mb-1 text-xs font-medium text-muted-foreground">输出（output）</div>
            <pre className="max-h-60 overflow-auto rounded-md bg-background p-3 text-xs text-success-300 ring-1 ring-gray-800">
              {runResult?.output
                ? JSON.stringify(runResult.output, null, 2)
                : '(空)'}
            </pre>
          </div>
          {/* 日志 */}
          <div>
            <div className="mb-1 text-xs font-medium text-muted-foreground">
              日志（{(runResult?.logs || []).length} 条）
            </div>
            <div className="max-h-48 overflow-auto rounded-md bg-background p-2 ring-1 ring-gray-800">
              {(runResult?.logs || []).length === 0 ? (
                <div className="text-xs text-muted-foreground">暂无日志</div>
              ) : (
                <div className="flex flex-col gap-1">
                  {runResult.logs.map((l, i) => (
                    <div key={i} className="text-xs">
                      <span
                        className={`mr-2 font-mono ${
                          l.level === 'error'
                            ? 'text-destructive'
                            : l.level === 'warn'
                            ? 'text-warning-400'
                            : 'text-muted-foreground'
                        }`}
                      >
                        [{l.level}]
                      </span>
                      <span className="text-foreground">{l.message}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </Modal>
    </>
  )
}

export default memo(CustomNode)
