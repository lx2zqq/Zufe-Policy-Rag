<script setup lang="ts">
import { computed, ref } from 'vue'

import type {
  ClauseDiffItem,
  PolicyCompareResponse,
  PolicyListItem,
  PolicyRelationLink,
} from '@/api/policies'
import { RELATION_TYPE_LABELS } from '@/utils/display'
import { stripLeadingClausePrefix } from '@/utils/clause'

interface DiffRow {
  key: string
  kind: 'changed' | 'added' | 'removed'
  oldItem?: ClauseDiffItem
  newItem?: ClauseDiffItem
}

interface DiffSegment {
  text: string
  changed: boolean
}

interface DiffResult {
  oldSegments: DiffSegment[]
  newSegments: DiffSegment[]
}

const props = defineProps<{
  comparison: PolicyCompareResponse | null
  oldId: number | null
  newId: number | null
  comparePairs: PolicyRelationLink[]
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
  'select-pair': [relation: PolicyRelationLink]
  swap: []
  compare: []
  'search-old': [keyword: string]
  'search-new': [keyword: string]
}>()

const customOpen = ref(false)

const activePairId = computed(() => {
  const pair = props.comparePairs.find(
    (item) => item.old_doc_id === props.oldId && item.new_doc_id === props.newId,
  )
  return pair?.id ?? null
})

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

const rowDiffs = computed<Record<string, DiffResult>>(() => {
  const result: Record<string, DiffResult> = {}
  for (const row of diffRows.value) {
    if (row.kind !== 'changed') {
      continue
    }
    const oldRaw = row.oldItem?.old_content ?? ''
    const newRaw = row.newItem?.new_content ?? ''
    const clause = row.newItem?.clause_number ?? row.oldItem?.clause_number
    const oldStripped = stripLeadingClausePrefix(oldRaw, clause)
    const newStripped = stripLeadingClausePrefix(newRaw, clause)
    // 仅当新旧两侧均成功剥离重复条款前缀时才对称去重，避免破坏 LCS Diff。
    const useStripped = oldStripped !== oldRaw && newStripped !== newRaw
    result[row.key] = buildDiff(
      useStripped ? oldStripped : oldRaw,
      useStripped ? newStripped : newRaw,
    )
  }
  return result
})

function displayUnpairedContent(
  content?: string | null,
  clause?: string | null,
): string {
  if (!content) {
    return '—'
  }
  return stripLeadingClausePrefix(content, clause)
}

/**
 * 字符级 LCS 分片：只给改动片段打标，公共片段保持原文。
 * 超长条款退化为整段高亮，避免 O(n*m) 内存失控。
 */
function buildDiff(oldText: string, newText: string): DiffResult {
  const oldChars = Array.from(oldText)
  const newChars = Array.from(newText)
  if (oldChars.length * newChars.length > 250_000) {
    return {
      oldSegments: [{ text: oldText, changed: true }],
      newSegments: [{ text: newText, changed: true }],
    }
  }

  const rows = oldChars.length + 1
  const cols = newChars.length + 1
  const lcs = new Uint32Array(rows * cols)
  for (let i = oldChars.length - 1; i >= 0; i -= 1) {
    for (let j = newChars.length - 1; j >= 0; j -= 1) {
      lcs[i * cols + j] =
        oldChars[i] === newChars[j]
          ? lcs[(i + 1) * cols + j + 1] + 1
          : Math.max(lcs[(i + 1) * cols + j], lcs[i * cols + j + 1])
    }
  }

  const oldSegments: DiffSegment[] = []
  const newSegments: DiffSegment[] = []
  function push(segments: DiffSegment[], text: string, changed: boolean): void {
    if (!text) {
      return
    }
    const last = segments[segments.length - 1]
    if (last && last.changed === changed) {
      last.text += text
    } else {
      segments.push({ text, changed })
    }
  }

  let i = 0
  let j = 0
  while (i < oldChars.length && j < newChars.length) {
    if (oldChars[i] === newChars[j]) {
      push(oldSegments, oldChars[i], false)
      push(newSegments, newChars[j], false)
      i += 1
      j += 1
      continue
    }
    if (lcs[(i + 1) * cols + j] >= lcs[i * cols + j + 1]) {
      push(oldSegments, oldChars[i], true)
      i += 1
    } else {
      push(newSegments, newChars[j], true)
      j += 1
    }
  }
  while (i < oldChars.length) {
    push(oldSegments, oldChars[i], true)
    i += 1
  }
  while (j < newChars.length) {
    push(newSegments, newChars[j], true)
    j += 1
  }
  return { oldSegments, newSegments }
}

function pairLabel(pair: PolicyRelationLink): string {
  const oldNumber = pair.old_doc_number ?? '未标注文号'
  const newNumber = pair.new_doc_number ?? '未标注文号'
  const relation = RELATION_TYPE_LABELS[pair.relation_type] ?? pair.relation_type
  return `《${pair.new_title}》：${oldNumber} → ${newNumber} · ${relation}`
}

function selectPair(pairId: number | null): void {
  const pair = props.comparePairs.find((item) => item.id === pairId)
  if (pair) {
    emit('select-pair', pair)
  }
}

