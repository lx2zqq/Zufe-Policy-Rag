<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onActivated, onMounted, ref, watch } from 'vue'

import {
  deleteEvaluation,
  getEvaluation,
  listEvaluations,
} from '@/api/assistance'
import type {
  EvaluationDetailResponse,
  EvaluationSummaryItem,
  OverallStatus,
} from '@/api/assistance'
import {
  createTask,
  deleteTask,
  listTasks,
  TASK_ITEM_TYPE_LABELS,
  TASK_STATUS_LABELS,
  updateTask,
  updateTaskItem,
} from '@/api/tasks'
import type { PersonalTask, PersonalTaskItem, TaskStatus } from '@/api/tasks'
import AssistanceDrawer from '@/components/assistance/AssistanceDrawer.vue'
import CitationEvidence from '@/components/assistance/CitationEvidence.vue'
import ConditionResultList from '@/components/assistance/ConditionResultList.vue'
import PillTabs from '@/components/common/PillTabs.vue'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage, formatDateTime } from '@/utils/display'

defineOptions({ name: 'TasksView' })

type ActiveSection = 'tasks' | 'evaluations'

const OVERALL_BADGE_LABELS: Record<OverallStatus, string> = {
  satisfied: '条件已满足',
  unsatisfied: '未满足',
  incomplete: '待补充',
  needs_review: '需核实',
}

const freshness = useFreshnessStore()
const seenTasksVersion = ref(freshness.tasksVersion)
const seenRulesVersion = ref(freshness.assistanceRulesVersion)

const activeSection = ref<ActiveSection>('tasks')

const tasks = ref<PersonalTask[]>([])
const tasksLoading = ref(true)
const tasksError = ref('')
const activeTaskId = ref<number | null>(null)
const updatingTaskStatus = ref(false)
const togglingItemId = ref<number | null>(null)

const evaluations = ref<EvaluationSummaryItem[]>([])
const evaluationsLoading = ref(true)
const evaluationsError = ref('')
const activeEvalId = ref<number | null>(null)
const evalDetail = ref<EvaluationDetailResponse | null>(null)
const evalDetailLoading = ref(false)
const evalDetailError = ref('')
const creatingTaskFromEval = ref(false)

const recheckDrawerVisible = ref(false)
const recheckRuleKey = ref<string | null>(null)
const recheckInitialInputs = ref<Record<string, unknown> | null>(null)

let evalDetailSeq = 0

const tabOptions = computed(() => [
  { value: 'tasks', label: '我的办理清单', count: tasks.value.length },
  { value: 'evaluations', label: '历史核对记录', count: evaluations.value.length },
])

const activeTask = computed(
  () => tasks.value.find((item) => item.id === activeTaskId.value) ?? null,
)

const taskStatusOptions = (Object.keys(TASK_STATUS_LABELS) as TaskStatus[]).map(
  (value) => ({ value, label: TASK_STATUS_LABELS[value] }),
)

const requiredPercent = computed(() => {
  const progress = activeTask.value?.progress
  if (!progress || !progress.required_total) {
    return progress && progress.total
      ? Math.round((progress.done / progress.total) * 100)
      : 0
  }
  return Math.round((progress.required_done / progress.required_total) * 100)
})

onMounted(() => {
  void loadAllData()
})

onActivated(() => {
  if (
    seenTasksVersion.value !== freshness.tasksVersion ||
    seenRulesVersion.value !== freshness.assistanceRulesVersion
  ) {
    seenTasksVersion.value = freshness.tasksVersion
    seenRulesVersion.value = freshness.assistanceRulesVersion
    void loadAllData(true)
  }
})

watch(activeEvalId, (id) => {
  if (id !== null) {
    void loadEvaluationDetail(id)
  } else {
    evalDetail.value = null
  }
})

async function loadAllData(silent = false): Promise<void> {
  await Promise.all([loadTasks(silent), loadEvaluations(silent)])
}

async function loadTasks(silent = false): Promise<void> {
  const prevId = activeTaskId.value
  if (!silent) {
    tasksLoading.value = true
    tasksError.value = ''
  }
  try {
    const items = await listTasks()
    tasks.value = items
    if (prevId && items.some((item) => item.id === prevId)) {
      activeTaskId.value = prevId
    } else {
      activeTaskId.value = items[0]?.id ?? null
    }
  } catch (error) {
    if (!silent) {
      tasksError.value = errorMessage(error, '个人办理清单加载失败')
    }
  } finally {
    tasksLoading.value = false
  }
}

