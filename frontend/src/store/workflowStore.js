// Zustand 工作流状态管理
import { create } from 'zustand'
import { applyNodeChanges, applyEdgeChanges, addEdge } from 'reactflow'
import { getNodeDefinition } from '../constants/nodeCatalog'

// 新增连线的默认样式（带动画）
const defaultEdgeOptions = {
  animated: true,
  style: { stroke: '#6366f1', strokeWidth: 2 },
}

// 容器节点类型（迭代/循环）：内部可承载子节点
const CONTAINER_TYPES = ['iteration', 'loop']
const CONTAINER_PADDING = 40

// 容器内子节点排版参数（3 列并排）
// 起始点 x=24、宽 56（右缘 80），第一个子节点必须从 104 起，留出 24px 空白，
// 否则起始点 → 第一个子节点的连线长度为 0，鼠标永远点不中，无法选中/删除。
const CHILD_START_X = 104
const CHILD_START_Y = 70
const CHILD_COL_GAP = 250 // 列间距 250 - 节点宽 220 = 30px 空隙，连线可点
const CHILD_ROW_GAP = 110

const LAYOUT_NODE_W = 240, LAYOUT_NODE_H = 110, LAYOUT_GAP = 80, LAYOUT_ORIGIN_X = 80, LAYOUT_ORIGIN_Y = 80
const LAYOUT_CHILD_ROW_GAP = 150   // 容器内子节点行距（比原来的 110 大）
const CONTAINER_W = 920            // 容器统一宽度：3 列子节点最右 x=604+280=884，留边到 920

// 旧版本布局迁移：早期 addChildNode 把第一个子节点放在 x=64，紧贴起始点（间距 1px），
// 该条连线无可点击区域。加载工作流时检测这种布局并重新排列，修复已保存的历史数据。
function migrateContainerChildLayout(nodes) {
  const byParent = {}
  nodes.forEach((n) => {
    if (n.parentId) (byParent[n.parentId] = byParent[n.parentId] || []).push(n)
  })
  const moved = new Map()
  Object.keys(byParent).forEach((parentId) => {
    const children = byParent[parentId]
    const start = children.find((c) => c.type === 'iteration-start')
    if (!start) return
    const others = children.filter((c) => c.type !== 'iteration-start')
    if (!others.length) return
    // 只有子节点仍然紧贴起始点的旧布局才迁移，用户手动排布过的不动
    const broken = others.some((c) => (c.position?.x ?? 0) < start.position.x + 76)
    if (!broken) return
    others.forEach((c, i) => {
      moved.set(c.id, {
        x: CHILD_START_X + (i % 3) * CHILD_COL_GAP,
        y: CHILD_START_Y + Math.floor(i / 3) * CHILD_ROW_GAP,
      })
    })
  })
  if (!moved.size) return nodes
  return nodes.map((n) =>
    moved.has(n.id) ? { ...n, position: { ...(n.position || {}), ...moved.get(n.id) } } : n
  )
}

// 发送通知里这些字段是手填项。历史图如果整段写成变量引用，加载时清空，
// 避免打开任意工作流都把 ${...} / {{...}} 直接显示在输入框里。
const SEND_NOTIFY_TYPED_FIELDS = [
  'smtp_host',
  'smtp_port',
  'smtp_username',
  'smtp_password',
  'from_email',
  'recipients',
  'cc',
]
const SEND_NOTIFY_CONTENT_FIELDS = ['subject', 'body']
const ENV_ONLY_VALUE = /^\$\{env\.[^}]+\}$/
const VAR_ONLY_VALUE = /^(\$\{[^}]+\}|\{\{[^}]+\}\})$/

function normalizeSendNotificationAttachments(value) {
  const raw = Array.isArray(value)
    ? value
    : typeof value === 'string' && value.trim()
      ? [value.trim()]
      : []
  return raw
    .map((item) => (typeof item === 'string' ? item.trim() : ''))
    .filter((item) => VAR_ONLY_VALUE.test(item))
}

