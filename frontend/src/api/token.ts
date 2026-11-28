const TOKEN_KEY = 'zufe_policy_access_token'

export function readToken(): string | null {
  return window.localStorage.getItem(TOKEN_KEY)
}

export function saveToken(token: string): void {
  window.localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken(): void {
  window.localStorage.removeItem(TOKEN_KEY)
}
