<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { fetchHealth } from '@/api/health'
import type { HealthResponse } from '@/api/types'
import BrandMark from '@/components/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'

interface NavItem {
  path: string
  title: string
  adminOnly?: boolean
}

type HealthViewState = 'checking' | 'ok' | 'degraded' | 'offline'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const chat = useChatStore()

const navItems: NavItem[] = [
  { path: '/chat', title: '问答' },
  { path: '/versions', title: '政策库' },
  { path: '/processes', title: '办事清单' },
  { path: '/notices', title: '通知' },
  { path: '/admin', title: '管理', adminOnly: true },
]

const visibleNav = computed(() => navItems.filter((item) => !item.adminOnly || auth.isAdmin))
const userInitial = computed(() => auth.user?.username.slice(0, 1).toUpperCase() ?? '访')
const userMeta = computed(() => {
  const parts = [auth.isAdmin ? '管理员' : '学生']
  if (auth.user?.grade) {
    parts.push(`${auth.user.grade}级`)
  }
  return parts.join(' · ')
})

const health = ref<HealthResponse | null>(null)
const healthState = ref<HealthViewState>('checking')
const healthTitle = computed(() => {
  const labels: Record<HealthViewState, string> = {
    checking: '正在检测服务',
    ok: '服务正常',
    degraded: '服务降级',
    offline: '连接中断',
  }
  return labels[healthState.value]
})

let healthTimer: number | undefined

async function refreshHealth(): Promise<void> {
  try {
    const result = await fetchHealth()
    health.value = result
    healthState.value = result.status === 'ok' ? 'ok' : 'degraded'
  } catch {
    health.value = null
    healthState.value = 'offline'
  }
}

function handleLogout(): void {
  chat.reset()
  auth.logout()
  ElMessage.success('已退出登录')
  void router.push({ name: 'login' })
}

function goLogin(): void {
  void router.push({
    name: 'login',
    query: { redirect: route.fullPath },
  })
}

onMounted(() => {
  void refreshHealth()
  healthTimer = window.setInterval(() => void refreshHealth(), 60_000)
})

onBeforeUnmount(() => {
  if (healthTimer !== undefined) {
    window.clearInterval(healthTimer)
  }
})
</script>

<template>
  <div class="app-shell">
    <header class="top-nav">
      <div class="nav-left">
        <RouterLink class="brand" to="/chat" aria-label="返回问答">
          <BrandMark :size="30" />
          <span class="brand-text">浙财政策</span>
        </RouterLink>
      </div>

      <nav class="nav-center" aria-label="主导航">
        <div class="nav-capsule">
          <RouterLink
            v-for="item in visibleNav"
            :key="item.path"
            :to="item.path"
            class="nav-pill"
            active-class="is-active"
          >
            {{ item.title }}
          </RouterLink>
        </div>
      </nav>

      <div class="nav-right">
        <el-tooltip placement="bottom" effect="light" :show-after="150">
          <template #content>
            <div class="health-tooltip">
              <strong>{{ healthTitle }}</strong>
              <template v-if="health">
                <span>{{ health.service }} · v{{ health.version }}</span>
                <span>数据库：{{ health.database.detail }}</span>
                <span>向量：{{ health.pgvector.detail }}</span>
                <span>BM25：{{ health.bm25.detail }}</span>
              </template>
              <span v-else>无法读取服务状态，请检查后端连接。</span>
            </div>
          </template>
          <button
            type="button"
            class="health-indicator"
            :class="`is-${healthState}`"
            :aria-label="healthTitle"
          ></button>
        </el-tooltip>

        <button
          v-if="!auth.isAuthenticated"
          type="button"
          class="login-entry"
          @click="goLogin"
        >
          登录
        </button>
        <el-dropdown
          v-else
          trigger="click"
          placement="bottom-end"
          popper-class="user-dropdown"
        >
          <button class="user-avatar" type="button" aria-label="账户菜单">
            {{ userInitial }}
          </button>
          <template #dropdown>
            <div class="user-menu">
              <div class="user-summary">
                <strong>{{ auth.user?.username ?? '未登录' }}</strong>
                <span>{{ userMeta }}</span>
              </div>
              <button type="button" class="logout-button" @click="handleLogout">
                退出登录
              </button>
            </div>
          </template>
        </el-dropdown>
      </div>
    </header>

    <main class="app-main">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  background: transparent;
}

.top-nav {
  position: sticky;
  top: 0;
  z-index: 50;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  gap: 16px;
  align-items: center;
  height: var(--nav-height);
  padding: 0 clamp(12px, 2.4vw, 28px);
  background: rgba(245, 244, 239, 0.8);
  border-bottom: 1px solid rgba(16, 24, 40, 0.07);
  box-shadow:
    inset 0 -1px 0 rgba(255, 255, 255, 0.55),
    0 10px 28px -26px rgba(30, 58, 95, 0.5);
  backdrop-filter: blur(18px) saturate(1.25);
}

