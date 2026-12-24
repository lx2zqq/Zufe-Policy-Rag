<script setup lang="ts">
import type {
  PolicyChunkItem,
  PolicyDetailResponse,
  PolicyRelationLink,
} from '@/api/policies'
import { computed, nextTick, ref, watch } from 'vue'

import ErrorBanner from '@/components/common/ErrorBanner.vue'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import {
  POLICY_STATUS_LABELS,
  RELATION_TYPE_LABELS,
  SOURCE_PORTAL_LABELS,
  formatApplicableGrades,
  formatDate,
  formatPolicyCategory,
  safeExternalUrl,
  statusToneClass,
} from '@/utils/display'

const props = withDefaults(
  defineProps<{
    detail: PolicyDetailResponse | null
    loading: boolean
    error: string
    highlightClause?: string | null
    isAdmin?: boolean
    hasResults?: boolean
  }>(),
  {
    highlightClause: null,
    isAdmin: false,
    hasResults: true,
  },
)

const emit = defineEmits<{
  ask: []
  'open-document': [docId: number]
  'compare-relation': [relation: PolicyRelationLink]
  edit: []
  convert: []
  'manage-relations': []
  delete: []
}>()

interface ChunkGroup {
  key: string
  sectionTitle: string | null
  items: PolicyChunkItem[]
}

const chunkGroups = computed<ChunkGroup[]>(() => {
  const groups: ChunkGroup[] = []
  for (const chunk of props.detail?.chunks ?? []) {
    const sectionTitle = chunk.section_title?.trim() || null
    const lastGroup = groups[groups.length - 1]
    // 相邻条款同属一个章节时合并，章节标题只渲染一次。
    if (lastGroup && lastGroup.sectionTitle === sectionTitle) {
      lastGroup.items.push(chunk)
    } else {
      groups.push({
        key: `${chunk.id}`,
        sectionTitle,
        items: [chunk],
      })
    }
  }
  return groups
})

const sourceUrl = computed(() => safeExternalUrl(props.detail?.document.source_url))
const attachmentUrl = computed(() => safeExternalUrl(props.detail?.document.attachment_url))
// 附件地址与原文地址规范化后一致时视为重复，只保留“官方原文”入口。
const attachmentIsDistinct = computed(
  () => Boolean(attachmentUrl.value && attachmentUrl.value !== sourceUrl.value),
)

const primaryRelation = computed<PolicyRelationLink | null>(() => {
  const document = props.detail?.document
  const relations = props.detail?.relations ?? []
  if (!document || !relations.length) {
    return null
  }
  // 优先对比当前文档作为新版的关系，其次作为旧版，最后兜底第一条。
  return (
    relations.find((relation) => relation.new_doc_id === document.id) ??
    relations.find((relation) => relation.old_doc_id === document.id) ??
    relations[0]
  )
})

function comparePrimaryRelation(): void {
  if (primaryRelation.value) {
    emit('compare-relation', primaryRelation.value)
  }
}

function relationPartner(relation: PolicyRelationLink, side: 'old' | 'new'): string {
  return side === 'old'
    ? `${relation.old_title}${relation.old_doc_number ? ` · ${relation.old_doc_number}` : ''}`
    : `${relation.new_title}${relation.new_doc_number ? ` · ${relation.new_doc_number}` : ''}`
}

function clauseLabel(value: string | null): string {
  if (!value) {
    return '—'
  }
  const attachment = value.match(/^附件\s*\d*/)
  return attachment?.[0] ?? value
}

const panelRootRef = ref<HTMLElement | null>(null)

function normalizeClauseText(value?: string | null): string {
  return (value ?? '').replace(/\s+/g, '')
}

function isHighlightedClause(clauseNumber: string | null): boolean {
  const target = normalizeClauseText(props.highlightClause)
  const current = normalizeClauseText(clauseNumber)
  if (!target || !current) {
    return false
  }
  return current === target || current.includes(target) || target.includes(current)
}

watch(
  () => [props.detail?.document.id, props.highlightClause] as const,
  () => {
    if (!props.detail || !props.highlightClause) {
      return
    }
    void nextTick(() => {
      const targetEl = panelRootRef.value?.querySelector<HTMLElement>('.clause-row.is-highlighted')
      targetEl?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    })
  },
  { immediate: true },
)
</script>