async function loadEvaluations(silent = false): Promise<void> {
  const prevId = activeEvalId.value
  if (!silent) {
    evaluationsLoading.value = true
    evaluationsError.value = ''
  }
  try {
    const items = await listEvaluations()
    evaluations.value = items
    if (prevId && items.some((item) => item.id === prevId)) {
      activeEvalId.value = prevId
      void loadEvaluationDetail(prevId)
    } else {
      activeEvalId.value = items[0]?.id ?? null
    }
  } catch (error) {
    if (!silent) {
      evaluationsError.value = errorMessage(error, '历史核对记录加载失败')
    }
  } finally {
    evaluationsLoading.value = false
  }
}

async function loadEvaluationDetail(id: number): Promise<void> {
  const seq = ++evalDetailSeq
  evalDetailLoading.value = true
  evalDetailError.value = ''
  try {
    const data = await getEvaluation(id)
    if (seq !== evalDetailSeq) {
      return
    }
    evalDetail.value = data
  } catch (error) {
    if (seq !== evalDetailSeq) {
      return
    }
    evalDetailError.value = errorMessage(error, '核对报告详情加载失败')
  } finally {
    if (seq === evalDetailSeq) {
      evalDetailLoading.value = false
    }
  }
}

function changeSection(value: string): void {
  activeSection.value = value as ActiveSection
}

async function handleStatusChange(nextStatus: TaskStatus): Promise<void> {
  const task = activeTask.value
  if (!task || updatingTaskStatus.value) {
    return
  }
  updatingTaskStatus.value = true
  try {
    const updated = await updateTask(task.id, { status: nextStatus })
    replaceTaskInList(updated)
    ElMessage.success('事项状态已更新')
  } catch (error) {
    ElMessage.error(errorMessage(error, '更新事项状态失败'))
  } finally {
    updatingTaskStatus.value = false
  }
}

async function handleToggleItem(item: PersonalTaskItem): Promise<void> {
  const task = activeTask.value
  if (!task || togglingItemId.value === item.id) {
    return
  }
  const nextStatus = item.status === 'done' ? 'pending' : 'done'
  togglingItemId.value = item.id
  try {
    const updated = await updateTaskItem(task.id, item.id, nextStatus)
    replaceTaskInList(updated)
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存清单进度失败'))
  } finally {
    togglingItemId.value = null
  }
}

function replaceTaskInList(updated: PersonalTask): void {
  const idx = tasks.value.findIndex((t) => t.id === updated.id)
  if (idx >= 0) {
    tasks.value[idx] = updated
  } else {
    tasks.value.unshift(updated)
  }
}

async function handleDeleteTask(): Promise<void> {
  const task = activeTask.value
  if (!task) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除办理事项「${task.process_name}」？删除后不可恢复。`,
      '删除个人事项',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await deleteTask(task.id)
    tasks.value = tasks.value.filter((item) => item.id !== task.id)
    activeTaskId.value = tasks.value[0]?.id ?? null
    ElMessage.success('已删除个人办理事项')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除办理事项失败'))
  }
}

async function handleCreateTaskFromEval(): Promise<void> {
  if (!evalDetail.value || creatingTaskFromEval.value) {
    return
  }
  creatingTaskFromEval.value = true
  try {
    const task = await createTask({ source_evaluation_id: evalDetail.value.id })
    replaceTaskInList(task)
    activeTaskId.value = task.id
    activeSection.value = 'tasks'
    ElMessage.success('已定位到对应个人办理清单')
  } catch (error) {
    ElMessage.error(errorMessage(error, '生成个人办理事项失败'))
  } finally {
    creatingTaskFromEval.value = false
  }
}

async function handleDeleteEvaluation(): Promise<void> {
  const detail = evalDetail.value
  if (!detail) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除核对报告「${detail.title}」？`,
      '删除核对记录',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await deleteEvaluation(detail.id)
    evaluations.value = evaluations.value.filter((item) => item.id !== detail.id)
    activeEvalId.value = evaluations.value[0]?.id ?? null
    ElMessage.success('已删除核对报告')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除核对报告失败'))
  }
}

