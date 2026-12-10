// 数据范围提示：展示当前账号可见的组织节点，说明列表已按数据权限过滤。
import { useEffect, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { dataScopeApi } from '../api/dataScope'

/** 加载当前账号的数据范围摘要；失败时返回 null（不阻塞页面）。 */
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

export default function DataScopeHint({ summary, className = '' }) {
  if (!summary) return null

  const names = Array.isArray(summary.node_names) ? summary.node_names : []
  let text
  if (summary.all) {
    text = '全部组织'
  } else if (summary.node_count === 0) {
    text = '未分配组织节点'
  } else if (names.length === 0) {
    text = `${summary.node_count} 个节点`
  } else if (summary.truncated) {
    text = `${names.join('、')} 等 ${summary.node_count} 个节点`
  } else {
    text = `${names.join('、')}（共 ${summary.node_count} 个节点）`
  }

  return (
    <div
      className={`flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-muted px-3 py-2 text-xs text-muted-foreground ${className}`}
      title="列表数据已按您的组织数据权限过滤"
    >
      <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-primary/80" />
      <span>当前数据范围：</span>
      <span className="font-medium text-foreground">{text}</span>
      <span>· 仅显示您有权限的数据</span>
    </div>
  )
}
