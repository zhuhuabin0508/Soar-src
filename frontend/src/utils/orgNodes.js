// 组织节点下拉工具：把扁平列表按 parent_id 展开成带层级深度的选项。
// 父节点不在列表中的节点（如只授权了某个下级）兜底按根层级追加，避免漏项。
export function flattenOrgNodes(items) {
  const byParent = new Map()
  for (const item of items || []) {
    const key = item.parent_id ?? null
    if (!byParent.has(key)) byParent.set(key, [])
    byParent.get(key).push(item)
  }
  const result = []
  const seen = new Set()
  const walk = (parentId, depth) => {
    for (const node of byParent.get(parentId) || []) {
      if (seen.has(node.id)) continue
      seen.add(node.id)
      result.push({ ...node, depth })
      walk(node.id, depth + 1)
    }
  }
  walk(null, 0)
  for (const item of items || []) {
    if (!seen.has(item.id)) result.push({ ...item, depth: 0 })
  }
  return result
}

function orgNamePath(node, byId, guard = 0) {
  if (!node || guard > 20) return []
  const parent = node.parent_id == null ? null : byId.get(node.parent_id)
  return [...orgNamePath(parent, byId, guard + 1), node.name]
}

export function orgCodeText(node) {
  return String(node?.code || '').trim()
}

// 部门下拉：按组织树顺序展开，并带上「上级 / 名称」路径，避免只看到平铺名称。
export function orgSelectNodes(items) {
  const list = items || []
  const byId = new Map(list.map((item) => [item.id, item]))
  return flattenOrgNodes(list).map((node) => {
    const names = orgNamePath(node, byId)
    return {
      ...node,
      path: names.join(' / ') || node.name,
      label: `${'\u3000'.repeat(node.depth || 0)}${node.name}`,
    }
  })
}

// 部门树：父节点不在列表中的节点挂到根上，避免授权范围裁切后丢节点。
export function buildOrgTree(items) {
  const list = items || []
  const idSet = new Set(list.map((item) => item.id))
  const byId = new Map(list.map((item) => [item.id, { ...item, children: [] }]))
  const roots = []
  for (const item of list) {
    const node = byId.get(item.id)
    const parentId = item.parent_id
    if (parentId != null && idSet.has(parentId) && parentId !== item.id) {
      byId.get(parentId).children.push(node)
    } else {
      roots.push(node)
    }
  }
  const stamp = (node, depth, parentPath) => {
    node.depth = depth
    node.path = parentPath ? `${parentPath} / ${node.name}` : node.name
    node.children.forEach((child) => stamp(child, depth + 1, node.path))
  }
  roots.forEach((root) => stamp(root, 0, ''))
  return { roots, byId }
}

export function flattenOrgTree(roots) {
  const out = []
  const walk = (nodes) => {
    for (const node of nodes || []) {
      out.push(node)
      if (node.children?.length) walk(node.children)
    }
  }
  walk(roots)
  return out
}

export function orgAncestorIds(node, byId) {
  const ids = []
  let current = node
  let guard = 0
  while (current?.parent_id != null && guard < 20) {
    ids.push(current.parent_id)
    current = byId.get(current.parent_id)
    guard += 1
  }
  return ids
}
