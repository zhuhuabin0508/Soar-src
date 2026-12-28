import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import ReactFlow, {
  ReactFlowProvider,
  Background,
  Controls,
  MiniMap,
  useReactFlow,
} from 'reactflow'
import {
  Maximize2, Maximize, Minimize2, GitBranch, Sparkles,
  Copy, Trash2, Pencil, Play, Loader2,
} from 'lucide-react'
import { useWorkflowStore } from '../store/workflowStore'
import { nodeTypes } from './nodes/nodeTypes'
import { getNodeDefinition } from '../constants/nodeCatalog'
import { workflows as workflowsApi } from '../api/client'
import { toast } from '../store/toastStore'
import { Modal } from './Dialog'

// 双击节点快捷改名弹窗
function RenameNodeModal({ open, node, onClose, onConfirm }) {
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')

  const def = node ? getNodeDefinition(node.type) : null

  // 弹窗打开/目标节点变化时，同步初始值为当前节点的 label / description
  useEffect(() => {
    if (open && node) {
      setName(node.data?.label || '')
      setDesc(node.data?.description || '')
    }
  }, [open, node])

  if (!open || !node) return null

  return (
    <Modal
      open={open}
      title={`编辑节点：${def?.label || node.type}`}
      onClose={onClose}
      maxWidth="max-w-md"
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="btn-secondary btn-sm"
          >
            取消
          </button>
          <button
            type="button"
            onClick={() => onConfirm(name, desc)}
            className="btn-primary btn-sm"
          >
            确定
          </button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <div>
          <label className="mb-1 block text-xs font-medium text-muted-foreground">
            节点名称
          </label>
          <input
            className="w-full rounded-md border border-border bg-secondary px-2.5 py-1.5 text-sm text-foreground outline-none focus:border-primary focus:ring-1 focus:ring-primary"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={`默认：${def?.label || ''}`}
            autoFocus
          />
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-muted-foreground">
            节点描述
          </label>
          <input
            className="w-full rounded-md border border-border bg-secondary px-2.5 py-1.5 text-sm text-foreground outline-none focus:border-primary focus:ring-1 focus:ring-primary"
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            placeholder="可选，备注此节点的用途"
          />
        </div>
      </div>
    </Modal>
  )
}

// 浮动工具栏按钮
function ToolBtn({ title, onClick, disabled, children }) {
  return (
    <button
      type="button"
      title={title}
      onClick={onClick}
      disabled={disabled}
      className="flex h-7 w-7 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
    >
      {children}
    </button>
  )
}

