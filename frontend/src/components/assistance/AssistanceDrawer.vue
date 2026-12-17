<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  getScenarioSchema,
  isFieldVisible,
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
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage } from '@/utils/display'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    ruleKey: string | null
    qaRecordId?: number | null
    initialInputs?: Record<string, unknown> | null
  }>(),
  {
    qaRecordId: null,
    initialInputs: null,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [evaluation: EvaluationDetailResponse]
  'task-created': [task: PersonalTask]
}>()

const router = useRouter()
const freshness = useFreshnessStore()

const schemaLoading = ref(false)
const schemaError = ref('')
const ruleNeedsReview = ref(false)
const schemaData = ref<ScenarioSchemaResponse | null>(null)
const formValues = reactive<Record<string, unknown>>({})

const previewLoading = ref(false)
const previewError = ref('')
const previewResult = ref<AssistancePreviewResponse | null>(null)

const saving = ref(false)
const creatingTask = ref(false)
const savedEvaluation = ref<EvaluationDetailResponse | null>(null)

let schemaSeq = 0
let previewSeq = 0
let debounceTimer: number | undefined

const drawerVisible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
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
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearDebounce()
})

function clearDebounce(): void {
  if (debounceTimer !== undefined) {
    window.clearTimeout(debounceTimer)
    debounceTimer = undefined
  }
}

function resetFormValues(schema: ScenarioSchemaResponse): void {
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
  if (props.initialInputs) {
    for (const [key, val] of Object.entries(props.initialInputs)) {
      if (key in formValues && val !== undefined) {
        formValues[key] = val
      }
    }
  }
}

