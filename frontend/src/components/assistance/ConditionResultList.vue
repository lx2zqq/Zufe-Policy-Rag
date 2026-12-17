<script setup lang="ts">
import { computed } from 'vue'

import type {
  AdvisoryNoteOut,
  ConflictDetail,
  EvaluatedConditionItem,
  OverallStatus,
  RuleSourceSpec,
} from '@/api/assistance'
import CitationEvidence from '@/components/assistance/CitationEvidence.vue'

const props = withDefaults(
  defineProps<{
    overallStatus: OverallStatus
    resultSummary: string
    items: EvaluatedConditionItem[]
    sources: RuleSourceSpec[]
    conflicts?: ConflictDetail[]
    advisoryNotes?: AdvisoryNoteOut[]
    missingFields?: string[]
    disclaimer?: string
  }>(),
  {
    conflicts: () => [],
    advisoryNotes: () => [],
    missingFields: () => [],
    disclaimer: '仅作公开政策辅助核对，不代表学校最终审批',
  },
)

const emit = defineEmits<{
  'navigate-source': []
}>()

const OVERALL_LABELS: Record<OverallStatus, string> = {
  satisfied: '公开条件已满足（非最终审批）',
  unsatisfied: '存在未满足条件',
  incomplete: '待补充条件',
  needs_review: '需人工核实',
}

const ITEM_STATUS_LABELS: Record<EvaluatedConditionItem['status'], string> = {
  satisfied: '满足',
  unsatisfied: '不满足',
  missing: '未填写',
  needs_review: '需核实',
  not_applicable: '不适用',
}

const applicableItems = computed(() =>
  props.items.filter((item) => item.status !== 'not_applicable'),
)
</script>

<template>
  <div class="result-panel">
    <div class="disclaimer-bar">
      <span>{{ disclaimer || '仅作公开政策辅助核对，不代表学校最终审批' }}</span>
    </div>

    <div class="summary-card" :class="`is-${overallStatus}`">
      <div class="summary-top">
        <span class="overall-badge" :class="`is-${overallStatus}`">
          {{ OVERALL_LABELS[overallStatus] }}
        </span>
        <span v-if="missingFields.length" class="missing-count">
          尚缺 {{ missingFields.length }} 项条件
        </span>
      </div>
      <p class="summary-text">{{ resultSummary }}</p>
    </div>

    <CitationEvidence
      v-if="conflicts.length"
      :sources="sources"
      :conflicts="conflicts"
      @navigate="emit('navigate-source')"
    />

    <div v-if="applicableItems.length" class="condition-list">
      <article
        v-for="item in applicableItems"
        :key="item.condition_key"
        class="condition-item"
        :class="`is-${item.status}`"
      >
        <div class="condition-head">
          <strong>{{ item.label }}</strong>
          <span class="cond-badge" :class="`is-${item.status}`">
            {{ ITEM_STATUS_LABELS[item.status] }}
          </span>
        </div>
        <p class="condition-exp">{{ item.explanation }}</p>
        <CitationEvidence
          v-if="item.source_keys.length"
          :sources="sources"
          :source-keys="item.source_keys"
          compact
          @navigate="emit('navigate-source')"
        />
      </article>
    </div>

    <div v-if="advisoryNotes.length" class="advisory-section">
      <h4>依据提示与特别说明</h4>
      <article
        v-for="note in advisoryNotes"
        :key="note.note_key"
        class="advisory-card"
      >
        <strong>{{ note.title }}</strong>
        <p>{{ note.content }}</p>
        <CitationEvidence
          v-if="note.source_keys.length"
          :sources="sources"
          :source-keys="note.source_keys"
          compact
          @navigate="emit('navigate-source')"
        />
      </article>
    </div>
  </div>
</template>

<style scoped>
.result-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.disclaimer-bar {
  padding: 8px 12px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12.5px;
  line-height: 1.5;
}

.summary-card {
  padding: 13px 15px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.summary-card.is-satisfied {
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.24);
}

.summary-card.is-unsatisfied {
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.24);
}

.summary-card.is-needs_review {
  background: var(--amber-faint);
  border-color: rgba(180, 83, 9, 0.24);
}

.summary-card.is-incomplete {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.summary-top {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.overall-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.overall-badge.is-satisfied {
  color: #fff;
  background: var(--moss);
}

.overall-badge.is-unsatisfied {
  color: #fff;
  background: var(--cinnabar);
}

.overall-badge.is-needs_review {
  color: #fff;
  background: var(--amber);
}

.overall-badge.is-incomplete {
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid rgba(30, 58, 95, 0.18);
}

.missing-count {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
}

.summary-text {
  margin: 0;
  color: var(--ink);
  font-size: 13.5px;
  line-height: 1.65;
}

.condition-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.condition-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left-width: 3px;
  border-radius: 10px;
}

.condition-item.is-satisfied {
  border-left-color: var(--moss);
}

.condition-item.is-unsatisfied {
  border-left-color: var(--cinnabar);
}

.condition-item.is-needs_review {
  border-left-color: var(--amber);
}

.condition-item.is-missing {
  border-left-color: var(--indigo);
}

.condition-head {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
}

.condition-head strong {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.45;
}

.cond-badge {
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.cond-badge.is-satisfied {
  color: var(--moss);
  background: var(--success-faint);
}

.cond-badge.is-unsatisfied {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.cond-badge.is-needs_review {
  color: var(--amber);
  background: var(--amber-faint);
}

.cond-badge.is-missing {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.condition-exp {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.6;
}

.advisory-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 2px;
}

.advisory-section h4 {
  margin: 0;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.advisory-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.advisory-card strong {
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
}

.advisory-card p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.6;
}
</style>
