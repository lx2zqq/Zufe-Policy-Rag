<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'

import type { ConflictDetail, RuleSourceSpec } from '@/api/assistance'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import { safeExternalUrl } from '@/utils/display'

const props = withDefaults(
  defineProps<{
    sources: RuleSourceSpec[]
    sourceKeys?: string[]
    conflicts?: ConflictDetail[]
    compact?: boolean
  }>(),
  {
    sourceKeys: () => [],
    conflicts: () => [],
    compact: false,
  },
)

const emit = defineEmits<{
  navigate: []
}>()

const COLLAPSE_THRESHOLD = 8
const COLLAPSED_GROUP_LIMIT = 2
const COLLAPSED_CLAUSE_LIMIT = 4

interface EvidenceGroup {
  key: string
  kind: 'policy' | 'notice'
  title: string
  displayTitle: string
  docNumber: string | null
  items: RuleSourceSpec[]
  hiddenCount: number
}

const expanded = ref(false)

const filteredSources = computed(() => {
  if (!props.sourceKeys.length) {
    return props.sources
  }
  const keySet = new Set(props.sourceKeys)
  return props.sources.filter((src) => keySet.has(src.source_key))
})

function formatPolicyTitle(title: string): string {
  const trimmed = title.trim()
  if (!trimmed) {
    return '未命名政策'
  }
  if (trimmed.startsWith('《') && trimmed.endsWith('》')) {
    return trimmed
  }
  return `《${trimmed}》`
}

function groupKey(src: RuleSourceSpec): string {
  if (src.kind === 'policy') {
    return src.document_id
      ? `policy-doc-${src.document_id}`
      : `policy-title-${src.title.trim()}`
  }
  return src.notice_id
    ? `notice-id-${src.notice_id}`
    : `notice-title-${src.title.trim()}`
}

const groupedSources = computed<EvidenceGroup[]>(() => {
  const groups: EvidenceGroup[] = []
  const groupIndex = new Map<string, EvidenceGroup>()
  for (const src of filteredSources.value) {
    const key = groupKey(src)
    let group = groupIndex.get(key)
    if (!group) {
      const title =
        src.title.trim() || (src.kind === 'policy' ? '未命名政策' : '未命名通知')
      group = {
        key,
        kind: src.kind,
        title,
        displayTitle: src.kind === 'policy' ? formatPolicyTitle(title) : title,
        docNumber: null,
        items: [],
        hiddenCount: 0,
      }
      groupIndex.set(key, group)
      groups.push(group)
    }
    if (!group.docNumber && src.doc_number) {
      group.docNumber = src.doc_number
    }
    group.items.push(src)
  }
  return groups
})

const isCollapsible = computed(
  () => !props.compact && filteredSources.value.length > COLLAPSE_THRESHOLD,
)

const displayGroups = computed<EvidenceGroup[]>(() => {
  const groups = groupedSources.value
  if (!isCollapsible.value || expanded.value) {
    return groups
  }
  return groups.slice(0, COLLAPSED_GROUP_LIMIT).map((group) => {
    const visibleItems = group.items.slice(0, COLLAPSED_CLAUSE_LIMIT)
    return {
      ...group,
      items: visibleItems,
      hiddenCount: Math.max(0, group.items.length - visibleItems.length),
    }
  })
})

watch(
  () => [props.sourceKeys, props.sources] as const,
  () => {
    expanded.value = false
  },
)

function sourceRoute(src: RuleSourceSpec) {
  if (src.kind === 'policy' && src.document_id) {
    return {
      path: '/versions',
      query: {
        doc: String(src.document_id),
        ...(src.clause_number ? { clause: src.clause_number } : {}),
      },
    }
  }
  if (src.kind === 'notice') {
    if (src.notice_id) {
      return {
        path: '/notices',
        query: { id: String(src.notice_id) },
      }
    }
    const title = src.title.trim()
    if (!title) {
      return null
    }
    return {
      path: '/notices',
      query: { keyword: title },
    }
  }
  return null
}

function externalUrl(src: RuleSourceSpec): string | null {
  return safeExternalUrl(src.source_url)
}

function clauseLabel(src: RuleSourceSpec): string {
  if (src.clause_number) {
    return src.clause_number
  }
  if (src.kind === 'notice') {
    return '通知要点'
  }
  return src.source_label || '相关条款'
}

function cardTitle(src: RuleSourceSpec): string {
  const title = src.title.trim()
  if (src.kind === 'policy') {
    return formatPolicyTitle(title)
  }
  return title || '未命名通知'
}

function chipAriaLabel(src: RuleSourceSpec): string {
  return `${cardTitle(src)} ${clauseLabel(src)}`
}
</script>

