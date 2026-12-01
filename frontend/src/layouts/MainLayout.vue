<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, RouterView, useRouter } from 'vue-router'

import { fetchHealth } from '@/api/health'
import type { HealthResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'

interface NavItem {
  path: string
  title: string
  adminOnly?: boolean
}

type HealthViewState = 'checking' | 'ok' | 'degraded' | 'offline'

const router = useRouter()
const auth = useAuthStore()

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
  auth.logout()
  ElMessage.success('已退出登录')
  void router.push({ name: 'login' })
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
          <span class="brand-mark" aria-hidden="true">浙</span>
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
        <el-tooltip placement="bottom" :show-after="150">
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

        <el-dropdown trigger="click" placement="bottom-end" popper-class="user-dropdown">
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
  background: var(--bg);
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
  background: rgba(250, 249, 246, 0.86);
  border-bottom: 1px solid var(--line);
  backdrop-filter: blur(16px);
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
  gap: 9px;
  align-items: center;
  min-width: 0;
}

.brand-mark {
  display: grid;
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  color: #fff;
  background: var(--indigo);
  border-radius: 8px;
  font-size: 14px;
  font-weight: 600;
  place-items: center;
}

.brand-text {
  overflow: hidden;
  color: var(--ink);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.01em;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-capsule {
  display: flex;
  gap: 2px;
  align-items: center;
  padding: 3px;
  background: rgba(15, 23, 42, 0.045);
  border-radius: 999px;
}

.nav-pill {
  padding: 6px 16px;
  color: var(--ink-faint);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    box-shadow 0.18s ease;
}

.nav-pill:hover {
  color: var(--ink-soft);
}

.nav-pill.is-active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.1);
  font-weight: 600;
}

.health-indicator {
  display: grid;
  width: 24px;
  height: 24px;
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
    background-color 0.2s ease,
    box-shadow 0.2s ease;
}

.health-indicator.is-ok::before {
  background: var(--success);
  box-shadow: 0 0 0 3px rgba(47, 125, 91, 0.1);
}

.health-indicator.is-degraded::before {
  background: #b45309;
  box-shadow: 0 0 0 3px rgba(180, 83, 9, 0.1);
}

.health-indicator.is-offline::before {
  background: var(--cinnabar);
  box-shadow: 0 0 0 3px rgba(184, 59, 42, 0.1);
}

.health-indicator.is-checking::before {
  animation: health-pulse 1.2s ease-in-out infinite;
}

.user-avatar {
  display: grid;
  width: 30px;
  height: 30px;
  padding: 0;
  color: #fff;
  background: var(--indigo);
  border: 0;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  place-items: center;
  transition: box-shadow 0.18s ease;
}

.user-avatar:hover {
  box-shadow: 0 0 0 3px var(--indigo-soft);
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
    gap: 8px;
    padding: 0 10px;
  }

  .brand-text {
    display: none;
  }

  .nav-center {
    justify-self: center;
    min-width: 0;
  }

  .nav-capsule {
    justify-content: center;
    max-width: 100%;
    overflow: hidden;
  }

  .nav-pill {
    padding: 6px 9px;
    font-size: 12px;
  }

  .nav-right {
    gap: 4px;
  }
}

@media (max-width: 400px) {
  .nav-pill {
    padding: 6px 7px;
    font-size: 11.5px;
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
  border-radius: 12px !important;
  box-shadow: var(--shadow-pop) !important;
}

.user-menu {
  min-width: 190px;
  padding: 6px;
  overflow: hidden;
  background: var(--surface);
  border-radius: 12px;
}

.user-summary {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 9px 11px 10px;
  margin-bottom: 4px;
  border-bottom: 1px solid var(--line);
}

.user-summary strong {
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
}

.user-summary span {
  color: var(--ink-faint);
  font-size: 11px;
}

.logout-button {
  width: 100%;
  padding: 8px 11px;
  color: var(--ink-soft);
  text-align: left;
  background: transparent;
  border: 0;
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.logout-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}
</style>
