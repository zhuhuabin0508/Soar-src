// 类型标签：灰色纯文本弱标签（对齐 Dify 变量选择器）
// 仅作类型辅助提示，不抢变量名注意力
export function TypeBadge({ type }) {
  if (!type) return null
  return <span className="shrink-0 text-xs text-muted-foreground">{type}</span>
}
