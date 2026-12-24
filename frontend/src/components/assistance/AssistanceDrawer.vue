<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  getEvaluation,
  getScenarioSchema,
  isFieldVisible,
  listEvaluations,
  previewAssistance,
  saveEvaluation,
} from '@/api/assistance'
import type {
  AssistancePreviewResponse,
  EvaluationDetailResponse,
  InputFieldSpec,
  ScenarioSchemaResponse,
} from '@/api/assistance'
import { ApiRequestError } from '@/api/http'
import { createTask, TASK_ITEM_TYPE_LABELS } from '@/api/tasks'
import type { PersonalTask } from '@/api/tasks'
import ConditionResultList from '@/components/assistance/ConditionResultList.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import { useAssistanceStore } from '@/stores/assistance'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage } from '@/utils/display'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    ruleKey: string | null
    qaRecordId?: number | null
    initialInputs?: Record<string, unknown> | null
    updateTaskId?: number | null
  }>(),
  {
    qaRecordId: null,
    initialInputs: null,
    updateTaskId: null,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [evaluation: EvaluationDetailResponse]
  'task-created': [task: PersonalTask]
  'navigate-source': []
}>()

const router = useRouter()
const assistanceStore = useAssistanceStore()
const freshness = useFreshnessStore()

const schemaLoading = ref(false)
const schemaError = ref('')
const ruleNeedsReview = ref(false)
const schemaData = ref<ScenarioSchemaResponse | null>(null)
const formValues = reactive<Record<string, unknown>>({})
const expandedHelp = reactive<Record<string, boolean>>({})

const previewLoading = ref(false)
const previewError = ref('')
const previewResult = ref<AssistancePreviewResponse | null>(null)
const currentInputRevision = ref(0)
const previewedRevision = ref(-1)

const saving = ref(false)
const creatingTask = ref(false)
const savedEvaluation = ref<EvaluationDetailResponse | null>(null)

useBeforeUnloadGuard(() => saving.value || creatingTask.value)

let schemaSeq = 0
let previewSeq = 0
let savedCheckSeq = 0
let debounceTimer: number | undefined

const drawerVisible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const canSubmitPreview = computed(
  () =>
    Boolean(previewResult.value) &&
    !previewLoading.value &&
    !previewError.value &&
    !ruleNeedsReview.value &&
    previewedRevision.value === currentInputRevision.value,
)

const isPreviewComplete = computed(
  () => Boolean(previewResult.value) && !previewResult.value!.is_draft,
)

const canGenerateTask = computed(
  () => canSubmitPreview.value && isPreviewComplete.value,
)

const isPreviewSatisfied = computed(
  () => previewResult.value?.overall_status === 'satisfied',
)

const isPreviewUnsatisfied = computed(
  () => previewResult.value?.overall_status === 'unsatisfied',
)

const generateButtonLabel = computed(() => {
  if (isPreviewUnsatisfied.value) {
    return '生成核查清单'
  }
  if (isPreviewSatisfied.value) {
    return '生成办理清单'
  }
  return '生成个人办理事项'
})

const recommendedHeading = computed(() =>
  isPreviewUnsatisfied.value ? '可生成的核查清单' : '可生成的个人办理事项',
)

const saveButtonLabel = computed(() => {
  if (savedEvaluation.value) {
    return isPreviewComplete.value ? '已保存报告' : '已暂存进度'
  }
  return isPreviewComplete.value ? '保存核对报告' : '暂存进度'
})

const visibleFields = computed<InputFieldSpec[]>(() => {
  const fields = schemaData.value?.input_schema.fields ?? []
  return fields.filter((field) => isFieldVisible(field.visible_when, formValues))
})

const missingFieldSet = computed(
  () => new Set(previewResult.value?.missing_fields ?? []),
)