<template>
  <div class="evidence-wrap">
    <section
      v-for="conflict in conflicts"
      :key="conflict.condition_key"
      class="conflict-box"
    >
      <header class="conflict-head">
        <span class="conflict-tag">口径差异提示</span>
        <strong>{{ conflict.label }}</strong>
      </header>
      <p class="conflict-summary">{{ conflict.summary }}</p>
      <div class="conflict-grid">
        <article
          v-for="src in conflict.sources"
          :key="src.source_key"
          class="conflict-card"
        >
          <div class="conflict-card-head">
            <span
              class="kind-pill"
              :class="src.kind === 'policy' ? 'is-policy' : 'is-notice'"
            >
              {{ src.kind === 'policy' ? '正式政策' : '通知' }}
            </span>
            <RouterLink
              v-if="sourceRoute(src)"
              class="source-link"
              :to="sourceRoute(src)!"
              @click="emit('navigate')"
            >
              定位原文
            </RouterLink>
          </div>
          <h4>{{ src.doc_number ? `${src.doc_number} · ${src.title}` : src.title }}</h4>
          <span v-if="src.clause_number" class="clause-tag">{{ src.clause_number }}</span>
          <ClauseContent class="excerpt" :content="src.excerpt" compact />
        </article>
      </div>
    </section>

    <div
      v-if="filteredSources.length"
      class="evidence-groups"
      :class="{ 'is-compact': compact }"
    >
      <div
        v-for="group in displayGroups"
        :key="group.key"
        class="evidence-group"
        :class="group.kind === 'notice' ? 'is-notice' : 'is-policy'"
      >
        <div class="evidence-doc">
          <span class="doc-title">{{ group.displayTitle }}</span>
          <span v-if="group.docNumber" class="doc-number">{{ group.docNumber }}</span>
          <span v-if="group.kind === 'notice'" class="doc-kind">通知</span>
        </div>

        <div class="clause-list">
          <el-popover
            v-for="src in group.items"
            :key="src.source_key"
            trigger="hover"
            placement="top"
            :width="360"
            :show-after="120"
            :hide-after="60"
            popper-class="citation-evidence-popper"
          >
            <template #reference>
              <span class="clause-ref">
                <RouterLink
                  v-if="sourceRoute(src)"
                  class="clause-chip"
                  :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
                  :to="sourceRoute(src)!"
                  :aria-label="`查看原文：${chipAriaLabel(src)}`"
                  @click="emit('navigate')"
                >
                  {{ clauseLabel(src) }}
                </RouterLink>
                <a
                  v-else-if="externalUrl(src)"
                  class="clause-chip"
                  :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
                  :href="externalUrl(src)!"
                  target="_blank"
                  rel="noopener noreferrer"
                  :aria-label="`打开来源：${chipAriaLabel(src)}`"
                >
                  {{ clauseLabel(src) }}
                </a>
                <span
                  v-else
                  class="clause-chip is-static"
                  :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
                  tabindex="0"
                  :aria-label="chipAriaLabel(src)"
                >
                  {{ clauseLabel(src) }}
                </span>
              </span>
            </template>

            <div
              class="evidence-card"
              :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
            >
              <div class="evidence-card-top">
                <span class="evidence-card-kind">
                  {{ src.kind === 'policy' ? '正式政策' : '通知' }}
                </span>
                <span class="evidence-card-clause">{{ clauseLabel(src) }}</span>
              </div>
              <strong class="evidence-card-title">{{ cardTitle(src) }}</strong>
              <p v-if="src.doc_number" class="evidence-card-number">
                {{ src.doc_number }}
              </p>
              <div class="evidence-card-excerpt">
                <span class="evidence-card-section-label">条款节选</span>
                <ClauseContent
                  v-if="src.excerpt"
                  :content="src.excerpt"
                  :strip-leading-clause="src.clause_number"
                  compact
                />
                <p v-else class="evidence-card-empty">
                  暂无条款节选，可点击标签定位原文查看。
                </p>
              </div>
              <p
                v-if="src.source_label && src.source_label !== src.title"
                class="evidence-card-label"
              >
                {{ src.source_label }}
              </p>
            </div>
          </el-popover>
          <span v-if="group.hiddenCount" class="clause-more">
            +{{ group.hiddenCount }}
          </span>
        </div>
      </div>

      <button
        v-if="isCollapsible"
        type="button"
        class="evidence-toggle"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{
          expanded
            ? '收起'
            : `展开全部依据（共 ${filteredSources.length} 条）`
        }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.evidence-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.conflict-box {
  padding: 12px 14px;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.22);
  border-radius: 12px;
}

.conflict-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.conflict-head strong {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 600;
}

.conflict-tag {
  padding: 2px 8px;
  color: #fff;
  background: var(--amber);
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.conflict-summary {
  margin: 0 0 10px;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
}

.conflict-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.conflict-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.08);
  border-radius: 10px;
}

.conflict-card-head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
}

