import http from './http'
import type { HealthResponse } from './types'

export async function fetchHealth(): Promise<HealthResponse> {
  const { data } = await http.get<HealthResponse>('/health', {
    timeout: 5_000,
    // 503 同样带有结构化健康状态，交给页面区分“数据库异常”和“后端离线”。
    validateStatus: (status) => status === 200 || status === 503,
  })
  return data
}