watch(
  () => [props.modelValue, props.ruleKey] as const,
  ([open, key]) => {
    if (open && key) {
      void loadSchema(key)
    } else if (!open) {
      clearDebounce()
      cancelSavedRestore()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearDebounce()
  cancelSavedRestore()
})

function clearDebounce(): void {
  if (debounceTimer !== undefined) {
    window.clearTimeout(debounceTimer)
    debounceTimer = undefined
  }
}

function cancelSavedRestore(): void {
  savedCheckSeq += 1
}

function stableSerialize(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(stableSerialize).join(',')}]`
  }
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    const entries = Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stableSerialize(record[key])}`)
    return `{${entries.join(',')}}`
  }
  return JSON.stringify(value) ?? 'null'
}

async function restoreSavedState(
  schemaToken: number,
  revision: number,
  preview: AssistancePreviewResponse,
  hasLocalInput: boolean,
): Promise<void> {
  const checkToken = ++savedCheckSeq
  try {
    const summaries = await listEvaluations()
    if (
      checkToken !== savedCheckSeq ||
      schemaToken !== schemaSeq ||
      currentInputRevision.value !== revision
    ) {
      return
    }
    // 与后端草稿口径保持一致：按 is_draft 区分暂存草稿与正式报告
    const latest = preview.is_draft
      ? summaries.find(
          (item) => item.rule_key === preview.rule_key && item.is_draft,
        )
      : summaries.find(
          (item) => item.rule_key === preview.rule_key && !item.is_draft,
        )
    if (!latest) {
      return
    }
    const detail = await getEvaluation(latest.id)
    if (
      checkToken !== savedCheckSeq ||
      schemaToken !== schemaSeq ||
      currentInputRevision.value !== revision ||
      previewedRevision.value !== revision ||
      detail.rule_key !== preview.rule_key ||
      detail.rule_id !== preview.rule_id ||
      detail.is_draft !== preview.is_draft
    ) {
      return
    }
    if (!hasLocalInput && preview.is_draft) {
      // 无本地输入但存在服务端草稿：回填草稿值并重新试算
      applyValuesToForm(detail.input_json)
      persistDraft()
      currentInputRevision.value += 1
      previewedRevision.value = -1
      previewResult.value = null
      await runPreviewNow()
      const restoredPreview = previewResult.value as AssistancePreviewResponse | null
      if (
        checkToken !== savedCheckSeq ||
        schemaToken !== schemaSeq ||
        currentInputRevision.value !== revision + 1 ||
        previewedRevision.value !== currentInputRevision.value ||
        !restoredPreview ||
        restoredPreview.is_draft !== detail.is_draft ||
        stableSerialize(restoredPreview.normalized_input) !==
          stableSerialize(detail.input_json)
      ) {
        return
      }
      savedEvaluation.value = detail
      return
    }
    if (
      detail.overall_status !== preview.overall_status ||
      stableSerialize(detail.input_json) !== stableSerialize(preview.normalized_input)
    ) {
      return
    }
    savedEvaluation.value = detail
  } catch {
    // 已有记录查询失败不影响继续填写与保存
  }
}

function resetToDefaults(schema: ScenarioSchemaResponse): void {
  for (const key of Object.keys(formValues)) {
    delete formValues[key]
  }
  for (const field of schema.input_schema.fields) {
    formValues[field.key] = null
  }
  for (const [key, val] of Object.entries(schema.user_defaults || {})) {
    if (key in formValues) {
      formValues[key] = val
    }
  }
}

function applyValuesToForm(values: Record<string, unknown>): void {
  for (const [key, val] of Object.entries(values)) {
    if (key in formValues && val !== undefined) {
      formValues[key] = val
    }
  }
  clearHiddenFieldValues()
}

function initFormValues(schema: ScenarioSchemaResponse): boolean {
  resetToDefaults(schema)
  if (props.initialInputs) {
    applyValuesToForm(props.initialInputs)
    return true
  }
  const draft = assistanceStore.getDraft(schema.rule_key)
  if (draft) {
    applyValuesToForm(draft)
    return true
  }
  return false
}

