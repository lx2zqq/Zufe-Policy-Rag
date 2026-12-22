<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { listAdminFeedbacks, updateAdminFeedback } from '@/api/admin'
import type { AdminFeedbackItem, AdminFeedbackUpdate } from '@/api/admin'
import type { AdminStatus } from '@/api/feedback'
import PaginationBar from '@/components/common/PaginationBar.vue'
import {
  ADMIN_STATUS_LABELS,
  ISSUE_TAG_LABELS,
  RATING_LABELS,
  errorMessage,
  formatDateTime,
} from '@/utils/display'

const emit = defineEmits<{
  changed: []
}>()

const statusOptions: Array<{ value: AdminStatus | ''; label: string }> = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: ADMIN_STATUS_LABELS.pending },
  { value: 'reviewed', label: ADMIN_STATUS_LABELS.reviewed },
  { value: 'resolved', label: ADMIN_STATUS_LABELS.resolved },
]

const result = ref({
  items: [] as AdminFeedbackItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const loadError = ref('')
const statusFilter = ref<AdminStatus | ''>('pending')
const busyId = ref<number | null>(null)
const notes = reactive<Record<number, string>>({})
const expandedAnswerIds = ref<number[]>([])

onMounted(() => {
  void loadFeedbacks()
})

async function loadFeedbacks(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    result.value = await listAdminFeedbacks({
      page: result.value.page,
      page_size: result.value.page_size,
      admin_status: statusFilter.value || undefined,
    })
    for (const item of result.value.items) {
      notes[item.id] = item.admin_note ?? ''
    }
  } catch (error) {
    loadError.value = errorMessage(error, '反馈列表加载失败')
  } finally {
    loading.value = false
  }
}

function applyStatusFilter(): void {
  result.value.page = 1
  void loadFeedbacks()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  void loadFeedbacks()
}

function statusTone(status: AdminStatus): string {
  if (status === 'resolved') {
    return 'is-active'
  }
  if (status === 'reviewed') {
    return 'is-notice'
  }
  return 'is-pending'
}

async function saveStatus(item: AdminFeedbackItem, status: AdminStatus): Promise<void> {
  const payload: AdminFeedbackUpdate = { admin_status: status }
  const note = (notes[item.id] ?? '').trim()
  if (note !== (item.admin_note ?? '')) {
    payload.admin_note = note || null
  }
  await submitUpdate(item, payload)
}

async function saveNote(item: AdminFeedbackItem): Promise<void> {
  const note = (notes[item.id] ?? '').trim()
  if (note === (item.admin_note ?? '')) {
    ElMessage.info('管理员备注没有变化')
    return
  }
  await submitUpdate(item, { admin_note: note || null })
}

async function submitUpdate(
  item: AdminFeedbackItem,
  payload: AdminFeedbackUpdate,
): Promise<void> {
  busyId.value = item.id
  try {
    const response = await updateAdminFeedback(item.id, payload)
    replaceFeedback(response.feedback)
    notes[response.feedback.id] = response.feedback.admin_note ?? ''
    if (
      statusFilter.value &&
      response.feedback.admin_status !== statusFilter.value
    ) {
      // 记录已被移出当前筛选：末页只剩这一条时回退一页，再重新拉列表同步总数。
      if (result.value.items.length === 1 && result.value.page > 1) {
        result.value.page -= 1
      }
      await loadFeedbacks()
    }
    ElMessage.success(response.message)
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '反馈处理失败'))
  } finally {
    busyId.value = null
  }
}

function replaceFeedback(feedback: AdminFeedbackItem): void {
  result.value.items = result.value.items.map((item) =>
    item.id === feedback.id ? feedback : item,
  )
}

function isLongAnswer(answer: string): boolean {
  return answer.length > 220 || answer.split('\n').length > 6
}

function isAnswerExpanded(id: number): boolean {
  return expandedAnswerIds.value.includes(id)
}

function toggleAnswer(id: number): void {
  expandedAnswerIds.value = isAnswerExpanded(id)
    ? expandedAnswerIds.value.filter((item) => item !== id)
    : [...expandedAnswerIds.value, id]
}

// 供管理概览「待处理反馈」直达时把筛选重置为待处理并回到第一页。
function focusPending(): void {
  const needsLoad = statusFilter.value !== 'pending' || result.value.page !== 1
  statusFilter.value = 'pending'
  result.value.page = 1
  if (needsLoad && !loading.value) {
    void loadFeedbacks()
  }
}

defineExpose({ focusPending })
</script>

