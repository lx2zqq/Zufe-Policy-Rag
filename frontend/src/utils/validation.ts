export const PASSWORD_MIN_LENGTH = 8
export const PASSWORD_MAX_BYTES = 72

export function passwordByteLength(value: string): number {
  return new TextEncoder().encode(value).length
}

/**
 * 与后端 ChangePasswordRequest / AdminPasswordResetRequest 保持一致：
 * 至少 8 个字符，UTF-8 编码后不超过 72 字节。
 */
export function validateNewPassword(value: string): string | null {
  // 按 Unicode 码点计数，与后端 Python len() 的口径保持一致。
  if (Array.from(value).length < PASSWORD_MIN_LENGTH) {
    return `新密码至少 ${PASSWORD_MIN_LENGTH} 位`
  }
  if (passwordByteLength(value) > PASSWORD_MAX_BYTES) {
    return `新密码 UTF-8 编码后不得超过 ${PASSWORD_MAX_BYTES} 字节`
  }
  return null
}
