// 数据类接口错误文案。
// 范围外的详情/改删接口故意返回「不存在」，这时改成可理解的授权提示。
// 403 和带具体原因的 4xx（节点停用、范围外写入、校验失败）保留后端原文。
export const DATA_SCOPE_ERROR_TEXT =
  '该数据不存在或不在您的数据范围内，如需访问请联系管理员申请授权'

const HIDDEN_NOT_FOUND = new Set([
  '资产不存在',
  '部门资产不存在',
  '数据不存在',
])

export function dataErrorText(err, fallback = '操作失败') {
  const message = err?.message || ''
  if (err?.status === 404 && HIDDEN_NOT_FOUND.has(message)) return DATA_SCOPE_ERROR_TEXT
  return message || fallback
}
