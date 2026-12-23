<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  fetchHealthReport,
  fetchNoticeSyncStatus,
  rebuildIndex,
  syncNotices,
} from '@/api/admin'
import type {
  HealthReportResponse,
  NoticeSyncMode,
  NoticeSyncStatusResponse,
} from '@/api/admin'
import { ApiRequestError } from '@/api/http'
import FeedbackAdmin from '@/components/admin/FeedbackAdmin.vue'
import HealthDashboard from '@/components/admin/HealthDashboard.vue'
import RelationAdmin from '@/components/admin/RelationAdmin.vue'
import RuleAdmin from '@/components/admin/RuleAdmin.vue'
import UserAdmin from '@/components/admin/UserAdmin.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import { useSlidingIndicator } from '@/composables/useSlidingIndicator'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage } from '@/utils/display'

defineOptions({ name: 'AdminView' })

type TabKey = 'feedbacks' | 'relations' | 'rules' | 'users'

interface TabItem {
  key: TabKey
  label: string
}

const DEFAULT_TAB: TabKey = 'feedbacks'

const tabs: TabItem[] = [
  { key: 'feedbacks', label: '反馈审核' },
  { key: 'relations', label: '版本关系' },
  { key: 'rules', label: '核对规则' },
  { key: 'users', label: '用户管理' },
]

const VALID_TAB_KEYS = new Set<TabKey>(tabs.map((tab) => tab.key))
const SYNC_POLL_INTERVAL_MS = 4000

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const freshness = useFreshnessStore()
const report = ref<HealthReportResponse | null>(null)
const reportLoading = ref(true)
const reportError = ref('')
const syncStatus = ref<NoticeSyncStatusResponse | null>(null)
const syncStatusError = ref('')
const busyAction = ref<'rebuild' | 'sync' | null>(null)
const activeTab = ref<TabKey>(readRouteTab() ?? DEFAULT_TAB)
const adminTabsRef = ref<HTMLElement | null>(null)
type AdminTabInstance =
  | InstanceType<typeof FeedbackAdmin>
  | InstanceType<typeof RelationAdmin>
  | InstanceType<typeof RuleAdmin>
  | InstanceType<typeof UserAdmin>
const activeAdminRef = ref<AdminTabInstance | null>(null)
const authRetryLoading = ref(false)
const authRetryError = ref('')

const ADMIN_PANEL_COMPONENTS = {
  feedbacks: FeedbackAdmin,
  relations: RelationAdmin,
  rules: RuleAdmin,
  users: UserAdmin,
} satisfies Record<TabKey, unknown>

const activeAdminComponent = computed(() => ADMIN_PANEL_COMPONENTS[activeTab.value])

const { indicatorStyle: adminTabIndicatorStyle } = useSlidingIndicator(
  adminTabsRef,
  () => [activeTab.value, tabs.length],
  { scrollIntoView: true },
)

let syncPollTimer: number | undefined
let wasSyncRunning = false
let viewActive = true
let pendingFeedbackFocus = false

const needsUserRetry = computed(
  () => auth.isAuthenticated && !auth.user && !auth.loggingOut,
)

useBeforeUnloadGuard(() => busyAction.value !== null)

function readRouteTab(): TabKey | null {
  const raw = route.query.tab
  const value = Array.isArray(raw) ? raw[0] : raw
  if (typeof value === 'string' && VALID_TAB_KEYS.has(value as TabKey)) {
    return value as TabKey
  }
  return null
}

function syncTabQuery(tab: TabKey): void {
  if (route.name !== 'admin') {
    return
  }
  const target = tab === DEFAULT_TAB ? undefined : tab
  const raw = route.query.tab
  const current = Array.isArray(raw) ? raw[0] : raw
  if (current === target || (!current && !target)) {
    return
  }
  const nextQuery = { ...route.query }
  if (target) {
    nextQuery.tab = target
  } else {
    delete nextQuery.tab
  }
  void router.replace({ path: route.path, query: nextQuery })
}

