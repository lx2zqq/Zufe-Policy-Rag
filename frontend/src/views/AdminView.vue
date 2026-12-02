<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, ref } from 'vue'

import {
  fetchHealthReport,
  rebuildIndex,
  refreshNotices,
} from '@/api/admin'
import type { HealthReportResponse } from '@/api/admin'
import DocumentAdmin from '@/components/admin/DocumentAdmin.vue'
import FeedbackAdmin from '@/components/admin/FeedbackAdmin.vue'
import HealthDashboard from '@/components/admin/HealthDashboard.vue'
import NoticeAdmin from '@/components/admin/NoticeAdmin.vue'
import ProcessAdmin from '@/components/admin/ProcessAdmin.vue'
import RelationAdmin from '@/components/admin/RelationAdmin.vue'
import { errorMessage } from '@/utils/display'

type TabKey = 'documents' | 'relations' | 'notices' | 'feedbacks' | 'processes'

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
]

const report = ref<HealthReportResponse | null>(null)
const reportLoading = ref(true)
const reportError = ref('')
const busyAction = ref<'rebuild' | 'refresh' | null>(null)
const activeTab = ref<TabKey>('documents')
const noticeRefreshToken = ref(0)

onMounted(() => {
  void loadReport()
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
    const summary = `政策 ${result.embedded_policy_chunks} 条 · 通知 ${result.embedded_notices} 条 · 失败 ${result.failed} 条 · ${result.elapsed_seconds}s`
    if (result.failed > 0) {
      ElMessage.warning(summary)
    } else {
      ElMessage.success(summary)
    }
    await loadReport()
  } catch (error) {
    ElMessage.error(errorMessage(error, '索引重建失败'))
  } finally {
    busyAction.value = null
  }
}

async function handleRefreshNotices(mode: 'smoke' | 'full'): Promise<void> {
  try {
    await ElMessageBox.confirm(
      mode === 'smoke' ? '刷新公开通知与校历快照。' : '全量刷新可能需要较长时间。',
      '刷新通知',
      {
        confirmButtonText: '开始',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyAction.value = 'refresh'
  try {
    const result = await refreshNotices({ mode })
    const summary = `新增 ${result.notices_new} · 更新 ${result.notices_updated} · 失败 ${result.notices_failed} · 共 ${result.total_notices} 条`
    if (result.notices_failed > 0) {
      ElMessage.warning(summary)
    } else {
      ElMessage.success(summary)
    }
    await loadReport()
    // 通知快照已变化，联动通知管理列表重新拉取。
    noticeRefreshToken.value += 1
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知刷新失败'))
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
      @refresh="loadReport"
      @rebuild="handleRebuild"
      @refresh-notices="handleRefreshNotices"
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
      <DocumentAdmin v-if="activeTab === 'documents'" @changed="loadReport" />
      <RelationAdmin v-else-if="activeTab === 'relations'" @changed="loadReport" />
      <NoticeAdmin
        v-else-if="activeTab === 'notices'"
        :refresh-token="noticeRefreshToken"
        @changed="loadReport"
      />
      <FeedbackAdmin
        v-else-if="activeTab === 'feedbacks'"
        @changed="loadReport"
      />
      <ProcessAdmin v-else @changed="loadReport" />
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
