import { request } from './client'

function buildQuery(params = {}) {
  const qs = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
  })
  const s = qs.toString()
  return s ? `?${s}` : ''
}

export const unifiedAssetsApi = {
  overview: () => request('/unified-assets/overview'),
  list: (params = {}) => request(`/unified-assets/assets${buildQuery(params)}`),
  get: (id) => request(`/unified-assets/assets/${id}`),
  reconcileRuns: (limit = 10) => request(`/unified-assets/reconcile/runs?limit=${limit}`),
  reconcile: (body = {}) =>
    request('/unified-asset-sync/reconcile', {
      method: 'POST',
      body: JSON.stringify({
        source_types: [],
        device_ids: [],
        dry_run: false,
        deactivate_missing_links: false,
        async_run: true,
        ...body,
      }),
    }),
}