<template>
  <div ref="panelRootRef" class="detail-panel">
    <div v-if="loading" class="reader-loading">
      <span class="skeleton-line"></span>
      <span class="skeleton-line medium"></span>
      <span class="skeleton-line"></span>
    </div>

    <ErrorBanner v-else-if="error" class="reader-error-banner" :message="error" />

    <div v-else-if="!detail" class="workspace-empty">
      {{ hasResults ? '选择左侧政策查看条款' : '当前筛选条件下暂无政策' }}
    </div>

    <article v-else :key="detail.document.id" class="reader">
      <header class="reader-head">
        <div class="reader-eyebrow">
          <span class="reader-doc">{{ detail.document.doc_number ?? '未标注文号' }}</span>
          <span class="status-tag" :class="statusToneClass(detail.document.status)">
            {{ POLICY_STATUS_LABELS[detail.document.status] ?? detail.document.status }}
          </span>
          <a
            v-if="sourceUrl"
            class="reader-source-link"
            :href="sourceUrl ?? undefined"
            target="_blank"
            rel="noopener noreferrer"
          >
            <span>官方原文</span>
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <path
                d="M4.5 2.5h5v5M9.5 2.5 3 9M2.5 4.8v4.7h4.7"
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="1.1"
              />
            </svg>
          </a>
          <a
            v-if="attachmentIsDistinct"
            class="reader-source-link is-attachment"
            :href="attachmentUrl ?? undefined"
            target="_blank"
            rel="noopener noreferrer"
          >
            <span>原始附件</span>
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <path
                d="M4.5 2.5h5v5M9.5 2.5 3 9M2.5 4.8v4.7h4.7"
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="1.1"
              />
            </svg>
          </a>
        </div>
        <h2>{{ detail.document.title }}</h2>
        <div class="reader-meta">
          <span>{{ SOURCE_PORTAL_LABELS[detail.document.source_portal] ?? detail.document.source_portal }}</span>
          <span v-if="formatPolicyCategory(detail.document.category, isAdmin)">
            {{ formatPolicyCategory(detail.document.category, isAdmin) }}
          </span>
          <span>发文 {{ formatDate(detail.document.issue_date) }}</span>
          <span>生效 {{ formatDate(detail.document.effective_date) }}</span>
          <span>适用 {{ formatApplicableGrades(detail.document.applicable_grades) }}</span>
        </div>
        <div class="reader-actions">
          <button type="button" class="reader-ask" @click="emit('ask')">
            针对此政策提问
          </button>
          <button
            v-if="primaryRelation"
            type="button"
            class="reader-compare"
            @click="comparePrimaryRelation"
          >
            对比历史版本
          </button>
          <template v-if="isAdmin">
            <button type="button" class="reader-admin" @click="emit('edit')">
              编辑
            </button>
            <button type="button" class="reader-admin" @click="emit('convert')">
              转为通知
            </button>
            <button
              type="button"
              class="reader-admin"
              @click="emit('manage-relations')"
            >
              管理版本关系
            </button>
            <button
              type="button"
              class="reader-admin is-danger"
              @click="emit('delete')"
            >
              删除
            </button>
          </template>
        </div>
      </header>

      <section v-if="detail.relations.length" class="reader-section">
        <h3>版本关系</h3>
        <article
          v-for="relation in detail.relations"
          :key="relation.id"
          class="relation-card"
        >
          <div class="relation-line">
            <span>{{ relationPartner(relation, 'old') }}</span>
            <i aria-hidden="true">→</i>
            <span>{{ relationPartner(relation, 'new') }}</span>
            <em>{{ RELATION_TYPE_LABELS[relation.relation_type] ?? relation.relation_type }}</em>
          </div>
          <p v-if="relation.evidence_clause">{{ relation.evidence_clause }}</p>
          <button type="button" @click="emit('compare-relation', relation)">对比</button>
        </article>
      </section>

      <section class="reader-section">
        <h3>条款 {{ detail.chunks.length }}</h3>
        <div v-for="group in chunkGroups" :key="group.key" class="clause-group">
          <h4 v-if="group.sectionTitle" class="clause-group-title">
            {{ group.sectionTitle }}
          </h4>
          <article
            v-for="chunk in group.items"
            :key="chunk.id"
            class="clause-row"
            :class="{ 'is-highlighted': isHighlightedClause(chunk.clause_number) }"
          >
            <span :title="chunk.clause_number ?? undefined">
              {{ clauseLabel(chunk.clause_number) }}
            </span>
            <ClauseContent
              :content="chunk.content"
              :strip-leading-clause="chunk.clause_number"
            />
          </article>
        </div>
      </section>

      <section v-if="detail.version_chain.length > 1" class="reader-section">
        <h3>相关版本链</h3>
        <div class="version-list">
          <button
            v-for="item in detail.version_chain"
            :key="item.id"
            type="button"
            :class="{ active: item.id === detail.document.id }"
            @click="emit('open-document', item.id)"
          >
            <span class="status-tag" :class="statusToneClass(item.status)">
              {{ POLICY_STATUS_LABELS[item.status] ?? item.status }}
            </span>
            {{ item.title }}
          </button>
        </div>
      </section>
    </article>
  </div>
</template>

<style scoped>
.reader-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 28px;
}

