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
