/**
 * 前端请求闸门：短时间重复点击/重复请求控制。
 *
 * - runOnce：同一 key 的请求在完成前只执行一次，后续调用复用同一个 Promise；
 * - runLatest：防抖 + 只保留最后一次；被替换的调用返回 { canceled: true }。
 */

export function createRequestGate() {
  const inflight = new Map()
  const debounced = new Map()

  function runOnce(key, task) {
    const id = String(key)
    if (inflight.has(id)) return inflight.get(id)
    const promise = Promise.resolve()
      .then(task)
      .finally(() => {
        inflight.delete(id)
      })
    inflight.set(id, promise)
    return promise
  }

  function runLatest(key, task, delayMs = 300) {
    const id = String(key)
    return new Promise((resolve, reject) => {
      const previous = debounced.get(id)
      if (previous) {
        clearTimeout(previous.timer)
        previous.resolve({ canceled: true })
      }
      const entry = {
        timer: null,
        resolve,
        reject,
      }
      entry.timer = setTimeout(() => {
        debounced.delete(id)
        Promise.resolve()
          .then(task)
          .then(resolve, reject)
      }, Math.max(0, delayMs))
      debounced.set(id, entry)
    })
  }

  function isPending(key) {
    const id = String(key)
    return inflight.has(id) || debounced.has(id)
  }

  function cancel(key) {
    const id = String(key)
    const entry = debounced.get(id)
    if (entry) {
      clearTimeout(entry.timer)
      debounced.delete(id)
      entry.resolve({ canceled: true })
    }
  }

  return { runOnce, runLatest, isPending, cancel }
}
