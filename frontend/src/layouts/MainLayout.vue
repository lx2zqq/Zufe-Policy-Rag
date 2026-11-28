<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { fetchHealth } from '@/api/health'
import { useAuthStore } from '@/stores/auth'

interface NavItem {
  path: string
  title: string
  mark: string
  index: string
  adminOnly?: boolean
}

type HealthViewState = 'checking' | 'ok' | 'degraded' | 'offline'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const navItems: NavItem[] = [
  { path: '/chat', title: '智能问答', mark: '问', index: '01' },
  { path: '/versions', title: '政策版本', mark: '版', index: '02' },
  { path: '/processes', title: '办事流程', mark: '流', index: '03' },
  { path: '/notices', title: '时效通知', mark: '时', index: '04' },
  { path: '/admin', title: '管理后台', mark: '管', index: '05', adminOnly: true },
]

const visibleNav = computed(() => navItems.filter((item) => !item.adminOnly || auth.isAdmin))
const routeTitle = computed(() => String(route.meta.title ?? '工作台'))
const userInitial = computed(() => auth.user?.username.slice(0, 1).toUpperCase() ?? '访')
const roleLabel = computed(() => (auth.isAdmin ? '管理员' : '学生'))

const healthState = ref<HealthViewState>('checking')
const healthCopy = computed(() => {
  const labels: Record<HealthViewState, string> = {
    checking: '检测服务',
    ok: '服务正常',
    degraded: '数据库异常',
    offline: '连接中断',
  }
  return labels[healthState.value]
})

let healthTimer: number | undefined

async function refreshHealth(): Promise<void> {
  try {
    const result = await fetchHealth()
    healthState.value = result.status === 'ok' ? 'ok' : 'degraded'
  } catch {
    healthState.value = 'offline'
  }
}

function handleUserCommand(command: string | number | object): void {
  if (command === 'logout') {
    auth.logout()
    ElMessage.success('已退出登录')
    void router.push({ name: 'login' })
  }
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
  <div class="shell">
    <aside class="rail">
      <RouterLink class="brand" to="/chat" aria-label="返回智能问答">
        <span class="brand-seal" aria-hidden="true">浙</span>
        <span class="brand-copy">
          <strong>浙财政策</strong>
          <small>学生政策知识库</small>
        </span>
      </RouterLink>

      <nav class="nav" aria-label="主导航">
        <RouterLink
          v-for="item in visibleNav"
          :key="item.path"
          :to="item.path"
          class="nav-link"
        >
          <span class="nav-mark" aria-hidden="true">{{ item.mark }}</span>
          <span class="nav-title">{{ item.title }}</span>
          <span class="nav-index" aria-hidden="true">{{ item.index }}</span>
        </RouterLink>
      </nav>

      <div class="rail-foot">
        <span class="rail-rule" aria-hidden="true"></span>
        <p>只呈现公开制度原文，不替代学校有关部门的正式解释。</p>
      </div>
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div class="crumb">
          <span>校务知识库</span>
          <i aria-hidden="true">/</i>
          <strong>{{ routeTitle }}</strong>
        </div>

        <div class="topbar-actions">
          <span class="health-pill" :class="`is-${healthState}`">
            <i class="health-dot" aria-hidden="true"></i>
            {{ healthCopy }}
          </span>

          <el-dropdown trigger="click" @command="handleUserCommand">
            <button class="user-trigger" type="button">
              <span class="user-avatar">{{ userInitial }}</span>
              <span class="user-meta">
                <strong>{{ auth.user?.username ?? '未登录' }}</strong>
                <small>{{ roleLabel }}</small>
              </span>
              <span class="user-caret" aria-hidden="true">⌄</span>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="logout">退出登录</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <main class="content">
        <RouterView />
      </main>
    </div>
  </div>
</template>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: 250px minmax(0, 1fr);
  min-height: 100vh;
}

.rail {
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  flex-direction: column;
  height: 100vh;
  padding: 28px 20px 22px;
  overflow: hidden;
  color: #e8e1d3;
  background:
    radial-gradient(circle at 20% 12%, rgba(201, 101, 85, 0.16), transparent 32%),
    repeating-linear-gradient(
      135deg,
      transparent 0,
      transparent 17px,
      rgba(255, 255, 255, 0.018) 18px
    ),
    #18241f;
}

.rail::after {
  position: absolute;
  top: 0;
  right: 0;
  width: 1px;
  height: 100%;
  content: '';
  background: linear-gradient(transparent, rgba(201, 101, 85, 0.6), transparent);
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 4px 6px;
}

.brand-seal {
  display: grid;
  flex: 0 0 auto;
  width: 43px;
  height: 43px;
  color: #fff7ea;
  background: var(--cinnabar);
  border: 1px solid rgba(255, 247, 234, 0.55);
  box-shadow: inset 0 0 0 3px var(--cinnabar);
  border-radius: 2px;
  font-family: var(--font-display);
  font-size: 22px;
  place-items: center;
}

.brand-copy {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
}

