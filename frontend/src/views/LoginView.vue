<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

type AuthMode = 'login' | 'register'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const mode = ref<AuthMode>('login')
const errorMessage = ref('')
const submitting = ref(false)

const loginForm = reactive({
  username: '',
  password: '',
})

const registerForm = reactive({
  username: '',
  password: '',
  grade: '',
  studentType: '本科生',
})

const studentTypes = ['本科生', '硕士研究生', '博士研究生']

function switchMode(nextMode: AuthMode): void {
  mode.value = nextMode
  errorMessage.value = ''
}

function redirectAfterAuth(): string {
  const target = route.query.redirect
  if (typeof target === 'string' && target.startsWith('/') && !target.startsWith('//')) {
    return target
  }
  return '/chat'
}

function resolveError(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

async function submitLogin(): Promise<void> {
  errorMessage.value = ''
  if (!loginForm.username.trim()) {
    errorMessage.value = '请输入用户名'
    return
  }
  if (!loginForm.password) {
    errorMessage.value = '请输入密码'
    return
  }

  submitting.value = true
  try {
    await auth.login({
      username: loginForm.username.trim(),
      password: loginForm.password,
    })
    ElMessage.success('登录成功')
    await router.replace(redirectAfterAuth())
  } catch (error) {
    errorMessage.value = resolveError(error, '登录失败，请稍后重试')
  } finally {
    submitting.value = false
  }
}

async function submitRegister(): Promise<void> {
  errorMessage.value = ''
  const username = registerForm.username.trim()
  const grade = registerForm.grade.trim()

  if (!/^[a-zA-Z0-9_]{3,50}$/.test(username)) {
    errorMessage.value = '用户名需为 3–50 位字母、数字或下划线'
    return
  }
  if (registerForm.password.length < 8) {
    errorMessage.value = '密码至少需要 8 位'
    return
  }
  if (grade && !/^\d{4}$/.test(grade)) {
    errorMessage.value = '年级应为四位数字'
    return
  }

  submitting.value = true
  try {
    await auth.register({
      username,
      password: registerForm.password,
      student_type: registerForm.studentType,
      ...(grade ? { grade } : {}),
    })
    ElMessage.success('账号已创建')
    await router.replace(redirectAfterAuth())
  } catch (error) {
    errorMessage.value = resolveError(error, '注册失败，请稍后重试')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <div class="login-brand">
        <span class="brand-mark" aria-hidden="true">浙</span>
        <span class="brand-text">浙财政策</span>
      </div>

      <div class="mode-tabs" role="tablist" aria-label="登录或注册">
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'login'"
          :class="{ active: mode === 'login' }"
          @click="switchMode('login')"
        >
          登录
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'register'"
          :class="{ active: mode === 'register' }"
          @click="switchMode('register')"
        >
          注册
        </button>
      </div>

      <form
        v-if="mode === 'login'"
        class="auth-form"
        novalidate
        @submit.prevent="submitLogin"
      >
        <label class="field">
          <span>用户名</span>
          <el-input
            v-model="loginForm.username"
            size="large"
            autocomplete="username"
            placeholder="用户名"
          />
        </label>

        <label class="field">
          <span>密码</span>
          <el-input
            v-model="loginForm.password"
            type="password"
            size="large"
            autocomplete="current-password"
            placeholder="密码"
            show-password
          />
        </label>

        <el-alert
          v-if="errorMessage"
          :title="errorMessage"
          type="error"
          :closable="false"
          show-icon
        />

        <el-button
          class="submit-button"
          type="primary"
          size="large"
          native-type="submit"
          :loading="submitting"
        >
          登录
        </el-button>
      </form>

      <form
        v-else
        class="auth-form"
        novalidate
        @submit.prevent="submitRegister"
      >
        <label class="field">
          <span>用户名</span>
          <el-input
            v-model="registerForm.username"
            size="large"
            autocomplete="username"
            placeholder="3–50 位字母、数字或下划线"
          />
        </label>

        <label class="field">
          <span>密码</span>
          <el-input
            v-model="registerForm.password"
            type="password"
            size="large"
            autocomplete="new-password"
            placeholder="至少 8 位"
            show-password
          />
        </label>

        <div class="field-row">
          <label class="field">
            <span>年级</span>
            <el-input
              v-model="registerForm.grade"
              size="large"
              maxlength="4"
              inputmode="numeric"
              placeholder="可留空"
            />
          </label>

          <label class="field">
            <span>类别</span>
            <el-select
              v-model="registerForm.studentType"
              size="large"
              class="full-width"
            >
              <el-option
                v-for="studentType in studentTypes"
                :key="studentType"
                :label="studentType"
                :value="studentType"
              />
            </el-select>
          </label>
        </div>

        <el-alert
          v-if="errorMessage"
          :title="errorMessage"
          type="error"
          :closable="false"
          show-icon
        />

        <el-button
          class="submit-button"
          type="primary"
          size="large"
          native-type="submit"
          :loading="submitting"
        >
          创建账号
        </el-button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  display: grid;
  min-height: 100vh;
  padding: 24px;
  background:
    radial-gradient(circle at 50% 0%, rgba(30, 58, 95, 0.05), transparent 32%),
    var(--bg);
  place-items: center;
}

.login-card {
  width: min(100%, 392px);
  padding: 26px 28px 28px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 20px;
  box-shadow: 0 16px 50px rgba(15, 23, 42, 0.07);
}

.login-brand {
  display: flex;
  gap: 9px;
  align-items: center;
  justify-content: center;
  margin-bottom: 22px;
}

.brand-mark {
  display: grid;
  width: 30px;
  height: 30px;
  color: #fff;
  background: var(--indigo);
  border-radius: 8px;
  font-size: 15px;
  font-weight: 600;
  place-items: center;
}

.brand-text {
  color: var(--ink);
  font-size: 16px;
  font-weight: 600;
}

.mode-tabs {
  display: flex;
  gap: 20px;
  justify-content: center;
  margin-bottom: 22px;
  border-bottom: 1px solid var(--line);
}

.mode-tabs button {
  position: relative;
  padding: 0 1px 10px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  font-size: 13px;
  cursor: pointer;
  transition: color 0.18s ease;
}

.mode-tabs button:hover {
  color: var(--ink-soft);
}

.mode-tabs button.active {
  color: var(--indigo);
  font-weight: 500;
}

.mode-tabs button.active::after {
  position: absolute;
  right: 0;
  bottom: -1px;
  left: 0;
  height: 2px;
  content: '';
  background: var(--indigo);
  border-radius: 2px;
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field > span {
  color: var(--ink-faint);
  font-size: 11px;
  font-weight: 500;
}

.field :deep(.el-input__wrapper),
.field :deep(.el-select__wrapper) {
  min-height: 44px;
  background: var(--surface);
  border-radius: 10px;
  box-shadow: 0 0 0 1px var(--line) inset;
}

.field :deep(.el-input__wrapper.is-focus),
.field :deep(.el-select__wrapper.is-focused) {
  box-shadow: 0 0 0 1px var(--indigo) inset;
}

.field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.full-width {
  width: 100%;
}

.submit-button {
  width: 100%;
  height: 44px;
  margin-top: 4px;
}

@media (max-width: 480px) {
  .login-page {
    padding: 14px;
  }

  .login-card {
    padding: 22px 20px;
    border-radius: 16px;
  }

  .field-row {
    grid-template-columns: 1fr;
  }
}
</style>