function persistDraft(): void {
  const ruleKey = schemaData.value?.rule_key
  if (!ruleKey) {
    return
  }
  assistanceStore.saveDraft(ruleKey, { ...formValues })
}

function toggleFieldHelp(key: string): void {
  expandedHelp[key] = !expandedHelp[key]
}

async function loadSchema(ruleKey: string): Promise<void> {
  const seq = ++schemaSeq
  clearDebounce()
  cancelSavedRestore()
  schemaLoading.value = true
  schemaError.value = ''
  ruleNeedsReview.value = false
  previewError.value = ''
  previewResult.value = null
  savedEvaluation.value = null
  for (const key of Object.keys(expandedHelp)) {
    delete expandedHelp[key]
  }

  try {
    const data = await getScenarioSchema(ruleKey)
    if (seq !== schemaSeq) {
      return
    }
    schemaData.value = data
    const hasLocalInput = initFormValues(data)
    currentInputRevision.value += 1
    previewedRevision.value = -1
    previewResult.value = null
    previewError.value = ''
    await runPreviewNow()
    if (
      seq === schemaSeq &&
      previewResult.value &&
      !previewError.value &&
      previewedRevision.value === currentInputRevision.value
    ) {
      void restoreSavedState(
        seq,
        currentInputRevision.value,
        previewResult.value,
        hasLocalInput,
      )
    }
  } catch (error) {
    if (seq !== schemaSeq) {
      return
    }
    if (error instanceof ApiRequestError && error.code === 'RULE_NEEDS_REVIEW') {
      ruleNeedsReview.value = true
      schemaError.value = error.message
    } else {
      schemaError.value = errorMessage(error, '核对表单加载失败')
    }
  } finally {
    if (seq === schemaSeq) {
      schemaLoading.value = false
    }
  }
}

function buildEffectiveInputs(): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  const fields = schemaData.value?.input_schema.fields ?? []
  const visibleKeys = new Set(visibleFields.value.map((field) => field.key))
  for (const field of fields) {
    if (!visibleKeys.has(field.key)) {
      payload[field.key] = null
      continue
    }
    const raw = formValues[field.key]
    if (raw === undefined || raw === null || raw === '') {
      payload[field.key] = null
      continue
    }
    if (field.type === 'integer') {
      const parsed = typeof raw === 'number' ? raw : Number(raw)
      payload[field.key] = Number.isInteger(parsed) ? parsed : raw
      continue
    }
    payload[field.key] = raw
  }
  return payload
}

function schedulePreview(): void {
  cancelSavedRestore()
  currentInputRevision.value += 1
  savedEvaluation.value = null
  previewResult.value = null
  previewedRevision.value = -1
  previewError.value = ''
  previewLoading.value = true
  clearDebounce()
  debounceTimer = window.setTimeout(() => {
    debounceTimer = undefined
    void runPreviewNow()
  }, 240)
}

async function runPreviewNow(): Promise<void> {
  const ruleKey = schemaData.value?.rule_key
  if (!ruleKey) {
    previewLoading.value = false
    return
  }
  const seq = ++previewSeq
  const targetRevision = currentInputRevision.value
  previewLoading.value = true
  previewError.value = ''
  try {
    const result = await previewAssistance(ruleKey, buildEffectiveInputs())
    if (seq !== previewSeq || targetRevision !== currentInputRevision.value) {
      return
    }
    previewResult.value = result
    previewedRevision.value = targetRevision
  } catch (error) {
    if (seq !== previewSeq || targetRevision !== currentInputRevision.value) {
      return
    }
    previewResult.value = null
    previewedRevision.value = -1
    if (error instanceof ApiRequestError && error.code === 'RULE_NEEDS_REVIEW') {
      ruleNeedsReview.value = true
    }
    previewError.value = errorMessage(error, '条件核对试算失败')
  } finally {
    if (seq === previewSeq && debounceTimer === undefined) {
      previewLoading.value = false
    }
  }
}

