<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import { nextTick, watch } from 'vue'

import type { Citation } from '@/api/qa'
import {
  citationSourceClass,
  formatDateTime,
  statusLabel,
  statusToneClass,
} from '@/utils/display'

const props = defineProps<{
  citations: Citation[]
  activeIndex: number | null
}>()

const emit = defineEmits<{
  select: [index: number]
}>()

const cardRefs = new Map<number, HTMLElement>()

function setCardRef(
  index: number,
  element: Element | ComponentPublicInstance | null,
): void {
  if (element instanceof HTMLElement) {
    cardRefs.set(index, element)
  } else {
    cardRefs.delete(index)
  }
}

watch(
  () => props.activeIndex,
  async (index) => {
    if (index === null) {
      return
    }
    await nextTick()
    cardRefs.get(index)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  },
)
</script>

<template>
  <div class="source-list">
    <div v-if="!citations.length" class="source-empty">
      <span aria-hidden="true">↗</span>
      <p>暂无原文依据</p>
    </div>

    <article
      v-for="citation in citations"
      :key="citation.index"
      :ref="(element) => setCardRef(citation.index, element)"
      class="source-card"
      :class="{ 'is-target': activeIndex === citation.index }"
      @click="emit('select', citation.index)"
    >
      <header class="source-head">
        <span class="source-index">[{{ citation.index }}]</span>
        <span class="source-type" :class="citationSourceClass(citation.source_type)">
          {{ citation.source_type }}
        </span>
        <span class="status-tag" :class="statusToneClass(citation.status)">
          {{ statusLabel(citation.status) }}
        </span>
      </header>

      <h3>{{ citation.doc_title }}</h3>

      <div class="source-meta">
        <span v-if="citation.doc_number">{{ citation.doc_number }}</span>
        <span v-if="citation.clause_number">{{ citation.clause_number }}</span>
        <span v-if="!citation.doc_number && !citation.clause_number">未标注文号</span>
      </div>

      <p v-if="citation.fetched_at" class="source-fetched">
        抓取于 {{ formatDateTime(citation.fetched_at) }}
      </p>

      <p class="source-excerpt">{{ citation.excerpt }}</p>

      <a
        v-if="citation.source_url"
        class="source-link"
        :href="citation.source_url"
        target="_blank"
        rel="noopener noreferrer"
        @click.stop
      >
        查看原文
        <span aria-hidden="true">↗</span>
      </a>
      <span v-else class="source-link is-disabled">暂无原文链接</span>
    </article>
  </div>
</template>

<style scoped>
.source-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.source-empty {
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: center;
  padding: 48px 12px;
  color: var(--ink-muted);
  text-align: center;
}

.source-empty span {
  font-size: 20px;
}

.source-empty p {
  margin: 0;
  font-size: 12px;
}

.source-card {
  padding: 12px 13px;
  cursor: pointer;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  transition:
    border-color 0.2s ease,
    background-color 0.2s ease,
    box-shadow 0.2s ease;
}

.source-card:hover {
  border-color: var(--line-strong);
}

.source-card.is-target {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.28);
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.05);
}

.source-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin-bottom: 6px;
}

.source-index {
  color: var(--cinnabar);
  font-family: Georgia, serif;
  font-size: 11px;
  font-weight: 600;
}

.source-type {
  padding: 1px 6px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-radius: 4px;
  font-size: 10px;
}

.source-type.is-policy {
  color: var(--indigo);
  background: var(--indigo-soft);
}

.source-type.is-notice {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.source-type.is-guide {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.source-type.is-calendar {
  color: var(--ink-faint);
  background: var(--surface-muted);
}

.source-head .status-tag {
  margin-left: auto;
  font-size: 10px;
}

.source-card h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-sans);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.55;
}

.source-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 10px;
  margin-top: 3px;
  color: var(--ink-faint);
  font-size: 11px;
}

.source-meta span + span::before {
  margin-right: 10px;
  content: '·';
}

.source-fetched {
  margin: 4px 0 0;
  color: var(--ink-muted);
  font-size: 10px;
}

.source-excerpt {
  display: -webkit-box;
  margin: 8px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.72;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 6;
}

.source-link {
  display: inline-block;
  margin-top: 9px;
  color: var(--indigo);
  font-size: 11px;
  font-weight: 500;
}

.source-link:hover {
  color: var(--indigo-deep);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.source-link.is-disabled {
  color: var(--ink-muted);
  font-weight: 400;
}
</style>
