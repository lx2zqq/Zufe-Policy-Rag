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
  text?: boolean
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
      text: true,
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
  <section class="health-board">
    <header class="health-head">
      <div class="health-title">
        <span class="health-kicker">系统健康度</span>
        <div class="health-title-row">
          <h2>运行状态</h2>
          <span v-if="report" class="health-stamp">
            {{ formatDateTime(report.generated_at) }}
          </span>
        </div>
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
    </header>

    <div v-if="loading && !report" class="kpi-grid" aria-hidden="true">
      <div v-for="index in 8" :key="index" class="kpi-card is-skeleton">
        <span class="skeleton-line short"></span>
        <span class="skeleton-line"></span>
      </div>
    </div>

    <div v-else-if="report" class="kpi-grid">
      <article
        v-for="item in metrics"
        :key="item.key"
        class="kpi-card"
        :class="{ 'is-warn': item.warn }"
        :title="item.title"
      >
        <span class="kpi-label">{{ item.label }}</span>
        <strong class="kpi-value" :class="{ 'is-text': item.text }">{{ item.value }}</strong>
        <i class="kpi-dot" aria-hidden="true"></i>
      </article>
    </div>

    <p v-if="error" class="health-error">{{ error }}</p>

    <footer v-if="report" class="health-foot">
      <span class="health-foot-label">索引状态</span>
      <span>{{ report.bm25.detail }}</span>
    </footer>
  </section>
</template>

<style scoped>
.health-board {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.health-head {
  display: flex;
  flex-wrap: wrap;
  gap: 14px 20px;
  align-items: flex-end;
  justify-content: space-between;
  padding: 2px 2px 0;
}

.health-title {
  min-width: 0;
}

.health-kicker {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.06em;
}

.health-kicker::before {
  width: 5px;
  height: 5px;
  content: '';
  background: var(--success);
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(47, 125, 91, 0.08);
}

.health-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: baseline;
  margin-top: 3px;
}

.health-title-row h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 23px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.01em;
}

.health-stamp {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-variant-numeric: tabular-nums;
}

.kpi-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.ghost-button,
.action-button {
  height: 32px;
  padding: 0 12px;
  color: var(--ink-soft);
  background: linear-gradient(180deg, #fff, #fbfaf6);
  border: 1px solid var(--line);
  border-radius: 9px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  font-size: 11.5px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.ghost-button:hover:not(:disabled),
.action-button:hover:not(:disabled) {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.22);
  background: var(--indigo-faint);
  box-shadow: 0 4px 10px -9px rgba(30, 58, 95, 0.35);
}

.ghost-button:disabled,
.action-button:disabled {
  cursor: wait;
  opacity: 0.55;
}

.action-button.is-primary {
  color: #fff;
  background: linear-gradient(180deg, #294b75, var(--indigo) 58%, #19324f);
  border-color: transparent;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.14),
    0 6px 14px -9px rgba(30, 58, 95, 0.5);
}

.action-button.is-primary:hover:not(:disabled) {
  color: #fff;
  background: linear-gradient(180deg, #31577f, #25476d 58%, var(--indigo-deep));
  border-color: transparent;
}

.refresh-group {
  display: flex;
  gap: 4px;
  align-items: center;
}

.refresh-group select {
  height: 32px;
  padding: 0 7px;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  outline: none;
  font-size: 11px;
}

.refresh-group select:focus-visible {
  border-color: rgba(30, 58, 95, 0.3);
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.07);
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 92px;
  padding: 14px 16px 13px;
  overflow: hidden;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  border: 1px solid var(--line);
  border-radius: 13px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 10px 24px -24px rgba(30, 58, 95, 0.35);
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.kpi-card:hover {
  border-color: rgba(30, 58, 95, 0.14);
  box-shadow: var(--shadow-card);
  transform: translateY(-1px);
}

.kpi-card.is-warn {
  background: linear-gradient(180deg, #fff, #fdf8ef);
  border-color: rgba(180, 83, 9, 0.12);
}

.kpi-label {
  color: var(--ink-faint);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.02em;
}

.kpi-value {
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 27px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  line-height: 1.15;
}

.kpi-value.is-text {
  font-family: var(--font-serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.6;
}

.kpi-card.is-warn .kpi-value {
  color: #8a4b0f;
}

.kpi-dot {
  position: absolute;
  top: 15px;
  right: 15px;
  width: 7px;
  height: 7px;
  background: var(--success);
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(47, 125, 91, 0.08);
}

.kpi-card.is-warn .kpi-dot {
  background: var(--amber);
  box-shadow: 0 0 0 3px rgba(180, 83, 9, 0.09);
}

.kpi-card.is-skeleton {
  gap: 12px;
  justify-content: center;
}

.kpi-card.is-skeleton .short {
  width: 32%;
  height: 8px;
}

.kpi-card.is-skeleton .skeleton-line:last-child {
  width: 52%;
  height: 20px;
}

.health-error {
  padding: 14px 16px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.1);
  border-radius: 11px;
  font-size: 12px;
}

.health-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  align-items: center;
  padding-top: 10px;
  color: var(--ink-muted);
  border-top: 1px solid var(--line);
  font-size: 10px;
}

.health-foot-label {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.04em;
}

@media (max-width: 900px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 760px) {
  .health-head {
    align-items: flex-start;
  }

  .kpi-actions {
    width: 100%;
  }

  .kpi-card {
    min-height: 84px;
    padding: 12px 13px;
  }

  .kpi-value {
    font-size: 24px;
  }

  .kpi-value.is-text {
    font-size: 15.5px;
  }
}

@media (max-width: 420px) {
  .kpi-value {
    font-size: 22px;
  }

  .kpi-value.is-text {
    font-size: 14.5px;
  }
}
</style>
