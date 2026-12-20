import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import {
  changePasswordApi,
  fetchMeApi,
  loginApi,
  registerApi,
  updateProfileApi,
} from '@/api/auth'
import type {
  ChangePasswordPayload,
  PasswordChangeResponse,
  ProfileUpdatePayload,
} from '@/api/auth'
import { TOKEN_STORAGE_KEY, clearToken, readToken, saveToken } from '@/api/token'
import type { AuthResponse, LoginPayload, RegisterPayload, User } from '@/api/types'
import { useAssistanceStore } from '@/stores/assistance'
import { useChatStore } from '@/stores/chat'
import { useFreshnessStore } from '@/stores/freshness'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(readToken())
  const user = ref<User | null>(null)
  const loading = ref(false)
  const userLoading = ref(false)
  const userLoadError = ref('')
  const loggingOut = ref(false)

  const isAuthenticated = computed(() => Boolean(token.value))
  const isAdmin = computed(() => user.value?.role === 'admin')

  function setLoggingOut(value: boolean): void {
    loggingOut.value = value
  }

  function applySession(session: AuthResponse): void {
    token.value = session.access_token
    user.value = session.user
    userLoadError.value = ''
    saveToken(session.access_token)
  }

  async function login(payload: LoginPayload): Promise<User> {
    loading.value = true
    try {
      const session = await loginApi(payload)
      applySession(session)
      // 切换账号后丢弃上一账号的会话与消息，避免串对话。
      useChatStore().reset()
      useFreshnessStore().reset()
      useAssistanceStore().reset()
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
      useFreshnessStore().reset()
      useAssistanceStore().reset()
      return session.user
    } finally {
      loading.value = false
    }
  }

  async function fetchCurrentUser(): Promise<User> {
    userLoading.value = true
    userLoadError.value = ''
    try {
      const currentUser = await fetchMeApi()
      user.value = currentUser
      return currentUser
    } catch (error) {
      userLoadError.value =
        error instanceof Error && error.message
          ? error.message
          : '用户信息暂时无法加载，请检查网络'
      throw error
    } finally {
      userLoading.value = false
    }
  }

  async function updateProfile(payload: ProfileUpdatePayload): Promise<User> {
    loading.value = true
    try {
      const previousStudentType = user.value?.student_type
      const updated = await updateProfileApi(payload)
      // 保存成功后直接同步当前会话里的用户资料，避免各页面继续使用旧年级/类别。
      user.value = updated
      useChatStore().syncProfileSlots(updated.grade, updated.student_type)
      if (previousStudentType !== updated.student_type) {
        // 办事清单会按学生身份裁剪内容与来源政策，身份变化后通知前台页面刷新。
        useFreshnessStore().bumpProcesses()
      }
      return updated
    } finally {
      loading.value = false
    }
  }

  async function changePassword(
    payload: ChangePasswordPayload,
  ): Promise<PasswordChangeResponse> {
    const response = await changePasswordApi(payload)
    // 后端改密后递增 token_version 使旧 JWT 失效，需立即保存新 token 避免下一次请求 401。
    if (response.access_token) {
      token.value = response.access_token
      saveToken(response.access_token)
    }
    return response
  }

  function logout(): void {
    token.value = null
    user.value = null
    userLoadError.value = ''
    clearToken()
    useChatStore().reset()
    useFreshnessStore().reset()
    useAssistanceStore().reset()
  }

  /**
   * 多标签页登录态同步：其他标签页登出、登录或切号后，本页立即丢弃旧会话并重新校验用户。
   * storage 事件只在其他标签页写入时触发，因此不会与当前页的 login/logout 相互递归。
   */
  function handleStorage(event: StorageEvent): void {
    if (event.key !== TOKEN_STORAGE_KEY) {
      return
    }
    const nextToken = event.newValue
    if (nextToken === token.value) {
      return
    }
    token.value = nextToken
    user.value = null
    userLoadError.value = ''
    useChatStore().reset()
    useFreshnessStore().reset()
    useAssistanceStore().reset()
    if (nextToken) {
      void fetchCurrentUser().catch(() => {
        // token 失效时由 HTTP/SSE 的 401 广播统一清理，避免多标签页重复登出。
      })
    }
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('storage', handleStorage)
  }

  return {
    token,
    user,
    loading,
    userLoading,
    userLoadError,
    loggingOut,
    isAuthenticated,
    isAdmin,
    setLoggingOut,
    login,
    register,
    fetchCurrentUser,
    updateProfile,
    changePassword,
    logout,
  }
})