function migrateSendNotificationTypedFields(nodes) {
  return nodes.map((n) => {
    if (n.type !== 'send_notification' || !n.data) return n
    let changed = false
    const data = { ...n.data }
    SEND_NOTIFY_TYPED_FIELDS.forEach((key) => {
      const value = data[key]
      if (typeof value === 'string' && ENV_ONLY_VALUE.test(value.trim())) {
        data[key] = ''
        changed = true
      }
    })
    SEND_NOTIFY_CONTENT_FIELDS.forEach((key) => {
      const value = data[key]
      if (typeof value === 'string' && VAR_ONLY_VALUE.test(value.trim())) {
        data[key] = ''
        changed = true
      }
    })
    const attachmentRefs = normalizeSendNotificationAttachments(data.attachments)
    if (JSON.stringify(attachmentRefs) !== JSON.stringify(data.attachments ?? [])) {
      data.attachments = attachmentRefs
      changed = true
    }
    return changed ? { ...n, data } : n
  })
}

// 容器内子节点按连线顺序（拓扑）排
function orderChildren(kids, edges) {
  const ids = new Set(kids.map((k) => k.id))
  const indeg = {}, adj = {}
  kids.forEach((k) => { indeg[k.id] = 0; adj[k.id] = [] })
  edges.forEach((e) => {
    if (ids.has(e.source) && ids.has(e.target) && e.source !== e.target) {
      adj[e.source].push(e.target)
      indeg[e.target] = (indeg[e.target] || 0) + 1
    }
  })
  const out = [], seen = new Set()
  const queue = kids.filter((k) => (indeg[k.id] || 0) === 0).map((k) => k.id)
  while (queue.length) {
    const id = queue.shift()
    if (seen.has(id)) continue
    seen.add(id); out.push(id)
    ;(adj[id] || []).forEach((t) => { indeg[t] -= 1; if (indeg[t] === 0) queue.push(t) })
  }
  kids.forEach((k) => { if (!seen.has(k.id)) out.push(k.id) })
  return out
}

// 排一个容器的子节点：起点在 x=24，其余按拓扑顺序 3 列网格；返回位置和容器高度
function layoutContainerChildren(container, children, edges) {
  const start = children.find((c) => c.type === 'iteration-start')
  const others = children.filter((c) => c.type !== 'iteration-start')
  const order = orderChildren(others, edges)
  const pos = {}
  if (start) pos[start.id] = { x: 24, y: CHILD_START_Y }
  order.forEach((id, i) => {
    pos[id] = { x: CHILD_START_X + (i % 3) * CHILD_COL_GAP, y: CHILD_START_Y + Math.floor(i / 3) * LAYOUT_CHILD_ROW_GAP }
  })
  const rows = Math.max(1, Math.ceil(order.length / 3))
  return { pos, height: Math.max(336, CHILD_START_Y + rows * LAYOUT_CHILD_ROW_GAP + 100) }
}

// 容器固定尺寸（对齐 Dify：容器较大，子节点正常尺寸、阶梯状排列在容器内）
// 高度按子节点行数计算：3 列网格 + 上下留白
function recalcContainers(nodes) {
  return nodes.map((n) => {
    if (!CONTAINER_TYPES.includes(n.type)) return n
    const others = nodes.filter((c) => c.parentId === n.id && c.type !== 'iteration-start')
    const rows = Math.max(1, Math.ceil(others.length / 3))
    const height = Math.max(336, CHILD_START_Y + rows * LAYOUT_CHILD_ROW_GAP + 100)
    if (n.width === CONTAINER_W && n.height === height) return n
    return { ...n, width: CONTAINER_W, height }
  })
}

// 收藏节点本地存储 key（工作流编辑器节点库收藏夹）
const FAVORITE_NODES_KEY = 'soar_favorite_nodes_v1'

