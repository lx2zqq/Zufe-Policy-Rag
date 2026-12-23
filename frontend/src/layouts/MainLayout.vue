<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import BrandMark from '@/components/BrandMark.vue'
import CalendarDialog from '@/components/CalendarDialog.vue'
import ProfileDialog from '@/components/ProfileDialog.vue'
import { useSlidingIndicator } from '@/composables/useSlidingIndicator'
import { useAuthStore } from '@/stores/auth'

interface NavItem {
  path: string
  title: string
  adminOnly?: boolean
  studentOnly?: boolean
}

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const profileVisible = ref(false)
const calendarVisible = ref(false)
const navCapsuleRef = ref<HTMLElement | null>(null)

const navItems: NavItem[] = [
  { path: '/chat', title: '问答' },
  { path: '/versions', title: '政策库' },
  { path: '/notices', title: '通知' },
  { path: '/processes', title: '办事清单' },
  { path: '/tasks', title: '我的事项', studentOnly: true },
  { path: '/admin', title: '管理中心', adminOnly: true },
]

const cachedViews = [
  'ChatView',
  'VersionCompareView',
  'ProcessView',
  'TasksView',
  'NoticeView',
  'AdminView',
]
// 退出登录或切换账号时 key 变化，KeepAlive 实例重建并清空全部页面缓存。
const keepAliveKey = computed(() => auth.user?.id ?? 'guest')

const visibleNav = computed(() =>
  navItems.filter((item) => {
    if (item.adminOnly && !auth.isAdmin) {
      return false
    }
    if (item.studentOnly && auth.isAdmin) {
      return false
    }
    return true
  }),
)
const userInitial = computed(() =>
  auth.user?.username.slice(0, 1).toUpperCase() ?? (auth.isAuthenticated ? '…' : '访'),
)

// 路由与可见导航项共同决定滑块位置；登录态/管理员身份切换后可见项变化会自动重测。
const { indicatorStyle: navIndicatorStyle } = useSlidingIndicator(
  navCapsuleRef,
  () => [route.path, visibleNav.value.map((item) => item.path).join('|')],
  { scrollIntoView: true },
)
const userMeta = computed(() => {
  if (auth.isAuthenticated && !auth.user) {
    return auth.userLoadError ? '身份校验暂不可用' : '正在加载资料'
  }
  const parts = [auth.isAdmin ? '管理员' : '学生']
  if (auth.user?.grade) {
    parts.push(`${auth.user.grade}级`)
  }
  return parts.join(' · ')
})

function openProfile(): void {
  profileVisible.value = true
}

function openCalendar(): void {
  calendarVisible.value = true
}

async function handleLogout(): Promise<void> {
  auth.setLoggingOut(true)
  try {
    await router.replace({ name: 'login' })
  } finally {
    auth.logout()
    auth.setLoggingOut(false)
  }
  ElMessage.success('已退出登录')
}

function goLogin(): void {
  void router.push({
    name: 'login',
    query: { redirect: route.fullPath },
  })
}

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
        <div ref="navCapsuleRef" class="nav-capsule">
          <span
            class="sliding-indicator nav-pill-indicator"
            :style="navIndicatorStyle"
            aria-hidden="true"
          ></span>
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
        <button
          v-if="!auth.isAuthenticated"
          type="button"
          class="login-entry"
          @click="goLogin"
        >
          登录
        </button>
        <template v-else>
          <button
            type="button"
            class="calendar-entry"
            :class="{ 'is-open': calendarVisible }"
            aria-label="打开校历"
            :aria-expanded="calendarVisible"
            @click="openCalendar"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <rect
                x="3.4"
                y="4.6"
                width="13.2"
                height="11.6"
                rx="2.2"
                fill="none"
                stroke="currentColor"
                stroke-width="1.3"
              />
              <path
                d="M3.4 8.2h13.2M6.9 3.1v3M13.1 3.1v3"
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-width="1.25"
              />
              <path
                d="M6.6 11h1.6M11.8 11h1.6M6.6 13.6h1.6M11.8 13.6h1.6"
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-width="1.2"
              />
            </svg>
            <span>校历</span>
          </button>
          <el-dropdown
            trigger="click"
            placement="bottom-end"
            popper-class="user-dropdown"
          >
          <button class="user-avatar" type="button" aria-label="账户菜单">
            {{ userInitial }}
          </button>
          <template #dropdown>
            <el-dropdown-menu class="user-menu">
              <li class="user-summary">
                <strong>
                  {{
                    auth.user?.username ??
                    (auth.isAuthenticated ? (auth.userLoadError ? '连接异常' : '加载中…') : '未登录')
                  }}
                </strong>
                <span>{{ userMeta }}</span>
              </li>
              <el-dropdown-item @click="openProfile">个人设置</el-dropdown-item>
              <el-dropdown-item divided class="logout-item" @click="handleLogout">
                退出登录
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
          </el-dropdown>
        </template>
      </div>
    </header>

    <main class="app-main">
      <RouterView v-if="!auth.loggingOut" v-slot="{ Component, route: currentRoute }">
        <Transition name="page-fade" mode="out-in">
          <KeepAlive :include="cachedViews" :key="keepAliveKey">
            <component :is="Component" :key="currentRoute.path" />
          </KeepAlive>
        </Transition>
      </RouterView>
    </main>

    <ProfileDialog v-model="profileVisible" />
    <CalendarDialog v-model="calendarVisible" />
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