function toggleCustom(): void {
  customOpen.value = !customOpen.value
}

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
    <div v-if="comparePairs.length" class="pair-bar">
      <div class="pair-field">
        <span>已关联版本对</span>
        <el-select
          :model-value="activePairId"
          class="pair-select"
          filterable
          fit-input-width
          placement="bottom-start"
          placeholder="选择系统内的新旧版本对"
          @update:model-value="selectPair"
        >
          <el-option
            v-for="pair in comparePairs"
            :key="pair.id"
            :label="pairLabel(pair)"
            :value="pair.id"
          />
        </el-select>
      </div>
      <button
        type="button"
        class="custom-toggle"
        :class="{ 'is-open': customOpen }"
        :aria-expanded="customOpen"
        @click="toggleCustom"
      >
        自由对比其它政策
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path
            d="m2.5 4.5 3.5 3 3.5-3"
            fill="none"
            stroke="currentColor"
            stroke-linecap="round"
            stroke-linejoin="round"
            stroke-width="1.2"
          />
        </svg>
      </button>
    </div>

    <p v-if="!comparePairs.length" class="pair-empty">
      暂未录入可对比的新旧版本关系，可在下方自由选择两份政策进行对比。
    </p>

    <div v-if="customOpen || !comparePairs.length" class="compare-bar">
      <div class="compare-field">
        <span>旧版</span>
        <el-select
          :model-value="oldId"
          filterable
          remote
          reserve-keyword
          clearable
          fit-input-width
          placement="bottom-start"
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
      <button
        type="button"
        class="swap-button"
        title="互换新旧版"
        aria-label="互换新旧版"
        @click="emit('swap')"
      >
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path
            d="M4 5h8M9.5 2.5 12 5 9.5 7.5M12 11H4M6.5 8.5 4 11l2.5 2.5"
            fill="none"
            stroke="currentColor"
            stroke-linecap="round"
            stroke-linejoin="round"
            stroke-width="1.3"
          />
        </svg>
      </button>
      <div class="compare-field">
        <span>新版</span>
        <el-select
          :model-value="newId"
          filterable
          remote
          reserve-keyword
          clearable
          fit-input-width
          placement="bottom-start"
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
      选择已关联版本对，或展开自由对比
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
              <p class="diff-content">
                <template v-if="row.kind === 'changed'">
                  <template v-if="rowDiffs[row.key]?.oldSegments.length">
                    <span
                      v-for="(segment, segmentIndex) in (rowDiffs[row.key]?.oldSegments ?? [])"
                      :key="segmentIndex"
                      :class="{ 'diff-removed': segment.changed }"
                    >{{ segment.text }}</span>
                  </template>
                  <template v-else>—</template>
                </template>
                <template v-else>{{ displayUnpairedContent(row.oldItem.old_content, row.oldItem.clause_number) }}</template>
              </p>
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
              <p class="diff-content">
                <template v-if="row.kind === 'changed'">
                  <template v-if="rowDiffs[row.key]?.newSegments.length">
                    <span
                      v-for="(segment, segmentIndex) in (rowDiffs[row.key]?.newSegments ?? [])"
                      :key="segmentIndex"
                      :class="{ 'diff-added': segment.changed }"
                    >{{ segment.text }}</span>
                  </template>
                  <template v-else>—</template>
                </template>
                <template v-else>{{ displayUnpairedContent(row.newItem.new_content, row.newItem.clause_number) }}</template>
              </p>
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

.pair-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
  padding: 16px 28px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border-bottom: 1px solid var(--line);
}

.pair-field {
  display: flex;
  flex: 1 1 380px;
  flex-direction: column;
  gap: 5px;
  min-width: 240px;
}

.pair-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.pair-select {
  width: 100%;
}

.custom-toggle {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 5px;
  align-items: center;
  height: 36px;
  padding: 0 11px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 9px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.custom-toggle:hover,
.custom-toggle.is-open {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.08);
}

.custom-toggle svg {
  width: 11px;
  height: 11px;
  transition: transform var(--dur) var(--ease);
}

.custom-toggle.is-open svg {
  transform: rotate(180deg);
}

.pair-empty {
  padding: 12px 18px;
  margin: 0;
  color: var(--ink-muted);
  background: #fbfaf6;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
}

.compare-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
  padding: 16px 28px;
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

.swap-button {
  display: grid;
  flex: 0 0 auto;
  width: 30px;
  height: 30px;
  margin-bottom: 3px;
  padding: 0;
  color: var(--ink-muted);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 50%;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.swap-button:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.swap-button svg {
  width: 13px;
  height: 13px;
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
  max-width: 1320px;
  padding: 20px 28px 36px;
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
  grid-template-columns: minmax(0, 1fr) 64px minmax(0, 1fr);
  gap: 12px;
  padding: 10px 14px;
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
  grid-template-columns: minmax(0, 1fr) 64px minmax(0, 1fr);
  gap: 12px;
  padding: 12px 14px;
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
  grid-template-columns: 76px minmax(0, 1fr);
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
  padding: 11px 8px;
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
  max-height: 420px;
  padding: 11px 14px;
  margin: 0;
  overflow: auto;
  color: var(--ink-soft);
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.diff-content .diff-removed {
  color: #8a3527;
  background: rgba(178, 58, 43, 0.16);
  border-radius: 2px;
  box-decoration-break: clone;
}

.diff-content .diff-added {
  color: #256b47;
  background: rgba(47, 125, 91, 0.16);
  border-radius: 2px;
  box-decoration-break: clone;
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
  .pair-bar,
  .compare-bar {
    align-items: stretch;
    flex-direction: column;
    padding: 14px 16px;
  }

  .custom-toggle {
    align-self: flex-start;
  }

  .swap-button {
    align-self: center;
    margin-bottom: 0;
    transform: rotate(90deg);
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