function clearHiddenFieldValues(): void {
  const fields = schemaData.value?.input_schema.fields ?? []
  let changed = true
  while (changed) {
    changed = false
    for (const field of fields) {
      if (!isFieldVisible(field.visible_when, formValues) && formValues[field.key] !== null) {
        formValues[field.key] = null
        changed = true
      }
    }
  }
}

function setBooleanField(key: string, value: boolean | null): void {
  formValues[key] = value
  clearHiddenFieldValues()
  persistDraft()
  schedulePreview()
}

function handleSelectChange(key: string, value: unknown): void {
  formValues[key] = value === undefined || value === '' ? null : value
  clearHiddenFieldValues()
  persistDraft()
  schedulePreview()
}

function handleNumberInput(field: InputFieldSpec, raw: string): void {
  const trimmed = raw.trim()
  if (!trimmed) {
    formValues[field.key] = null
    clearHiddenFieldValues()
    persistDraft()
    schedulePreview()
    return
  }
  if (field.type === 'integer') {
    const num = Number(trimmed)
    formValues[field.key] = Number.isInteger(num) ? num : trimmed
  } else {
    formValues[field.key] = trimmed
  }
  clearHiddenFieldValues()
  persistDraft()
  schedulePreview()
}

function handleTextInput(key: string, raw: string): void {
  formValues[key] = raw.trim() ? raw : null
  clearHiddenFieldValues()
  persistDraft()
  schedulePreview()
}

function handleResetForm(): void {
  const schema = schemaData.value
  if (!schema) {
    return
  }
  assistanceStore.clearDraft(schema.rule_key)
  resetToDefaults(schema)
  for (const key of Object.keys(expandedHelp)) {
    delete expandedHelp[key]
  }
  cancelSavedRestore()
  savedEvaluation.value = null
  previewResult.value = null
  previewedRevision.value = -1
  previewError.value = ''
  currentInputRevision.value += 1
  clearDebounce()
  void runPreviewNow()
}

function handleNavigateSource(): void {
  persistDraft()
  emit('navigate-source')
  drawerVisible.value = false
}

async function handleSaveReport(
  options: { silent?: boolean } = {},
): Promise<EvaluationDetailResponse | null> {
  if (savedEvaluation.value) {
    return savedEvaluation.value
  }
  if (!schemaData.value || saving.value || !canSubmitPreview.value) {
    return savedEvaluation.value
  }
  cancelSavedRestore()
  saving.value = true
  try {
    const detail = await saveEvaluation({
      rule_key: schemaData.value.rule_key,
      inputs: buildEffectiveInputs(),
      qa_record_id: props.qaRecordId,
      task_id: props.updateTaskId,
    })
    savedEvaluation.value = detail
    freshness.bumpTasks()
    emit('saved', detail)
    if (!options.silent) {
      ElMessage.success(detail.is_draft ? '已暂存核对进度' : '已保存核对报告快照')
    }
    return detail
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存核对报告失败'))
    return null
  } finally {
    saving.value = false
  }
}

async function handleGenerateTask(): Promise<void> {
  if (!schemaData.value || creatingTask.value || !canGenerateTask.value) {
    return
  }
  creatingTask.value = true
  try {
    const evaluation =
      savedEvaluation.value ?? (await handleSaveReport({ silent: true }))
    if (!evaluation) {
      return
    }
    const task = await createTask({
      source_evaluation_id: evaluation.id,
      ...(props.updateTaskId ? { task_id: props.updateTaskId } : {}),
    })
    freshness.bumpTasks()
    emit('task-created', task)
    drawerVisible.value = false
    const taskKind =
      previewResult.value?.overall_status === 'unsatisfied'
        ? '核查清单'
        : '个人办理事项'
    ElMessage.success(`已生成${taskKind}并定位到我的事项`)
    void router.push({ path: '/tasks', query: { task: String(task.id) } })
  } catch (error) {
    ElMessage.error(errorMessage(error, '生成个人办理事项失败'))
  } finally {
    creatingTask.value = false
  }
}

