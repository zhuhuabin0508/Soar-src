// 磁盘管控 API：系统设置-磁盘管控（面板数据 / 保存配置 / 手动清理 / 预估 / 操作日志）
import request from './client'

export const diskGovernanceApi = {
  // 面板数据：全局配置、磁盘占用、各模块占用与运行态
  getStatus: () => request('/system/disk-governance'),
  // 保存配置（保存后立即生效并触发一轮清理）
  update: (body) => request('/system/disk-governance', { method: 'PUT', body }),
  // 手动立即清理（module 为空时按全部已启用规则清理）
  cleanup: (module = null) => request('/system/disk-governance/cleanup', { method: 'POST', body: { module } }),
  // 预估某模块按保留天数会清理的数据量
  preview: (module) => request('/system/disk-governance/preview', { method: 'POST', body: { module } }),
  // 操作日志
  logs: (limit = 20, offset = 0) => request(`/system/disk-governance/logs?limit=${limit}&offset=${offset}`),
}

export default diskGovernanceApi
