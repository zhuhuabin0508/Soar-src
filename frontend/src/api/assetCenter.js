// 资产中心 API：总览 / 待认领清单 / 发现中心 / 安全防护 / 关联分析
import request from './client'

function buildQuery(params = {}) {
  const qs = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') qs.set(key, value)
  })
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
    } catch { /* 非 JSON 错误 */ }
    throw new Error(`下载失败：${detail}`)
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

export const assetCenterApi = {
  overview: () => request('/asset-center/overview'),
  options: () => request('/asset-center/options'),

  // 资产发现总览：按来源/类型/在线状态分门别类，替代原「发现/台账」双口径
  findingsOverview: () => request('/asset-center/findings/overview'),

  listAssets: (params) => request(`/asset-center/assets${buildQuery(params)}`),
  claimAssets: (assetIds, typeCode = 'host_asset') =>
    request('/asset-center/assets/claim', {
      method: 'POST',
      body: { asset_ids: assetIds, type_code: typeCode },
    }),
  exportAssets: (params) =>
    downloadBlob(
      `/asset-center/assets/export${buildQuery(params)}`,
      `asset_center_${new Date().toISOString().slice(0, 10)}.csv`,
    ),

  discoverySummary: () => request('/asset-center/discovery/summary'),
  discoveryAssets: (params) => request(`/asset-center/discovery/assets${buildQuery(params)}`),
  exportDiscovery: (params) =>
    downloadBlob(
      `/asset-center/discovery/export${buildQuery(params)}`,
      `asset_discovery_${new Date().toISOString().slice(0, 10)}.csv`,
    ),

  // 资产发现中心：四张清洗表（一行一个来源，不按 IP 合并）
  stdSummary: () => request('/asset/v7/std/summary?counts_only=true'),
  stdHosts: (params) => request(`/asset/v7/std/hosts${buildQuery(params)}`),
  stdComponents: (params) => request(`/asset/v7/std/components${buildQuery(params)}`),
  stdItems: (params) => request(`/asset/v7/std/items${buildQuery(params)}`),
  stdSurfaces: (params) => request(`/asset/v7/std/surfaces${buildQuery(params)}`),

  protectionHosts: (params) => request(`/asset-center/protection/hosts${buildQuery(params)}`),
  protectionTerminals: (params) => request(`/asset-center/protection/terminals${buildQuery(params)}`),
  exportProtection: (tab, params = {}) =>
    downloadBlob(
      `/asset-center/protection/export${buildQuery({ tab, ...params })}`,
      `asset_protection_${tab}_${new Date().toISOString().slice(0, 10)}.csv`,
    ),

  relations: (tab, params = {}) => request(`/asset-center/relations/${tab}${buildQuery(params)}`),

  // IP 段配发：组织架构 / 安全域 / 业务域 / 公网地址
  ipAllocation: (tab, params = {}) => request(`/asset-center/ip-allocation/${tab}${buildQuery(params)}`),
}

export default assetCenterApi
