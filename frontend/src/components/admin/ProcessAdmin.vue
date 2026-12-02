<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createProcess,
  deleteProcess,
  updateProcess,
} from '@/api/admin'
import type {
  ProcessChecklistCreatePayload,
  ProcessChecklistUpdatePayload,
} from '@/api/admin'
import { listProcesses } from '@/api/processes'
import type { ProcessChecklistItem } from '@/api/processes'
import {
  errorMessage,
  formatDateTime,
  isMissingField,
} from '@/utils/display'

const emit = defineEmits<{
  changed: []
}>()

const processes = ref<ProcessChecklistItem[]>([])
const loading = ref(false)
const loadError = ref('')
const deletingId = ref<number | null>(null)

const dialogVisible = ref(false)
const saving = ref(false)
const formError = ref('')
const editingId = ref<number | null>(null)

const form = reactive({
  process_name: '',
  category: '',
  stepsText: '',
  materials: '',
  location: '',
  deadline: '',
  basis_clauses: '',
  source_doc_ids_text: '',
  source_notice_ids_text: '',
})

const dialogTitle = computed(() =>
  editingId.value === null ? '新增办事流程' : '编辑办事流程',
)

const completeCount = computed(
  () => processes.value.filter((item) => isCompleteProcess(item)).length,
)

function isCompleteProcess(item: ProcessChecklistItem): boolean {
  const fieldsComplete = [
    item.steps.materials,
    item.steps.location,
    item.steps.deadline,
    item.steps.basis_clauses,
  ].every((value) => !isMissingField(value))
  return fieldsComplete && item.steps.steps.some((step) => !isMissingField(step))
}

onMounted(() => {
  void loadProcesses()
})

async function loadProcesses(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    processes.value = await listProcesses()
  } catch (error) {
    loadError.value = errorMessage(error, '办事清单加载失败')
  } finally {
    loading.value = false
  }
}

function resetForm(): void {
  form.process_name = ''
  form.category = ''
  form.stepsText = ''
  form.materials = ''
  form.location = ''
  form.deadline = ''
  form.basis_clauses = ''
  form.source_doc_ids_text = ''
  form.source_notice_ids_text = ''
  formError.value = ''
}

function openCreate(): void {
  editingId.value = null
  resetForm()
  dialogVisible.value = true
}

function openEdit(item: ProcessChecklistItem): void {
  editingId.value = item.id
  form.process_name = item.process_name
  form.category = item.category ?? ''
  form.stepsText = item.steps.steps
    .filter((step) => !isMissingField(step))
    .join('\n')
  form.materials = isMissingField(item.steps.materials) ? '' : item.steps.materials
  form.location = isMissingField(item.steps.location) ? '' : item.steps.location
  form.deadline = isMissingField(item.steps.deadline) ? '' : item.steps.deadline
  form.basis_clauses = isMissingField(item.steps.basis_clauses)
    ? ''
    : item.steps.basis_clauses
  form.source_doc_ids_text = item.source_doc_ids.join(', ')
  form.source_notice_ids_text = item.source_notice_ids.join(', ')
  formError.value = ''
  dialogVisible.value = true
}

function parseIds(value: string, label: string): number[] {
  const parts = value
    .split(/[,，、\s]+/)
    .map((part) => part.trim())
    .filter(Boolean)
  const ids: number[] = []
  for (const part of parts) {
    const id = Number(part)
    if (!/^\d+$/.test(part) || !Number.isSafeInteger(id) || id <= 0) {
      // 不再静默忽略非法 ID，避免用户以为关联已保存。
      throw new Error(`${label}「${part}」不是合法的正整数`)
    }
    ids.push(id)
  }
  return Array.from(new Set(ids))
}

function buildPayload(): ProcessChecklistCreatePayload {
  return {
    process_name: form.process_name.trim(),
    category: form.category.trim() || null,
    steps: form.stepsText
      .split('\n')
      .map((step) => step.trim())
      .filter(Boolean),
    materials: form.materials.trim() || null,
    location: form.location.trim() || null,
    deadline: form.deadline.trim() || null,
    basis_clauses: form.basis_clauses.trim() || null,
    source_doc_ids: parseIds(form.source_doc_ids_text, '关联政策 ID'),
    source_notice_ids: parseIds(form.source_notice_ids_text, '关联通知 ID'),
  }
}