// 右键节点上下文菜单
function ContextMenu({ menu, onClose, onCopy, onDelete, onEdit, onRun, running }) {
  if (!menu) return null
  const { x, y, node } = menu
  // 简单的边界吸附，避免菜单溢出右下视口
  const left = Math.min(x, window.innerWidth - 180)
  const top = Math.min(y, window.innerHeight - 180)
  const def = getNodeDefinition(node?.type)
  const itemCls =
    'flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-xs text-foreground transition hover:bg-accent'
  return (
    <>
      {/* 透明遮罩：点击/右键外部关闭菜单 */}
      <div
        className="fixed inset-0 z-40"
        onClick={onClose}
        onContextMenu={(e) => {
          e.preventDefault()
          onClose()
        }}
      />
      <div
        className="fixed z-50 min-w-[168px] rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-xl"
        style={{ left, top }}
      >
        <div className="mb-1 truncate border-b border-border px-2.5 pb-1.5 pt-1 text-[11px] text-muted-foreground">
          {def?.label || node?.type}
        </div>
        <button
          type="button"
          onClick={() => onRun(node)}
          className={`${itemCls} text-success`}
        >
          {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
          试运行到此节点
        </button>
        <button type="button" onClick={() => onEdit(node)} className={itemCls}>
          <Pencil className="h-3.5 w-3.5 text-primary" />
          编辑
        </button>
        <button type="button" onClick={() => onCopy(node)} className={itemCls}>
          <Copy className="h-3.5 w-3.5 text-primary" />
          复制
        </button>
        <button
          type="button"
          onClick={() => onDelete(node)}
          className={`${itemCls} text-destructive hover:bg-destructive/10`}
        >
          <Trash2 className="h-3.5 w-3.5" />
          删除
        </button>
      </div>
    </>
  )
}

// 画布内部组件：需要位于 ReactFlowProvider 内部以使用 useReactFlow
function FlowCanvasInner({ isFullscreen = false, onToggleFullscreen }) {
  const navigate = useNavigate()
  const { screenToFlowPosition, fitView } = useReactFlow()

  const nodes = useWorkflowStore((s) => s.nodes)
  const edges = useWorkflowStore((s) => s.edges)
  const nodeRunStatus = useWorkflowStore((s) => s.nodeRunStatus)
  const selectedNodeIds = useWorkflowStore((s) => s.selectedNodeIds)
  const onNodesChange = useWorkflowStore((s) => s.onNodesChange)
  const onEdgesChange = useWorkflowStore((s) => s.onEdgesChange)
  const onConnect = useWorkflowStore((s) => s.onConnect)
  const addNode = useWorkflowStore((s) => s.addNode)
  const setSelectedNode = useWorkflowStore((s) => s.setSelectedNode)
  const setSelectedNodes = useWorkflowStore((s) => s.setSelectedNodes)
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const reparentNode = useWorkflowStore((s) => s.reparentNode)
  // 多选 / 批量删除
  const removeNodes = useWorkflowStore((s) => s.removeNodes)
  const removeNode = useWorkflowStore((s) => s.removeNode)
  const duplicateNode = useWorkflowStore((s) => s.duplicateNode)
  // 撤销 / 重做 / 自动布局
  const undo = useWorkflowStore((s) => s.undo)
  const redo = useWorkflowStore((s) => s.redo)
  // 节点运行状态
  const setNodeRunStatus = useWorkflowStore((s) => s.setNodeRunStatus)

  // 双击改名弹窗状态
  const [renameTarget, setRenameTarget] = useState(null)
  // 右键菜单状态：{ x, y, node } | null
  const [ctxMenu, setCtxMenu] = useState(null)
  // 右键「试运行」中的节点 id
  const [runTargetId, setRunTargetId] = useState(null)
  // 全屏状态
  const wrapRef = useRef(null)

  // ============ 派生：节点附加状态 className / zIndex ============
  const displayNodes = useMemo(() => {
    return nodes.map((n) => {
      const status = nodeRunStatus[n.id]
      const extraClass = status === 'running' ? 'node-running' : ''
      const className = [n.className, extraClass].filter(Boolean).join(' ') || undefined
      // group / 迭代 / 循环节点作为背景容器置底，其它节点抬升一档以便覆盖在容器之上
      const isContainer = n.type === 'group' || n.type === 'iteration' || n.type === 'loop'
      const zIndex = isContainer ? 0 : n.zIndex ?? 10
      // 容器 wrapper 不拦截点击，让内部连线可被选中（标题栏在 CustomNode 内已设 pointerEvents:auto）
      const style = isContainer ? { ...(n.style || {}), pointerEvents: 'none' } : n.style
      if (className || zIndex !== n.zIndex || style) {
        return { ...n, className, zIndex, style }
      }
      return n
    })
  }, [nodes, nodeRunStatus])

  // ============ 派生：条件分支输出连线自动加标签 ============
  // 从 condition_branch 节点出来的边，根据 sourceHandle 解析实际分支标签
  const nodeMap = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes])
  const displayEdges = useMemo(() => {
    return edges.map((e) => {
      const src = nodeMap.get(e.source)
      const tgt = nodeMap.get(e.target)
      // 容器内边：两端节点同属一个父容器，抬升层级并增大可点击区域，避免被容器/子节点遮挡而无法选中
      const inContainer = Boolean(src?.parentId || tgt?.parentId)
      const containerProps = inContainer ? { zIndex: 20, interactionWidth: 40 } : {}
      if (src?.type === 'condition_branch' && e.sourceHandle) {
        // 从 sourceHandle ID 解析实际显示标签
        let branchLabel = e.label
        if (!branchLabel) {
          if (e.sourceHandle === 'default') {
            branchLabel = '默认'
          } else if (e.sourceHandle === 'true') {
            branchLabel = src.data?.true_label || '是'
          } else if (e.sourceHandle === 'false') {
            branchLabel = src.data?.false_label || '否'
          } else if (e.sourceHandle.startsWith('br_')) {
            const idx = parseInt(e.sourceHandle.slice(3), 10)
            const cases = src.data?.cases || []
            branchLabel = cases[idx]?.label || `分支${idx + 1}`
          } else {
            branchLabel = e.sourceHandle
          }
        }
        return {
          ...e,
          ...containerProps,
          label: branchLabel,
          labelStyle: { fontSize: 11, fill: '#fff', fontWeight: 600 },
          labelBgStyle: { fill: '#6366f1' },
          labelBgPadding: [6, 3],
          labelBgBorderRadius: 4,
        }
      }
      return inContainer ? { ...e, ...containerProps } : e
    })
  }, [edges, nodeMap])

  // 选中的连线 id（用 ref 暂存，避免额外渲染；快捷键删除时读取）
  const selectedEdgeIdsRef = useRef([])
  // 拖动起点（用于区分「纯点击」与真实拖动）
  const dragStartRef = useRef(null)

  // ============ 选中变化：同步多选集合到 store ============
  const onSelectionChange = useCallback(
    ({ nodes: selNodes, edges: selEdges }) => {
      // iteration-start 起始点不参与选中，避免打开属性面板（但保留鼠标交互）
      setSelectedNodes(selNodes.filter((n) => n.type !== 'iteration-start').map((n) => n.id))
      selectedEdgeIdsRef.current = (selEdges || []).map((e) => e.id)
    },
    [setSelectedNodes]
  )

  // 拖拽悬停：允许 drop
  const onDragOver = useCallback((e) => {
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
  }, [])

  // 放下：读取节点类型，计算落点坐标并创建节点
  // 对 tool 类型，额外读取工具名并注入到节点 data
  const onDrop = useCallback(
    (e) => {
      e.preventDefault()
      const type = e.dataTransfer.getData('application/reactflow')
      if (!type) return
      let position = screenToFlowPosition({ x: e.clientX, y: e.clientY })
      // 手动判断落点是否在容器节点（迭代/循环）内，命中则把坐标转为相对容器的坐标
      let parentId = null
      for (const n of nodes) {
        if (n.type !== 'iteration' && n.type !== 'loop') continue
        const w = n.width || n.measured?.width || 480
        const h = n.height || n.measured?.height || 280
        if (
          position.x >= n.position.x &&
          position.x <= n.position.x + w &&
          position.y >= n.position.y &&
          position.y <= n.position.y + h
        ) {
          parentId = n.id
          const relX = position.x - n.position.x
          const relY = position.y - n.position.y
          const hasChildren = nodes.some((c) => c.parentId === n.id)
          // 空容器：子节点落在内边距处；非空：自由放置但避免负坐标
          position = hasChildren
            ? { x: Math.max(0, relX), y: Math.max(0, relY) }
            : { x: 40, y: 40 }
          break
        }
      }
      if (type === 'tool') {
        const toolName = e.dataTransfer.getData('application/reactflow-tool-name')
        addNode(type, position, toolName ? { tool_name: toolName } : null, parentId)
      } else {
        addNode(type, position, null, parentId)
      }
    },
    [screenToFlowPosition, addNode, nodes]
  )

  // 双击节点：打开快捷改名弹窗
  const onNodeDoubleClick = useCallback((_, node) => {
    setSelectedNode(node.id)
    setRenameTarget(node)
  }, [setSelectedNode])

  // 确认改名
  const handleRenameConfirm = (name, desc) => {
    if (renameTarget) {
      updateNodeData(renameTarget.id, { label: name, description: desc })
    }
    setRenameTarget(null)
  }

  // 拖动开始：记录节点绝对坐标（mouse down 也会触发，点击后坐标不变）
  const onNodeDragStart = useCallback((_, node) => {
    const p = node.positionAbsolute || node.position || { x: 0, y: 0 }
    dragStartRef.current = { id: node.id, x: p.x, y: p.y }
  }, [])

  // 拖动结束：按中心点判定落入哪个容器，决定挂到容器内还是移出到顶层
  const onNodeDragStop = useCallback((_, node) => {
    if (!node) return
    // 纯点击（无位移）不触发重挂载：否则点一下容器内子节点就可能被误判
    // 「移出容器」，既置脏「未发布更改」又破坏 parentId 结构
    const start = dragStartRef.current
    const cur = node.positionAbsolute || node.position || { x: 0, y: 0 }
    if (
      start &&
      start.id === node.id &&
      Math.abs(start.x - cur.x) < 1 &&
      Math.abs(start.y - cur.y) < 1
    ) {
      return
    }
    const t = node.type
    // 容器自身与起始点不参与重挂载
    if (t === 'iteration' || t === 'loop' || t === 'iteration-start') return
    const allNodes = useWorkflowStore.getState().nodes
    const absOf = (n) => n.positionAbsolute || n.position || { x: 0, y: 0 }
    const abs = absOf(node)
    const nodeW = node.width || node.measured?.width || 200
    const nodeH = node.height || node.measured?.height || 100
    const cx = abs.x + nodeW / 2
    const cy = abs.y + nodeH / 2
    // 命中的容器取面积最小的那个（支持嵌套时取最内层）
    let target = null
    let bestArea = Infinity
    for (const n of allNodes) {
      if (n.type !== 'iteration' && n.type !== 'loop') continue
      if (n.id === node.id) continue
      const p = absOf(n)
      const w = n.width || n.measured?.width || 480
      const h = n.height || n.measured?.height || 280
      if (cx >= p.x && cx <= p.x + w && cy >= p.y && cy <= p.y + h) {
        const area = w * h
        if (area < bestArea) {
          bestArea = area
          target = n
        }
      }
    }
    const newParentId = target ? target.id : null
    const curParentId = node.parentId || null
    if (newParentId === curParentId) return
    let newPos
    if (target) {
      // 子节点坐标相对父容器
      const tp = absOf(target)
      newPos = { x: Math.max(8, abs.x - tp.x), y: Math.max(8, abs.y - tp.y) }
    } else {
      newPos = { x: abs.x, y: abs.y }
    }
    reparentNode(node.id, newParentId, newPos)
  }, [reparentNode])

  // 右键节点：弹出上下文菜单
  const onNodeContextMenu = useCallback(
    (e, node) => {
      e.preventDefault()
      setSelectedNode(node.id)
      setCtxMenu({ x: e.clientX, y: e.clientY, node })
    },
    [setSelectedNode]
  )

  // ============ 右键菜单动作 ============
  const handleCtxCopy = (node) => duplicateNode(node.id)
  const handleCtxDelete = (node) => removeNode(node.id)
  const handleCtxEdit = (node) => setSelectedNode(node.id)

  // 试运行到此节点：调用后端单节点测试，并联动节点状态可视化
  const handleCtxRun = async (node) => {
    if (!node) return
    setRunTargetId(node.id)
    setNodeRunStatus(node.id, 'running')
    try {
      await workflowsApi.testNode(
        { id: node.id, type: node.type, data: node.data },
        node.data?.test_input || {}
      )
      setNodeRunStatus(node.id, 'success')
      toast.success(`节点「${node.data?.label || node.type}」试运行完成`)
    } catch (err) {
      setNodeRunStatus(node.id, 'failed')
      toast.error(`节点试运行失败：${err.message || err}`)
    } finally {
      setRunTargetId(null)
    }
  }

  useEffect(() => {
    if (!isFullscreen) return
    const timer = setTimeout(() => fitView({ padding: 0.2, duration: 300 }), 120)
    return () => clearTimeout(timer)
  }, [isFullscreen, fitView])

  // ============ 画布级快捷键：Ctrl+Z 撤销 / Ctrl+Y 重做 / Delete 删除选中 ============
  // 使用捕获阶段 + stopImmediatePropagation，确保优先于 WorkflowEditor 的单选删除监听
  // 注意：ReactFlow 内置 deleteKeyCode 已置为 null，统一由本处与 WorkflowEditor 接管，
  // 避免双重删除导致历史快照重复。
  useEffect(() => {
    const handler = (e) => {
      const tag = (e.target?.tagName || '').toLowerCase()
      const inForm =
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'select' ||
        e.target?.isContentEditable
      // Ctrl/Cmd+Z 撤销（不含 Shift）
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && (e.key === 'z' || e.key === 'Z')) {
        if (inForm) return
        e.preventDefault()
        undo()
        e.stopImmediatePropagation()
        return
      }
      // Ctrl/Cmd+Y 或 Ctrl/Cmd+Shift+Z 重做
      if (
        (e.ctrlKey || e.metaKey) &&
        (e.key === 'y' || e.key === 'Y' ||
          ((e.key === 'z' || e.key === 'Z') && e.shiftKey))
      ) {
        if (inForm) return
        e.preventDefault()
        redo()
        e.stopImmediatePropagation()
        return
      }
      // Delete/Backspace：多选节点批量删除 / 连线删除
      // 单个节点删除仍交由 WorkflowEditor 处理（保留既有逻辑）
      if (e.key === 'Delete' || e.key === 'Backspace') {
        if (inForm) return
        if (selectedNodeIds.length > 1) {
          e.preventDefault()
          removeNodes(selectedNodeIds)
          e.stopImmediatePropagation()
        } else if (selectedNodeIds.length === 0 && selectedEdgeIdsRef.current.length > 0) {
          e.preventDefault()
          onEdgesChange(
            selectedEdgeIdsRef.current.map((id) => ({ type: 'remove', id }))
          )
          e.stopImmediatePropagation()
        }
      }
    }
    window.addEventListener('keydown', handler, { capture: true })
    return () => window.removeEventListener('keydown', handler, { capture: true })
  }, [undo, redo, selectedNodeIds, removeNodes, onEdgesChange])

  return (
    <div ref={wrapRef} className="relative h-full w-full bg-background">
      <ReactFlow
        nodes={displayNodes}
        edges={displayEdges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onDrop={onDrop}
        onDragOver={onDragOver}
        onNodeDoubleClick={onNodeDoubleClick}
        onNodeDragStop={onNodeDragStop}
        onNodeDragStart={onNodeDragStart}
        onNodeContextMenu={onNodeContextMenu}
        onSelectionChange={onSelectionChange}
        fitView
        // 框选多选：左键拖拽框选，Shift/Ctrl/Cmd+点击追加多选
        selectionOnDrag
        panOnDrag={[1]}
        // 普通滚轮平移画布，Ctrl+滚轮缩放（对齐 Dify）
        panOnScroll
        zoomOnScroll
        multiSelectionKeyCode={['Shift', 'Control', 'Meta']}
        deleteKeyCode={null}
        proOptions={{ hideAttribution: true }}
        className="h-full w-full bg-background"
      >
        <Background color="#374151" gap={16} />
        <Controls showInteractive={false} className="!shadow-lg" />
        <MiniMap
          pannable
          zoomable
          className="!bg-secondary"
          maskColor="rgba(17,24,39,0.7)"
          nodeColor={(n) => getNodeDefinition(n.type)?.color || '#6366f1'}
        />
      </ReactFlow>

      {nodes.length === 0 && (
        <div className="pointer-events-none absolute inset-0 z-[5] flex items-center justify-center p-6">
          <div className="max-w-xs rounded-lg border border-border bg-card px-5 py-4 text-center shadow-lg backdrop-blur-sm">
            <GitBranch className="mx-auto mb-2 h-8 w-8 text-primary/50" />
            <p className="text-sm font-medium text-foreground">开始编排工作流</p>
            <p className="mt-1 text-xs text-muted-foreground">
              从左侧节点库拖拽节点到画布，或连接各步骤构建流程
            </p>
            <button
              type="button"
              onClick={() => navigate('/workflows/new')}
              className="pointer-events-auto mt-3 inline-flex items-center gap-1.5 rounded-md border border-border bg-secondary px-3 py-1.5 text-xs text-foreground transition hover:bg-accent"
            >
              <Sparkles className="h-3.5 w-3.5 text-primary" />
              快速创建向导
            </button>
          </div>
        </div>
      )}

      <div className="absolute right-3 top-3 z-20 flex items-center gap-0.5 rounded-md border border-border bg-card p-0.5 shadow-md backdrop-blur">
        <ToolBtn title="适配画布" onClick={() => fitView({ padding: 0.2, duration: 300 })}>
          <Maximize2 className="h-3.5 w-3.5" />
        </ToolBtn>
        {onToggleFullscreen && (
          <ToolBtn title={isFullscreen ? '退出全屏' : '全屏编辑'} onClick={onToggleFullscreen}>
            {isFullscreen ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize className="h-3.5 w-3.5" />}
          </ToolBtn>
        )}
      </div>

      {/* 右键节点上下文菜单 */}
      <ContextMenu
        menu={ctxMenu}
        onClose={() => setCtxMenu(null)}
        onCopy={handleCtxCopy}
        onDelete={handleCtxDelete}
        onEdit={handleCtxEdit}
        onRun={handleCtxRun}
        running={!!runTargetId && ctxMenu?.node?.id === runTargetId}
      />

      {/* 双击节点快捷改名弹窗 */}
      <RenameNodeModal
        open={!!renameTarget}
        node={renameTarget}
        onClose={() => setRenameTarget(null)}
        onConfirm={handleRenameConfirm}
      />
    </div>
  )
}

// 用 ReactFlowProvider 包裹，以便内部使用 useReactFlow 获取 screenToFlowPosition
function FlowCanvas({ isFullscreen, onToggleFullscreen }) {
  return (
    <ReactFlowProvider>
      <FlowCanvasInner isFullscreen={isFullscreen} onToggleFullscreen={onToggleFullscreen} />
    </ReactFlowProvider>
  )
}

export default FlowCanvas