.brand-copy strong {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.brand-copy small {
  margin-top: 2px;
  color: rgba(232, 225, 211, 0.48);
  font-size: 10px;
  letter-spacing: 0.13em;
}

.nav {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 54px;
}

.nav-link {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr) auto;
  gap: 11px;
  align-items: center;
  padding: 10px 8px 10px 10px;
  color: rgba(232, 225, 211, 0.6);
  border-left: 2px solid transparent;
  transition:
    color 0.22s ease,
    border-color 0.22s ease,
    background-color 0.22s ease;
}

.nav-link:hover {
  color: #f8f2e6;
  background: rgba(255, 255, 255, 0.035);
}

.nav-link.router-link-active {
  color: #fff9ed;
  background: rgba(255, 255, 255, 0.055);
  border-left-color: var(--cinnabar-soft);
}

.nav-mark {
  display: grid;
  width: 27px;
  height: 27px;
  color: rgba(232, 225, 211, 0.54);
  border: 1px solid rgba(232, 225, 211, 0.18);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 12px;
  place-items: center;
  transition:
    color 0.22s ease,
    border-color 0.22s ease;
}

.nav-link.router-link-active .nav-mark {
  color: #fff7ea;
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.nav-title {
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0.04em;
}

.nav-index {
  color: rgba(232, 225, 211, 0.25);
  font-family: Georgia, serif;
  font-size: 10px;
}

.rail-foot {
  margin-top: auto;
  padding: 0 8px;
}

.rail-rule {
  display: block;
  width: 32px;
  height: 1px;
  margin-bottom: 14px;
  background: rgba(232, 225, 211, 0.25);
}

.rail-foot p {
  margin: 0;
  color: rgba(232, 225, 211, 0.36);
  font-size: 10px;
  line-height: 1.8;
}

.workspace {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 68px;
  padding: 0 clamp(20px, 3.2vw, 48px);
  background: rgba(240, 234, 223, 0.86);
  border-bottom: 1px solid var(--line);
  backdrop-filter: blur(14px);
}

.crumb {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  color: var(--ink-faint);
  font-size: 12px;
}

.crumb i {
  color: var(--line-strong);
  font-style: normal;
}

.crumb strong {
  overflow: hidden;
  color: var(--ink-soft);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar-actions {
  display: flex;
  align-items: center;
  gap: 20px;
}

.health-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 10px;
  color: var(--ink-faint);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
  background: rgba(251, 248, 241, 0.56);
}

.health-dot {
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
}

.health-pill.is-ok {
  color: var(--moss);
}

.health-pill.is-degraded {
  color: #9b631f;
}

.health-pill.is-offline {
  color: var(--cinnabar);
}

.health-pill.is-checking .health-dot {
  animation: health-pulse 1.2s ease-in-out infinite;
}

.user-trigger {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 4px;
  color: var(--ink);
  background: transparent;
  border: 0;
  cursor: pointer;
  border-radius: 999px;
}

.user-avatar {
  display: grid;
  width: 33px;
  height: 33px;
  color: var(--surface);
  background: var(--ink);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.user-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  line-height: 1.25;
}

.user-meta strong {
  max-width: 120px;
  overflow: hidden;
  font-size: 12px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.user-meta small {
  color: var(--ink-faint);
  font-size: 10px;
}

.user-caret {
  margin-left: 2px;
  color: var(--ink-faint);
  font-size: 14px;
}

.content {
  flex: 1;
  padding: clamp(24px, 3.5vw, 48px);
}

@keyframes health-pulse {
  0%,
  100% {
    opacity: 0.35;
  }
  50% {
    opacity: 1;
  }
}

@media (max-width: 900px) {
  .shell {
    grid-template-columns: 1fr;
  }

  .rail {
    position: relative;
    height: auto;
    padding: 16px 18px 10px;
  }

  .rail::after {
    top: auto;
    bottom: 0;
    width: 100%;
    height: 1px;
  }

  .brand-seal {
    width: 36px;
    height: 36px;
    font-size: 18px;
  }

  .brand-copy strong {
    font-size: 16px;
  }

  .nav {
    flex-direction: row;
    gap: 4px;
    padding-bottom: 10px;
    margin-top: 14px;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .nav::-webkit-scrollbar {
    display: none;
  }

  .nav-link {
    grid-template-columns: auto auto;
    flex: 0 0 auto;
    gap: 7px;
    padding: 8px 12px;
    border-bottom: 2px solid transparent;
    border-left: 0;
  }

  .nav-link.router-link-active {
    border-bottom-color: var(--cinnabar-soft);
    border-left-color: transparent;
  }

  .nav-mark,
  .nav-index {
    display: none;
  }

  .rail-foot {
    display: none;
  }

  .topbar {
    min-height: 58px;
  }
}

@media (max-width: 640px) {
  .crumb > span,
  .crumb > i {
    display: none;
  }

  .user-meta {
    display: none;
  }

  .topbar-actions {
    gap: 10px;
  }

  .health-pill {
    padding: 5px 8px;
  }

  .content {
    padding: 20px 16px 32px;
  }
}
</style>
