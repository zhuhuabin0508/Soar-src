// 组织架构 API：树、下拉选项、新增、更新
import request from './client'

export const orgNodesApi = {
  tree: () => request('/org-nodes'),
  options: () => request('/org-nodes/options'),
  create: (body) => request('/org-nodes', { method: 'POST', body }),
  update: (id, body) => request(`/org-nodes/${id}`, { method: 'PATCH', body }),
  remove: (id) => request(`/org-nodes/${id}`, { method: 'DELETE' }),
}