function selectTab(tab: TabKey): void {
  if (tab !== 'feedbacks') {
    pendingFeedbackFocus = false
  }
  activeTab.value = tab
  syncTabQuery(tab)
}

function stopSyncPolling(): void {
  if (syncPollTimer !== undefined) {
    window.clearInterval(syncPollTimer)
    syncPollTimer = undefined
  }
}

function startSyncPolling(): void {
  if (syncPollTimer !== undefined) {
    return
  }
  syncPollTimer = window.setInterval(() => {
    if (!auth.isAdmin || auth.loggingOut || route.name !== 'admin') {
      stopSyncPolling()
      return
    }
    void loadSyncStatus({ silent: true })
  }, SYNC_POLL_INTERVAL_MS)
}

onMounted(() => {
  const tabFromRoute = readRouteTab()
  if (tabFromRoute) {
    activeTab.value = tabFromRoute
  } else if (route.query.tab) {
    // 旧版列表 Tab 链接已下线，清理失效参数并回到默认反馈审核。
    syncTabQuery(DEFAULT_TAB)
  }
  if (!auth.isAdmin || auth.loggingOut) {
    return
  }
  void loadReport()
  void loadSyncStatus()
})

onActivated(() => {
  if (route.name === 'admin') {
    const tabFromRoute = readRouteTab()
    if (tabFromRoute) {
      activeTab.value = tabFromRoute
    } else if (activeTab.value !== DEFAULT_TAB) {
      syncTabQuery(activeTab.value)
    }
  }
  if (auth.isAdmin && !auth.loggingOut) {
    void loadSyncStatus({ silent: true })
  }
  viewActive = true
})

onDeactivated(() => {
  viewActive = false
  stopSyncPolling()
})

onBeforeUnmount(() => {
  stopSyncPolling()
})

watch(
  () => route.query.tab,
  () => {
    if (!viewActive || route.name !== 'admin') {
      return
    }
    const tabFromRoute = readRouteTab() ?? DEFAULT_TAB
    if (activeTab.value !== tabFromRoute) {
      activeTab.value = tabFromRoute
    }
  },
)

watch(
  () => auth.isAuthenticated,
  (authenticated) => {
    if (!authenticated) {
      stopSyncPolling()
      wasSyncRunning = false
    }
  },
)

watch(
  () => auth.isAdmin,
  (isAdmin) => {
    if (isAdmin && !auth.loggingOut && !report.value) {
      void loadReport()
      void loadSyncStatus()
    }
  },
)

async function retryAuthCheck(): Promise<void> {
  if (authRetryLoading.value) {
    return
  }
  authRetryLoading.value = true
  authRetryError.value = ''
  try {
    const user = await auth.fetchCurrentUser()
    if (user.role !== 'admin') {
      ElMessage.warning({
        message: '仅管理员可访问管理页面，已返回问答',
        grouping: true,
      })
      await router.replace({ name: 'chat' })
      return
    }
    void loadReport()
    void loadSyncStatus()
  } catch (error) {
    if (
      error instanceof ApiRequestError &&
      (error.status === 401 || error.status === 403)
    ) {
      auth.logout()
      await router.replace({
        name: 'login',
        query: { redirect: route.fullPath },
      })
      return
    }
    authRetryError.value = errorMessage(error, '无法验证管理员身份，请检查网络后重试')
  } finally {
    authRetryLoading.value = false
  }
}

async function loadReport(): Promise<void> {
  reportLoading.value = true
  reportError.value = ''
  try {
    report.value = await fetchHealthReport()
  } catch (error) {
    reportError.value = errorMessage(error, '健康报告加载失败')
  } finally {
    reportLoading.value = false
  }
}

