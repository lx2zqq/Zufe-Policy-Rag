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
    errorMessage.value = '年级应为四位数字，例如 2023'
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
    ElMessage.success('账号已创建，欢迎使用')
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
    <section class="story">
      <div class="story-grain" aria-hidden="true"></div>

      <div class="story-brand">
        <span class="mini-seal">浙</span>
        <span>
          <strong>浙江财经大学</strong>
          <small>学生政策知识库</small>
        </span>
      </div>

      <div class="story-main">
        <p class="overline">政策查询 · 版本对照 · 原文溯源</p>
        <h1>政策有据<br /><em>问答可溯</em></h1>
        <p class="lead">从公开条款出发，辨明版本与时效。</p>
      </div>

      <div class="story-index" aria-label="系统能力">
        <div>
          <span>01</span>
          <p>版本感知</p>
        </div>
        <div>
          <span>02</span>
          <p>混合检索</p>
        </div>
        <div>
          <span>03</span>
          <p>引用校验</p>
        </div>
      </div>

      <div class="mega-seal" aria-hidden="true">
        <span>浙</span>
      </div>
    </section>

    <section class="auth">
      <div class="auth-panel">
        <div class="form-head">
          <p class="form-kicker">学生与管理员入口</p>
          <h2>{{ mode === 'login' ? '登入知识库' : '建立学生账号' }}</h2>
        </div>

        <div class="mode-switch" role="tablist" aria-label="登录或注册">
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
              placeholder="请输入用户名"
            />
          </label>

          <label class="field">
            <span>密码</span>
            <el-input
              v-model="loginForm.password"
              type="password"
              size="large"
              autocomplete="current-password"
              placeholder="请输入密码"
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
            进入工作台
          </el-button>

          <p class="form-note">管理员账号由后端初始化命令创建，使用同一入口登录。</p>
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
                placeholder="如 2023，可留空"
              />
            </label>

            <label class="field">
              <span>学生类别</span>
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
            创建账号并进入
          </el-button>

          <p class="form-note">年级与类别仅用于带入适用的政策版本，可稍后调整。</p>
        </form>
      </div>

      <footer class="auth-footer">
        <span>浙江财经大学 · 学生政策问答系统</span>
        <span>Phase 1</span>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  display: grid;
  grid-template-columns: minmax(0, 1.18fr) minmax(440px, 0.82fr);
  min-height: 100vh;
}

.story {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 100vh;
  padding: clamp(30px, 4vw, 54px) clamp(32px, 5vw, 76px);
  overflow: hidden;
  color: #efe7d8;
  background:
    radial-gradient(circle at 78% 18%, rgba(159, 49, 40, 0.26), transparent 34%),
    radial-gradient(circle at 10% 88%, rgba(170, 134, 82, 0.1), transparent 32%),
    #18251f;
}

.story::before {
  position: absolute;
  top: 0;
  right: 0;
  width: 1px;
  height: 100%;
  content: '';
  background: linear-gradient(transparent, rgba(201, 101, 85, 0.8), transparent);
}

.story-grain {
  position: absolute;
  inset: 0;
  pointer-events: none;
  opacity: 0.4;
  background:
    repeating-linear-gradient(
      0deg,
      transparent 0,
      transparent 63px,
      rgba(239, 231, 216, 0.035) 64px
    ),
    repeating-linear-gradient(
      90deg,
      transparent 0,
      transparent 63px,
      rgba(239, 231, 216, 0.025) 64px
    );
}