function goTasks(): void {
  drawerVisible.value = false
  void router.push('/tasks')
}
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    size="min(740px, 100vw)"
    class="assistance-drawer"
    :close-on-click-modal="true"
  >
    <template #header>
      <div class="drawer-head">
        <span class="drawer-kicker">按我的情况核对</span>
        <h3>{{ schemaData?.title ?? '政策条件辅助核对' }}</h3>
      </div>
    </template>

    <div v-if="schemaLoading" class="drawer-loading">
      <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
    </div>

    <div v-else-if="schemaError" class="drawer-error-box" :class="{ 'is-review': ruleNeedsReview }">
      <div class="drawer-error-title">
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="10" cy="10" r="7.5" fill="none" stroke="currentColor" stroke-width="1.5" />
          <path d="M10 6.2v4.6M10 13.4v.4" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.6" />
        </svg>
        <strong>{{ ruleNeedsReview ? '规则依据变更，暂停新核对' : '无法载入核对规则' }}</strong>
      </div>
      <p>{{ schemaError }}</p>
      <el-button
        v-if="!ruleNeedsReview && ruleKey"
        size="small"
        @click="loadSchema(ruleKey)"
      >
        重试
      </el-button>
    </div>

    <div v-else-if="schemaData" class="drawer-body">
      <section class="form-section">
        <div class="section-head">
          <h4>个人条件填写</h4>
          <button
            type="button"
            class="reset-link-btn"
            @click="handleResetForm"
          >
            重置
          </button>
        </div>

        <ErrorBanner
          v-if="previewError"
          class="form-error-banner"
          :message="previewError"
        />

        <div class="field-grid">
          <div
            v-for="field in visibleFields"
            :key="field.key"
            class="field-card"
            :class="{ 'is-missing-focus': missingFieldSet.has(field.key) }"
          >
            <div class="field-label-row">
              <div class="field-label-main">
                <label :for="`assist-${field.key}`">
                  {{ field.label }}
                  <em v-if="field.required">*</em>
                </label>
                <button
                  v-if="field.help_text"
                  type="button"
                  class="help-toggle-btn"
                  :class="{ 'is-active': Boolean(expandedHelp[field.key]) }"
                  :title="field.help_text"
                  :aria-label="`查看「${field.label}」填报说明`"
                  :aria-expanded="Boolean(expandedHelp[field.key])"
                  @click="toggleFieldHelp(field.key)"
                >
                  ?
                </button>
              </div>
              <span v-if="formValues[field.key] === null" class="unfilled-tag">未填写</span>
            </div>

            <div v-if="field.type === 'boolean'" class="bool-group" role="group">
              <button
                type="button"
                class="bool-btn"
                :class="{ active: formValues[field.key] === null }"
                @click="setBooleanField(field.key, null)"
              >
                未填写
              </button>
              <button
                type="button"
                class="bool-btn"
                :class="{ active: formValues[field.key] === true }"
                @click="setBooleanField(field.key, true)"
              >
                是
              </button>
              <button
                type="button"
                class="bool-btn"
                :class="{ active: formValues[field.key] === false }"
                @click="setBooleanField(field.key, false)"
              >
                否
              </button>
            </div>

            <el-select
              v-else-if="field.type === 'select'"
              :id="`assist-${field.key}`"
              :model-value="(formValues[field.key] as string | number | boolean | undefined) ?? undefined"
              clearable
              placeholder="未填写（请选择）"
              popper-class="assistance-select-popper"
              fit-input-width
              style="width: 100%"
              @update:model-value="handleSelectChange(field.key, $event)"
            >
              <el-option
                v-for="opt in field.options"
                :key="String(opt.value)"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>

            <el-input
              v-else-if="field.type === 'number' || field.type === 'integer'"
              :id="`assist-${field.key}`"
              type="number"
              :step="field.step ?? (field.type === 'integer' ? 1 : 'any')"
              :min="field.min_value ?? undefined"
              :max="field.max_value ?? undefined"
              :model-value="formValues[field.key] === null || formValues[field.key] === undefined ? '' : String(formValues[field.key])"
              placeholder="未填写"
              @update:model-value="handleNumberInput(field, $event)"
            />

            <el-date-picker
              v-else-if="field.type === 'date'"
              :id="`assist-${field.key}`"
              type="date"
              value-format="YYYY-MM-DD"
              clearable
              :model-value="typeof formValues[field.key] === 'string' ? (formValues[field.key] as string) : ''"
              placeholder="未填写（请选择日期）"
              style="width: 100%"
              @update:model-value="handleSelectChange(field.key, $event)"
            />

            <el-input
              v-else
              :id="`assist-${field.key}`"
              clearable
              :model-value="formValues[field.key] === null || formValues[field.key] === undefined ? '' : String(formValues[field.key])"
              placeholder="未填写"
              @update:model-value="handleTextInput(field.key, $event)"
            />

            <p v-if="field.help_text && expandedHelp[field.key]" class="field-help">
              {{ field.help_text }}
            </p>
          </div>
        </div>
      </section>

      <section class="preview-section">
        <div class="section-head">
          <h4>逐项核对结果</h4>
          <span v-if="previewLoading" class="preview-sync">核对中…</span>
        </div>

        <div v-if="previewLoading && !previewResult" class="preview-pending">
          <i aria-hidden="true"></i>
          <span>核对中…</span>
        </div>

        <ErrorBanner v-else-if="previewError" :message="previewError" compact />

        <ConditionResultList
          v-if="previewResult && !previewError"
          :overall-status="previewResult.overall_status"
          :result-summary="previewResult.result_summary"
          :items="previewResult.items"
          :sources="previewResult.sources"
          :conflicts="previewResult.conflicts"
          :advisory-notes="previewResult.advisory_notes"
          :missing-fields="previewResult.missing_fields"
          :disclaimer="previewResult.disclaimer"
          @navigate-source="handleNavigateSource"
        />

        <div
          v-if="previewResult && !previewError && previewResult.recommended_items.length"
          class="recommended-box"
        >
          <h5>{{ recommendedHeading }}（共 {{ previewResult.recommended_items.length }} 项）</h5>
          <ul>
            <li v-for="item in previewResult.recommended_items" :key="item.item_key">
              <span class="item-type-tag">{{ TASK_ITEM_TYPE_LABELS[item.item_type] }}</span>
              <span>{{ item.label }}</span>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <template v-if="schemaData && !schemaError" #footer>
      <div class="drawer-foot">
        <span
          v-if="
            previewResult &&
            !previewLoading &&
            !previewError &&
            isPreviewUnsatisfied &&
            isPreviewComplete
          "
          class="foot-hint is-unsatisfied"
        >
          当前存在未满足条件，生成清单将作为核查与后续确认清单
        </span>
        <span
          v-else-if="previewResult && !previewLoading && !previewError && !isPreviewComplete"
          class="foot-hint"
        >
          补全必填条件后可生成办理事项
        </span>

        <div class="foot-primary-actions">
          <el-button
            v-if="savedEvaluation"
            plain
            @click="goTasks"
          >
            前往我的事项
          </el-button>
          <el-button
            :loading="saving"
            :disabled="!canSubmitPreview || Boolean(savedEvaluation)"
            @click="handleSaveReport()"
          >
            {{ saveButtonLabel }}
          </el-button>
          <el-tooltip
            :content="
              isPreviewUnsatisfied
                ? '补全必填条件后可生成核查清单'
                : '补全必填条件后可生成办理事项'
            "
            placement="top"
            :disabled="!previewResult || isPreviewComplete || previewLoading"
          >
            <span class="foot-btn-wrap">
              <el-button
                type="primary"
                :loading="creatingTask"
                :disabled="!canGenerateTask"
                @click="handleGenerateTask"
              >
                {{ generateButtonLabel }}
              </el-button>
            </span>
          </el-tooltip>
        </div>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.drawer-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.drawer-kicker {
  color: var(--indigo);
  font-size: 12px;
  font-weight: 600;
}

