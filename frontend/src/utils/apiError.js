// 数据类接口错误文案：范围外/无权访问统一提示，避免用户误以为系统故障。
export const DATA_SCOPE_ERROR_TEXT =
  '该数据不存在或不在您的数据范围内，如需访问请联系管理员申请授权'

export function dataErrorText(err, fallback = '操作失败') {
  if (err && (err.status === 403 || err.status === 404)) return DATA_SCOPE_ERROR_TEXT
  return err?.message || fallback
}
