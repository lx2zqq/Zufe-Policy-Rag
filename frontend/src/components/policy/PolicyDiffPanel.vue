<script setup lang="ts">
import { computed } from 'vue'

import type {
  ClauseDiffItem,
  PolicyCompareResponse,
  PolicyListItem,
} from '@/api/policies'
import { RELATION_TYPE_LABELS } from '@/utils/display'

interface DiffRow {
  key: string
  kind: 'changed' | 'added' | 'removed'
  oldItem?: ClauseDiffItem
  newItem?: ClauseDiffItem
}

const props = defineProps<{
  comparison: PolicyCompareResponse | null
  oldId: number | null
  newId: number | null
  oldSelectOptions: PolicyListItem[]
  newSelectOptions: PolicyListItem[]
  oldOptionsLoading: boolean
  newOptionsLoading: boolean
  loading: boolean
  error: string
}>()

const emit = defineEmits<{
  'old-id-change': [value: number | null]
  'new-id-change': [value: number | null]
  compare: []
  'search-old': [keyword: string]
  'search-new': [keyword: string]
}>()

const diffRows = computed<DiffRow[]>(() => {
  if (!props.comparison) {
    return []
  }
  const rows: DiffRow[] = []
  props.comparison.changed.forEach((item, index) => {
    rows.push({
      key: `changed-${index}`,
      kind: 'changed',
      oldItem: item,
      newItem: item,
    })
  })
  props.comparison.removed.forEach((item, index) => {
    rows.push({ key: `removed-${index}`, kind: 'removed', oldItem: item })
  })
  props.comparison.added.forEach((item, index) => {
    rows.push({ key: `added-${index}`, kind: 'added', newItem: item })
  })
  return rows
})

function policyLabel(policy: PolicyListItem): string {
  return policy.doc_number ? `${policy.title} · ${policy.doc_number}` : policy.title
}

function searchOld(keyword: string): void {
  emit('search-old', keyword)
}

function searchNew(keyword: string): void {
  emit('search-new', keyword)
}

function updateOld(value: number | null): void {
  emit('old-id-change', value)
}

function updateNew(value: number | null): void {
  emit('new-id-change', value)
}

function rowKindLabel(row: DiffRow): string {
  if (row.kind === 'added') {
    return '新增'
  }
  if (row.kind === 'removed') {
    return '删除'
  }
  return '修改'
}

function similarityLabel(item?: ClauseDiffItem): string {
  if (!item || item.similarity === null || item.similarity === undefined) {
    return ''
  }
  return `${Math.round(item.similarity * 100)}%`
}
</script>

