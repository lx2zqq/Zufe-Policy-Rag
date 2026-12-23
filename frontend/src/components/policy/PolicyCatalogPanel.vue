<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import type { PolicyListItem } from '@/api/policies'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import {
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_LABELS,
  formatDate,
  formatPolicyCategory,
  statusToneClass,
} from '@/utils/display'

const props = withDefaults(
  defineProps<{
    items: PolicyListItem[]
    loading: boolean
    error: string
    page: number
    pages: number
    selectedId: number | null
    isAdmin?: boolean
  }>(),
  {
    isAdmin: false,
  },
)

const emit = defineEmits<{
  open: [docId: number]
  'page-change': [page: number]
}>()

const listRef = ref<HTMLElement | null>(null)
// 列表数据批次变化时刷新 v-for key，让筛选/翻页后的交错淡入动画重新触发。
const revealKey = ref(0)
let lastRevealIds = ''

watch(
  () => [props.loading, props.items] as const,
  ([loading, items]) => {
    if (loading || !items.length) {
      return
    }
    // 仅列表 ID 序列变化时重播入场动画，原地编辑刷新不销毁重建整列 DOM。
    const idSignature = items.map((item) => item.id).join(',')
    if (idSignature === lastRevealIds) {
      return
    }
    lastRevealIds = idSignature
    revealKey.value += 1
  },
  { immediate: true },
)

watch(
  () => [props.selectedId, props.items, props.loading] as const,
  async ([, , loading]) => {
    if (loading || props.selectedId === null) {
      return
    }
    await nextTick()
    scrollSelectedIntoView()
  },
  { flush: 'post', immediate: true },
)

function changePage(page: number): void {
  emit('page-change', page)
}

function scrollToTop(): void {
  if (listRef.value) {
    listRef.value.scrollTop = 0
  }
}

function scrollSelectedIntoView(): void {
  const container = listRef.value
  if (!container) {
    return
  }
  const activeRow = container.querySelector<HTMLElement>('.policy-row.active')
  if (!activeRow) {
    return
  }
  const containerRect = container.getBoundingClientRect()
  const rowRect = activeRow.getBoundingClientRect()
  if (rowRect.top < containerRect.top) {
    container.scrollTop += rowRect.top - containerRect.top - 6
  } else if (rowRect.bottom > containerRect.bottom) {
    container.scrollTop += rowRect.bottom - containerRect.bottom + 6
  }
}

defineExpose({ scrollToTop, scrollSelectedIntoView })
</script>

<template>
  <section class="policy-panel surface">
    <div class="panel-head">
      <span>政策</span>
      <span>{{ page }} / {{ pages || 1 }}</span>
    </div>

    <div v-if="loading" class="list-loading">
      <div v-for="index in 6" :key="index" class="loading-row">
        <span class="skeleton-line short"></span>
        <span class="skeleton-line"></span>
      </div>
    </div>

    <ErrorBanner v-else-if="error" class="list-error-banner" :message="error" />

    <div v-else-if="!items.length" class="empty">
      <div>
        <strong>没有匹配的政策</strong>
        <p>调整筛选条件后重试</p>
      </div>
    </div>

    <div v-else ref="listRef" class="policy-list">
      <article
        v-for="(policy, index) in items"
        :key="`${revealKey}-${policy.id}`"
        class="policy-row"
        :class="{ 'is-selected': selectedId === policy.id, active: selectedId === policy.id }"
        :style="{ '--stagger-delay': `${Math.min(index * 30, 180)}ms` }"
        role="button"
        tabindex="0"
        :aria-label="`阅读政策：${policy.title}`"
        @click="emit('open', policy.id)"
        @keydown.enter.prevent="emit('open', policy.id)"
        @keydown.space.prevent="emit('open', policy.id)"
      >
        <div class="policy-main">
          <div class="policy-eyebrow">
            <span class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</span>
            <span class="status-tag" :class="statusToneClass(policy.status)">
              {{ POLICY_STATUS_LABELS[policy.status] ?? policy.status }}
            </span>
          </div>
          <span class="policy-title">{{ policy.title }}</span>
          <p class="policy-meta">
            <span>{{ SOURCE_PORTAL_LABELS[policy.source_portal] ?? policy.source_portal }}</span>
            <span v-if="formatPolicyCategory(policy.category, isAdmin)">
              {{ formatPolicyCategory(policy.category, isAdmin) }}
            </span>
            <span>{{ formatDate(policy.issue_date) }}</span>
          </p>
        </div>
      </article>
    </div>

    <PaginationBar :page="page" :pages="pages" @change="changePage" />
  </section>
</template>

<style scoped>
.policy-panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.panel-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 13px 18px;
  color: var(--ink-faint);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
  font-size: 12px;
}

.panel-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.panel-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 22px 18px;
}

.loading-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.loading-row .short {
  width: 40%;
}

.list-error-banner {
  margin: 18px;
}

.policy-list {
  flex: 1;
  min-height: 0;
  padding: 6px;
  overflow-y: auto;
}

.policy-row {
  position: relative;
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 13px 14px;
  border-radius: 14px;
  cursor: pointer;
  animation: policy-row-in 260ms var(--ease) backwards;
  animation-delay: var(--stagger-delay, 0ms);
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.policy-row::before {
  position: absolute;
  top: 16px;
  bottom: 16px;
  left: 3px;
  width: 3px;
  content: '';
  background: var(--indigo);
  border-radius: 999px;
  opacity: 0;
  transform: scaleY(0.35);
  transition:
    opacity var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.policy-row:hover,
.policy-row:focus-visible {
  background: #fbfaf6;
  box-shadow:
    inset 0 0 0 1px rgba(16, 24, 40, 0.04),
    0 6px 16px -16px rgba(30, 58, 95, 0.3);
}

.policy-row:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.32);
  outline-offset: -2px;
}

.policy-row.is-selected {
  background: var(--indigo-faint);
  box-shadow:
    inset 0 0 0 1px rgba(30, 58, 95, 0.2),
    0 5px 14px -12px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.policy-row.is-selected::before {
  opacity: 1;
  transform: scaleY(1);
}

.policy-main {
  min-width: 0;
}

.policy-eyebrow {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
  margin-bottom: 5px;
}

.policy-number {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.policy-title {
  display: block;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.5;
  transition: color var(--dur-fast) var(--ease);
}

.policy-row:hover .policy-title {
  color: var(--indigo);
}

.policy-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 0;
  margin: 5px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.policy-meta span + span::before {
  margin: 0 8px;
  content: '·';
}

@keyframes policy-row-in {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 1100px) {
  .policy-panel {
    max-height: 52vh;
  }
}

@media (prefers-reduced-motion: reduce) {
  .policy-row {
    animation: none;
  }

  .policy-row.is-selected {
    transform: none;
  }
}
</style>
