<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import BrandMark from '@/components/BrandMark.vue'
import LoginTheater from '@/components/login/LoginTheater.vue'
import { useAuthStore } from '@/stores/auth'
import {
  STUDENT_TYPE_OPTIONS,
  buildGradeOptions,
  normalizeGradeInput,
  validateGradeInput,
} from '@/utils/grades'
import {
  PASSWORD_MAX_BYTES,
  PASSWORD_RULE_HINT,
  PASSWORD_TOO_LONG_MESSAGE,
  passwordByteLength,
} from '@/utils/validation'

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

const gradeOptions = computed(() => buildGradeOptions(registerForm.grade))
const studentTypes = STUDENT_TYPE_OPTIONS

const activeForm = computed(() => (mode.value === 'login' ? loginForm : registerForm))
const username = computed({
  get: () => activeForm.value.username,
  set: (value: string) => {
    activeForm.value.username = value
  },
})
const password = computed({
  get: () => activeForm.value.password,
  set: (value: string) => {
    activeForm.value.password = value
  },
})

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
  if (mode.value === nextMode) {
    return
  }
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
  return passwordByteLength(value) > PASSWORD_MAX_BYTES
}

function handleSubmit(): void {
  if (submitting.value) {
    return
  }
  if (mode.value === 'login') {
    void submitLogin()
  } else {
    void submitRegister()
  }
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
    errorMessage.value = PASSWORD_TOO_LONG_MESSAGE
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

function handleRegisterGradeChange(value: string | null | undefined): void {
  const normalized = normalizeGradeInput(value)
  if (!normalized) {
    registerForm.grade = ''
    errorMessage.value = ''
    return
  }
  const error = validateGradeInput(normalized)
  registerForm.grade = normalized
  errorMessage.value = error ?? ''
}

async function submitRegister(): Promise<void> {
  errorMessage.value = ''
  const registerUsername = registerForm.username.trim()
  const grade = normalizeGradeInput(registerForm.grade)

  if (!/^[a-zA-Z0-9_]{3,50}$/.test(registerUsername)) {
    errorMessage.value = '用户名需为 3–50 位字母、数字或下划线'
    return
  }
  if (registerForm.password.length < 8) {
    errorMessage.value = '密码至少需要 8 位'
    return
  }
  if (passwordTooLong(registerForm.password)) {
    errorMessage.value = PASSWORD_TOO_LONG_MESSAGE
    return
  }
  const gradeError = validateGradeInput(grade)
  if (gradeError) {
    errorMessage.value = gradeError
    return
  }
  registerForm.grade = grade

  submitting.value = true
  try {
    await auth.register({
      username: registerUsername,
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

const asideRef = ref<HTMLElement | null>(null)
let spotFrame: number | undefined
let pendingSpot: { x: number; y: number } | null = null

function canTrackPointer(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(hover: hover) and (pointer: fine)').matches
  )
}

function onAsidePointerMove(event: PointerEvent): void {
  if (event.pointerType !== 'mouse' || !canTrackPointer()) {
    return
  }
  pendingSpot = { x: event.clientX, y: event.clientY }
  if (spotFrame !== undefined) {
    return
  }
  spotFrame = window.requestAnimationFrame(() => {
    spotFrame = undefined
    const el = asideRef.value
    if (!el || !pendingSpot) {
      return
    }
    const rect = el.getBoundingClientRect()
    el.style.setProperty('--spot-x', `${pendingSpot.x - rect.left}px`)
    el.style.setProperty('--spot-y', `${pendingSpot.y - rect.top}px`)
    el.style.setProperty('--spot-o', '1')
    pendingSpot = null
  })
}

function onAsidePointerLeave(): void {
  pendingSpot = null
  if (spotFrame !== undefined) {
    window.cancelAnimationFrame(spotFrame)
    spotFrame = undefined
  }
  asideRef.value?.style.setProperty('--spot-o', '0')
}

onBeforeUnmount(() => {
  if (spotFrame !== undefined) {
    window.cancelAnimationFrame(spotFrame)
    spotFrame = undefined
  }
})
</script>

<template>
  <div class="login-page">
    <div class="login-shell">
      <aside
        ref="asideRef"
        class="login-aside"
        @pointermove="onAsidePointerMove"
        @pointerleave="onAsidePointerLeave"
      >
        <span class="aside-aurora aside-aurora-a" aria-hidden="true"></span>
        <span class="aside-aurora aside-aurora-b" aria-hidden="true"></span>
        <span class="aside-spotlight" aria-hidden="true"></span>

        <div class="aside-brand">
          <BrandMark :size="34" inverse />
          <span class="aside-brand-name">浙财政策</span>
        </div>

        <div class="aside-copy">
          <p class="aside-eyebrow">浙江财经大学</p>
          <h1>政策有据，<br />一问即达。</h1>
          <p class="aside-desc">版本裁决、逐条溯源与官网实时补充，让每个结论都回到公开原文。</p>
        </div>

        <LoginTheater class="aside-theater" />

        <div class="aside-footer">
          <ul class="aside-points">
            <li>版本沿革与效力裁决</li>
            <li>原文条款与官网溯源</li>
            <li>办事清单与事项跟踪</li>
          </ul>

          <RouterLink class="aside-demo-link" to="/welcome">
            <span>先看一场真实溯源</span>
            <span class="demo-arrow" aria-hidden="true">→</span>
          </RouterLink>
        </div>
      </aside>

      <main class="login-main">
        <div class="login-form-wrap">
          <div
            class="mode-tabs"
            :class="{ 'is-register': mode === 'register' }"
            role="tablist"
            aria-label="登录或注册"
          >
            <span class="mode-pill" aria-hidden="true"></span>
            <button
              type="button"
              role="tab"
              aria-controls="auth-panel"
              :aria-selected="mode === 'login'"
              :class="{ active: mode === 'login' }"
              @click="switchMode('login')"
            >
              登录
            </button>
            <button
              type="button"
              role="tab"
              aria-controls="auth-panel"
              :aria-selected="mode === 'register'"
              :class="{ active: mode === 'register' }"
              @click="switchMode('register')"
            >
              注册
            </button>
          </div>

          <p v-if="redirectHint" class="redirect-hint">{{ redirectHint }}</p>

          <form
            id="auth-panel"
            class="auth-form"
            novalidate
            role="tabpanel"
            @submit.prevent="handleSubmit"
          >
            <label class="field">
              <span>用户名</span>
              <el-input
                v-model="username"
                size="large"
                autocomplete="username"
                :placeholder="
                  mode === 'login' ? '用户名' : '3–50 位字母、数字或下划线'
                "
              />
            </label>

            <label class="field">
              <span>密码</span>
              <el-input
                v-model="password"
                type="password"
                size="large"
                :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
                :placeholder="mode === 'login' ? '密码' : PASSWORD_RULE_HINT"
                show-password
              />
            </label>

            <div
              class="field-collapse"
              :class="{ 'is-open': mode === 'register' }"
              :aria-hidden="mode !== 'register'"
            >
              <div class="field-collapse-inner">
                <div class="field-row">
                  <label class="field">
                    <span>年级</span>
                    <el-select
                      v-model="registerForm.grade"
                      size="large"
                      clearable
                      value-on-clear=""
                      filterable
                      allow-create
                      default-first-option
                      class="full-width"
                      placeholder="选择或输入年份"
                      aria-label="年级"
                      @change="handleRegisterGradeChange"
                    >
                      <el-option
                        v-for="option in gradeOptions"
                        :key="option"
                        :label="`${option}级`"
                        :value="option"
                      />
                    </el-select>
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
              </div>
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
              {{ mode === 'login' ? '登录' : '创建账号' }}
            </el-button>
          </form>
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
  padding: clamp(14px, 3vh, 40px) clamp(18px, 4vw, 48px);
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
  grid-template-columns: minmax(0, 1.03fr) minmax(0, 0.97fr);
  width: min(100%, 980px);
  min-height: 620px;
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
  padding: 30px 36px 28px;
  overflow: hidden;
  color: #fff;
  background: linear-gradient(152deg, #264a71 0%, #1c3859 46%, #122740 100%);
}

.login-aside::before {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  content: '';
  background-image: radial-gradient(rgba(255, 255, 255, 0.26) 0.65px, transparent 0.8px);
  background-size: 20px 20px;
  opacity: 0.16;
  mask-image: radial-gradient(ellipse 72% 72% at 50% 42%, #000 0%, transparent 76%);
}

.aside-aurora {
  position: absolute;
  z-index: 0;
  pointer-events: none;
  border-radius: 50%;
  will-change: transform;
}

.aside-aurora-a {
  top: -130px;
  left: -110px;
  width: 380px;
  height: 380px;
  background: radial-gradient(circle, rgba(214, 178, 122, 0.22), transparent 66%);
  animation: aurora-a 16s ease-in-out infinite alternate;
}

.aside-aurora-b {
  right: -130px;
  bottom: -150px;
  width: 440px;
  height: 440px;
  background: radial-gradient(circle, rgba(96, 140, 196, 0.26), transparent 68%);
  animation: aurora-b 18s ease-in-out infinite alternate;
}

.aside-spotlight {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background: radial-gradient(
    280px circle at var(--spot-x, 30%) var(--spot-y, 20%),
    rgba(255, 255, 255, 0.13),
    transparent 68%
  );
  opacity: var(--spot-o, 0);
  transition: opacity 0.35s var(--ease);
}

.aside-brand,
.aside-copy,
.aside-theater,
.aside-footer {
  position: relative;
  z-index: 1;
}

.aside-brand {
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
  margin-top: clamp(22px, 4.5vh, 46px);
}

.aside-eyebrow {
  margin: 0 0 10px;
  color: rgba(255, 255, 255, 0.58);
  font-family: var(--font-mono);
  font-size: 11.5px;
  letter-spacing: 0.18em;
}

.aside-copy h1 {
  margin: 0;
  color: #fff;
  font-family: var(--font-serif);
  font-size: clamp(30px, 2.9vw, 40px);
  font-weight: 600;
  line-height: 1.34;
  letter-spacing: 0.01em;
}

.aside-desc {
  max-width: 330px;
  margin: 12px 0 0;
  color: rgba(255, 255, 255, 0.68);
  font-size: 12.5px;
  line-height: 1.8;
}

.aside-theater {
  margin-top: clamp(16px, 2.4vh, 24px);
}

.aside-footer {
  display: flex;
  flex-direction: column;
  gap: 14px;
  align-items: flex-start;
  padding-top: 18px;
  margin-top: auto;
}

.aside-points {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.aside-points li {
  display: flex;
  gap: 9px;
  align-items: center;
  color: rgba(255, 255, 255, 0.74);
  font-size: 12.5px;
  line-height: 1.5;
}

.aside-points li::before {
  width: 4px;
  height: 4px;
  content: '';
  background: #d6b27a;
  opacity: 0.9;
  transform: rotate(45deg);
}

.aside-demo-link {
  display: inline-flex;
  gap: 7px;
  align-items: center;
  padding: 8px 15px;
  color: #fff;
  background: rgba(255, 255, 255, 0.085);
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 999px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.16);
  backdrop-filter: blur(10px);
  font-size: 12.5px;
  letter-spacing: 0.01em;
  transition:
    background-color 0.24s var(--ease),
    border-color 0.24s var(--ease),
    box-shadow 0.24s var(--ease);
}

.aside-demo-link:hover {
  background: rgba(255, 255, 255, 0.14);
  border-color: rgba(255, 255, 255, 0.38);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.22),
    0 10px 24px -16px rgba(0, 0, 0, 0.6);
}

.demo-arrow {
  transition: transform 0.24s var(--ease);
}

.aside-demo-link:hover .demo-arrow {
  transform: translateX(3px);
}

.login-main {
  display: flex;
  align-items: center;
  padding: clamp(28px, 4vw, 46px) clamp(24px, 3.4vw, 42px);
  background: linear-gradient(180deg, #fff, #fdfcf9);
}

.login-form-wrap {
  width: 100%;
  max-width: 352px;
  margin: 0 auto;
}

.mode-tabs {
  position: relative;
  display: flex;
  padding: 3px;
  margin-bottom: 24px;
  background: #f2f0ea;
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.mode-pill {
  position: absolute;
  top: 3px;
  bottom: 3px;
  left: 3px;
  z-index: 0;
  width: calc(50% - 3px);
  background: var(--surface);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  transition: transform var(--dur-slow) var(--ease);
}

.mode-tabs.is-register .mode-pill {
  transform: translateX(100%);
}

.mode-tabs button {
  position: relative;
  z-index: 1;
  flex: 1;
  padding: 8px 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--dur) var(--ease);
}

.mode-tabs button:hover {
  color: var(--ink-soft);
}

.mode-tabs button.active {
  color: var(--ink);
  font-weight: 600;
}

.redirect-hint {
  padding: 7px 12px;
  margin: -10px 0 16px;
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
  gap: 15px;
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

.field-collapse {
  display: grid;
  grid-template-rows: 0fr;
  margin-top: -15px;
  overflow: hidden;
  visibility: hidden;
  opacity: 0;
  transition:
    grid-template-rows 0.38s var(--ease),
    opacity 0.26s var(--ease),
    margin-top 0.38s var(--ease),
    visibility 0s linear 0.38s;
}

.field-collapse.is-open {
  grid-template-rows: 1fr;
  margin-top: 0;
  visibility: visible;
  opacity: 1;
  transition:
    grid-template-rows 0.38s var(--ease),
    opacity 0.3s var(--ease) 0.06s,
    margin-top 0.38s var(--ease),
    visibility 0s;
}

.field-collapse-inner {
  min-height: 0;
  overflow: hidden;
}

.full-width {
  width: 100%;
}

.submit-button {
  width: 100%;
  height: 46px;
  margin-top: 2px;
  border-radius: 11px;
  font-size: 14px;
  letter-spacing: 0.02em;
}

.login-main :deep(.el-alert) {
  border-radius: 10px;
}

@keyframes aurora-a {
  from {
    transform: translate3d(0, 0, 0) scale(1);
  }
  to {
    transform: translate3d(58px, 42px, 0) scale(1.12);
  }
}

@keyframes aurora-b {
  from {
    transform: translate3d(0, 0, 0) scale(1.06);
  }
  to {
    transform: translate3d(-52px, -38px, 0) scale(1);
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
    padding: 24px 24px 22px;
  }

  .aside-copy {
    margin-top: 20px;
  }

  .aside-copy h1 {
    font-size: 27px;
  }

  .aside-desc {
    max-width: none;
    margin-top: 8px;
  }

  .aside-theater,
  .aside-points {
    display: none;
  }

  .aside-footer {
    padding-top: 14px;
  }

  .login-main {
    padding: 24px 22px 28px;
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
    padding: 20px 18px 18px;
  }

  .aside-brand-name {
    font-size: 16px;
  }

  .aside-eyebrow {
    margin-bottom: 7px;
    font-size: 11px;
  }

  .aside-copy h1 {
    font-size: 24px;
  }

  .aside-desc {
    font-size: 12.5px;
    line-height: 1.75;
  }

  .login-main {
    padding: 20px 16px 24px;
  }

  .mode-tabs {
    margin-bottom: 18px;
  }

  .field-row {
    grid-template-columns: 1fr;
  }
}

@media (prefers-reduced-motion: reduce) {
  .aside-aurora {
    animation: none !important;
  }

  .aside-spotlight,
  .aside-demo-link,
  .demo-arrow,
  .mode-pill,
  .mode-tabs button,
  .field-collapse {
    transition: none !important;
  }
}
</style>
