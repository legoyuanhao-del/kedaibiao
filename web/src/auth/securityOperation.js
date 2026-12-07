// 以服务端事实区分“已改密码”和“上次结果未知”，不靠HTTP失败推断改密失败。
export function pendingPasswordNotice(operation) {
  if (operation?.password_changed === false) return operation.cleanup_pending === false ? '密码未修改，请检查提示后重试。' : '密码未修改，安全状态尚需处理。请使用当前有效密码确认身份后继续；恢复不会再次修改密码。'
  if (operation?.password_changed === true) return '密码已修改成功，但旧会话或插件授权处理尚未完成。请使用新密码继续处理，不要重复提交旧密码改密。'
  return '上次密码更新结果未知，不能确认已经修改。请先尝试用新密码登录；若不能登录，可使用找回密码重新设置。登录后用当前有效密码确认身份，恢复只处理旧会话，不会再次修改密码。'
}
export function accountActionError(result, status) {
  const detail = result?.detail
  const details = detail && typeof detail === 'object' ? detail : null
  const error = new Error(typeof detail === 'string' ? detail : details?.message || result?.message || '账号操作未完成，请检查输入或稍后重试。')
  error.status = status
  error.details = details
  return error
}
