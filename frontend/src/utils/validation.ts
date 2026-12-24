export const PASSWORD_MIN_LENGTH = 8
export const PASSWORD_MAX_BYTES = 72
export const PASSWORD_RULE_HINT = '8–32 位，支持字母、数字及常用符号'
export const PASSWORD_TOO_LONG_MESSAGE = '密码过长，请控制在 32 个字符以内'

export function passwordByteLength(value: string): number {
  return new TextEncoder().encode(value).length
}

/**
 * 与后端密码长度及 bcrypt 安全上限保持一致。
 */
export function validateNewPassword(value: string): string | null {
  // 按 Unicode 码点计数，与后端 Python len() 的口径保持一致。
  if (Array.from(value).length < PASSWORD_MIN_LENGTH) {
    return `密码至少 ${PASSWORD_MIN_LENGTH} 位`
  }
  if (passwordByteLength(value) > PASSWORD_MAX_BYTES) {
    return PASSWORD_TOO_LONG_MESSAGE
  }
  return null
}