.reader-loading .medium {
  width: 70%;
}

.reader-error-banner {
  margin: 22px;
}

.workspace-empty {
  display: grid;
  min-height: 320px;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
  place-items: center;
}

.reader {
  max-width: 860px;
  padding: 30px 34px 42px;
  margin: 0 auto;
  animation: reader-enter 160ms var(--ease) both;
}

.reader-head {
  padding-bottom: 18px;
  border-bottom: 1px solid var(--line);
}

.reader-eyebrow {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 9px;
}

.reader-doc {
  padding: 2px 7px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.reader-source-link {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 2px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 5px;
  font-size: 12px;
  font-weight: 500;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reader-source-link svg {
  width: 9px;
  height: 9px;
  transition: transform var(--dur-fast) var(--ease);
}

.reader-source-link:hover svg {
  transform: translate(1.5px, -1.5px);
}

.reader-source-link:hover {
  color: var(--indigo-deep);
  background: var(--indigo-soft);
}

.reader-source-link.is-attachment {
  color: var(--moss);
  background: var(--success-faint);
}

.reader-source-link.is-attachment:hover {
  color: #fff;
  background: var(--moss);
}

.reader-head h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.5;
  letter-spacing: 0.005em;
}

.reader-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
  color: var(--ink-faint);
  font-size: 13px;
}

.reader-meta span {
  padding: 2px 7px;
  background: #f7f5f0;
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}

.reader-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.reader-actions button {
  height: 31px;
  padding: 0 13px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.reader-actions button:hover {
  box-shadow: 0 4px 10px -8px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.reader-actions button:active {
  box-shadow: none;
  transform: translateY(0) scale(0.98);
}

.reader-ask {
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
}

.reader-ask:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.reader-compare {
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
}

.reader-compare:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.reader-admin {
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
}

.reader-admin:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.reader-admin.is-danger {
  color: var(--cinnabar);
  border-color: rgba(184, 59, 42, 0.2);
}

.reader-admin.is-danger:hover {
  color: #fff;
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.reader-section {
  margin-top: 26px;
}

.reader-section h3 {
  display: flex;
  gap: 10px;
  align-items: center;
  margin: 0 0 12px;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.reader-section h3::after {
  flex: 1;
  height: 1px;
  content: '';
  background: var(--line);
}

.relation-card {
  padding: 12px 14px;
  margin-bottom: 8px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 10px;
}

.relation-line {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: baseline;
  color: var(--ink-soft);
  font-size: 13px;
}

.relation-line i {
  color: var(--ink-muted);
  font-style: normal;
}

.relation-line em {
  padding: 1px 6px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border-radius: 4px;
  font-size: 12px;
  font-style: normal;
}

.relation-card p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.75;
}

.relation-card button {
  padding: 4px 9px;
  margin-top: 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 0;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);
}

.relation-card button:hover {
  background: var(--indigo-soft);
}

.clause-row {
  display: grid;
  grid-template-columns: 84px minmax(0, 1fr);
  gap: 14px;
  max-width: 100%;
  padding: 13px 10px 13px 7px;
  margin: 0 -10px;
  overflow: hidden;
  text-overflow: ellipsis;
  border-bottom: 1px solid var(--line);
  border-left: 3px solid transparent;
  border-radius: 8px;
  transition:
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease);
}

.clause-row:hover {
  background: #fbf9f4;
}

.clause-row.is-highlighted {
  background: var(--indigo-faint);
  border-left-color: var(--indigo);
}

.clause-row.is-highlighted:hover {
  background: var(--indigo-faint);
}

.clause-row > span {
  align-self: start;
  justify-self: start;
  max-width: 100%;
  padding: 1px 7px;
  overflow: hidden;
  color: var(--indigo);
  text-overflow: ellipsis;
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.7;
  white-space: nowrap;
}

.clause-group + .clause-group {
  margin-top: 10px;
}

.clause-group-title {
  margin: 18px 0 2px;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.clause-group:first-child .clause-group-title {
  margin-top: 0;
}

.version-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.version-list button {
  display: flex;
  gap: 6px;
  align-items: center;
  max-width: 100%;
  padding: 7px 10px;
  overflow: hidden;
  color: var(--ink-soft);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 13px;
  cursor: pointer;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.version-list button:hover {
  border-color: rgba(30, 58, 95, 0.16);
  background: var(--surface-hover);
}

.version-list button.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.24);
}

@keyframes reader-enter {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 760px) {
  .reader {
    padding: 20px 16px 28px;
  }

  .reader-head h2 {
    font-size: 18px;
  }

  .clause-row {
    grid-template-columns: 74px minmax(0, 1fr);
    gap: 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .reader {
    animation: none;
  }

  .reader-actions button:hover {
    transform: none;
  }
}
</style>
