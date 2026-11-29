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
      <span class="bracket-mark" aria-hidden="true">[1]</span>
      <strong>证据待引用</strong>
      <p>回答生成后，点击正文中的引用徽标即可在此定位原文条款。</p>
    </div>

    <article
      v-for="citation in citations"
      :key="citation.index"
      :ref="(element) => setCardRef(citation.index, element)"
      class="source-card"
      :class="{ 'is-target': activeIndex === citation.index }"
      @click="emit('select', citation.index)"
    >
      <header class="source-card-head">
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
        <span v-if="!citation.doc_number && !citation.clause_number">未标注文号与条款</span>
      </div>

      <p v-if="citation.fetched_at" class="fetched">
        抓取于 {{ formatDateTime(citation.fetched_at) }}
      </p>

      <p class="excerpt">{{ citation.excerpt }}</p>

      <a
        v-if="citation.source_url"
        class="source-link"
        :href="citation.source_url"
        target="_blank"
        rel="noopener noreferrer"
        @click.stop
      >
        查看官方原文 ↗
      </a>
      <span v-else class="source-link is-disabled">未提供官方原文链接</span>
    </article>
  </div>
</template>

<style scoped>
.source-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.source-empty {
  padding: 26px 10px 20px;
}

.bracket-mark {
  display: inline-block;
  margin-bottom: 10px;
  color: var(--cinnabar);
  font-family: Georgia, serif;
  font-size: 16px;
}

.source-empty strong {
  display: block;
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 600;
}

.source-empty p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.8;
}

.source-card {
  position: relative;
  padding: 13px 13px 12px;
  background: rgba(255, 253, 248, 0.62);
  border: 1px solid var(--line);
  border-left: 2px solid transparent;
  border-radius: 2px;
  cursor: pointer;
  transition:
    border-color 0.2s ease,
    background-color 0.2s ease,
    transform 0.2s ease;
}

.source-card:hover {
  background: rgba(255, 253, 248, 0.9);
  border-color: var(--line-strong);
}

.source-card.is-target {
  background: rgba(255, 253, 248, 0.98);
  border-color: rgba(159, 49, 40, 0.32);
  border-left-color: var(--cinnabar);
  box-shadow: 0 10px 24px rgba(47, 41, 28, 0.08);
  animation: source-flash 1.4s ease;
}

.source-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-bottom: 7px;
}

.source-index {
  color: var(--cinnabar);
  font-family: Georgia, serif;
  font-size: 11px;
  font-weight: 700;
}

.source-type {
  padding: 1px 5px;
  border: 1px solid var(--line);
  border-radius: 2px;
  font-size: 8px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.source-type.is-policy {
  color: var(--cinnabar);
  border-color: rgba(159, 49, 40, 0.25);
}

.source-type.is-notice {
  color: #9b631f;
  border-color: rgba(170, 134, 82, 0.35);
}

.source-type.is-guide {
  color: var(--moss);
  border-color: rgba(81, 107, 89, 0.3);
}

.source-type.is-calendar {
  color: var(--ink-soft);
  border-color: var(--line-strong);
}

.source-card-head .status-tag {
  margin-left: auto;
  padding: 1px 6px;
  font-size: 8px;
}

.source-card h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.55;
}

.source-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
  color: var(--ink-faint);
  font-size: 9px;
}

.source-meta span {
  position: relative;
}

.source-meta span + span::before {
  margin-right: 8px;
  content: '·';
}

.fetched {
  margin: 5px 0 0;
  color: #9b631f;
  font-size: 8px;
  letter-spacing: 0.02em;
}

.excerpt {
  display: -webkit-box;
  margin: 8px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 10px;
  line-height: 1.72;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 6;
}

.source-link {
  display: inline-block;
  padding-top: 8px;
  margin-top: 8px;
  color: var(--cinnabar);
  border-top: 1px solid var(--line);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.source-link:hover {
  color: var(--cinnabar-deep);
  text-decoration: underline;
}

.source-link.is-disabled {
  color: var(--ink-faint);
  font-weight: 400;
}

@keyframes source-flash {
  0% {
    background: rgba(159, 49, 40, 0.1);
  }
  100% {
    background: rgba(255, 253, 248, 0.98);
  }
}
</style>