.brand :deep(.brand-seal) {
  transition:
    transform var(--dur) var(--ease),
    filter var(--dur) var(--ease);
}

.brand:hover :deep(.brand-seal) {
  filter:
    drop-shadow(0 5px 10px rgba(20, 43, 72, 0.3))
    drop-shadow(0 0 6px rgba(214, 178, 122, 0.26));
  transform: translateY(-1px);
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
  position: relative;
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
  position: relative;
  z-index: 1;
  padding: 6px 17px;
  color: var(--ink-faint);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  transition: color var(--dur) var(--ease);
}

.nav-pill:hover:not(.is-active) {
  color: var(--ink-soft);
  background: rgba(255, 255, 255, 0.42);
}

.nav-pill.is-active {
  color: var(--ink);
  background: transparent;
  box-shadow: none;
  font-weight: 600;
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

.calendar-entry {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  height: 32px;
  padding: 0 11px;
  color: var(--ink-soft);
  background: rgba(255, 255, 255, 0.46);
  border: 1px solid rgba(16, 24, 40, 0.07);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.calendar-entry svg {
  width: 14px;
  height: 14px;
  color: var(--indigo);
  transform-origin: 50% 20%;
}

.calendar-entry.is-open svg {
  animation: calendar-nudge 420ms var(--ease);
}

.calendar-entry:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.14);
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

.user-avatar:active {
  transform: scale(0.95);
}

.app-main {
  position: relative;
  min-height: calc(100vh - var(--nav-height));
}

.page-fade-enter-active {
  transition:
    opacity 180ms var(--ease),
    transform 180ms var(--ease);
}

.page-fade-leave-active {
  transition: opacity 100ms var(--ease);
}

.page-fade-enter-from {
  opacity: 0;
  transform: translateY(4px);
}

.page-fade-leave-to {
  opacity: 0;
}

@keyframes calendar-nudge {
  0% {
    transform: rotate(0);
  }
  30% {
    transform: rotate(-9deg) translateY(-1px);
  }
  65% {
    transform: rotate(7deg);
  }
  100% {
    transform: rotate(0);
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
    --sliding-indicator-inset: 2px;
    justify-content: flex-start;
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

  .calendar-entry {
    padding: 0 8px;
  }

  .calendar-entry span {
    display: none;
  }
}

@media (max-width: 400px) {
  .nav-pill {
    padding: 6px 6.5px;
    font-size: 13px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .page-fade-enter-active,
  .page-fade-leave-active {
    transition: none !important;
  }
}
</style>

<style>
.user-dropdown {
  padding: 0 !important;
  border: 1px solid var(--line) !important;
  border-radius: 14px !important;
  box-shadow: var(--shadow-pop) !important;
}

.user-dropdown .user-menu {
  min-width: 196px;
  padding: 6px;
  margin: 0;
  overflow: hidden;
  background: var(--surface);
  border-radius: 14px;
  list-style: none;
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

.user-menu .el-dropdown-menu__item {
  padding: 8px 12px;
  color: var(--ink-soft);
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.5;
}

.user-menu .el-dropdown-menu__item:not(.is-disabled):hover,
.user-menu .el-dropdown-menu__item:not(.is-disabled):focus {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.user-menu .logout-item:not(.is-disabled):hover,
.user-menu .logout-item:not(.is-disabled):focus {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}
</style>