async function loadSyncStatus(options: { silent?: boolean } = {}): Promise<void> {
  if (!options.silent) {
    syncStatusError.value = ''
  }
  try {
    const nextStatus = await fetchNoticeSyncStatus()
    syncStatus.value = nextStatus
    if (nextStatus.running) {
      wasSyncRunning = true
      if (viewActive && route.name === 'admin') {
        startSyncPolling()
      }
      return
    }
    stopSyncPolling()
    if (wasSyncRunning) {
      wasSyncRunning = false
      // 刷新后接管到后台同步完成的场景：自动刷新健康报告与前台通知缓存。
      if (busyAction.value !== 'sync') {
        freshness.bumpNotices()
        freshness.bumpAssistanceRules()
        void loadReport()
      }
    }
  } catch (error) {
    if (!options.silent) {
      syncStatusError.value = errorMessage(error, '同步状态加载失败')
    }
  }
}

// 仪表盘的“刷新”同时更新健康报告与同步状态。
async function handleRefresh(): Promise<void> {
  await Promise.all([loadReport(), loadSyncStatus()])
}

function handleRelationsChanged(): void {
  freshness.bumpPolicies()
  // 版本关系会联动政策效力状态，并影响核对规则引用到的来源。
  freshness.bumpAssistanceRules()
  void loadReport()
}

function handleRulesChanged(): void {
  freshness.bumpAssistanceRules()
}

function handleAdminTabChanged(): void {
  if (activeTab.value === 'relations') {
    handleRelationsChanged()
    return
  }
  if (activeTab.value === 'rules') {
    handleRulesChanged()
    return
  }
  void loadReport()
}

function focusPendingFeedback(): void {
  const instance = activeAdminRef.value
  if (instance && 'focusPending' in instance && typeof instance.focusPending === 'function') {
    pendingFeedbackFocus = false
    instance.focusPending()
    return
  }
  if (activeTab.value === 'feedbacks') {
    pendingFeedbackFocus = true
  }
}

function handleAdminPanelAfterEnter(): void {
  if (activeTab.value !== 'feedbacks') {
    pendingFeedbackFocus = false
    return
  }
  if (pendingFeedbackFocus) {
    focusPendingFeedback()
  }
}

type HealthKpiKey = 'pending' | 'repealed' | 'expired' | 'feedback' | 'notices' | 'users'