.drawer-head h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 18px;
  font-weight: 600;
}

.drawer-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 0;
}

.drawer-error-box {
  padding: 16px;
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.22);
  border-radius: 12px;
}

.drawer-error-box.is-review {
  background: var(--amber-faint);
  border-color: rgba(180, 83, 9, 0.24);
}

.drawer-error-title {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.drawer-error-title svg {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  color: var(--cinnabar);
}

.drawer-error-box.is-review .drawer-error-title svg {
  color: var(--amber);
}

.drawer-error-box strong {
  display: block;
  color: var(--ink);
  font-size: 14px;
}

.drawer-error-box p {
  margin: 0 0 10px;
  color: var(--ink-soft);
  font-size: 13px;
}

.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.section-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.section-head h4 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
}

.preview-sync {
  color: var(--ink-faint);
  font-size: 12px;
}

.reset-link-btn {
  padding: 2px 6px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 12.5px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reset-link-btn:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.field-grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.field-card {
  padding: 11px 13px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.field-card.is-missing-focus {
  border-color: rgba(30, 58, 95, 0.26);
}

.field-label-row {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.field-label-main {
  display: flex;
  flex: 1;
  gap: 6px;
  align-items: center;
  min-width: 0;
}

.field-label-row label {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 500;
}

.help-toggle-btn {
  display: inline-grid;
  flex: 0 0 auto;
  width: 17px;
  height: 17px;
  padding: 0;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.help-toggle-btn:hover,
.help-toggle-btn.is-active {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.25);
}

.field-label-row em {
  margin-left: 3px;
  color: var(--cinnabar);
  font-style: normal;
}

.unfilled-tag {
  flex: 0 0 auto;
  padding: 1px 7px;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
}

.bool-group {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}

.bool-btn {
  padding: 6px 10px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.bool-btn:hover {
  border-color: var(--indigo);
}

.bool-btn.active {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  font-weight: 600;
}

.field-help {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.55;
}

.form-error-banner {
  margin-bottom: 12px;
}

.preview-pending {
  display: inline-flex;
  gap: 8px;
  align-items: center;
  padding: 12px 14px;
  color: var(--ink-faint);
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 13px;
}

.preview-pending i {
  width: 7px;
  height: 7px;
  background: var(--indigo);
  border-radius: 50%;
  animation: preview-pulse 1.4s var(--ease) infinite;
}

@keyframes preview-pulse {
  0%,
  100% {
    opacity: 0.4;
  }
  50% {
    opacity: 1;
  }
}

.recommended-box {
  padding: 12px 14px;
  margin-top: 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.recommended-box h5 {
  margin: 0 0 8px;
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 600;
}

.recommended-box ul {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.recommended-box li {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.55;
}

.item-type-tag {
  flex: 0 0 auto;
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.drawer-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.foot-hint {
  color: var(--ink-faint);
  font-size: 12.5px;
}

.foot-hint.is-unsatisfied {
  color: var(--amber);
}

.foot-btn-wrap {
  display: inline-flex;
}

.foot-primary-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
  margin-left: auto;
}

@media (max-width: 640px) {
  .drawer-foot {
    flex-direction: column;
    align-items: stretch;
  }

  .foot-primary-actions {
    justify-content: stretch;
    margin-left: 0;
  }

  .foot-primary-actions :deep(.el-button),
  .foot-btn-wrap {
    flex: 1;
    margin-left: 0;
  }

  .foot-btn-wrap :deep(.el-button) {
    width: 100%;
  }
}
</style>

<style>
.assistance-select-popper {
  max-width: calc(100vw - 32px);
}

.assistance-select-popper .el-select-dropdown__item {
  height: auto;
  padding-top: 8px;
  padding-bottom: 8px;
  line-height: 1.45;
  white-space: normal;
  word-break: break-word;
}
</style>
