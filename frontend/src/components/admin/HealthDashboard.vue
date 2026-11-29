<script setup lang="ts">
import { computed, ref } from 'vue'

import type { HealthReportResponse } from '@/api/admin'
import { formatDateTime } from '@/utils/display'

const props = defineProps<{
  report: HealthReportResponse | null
  loading: boolean
  error: string
  busy: 'rebuild' | 'refresh' | null
}>()

const emit = defineEmits<{
  refresh: []
  rebuild: []
  'refresh-notices': [mode: 'smoke' | 'full']
}>()

const refreshMode = ref<'smoke' | 'full'>('smoke')

interface Metric {
  key: string
  mark: string
  label: string
  value: number | string
  hint: string
  tone: 'normal' | 'warn' | 'danger' | 'muted'
}

const metrics = computed<Metric[]>(() => {
  const report = props.report
  if (!report) {
    return []
  }
  return [
    {
      key: 'pending',
      mark: '核',
      label: '待核验文档',
      value: report.pending_review_documents,
      hint: '缺文号、日期或附件错链',
      tone: report.pending_review_documents > 0 ? 'warn' : 'normal',
    },
    {
      key: 'repealed',
      mark: '废',
      label: '已废止文档',
      value: report.repealed_documents,
      hint: '保留历史库供版本对比',
      tone: 'muted',
    },
    {
      key: 'expired',
      mark: '期',
      label: '过期通知',
      value: report.expired_notices,
      hint: '不得作为长期政策依据',
      tone: report.expired_notices > 0 ? 'warn' : 'normal',
    },
    {
      key: 'policy-vector',
      mark: '向',
      label: '缺失政策向量',
      value: report.missing_policy_embeddings,
      hint: '政策片段待补全向量',
      tone: report.missing_policy_embeddings > 0 ? 'danger' : 'normal',
    },
    {
      key: 'notice-vector',
      mark: '量',
      label: '缺失通知向量',
      value: report.missing_notice_embeddings,
      hint: '通知快照待补全向量',
      tone: report.missing_notice_embeddings > 0 ? 'danger' : 'normal',
    },
    {
      key: 'feedback',
      mark: '馈',
      label: '待处理反馈',
      value: report.pending_feedbacks,
      hint: '学生标记的问题回答',
      tone: report.pending_feedbacks > 0 ? 'warn' : 'normal',
    },
    {
      key: 'chunks',
      mark: '片',
      label: '政策片段',
      value: report.total_policy_chunks,
      hint: '问答主索引与历史库',
      tone: 'normal',
    },
    {
      key: 'notices',
      mark: '通',
      label: '通知快照',
      value: report.total_notices,
      hint: '通知、指南与校历',
      tone: 'normal',
    },
    {
      key: 'bm25',
      mark: '索',
      label: 'BM25 同步',
      value: report.bm25_synced ? '已同步' : '待同步',
      hint: report.bm25_synced ? '内存索引与数据库一致' : '建议重建索引',
      tone: report.bm25_synced ? 'normal' : 'danger',
    },
  ]
})
</script>

