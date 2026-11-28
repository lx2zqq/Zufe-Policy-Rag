import http from './http'
import type { AuthResponse, LoginPayload, RegisterPayload, User } from './types'

export async function loginApi(payload: LoginPayload): Promise<AuthResponse> {
  const { data } = await http.post<AuthResponse>('/auth/login', payload)
  return data
}

export async function registerApi(payload: RegisterPayload): Promise<AuthResponse> {
  const { data } = await http.post<AuthResponse>('/auth/register', payload)
  return data
}

export async function fetchMeApi(): Promise<User> {
  const { data } = await http.get<User>('/auth/me')
  return data
}