<template>
  <section class="feedback-admin surface">
    <div class="panel-heading">
      <h2>学生反馈审核</h2>
      <span class="panel-kicker">共 {{ result.total }} 条</span>
    </div>

    <div class="list-toolbar">
      <el-select
        v-model="statusFilter"
        class="status-select"
        placeholder="全部状态"
        aria-label="反馈状态筛选"
        @change="applyStatusFilter"
      >
        <el-option
          v-for="option in statusOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-button size="small" @click="loadFeedbacks">刷新列表</el-button>
    </div>

    <div v-if="loading" class="list-loading">
      <span v-for="index in 4" :key="index" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="list-error">{{ loadError }}</p>

    <div v-else-if="!result.items.length" class="empty">
      <div>
        <div class="empty-mark" aria-hidden="true">馈</div>
        <strong>暂无反馈</strong>
      </div>
    </div>

    <div v-else class="feedback-list">
      <article v-for="item in result.items" :key="item.id" class="feedback-card">
        <header class="feedback-head">
          <span class="rating-badge" :class="`is-${item.rating}`">
            {{ RATING_LABELS[item.rating] ?? item.rating }}
          </span>
          <span v-if="item.issue_tag" class="issue-badge">
            {{ ISSUE_TAG_LABELS[item.issue_tag] ?? item.issue_tag }}
          </span>
          <span class="status-tag" :class="statusTone(item.admin_status)">
            {{ ADMIN_STATUS_LABELS[item.admin_status] ?? item.admin_status }}
          </span>
          <span class="feedback-time">
            {{ formatDateTime(item.created_at) }}
          </span>
        </header>

        <div class="question-block">
          <span class="block-label">学生提问</span>
          <p>{{ item.question ?? '问答记录已不可用' }}</p>
        </div>

        <div class="answer-block">
          <span class="block-label">AI 回答</span>
          <template v-if="item.answer">
            <p
              class="answer-text"
              :class="{ 'is-collapsed': isLongAnswer(item.answer) && !isAnswerExpanded(item.id) }"
            >
              {{ item.answer }}
            </p>
            <button
              v-if="isLongAnswer(item.answer)"
              type="button"
              class="answer-toggle"
              @click="toggleAnswer(item.id)"
            >
              {{ isAnswerExpanded(item.id) ? '收起回答' : '展开完整回答' }}
            </button>
          </template>
          <p v-else class="answer-empty">回答记录已不可用</p>
        </div>

        <div v-if="item.comment" class="comment-block">
          <span class="block-label">学生备注</span>
          <p>{{ item.comment }}</p>
        </div>

        <div class="note-row">
          <el-input
            v-model="notes[item.id]"
            size="small"
            maxlength="2000"
            placeholder="管理员备注：说明核验结果或处理动作"
          />
          <el-button
            size="small"
            :loading="busyId === item.id"
            :disabled="busyId !== null && busyId !== item.id"
            @click="saveNote(item)"
          >
            保存备注
          </el-button>
        </div>

        <footer class="feedback-actions">
          <span class="meta-line">
            提交人：{{ item.username || '匿名用户' }}
          </span>
          <div class="action-buttons">
            <el-button
              size="small"
              :loading="busyId === item.id"
              :disabled="busyId !== null && busyId !== item.id"
              @click="saveStatus(item, 'reviewed')"
            >
              标记已核验
            </el-button>
            <el-button
              size="small"
              type="primary"
              :loading="busyId === item.id"
              :disabled="busyId !== null && busyId !== item.id"
              @click="saveStatus(item, 'resolved')"
            >
              标记已解决
            </el-button>
          </div>
        </footer>
      </article>
    </div>

    <PaginationBar
      :page="result.page"
      :pages="result.pages"
      prev-label="上一页"
      next-label="下一页"
      @change="goToPage"
    />
  </section>
</template>

<style scoped>
.feedback-admin {
  overflow: hidden;
}

.panel-heading > h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.4;
}

.list-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 11px 16px;
  border-bottom: 1px solid var(--line);
}

.status-select {
  width: 130px;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 20px;
}

.list-error {
  padding: 20px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.feedback-list {
  display: flex;
  flex-direction: column;
}

.feedback-card {
  padding: 13px 16px;
  border-bottom: 1px solid var(--line);
}

.feedback-card:last-child {
  border-bottom: 0;
}

.feedback-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.rating-badge {
  padding: 1px 6px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  font-size: 12px;
  font-weight: 600;
}

.rating-badge.is-unhelpful {
  color: var(--cinnabar);
  border-color: rgba(184, 59, 42, 0.26);
}

.rating-badge.is-helpful {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.25);
}

.issue-badge {
  padding: 1px 6px;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.1);
  border-radius: var(--radius-sm);
  font-size: 12px;
}

.feedback-head .status-tag {
  font-size: 12px;
}

.feedback-time {
  margin-left: auto;
  color: var(--ink-faint);
  font-family: var(--font-serif);
  font-size: 12px;
}

.question-block,
.answer-block,
.comment-block {
  padding: 9px 11px;
  margin-top: 9px;
  background: rgba(15, 23, 42, 0.025);
  border-left: 2px solid var(--line-strong);
}

.answer-block {
  background: rgba(30, 58, 95, 0.03);
  border-left-color: rgba(30, 58, 95, 0.35);
}

.comment-block {
  background: rgba(184, 59, 42, 0.03);
  border-left-color: var(--cinnabar-soft);
}

.block-label {
  display: block;
  margin-bottom: 4px;
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.question-block p,
.answer-block p,
.comment-block p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 14px;
  line-height: 1.75;
}

.answer-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.answer-text.is-collapsed {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 6;
}

.answer-empty {
  color: var(--ink-muted);
}

.answer-toggle {
  padding: 2px 0 0;
  margin-top: 5px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.answer-toggle:hover {
  color: var(--indigo-deep);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.note-row {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-top: 9px;
}

.note-row :deep(.el-input) {
  flex: 1;
}

.feedback-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 9px;
  margin-top: 9px;
  border-top: 1px dashed var(--line);
}

.meta-line {
  color: var(--ink-faint);
  font-size: 12px;
}

.action-buttons {
  display: flex;
  gap: 5px;
}

@media (max-width: 620px) {
  .note-row {
    align-items: stretch;
    flex-direction: column;
  }

  .feedback-actions {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
