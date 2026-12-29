// 资产模块 V7 API：真资产台账 / 信息系统 / 认领 / 入库退库 / 标签 / 趋势
import request from './client'

function buildQuery(params = {}) {
  const qs = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return
    if (Array.isArray(value)) {
      value.forEach((item) => qs.append(key, item))
    } else {
      qs.set(key, value)
    }
  })
  const query = qs.toString()
  return query ? `?${query}` : ''
}

async function downloadBlob(path, fallbackName) {
  const token = localStorage.getItem('soar_token')
  const resp = await fetch(`/api/v1${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`
    try {
      const data = await resp.json()
      detail = data.detail || detail
    } catch { /* 非 JSON 错误 */ }
    throw new Error(detail)
  }
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  const cd = resp.headers.get('Content-Disposition') || ''
  const matched = cd.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i)
  a.download = matched ? decodeURIComponent(matched[1] || matched[2]) : fallbackName
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export const assetV7Api = {
  // 真资产台账
  ledger: (params) => request(`/asset/v7/ledger${buildQuery(params)}`),
  ledgerStats: (params) => request(`/asset/v7/ledger/stats${buildQuery(params)}`),
  ledgerDetail: (assetCode) => request(`/asset/v7/ledger/${encodeURIComponent(assetCode)}`),
  ledgerChanges: (assetCode, params) =>
    request(`/asset/v7/ledger/${encodeURIComponent(assetCode)}/changes${buildQuery(params)}`),
  createAsset: (body) => request('/asset/v7/ledger', { method: 'POST', body }),
  updateAsset: (assetCode, body) =>
    request(`/asset/v7/ledger/${encodeURIComponent(assetCode)}`, { method: 'PUT', body }),
  // MAC 候选（来自清洗主机表，分页）与人工选定
  macCandidates: (assetCode, params) =>
    request(`/asset/v7/ledger/${encodeURIComponent(assetCode)}/mac-candidates${buildQuery(params)}`),
  selectMac: (assetCode, body) =>
    request(`/asset/v7/ledger/${encodeURIComponent(assetCode)}/mac/select`, { method: 'POST', body }),

  // 信息系统
  systems: (params) => request(`/asset/v7/systems${buildQuery(params)}`),
  systemDetail: (id) => request(`/asset/v7/systems/${id}`),
  createSystem: (body) => request('/asset/v7/systems', { method: 'POST', body }),
  updateSystem: (id, body) => request(`/asset/v7/systems/${id}`, { method: 'PUT', body }),
  addSystemRelation: (id, body) =>
    request(`/asset/v7/systems/${id}/relations`, { method: 'POST', body }),
  removeRelation: (relId) => request(`/asset/v7/relations/${relId}`, { method: 'DELETE' }),

  // 发现认领
  discoveryPool: (params) => request(`/asset/v7/discovery/pool${buildQuery(params)}`),
  claimPreview: (discoveryKey) =>
    request(`/asset/v7/discovery/claim-preview${buildQuery({ discovery_key: discoveryKey })}`),
  claim: (body) =>
    request('/asset/v7/discovery/claim', {
      method: 'POST',
      body: typeof body === 'string' ? { discovery_key: body } : body,
    }),
  unclaim: (discoveryKey) =>
    request('/asset/v7/discovery/unclaim', {
      method: 'POST',
      body: { discovery_key: discoveryKey },
    }),
  batchMark: (body) => request('/asset/v7/discovery/marks/batch', { method: 'POST', body }),

  // 入库确认
  inboundOrders: (params) => request(`/asset/v7/inbound/orders${buildQuery(params)}`),
  approveInbound: (orderNo, body = {}) =>
    request(`/asset/v7/inbound/orders/${orderNo}/approve`, { method: 'POST', body }),
  rejectInbound: (orderNo, body) =>
    request(`/asset/v7/inbound/orders/${orderNo}/reject`, { method: 'POST', body }),
  resubmitInbound: (orderNo, body = {}) =>
    request(`/asset/v7/inbound/orders/${orderNo}/resubmit`, { method: 'POST', body }),
  batchApproveInbound: (orders) =>
    request('/asset/v7/inbound/orders/batch-approve', {
      method: 'POST',
      body: { orders },
    }),

  // 退库管理
  outboundOrders: (params) => request(`/asset/v7/outbound/orders${buildQuery(params)}`),
  applyOutbound: (body) => request('/asset/v7/outbound/orders', { method: 'POST', body }),
  approveOutbound: (orderNo, body = {}) =>
    request(`/asset/v7/outbound/orders/${orderNo}/approve`, { method: 'POST', body }),
  rejectOutbound: (orderNo, body) =>
    request(`/asset/v7/outbound/orders/${orderNo}/reject`, { method: 'POST', body }),
  cancelOutbound: (orderNo, body = {}) =>
    request(`/asset/v7/outbound/orders/${orderNo}/cancel`, { method: 'POST', body }),

  // 分类标签：认领、录入、导入共用的资产类型和细分类型
  categories: (params) => request(`/asset/v7/categories${buildQuery(params)}`),
  createCategory: (body) => request('/asset/v7/categories', { method: 'POST', body }),
  updateCategory: (id, body) => request(`/asset/v7/categories/${id}`, { method: 'PUT', body }),

  // 分类标签
  tags: (params) => request(`/asset/v7/tags${buildQuery(params)}`),
  createTag: (body) => request('/asset/v7/tags', { method: 'POST', body }),
  updateTag: (id, body) => request(`/asset/v7/tags/${id}`, { method: 'PUT', body }),
  batchTag: (body) => request('/asset/v7/tags/batch', { method: 'POST', body }),
  tagChanges: (params) => request(`/asset/v7/tags/changes${buildQuery(params)}`),

  // 趋势
  trend: (params) => request(`/asset/v7/metrics/trend${buildQuery(params)}`),

  // 机房 / API 资产 / 网段
  rooms: (params) => request(`/asset/v7/rooms${buildQuery(params)}`),
  createRoom: (body) => request('/asset/v7/rooms', { method: 'POST', body }),
  updateRoom: (id, body) => request(`/asset/v7/rooms/${id}`, { method: 'PUT', body }),
  deleteRoom: (id) => request(`/asset/v7/rooms/${id}`, { method: 'DELETE' }),
  apis: (params) => request(`/asset/v7/apis${buildQuery(params)}`),
  createApi: (body) => request('/asset/v7/apis', { method: 'POST', body }),
  segments: (params) => request(`/asset/v7/segments${buildQuery(params)}`),
  createSegment: (body) => request('/asset/v7/segments', { method: 'POST', body }),
  updateSegment: (id, body) => request(`/asset/v7/segments/${id}`, { method: 'PUT', body }),
  deleteSegment: (id) => request(`/asset/v7/segments/${id}`, { method: 'DELETE' }),
  segmentDeptByIp: (ip) => request(`/asset/v7/segments/dept-by-ip${buildQuery({ ip })}`),
  linkage: (ip) => request(`/asset/v7/linkage/ledger${buildQuery({ ip })}`),

  // 批量导入中心
  importTemplates: () => request('/asset/v7/imports/templates'),
  downloadTemplate: (code, name) => downloadBlob(`/asset/v7/imports/templates/${code}/download`, name ? `${name}.xlsx` : `${code}.xlsx`),
  uploadImport: (formData, params = {}) =>
    request(`/asset/v7/imports${buildQuery(params)}`, { method: 'POST', body: formData }),
  imports: (params) => request(`/asset/v7/imports${buildQuery(params)}`),
  importDetail: (batchNo, params) =>
    request(`/asset/v7/imports/${encodeURIComponent(batchNo)}${buildQuery(params)}`),
  confirmImport: (batchNo, body) =>
    request(`/asset/v7/imports/${encodeURIComponent(batchNo)}/confirm`, { method: 'POST', body }),
  downloadImportErrors: (batchNo) =>
    downloadBlob(`/asset/v7/imports/${encodeURIComponent(batchNo)}/errors`, `import_errors_${batchNo}.csv`),
  // 用原文件重新校验（部门对应关系补齐后使用）
  revalidateImport: (batchNo) =>
    request(`/asset/v7/imports/${encodeURIComponent(batchNo)}/revalidate`, { method: 'POST' }),
  // 部门名称与组织节点的对应关系；带 batch_no 时同时返回该批次里对应不到的部门
  importDeptBindings: (params = {}) =>
    request(`/asset/v7/imports/dept-bindings${buildQuery(params)}`),
  saveImportDeptBinding: (deptName, orgNodeId) =>
    request('/asset/v7/imports/dept-bindings', {
      method: 'PUT',
      body: { dept_name: deptName, org_node_id: orgNodeId },
    }),
  // 数据范围内的组织节点（选择组织节点用）
  orgOptions: () => request('/asset/v7/org-options'),
}

export default assetV7Api
