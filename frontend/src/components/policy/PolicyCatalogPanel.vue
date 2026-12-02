<script setup lang="ts">
import type { PolicyListItem } from '@/api/policies'
import PaginationBar from '@/components/common/PaginationBar.vue'
import {
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_LABELS,
  formatDate,
  statusToneClass,
} from '@/utils/display'

defineProps<{
  items: PolicyListItem[]
  loading: boolean
  error: string
  page: number
  pages: number
  selectedId: number | null
  oldId: number | null
  newId: number | null
}>()

const emit = defineEmits<{
  open: [docId: number]
  'set-old': [policy: PolicyListItem]
  'set-new': [policy: PolicyListItem]
  'page-change': [page: number]
}>()

function changePage(page: number): void {
  emit('page-change', page)
}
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

    <p v-else-if="error" class="list-error">{{ error }}</p>

    <div v-else-if="!items.length" class="empty">
      <div>
        <strong>没有匹配的政策</strong>
        <p>调整筛选条件后重试</p>
      </div>
    </div>

    <div v-else class="policy-list">
      <article
        v-for="policy in items"
        :key="policy.id"
        class="policy-row"
        :class="{ 'is-selected': selectedId === policy.id }"
      >
        <div class="policy-main">
          <div class="policy-eyebrow">
            <span class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</span>
            <span class="status-tag" :class="statusToneClass(policy.status)">
              {{ POLICY_STATUS_LABELS[policy.status] ?? policy.status }}
            </span>
          </div>
          <button type="button" class="policy-title" @click="emit('open', policy.id)">
            {{ policy.title }}
          </button>
          <p class="policy-meta">
            <span>{{ SOURCE_PORTAL_LABELS[policy.source_portal] ?? policy.source_portal }}</span>
            <span v-if="policy.category">{{ policy.category }}</span>
            <span>{{ formatDate(policy.issue_date) }}</span>
          </p>
        </div>
        <div class="policy-actions">
          <button
            type="button"
            :class="{ active: oldId === policy.id }"
            @click="emit('set-old', policy)"
          >
            设为旧版
          </button>
          <button
            type="button"
            :class="{ active: newId === policy.id }"
            @click="emit('set-new', policy)"
          >
            设为新版
          </button>
          <button type="button" @click="emit('open', policy.id)">阅读</button>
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

.list-error {
  padding: 24px 18px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.policy-list {
  flex: 1;
  min-height: 0;
  padding: 6px;
  overflow-y: auto;
}

.policy-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 13px 14px;
  border-radius: 14px;
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.policy-row:hover,
.policy-row:focus-within {
  background: #fbfaf6;
  box-shadow:
    inset 0 0 0 1px rgba(16, 24, 40, 0.04),
    0 6px 16px -16px rgba(30, 58, 95, 0.3);
}

.policy-row.is-selected {
  background: var(--indigo-faint);
  box-shadow:
    inset 0 0 0 1px rgba(30, 58, 95, 0.2),
    0 5px 14px -12px rgba(30, 58, 95, 0.35);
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
  padding: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.5;
  text-align: left;
  background: transparent;
  border: 0;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.policy-title:hover {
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

.policy-actions {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 3px;
  padding-top: 1px;
}

.policy-actions button {
  height: 26px;
  padding: 0 8px;
  color: var(--ink-faint);
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.policy-actions button:hover,
.policy-actions button.active {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

@media (max-width: 760px) {
  .policy-row {
    flex-direction: column;
    gap: 8px;
  }

  .policy-actions {
    flex-direction: row;
    flex-wrap: wrap;
    align-self: flex-start;
  }
}
</style>
