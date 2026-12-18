import http from './http'
import type { AuthResponse, LoginPayload, RegisterPayload, User } from './types'

export interface ProfileUpdatePayload {
  grade?: string | null
  student_type?: string
}

export interface ChangePasswordPayload {
  current_password: string
  new_password: string
}

export interface PasswordChangeResponse {
  message: string
  access_token?: string | null
  token_type?: 'bearer'
  expires_in?: number | null
}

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

export async function updateProfileApi(payload: ProfileUpdatePayload): Promise<User> {
  const { data } = await http.patch<User>('/auth/me', payload)
  return data
}

export async function changePasswordApi(
  payload: ChangePasswordPayload,
): Promise<PasswordChangeResponse> {
  const { data } = await http.post<PasswordChangeResponse>('/auth/change-password', payload)
  return data
}
