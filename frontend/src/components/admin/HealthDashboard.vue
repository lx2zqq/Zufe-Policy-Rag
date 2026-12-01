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

interface KpiItem {
  key: string
  label: string
  value: number | string
  warn?: boolean
  title?: string
}

const metrics = computed<KpiItem[]>(() => {
  const report = props.report
  if (!report) {
    return []
  }
  const missingVectors =
    report.missing_policy_embeddings + report.missing_notice_embeddings
  return [
    {
      key: 'pending',
      label: '待核验',
      value: report.pending_review_documents,
      warn: report.pending_review_documents > 0,
    },
    {
      key: 'repealed',
      label: '已废止',
      value: report.repealed_documents,
      warn: report.repealed_documents > 0,
    },
    {
      key: 'expired',
      label: '过期通知',
      value: report.expired_notices,
      warn: report.expired_notices > 0,
    },
    {
      key: 'vectors',
      label: '缺失向量',
      value: missingVectors,
      warn: missingVectors > 0,
    },
    {
      key: 'feedback',
      label: '待反馈',
      value: report.pending_feedbacks,
      warn: report.pending_feedbacks > 0,
    },
    {
      key: 'bm25',
      label: '索引',
      value: report.bm25_synced ? '已同步' : '待同步',
      warn: !report.bm25_synced,
      title: report.bm25.detail,
    },
    {
      key: 'chunks',
      label: '政策片段',
      value: report.total_policy_chunks,
    },
    {
      key: 'notices',
      label: '通知',
      value: report.total_notices,
    },
  ]
})
</script>

<template>
  <section class="kpi-strip surface">
    <div class="kpi-main">
      <div v-if="loading && !report" class="kpi-loading">
        <span v-for="index in 8" :key="index" class="skeleton-line"></span>
      </div>

      <div v-else-if="report" class="kpi-items">
        <div
          v-for="item in metrics"
          :key="item.key"
          class="kpi-item"
          :title="item.title"
        >
          <span>{{ item.label }}</span>
          <strong :class="{ 'is-warn': item.warn }">{{ item.value }}</strong>
        </div>
      </div>

      <p v-if="error" class="kpi-error">{{ error }}</p>
    </div>

    <div class="kpi-actions">
      <button type="button" class="ghost-button" :disabled="loading" @click="emit('refresh')">
        重新检测
      </button>
      <button
        type="button"
        class="action-button"
        :disabled="Boolean(busy)"
        @click="emit('rebuild')"
      >
        {{ busy === 'rebuild' ? '重建中…' : '重建索引' }}
      </button>
      <div class="refresh-group">
        <select v-model="refreshMode" aria-label="刷新模式" :disabled="Boolean(busy)">
          <option value="smoke">快速</option>
          <option value="full">全量</option>
        </select>
        <button
          type="button"
          class="action-button is-primary"
          :disabled="Boolean(busy)"
          @click="emit('refresh-notices', refreshMode)"
        >
          {{ busy === 'refresh' ? '刷新中…' : '刷新通知' }}
        </button>
      </div>
    </div>

    <div v-if="report" class="kpi-foot">
      <span>{{ report.bm25.detail }}</span>
      <span>{{ formatDateTime(report.generated_at) }}</span>
    </div>
  </section>
</template>

<style scoped>
.kpi-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 20px;
  align-items: center;
  padding: 12px 16px;
}

.kpi-main {
  flex: 1;
  min-width: 0;
}

.kpi-items {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 22px;
  align-items: center;
}

.kpi-item {
  display: flex;
  flex-direction: column;
  gap: 0;
  min-width: 44px;
}

.kpi-item span {
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.4;
  white-space: nowrap;
}

.kpi-item strong {
  color: var(--ink);
  font-size: 18px;
  font-weight: 600;
  line-height: 1.35;
  font-variant-numeric: tabular-nums;
}

.kpi-item strong.is-warn {
  color: var(--cinnabar);
}

.kpi-loading {
  display: flex;
  gap: 12px;
  align-items: center;
  padding: 7px 0;
}

.kpi-loading span {
  width: 42px;
}

.kpi-error {
  padding: 6px 0;
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
}

.kpi-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.ghost-button,
.action-button {
  height: 30px;
  padding: 0 10px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 11px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease,
    background-color 0.18s ease;
}

.ghost-button:hover:not(:disabled),
.action-button:hover:not(:disabled) {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.24);
  background: var(--indigo-faint);
}

.ghost-button:disabled,
.action-button:disabled {
  cursor: wait;
  opacity: 0.55;
}

.action-button.is-primary {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.action-button.is-primary:hover:not(:disabled) {
  color: #fff;
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
}

.refresh-group {
  display: flex;
  gap: 4px;
  align-items: center;
}

.refresh-group select {
  height: 30px;
  padding: 0 6px;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  outline: none;
  font-size: 11px;
}

.kpi-foot {
  display: flex;
  flex: 1 1 100%;
  gap: 6px 16px;
  align-items: center;
  justify-content: space-between;
  padding-top: 7px;
  color: var(--ink-muted);
  border-top: 1px solid var(--line);
  font-size: 12px;
}

@media (max-width: 760px) {
  .kpi-strip {
    align-items: flex-start;
    flex-direction: column;
  }

  .kpi-actions {
    width: 100%;
  }

  .kpi-items {
    gap: 6px 18px;
  }

  .kpi-foot {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
