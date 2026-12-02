import axios from 'axios'

import { clearToken, readToken } from './token'
import type { ApiErrorPayload } from './types'

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(
  /\/$/,
  '',
)

const baseURL = API_BASE_URL

export class ApiRequestError extends Error {
  readonly code: string
  readonly status: number | undefined

  constructor(message: string, code: string, status?: number) {
    super(message)
    this.name = 'ApiRequestError'
    this.code = code
    this.status = status
  }
}

// 不写死 Content-Type：普通对象由 axios 自动设置 application/json，
// FormData 则交由浏览器生成带 boundary 的 multipart/form-data。
const http = axios.create({
  baseURL,
  timeout: 20_000,
})

http.interceptors.request.use((config) => {
  const token = readToken()
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`)
  }
  if (typeof FormData !== 'undefined' && config.data instanceof FormData) {
    config.headers.delete('Content-Type')
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: unknown) => {
    if (!axios.isAxiosError<ApiErrorPayload>(error)) {
      return Promise.reject(new ApiRequestError('网络请求失败，请稍后重试', 'NETWORK_ERROR'))
    }

    const status = error.response?.status
    const payload = error.response?.data
    const requestUrl = error.config?.url ?? ''
    const isCredentialRequest =
      requestUrl.includes('/auth/login') || requestUrl.includes('/auth/register')

    if (status === 401 && !isCredentialRequest) {
      clearToken()
      window.dispatchEvent(new Event('auth:unauthorized'))
    }

    if (!error.response) {
      return Promise.reject(
        new ApiRequestError('无法连接后端服务，请检查网络或服务状态', 'NETWORK_ERROR'),
      )
    }

    return Promise.reject(
      new ApiRequestError(
        payload?.message || '请求处理失败，请稍后重试',
        payload?.code || 'REQUEST_FAILED',
        status,
      ),
    )
  },
)

export default http
