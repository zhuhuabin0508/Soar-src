// 部门资产 API：列表/详情/新建/更新/删除/导入导出
import request from './client'

function buildQuery(params = {}) {
  const qs = new URLSearchParams()
  if (params.keyword) qs.set('keyword', params.keyword)
  if (params.org_node_id) qs.set('org_node_id', params.org_node_id)
  if (params.page) qs.set('page', params.page)
  if (params.page_size) qs.set('page_size', params.page_size)
  const query = qs.toString()
  return query ? `?${query}` : ''
}

function authHeader() {
  const token = localStorage.getItem('soar_token')
  return token ? { Authorization: `Bearer ${token}` } : {}
}

async function downloadBlob(path, fallbackName) {
  const resp = await fetch(`/api/v1${path}`, { headers: { ...authHeader() } })
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`
    try {
      const data = await resp.json()
      detail = data.detail || detail
    } catch { /* ignore */ }
    throw new Error(`下载失败: ${detail}`)
  }
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = fallbackName
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export const departmentAssetsApi = {
  list: (params) => request(`/department-assets${buildQuery(params)}`),
  get: (id) => request(`/department-assets/${id}`),
  create: (body) => request('/department-assets', { method: 'POST', body }),
  update: (id, body) => request(`/department-assets/${id}`, { method: 'PUT', body }),
  remove: (id) => request(`/department-assets/${id}`, { method: 'DELETE' }),
  // 导入模板（CSV）
  downloadTemplate: () => downloadBlob('/department-assets/import-template', 'department_assets_template.csv'),
  // 页面节点选项（仅返回当前操作人数据权限内的活跃节点）
  orgOptions: () => request('/department-assets/org-options'),
  // 导入目标节点（仅返回当前操作人有数据权限的活跃节点）
  importOptions: () => request('/department-assets/import-options'),
  // 导入（CSV/XLSX/XLS）；orgNodeId 为统一落库的组织节点，行内「组织节点」列优先
  importFile: (file, orgNodeId) => {
    const fd = new FormData()
    fd.append('file', file)
    const qs = orgNodeId ? `?org_node_id=${orgNodeId}` : ''
    return request(`/department-assets/import${qs}`, { method: 'POST', body: fd })
  },
  // 导出（CSV）
  exportCsv: (params) =>
    downloadBlob(
      `/department-assets/export${buildQuery(params)}`,
      `department_assets_${new Date().toISOString().slice(0, 10)}.csv`,
    ),
}

export default departmentAssetsApi