function handleDialogVisibleChange(visible: boolean): void {
  if (!visible && saving.value) {
    return
  }
  dialogVisible.value = visible
}

async function saveProcess(): Promise<void> {
  if (!form.process_name.trim()) {
    formError.value = '流程名称不能为空'
    return
  }
  if (saving.value) {
    return
  }
  let payload: ProcessChecklistCreatePayload
  try {
    payload = buildPayload()
  } catch (error) {
    formError.value = errorMessage(error, '关联 ID 格式有误')
    return
  }
  saving.value = true
  formError.value = ''
  try {
    if (editingId.value === null) {
      await createProcess(payload)
      ElMessage.success('办事流程已新增')
    } else {
      await updateProcess(
        editingId.value,
        payload as ProcessChecklistUpdatePayload,
      )
      ElMessage.success('办事流程已更新')
    }
    dialogVisible.value = false
    await loadProcesses()
    emit('changed')
  } catch (error) {
    formError.value = errorMessage(error, '办事流程保存失败')
  } finally {
    saving.value = false
  }
}

async function removeProcess(item: ProcessChecklistItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除办事流程「${item.process_name}」后不可恢复。`,
      '删除流程',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingId.value = item.id
  try {
    await deleteProcess(item.id)
    ElMessage.success('办事流程已删除')
    await loadProcesses()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '办事流程删除失败'))
  } finally {
    deletingId.value = null
  }
}

function processState(item: ProcessChecklistItem): string {
  return isCompleteProcess(item) ? '已完善' : '待完善'
}

function stepCount(item: ProcessChecklistItem): number {
  return item.steps.steps.filter((step) => !isMissingField(step)).length
}
</script>

<template>
  <div class="process-admin">
    <section class="process-panel surface">
      <div class="panel-heading">
        <div>
          <h2>办事流程清单</h2>
          <p>维护公开办事事项、材料、地点、时限与依据来源。</p>
        </div>
        <div class="panel-actions">
          <span class="panel-kicker">
            {{ completeCount }} / {{ processes.length }} 已完善
          </span>
          <el-button type="primary" size="small" @click="openCreate">
            新增流程
          </el-button>
        </div>
      </div>

      <div v-if="loading" class="list-loading">
        <span v-for="index in 4" :key="index" class="skeleton-line"></span>
      </div>
      <p v-else-if="loadError" class="list-error">{{ loadError }}</p>
      <div v-else-if="!processes.length" class="empty">
        <div>
          <div class="empty-mark" aria-hidden="true">流</div>
          <strong>暂无办事流程</strong>
          <p>新增流程或先执行流程清单抽取脚本。</p>
        </div>
      </div>

      <div v-else class="process-list">
        <article
          v-for="item in processes"
          :key="item.id"
          class="process-row"
        >
          <div class="process-main">
            <div class="process-title-row">
              <span
                class="status-tag"
                :class="processState(item) === '已完善' ? 'is-active' : 'is-pending'"
              >
                {{ processState(item) }}
              </span>
              <strong>{{ item.process_name }}</strong>
              <span class="process-category">{{ item.category ?? '未分类' }}</span>
            </div>
            <p class="process-meta">
              {{ stepCount(item) }} 个步骤 · 材料：
              {{ item.steps.materials }} · 更新于
              {{ formatDateTime(item.updated_at) }}
            </p>
            <div
              v-if="item.source_docs.length || item.source_notices.length"
              class="source-chips"
            >
              <span
                v-for="doc in item.source_docs"
                :key="`doc-${doc.id}`"
                class="source-chip"
                :title="doc.title"
              >
                政策 · {{ doc.title }}
              </span>
              <span
                v-for="notice in item.source_notices"
                :key="`notice-${notice.id}`"
                class="source-chip is-notice"
                :title="notice.title"
              >
                通知 · {{ notice.title }}
              </span>
            </div>
          </div>
          <div class="process-actions">
            <el-button size="small" @click="openEdit(item)">编辑</el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="deletingId === item.id"
              :disabled="deletingId !== null && deletingId !== item.id"
              @click="removeProcess(item)"
            >
              删除
            </el-button>
          </div>
        </article>
      </div>
    </section>

    <el-dialog
      :model-value="dialogVisible"
      :title="dialogTitle"
      width="min(760px, 94vw)"
      class="admin-dialog"
      destroy-on-close
      :close-on-click-modal="!saving"
      :close-on-press-escape="!saving"
      :show-close="!saving"
      @update:model-value="handleDialogVisibleChange"
    >
      <div class="process-form">
        <label class="form-field">
          <span>流程名称</span>
          <el-input
            v-model="form.process_name"
            maxlength="200"
            placeholder="如 缓考申请"
          />
        </label>
        <label class="form-field">
          <span>分类</span>
          <el-input
            v-model="form.category"
            maxlength="100"
            placeholder="如 教学事务"
          />
        </label>
        <label class="form-field is-wide">
          <span>办理步骤（每行一步）</span>
          <el-input
            v-model="form.stepsText"
            type="textarea"
            :rows="6"
            resize="none"
            placeholder="第一行填写第一步，第二行填写第二步……"
          />
        </label>
        <label class="form-field">
          <span>申请材料</span>
          <el-input
            v-model="form.materials"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="未找到可留空"
          />
        </label>
        <label class="form-field">
          <span>办理地点</span>
          <el-input
            v-model="form.location"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="未找到可留空"
          />
        </label>
        <label class="form-field">
          <span>办理时限</span>
          <el-input
            v-model="form.deadline"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="未找到可留空"
          />
        </label>
        <label class="form-field">
          <span>依据条款</span>
          <el-input
            v-model="form.basis_clauses"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="未找到可留空"
          />
        </label>
        <label class="form-field">
          <span>关联政策 ID</span>
          <el-input
            v-model="form.source_doc_ids_text"
            placeholder="逗号分隔，如 12, 18"
          />
        </label>
        <label class="form-field">
          <span>关联通知 ID</span>
          <el-input
            v-model="form.source_notice_ids_text"
            placeholder="逗号分隔，如 3, 9"
          />
        </label>
      </div>

      <p v-if="formError" class="form-error">{{ formError }}</p>

      <template #footer>
        <div class="dialog-footer">
          <el-button :disabled="saving" @click="dialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveProcess">
            保存
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.process-admin {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.process-panel {
  overflow: hidden;
}

.panel-heading {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
}

.panel-heading h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.4;
}

.panel-heading p {
  margin: 5px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.6;
}

.panel-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 9px;
  align-items: center;
}

.panel-kicker {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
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

.process-list {
  display: flex;
  flex-direction: column;
}

.process-row {
  display: flex;
  gap: 14px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
  transition: background-color var(--dur-fast) var(--ease);
}

.process-row:last-child {
  border-bottom: 0;
}

.process-row:hover {
  background: #fbfaf6;
}

.process-main {
  min-width: 0;
}

.process-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
}

.process-title-row strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.5;
}

.process-category {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.process-title-row .status-tag {
  font-size: 12px;
}

.process-meta {
  margin: 5px 0 0;
  color: var(--ink-muted);
  font-size: 13px;
  line-height: 1.72;
}

.source-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 7px;
}

.source-chip {
  max-width: 280px;
  padding: 2px 7px;
  overflow: hidden;
  color: var(--indigo);
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 5px;
  font-size: 12px;
}

.source-chip.is-notice {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.08);
}

.process-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.process-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.form-field.is-wide {
  grid-column: 1 / -1;
}

.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-error {
  padding: 9px 11px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 13px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}

:deep(.admin-dialog) {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

:deep(.admin-dialog .el-dialog__title) {
  color: var(--ink);
  font-family: var(--font-display);
  font-size: 18px;
}

@media (max-width: 760px) {
  .process-row {
    flex-direction: column;
  }

  .process-form {
    grid-template-columns: 1fr;
  }
}
</style>
