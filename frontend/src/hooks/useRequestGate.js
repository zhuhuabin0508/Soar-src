import { useMemo } from 'react'
import { createRequestGate } from '../utils/asyncGate'

/**
 * 组件内请求闸门 Hook：在组件生命周期内复用同一个防重复/防抖状态。
 *
 * 用法：
 * ```jsx
 * const gate = useRequestGate()
 *
 * <Button onClick={() => gate.runOnce(`sync:${id}`, () => api.sync(id))}>
 *   同步
 * </Button>
 *
 * // 搜索等需要「只保留最后一次」的场景
 * gate.runLatest(`search:${id}`, () => api.search(keyword), 300)
 * ```
 *
 * @returns {{runOnce: Function, runLatest: Function, isPending: Function, cancel: Function}}
 */
export function useRequestGate() {
  return useMemo(() => createRequestGate(), [])
}