function openRecheck(detail: EvaluationDetailResponse): void {
  recheckRuleKey.value = detail.rule_key
  recheckInitialInputs.value = detail.input_json
  recheckDrawerVisible.value = true
}

function handleRecheckSaved(detail: EvaluationDetailResponse): void {
  void loadEvaluations(true).then(() => {
    activeEvalId.value = detail.id
  })
}

function handleRecheckTaskCreated(task: PersonalTask): void {
  replaceTaskInList(task)
  activeTaskId.value = task.id
  activeSection.value = 'tasks'
}
</script>

<template>
  <section class="page-shell tasks-page">
    <header class="tasks-topbar">
      <div class="topbar-copy">
        <h2>我的事项</h2>
        <span class="self-tag">学生自主管理</span>
      </div>
      <PillTabs
        :model-value="activeSection"
        :options="tabOptions"
        aria-label="个人事项分类"
        @change="changeSection"
      />
    </header>

    <template v-if="activeSection === 'tasks'">
      <div v-if="tasksLoading" class="loading-panel surface">
        <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
      </div>

      <p v-else-if="tasksError" class="error-panel surface">{{ tasksError }}</p>

      <div v-else-if="!tasks.length" class="empty-box surface">
        <strong>暂无个人办理事项</strong>
        <p>可在「问答」或「办事清单」点击「按我的情况核对」并一键生成办理清单。</p>
      </div>

      <div v-else class="split-layout">
        <aside class="list-pane surface">
          <div class="pane-head">
            <span>办理清单</span>
            <span>{{ tasks.length }}</span>
          </div>
          <div class="pane-body">
            <button
              v-for="task in tasks"
              :key="task.id"
              type="button"
              class="list-item"
              :class="{ active: task.id === activeTaskId }"
              @click="activeTaskId = task.id"
            >
              <div class="item-top">
                <strong>{{ task.process_name }}</strong>
                <span class="mini-status">{{ TASK_STATUS_LABELS[task.status] }}</span>
              </div>
              <div class="item-meta">
                <span>
                  必办 {{ task.progress.required_done }}/{{ task.progress.required_total }}
                </span>
                <span>{{ formatDateTime(task.updated_at) }}</span>
              </div>
            </button>
          </div>
        </aside>

        <section v-if="activeTask" class="detail-pane surface">
          <header class="detail-head">
            <div>
              <div class="detail-kicker-row">
                <span class="self-badge">{{ activeTask.management_mode }}</span>
                <span v-if="activeTask.snapshot.rule_title" class="source-note">
                  依据：{{ activeTask.snapshot.rule_title }}
                </span>
              </div>
              <h3>{{ activeTask.process_name }}</h3>
            </div>

            <div class="detail-actions">
              <el-select
                :model-value="activeTask.status"
                size="small"
                style="width: 126px"
                :disabled="updatingTaskStatus"
                @update:model-value="handleStatusChange"
              >
                <el-option
                  v-for="opt in taskStatusOptions"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
              <button type="button" class="danger-link" @click="handleDeleteTask">
                删除
              </button>
            </div>
          </header>

          <div class="detail-body">
            <div class="progress-box">
              <div class="progress-label">
                <span>必办完成进度</span>
                <strong>
                  {{ activeTask.progress.required_done }} / {{ activeTask.progress.required_total }}
                  （总计 {{ activeTask.progress.done }}/{{ activeTask.progress.total }}）
                </strong>
              </div>
              <div class="progress-track">
                <span class="progress-fill" :style="{ width: `${requiredPercent}%` }"></span>
              </div>
            </div>

            <p v-if="activeTask.snapshot.result_summary" class="task-summary">
              {{ activeTask.snapshot.result_summary }}
            </p>

            <ul class="checklist">
              <li
                v-for="item in activeTask.items"
                :key="item.id"
                class="check-row"
                :class="{ 'is-done': item.status === 'done' }"
              >
                <label class="check-label">
                  <input
                    type="checkbox"
                    :checked="item.status === 'done'"
                    :disabled="togglingItemId === item.id"
                    @change="handleToggleItem(item)"
                  />
                  <span class="check-type">{{ TASK_ITEM_TYPE_LABELS[item.item_type] }}</span>
                  <span class="check-text">
                    {{ item.label }}
                    <em v-if="item.required" class="req-mark">必办</em>
                  </span>
                </label>
                <CitationEvidence
                  v-if="item.source_keys.length && activeTask.snapshot.sources?.length"
                  :sources="activeTask.snapshot.sources"
                  :source-keys="item.source_keys"
                  compact
                />
              </li>
            </ul>

            <div
              v-if="activeTask.snapshot.advisory_notes?.length"
              class="snapshot-notes"
            >
              <h4>提示信息</h4>
              <article
                v-for="note in activeTask.snapshot.advisory_notes"
                :key="note.note_key"
                class="snapshot-note"
              >
                <strong>{{ note.title }}</strong>
                <p>{{ note.content }}</p>
              </article>
            </div>
          </div>
        </section>
      </div>
    </template>

    <template v-else>
      <div v-if="evaluationsLoading" class="loading-panel surface">
        <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
      </div>

      <p v-else-if="evaluationsError" class="error-panel surface">{{ evaluationsError }}</p>

      <div v-else-if="!evaluations.length" class="empty-box surface">
        <strong>暂无历史核对记录</strong>
        <p>完成辅助核对并点击「保存核对报告」后，记录与政策快照会保留在这里。</p>
      </div>

      <div v-else class="split-layout">
        <aside class="list-pane surface">
          <div class="pane-head">
            <span>核对报告</span>
            <span>{{ evaluations.length }}</span>
          </div>
          <div class="pane-body">
            <button
              v-for="ev in evaluations"
              :key="ev.id"
              type="button"
              class="list-item"
              :class="{ active: ev.id === activeEvalId }"
              @click="activeEvalId = ev.id"
            >
              <div class="item-top">
                <strong>{{ ev.title }}</strong>
                <span class="mini-status" :class="`is-${ev.overall_status}`">
                  {{ OVERALL_BADGE_LABELS[ev.overall_status] }}
                </span>
              </div>
              <div class="item-meta">
                <span>v{{ ev.revision }}</span>
                <span v-if="ev.source_changed" class="changed-tag">依据已变更</span>
                <span>{{ formatDateTime(ev.created_at) }}</span>
              </div>
            </button>
          </div>
        </aside>

        <section class="detail-pane surface">
          <div v-if="evalDetailLoading" class="loading-panel">
            <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
          </div>
          <p v-else-if="evalDetailError" class="error-panel">{{ evalDetailError }}</p>
          <template v-else-if="evalDetail">
            <header class="detail-head">
              <div>
                <div class="detail-kicker-row">
                  <span class="self-badge">历史核对快照 v{{ evalDetail.revision }}</span>
                  <span class="source-note">{{ formatDateTime(evalDetail.created_at) }}</span>
                </div>
                <h3>{{ evalDetail.title }}</h3>
              </div>

              <div class="detail-actions">
                <el-button
                  size="small"
                  type="primary"
                  :loading="creatingTaskFromEval"
                  @click="handleCreateTaskFromEval"
                >
                  生成/查看办理清单
                </el-button>
                <button type="button" class="danger-link" @click="handleDeleteEvaluation">
                  删除
                </button>
              </div>
            </header>

            <div class="detail-body">
              <div v-if="evalDetail.source_changed" class="drift-banner">
                <div class="drift-copy">
                  <strong>{{ evalDetail.source_change_notice || '依据已变更，请重新核对' }}</strong>
                  <p v-if="evalDetail.source_change_reasons.length">
                    {{ evalDetail.source_change_reasons.join('；') }}
                  </p>
                </div>
                <el-button
                  size="small"
                  type="warning"
                  @click="openRecheck(evalDetail)"
                >
                  重新核对
                </el-button>
              </div>

              <ConditionResultList
                :overall-status="evalDetail.overall_status"
                :result-summary="evalDetail.result_summary"
                :items="evalDetail.items"
                :sources="evalDetail.sources"
                :conflicts="evalDetail.conflicts"
                :advisory-notes="evalDetail.advisory_notes"
                :missing-fields="evalDetail.missing_fields"
                :disclaimer="evalDetail.disclaimer"
              />
            </div>
          </template>
        </section>
      </div>
    </template>

    <AssistanceDrawer
      v-model="recheckDrawerVisible"
      :rule-key="recheckRuleKey"
      :initial-inputs="recheckInitialInputs"
      @saved="handleRecheckSaved"
      @task-created="handleRecheckTaskCreated"
    />
  </section>
