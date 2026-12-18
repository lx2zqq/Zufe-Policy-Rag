<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

import type { Citation } from '@/api/qa'
import {
  citationSourceClass,
  safeExternalUrl,
  statusLabel,
  statusToneClass,
} from '@/utils/display'

const props = defineProps<{
  citations: Citation[]
  activeIndex: number | null
  pulseToken?: number
}>()

const emit = defineEmits<{
  select: [index: number]
}>()

const cardRefs = new Map<number, HTMLElement>()
const pulseIndex = ref<number | null>(null)
const expandedIndices = ref<number[]>([])
let pulseTimer: number | undefined
let pulseFrame: number | undefined
let pulseSeq = 0
let disposed = false

function accentClass(citation: Citation): string {
  if (citation.source_type === '时效通知' || citation.source_type === '校历') {
    return 'is-accent-notice'
  }
  if (citation.status === 'repealed') {
    return 'is-accent-repealed'
  }
  if (citation.status === 'pending_review') {
    return 'is-accent-pending'
  }
  return 'is-accent-active'
}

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

function clearPulseFrame(): void {
  if (pulseFrame !== undefined) {
    window.cancelAnimationFrame(pulseFrame)
    pulseFrame = undefined
  }
}

function clearPulseTimer(): void {
  if (pulseTimer !== undefined) {
    window.clearTimeout(pulseTimer)
    pulseTimer = undefined
  }
}

function waitForFrame(): Promise<void> {
  return new Promise((resolve) => {
    window.requestAnimationFrame(() => resolve())
  })
}

function scrollCardIntoView(card: HTMLElement): void {
  // 仅滚动面板自身的滚动容器，避免 scrollIntoView 连带移动外层页面。
  const container = card.closest<HTMLElement>('.source-panel-body')
  if (!container) {
    card.scrollIntoView({ behavior: 'smooth', block: 'center' })
    return
  }
  const cardRect = card.getBoundingClientRect()
  const containerRect = container.getBoundingClientRect()
  const targetTop =
    container.scrollTop +
    (cardRect.top - containerRect.top) -
    (container.clientHeight - cardRect.height) / 2
  container.scrollTo({
    top: Math.max(0, targetTop),
    behavior: 'smooth',
  })
}

function isLongExcerpt(citation: Citation): boolean {
  return citation.excerpt.length > 140
}

function isExcerptExpanded(index: number): boolean {
  return expandedIndices.value.includes(index)
}

function toggleExcerpt(index: number): void {
  if (isExcerptExpanded(index)) {
    expandedIndices.value = expandedIndices.value.filter((item) => item !== index)
  } else {
    expandedIndices.value = [...expandedIndices.value, index]
  }
}

watch(
  () => props.citations,
  () => {
    // 切换到另一轮回答时，清空上一轮卡片的“展开更多”状态。
    expandedIndices.value = []
  },
)

watch(
  () => [props.activeIndex, props.pulseToken ?? 0] as const,
  async ([index]) => {
    // 重触发前先取消上一帧，避免两个脉冲动画叠加或卸载后仍写入状态。
    const runId = ++pulseSeq
    clearPulseFrame()
    clearPulseTimer()
    if (index === null) {
      pulseIndex.value = null
      return
    }
    await nextTick()
    // 面板展开动画期间等待一帧，确保卡片布局已完成再计算滚动位置。
    await waitForFrame()
    if (disposed || runId !== pulseSeq) {
      return
    }
    const card = cardRefs.get(index)
    if (card) {
      scrollCardIntoView(card)
    }

    pulseIndex.value = null
    pulseFrame = window.requestAnimationFrame(() => {
      pulseFrame = undefined
      pulseIndex.value = index
    })
    pulseTimer = window.setTimeout(() => {
      pulseTimer = undefined
      pulseIndex.value = null
    }, 1250)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  clearPulseFrame()
  clearPulseTimer()
})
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
      :class="[
        accentClass(citation),
        {
          'is-target': activeIndex === citation.index,
          'is-pulsing': pulseIndex === citation.index,
        },
      ]"
      role="button"
      tabindex="0"
      @click="emit('select', citation.index)"
      @keydown.enter="emit('select', citation.index)"
      @keydown.space.prevent="emit('select', citation.index)"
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
        <!-- 校历/通知/指南本无文号，只有正式政策缺失时才需要兜底提示。 -->
        <span
          v-if="
            citation.source_type === '正式政策' &&
            !citation.doc_number &&
            !citation.clause_number
          "
        >
          未标注文号
        </span>
      </div>

      <p
        class="source-excerpt"
        :class="{ 'is-expanded': isExcerptExpanded(citation.index) }"
      >
        {{ citation.excerpt }}
      </p>

      <div class="source-card-actions">
        <button
          v-if="isLongExcerpt(citation)"
          type="button"
          class="excerpt-toggle"
          :aria-expanded="isExcerptExpanded(citation.index)"
          @click.stop="toggleExcerpt(citation.index)"
          @keydown.stop
        >
          {{ isExcerptExpanded(citation.index) ? '收起' : '展开更多' }}
        </button>

        <a
          v-if="safeExternalUrl(citation.source_url)"
          class="source-link"
          :href="safeExternalUrl(citation.source_url) ?? undefined"
          target="_blank"
          rel="noopener noreferrer"
          @click.stop
          @keydown.stop
        >
          <span>查看原文</span>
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
        <span v-else class="source-link is-disabled">暂无原文链接</span>
      </div>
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
  font-size: 13px;
  line-height: 1.75;
}

