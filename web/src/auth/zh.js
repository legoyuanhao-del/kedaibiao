import { SITE_NAME } from '../config/brand.js'

// 官方预制UI的全部可见词条集中翻译，服务端具体字段错误仍保留。
export const zh = {
  EMAIL_PASSWORD_EMAIL_LABEL: '邮箱', EMAIL_PASSWORD_EMAIL_PLACEHOLDER: '请输入邮箱',
  EMAIL_PASSWORD_PASSWORD_LABEL: '密码', EMAIL_PASSWORD_PASSWORD_PLACEHOLDER: '请输入密码',
  EMAIL_PASSWORD_SIGN_IN_FORGOT_PW_LINK: '忘记密码？', EMAIL_PASSWORD_SIGN_IN_SUBMIT_BTN: '登录',
  EMAIL_PASSWORD_SIGN_IN_WRONG_CREDENTIALS_ERROR: '用户名、邮箱或密码不正确，请检查后重试。',
  EMAIL_PASSWORD_SIGN_UP_SUBMIT_BTN: '注册', EMAIL_PASSWORD_EMAIL_ALREADY_EXISTS: '此邮箱已注册，请登录或找回密码。',
  EMAIL_PASSWORD_RESET_HEADER_TITLE: '找回密码', EMAIL_PASSWORD_RESET_HEADER_SUBTITLE: '请输入绑定邮箱，我们会发送重置链接。',
  EMAIL_PASSWORD_RESET_SEND_FALLBACK_EMAIL: '你的邮箱', EMAIL_PASSWORD_RESET_SEND_BEFORE_EMAIL: '若账号存在，密码重置邮件已交给邮件服务：',
  EMAIL_PASSWORD_RESET_SEND_AFTER_EMAIL: '。请查看收件箱和垃圾邮件。', EMAIL_PASSWORD_RESET_RESEND_LINK: '重新发送',
  EMAIL_PASSWORD_RESET_SEND_BTN: '发送找回邮件', EMAIL_PASSWORD_RESET_SIGN_IN_LINK: '返回登录',
  EMAIL_PASSWORD_RESET_SUBMIT_PW_SUCCESS_HEADER_TITLE: '密码已重置', EMAIL_PASSWORD_RESET_SUBMIT_PW_SUCCESS_DESC: '请重新登录，原账号余额和历史保留。',
  EMAIL_PASSWORD_RESET_SUBMIT_PW_SUCCESS_SIGN_IN_BTN: '重新登录', EMAIL_PASSWORD_NEW_PASSWORD_LABEL: '新密码',
  EMAIL_PASSWORD_NEW_PASSWORD_PLACEHOLDER: '至少8位，包含字母和数字', EMAIL_PASSWORD_CONFIRM_PASSWORD_LABEL: '确认新密码',
  EMAIL_PASSWORD_CONFIRM_PASSWORD_PLACEHOLDER: '再次输入新密码', EMAIL_PASSWORD_RESET_SUBMIT_PW_HEADER_TITLE: '重置密码',
  EMAIL_PASSWORD_RESET_SUBMIT_PW_HEADER_SUBTITLE: '设置新密码', EMAIL_PASSWORD_RESET_SUBMIT_PW_CHANGE_PW_BTN: '保存新密码',
  EMAIL_PASSWORD_RESET_PASSWORD_INVALID_TOKEN_ERROR: '链接无效、已使用或已过期，请重新申请找回邮件。',
  ERROR_EMAIL_NON_STRING: '请输入邮箱。', ERROR_EMAIL_INVALID: '邮箱格式不正确。', ERROR_PASSWORD_NON_STRING: '请输入密码。',
  ERROR_PASSWORD_TOO_SHORT: '密码至少8位，包含字母和数字。', ERROR_PASSWORD_TOO_LONG: '密码不能超过99位。',
  ERROR_PASSWORD_NO_ALPHA: '密码须包含字母。', ERROR_PASSWORD_NO_NUM: '密码须包含数字。', ERROR_CONFIRM_PASSWORD_NO_MATCH: '两次密码不一致。', ERROR_NON_OPTIONAL: '此项必填。',
  EMAIL_VERIFICATION_RESEND_SUCCESS: '验证邮件已交给邮件服务，请查收。', EMAIL_VERIFICATION_SEND_TITLE: '验证邮箱',
  EMAIL_VERIFICATION_SEND_DESC_START: `请查收 ${SITE_NAME} 发往 `, EMAIL_VERIFICATION_SEND_DESC_STRONG: '你的邮箱', EMAIL_VERIFICATION_SEND_DESC_END: ' 的邮件，完成邮箱验证。',
  EMAIL_VERIFICATION_RESEND_BTN: '重新发送验证邮件', EMAIL_VERIFICATION_LOGOUT: '退出登录', EMAIL_VERIFICATION_SUCCESS: '邮箱验证成功',
  EMAIL_VERIFICATION_CONTINUE_BTN: '继续', EMAIL_VERIFICATION_CONTINUE_LINK: '返回账号', EMAIL_VERIFICATION_EXPIRED: '链接已失效，请重新发送。',
  EMAIL_VERIFICATION_ERROR_TITLE: '验证尚未完成', EMAIL_VERIFICATION_ERROR_DESC: '链接无效、已使用或已过期，请重新发送验证邮件。',
  EMAIL_VERIFICATION_LINK_CLICKED_HEADER: '验证邮箱', EMAIL_VERIFICATION_LINK_CLICKED_DESC: `请继续完成 ${SITE_NAME} 账号的邮箱验证。`, EMAIL_VERIFICATION_LINK_CLICKED_CONTINUE_BUTTON: '验证邮箱',
  AUTH_PAGE_HEADER_TITLE_SIGN_IN_AND_UP: '登录或注册', AUTH_PAGE_HEADER_TITLE_SIGN_IN: '登录', AUTH_PAGE_HEADER_TITLE_SIGN_UP: '注册',
  AUTH_PAGE_HEADER_TITLE_SIGN_IN_UP_TO_APP: SITE_NAME, AUTH_PAGE_HEADER_SUBTITLE_SIGN_IN_START: '还没有账号？',
  AUTH_PAGE_HEADER_SUBTITLE_SIGN_IN_SIGN_UP_LINK: '去注册', AUTH_PAGE_HEADER_SUBTITLE_SIGN_IN_END: '',
  AUTH_PAGE_HEADER_SUBTITLE_SIGN_UP_START: '已有账号？', AUTH_PAGE_HEADER_SUBTITLE_SIGN_UP_SIGN_IN_LINK: '去登录', AUTH_PAGE_HEADER_SUBTITLE_SIGN_UP_END: '',
  AUTH_PAGE_FOOTER_START: '继续即表示同意', AUTH_PAGE_FOOTER_TOS: '服务条款', AUTH_PAGE_FOOTER_AND: '与', AUTH_PAGE_FOOTER_PP: '隐私政策', AUTH_PAGE_FOOTER_END: '',
  DIVIDER_OR: '或', BRANDING_POWERED_BY_START: '账号服务由', BRANDING_POWERED_BY_END: '提供',
  SOMETHING_WENT_WRONG_ERROR: '账号服务暂不可用，请稍后重试。', SOMETHING_WENT_WRONG_ERROR_RELOAD: '重新加载',
  'Field is not optional': '此项必填。', 'Email is invalid': '邮箱格式不正确。',
  'This email already exists. Please sign in instead.': '此邮箱已注册，请登录或找回密码。',
  'Password must contain at least 8 characters, including a number': '密码至少8位，包含字母和数字。',
  "Password's length must be lesser than 100 characters": '密码不能超过99位。',
  'Password must contain at least one alphabet': '密码须包含字母。', 'Password must contain at least one number': '密码须包含数字。',
}

// 固定SDK附带的安全错误也必须中文，不向用户输出原始英文长句。
Object.assign(zh, {
  'Reset password link was not created because of account take over risk. Please contact support. (ERR_CODE_001)': '为保护账号，暂时无法创建找回链接，请联系管理员。（001）',
  'Cannot sign up due to security reasons. Please try logging in, use a different login method or contact support. (ERR_CODE_007)': '为保护账号，本次注册未完成。请尝试登录或联系管理员。（007）',
  'Cannot sign in due to security reasons. Please try resetting your password, use a different login method or contact support. (ERR_CODE_008)': '为保护账号，本次登录未完成。请尝试找回密码或联系管理员。（008）',
})
for (let code = 9; code <= 16; code++) {
  const id = String(code).padStart(3, '0')
  zh[`Cannot sign in / up due to security reasons. Please contact support. (ERR_CODE_${id})`] = `为保护账号，本次操作未完成，请联系管理员。（${id}）`
}