<template>
  <div class="diff-panel">
    <div class="compare-bar">
      <div class="compare-field">
        <span>旧版</span>
        <el-select
          :model-value="oldId"
          filterable
          remote
          reserve-keyword
          clearable
          placeholder="搜索并选择旧版"
          :remote-method="searchOld"
          :loading="oldOptionsLoading"
          @update:model-value="updateOld"
        >
          <el-option
            v-for="policy in oldSelectOptions"
            :key="policy.id"
            :label="policyLabel(policy)"
            :value="policy.id"
          />
        </el-select>
      </div>
      <span class="compare-arrow" aria-hidden="true">→</span>
      <div class="compare-field">
        <span>新版</span>
        <el-select
          :model-value="newId"
          filterable
          remote
          reserve-keyword
          clearable
          placeholder="搜索并选择新版"
          :remote-method="searchNew"
          :loading="newOptionsLoading"
          @update:model-value="updateNew"
        >
          <el-option
            v-for="policy in newSelectOptions"
            :key="policy.id"
            :label="policyLabel(policy)"
            :value="policy.id"
          />
        </el-select>
      </div>
      <el-button type="primary" :loading="loading" @click="emit('compare')">
        对比
      </el-button>
    </div>

    <p v-if="error" class="compare-error">{{ error }}</p>

    <div v-if="!comparison" class="workspace-empty">
      选择新旧版本进行对比
    </div>

    <div v-else class="diff">
      <div class="diff-summary">
        <article class="is-old">
          <span>旧版 · {{ comparison.old_clause_count }} 条</span>
          <strong>{{ comparison.old_document.title }}</strong>
          <small>{{ comparison.old_document.doc_number ?? '未标注文号' }}</small>
        </article>
        <article class="is-new">
          <span>新版 · {{ comparison.new_clause_count }} 条</span>
          <strong>{{ comparison.new_document.title }}</strong>
          <small>{{ comparison.new_document.doc_number ?? '未标注文号' }}</small>
        </article>
      </div>

      <div class="diff-stats">
        <span class="is-changed">修改 {{ comparison.changed.length }}</span>
        <span class="is-added">新增 {{ comparison.added.length }}</span>
        <span class="is-removed">删除 {{ comparison.removed.length }}</span>
        <span>未变 {{ comparison.unchanged_count }}</span>
      </div>

      <div v-if="comparison.relations.length" class="diff-relations">
        {{
          comparison.relations
            .map((item) => RELATION_TYPE_LABELS[item.relation_type] ?? item.relation_type)
            .join(' · ')
        }}
      </div>

      <div v-if="!diffRows.length" class="diff-blank">未检测到条款差异</div>

      <div v-else class="diff-board">
        <div class="diff-head">
          <span>旧版条款</span>
          <span>变更</span>
          <span>新版条款</span>
        </div>

        <article
          v-for="row in diffRows"
          :key="row.key"
          class="diff-row"
          :class="`is-${row.kind}`"
        >
          <div class="diff-side is-old" :class="{ 'is-empty': !row.oldItem }">
            <template v-if="row.oldItem">
              <span class="diff-side-label">旧版</span>
              <span class="diff-gutter">
                {{ row.oldItem.clause_number ?? '未编号' }}
              </span>
              <p class="diff-content">{{ row.oldItem.old_content ?? '—' }}</p>
            </template>
            <span v-else class="empty-side">—</span>
          </div>

          <div class="diff-marker">
            <span :class="`is-${row.kind}`">{{ rowKindLabel(row) }}</span>
            <small v-if="row.kind === 'changed'">{{ similarityLabel(row.newItem) }}</small>
          </div>

          <div class="diff-side is-new" :class="{ 'is-empty': !row.newItem }">
            <template v-if="row.newItem">
              <span class="diff-side-label">新版</span>
              <span class="diff-gutter">
                {{ row.newItem.clause_number ?? '未编号' }}
              </span>
              <p class="diff-content">{{ row.newItem.new_content ?? '—' }}</p>
            </template>
            <span v-else class="empty-side">—</span>
          </div>
        </article>
      </div>
    </div>
  </div>
</template>

<style scoped>
.workspace-empty {
  display: grid;
  min-height: 320px;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
  place-items: center;
}

.compare-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
  padding: 16px 18px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border-bottom: 1px solid var(--line);
}

.compare-field {
  display: flex;
  flex: 1 1 190px;
  flex-direction: column;
  gap: 5px;
  min-width: 160px;
}

.compare-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.compare-arrow {
  display: grid;
  width: 26px;
  height: 26px;
  margin-bottom: 5px;
  color: var(--ink-muted);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-size: 12px;
  place-items: center;
}

.compare-error {
  padding: 10px 18px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-bottom: 1px solid rgba(178, 58, 43, 0.08);
  font-size: 13px;
}

.diff {
  max-width: 880px;
  padding: 18px 20px 30px;
  margin: 0 auto;
}

.diff-summary {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.diff-summary article {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 13px 15px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 14px;
}

.diff-summary article.is-old {
  border-color: rgba(138, 151, 166, 0.24);
}

.diff-summary article.is-new {
  border-color: rgba(47, 125, 91, 0.22);
}

.diff-summary span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-summary strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.5;
}

.diff-summary small {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 12px 0;
}

.diff-stats span {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 2px 9px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-stats span::before {
  width: 5px;
  height: 5px;
  content: '';
  background: currentColor;
  border-radius: 50%;
  opacity: 0.75;
}

.diff-stats .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.diff-stats .is-added {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.diff-stats .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.08);
}