.kind-pill {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.kind-pill.is-policy {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.kind-pill.is-notice {
  color: var(--amber);
  background: var(--amber-faint);
}

.source-link {
  color: var(--indigo);
  font-size: 12px;
  font-weight: 600;
}

.source-link:hover {
  text-decoration: underline;
}

.conflict-card h4 {
  margin: 0;
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.45;
}

.clause-tag {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.excerpt {
  color: var(--ink-soft);
}

.excerpt :deep(.clause-paragraph) {
  font-size: 12.5px;
  line-height: 1.6;
}

.evidence-groups {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.evidence-group {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  align-items: center;
  padding: 7px 10px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.evidence-group.is-notice {
  background: color-mix(in srgb, var(--amber-faint) 68%, var(--paper));
  border-color: rgba(180, 83, 9, 0.14);
}

.evidence-doc {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 2px 6px;
  align-items: baseline;
  min-width: 0;
}

.doc-title {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.doc-number {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.5;
}

.doc-kind {
  padding: 0 6px;
  color: var(--amber);
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(180, 83, 9, 0.16);
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.6;
}

.clause-list {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}

.clause-ref {
  display: inline-flex;
}

.clause-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.55;
  text-decoration: none;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.clause-chip.is-policy {
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid rgba(30, 58, 95, 0.16);
}

.clause-chip.is-policy:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.clause-chip.is-notice {
  color: var(--amber);
  background: var(--surface);
  border: 1px solid rgba(180, 83, 9, 0.18);
}

.clause-chip.is-notice:hover {
  color: #fff;
  background: var(--amber);
  border-color: var(--amber);
}

.clause-chip.is-static {
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px dashed var(--line-strong);
}

.clause-chip:focus-visible {
  outline: 2px solid var(--indigo);
  outline-offset: 2px;
}

.clause-more {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.evidence-toggle {
  align-self: flex-start;
  padding: 2px 7px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.evidence-toggle:hover {
  background: var(--indigo-faint);
}

.evidence-toggle:focus-visible {
  outline: 2px solid var(--indigo);
  outline-offset: 2px;
}

.evidence-groups.is-compact {
  gap: 4px;
}

.evidence-groups.is-compact .evidence-group {
  gap: 3px 7px;
  padding: 4px 8px;
  background: var(--surface-muted);
  border-color: transparent;
  border-radius: 8px;
}

.evidence-groups.is-compact .evidence-group.is-notice {
  background: color-mix(in srgb, var(--amber-faint) 62%, var(--surface-muted));
}

.evidence-groups.is-compact .doc-title {
  font-size: 11.5px;
}

.evidence-groups.is-compact .doc-number {
  font-size: 10.5px;
}

.evidence-groups.is-compact .doc-kind {
  font-size: 10px;
}

.evidence-groups.is-compact .clause-chip {
  padding: 0 7px;
  font-size: 11.5px;
}

@media (max-width: 640px) {
  .conflict-grid {
    grid-template-columns: 1fr;
  }
}
</style>

<style>
.citation-evidence-popper.el-popover.el-popper {
  max-width: calc(100vw - 24px);
  padding: 0;
  overflow: hidden;
  background: #fffdf8;
  border: 1px solid rgba(154, 106, 58, 0.22);
  border-radius: 14px;
  box-shadow:
    0 2px 6px rgba(15, 23, 42, 0.05),
    0 22px 50px -22px rgba(30, 58, 95, 0.32);
}

.citation-evidence-popper.el-popover .el-popper__arrow::before {
  background: #fffdf8;
  border-color: rgba(154, 106, 58, 0.22);
}

.citation-evidence-popper .evidence-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 16px;
  color: var(--ink-soft);
}

.citation-evidence-popper .evidence-card-top {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  justify-content: space-between;
}

.citation-evidence-popper .evidence-card-kind {
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
}

.citation-evidence-popper .evidence-card.is-notice .evidence-card-kind {
  color: var(--amber);
  background: var(--amber-faint);
  border-color: rgba(180, 83, 9, 0.16);
}

.citation-evidence-popper .evidence-card-clause {
  padding: 1px 8px;
  color: var(--indigo);
  background: #fff;
  border: 1px solid rgba(30, 58, 95, 0.16);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
}

.citation-evidence-popper .evidence-card.is-notice .evidence-card-clause {
  color: var(--amber);
  border-color: rgba(180, 83, 9, 0.18);
}

.citation-evidence-popper .evidence-card-title {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.5;
}

.citation-evidence-popper .evidence-card-number {
  margin: -4px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.citation-evidence-popper .evidence-card-excerpt {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.citation-evidence-popper .evidence-card-section-label {
  color: var(--ink-muted);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.citation-evidence-popper .evidence-card-excerpt .clause-content {
  color: var(--ink-soft);
}

.citation-evidence-popper .evidence-card-empty,
.citation-evidence-popper .evidence-card-label {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.55;
}
</style>
