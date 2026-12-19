<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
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
import DocumentAdmin from '@/components/admin/DocumentAdmin.vue'
import FeedbackAdmin from '@/components/admin/FeedbackAdmin.vue'
import HealthDashboard from '@/components/admin/HealthDashboard.vue'
import NoticeAdmin from '@/components/admin/NoticeAdmin.vue'
import ProcessAdmin from '@/components/admin/ProcessAdmin.vue'
import RelationAdmin from '@/components/admin/RelationAdmin.vue'
import RuleAdmin from '@/components/admin/RuleAdmin.vue'
import UserAdmin from '@/components/admin/UserAdmin.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage } from '@/utils/display'

defineOptions({ name: 'AdminView' })

type TabKey =
  | 'documents'
  | 'relations'
  | 'notices'
  | 'feedbacks'
  | 'processes'
  | 'rules'
  | 'users'

interface TabItem {
  key: TabKey
  label: string
}

const tabs: TabItem[] = [
  { key: 'documents', label: '文档' },
  { key: 'relations', label: '版本关系' },
  { key: 'notices', label: '通知' },
  { key: 'feedbacks', label: '反馈' },
  { key: 'processes', label: '办事清单' },
  { key: 'rules', label: '核对规则' },
  { key: 'users', label: '用户' },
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
const activeTab = ref<TabKey>(readRouteTab() ?? 'documents')
const noticeRefreshToken = ref(0)
const authRetryLoading = ref(false)
const authRetryError = ref('')

let syncPollTimer: number | undefined
let wasSyncRunning = false
let viewActive = true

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
  const target = tab === 'documents' ? undefined : tab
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
    } else if (activeTab.value !== 'documents') {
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
    const tabFromRoute = readRouteTab() ?? 'documents'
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
      // 刷新后接管到后台同步完成的场景：自动刷新健康报告与通知管理列表。
      if (busyAction.value !== 'sync') {
        freshness.bumpNotices()
        noticeRefreshToken.value += 1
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

function handlePoliciesChanged(payload?: { notices?: boolean }): void {
  freshness.bumpPolicies()
  // 政策变化会影响核对规则引用到的来源，需让前台核对页缓存失效。
  freshness.bumpAssistanceRules()
  // 政策转通知后通知库同样变化，需要让前台通知页静默刷新。
  if (payload?.notices) {
    freshness.bumpNotices()
  }
  void loadReport()
}

function handleNoticesChanged(payload?: { policies?: boolean }): void {
  freshness.bumpNotices()
  // 通知变化会影响核对规则引用到的来源，需让前台核对页缓存失效。
  freshness.bumpAssistanceRules()
  // 通知转政策后政策库同样变化。
  if (payload?.policies) {
    freshness.bumpPolicies()
  }
  void loadReport()
}

function handleProcessesChanged(): void {
  freshness.bumpProcesses()
  void loadReport()
}

function handleRulesChanged(): void {
  freshness.bumpAssistanceRules()
}

async function handleRebuild(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '补全缺失向量并重建 BM25 索引，期间检索可能短暂变慢。',
      '重建索引',
      {
        confirmButtonText: '开始',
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
    const summary = `政策 ${result.embedded_policy_chunks} 条 · 通知切片 ${result.embedded_notices} 条 · 失败 ${result.failed} 条 · ${result.elapsed_seconds}s`
    if (result.failed > 0) {
      ElMessage.warning(summary)
    } else {
      ElMessage.success(summary)
    }
    // 索引重建影响政策与通知的检索结果，两处前台数据都需要刷新。
    freshness.bumpPolicies()
    freshness.bumpNotices()
    await loadReport()
  } catch (error) {
    ElMessage.error(errorMessage(error, '索引重建失败'))
  } finally {
    busyAction.value = null
  }
}

async function handleSyncNotices(mode: NoticeSyncMode): Promise<void> {
  try {
    await ElMessageBox.confirm(
      mode === 'incremental'
        ? '抓取最近新增通知，并自动完成图片解析、向量化与索引刷新。'
        : '按本学期全量同步，可能需要较长时间。',
      '同步通知',
      {
        confirmButtonText: '开始',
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
    const summary = `新增 ${result.added_count} · 更新 ${result.updated_count} · ${result.last_elapsed_seconds.toFixed(1)}s`
    if (result.last_error) {
      ElMessage.warning(`${summary}（${result.last_error}）`)
    } else {
      ElMessage.success(summary)
    }
    freshness.bumpNotices()
    await Promise.all([loadReport(), loadSyncStatus()])
    // 通知快照已变化，联动通知管理列表重新拉取。
    noticeRefreshToken.value += 1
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
      />

      <nav class="admin-tabs" aria-label="管理模块">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          :class="{ active: activeTab === tab.key }"
          @click="selectTab(tab.key)"
        >
          {{ tab.label }}
        </button>
      </nav>

      <div class="admin-content">
        <KeepAlive>
          <DocumentAdmin
            v-if="activeTab === 'documents'"
            @changed="handlePoliciesChanged"
          />
          <RelationAdmin
            v-else-if="activeTab === 'relations'"
            @changed="handlePoliciesChanged"
          />
          <NoticeAdmin
            v-else-if="activeTab === 'notices'"
            :refresh-token="noticeRefreshToken"
            @changed="handleNoticesChanged"
          />
          <FeedbackAdmin
            v-else-if="activeTab === 'feedbacks'"
            @changed="loadReport"
          />
          <ProcessAdmin
            v-else-if="activeTab === 'processes'"
            @changed="handleProcessesChanged"
          />
          <RuleAdmin
            v-else-if="activeTab === 'rules'"
            @changed="handleRulesChanged"
          />
          <UserAdmin v-else @changed="loadReport" />
        </KeepAlive>
      </div>
    </template>
  </section>
</template>

<style scoped>
.admin-page {
  padding-top: 16px;
}

.admin-tabs {
  display: flex;
  gap: 2px;
  width: fit-content;
  max-width: 100%;
  padding: 3px;
  margin: 18px 0 16px;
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
  padding: 6px 17px;
  color: var(--ink-faint);
  white-space: nowrap;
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

.admin-tabs button:hover {
  color: var(--ink-soft);
}

.admin-tabs button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 600;
}

.admin-content {
  animation: admin-fade var(--dur) var(--ease);
}

.auth-retry-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  align-items: flex-start;
  padding: 24px;
  margin-top: 8px;
}

@keyframes admin-fade {
  from {
    opacity: 0;
    transform: translateY(3px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