</template>

<style scoped>
.tasks-page {
  padding-top: 18px;
}

.tasks-topbar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.topbar-copy {
  display: flex;
  gap: 10px;
  align-items: center;
}

.topbar-copy h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
}

.self-tag,
.self-badge {
  padding: 2px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.loading-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px;
}

.error-panel {
  padding: 22px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13.5px;
}

.empty-box {
  padding: 36px 24px;
  text-align: center;
}

.empty-box strong {
  display: block;
  margin-bottom: 6px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 17px;
}

.empty-box p {
  margin: 0;
  color: var(--ink-faint);
  font-size: 13.5px;
}

.split-layout {
  display: grid;
  grid-template-columns: minmax(250px, 0.72fr) minmax(0, 1.28fr);
  gap: 14px;
  align-items: start;
}

.list-pane,
.detail-pane {
  overflow: hidden;
}

.pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 13px 16px;
  background: linear-gradient(180deg, #fff, #faf8f2);
  border-bottom: 1px solid var(--line);
  font-size: 13px;
}

.pane-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-weight: 600;
}

.pane-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.pane-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
}

.list-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: 11px 12px;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 11px;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.list-item:hover {
  background: var(--surface-hover);
}

.list-item.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
}

.item-top {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  justify-content: space-between;
}

.item-top strong {
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
}