.story-brand {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 12px;
  animation: rise-in 0.65s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.mini-seal {
  display: grid;
  width: 39px;
  height: 39px;
  color: #f8f0e1;
  background: var(--cinnabar);
  border: 1px solid rgba(248, 240, 225, 0.55);
  border-radius: 2px;
  font-family: var(--font-display);
  font-size: 20px;
  place-items: center;
}

.story-brand > span:last-child {
  display: flex;
  flex-direction: column;
  line-height: 1.4;
}

.story-brand strong {
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.story-brand small {
  color: rgba(239, 231, 216, 0.42);
  font-size: 10px;
  letter-spacing: 0.16em;
}

.story-main {
  position: relative;
  z-index: 2;
  max-width: 680px;
  padding-top: clamp(90px, 14vh, 150px);
  animation: rise-in 0.8s 0.08s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.overline {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0 0 28px;
  color: rgba(239, 231, 216, 0.5);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.18em;
}

.overline::before {
  width: 34px;
  height: 1px;
  content: '';
  background: var(--cinnabar-soft);
}

.story h1 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(66px, 8vw, 112px);
  font-weight: 500;
  letter-spacing: -0.05em;
  line-height: 0.98;
}

.story h1 em {
  color: #d77a66;
  font-style: normal;
}

.lead {
  max-width: 390px;
  margin: 34px 0 0;
  color: rgba(239, 231, 216, 0.54);
  font-size: 14px;
  letter-spacing: 0.05em;
}

.story-index {
  position: relative;
  z-index: 2;
  display: flex;
  gap: clamp(28px, 4vw, 58px);
  padding-top: 26px;
  margin-top: auto;
  border-top: 1px solid rgba(239, 231, 216, 0.12);
  animation: rise-in 0.8s 0.22s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.story-index div {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.story-index span {
  color: rgba(239, 231, 216, 0.25);
  font-family: Georgia, serif;
  font-size: 10px;
}

.story-index p {
  margin: 0;
  color: rgba(239, 231, 216, 0.56);
  font-size: 11px;
  letter-spacing: 0.12em;
}

.mega-seal {
  position: absolute;
  right: -86px;
  bottom: 10%;
  display: grid;
  width: clamp(250px, 30vw, 430px);
  height: clamp(250px, 30vw, 430px);
  color: rgba(239, 231, 216, 0.035);
  border: 1px solid rgba(239, 231, 216, 0.09);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: clamp(120px, 17vw, 250px);
  place-items: center;
  transform: rotate(-8deg);
  animation: seal-arrive 1.4s 0.3s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.mega-seal::before {
  position: absolute;
  inset: 22px;
  content: '';
  border: 1px solid rgba(239, 231, 216, 0.06);
  border-radius: 50%;
}

.auth {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-height: 100vh;
  padding: 50px clamp(28px, 5vw, 76px) 28px;
  overflow: hidden;
  background:
    radial-gradient(circle at 90% 8%, rgba(170, 134, 82, 0.13), transparent 28%),
    repeating-linear-gradient(
      135deg,
      transparent 0,
      transparent 42px,
      rgba(25, 36, 31, 0.018) 43px
    ),
    var(--paper);
}

.auth::before {
  position: absolute;
  top: 8%;
  left: 0;
  color: rgba(25, 36, 31, 0.04);
  content: '问';
  font-family: var(--font-display);
  font-size: 320px;
  line-height: 1;
  pointer-events: none;
  transform: translateX(-38%);
}

.auth-panel {
  position: relative;
  z-index: 2;
  width: min(100%, 430px);
  margin: 0 auto;
  animation: form-arrive 0.7s 0.14s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.form-head {
  margin-bottom: 30px;
}

.form-kicker {
  margin: 0 0 9px;
  color: var(--cinnabar);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.18em;
}

.form-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(31px, 3vw, 40px);
  font-weight: 600;
  letter-spacing: -0.02em;
}

.mode-switch {
  display: flex;
  gap: 26px;
  margin-bottom: 26px;
  border-bottom: 1px solid var(--line);
}

.mode-switch button {
  position: relative;
  padding: 0 0 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.06em;
  cursor: pointer;
}

.mode-switch button::after {
  position: absolute;
  bottom: -1px;
  left: 0;
  width: 100%;
  height: 2px;
  content: '';
  background: var(--cinnabar);
  transform: scaleX(0);
  transform-origin: left;
  transition: transform 0.25s ease;
}

.mode-switch button.active {
  color: var(--ink);
}

.mode-switch button.active::after {
  transform: scaleX(1);
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.field > span {
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.field :deep(.el-input__wrapper),
.field :deep(.el-select__wrapper) {
  min-height: 47px;
  background: rgba(255, 253, 248, 0.72);
  box-shadow: 0 0 0 1px var(--line) inset;
}

.field :deep(.el-input__wrapper:hover),
.field :deep(.el-select__wrapper:hover) {
  box-shadow: 0 0 0 1px var(--line-strong) inset;
}

.field :deep(.el-input__wrapper.is-focus),
.field :deep(.el-select__wrapper.is-focused) {
  box-shadow: 0 0 0 1px var(--cinnabar) inset;
}

.field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}

.full-width {
  width: 100%;
}

.submit-button {
  width: 100%;
  height: 48px;
  margin-top: 2px;
  letter-spacing: 0.14em;
}

.form-note {
  margin: 2px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.7;
  text-align: center;
}

.auth-footer {
  position: absolute;
  right: clamp(28px, 5vw, 76px);
  bottom: 24px;
  left: clamp(28px, 5vw, 76px);
  z-index: 3;
  display: flex;
  justify-content: space-between;
  color: var(--ink-faint);
  font-size: 10px;
  letter-spacing: 0.08em;
}

@keyframes rise-in {
  from {
    opacity: 0;
    transform: translateY(20px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes form-arrive {
  from {
    opacity: 0;
    transform: translateY(26px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes seal-arrive {
  from {
    opacity: 0;
    transform: rotate(-18deg) scale(0.9);
  }
  to {
    opacity: 1;
    transform: rotate(-8deg) scale(1);
  }
}

@media (max-width: 1020px) {
  .login-page {
    grid-template-columns: minmax(0, 1fr) minmax(420px, 0.9fr);
  }

  .story {
    padding: 36px 40px;
  }

  .story h1 {
    font-size: clamp(58px, 8vw, 82px);
  }

  .story-index {
    gap: 24px;
  }
}

@media (max-width: 860px) {
  .login-page {
    grid-template-columns: 1fr;
  }

  .story {
    min-height: auto;
    padding: 26px 26px 38px;
  }

  .story-main {
    padding-top: 54px;
  }

  .story h1 {
    font-size: clamp(52px, 13vw, 76px);
  }

  .lead {
    margin-top: 22px;
  }

  .story-index {
    display: none;
  }

  .mega-seal {
    right: -100px;
    bottom: -160px;
    width: 340px;
    height: 340px;
  }

  .auth {
    min-height: auto;
    padding: 46px 24px 64px;
  }

  .auth-footer {
    position: static;
    margin-top: 52px;
    padding: 0 8px;
  }
}

@media (max-width: 520px) {
  .story {
    padding: 22px 20px 30px;
  }

  .story-main {
    padding-top: 42px;
  }

  .overline {
    margin-bottom: 20px;
    font-size: 9px;
  }

  .story h1 {
    font-size: 49px;
  }

  .lead {
    font-size: 13px;
  }

  .auth {
    padding: 38px 18px 42px;
  }

  .field-row {
    grid-template-columns: 1fr;
  }

  .auth-footer {
    flex-direction: column;
    gap: 5px;
  }
}
</style>
