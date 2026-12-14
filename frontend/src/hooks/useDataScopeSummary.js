// 当前账号数据范围摘要：用于空列表时区分“无数据”与“无数据范围”。
import { useEffect, useState } from 'react'
import { dataScopeApi } from '../api/dataScope'

export function useDataScopeSummary() {
  const [summary, setSummary] = useState(null)
  useEffect(() => {
    let cancelled = false
    dataScopeApi
      .summary()
      .then((res) => { if (!cancelled) setSummary(res || null) })
      .catch(() => { if (!cancelled) setSummary(null) })
    return () => { cancelled = true }
  }, [])
  return summary
}

export default useDataScopeSummary
