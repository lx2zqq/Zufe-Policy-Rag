<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { Citation } from '@/api/qa'
import ClauseContent from '@/components/policy/ClauseContent.vue'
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

const COLLAPSED_EXCERPT_MAX_HEIGHT = 176
const OVERFLOW_TOLERANCE_PX = 4

const listRef = ref<HTMLElement | null>(null)
const cardRefs = new Map<number, HTMLElement>()
const excerptRefs = new Map<number, HTMLElement>()
const pulseIndex = ref<number | null>(null)
const expandedIndices = ref<number[]>([])
const overflowingIndices = ref<number[]>([])
let pulseTimer: number | undefined
let pulseFrame: number | undefined
let measureFrame: number | undefined
let resizeObserver: ResizeObserver | null = null
let pulseSeq = 0
let disposed = false
let pointerDownInTable = false
let lastTableScrollAt = 0

function accentClass(citation: Citation): string {
  if (citation.source_type === '官网实时检索') {
    return 'is-accent-web'
  }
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

function setExcerptRef(
  index: number,
  element: Element | ComponentPublicInstance | null,
): void {
  if (element instanceof HTMLElement) {
    excerptRefs.set(index, element)
  } else {
    excerptRefs.delete(index)
  }
}

function clearMeasureFrame(): void {
  if (measureFrame !== undefined) {
    window.cancelAnimationFrame(measureFrame)
    measureFrame = undefined
  }
}

function measureExcerpts(): void {
  if (disposed) {
    return
  }
  const next: number[] = []
  for (const citation of props.citations) {
    const element = excerptRefs.get(citation.index)
    if (!element || element.clientWidth <= 0) {
      continue
    }
    if (element.scrollHeight > COLLAPSED_EXCERPT_MAX_HEIGHT + OVERFLOW_TOLERANCE_PX) {
      next.push(citation.index)
    }
  }
  overflowingIndices.value = next
}

function scheduleMeasure(): void {
  clearMeasureFrame()
  void nextTick(() => {
    if (disposed) {
      return
    }
    measureFrame = window.requestAnimationFrame(() => {
      measureFrame = undefined
      measureExcerpts()
    })
  })
}

function isInsideTableWrap(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest('.clause-table-wrap'))
}

function handleCardPointerDown(event: PointerEvent): void {
  pointerDownInTable = isInsideTableWrap(event.target)
}

function handleExcerptScroll(event: Event): void {
  if (isInsideTableWrap(event.target)) {
    lastTableScrollAt = Date.now()
  }
}

function handleCardClick(event: MouseEvent, index: number): void {
  const startedInTable = pointerDownInTable
  pointerDownInTable = false
  if (startedInTable || isInsideTableWrap(event.target)) {
    return
  }
  if (Date.now() - lastTableScrollAt < 250) {
    return
  }
  if (window.getSelection()?.toString().trim()) {
    return
  }
  emit('select', index)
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

function isExcerptOverflowing(index: number): boolean {
  return overflowingIndices.value.includes(index)
}

function isExcerptExpanded(index: number): boolean {
  return expandedIndices.value.includes(index)
}

function canToggleExcerpt(index: number): boolean {
  return isExcerptOverflowing(index) || isExcerptExpanded(index)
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
    scheduleMeasure()
  },
)

watch(
  () => props.citations.map((item) => `${item.index}:${item.excerpt.length}`).join('|'),
  () => {
    scheduleMeasure()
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

onMounted(() => {
  if (typeof ResizeObserver !== 'undefined' && listRef.value) {
    resizeObserver = new ResizeObserver(() => {
      scheduleMeasure()
    })
    resizeObserver.observe(listRef.value)
  }
  scheduleMeasure()
})

onBeforeUnmount(() => {
  disposed = true
  clearPulseFrame()
  clearPulseTimer()
  clearMeasureFrame()
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
})
</script>

<template>
  <div ref="listRef" class="source-list">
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
      @pointerdown="handleCardPointerDown"
      @click="handleCardClick($event, citation.index)"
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
        <!-- 校历/通知本无文号，只有正式政策缺失时才需要兜底提示。 -->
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

      <div
        :ref="(element) => setExcerptRef(citation.index, element)"
        class="source-excerpt"
        :class="{
          'is-collapsed': !isExcerptExpanded(citation.index),
          'is-overflowing': isExcerptOverflowing(citation.index),
          'is-expanded': isExcerptExpanded(citation.index),
        }"
        @scroll.capture="handleExcerptScroll"
      >
        <ClauseContent :content="citation.excerpt" compact />
      </div>

      <div class="source-card-actions">
        <button
          v-if="canToggleExcerpt(citation.index)"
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
          <span>{{ citation.source_type === '官网实时检索' ? '查看官网页面' : '查看原文' }}</span>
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
  --card-bg-rgb: 255, 255, 255;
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

.source-card.is-accent-web {
  --accent: #0f766e;
}

.source-card:hover {
  border-color: var(--line-strong);
  box-shadow: var(--shadow-card);
  transform: translateY(-1px);
}

.source-card.is-target {
  --card-bg-rgb: 253, 252, 249;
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

.source-type.is-web {
  color: #0f766e;
  background: #e6f4f1;
  border-color: rgba(15, 118, 110, 0.12);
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
  position: relative;
  min-width: 0;
  margin: 10px 0 0;
  color: var(--ink-soft);
}

.source-excerpt.is-collapsed {
  max-height: 176px;
  overflow: hidden;
}

.source-excerpt.is-expanded {
  max-height: none;
  overflow: visible;
}

.source-excerpt::after {
  position: absolute;
  inset: auto 0 0;
  height: 44px;
  pointer-events: none;
  content: '';
  background: linear-gradient(
    180deg,
    rgba(var(--card-bg-rgb), 0) 0%,
    rgba(var(--card-bg-rgb), 0.86) 62%,
    rgb(var(--card-bg-rgb)) 100%
  );
  opacity: 0;
  transition: opacity var(--dur) var(--ease);
}

.source-excerpt.is-collapsed.is-overflowing::after {
  opacity: 1;
}

.source-excerpt :deep(.clause-table-wrap) {
  cursor: default;
}

.source-excerpt :deep(.clause-table th),
.source-excerpt :deep(.clause-table td) {
  cursor: text;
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
    background: #f6f9fd;
    border-color: rgba(30, 58, 95, 0.62);
    box-shadow:
      0 0 0 0 rgba(30, 58, 95, 0.2),
      0 10px 26px -16px rgba(30, 58, 95, 0.28);
  }
  55% {
    background: #f8fbfe;
    border-color: rgba(30, 58, 95, 0.32);
    box-shadow:
      0 0 0 7px rgba(30, 58, 95, 0),
      0 10px 26px -16px rgba(30, 58, 95, 0.22);
  }
  100% {
    background: #fdfcf9;
    border-color: rgba(30, 58, 95, 0.2);
    box-shadow:
      0 0 0 1px rgba(30, 58, 95, 0.04),
      var(--shadow-card);
  }
}

@media (prefers-reduced-motion: reduce) {
  .source-card.is-pulsing {
    animation: none;
  }

  .source-card:hover {
    transform: none;
  }
}
</style>