.mini-status {
  flex: 0 0 auto;
  padding: 1px 8px;
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11.5px;
}

.mini-status.is-satisfied {
  color: var(--moss);
  background: var(--success-faint);
}

.mini-status.is-unsatisfied {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.mini-status.is-needs_review {
  color: var(--amber);
  background: var(--amber-faint);
}

.item-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.changed-tag {
  color: var(--cinnabar);
  font-family: var(--font-sans);
  font-weight: 600;
}

.detail-head {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 20px 22px 16px;
  border-bottom: 1px solid var(--line);
}

.detail-kicker-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.source-note {
  color: var(--ink-faint);
  font-size: 12px;
}

.detail-head h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 600;
}

.detail-actions {
  display: flex;
  gap: 10px;
  align-items: center;
}

.danger-link {
  padding: 4px 8px;
  color: var(--cinnabar);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 13px;
  cursor: pointer;
}

.danger-link:hover {
  background: var(--cinnabar-faint);
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 22px 24px;
}

.progress-box {
  padding: 12px 14px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.progress-label {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
}

.progress-label span {
  color: var(--ink-soft);
}

.progress-label strong {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.progress-track {
  height: 7px;
  overflow: hidden;
  background: rgba(16, 24, 40, 0.08);
  border-radius: 999px;
}

.progress-fill {
  display: block;
  height: 100%;
  background: var(--indigo);
  border-radius: 999px;
  transition: width var(--dur) var(--ease);
}

.task-summary {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13.5px;
  line-height: 1.65;
}

.checklist {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.check-row {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 11px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.check-row.is-done {
  background: var(--paper);
}

.check-label {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  cursor: pointer;
}

.check-label input {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  margin-top: 3px;
  accent-color: var(--indigo);
  cursor: pointer;
}

.check-type {
  flex: 0 0 auto;
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.check-text {
  color: var(--ink);
  font-size: 13.5px;
  line-height: 1.55;
}

.check-row.is-done .check-text {
  color: var(--ink-faint);
  text-decoration: line-through;
}

.req-mark {
  margin-left: 6px;
  color: var(--cinnabar);
  font-size: 11.5px;
  font-style: normal;
  font-weight: 600;
}

.snapshot-notes {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.snapshot-notes h4 {
  margin: 0;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.snapshot-note {
  padding: 10px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.snapshot-note strong {
  display: block;
  margin-bottom: 3px;
  color: var(--ink);
  font-size: 13px;
}

.snapshot-note p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.6;
}

.drift-banner {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.28);
  border-radius: 12px;
}

.drift-copy strong {
  display: block;
  color: var(--cinnabar);
  font-size: 13.5px;
}

.drift-copy p {
  margin: 4px 0 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.55;
}

@media (max-width: 860px) {
  .split-layout {
    grid-template-columns: 1fr;
  }

  .detail-head,
  .detail-body {
    padding-left: 16px;
    padding-right: 16px;
  }
}
</style>
