<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import BrandMark from '@/components/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'

type AuthMode = 'login' | 'register'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

// 展示页的「注册」按钮通过 ?mode=register 直达注册页签。
const mode = ref<AuthMode>(route.query.mode === 'register' ? 'register' : 'login')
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

const redirectHint = computed(() => {
  const target = route.query.redirect
  if (typeof target !== 'string' || !target.startsWith('/') || target.startsWith('//')) {
    return ''
  }
  if (target.startsWith('/tasks')) {
    return '登录后继续查看我的事项'
  }
  if (target.startsWith('/chat')) {
    return '登录后继续使用政策问答'
  }
  if (target.startsWith('/versions')) {
    return '登录后继续浏览政策库'
  }
  if (target.startsWith('/processes')) {
    return '登录后继续查看办事清单'
  }
  if (target.startsWith('/notices')) {
    return '登录后继续查看通知与校历'
  }
  if (target.startsWith('/admin')) {
    return '请使用管理员账号登录'
  }
  return '登录后继续访问目标页面'
})

function switchMode(nextMode: AuthMode): void {
  mode.value = nextMode
  errorMessage.value = ''
  const nextQuery = { ...route.query }
  if (nextMode === 'register') {
    nextQuery.mode = 'register'
  } else {
    delete nextQuery.mode
  }
  void router.replace({ path: route.path, query: nextQuery })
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

function passwordTooLong(value: string): boolean {
  return new TextEncoder().encode(value).length > 72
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
  if (passwordTooLong(loginForm.password)) {
    errorMessage.value = '密码过长：UTF-8 编码后不能超过 72 字节'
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
  if (passwordTooLong(registerForm.password)) {
    errorMessage.value = '密码过长：UTF-8 编码后不能超过 72 字节'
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
    <div class="login-shell">
      <aside class="login-aside">
        <div class="aside-brand">
          <BrandMark :size="34" inverse />
          <span class="aside-brand-name">浙财政策</span>
        </div>

        <div class="aside-copy">
          <p class="aside-eyebrow">浙江财经大学</p>
          <h1>政策有据，<br />一问即达。</h1>
          <p class="aside-desc">版本感知的政策检索，逐条回到公开原文。</p>
        </div>

        <ul class="aside-points">
          <li>版本沿革与效力状态</li>
          <li>原文条款逐条溯源</li>
          <li>通知、指南与校历同步</li>
        </ul>
      </aside>

      <main class="login-main">
        <div class="login-form-wrap">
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

          <p v-if="redirectHint" class="redirect-hint">{{ redirectHint }}</p>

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

          <div class="guest-entry">
            <RouterLink to="/welcome">查看产品演示（无需登录）</RouterLink>
          </div>
        </div>
      </main>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  display: grid;
  min-height: 100vh;
  padding: clamp(18px, 4vw, 52px);
  overflow: hidden;
  background:
    radial-gradient(880px 600px at 50% -10%, rgba(30, 58, 95, 0.11), transparent 62%),
    radial-gradient(620px 520px at 84% 92%, rgba(214, 178, 122, 0.16), transparent 68%),
    var(--canvas);
  place-items: center;
}

.login-page::before {
  position: absolute;
  inset: 0;
  pointer-events: none;
  content: '';
  background-image: radial-gradient(rgba(30, 58, 95, 0.09) 0.7px, transparent 0.85px);
  background-size: 22px 22px;
  opacity: 0.5;
  mask-image: radial-gradient(ellipse 70% 70% at 50% 40%, #000 0%, transparent 78%);
}

.login-shell {
  position: relative;
  z-index: 1;
  display: grid;
  grid-template-columns: minmax(0, 1.02fr) minmax(0, 0.98fr);
  width: min(100%, 980px);
  min-height: 580px;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.08);
  border-radius: 30px;
  box-shadow: var(--shadow-pop);
}

.login-aside {
  position: relative;
  display: flex;
  flex-direction: column;
  padding: 38px 40px 34px;
  overflow: hidden;
  color: #fff;
  background:
    radial-gradient(420px 340px at 14% -6%, rgba(214, 178, 122, 0.2), transparent 64%),
    radial-gradient(440px 420px at 100% 92%, rgba(255, 255, 255, 0.1), transparent 66%),
    linear-gradient(152deg, #264a71 0%, #1c3859 46%, #122740 100%);
}

.login-aside::before {
  position: absolute;
  inset: 0;
  pointer-events: none;
  content: '';
  background-image: radial-gradient(rgba(255, 255, 255, 0.26) 0.65px, transparent 0.8px);
  background-size: 20px 20px;
  opacity: 0.16;
  mask-image: radial-gradient(ellipse 72% 72% at 50% 42%, #000 0%, transparent 76%);
}

.login-aside::after {
  position: absolute;
  right: -120px;
  bottom: -140px;
  width: 380px;
  height: 380px;
  pointer-events: none;
  content: '';
  background: radial-gradient(circle, rgba(214, 178, 122, 0.16), transparent 65%);
  border-radius: 50%;
}

.aside-brand {
  position: relative;
  z-index: 1;
  display: flex;
  gap: 11px;
  align-items: center;
}

.aside-brand-name {
  color: #fff;
  font-family: var(--font-serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.aside-copy {
  position: relative;
  z-index: 1;
  margin-top: clamp(46px, 9vh, 86px);
}

.aside-eyebrow {
  margin: 0 0 12px;
  color: rgba(255, 255, 255, 0.58);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.18em;
}

.aside-copy h1 {
  margin: 0;
  color: #fff;
  font-family: var(--font-serif);
  font-size: clamp(32px, 3.2vw, 44px);
  font-weight: 600;
  line-height: 1.38;
  letter-spacing: 0.01em;
}

.aside-desc {
  max-width: 300px;
  margin: 16px 0 0;
  color: rgba(255, 255, 255, 0.68);
  font-size: 13px;
  line-height: 1.9;
}

.aside-points {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 0;
  margin: auto 0 0;
  list-style: none;
}

.aside-points li {
  display: flex;
  gap: 9px;
  align-items: center;
  color: rgba(255, 255, 255, 0.72);
  font-size: 13px;
}

.aside-points li::before {
  width: 4px;
  height: 4px;
  content: '';
  background: #d6b27a;
  opacity: 0.9;
  transform: rotate(45deg);
}

.login-main {
  display: flex;
  align-items: center;
  padding: clamp(30px, 4vw, 48px) clamp(26px, 3.6vw, 44px);
  background: linear-gradient(180deg, #fff, #fdfcf9);
}

.login-form-wrap {
  width: 100%;
  max-width: 360px;
  margin: 0 auto;
}

.mode-tabs {
  display: flex;
  gap: 2px;
  padding: 3px;
  margin-bottom: 26px;
  background: #f2f0ea;
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.mode-tabs button {
  flex: 1;
  padding: 8px 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12.5px;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.mode-tabs button:hover {
  color: var(--ink-soft);
}

.mode-tabs button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 600;
}

.redirect-hint {
  margin: -12px 0 18px;
  padding: 7px 12px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 9px;
  font-size: 13px;
  line-height: 1.5;
  text-align: center;
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
  animation: form-in var(--dur-slow) var(--ease) both;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.field :deep(.el-input__wrapper),
.field :deep(.el-select__wrapper) {
  min-height: 46px;
  background: var(--surface);
  border-radius: 11px;
  box-shadow: 0 0 0 1px var(--line) inset;
  transition: box-shadow var(--dur) var(--ease);
}

.field :deep(.el-input__wrapper.is-focus),
.field :deep(.el-select__wrapper.is-focused) {
  box-shadow:
    0 0 0 1px var(--indigo) inset,
    0 0 0 4px rgba(30, 58, 95, 0.07);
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
  height: 46px;
  margin-top: 6px;
  border-radius: 11px;
  font-size: 14px;
  letter-spacing: 0.02em;
}

.login-main :deep(.el-alert) {
  border-radius: 10px;
}

.guest-entry {
  margin-top: 18px;
  text-align: center;
}

.guest-entry a {
  color: var(--ink-muted);
  font-size: 13px;
  text-decoration: none;
  transition: color var(--dur-fast) var(--ease);
}

.guest-entry a:hover {
  color: var(--indigo);
  text-decoration: underline;
  text-underline-offset: 3px;
}

@keyframes form-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 900px) {
  .login-page {
    padding: 18px;
  }

  .login-shell {
    grid-template-columns: 1fr;
    min-height: auto;
    border-radius: 24px;
  }

  .login-aside {
    padding: 26px 26px 24px;
  }

  .aside-copy {
    margin-top: 24px;
  }

  .aside-copy h1 {
    font-size: 28px;
  }

  .aside-desc {
    max-width: none;
    margin-top: 10px;
  }

  .aside-points {
    display: none;
  }

  .login-main {
    padding: 26px 24px 30px;
  }

  .login-form-wrap {
    max-width: 400px;
  }
}

@media (max-width: 480px) {
  .login-page {
    padding: 10px;
  }

  .login-shell {
    border-radius: 20px;
  }

  .login-aside {
    padding: 22px 20px 20px;
  }

  .aside-brand-name {
    font-size: 16px;
  }

  .aside-eyebrow {
    margin-bottom: 8px;
    font-size: 12px;
  }

  .aside-copy h1 {
    font-size: 25px;
  }

  .aside-desc {
    font-size: 13px;
    line-height: 1.8;
  }

  .login-main {
    padding: 22px 18px 24px;
  }

  .mode-tabs {
    margin-bottom: 20px;
  }

  .field-row {
    grid-template-columns: 1fr;
  }
}
</style>
