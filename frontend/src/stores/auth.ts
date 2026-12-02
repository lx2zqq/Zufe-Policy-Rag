import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { fetchMeApi, loginApi, registerApi } from '@/api/auth'
import { clearToken, readToken, saveToken } from '@/api/token'
import type { AuthResponse, LoginPayload, RegisterPayload, User } from '@/api/types'
import { useChatStore } from '@/stores/chat'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(readToken())
  const user = ref<User | null>(null)
  const loading = ref(false)

  const isAuthenticated = computed(() => Boolean(token.value))
  const isAdmin = computed(() => user.value?.role === 'admin')

  function applySession(session: AuthResponse): void {
    token.value = session.access_token
    user.value = session.user
    saveToken(session.access_token)
  }

  async function login(payload: LoginPayload): Promise<User> {
    loading.value = true
    try {
      const session = await loginApi(payload)
      applySession(session)
      // 切换账号后丢弃上一账号的会话与消息，避免串对话。
      useChatStore().reset()
      return session.user
    } finally {
      loading.value = false
    }
  }

  async function register(payload: RegisterPayload): Promise<User> {
    loading.value = true
    try {
      const session = await registerApi(payload)
      applySession(session)
      // 新注册账号同样清空游客/旧账号遗留的对话状态。
      useChatStore().reset()
      return session.user
    } finally {
      loading.value = false
    }
  }

  async function fetchCurrentUser(): Promise<User> {
    const currentUser = await fetchMeApi()
    user.value = currentUser
    return currentUser
  }

  function logout(): void {
    token.value = null
    user.value = null
    clearToken()
    useChatStore().reset()
  }

  return {
    token,
    user,
    loading,
    isAuthenticated,
    isAdmin,
    login,
    register,
    fetchCurrentUser,
    logout,
  }
})
