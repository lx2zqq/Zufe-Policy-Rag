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
    <div class="panel-heading">
      <h2>会话</h2>
      <span class="panel-kicker">{{ sessions.length }} 条</span>
    </div>

    <div class="session-body">
      <button class="new-session" type="button" @click="emit('create')">
        <span aria-hidden="true">＋</span>
        新建会话
      </button>

      <div v-if="loading" class="session-loading">
        <span v-for="index in 3" :key="index" class="skeleton-line"></span>
      </div>

      <p v-else-if="error" class="session-error">{{ error }}</p>

      <p v-else-if="!sessions.length" class="session-empty">
        暂无历史会话。<br />从一个具体问题开始，系统会自动保存记录。
      </p>

      <template v-else>
        <section v-for="group in groups" :key="group.label" class="session-group">
          <p class="history-label">{{ group.label }}</p>
          <button
            v-for="session in group.items"
            :key="session.id"
            type="button"
            class="history-item"
            :class="{ active: session.id === activeId }"
            @click="emit('select', session.id)"
          >
            <span class="item-row">
              <span class="item-title">{{ session.title }}</span>
              <span class="item-delete" title="删除会话" @click.stop="emit('remove', session)">
                ×
              </span>
            </span>
            <small>
              {{ formatRelativeTime(session.updated_at) }} · {{ session.record_count }} 轮
            </small>
          </button>
        </section>
      </template>
    </div>

    <div class="session-foot">
      <span>会话仅本人可见</span>
      <span class="session-foot-mark" aria-hidden="true">存</span>
    </div>
  </div>
</template>

<style scoped>
.session-sidebar {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}

.panel-heading {
  flex: 0 0 auto;
}

.session-body {
  flex: 1;
  padding: 12px 10px;
  overflow: auto;
}

.new-session {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 10px 11px;
  color: var(--ink-soft);
  text-align: left;
  background: transparent;
  border: 1px dashed var(--line-strong);
  border-radius: 2px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color 0.2s ease,
    border-color 0.2s ease,
    background-color 0.2s ease;
}

.new-session:hover {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.035);
  border-color: var(--cinnabar-soft);
}

.new-session span {
  color: var(--cinnabar);
  font-size: 15px;
  line-height: 1;
}

.session-loading {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px 4px;
}

.session-error {
  padding: 18px 5px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 10px;
  line-height: 1.8;
}

.session-empty {
  padding: 22px 6px;
  margin: 0;
  color: var(--ink-faint);
  font-size: 10px;
  line-height: 1.8;
}

.history-label {
  margin: 21px 4px 7px;
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

.session-group:first-of-type .history-label {
  margin-top: 18px;
}

.history-item {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: 8px 8px 8px 13px;
  color: var(--ink);
  text-align: left;
  background: transparent;
  border: 0;
  border-radius: 2px;
  cursor: pointer;
  transition: background-color 0.18s ease;
}

.history-item::before {
  position: absolute;
  top: 11px;
  bottom: 11px;
  left: 3px;
  width: 2px;
  content: '';
  background: transparent;
}

.history-item:hover {
  background: rgba(25, 36, 31, 0.035);
}

.history-item.active {
  background: rgba(255, 253, 248, 0.86);
}

.history-item.active::before {
  background: var(--cinnabar);
}

.item-row {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
}

.item-title {
  flex: 1;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-item.active .item-title {
  color: var(--ink);
  font-weight: 600;
}

.item-delete {
  flex: 0 0 auto;
  width: 18px;
  height: 18px;
  color: var(--ink-faint);
  border-radius: 50%;
  font-size: 14px;
  line-height: 16px;
  text-align: center;
  opacity: 0;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    opacity 0.18s ease;
}

.history-item:hover .item-delete,
.history-item.active .item-delete {
  opacity: 1;
}

.item-delete:hover {
  color: var(--surface-strong);
  background: var(--cinnabar);
}

.history-item small {
  color: var(--ink-faint);
  font-size: 9px;
}

.session-foot {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 11px 14px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 9px;
  letter-spacing: 0.05em;
}

.session-foot-mark {
  display: grid;
  width: 20px;
  height: 20px;
  color: var(--line-strong);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 9px;
  place-items: center;
}
</style>