async function handleKpiClick(key: HealthKpiKey): Promise<void> {
  if (key === 'pending') {
    await router.push({ path: '/policies', query: { status: 'pending_review' } })
    return
  }
  if (key === 'repealed') {
    await router.push({ path: '/policies', query: { status: 'repealed' } })
    return
  }
  if (key === 'expired') {
    await router.push({ path: '/notices', query: { expiredOnly: '1' } })
    return
  }
  if (key === 'notices') {
    await router.push({ path: '/notices', query: { semesterOnly: '0' } })
    return
  }
  if (key === 'feedback') {
    const switchingPanel = activeTab.value !== 'feedbacks'
    selectTab('feedbacks')
    if (switchingPanel) {
      // out-in 过渡期间新面板尚未挂载，待 after-enter 后再调用 focusPending。
      pendingFeedbackFocus = true
    }
    await nextTick()
    focusPendingFeedback()
    adminTabsRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    return
  }
  selectTab('users')
  await nextTick()
  adminTabsRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function handleRebuild(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '将重新整理政策与通知的搜索数据，期间检索可能短暂变慢。',
      '修复搜索索引',
      {
        confirmButtonText: '开始修复',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyAction.value = 'rebuild'
  try {
    const result = await rebuildIndex({ batch_size: 16 })
    if (result.failed > 0) {
      ElMessage.warning('搜索索引已更新，但部分内容暂未完成，请稍后重试。')
    } else {
      ElMessage.success('搜索索引已更新')
    }
    // 搜索索引更新影响政策与通知的检索结果，两处前台数据都需要刷新。
    freshness.bumpPolicies()
    freshness.bumpNotices()
    await loadReport()
  } catch (error) {
    ElMessage.error(errorMessage(error, '搜索索引修复失败'))
  } finally {
    busyAction.value = null
  }
}

async function handleSyncNotices(mode: NoticeSyncMode): Promise<void> {
  try {
    await ElMessageBox.confirm(
      mode === 'incremental'
        ? '同步最近新增通知，并自动更新搜索与图片内容。'
        : '按本学期全量同步通知，可能需要较长时间。',
      '同步通知',
      {
        confirmButtonText: '开始同步',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyAction.value = 'sync'
  try {
    const result = await syncNotices({
      mode,
      since_days: mode === 'incremental' ? 2 : undefined,
    })
    const summary = `新增 ${result.added_count} 条，更新 ${result.updated_count} 条`
    if (result.last_error) {
      ElMessage.warning(`${summary}（${result.last_error}）`)
    } else {
      ElMessage.success(`同步完成：${summary}`)
    }
    freshness.bumpNotices()
    freshness.bumpAssistanceRules()
    await Promise.all([loadReport(), loadSyncStatus()])
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知同步失败'))
    await loadSyncStatus()
  } finally {
    busyAction.value = null
  }
}
</script>

<template>
  <section class="page-shell admin-page">
    <div v-if="needsUserRetry" class="auth-retry-card surface">
      <ErrorBanner
        :message="authRetryError || auth.userLoadError || '暂时无法确认管理员身份，请检查网络后重试'"
      />
      <el-button type="primary" :loading="authRetryLoading" @click="retryAuthCheck">
        重新校验
      </el-button>
    </div>

    <template v-else>
      <HealthDashboard
        :report="report"
        :loading="reportLoading"
        :error="reportError"
        :busy="busyAction"
        :sync-status="syncStatus"
        :sync-status-error="syncStatusError"
        @refresh="handleRefresh"
        @rebuild="handleRebuild"
        @sync-notices="handleSyncNotices"
        @sync-status-refresh="loadSyncStatus"
        @kpi-click="handleKpiClick"
      />

      <nav ref="adminTabsRef" class="admin-tabs" aria-label="管理模块">
        <span
          class="sliding-indicator admin-tab-indicator"
          :style="adminTabIndicatorStyle"
          aria-hidden="true"
        ></span>
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          :class="{ active: activeTab === tab.key }"
          :aria-current="activeTab === tab.key ? 'page' : undefined"
          @click="selectTab(tab.key)"
        >
          {{ tab.label }}
        </button>
      </nav>

      <div class="admin-content">
        <Transition
          name="admin-panel"
          mode="out-in"
          @after-enter="handleAdminPanelAfterEnter"
        >
          <KeepAlive>
            <component
              :is="activeAdminComponent"
              :key="activeTab"
              ref="activeAdminRef"
              @changed="handleAdminTabChanged"
            />
          </KeepAlive>
        </Transition>
      </div>
    </template>
  </section>
</template>

<style scoped>
.admin-page {
  padding-top: 16px;
}

.admin-tabs {
  position: relative;
  display: flex;
  gap: 2px;
  width: fit-content;
  max-width: 100%;
  padding: 3px;
  margin: 18px 0 16px;
  scroll-margin-top: calc(var(--nav-height, 56px) + 12px);
  overflow-x: auto;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
  scrollbar-width: none;
}

.admin-tabs::-webkit-scrollbar {
  display: none;
}

.admin-tabs button {
  position: relative;
  z-index: 1;
  flex: 0 0 auto;
  padding: 6px 17px;
  color: var(--ink-faint);
  white-space: nowrap;
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--dur) var(--ease);
}

.admin-tabs button:hover {
  color: var(--ink-soft);
}

.admin-tabs button.active {
  color: var(--ink);
  background: transparent;
  box-shadow: none;
  font-weight: 600;
}

.admin-content {
  position: relative;
}

.admin-panel-enter-active {
  transition:
    opacity 180ms var(--ease),
    transform 180ms var(--ease);
}

.admin-panel-leave-active {
  transition: opacity 90ms var(--ease);
}

.admin-panel-enter-from {
  opacity: 0;
  transform: translateY(3px);
}

.admin-panel-leave-to {
  opacity: 0;
}

.auth-retry-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  align-items: flex-start;
  padding: 24px;
  margin-top: 8px;
}

@media (prefers-reduced-motion: reduce) {
  .admin-panel-enter-active,
  .admin-panel-leave-active {
    transition: none !important;
  }
}
</style>
