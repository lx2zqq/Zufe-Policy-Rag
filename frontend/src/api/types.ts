export type UserRole = 'student' | 'admin'

export interface User {
  id: number
  username: string
  role: UserRole
  grade: string | null
  student_type: string
  created_at: string
}

export interface AuthResponse {
  access_token: string
  token_type: 'bearer'
  expires_in: number
  user: User
}

export interface LoginPayload {
  username: string
  password: string
}

export interface RegisterPayload {
  username: string
  password: string
  grade?: string
  student_type?: string
}

export interface ApiErrorPayload {
  code: string
  message: string
  detail?: unknown
}

export type HealthState = 'ok' | 'error' | 'not_initialized'

export interface ComponentHealth {
  status: HealthState
  detail: string
}

export interface Bm25Health {
  status: HealthState | 'ready'
  detail: string
  policy_chunks?: number | null
  notices?: number | null
  rebuilt_at?: string | null
}

export interface HealthResponse {
  status: 'ok' | 'degraded'
  service: string
  version: string
  timestamp: string
  database: ComponentHealth
  pgvector: ComponentHealth
  bm25: Bm25Health
}

export interface PageQuery {
  page?: number
  page_size?: number
}

export interface PaginatedResponse<T> extends Required<PageQuery> {
  items: T[]
  total: number
  pages: number
}
