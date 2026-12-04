import http from './http'

export interface PublicStats {
  effective_policies: number
  total_policy_chunks: number
  total_notices: number
  total_processes: number
}

export async function fetchPublicStats(): Promise<PublicStats> {
  const { data } = await http.get<PublicStats>('/health/public-stats')
  return data
}
