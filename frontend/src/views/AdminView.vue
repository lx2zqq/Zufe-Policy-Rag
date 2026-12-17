<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, ref } from 'vue'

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
import DocumentAdmin from '@/components/admin/DocumentAdmin.vue'
import FeedbackAdmin from '@/components/admin/FeedbackAdmin.vue'
import HealthDashboard from '@/components/admin/HealthDashboard.vue'
import NoticeAdmin from '@/components/admin/NoticeAdmin.vue'
import ProcessAdmin from '@/components/admin/ProcessAdmin.vue'
import RelationAdmin from '@/components/admin/RelationAdmin.vue'
import RuleAdmin from '@/components/admin/RuleAdmin.vue'
import UserAdmin from '@/components/admin/UserAdmin.vue'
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

const auth = useAuthStore()
const freshness = useFreshnessStore()
const report = ref<HealthReportResponse | null>(null)
const reportLoading = ref(true)
const reportError = ref('')
const syncStatus = ref<NoticeSyncStatusResponse | null>(null)
const syncStatusError = ref('')
const busyAction = ref<'rebuild' | 'sync' | null>(null)
const activeTab = ref<TabKey>('documents')
const noticeRefreshToken = ref(0)

onMounted(() => {
  if (!auth.isAdmin || auth.loggingOut) {
    return
  }
  void loadReport()
  void loadSyncStatus()
})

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

async function loadSyncStatus(): Promise<void> {
  syncStatusError.value = ''
  try {
    syncStatus.value = await fetchNoticeSyncStatus()
  } catch (error) {
    syncStatusError.value = errorMessage(error, '同步状态加载失败')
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
        @click="activeTab = tab.key"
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