.nav-left {
  justify-self: start;
  min-width: 0;
}

.nav-center {
  justify-self: center;
}

.nav-right {
  display: flex;
  gap: 10px;
  align-items: center;
  justify-self: end;
}

.brand {
  display: inline-flex;
  gap: 10px;
  align-items: center;
  min-width: 0;
  padding: 2px 4px 2px 0;
  border-radius: 10px;
}

.brand-text {
  overflow: hidden;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.045em;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-capsule {
  display: flex;
  gap: 2px;
  align-items: center;
  padding: 3px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.07),
    inset 0 0 0 1px rgba(16, 24, 40, 0.035);
}

.nav-pill {
  padding: 6px 17px;
  color: var(--ink-faint);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.nav-pill:hover {
  color: var(--ink-soft);
  background: rgba(255, 255, 255, 0.42);
}

.nav-pill.is-active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.9),
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 10px -4px rgba(30, 58, 95, 0.22);
  font-weight: 600;
}

.health-indicator {
  display: grid;
  width: 26px;
  height: 26px;
  padding: 0;
  background: transparent;
  border: 0;
  border-radius: 50%;
  cursor: help;
  place-items: center;
}

.health-indicator::before {
  width: 8px;
  height: 8px;
  content: '';
  background: var(--ink-muted);
  border-radius: 50%;
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.health-indicator:hover::before {
  transform: scale(1.15);
}

.health-indicator.is-ok::before {
  background: var(--success);
  box-shadow:
    0 0 0 3px rgba(47, 125, 91, 0.1),
    0 0 12px rgba(47, 125, 91, 0.2);
}

.health-indicator.is-degraded::before {
  background: var(--amber);
  box-shadow:
    0 0 0 3px rgba(180, 83, 9, 0.1),
    0 0 12px rgba(180, 83, 9, 0.18);
}

.health-indicator.is-offline::before {
  background: var(--cinnabar);
  box-shadow:
    0 0 0 3px rgba(178, 58, 43, 0.1),
    0 0 12px rgba(178, 58, 43, 0.18);
}

.health-indicator.is-checking::before {
  animation: health-pulse 1.2s var(--ease) infinite;
}

.login-entry {
  height: 32px;
  padding: 0 16px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.login-entry:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  transform: translateY(-1px);
}

.user-avatar {
  display: grid;
  width: 31px;
  height: 31px;
  padding: 0;
  color: #fff;
  background: linear-gradient(150deg, #33587f, #17304d);
  border: 0;
  border-radius: 50%;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.18),
    0 2px 6px -2px rgba(30, 58, 95, 0.4);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  place-items: center;
  transition:
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.user-avatar:hover {
  transform: translateY(-1px);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.2),
    0 0 0 3px rgba(30, 58, 95, 0.1),
    0 6px 14px -6px rgba(30, 58, 95, 0.45);
}

.app-main {
  min-height: calc(100vh - var(--nav-height));
}

@keyframes health-pulse {
  0%,
  100% {
    opacity: 0.3;
  }
  50% {
    opacity: 1;
  }
}

@media (max-width: 760px) {
  .top-nav {
    grid-template-columns: auto minmax(0, 1fr) auto;
    gap: 6px;
    padding: 0 8px;
  }

  .brand-text {
    display: none;
  }

  .brand {
    gap: 0;
  }

  .brand :deep(.brand-seal) {
    width: 26px;
    height: 26px;
  }

  .nav-center {
    justify-self: center;
    min-width: 0;
  }

  .nav-capsule {
    justify-content: center;
    max-width: 100%;
    padding: 2px;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .nav-capsule::-webkit-scrollbar {
    display: none;
  }

  .nav-pill {
    padding: 6px 8px;
    font-size: 13px;
  }

  .nav-right {
    gap: 4px;
  }
}

@media (max-width: 400px) {
  .nav-pill {
    padding: 6px 6.5px;
    font-size: 13px;
  }

  .health-indicator {
    width: 20px;
  }
}
</style>

<style>
.health-tooltip {
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-width: 300px;
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.65;
}

.health-tooltip strong {
  margin-bottom: 2px;
  color: var(--ink);
  font-size: 12px;
  font-weight: 600;
}

.user-dropdown {
  padding: 0 !important;
  border: 1px solid var(--line) !important;
  border-radius: 14px !important;
  box-shadow: var(--shadow-pop) !important;
}

.user-menu {
  min-width: 196px;
  padding: 6px;
  overflow: hidden;
  background: var(--surface);
  border-radius: 14px;
}

.user-summary {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 10px 12px 11px;
  margin-bottom: 4px;
  border-bottom: 1px solid var(--line);
}

.user-summary strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
}

.user-summary span {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
}

.logout-button {
  width: 100%;
  padding: 8px 12px;
  color: var(--ink-soft);
  text-align: left;
  background: transparent;
  border: 0;
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.logout-button:hover {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}
</style>