// 读取收藏节点（节点 type 数组）
function loadFavoriteNodes() {
  try {
    const raw = localStorage.getItem(FAVORITE_NODES_KEY)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

// 一键排版：容器子节点按拓扑排、顶层节点按拓扑分层，层与层之间按最高/最宽块推进
function autoLayoutTidy(nodes, edges, direction = 'horizontal') {
  if (!nodes.length) return nodes
  // 1) 先排每个容器里的子节点（子节点坐标是相对容器的，不要加容器偏移）
  const childPos = {}, contH = {}
  nodes.forEach((n) => {
    if (!CONTAINER_TYPES.includes(n.type)) return
    const children = nodes.filter((c) => c.parentId === n.id)
    const { pos, height } = layoutContainerChildren(n, children, edges)
    Object.assign(childPos, pos); contH[n.id] = height
  })
  // 2) 顶层节点（无 parentId）按拓扑分层（BFS，只算顶层之间的边）
  const tops = nodes.filter((n) => !n.parentId)
  const topIds = new Set(tops.map((n) => n.id))
  const adj = {}, indeg = {}
  tops.forEach((n) => { adj[n.id] = []; indeg[n.id] = 0 })
  edges.forEach((e) => {
    if (topIds.has(e.source) && topIds.has(e.target)) { adj[e.source].push(e.target); indeg[e.target] += 1 }
  })
  const layer = {}
  let queue = tops.filter((n) => indeg[n.id] === 0).map((n) => n.id)
  queue.forEach((id) => { layer[id] = 0 })
  while (queue.length) {
    const next = []
    queue.forEach((id) => (adj[id] || []).forEach((t) => {
      if (layer[t] === undefined) { layer[t] = (layer[id] || 0) + 1; next.push(t) }
    }))
    queue = next
  }
  tops.forEach((n) => { if (layer[n.id] === undefined) layer[n.id] = 0 })
  // 3) 分层：每层内等距，层与层之间等距（间距统一 LAYOUT_GAP）
  const byLayer = {}
  tops.forEach((n) => { const l = layer[n.id]; (byLayer[l] = byLayer[l] || []).push(n) })
  const block = (n) => CONTAINER_TYPES.includes(n.type)
    ? { w: CONTAINER_W, h: contH[n.id] || n.height || 336 }
    : { w: n.width || n.measured?.width || LAYOUT_NODE_W, h: n.height || n.measured?.height || LAYOUT_NODE_H }
  const topPos = {}
  let cursor = direction === 'vertical' ? LAYOUT_ORIGIN_Y : LAYOUT_ORIGIN_X
  Object.keys(byLayer).map(Number).sort((a, b) => a - b).forEach((l) => {
    const group = byLayer[l]
    if (direction === 'vertical') {
      let x = LAYOUT_ORIGIN_X
      group.forEach((n) => { const b = block(n); topPos[n.id] = { x, y: cursor }; x += b.w + LAYOUT_GAP })
      cursor += Math.max(...group.map((n) => block(n).h)) + LAYOUT_GAP
    } else {
      let y = LAYOUT_ORIGIN_Y
      group.forEach((n) => { const b = block(n); topPos[n.id] = { x: cursor, y }; y += b.h + LAYOUT_GAP })
      cursor += Math.max(...group.map((n) => block(n).w)) + LAYOUT_GAP
    }
  })
  // 4) 写回
  return nodes.map((n) => {
    if (n.parentId) return childPos[n.id] ? { ...n, position: childPos[n.id] } : n
    const base = topPos[n.id] ? { ...n, position: topPos[n.id] } : n
    return CONTAINER_TYPES.includes(n.type) && contH[n.id] ? { ...base, width: CONTAINER_W, height: contH[n.id] } : base
  })
}

// 对齐网格：将节点坐标吸附到 20px 网格
function snapToGrid(nodes, grid = 20) {
  return nodes.map((n) => ({
    ...n,
    position: {
      x: Math.round((n.position?.x || 0) / grid) * grid,
      y: Math.round((n.position?.y || 0) / grid) * grid,
    },
  }))
}

// 历史快照最大深度
const MAX_HISTORY = 50

export const useWorkflowStore = create((set, get) => ({
  nodes: [],
  edges: [],
  selectedNodeId: null,
  // 多选节点 id 集合（框选 / Ctrl 多选）
  selectedNodeIds: [],

  // 工作流元数据：当前正在编辑的工作流名称与后端 ID
  workflowName: '',
  workflowId: null,
  // 资源级 owner 控制：后端返回的 can_edit 标志与创建者（新建时默认可编辑）
  workflowCanEdit: true,
  workflowCreatedBy: null,
  // 脏标记
  isDirty: false,

  // 试运行产生的日志与轨迹
  runLogs: [],
  runTraces: [],
  // 当前运行状态：idle / running / success / failed
  runStatus: 'idle',
  // 节点级运行状态：{ [nodeId]: 'idle' | 'running' | 'success' | 'failed' | 'skipped' }
  nodeRunStatus: {},

  // 工作流级全局变量
  variables: [],

  // 撤销/重做历史栈
  // 每个快照为 { nodes, edges } 的深拷贝
  history: [],
  historyIndex: -1,

  // 收藏节点类型列表（本地存储）
  favoriteNodes: loadFavoriteNodes(),

  // ============ 历史快照管理 ============
  // 在会改变结构的操作前调用，推入当前快照
  pushHistory: () => {
    const { nodes, edges, history, historyIndex } = get()
    const snapshot = {
      nodes: JSON.parse(JSON.stringify(nodes)),
      edges: JSON.parse(JSON.stringify(edges)),
    }
    // 截断 redo 部分
    const newHistory = history.slice(0, historyIndex + 1)
    newHistory.push(snapshot)
    // 限制深度
    if (newHistory.length > MAX_HISTORY) newHistory.shift()
    set({ history: newHistory, historyIndex: newHistory.length - 1 })
  },

  undo: () => {
    const { history, historyIndex } = get()
    if (historyIndex <= 0) return
    const idx = historyIndex - 1
    const snapshot = history[idx]
    if (!snapshot) return
    // 防御性处理：确保 position 合法
    const nodes = (snapshot.nodes || []).map((n) => ({
      ...n,
      position: { x: n.position?.x ?? 0, y: n.position?.y ?? 0 },
    }))
    set({
      nodes: JSON.parse(JSON.stringify(nodes)),
      edges: JSON.parse(JSON.stringify(snapshot.edges)),
      historyIndex: idx,
      isDirty: true,
    })
  },

  redo: () => {
    const { history, historyIndex } = get()
    if (historyIndex >= history.length - 1) return
    const idx = historyIndex + 1
    const snapshot = history[idx]
    if (!snapshot) return
    // 防御性处理：确保 position 合法
    const nodes = (snapshot.nodes || []).map((n) => ({
      ...n,
      position: { x: n.position?.x ?? 0, y: n.position?.y ?? 0 },
    }))
    set({
      nodes: JSON.parse(JSON.stringify(nodes)),
      edges: JSON.parse(JSON.stringify(snapshot.edges)),
      historyIndex: idx,
      isDirty: true,
    })
  },

  canUndo: () => get().historyIndex > 0,
  canRedo: () => get().historyIndex < get().history.length - 1,

  // ============ React Flow 变更回调 ============
  onNodesChange: (changes) => {
    // 删除操作记录历史（其他变更如拖动不记录，避免历史栈爆炸）
    const hasRemove = changes.some((c) => c.type === 'remove')
    if (hasRemove) get().pushHistory()
    set({ nodes: recalcContainers(applyNodeChanges(changes, get().nodes)), isDirty: true })
  },

  onEdgesChange: (changes) => {
    const hasRemove = changes.some((c) => c.type === 'remove')
    if (hasRemove) get().pushHistory()
    set({ edges: applyEdgeChanges(changes, get().edges), isDirty: true })
  },

  onConnect: (connection) => {
    get().pushHistory()
    set({
      edges: addEdge({ ...connection, ...defaultEdgeOptions }, get().edges),
      isDirty: true,
    })
  },

  // ============ 节点 CRUD ============
  addNode: (type, position, presetData = null, parentId = null) => {
    const def = getNodeDefinition(type)
    if (!def) return
    const data = presetData
      ? { ...def.defaultData, ...presetData }
      : { ...def.defaultData }
    const newNode = {
      id: `node_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      type,
      position,
      data,
    }
    // 拖入容器内：子节点通过 parentId 挂在父容器下（相对定位由 ReactFlow 处理）
    if (parentId) newNode.parentId = parentId
    const newNodes = [...get().nodes, newNode]
    // 迭代/循环容器：自动创建起始入口节点（iteration-start），作为子流程起点
    if (CONTAINER_TYPES.includes(type)) {
      newNodes.push({
        id: `node_${Date.now()}_${Math.random().toString(36).slice(2, 6)}_start`,
        type: 'iteration-start',
        position: { x: 24, y: 70 },
        parentId: newNode.id,
        data: {},
        draggable: false,
      })
    }
    get().pushHistory()
    set({
      nodes: recalcContainers(newNodes),
      selectedNodeId: newNode.id,
      isDirty: true,
    })
  },

  // 在容器内添加子节点：从最后一个子节点（或起始点）连出，创建指定类型的子节点
  addChildNode: (containerId, childType) => {
    const def = getNodeDefinition(childType)
    if (!def) return
    const containerChildren = get().nodes.filter((n) => n.parentId === containerId)
    const start = containerChildren.find((n) => n.type === 'iteration-start')
    const others = containerChildren.filter((n) => n.type !== 'iteration-start')
    const idx = others.length
    const col = idx % 3
    const row = Math.floor(idx / 3)
    const baseX = CHILD_START_X + col * CHILD_COL_GAP
    const baseY = (start ? start.position.y : CHILD_START_Y) + row * CHILD_ROW_GAP
    const newNode = {
      id: `node_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      type: childType,
      position: { x: baseX, y: baseY },
      parentId: containerId,
      data: { ...def.defaultData },
    }
    // 加进来的是容器（迭代/循环）时，一并给它生成起始点，
    // 否则内层容器没有蓝色起始点、「+」也就没有，嵌套进去只能是个空壳
    const extraNodes = CONTAINER_TYPES.includes(childType)
      ? [
          {
            id: `${newNode.id}_start`,
            type: 'iteration-start',
            position: { x: 24, y: 70 },
            parentId: newNode.id,
            data: {},
            draggable: false,
          },
        ]
      : []
    const lastOther = others[others.length - 1]
    const sourceId = lastOther ? lastOther.id : start ? start.id : null
    const newEdge = sourceId
      ? { id: `edge_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`, source: sourceId, target: newNode.id, ...defaultEdgeOptions }
      : null
    get().pushHistory()
    set({
      nodes: recalcContainers([...get().nodes, newNode, ...extraNodes]),
      edges: newEdge ? [...get().edges, newEdge] : get().edges,
      selectedNodeId: newNode.id,
      isDirty: true,
    })
  },

  // 拖动节点进出容器：更新 parentId 与坐标（阶段八）
  reparentNode: (nodeId, parentId, position) => {
    const nodes = get().nodes.map((n) => {
      if (n.id !== nodeId) return n
      const next = { ...n, position }
      if (parentId) next.parentId = parentId
      else delete next.parentId
      return next
    })
    get().pushHistory()
    set({ nodes: recalcContainers(nodes), isDirty: true })
  },

  updateNodeData: (nodeId, dataPatch) => {
    set({
      nodes: get().nodes.map((n) =>
        n.id === nodeId ? { ...n, data: { ...n.data, ...dataPatch } } : n
      ),
      isDirty: true,
    })
  },

  setSelectedNode: (nodeId) => {
    set({ selectedNodeId: nodeId, selectedNodeIds: nodeId ? [nodeId] : [] })
  },

  // 多选：设置选中的节点 id 数组
  setSelectedNodes: (ids) => {
    set({ selectedNodeIds: ids || [], selectedNodeId: ids?.[0] || null })
  },

  // 切换某节点的选中状态（Ctrl+点击）
  toggleNodeSelection: (nodeId) => {
    const { selectedNodeIds } = get()
    if (selectedNodeIds.includes(nodeId)) {
      const next = selectedNodeIds.filter((id) => id !== nodeId)
      set({ selectedNodeIds: next, selectedNodeId: next[next.length - 1] || null })
    } else {
      const next = [...selectedNodeIds, nodeId]
      set({ selectedNodeIds: next, selectedNodeId: nodeId })
    }
  },

  clearAll: () => {
    get().pushHistory()
    set({
      nodes: [],
      edges: [],
      selectedNodeId: null,
      selectedNodeIds: [],
      workflowName: '',
      workflowId: null,
      workflowCanEdit: true,
      workflowCreatedBy: null,
      runLogs: [],
      runTraces: [],
      nodeRunStatus: {},
      runStatus: 'idle',
      variables: [],
      isDirty: false,
    })
  },

  removeNode: (nodeId) => {
    const { selectedNodeId } = get()
    // 级联收集：删除容器节点时，其所有后代子节点（parentId 指向它）一并删除
    const removeIds = new Set([nodeId])
    let changed = true
    while (changed) {
      changed = false
      for (const n of get().nodes) {
        if (n.parentId && removeIds.has(n.parentId) && !removeIds.has(n.id)) {
          removeIds.add(n.id)
          changed = true
        }
      }
    }
    get().pushHistory()
    set({
      nodes: recalcContainers(get().nodes.filter((n) => !removeIds.has(n.id))),
      edges: get().edges.filter(
        (e) => !removeIds.has(e.source) && !removeIds.has(e.target)
      ),
      selectedNodeId: removeIds.has(selectedNodeId) ? null : selectedNodeId,
      selectedNodeIds: get().selectedNodeIds.filter((id) => !removeIds.has(id)),
      isDirty: true,
    })
  },

  // 批量删除节点
  removeNodes: (nodeIds) => {
    if (!nodeIds?.length) return
    const idSet = new Set(nodeIds)
    // 级联收集：删除容器节点时，其所有后代子节点一并删除
    let changed = true
    while (changed) {
      changed = false
      for (const n of get().nodes) {
        if (n.parentId && idSet.has(n.parentId) && !idSet.has(n.id)) {
          idSet.add(n.id)
          changed = true
        }
      }
    }
    get().pushHistory()
    set({
      nodes: recalcContainers(get().nodes.filter((n) => !idSet.has(n.id))),
      edges: get().edges.filter((e) => !idSet.has(e.source) && !idSet.has(e.target)),
      selectedNodeId: null,
      selectedNodeIds: [],
      isDirty: true,
    })
  },

  duplicateNode: (nodeId) => {
    const src = get().nodes.find((n) => n.id === nodeId)
    if (!src) return
    get().pushHistory()
    const newNode = {
      id: `node_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      type: src.type,
      position: { x: (src.position?.x || 0) + 40, y: (src.position?.y || 0) + 40 },
      data: JSON.parse(JSON.stringify(src.data || {})),
    }
    if (newNode.data.label) {
      newNode.data.label = `${newNode.data.label}_副本`
    }
    set({
      nodes: [...get().nodes, newNode],
      selectedNodeId: newNode.id,
      isDirty: true,
    })
  },

  getSelectedNode: () => {
    const { nodes, selectedNodeId } = get()
    return nodes.find((n) => n.id === selectedNodeId) || null
  },

  // ============ 自动布局（一键排版） ============
  autoLayout: (direction = 'horizontal') => {
    const { nodes, edges } = get()
    if (!nodes.length) return
    get().pushHistory()
    set({ nodes: autoLayoutTidy(nodes, edges, direction), isDirty: true })
  },

  alignToGrid: (grid = 20) => {
    const { nodes } = get()
    if (!nodes.length) return
    get().pushHistory()
    set({ nodes: snapToGrid(nodes, grid), isDirty: true })
  },

  // ============ 节点状态可视化 ============
  setNodeRunStatus: (nodeId, status) => {
    set({
      nodeRunStatus: { ...get().nodeRunStatus, [nodeId]: status },
    })
  },
  setAllNodeRunStatus: (statusMap) => {
    set({ nodeRunStatus: statusMap || {} })
  },
  clearNodeRunStatus: () => set({ nodeRunStatus: {} }),
  setRunStatus: (status) => set({ runStatus: status }),

  // ============ 连线标签 ============
  // 为条件分支等设置 edge 的 label（如 命中 / 未命中）
  setEdgeLabel: (edgeId, label) => {
    set({
      edges: get().edges.map((e) =>
        e.id === edgeId ? { ...e, label, labelStyle: { fontSize: 12, fill: '#fff', fontWeight: 600 }, labelBgStyle: { fill: '#6366f1' }, labelBgPadding: [6, 3] } : e
      ),
      isDirty: true,
    })
  },

  // ============ 收藏节点 ============
  toggleFavoriteNode: (nodeType) => {
    const list = get().favoriteNodes
    const next = list.includes(nodeType)
      ? list.filter((t) => t !== nodeType)
      : [...list, nodeType]
    set({ favoriteNodes: next })
    try {
      localStorage.setItem(FAVORITE_NODES_KEY, JSON.stringify(next))
    } catch {
      /* 忽略存储异常 */
    }
  },

  // ============ 序列化 ============
  serialize: () => {
    const cleanNodes = get().nodes.map((n) => ({
      id: n.id,
      type: n.type,
      position: n.position,
      data: n.data,
      // 容器子节点的父子关系必须落库，否则嵌套结构保存后丢失
      ...(n.parentId ? { parentId: n.parentId } : {}),
    }))
    const cleanEdges = get().edges.map((e) => {
      const edge = { id: e.id, source: e.source, target: e.target }
      if (e.sourceHandle) edge.sourceHandle = e.sourceHandle
      if (e.targetHandle) edge.targetHandle = e.targetHandle
      if (e.label) edge.label = e.label
      return edge
    })
    return {
      nodes: cleanNodes,
      edges: cleanEdges,
      variables: get().variables || [],
    }
  },

  // ============ 工作流元数据 ============
  setWorkflowName: (name) => set({ workflowName: name, isDirty: true }),
  setWorkflowId: (id) => set({ workflowId: id }),
  markSaved: () => set({ isDirty: false }),

  loadWorkflow: (workflow) => {
    const graph = workflow?.graph_config || {}
    const rawNodes = Array.isArray(graph.nodes) ? graph.nodes : []
    const rawEdges = Array.isArray(graph.edges) ? graph.edges : []
    const variables = Array.isArray(graph.variables) ? graph.variables : []
    // 防御性处理：确保每个 node 都有合法的 position 对象
    const nodes = migrateSendNotificationTypedFields(
      migrateContainerChildLayout(
        rawNodes.map((n) => ({
          ...n,
          position: {
            x: n.position?.x ?? (n.x ?? 0),
            y: n.position?.y ?? (n.y ?? 0),
          },
        }))
      )
    )
    // 构建 condition_branch 节点查找表，用于迁移旧版 sourceHandle
    const cbNodeMap = new Map()
    for (const n of nodes) {
      if (n.type === 'condition_branch') cbNodeMap.set(n.id, n.data || {})
    }
    // 迁移旧版 sourceHandle（label 文本 → 新 ID 方案）
    const edges = rawEdges.map((e) => {
      if (e.sourceHandle && cbNodeMap.has(e.source)) {
        const data = cbNodeMap.get(e.source)
        const sh = e.sourceHandle
        // 已是新方案（br_X / true / false / default）则跳过
        if (/^br_\d+$/.test(sh) || sh === 'true' || sh === 'false' || sh === 'default') {
          return { ...e }
        }
        // 旧方案：sourceHandle = case label → 转为 br_X
        if (data.mode === 'switch' && Array.isArray(data.cases)) {
          const idx = data.cases.findIndex((c) => c.label === sh)
          if (idx >= 0) return { ...e, sourceHandle: `br_${idx}` }
          if (sh === '默认' || sh === 'default') return { ...e, sourceHandle: 'default' }
        }
        // 旧方案：if_else 的 true_label / false_label
        if (sh === data.true_label || sh === '是' || sh === 'true') return { ...e, sourceHandle: 'true' }
        if (sh === data.false_label || sh === '否' || sh === 'false') return { ...e, sourceHandle: 'false' }
      }
      return { ...e }
    })
    // 加载时初始化历史快照（避免 undo 越界）
    const snapshot = {
      nodes: JSON.parse(JSON.stringify(nodes)),
      edges: JSON.parse(JSON.stringify(edges)),
    }
    set({
      nodes,
      edges,
      variables,
      workflowName: workflow?.name || '',
      workflowId: workflow?.id ?? null,
      // 资源级 owner 控制：保留后端返回的 can_edit 与 created_by
      workflowCanEdit: typeof workflow?.can_edit === 'boolean' ? workflow.can_edit : true,
      workflowCreatedBy: workflow?.created_by ?? null,
      selectedNodeId: null,
      selectedNodeIds: [],
      runLogs: [],
      runTraces: [],
      nodeRunStatus: {},
      runStatus: 'idle',
      isDirty: false,
      history: [snapshot],
      historyIndex: 0,
    })
  },

  // ============ 工作流全局变量 CRUD ============
  addVariable: () => {
    const list = get().variables || []
    set({
      variables: [...list, { name: '', description: '', default_value: '', value_type: 'string' }],
      isDirty: true,
    })
  },
  updateVariable: (index, patch) => {
    const list = get().variables || []
    set({
      variables: list.map((v, i) => (i === index ? { ...v, ...patch } : v)),
      isDirty: true,
    })
  },
  removeVariable: (index) => {
    const list = get().variables || []
    set({
      variables: list.filter((_, i) => i !== index),
      isDirty: true,
    })
  },

  // ============ 试运行日志与轨迹 ============
  setRunLogs: (logs) => set({ runLogs: Array.isArray(logs) ? logs : [] }),
  setRunTraces: (traces) => set({ runTraces: Array.isArray(traces) ? traces : [] }),
  appendRunLogs: (logs) =>
    set({ runLogs: [...get().runLogs, ...(Array.isArray(logs) ? logs : [])] }),
  clearRunLogs: () => set({ runLogs: [], runTraces: [], nodeRunStatus: {}, runStatus: 'idle' }),
}))