.diff-relations {
  padding: 0 0 10px;
  color: var(--ink-muted);
  font-size: 13px;
}

.diff-blank {
  padding: 30px 0;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
}

.diff-board {
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
}

.diff-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 54px minmax(0, 1fr);
  gap: 8px;
  padding: 9px 10px;
  color: var(--ink-muted);
  background: #f7f5f0;
  border-bottom: 1px solid var(--line);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.03em;
}

.diff-head span:nth-child(2) {
  text-align: center;
}

.diff-head span:last-child {
  text-align: right;
}

.diff-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 54px minmax(0, 1fr);
  gap: 8px;
  padding: 10px;
  border-top: 1px solid var(--line);
  transition: background-color var(--dur-fast) var(--ease);
}

.diff-row:first-of-type {
  border-top: 0;
}

.diff-row:hover {
  background: #fcfbf8;
}

.diff-side {
  display: grid;
  grid-template-columns: 46px minmax(0, 1fr);
  min-width: 0;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 9px;
}

.diff-side-label {
  display: none;
}

.diff-gutter {
  display: grid;
  grid-row: 1;
  grid-column: 1;
  padding: 10px 5px;
  color: var(--ink-muted);
  background: rgba(16, 24, 40, 0.025);
  border-right: 1px solid rgba(16, 24, 40, 0.05);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.7;
  text-align: center;
  place-items: start center;
  overflow-wrap: anywhere;
}

.diff-content {
  grid-row: 1;
  grid-column: 2;
  max-height: 260px;
  padding: 11px 13px;
  margin: 0;
  overflow: auto;
  color: var(--ink-soft);
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.diff-row.is-removed .diff-side.is-old,
.diff-row.is-changed .diff-side.is-old {
  background: #fdf2f0;
  border-color: rgba(178, 58, 43, 0.12);
}

.diff-row.is-added .diff-side.is-new,
.diff-row.is-changed .diff-side.is-new {
  background: #eff8f1;
  border-color: rgba(47, 125, 91, 0.14);
}

.diff-row.is-removed .diff-side.is-old .diff-gutter,
.diff-row.is-changed .diff-side.is-old .diff-gutter {
  color: #9a4a3a;
  background: rgba(178, 58, 43, 0.045);
  border-right-color: rgba(178, 58, 43, 0.08);
}

.diff-row.is-added .diff-side.is-new .diff-gutter,
.diff-row.is-changed .diff-side.is-new .diff-gutter {
  color: #3f7a58;
  background: rgba(47, 125, 91, 0.05);
  border-right-color: rgba(47, 125, 91, 0.09);
}

.diff-side.is-empty {
  display: grid;
  grid-template-columns: 1fr;
  min-height: 46px;
  background: transparent;
  border: 1px dashed var(--line-strong);
  place-items: center;
}

.empty-side {
  color: var(--ink-muted);
  font-size: 13px;
}

.diff-marker {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: center;
  justify-content: flex-start;
  padding-top: 9px;
}

.diff-marker span {
  padding: 1px 6px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 12px;
}

.diff-marker .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.diff-marker .is-added {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.diff-marker .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.08);
}

.diff-marker small {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

@media (max-width: 760px) {
  .compare-bar {
    align-items: stretch;
    flex-direction: column;
  }

  .compare-arrow {
    display: none;
  }

  .diff {
    padding: 14px 14px 24px;
  }

  .diff-summary,
  .diff-head,
  .diff-row {
    grid-template-columns: 1fr;
  }

  .diff-head {
    display: none;
  }

  .diff-marker {
    align-items: flex-start;
    flex-direction: row;
    padding-top: 0;
  }

  .diff-side-label {
    display: block;
    grid-row: 1;
    grid-column: 1 / -1;
    padding: 5px 9px;
    color: var(--ink-muted);
    background: rgba(16, 24, 40, 0.035);
    border-bottom: 1px solid rgba(16, 24, 40, 0.05);
    font-size: 12px;
  }

  .diff-gutter,
  .diff-content {
    grid-row: 2;
  }
}
</style>