.source-card {
  position: relative;
  padding: 14px 14px 13px;
  overflow: hidden;
  cursor: pointer;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 6px 18px -18px rgba(30, 58, 95, 0.3);
  transition:
    border-color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.source-card::before {
  position: absolute;
  inset: 0 0 auto;
  height: 3px;
  content: '';
  background: var(--accent, var(--indigo));
  opacity: 0.72;
  transition: opacity var(--dur) var(--ease);
}

.source-card.is-accent-active {
  --accent: #1e3a5f;
}

.source-card.is-accent-repealed {
  --accent: #8a97a6;
}

.source-card.is-accent-pending {
  --accent: #b45309;
}

.source-card.is-accent-notice {
  --accent: #c2410c;
}

.source-card:hover {
  border-color: var(--line-strong);
  box-shadow: var(--shadow-card);
  transform: translateY(-1px);
}

.source-card.is-target {
  background: #fdfcf9;
  border-color: rgba(30, 58, 95, 0.2);
  box-shadow:
    0 0 0 1px rgba(30, 58, 95, 0.04),
    var(--shadow-card);
}

.source-card.is-target::before {
  opacity: 1;
}

.source-card.is-pulsing {
  animation: source-pulse 1.2s var(--ease);
}

.source-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin-bottom: 7px;
}

.source-index {
  padding: 1px 5px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.1);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  line-height: 1.6;
}

.source-type {
  padding: 1px 6px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 5px;
  font-size: 12px;
}

.source-type.is-policy {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.source-type.is-notice {
  color: #b45309;
  background: #fdf2e6;
  border-color: rgba(180, 83, 9, 0.1);
}

.source-type.is-guide {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.source-type.is-calendar {
  color: #b45309;
  background: var(--amber-faint);
  border-color: rgba(180, 83, 9, 0.1);
}

.source-head .status-tag {
  margin-left: auto;
  font-size: 12px;
}

.source-card h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.58;
}

.source-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 10px;
  margin-top: 4px;
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.source-meta span + span::before {
  margin-right: 10px;
  content: '·';
}

.source-excerpt {
  display: -webkit-box;
  margin: 10px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 7;
}

.source-excerpt.is-expanded {
  display: block;
  overflow: visible;
  -webkit-line-clamp: unset;
}

.source-card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  margin-top: 10px;
}

.excerpt-toggle {
  padding: 2px 0;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-size: 12.5px;
  cursor: pointer;
  text-underline-offset: 3px;
}

.excerpt-toggle:hover {
  text-decoration: underline;
}

.source-link {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 5px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.source-link svg {
  width: 10px;
  height: 10px;
}

.source-link:hover {
  color: var(--indigo-deep);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.12);
}

.source-link.is-disabled {
  color: var(--ink-muted);
  background: var(--surface-muted);
  border-color: transparent;
  font-weight: 400;
}

@keyframes source-pulse {
  0% {
    background: #fffaf8;
    border-color: rgba(178, 58, 43, 0.68);
    box-shadow:
      0 0 0 0 rgba(178, 58, 43, 0.24),
      0 10px 26px -16px rgba(30, 58, 95, 0.25);
  }
  55% {
    background: #fffcfb;
    border-color: rgba(178, 58, 43, 0.34);
    box-shadow:
      0 0 0 7px rgba(178, 58, 43, 0),
      0 10px 26px -16px rgba(30, 58, 95, 0.2);
  }
  100% {
    background: #fdfcf9;
    border-color: rgba(30, 58, 95, 0.2);
    box-shadow:
      0 0 0 1px rgba(30, 58, 95, 0.04),
      var(--shadow-card);
  }
}
</style>
