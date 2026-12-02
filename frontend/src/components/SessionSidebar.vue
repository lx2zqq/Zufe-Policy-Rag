<script setup lang="ts">
import { computed } from 'vue'

import type { QaSessionSummary } from '@/api/qa'
import { dateGroupLabel, formatRelativeTime } from '@/utils/display'

const props = defineProps<{
  sessions: QaSessionSummary[]
  activeId: number | null
  loading: boolean
  error: string
}>()

const emit = defineEmits<{
  create: []
  select: [sessionId: number]
  remove: [session: QaSessionSummary]
  close: []
}>()

interface SessionGroup {
  label: string
  items: QaSessionSummary[]
}

const groups = computed<SessionGroup[]>(() => {
  const buckets: Record<string, QaSessionSummary[]> = {}
  for (const session of props.sessions) {
    const label = dateGroupLabel(session.updated_at)
    ;(buckets[label] ??= []).push(session)
  }
  return ['今天', '昨天', '更早']
    .filter((label) => buckets[label]?.length)
    .map((label) => ({ label, items: buckets[label] }))
})
</script>

<template>
  <div class="session-sidebar">
    <div class="session-head">
      <strong>历史会话</strong>
      <div class="session-head-actions">
        <span>{{ sessions.length }}</span>
        <button type="button" aria-label="关闭" @click="emit('close')">
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <path d="m3 3 6 6M9 3 3 9" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.2" />
          </svg>
        </button>
      </div>
    </div>

    <div class="session-body">
      <button class="new-session" type="button" @click="emit('create')">
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path d="M8 3.5v9M3.5 8h9" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        新对话
      </button>

      <div v-if="loading" class="session-loading">
        <span v-for="index in 3" :key="index" class="skeleton-line"></span>
      </div>

      <p v-else-if="error" class="session-error">{{ error }}</p>

      <p v-else-if="!sessions.length" class="session-empty">暂无历史记录</p>

      <template v-else>
        <section v-for="group in groups" :key="group.label" class="session-group">
          <p class="session-label">{{ group.label }}</p>
          <div
            v-for="session in group.items"
            :key="session.id"
            class="session-item"
            :class="{ active: session.id === activeId }"
          >
            <button
              type="button"
              class="item-open"
              @click="emit('select', session.id)"
            >
              <span class="item-copy">
                <span class="item-title">{{ session.title }}</span>
                <small>
                  {{ formatRelativeTime(session.updated_at) }} · {{ session.record_count }} 轮
                </small>
              </span>
            </button>
            <button
              type="button"
              class="item-delete"
              title="删除会话"
              aria-label="删除会话"
              @click.stop="emit('remove', session)"
            >
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <path d="m3 3 6 6M9 3 3 9" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.2" />
              </svg>
            </button>
          </div>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.session-sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.session-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 18px 18px 10px;
}

.session-head strong {
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
}

.session-head-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}

.session-head-actions > span {
  color: var(--ink-muted);
  font-size: 12px;
}

.session-head-actions button {
  display: grid;
  width: 24px;
  height: 24px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  place-items: center;
}

.session-head-actions button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.session-head-actions svg {
  width: 10px;
  height: 10px;
}

.session-body {
  flex: 1;
  padding: 0 10px 18px;
  overflow: auto;
}

.new-session {
  display: flex;
  gap: 7px;
  align-items: center;
  width: 100%;
  padding: 10px 12px;
  color: var(--indigo);
  text-align: left;
  background: var(--indigo-faint);
  border: 0;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);
}

.new-session:hover {
  background: var(--indigo-soft);
}

.new-session svg {
  width: 13px;
  height: 13px;
}

.session-loading {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 26px 6px;
}

.session-error {
  padding: 18px 6px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
  line-height: 1.7;
}

.session-empty {
  padding: 26px 6px;
  margin: 0;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
}

.session-label {
  margin: 20px 8px 5px;
  color: var(--ink-muted);
  font-size: 12px;
  font-weight: 500;
}

.session-group:first-of-type .session-label {
  margin-top: 18px;
}

.session-item {
  display: flex;
  gap: 6px;
  align-items: center;
  width: 100%;
  padding: 8px 9px;
  border-radius: 9px;
  transition: background-color var(--dur-fast) var(--ease);
}

.session-item:hover {
  background: var(--surface-muted);
}

.session-item.active {
  background: var(--indigo-faint);
}

.item-open {
  display: flex;
  flex: 1;
  min-width: 0;
  padding: 0;
  text-align: left;
  background: transparent;
  border: 0;
  border-radius: 7px;
  cursor: pointer;
}

.item-open:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.35);
  outline-offset: 2px;
}

.item-copy {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.item-title {
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-item.active .item-title {
  color: var(--indigo);
  font-weight: 500;
}

.item-copy small {
  color: var(--ink-muted);
  font-size: 12px;
}

.item-delete {
  display: grid;
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 6px;
  opacity: 0;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    opacity var(--dur-fast) var(--ease);
}

.session-item:hover .item-delete,
.session-item.active .item-delete,
.session-item:focus-within .item-delete,
.item-delete:focus-visible {
  opacity: 1;
}

.item-delete:hover {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.item-delete svg {
  width: 10px;
  height: 10px;
}

@media (max-width: 760px) {
  .item-delete {
    opacity: 1;
  }
}
</style>