async function loadSchema(ruleKey: string): Promise<void> {
  const seq = ++schemaSeq
  clearDebounce()
  schemaLoading.value = true
  schemaError.value = ''
  ruleNeedsReview.value = false
  previewError.value = ''
  previewResult.value = null
  savedEvaluation.value = null

  try {
    const data = await getScenarioSchema(ruleKey)
    if (seq !== schemaSeq) {
      return
    }
    schemaData.value = data
    resetFormValues(data)
    await runPreviewNow()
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
    if (raw === undefined || raw === '') {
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
  savedEvaluation.value = null
  clearDebounce()
  debounceTimer = window.setTimeout(() => {
    debounceTimer = undefined
    void runPreviewNow()
  }, 240)
}

async function runPreviewNow(): Promise<void> {
  const ruleKey = schemaData.value?.rule_key
  if (!ruleKey) {
    return
  }
  const seq = ++previewSeq
  previewLoading.value = true
  previewError.value = ''
  try {
    const result = await previewAssistance(ruleKey, buildEffectiveInputs())
    if (seq !== previewSeq) {
      return
    }
    previewResult.value = result
  } catch (error) {
    if (seq !== previewSeq) {
      return
    }
    if (error instanceof ApiRequestError && error.code === 'RULE_NEEDS_REVIEW') {
      ruleNeedsReview.value = true
    }
    previewError.value = errorMessage(error, '条件核对试算失败')
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

function setBooleanField(key: string, value: boolean | null): void {
  formValues[key] = value
  schedulePreview()
}

function handleSelectChange(key: string, value: unknown): void {
  formValues[key] = value === undefined || value === '' ? null : value
  schedulePreview()
}

function handleNumberInput(field: InputFieldSpec, raw: string): void {
  const trimmed = raw.trim()
  if (!trimmed) {
    formValues[field.key] = null
    schedulePreview()
    return
  }
  if (field.type === 'integer') {
    const num = Number(trimmed)
    formValues[field.key] = Number.isInteger(num) ? num : trimmed
  } else {
    formValues[field.key] = trimmed
  }
  schedulePreview()
}

function handleTextInput(key: string, raw: string): void {
  formValues[key] = raw.trim() ? raw : null
  schedulePreview()
}

async function handleSaveReport(): Promise<EvaluationDetailResponse | null> {
  if (!schemaData.value || saving.value) {
    return savedEvaluation.value
  }
  saving.value = true
  try {
    const detail = await saveEvaluation({
      rule_key: schemaData.value.rule_key,
      inputs: buildEffectiveInputs(),
      qa_record_id: props.qaRecordId,
    })
    savedEvaluation.value = detail
    freshness.bumpTasks()
    emit('saved', detail)
    ElMessage.success('已保存核对报告快照')
    return detail
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存核对报告失败'))
    return null
  } finally {
    saving.value = false
  }
}

async function handleGenerateTask(): Promise<void> {
  if (!schemaData.value || creatingTask.value) {
    return
  }
  creatingTask.value = true
  try {
    const evaluation = savedEvaluation.value ?? (await handleSaveReport())
    if (!evaluation) {
      return
    }
    const task = await createTask({ source_evaluation_id: evaluation.id })
    freshness.bumpTasks()
    emit('task-created', task)
    ElMessage.success('已生成个人办理事项，可在「我的事项」中跟踪进度')
  } catch (error) {
    ElMessage.error(errorMessage(error, '生成个人办理事项失败'))
  } finally {
    creatingTask.value = false
  }
}

function askWithPublicSources(): void {
  const schema = schemaData.value
  if (!schema) {
    return
  }
  const sourceRefs = (previewResult.value?.sources ?? schema.sources)
    .slice(0, 3)
    .map((src) => {
      if (src.kind === 'policy') {
        const parts = [
          src.doc_number || '',
          `《${src.title}》`,
          src.clause_number || '',
        ].filter(Boolean)
        return parts.join('')
      }
      return `《${src.title}》`
    })
    .join('、')

  const draftText = sourceRefs
    ? `关于「${schema.title}」，结合公开依据 ${sourceRefs}，请帮我进一步解释适用条件和办理注意事项。`
    : `关于「${schema.title}」，请帮我进一步解释公开政策依据和办理注意事项。`

  drawerVisible.value = false
  void router.push({
    path: '/chat',
    query: { draft: draftText },
  })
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
      <strong>{{ ruleNeedsReview ? '规则依据变更，暂停新核对' : '无法载入核对规则' }}</strong>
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
          <span class="section-hint">未填写项默认留空，不会自动填 0 或否</span>
        </div>

        <div class="field-grid">
          <div
            v-for="field in visibleFields"
            :key="field.key"
            class="field-card"
            :class="{ 'is-missing-focus': missingFieldSet.has(field.key) }"
          >
            <div class="field-label-row">
              <label :for="`assist-${field.key}`">
                {{ field.label }}
                <em v-if="field.required">*</em>
              </label>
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

            <el-input
              v-else
              :id="`assist-${field.key}`"
              clearable
              :model-value="formValues[field.key] === null || formValues[field.key] === undefined ? '' : String(formValues[field.key])"
              placeholder="未填写"
              @update:model-value="handleTextInput(field.key, $event)"
            />

            <p v-if="field.help_text" class="field-help">{{ field.help_text }}</p>
          </div>
        </div>
      </section>

      <section class="preview-section">
        <div class="section-head">
          <h4>逐项核对结果</h4>
          <span v-if="previewLoading" class="preview-sync">计算中…</span>
        </div>

        <p v-if="previewError" class="preview-error">{{ previewError }}</p>

        <ConditionResultList
          v-if="previewResult"
          :overall-status="previewResult.overall_status"
          :result-summary="previewResult.result_summary"
          :items="previewResult.items"
          :sources="previewResult.sources"
          :conflicts="previewResult.conflicts"
          :advisory-notes="previewResult.advisory_notes"
          :missing-fields="previewResult.missing_fields"
          :disclaimer="previewResult.disclaimer"
          @navigate-source="drawerVisible = false"
        />

        <div
          v-if="previewResult && previewResult.recommended_items.length"
          class="recommended-box"
        >
          <h5>可生成的个人办理事项（共 {{ previewResult.recommended_items.length }} 项）</h5>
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
        <button
          type="button"
          class="foot-link-btn"
          @click="askWithPublicSources"
        >
          带公开条款回问答追问
        </button>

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
            :disabled="!previewResult || ruleNeedsReview"
            @click="handleSaveReport"
          >
            {{ savedEvaluation ? '已保存报告' : '保存核对报告' }}
          </el-button>
          <el-button
            type="primary"
            :loading="creatingTask"
            :disabled="!previewResult || ruleNeedsReview"
            @click="handleGenerateTask"
          >
            生成个人办理事项
          </el-button>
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

.drawer-error-box strong {
  display: block;
  margin-bottom: 6px;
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

.section-hint,
.preview-sync {
  color: var(--ink-faint);
  font-size: 12px;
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

.field-label-row label {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 500;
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

.preview-error {
  padding: 10px 12px;
  margin: 0 0 10px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-radius: 10px;
  font-size: 13px;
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

.foot-link-btn {
  padding: 0;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.foot-link-btn:hover {
  text-decoration: underline;
}

.foot-primary-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
}

@media (max-width: 640px) {
  .drawer-foot {
    flex-direction: column;
    align-items: stretch;
  }

  .foot-primary-actions {
    justify-content: stretch;
  }

  .foot-primary-actions :deep(.el-button) {
    flex: 1;
    margin-left: 0;
  }
}
</style>
