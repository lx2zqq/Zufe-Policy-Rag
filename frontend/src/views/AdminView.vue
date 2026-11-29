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
import RelationAdmin from '@/components/admin/RelationAdmin.vue'
import { errorMessage } from '@/utils/display'

type TabKey = 'documents' | 'relations' | 'notices' | 'feedbacks'

interface TabItem {
  key: TabKey
  mark: string
  label: string
  hint: string
}

const tabs: TabItem[] = [
  { key: 'documents', mark: '文', label: '文档管理', hint: '上传解析与元数据' },
  { key: 'relations', mark: '链', label: '版本关系', hint: '废止与修订登记' },
  { key: 'notices', mark: '通', label: '通知快照', hint: '过期标记与修正' },
  { key: 'feedbacks', mark: '馈', label: '学生反馈', hint: '核验与备注处理' },
]

const report = ref<HealthReportResponse | null>(null)
const reportLoading = ref(true)
const reportError = ref('')
const busyAction = ref<'rebuild' | 'refresh' | null>(null)
const activeTab = ref<TabKey>('documents')

onMounted(() => {
  void loadReport()
})

async function loadReport(): Promise<void> {
  reportLoading.value = true
  reportError.value = ''
  try {
    report.value = await fetchHealthReport()
  } catch (error) {
    reportError.value = errorMessage(error, '知识库健康报告加载失败')
  } finally {
    reportLoading.value = false
  }
}

async function handleRebuild(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '将补全缺失向量并热重建内存 BM25 索引，期间问答检索可能短暂变慢。继续？',
      '重建索引',
      {
        confirmButtonText: '开始重建',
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
    const summary = `补全政策向量 ${result.embedded_policy_chunks} 条、通知向量 ${result.embedded_notices} 条，跳过 ${result.skipped_empty} 条，失败 ${result.failed} 条，用时 ${result.elapsed_seconds}s`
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
      mode === 'smoke'
        ? '将触发白名单栏目快速刷新，抓取公开通知与校历快照。继续？'
        : '将触发白名单栏目全量刷新，耗时可能较长。继续？',
      '刷新通知快照',
      {
        confirmButtonText: '开始刷新',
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
    const summary = `新增 ${result.notices_new} 条、更新 ${result.notices_updated} 条、跳过 ${result.notices_skipped} 条、失败 ${result.notices_failed} 条，当前共 ${result.total_notices} 条，用时 ${result.elapsed_seconds}s`
    if (result.notices_failed > 0) {
      ElMessage.warning(summary)
    } else {
      ElMessage.success(summary)
    }
    await loadReport()
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知快照刷新失败'))
  } finally {
    busyAction.value = null
  }
}
</script>

<template>
  <section class="page admin-page">
    <header class="page-head">
      <div>
        <span class="folio">05 / 管理后台</span>
        <h1>知识库治理，有据可查。</h1>
        <p class="page-subtitle">
          掌握知识库健康度，维护政策、版本关系、通知快照与学生反馈。
        </p>
      </div>
      <span class="phase-chip">Phase 5 · 管理端联调</span>
    </header>

    <HealthDashboard
      :report="report"
      :loading="reportLoading"
      :error="reportError"
      :busy="busyAction"
      @refresh="loadReport"
      @rebuild="handleRebuild"
      @refresh-notices="handleRefreshNotices"
    />

    <nav class="admin-tabs" aria-label="管理功能">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        class="admin-tab"
        :class="{ active: activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        <span class="tab-mark">{{ tab.mark }}</span>
        <span class="tab-copy">
          <strong>{{ tab.label }}</strong>
          <small>{{ tab.hint }}</small>
        </span>
      </button>
    </nav>

    <div class="admin-content">
      <DocumentAdmin
        v-if="activeTab === 'documents'"
        @changed="loadReport"
      />
      <RelationAdmin
        v-else-if="activeTab === 'relations'"
        @changed="loadReport"
      />
      <NoticeAdmin
        v-else-if="activeTab === 'notices'"
        @changed="loadReport"
      />
      <FeedbackAdmin
        v-else
        @changed="loadReport"
      />
    </div>

    <p class="admin-footnote">
      管理端只维护公开制度与通知数据；系统不进行个人资格判定，也不替代学校有关部门的正式解释。
    </p>
  </section>
</template>

<style scoped>
.admin-page {
  padding-bottom: 20px;
}

.admin-tabs {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 14px;
}

.admin-tab {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 12px;
  text-align: left;
  background: rgba(251, 248, 241, 0.72);
  border: 1px solid var(--line);
  border-left: 2px solid transparent;
  border-radius: 2px;
  cursor: pointer;
  transition:
    background-color 0.18s ease,
    border-color 0.18s ease;
}

.admin-tab:hover {
  background: rgba(255, 253, 248, 0.9);
  border-color: var(--line-strong);
}

.admin-tab.active {
  background: rgba(255, 253, 248, 0.96);
  border-color: rgba(159, 49, 40, 0.28);
  border-left-color: var(--cinnabar);
  box-shadow: 0 8px 20px rgba(47, 41, 28, 0.05);
}

.tab-mark {
  display: grid;
  flex: 0 0 auto;
  width: 27px;
  height: 27px;
  color: var(--ink-faint);
  border: 1px solid var(--line-strong);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 10px;
  place-items: center;
}

.admin-tab.active .tab-mark {
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.tab-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.tab-copy strong {
  font-size: 11px;
  font-weight: 600;
}

.tab-copy small {
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 8px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.admin-content {
  animation: admin-rise 0.3s ease both;
}

.admin-footnote {
  padding: 18px 2px 0;
  margin: 0;
  color: var(--ink-faint);
  font-size: 9px;
  text-align: center;
}

@keyframes admin-rise {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 860px) {
  .admin-tabs {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 480px) {
  .admin-tabs {
    grid-template-columns: 1fr;
  }
}
</style>
