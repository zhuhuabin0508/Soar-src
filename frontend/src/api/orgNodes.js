// 组织架构 API：树、下拉选项、新增、更新、节点数据权限
import request from './client'

export const orgNodesApi = {
  tree: () => request('/org-nodes'),
  options: () => request('/org-nodes/options'),
  create: (body) => request('/org-nodes', { method: 'POST', body }),
  update: (id, body) => request(`/org-nodes/${id}`, { method: 'PATCH', body }),
  remove: (id) => request(`/org-nodes/${id}`, { method: 'DELETE' }),
  // 节点数据权限：所属用户 + 额外授权，按组织树统一管理
  dataAccess: (id) => request(`/org-nodes/${id}/data-access`),
  addGrant: (id, body) => request(`/org-nodes/${id}/grants`, { method: 'POST', body }),
  removeGrant: (id, grantId) => request(`/org-nodes/${id}/grants/${grantId}`, { method: 'DELETE' }),
}