<template>
  <section class="health-dashboard surface">
    <div class="dashboard-head">
      <div>
        <span class="folio">知识库健康度</span>
        <h2>九项指标，一眼核对。</h2>
        <p v-if="report">
          生成于 {{ formatDateTime(report.generated_at) }} ·
          {{ report.bm25.detail }}
        </p>
        <p v-else>正在读取健康报告。</p>
      </div>

      <div class="dashboard-actions">
        <button type="button" class="ghost-action" :disabled="loading" @click="emit('refresh')">
          {{ loading ? '检测中' : '重新检测' }}
        </button>
        <el-button
          size="small"
          :loading="busy === 'rebuild'"
          :disabled="Boolean(busy)"
          @click="emit('rebuild')"
        >
          一键重建索引
        </el-button>
        <div class="refresh-group">
          <select v-model="refreshMode" class="mode-select" :disabled="Boolean(busy)">
            <option value="smoke">快速刷新</option>
            <option value="full">全量刷新</option>
          </select>
          <el-button
            size="small"
            type="primary"
            :loading="busy === 'refresh'"
            :disabled="Boolean(busy)"
            @click="emit('refresh-notices', refreshMode)"
          >
            刷新通知快照
          </el-button>
        </div>
      </div>
    </div>

    <p v-if="error" class="dashboard-error">{{ error }}</p>

    <div v-if="!report && loading" class="dashboard-loading">
      <div v-for="index in 9" :key="index" class="metric-skeleton"></div>
    </div>

    <div v-else-if="report" class="metric-grid">
      <article
        v-for="metric in metrics"
        :key="metric.key"
        class="metric-card"
        :class="`is-${metric.tone}`"
      >
        <div class="metric-top">
          <span class="metric-mark">{{ metric.mark }}</span>
          <span class="metric-label">{{ metric.label }}</span>
        </div>
        <strong class="metric-value">{{ metric.value }}</strong>
        <p>{{ metric.hint }}</p>
      </article>
    </div>

    <div v-if="report" class="dashboard-foot">
      <span class="bm25-line" :class="{ 'is-ok': report.bm25_synced }">
        <i aria-hidden="true"></i>
        {{ report.bm25.status === 'ready' ? 'BM25 就绪' : 'BM25 未就绪' }}
      </span>
      <span>
        已纳入 {{ report.total_policy_chunks }} 条政策片段与
        {{ report.total_notices }} 条通知快照
      </span>
      <span>重建索引会补全缺失向量并热更新内存 BM25。</span>
    </div>
  </section>
</template>

<style scoped>
.health-dashboard {
  padding: 18px 20px 14px;
  margin-bottom: 18px;
}

.dashboard-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px 20px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.dashboard-head .folio {
  margin-bottom: 6px;
  font-size: 9px;
}

.dashboard-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 600;
}

.dashboard-head p {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  line-height: 1.7;
}

.dashboard-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.ghost-action {
  padding: 5px 10px;
  color: var(--ink-soft);
  background: transparent;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  font-size: 9px;
  cursor: pointer;
}

.ghost-action:hover:not(:disabled) {
  color: var(--cinnabar);
  border-color: var(--cinnabar);
}

.ghost-action:disabled {
  cursor: wait;
  opacity: 0.5;
}

.refresh-group {
  display: flex;
  align-items: center;
  gap: 5px;
}

.mode-select {
  padding: 5px 6px;
  color: var(--ink-soft);
  background: var(--surface-strong);
  border: 1px solid var(--line);
  border-radius: 2px;
  font-size: 9px;
}

.dashboard-error {
  padding: 12px 0 4px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 10px;
}

.dashboard-loading {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  padding: 14px 0;
}

.metric-skeleton {
  height: 74px;
  background: rgba(25, 36, 31, 0.04);
  border-radius: 2px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  padding: 14px 0 10px;
}

.metric-card {
  position: relative;
  padding: 10px 11px;
  overflow: hidden;
  background: rgba(255, 253, 248, 0.6);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
}

.metric-card.is-warn {
  background: rgba(170, 134, 82, 0.045);
  border-left-color: var(--gold);
}

.metric-card.is-danger {
  background: rgba(159, 49, 40, 0.035);
  border-left-color: var(--cinnabar);
}

.metric-card.is-muted {
  background: rgba(25, 36, 31, 0.02);
}

.metric-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.metric-mark {
  display: grid;
  width: 19px;
  height: 19px;
  color: var(--ink-faint);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 8px;
  place-items: center;
}

.metric-label {
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.metric-value {
  display: block;
  margin-top: 4px;
  color: var(--ink);
  font-family: Georgia, var(--font-display);
  font-size: 25px;
  font-weight: 400;
  line-height: 1.1;
}

.metric-card.is-warn .metric-value {
  color: #8a5a1c;
}

.metric-card.is-danger .metric-value {
  color: var(--cinnabar);
}

.metric-card p {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 8px;
  line-height: 1.5;
}

.dashboard-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  padding-top: 9px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 8px;
}

.bm25-line {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--cinnabar);
  font-weight: 600;
}

.bm25-line.is-ok {
  color: var(--moss);
}

.bm25-line i {
  width: 5px;
  height: 5px;
  background: currentColor;
  border-radius: 50%;
}

@media (max-width: 900px) {
  .metric-grid,
  .dashboard-loading {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .health-dashboard {
    padding: 14px;
  }

  .metric-grid,
  .dashboard-loading {
    grid-template-columns: 1fr;
  }

  .dashboard-actions {
    width: 100%;
  }
}
</style>
