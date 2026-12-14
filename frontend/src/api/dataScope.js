// 数据范围 API：当前账号可见组织节点摘要（页面范围提示）
import request from './client'

export const dataScopeApi = {
  summary: () => request('/data-scope/summary'),
}

export default dataScopeApi
