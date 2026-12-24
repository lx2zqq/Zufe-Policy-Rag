<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  ADMIN_RULE_STATUS_LABELS,
  archiveAdminRule,
  createOrCloneAdminRule,
  deleteAdminRule,
  enableAdminRule,
  isFieldVisible,
  listAdminRules,
  publishAdminRule,
  recheckAdminSources,
  SCENARIO_LABELS,
  updateAdminRule,
  validateAdminRule,
} from '@/api/assistance'
import type {
  AdminRuleItem,
  AdminRuleScenario,
  AdminRuleStatus,
  AdminRuleValidateResponse,
  AssistancePreviewResponse,
  FieldOption,
  InputFieldSpec,
  RuleSourceSpec,
  VisibilityPredicate,
} from '@/api/assistance'
import CitationEvidence from '@/components/assistance/CitationEvidence.vue'
import ConditionResultList from '@/components/assistance/ConditionResultList.vue'
import { useAuthStore } from '@/stores/auth'
import { errorMessage, formatDateTime } from '@/utils/display'

const emit = defineEmits<{
  changed: []
}>()

const auth = useAuthStore()
const rules = ref<AdminRuleItem[]>([])
const loading = ref(false)
const loadError = ref('')
const rechecking = ref(false)
const busyRuleId = ref<number | null>(null)

const filterScenario = ref<AdminRuleScenario | ''>('')
const filterStatus = ref<AdminRuleStatus | ''>('')

const editVisible = ref(false)
const editMode = ref<'create' | 'edit'>('create')
const editingRuleId = ref<number | null>(null)
const savingRule = ref(false)
const editError = ref('')

const form = reactive({
  rule_key: '',
  title: '',
  scenario: 'defer_exam' as AdminRuleScenario,
  review_note: '',
  subject_scope_text: '{}',
  input_schema_text: '{"fields": []}',
  expression_text: '{}',
  sources_text: '[]',
  actions_text: '{}',
})

const validateVisible = ref(false)
const validatingRule = ref<AdminRuleItem | null>(null)
const healthChecking = ref(false)
const healthError = ref('')
const healthResult = ref<AdminRuleValidateResponse | null>(null)
const trialValues = reactive<Record<string, unknown>>({})
const trialExpandedHelp = reactive<Record<string, boolean>>({})
const trialRunning = ref(false)
const trialError = ref('')
const trialPreview = ref<AssistancePreviewResponse | null>(null)
let healthSeq = 0
let trialSeq = 0

const ALLOWED_FIELD_TYPES = new Set<InputFieldSpec['type']>([
  'boolean',
  'select',
  'number',
  'integer',
  'date',
  'text',
])

const STUDENT_TYPE_FALLBACKS: Record<string, string[]> = {
  本科生: ['undergraduate'],
  研究生: ['graduate'],
  硕士研究生: ['研究生', 'graduate'],
  博士研究生: ['研究生', 'graduate'],
  继续教育本科生: ['其他', 'other'],
  专科生: ['其他', 'other'],
  留学生: ['其他', 'other'],
  其他: ['other'],
}

function formatSourceReason(reason: string): string {
  return reason
    .replaceAll('效力状态已变更为 repealed', '已废止')
    .replaceAll('效力状态已变更为 pending_review', '处于待审核状态')
    .replaceAll('（content_hash 变更）', '（正文内容已更新）')
}

function parseInputFields(rule: AdminRuleItem | null): InputFieldSpec[] {
  const rawFields = rule?.input_schema_json?.fields
  if (!Array.isArray(rawFields)) {
    return []
  }
  const parsed: InputFieldSpec[] = []
  for (const item of rawFields) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      continue
    }
    const record = item as Record<string, unknown>
    const key = typeof record.key === 'string' ? record.key.trim() : ''
    const label = typeof record.label === 'string' ? record.label.trim() : ''
    const type = record.type as InputFieldSpec['type']
    if (!key || !label || !ALLOWED_FIELD_TYPES.has(type)) {
      continue
    }
    const options: FieldOption[] = []
    if (Array.isArray(record.options)) {
      for (const opt of record.options) {
        if (!opt || typeof opt !== 'object' || Array.isArray(opt)) {
          continue
        }
        const optRec = opt as Record<string, unknown>
        const optVal = optRec.value
        const optLabel = typeof optRec.label === 'string' ? optRec.label : String(optVal ?? '')
        if (
          typeof optVal === 'string' ||
          typeof optVal === 'number' ||
          typeof optVal === 'boolean'
        ) {
          options.push({ value: optVal, label: optLabel })
        }
      }
    }
    const visibleWhen: VisibilityPredicate[] = []
    if (Array.isArray(record.visible_when)) {
      for (const pred of record.visible_when) {
        if (!pred || typeof pred !== 'object' || Array.isArray(pred)) {
          continue
        }
        const predRec = pred as Record<string, unknown>
        const field = typeof predRec.field === 'string' ? predRec.field : ''
        const op = predRec.op
        if (field && (op === 'eq' || op === 'in' || op === 'neq')) {
          visibleWhen.push({ field, op, value: predRec.value })
        }
      }
    }
    const defaultFromUser =
      record.default_from_user === 'grade' || record.default_from_user === 'student_type'
        ? record.default_from_user
        : null
    parsed.push({
      key,
      label,
      type,
      required: record.required !== false,
      options,
      min_value: typeof record.min_value === 'number' ? record.min_value : null,
      max_value: typeof record.max_value === 'number' ? record.max_value : null,
      step: typeof record.step === 'number' ? record.step : null,
      help_text: typeof record.help_text === 'string' ? record.help_text : null,
      default_from_user: defaultFromUser,
      visible_when: visibleWhen,
    })
  }
  return parsed
}

function parseRuleSources(rule: AdminRuleItem | null): RuleSourceSpec[] {
  const rawSources = rule?.sources_json
  if (!Array.isArray(rawSources)) {
    return []
  }
  const parsed: RuleSourceSpec[] = []
  for (const item of rawSources) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      continue
    }
    const rec = item as Record<string, unknown>
    const sourceKey = typeof rec.source_key === 'string' ? rec.source_key : ''
    const kind = rec.kind === 'policy' || rec.kind === 'notice' ? rec.kind : null
    const title = typeof rec.title === 'string' ? rec.title : ''
    if (!sourceKey || !kind || !title) {
      continue
    }
    parsed.push({
      source_key: sourceKey,
      kind,
      document_id: typeof rec.document_id === 'number' ? rec.document_id : null,
      notice_id: typeof rec.notice_id === 'number' ? rec.notice_id : null,
      title,
      doc_number: typeof rec.doc_number === 'string' ? rec.doc_number : null,
      clause_number: typeof rec.clause_number === 'string' ? rec.clause_number : null,
      excerpt: typeof rec.excerpt === 'string' ? rec.excerpt : '',
      source_url: typeof rec.source_url === 'string' ? rec.source_url : null,
      content_hash: typeof rec.content_hash === 'string' ? rec.content_hash : null,
      source_label: typeof rec.source_label === 'string' ? rec.source_label : null,
    })
  }
  return parsed
}

function extractConditionLabels(node: unknown, out: string[] = []): string[] {
  if (!node || typeof node !== 'object' || Array.isArray(node)) {
    return out
  }
  const rec = node as Record<string, unknown>
  if (typeof rec.label === 'string' && rec.label.trim()) {
    const label = rec.label.trim()
    if (!out.includes(label)) {
      out.push(label)
    }
  }
  if (Array.isArray(rec.children)) {
    for (const child of rec.children) {
      extractConditionLabels(child, out)
    }
  }
  if (rec.child) {
    extractConditionLabels(rec.child, out)
  }
  return out
}

const trialFields = computed<InputFieldSpec[]>(() =>
  parseInputFields(validatingRule.value),
)

const visibleTrialFields = computed<InputFieldSpec[]>(() =>
  trialFields.value.filter((field) => isFieldVisible(field.visible_when, trialValues)),
)

const trialRuleSources = computed<RuleSourceSpec[]>(() =>
  parseRuleSources(validatingRule.value),
)

const trialConditionSummaries = computed<string[]>(() =>
  extractConditionLabels(validatingRule.value?.expression_json),
)

const missingFieldSet = computed(
  () => new Set(trialPreview.value?.missing_fields ?? []),
)

const healthPassed = computed(
  () => Boolean(healthResult.value?.definition_ok && healthResult.value?.sources_ok),
)

const healthDisplaySourceReasons = computed(() =>
  (healthResult.value?.source_reasons ?? []).map(formatSourceReason),
)

const scenarioOptions: Array<{ value: AdminRuleScenario; label: string }> = (
  Object.keys(SCENARIO_LABELS) as AdminRuleScenario[]
).map((value) => ({
  value,
  label: SCENARIO_LABELS[value],
}))

const statusOptions: Array<{ value: AdminRuleStatus; label: string }> = [
  { value: 'active', label: ADMIN_RULE_STATUS_LABELS.active },
  { value: 'draft', label: ADMIN_RULE_STATUS_LABELS.draft },
  { value: 'needs_review', label: ADMIN_RULE_STATUS_LABELS.needs_review },
  { value: 'archived', label: ADMIN_RULE_STATUS_LABELS.archived },
]

const filteredRules = computed(() =>
  rules.value.filter((rule) => {
    if (filterScenario.value && rule.scenario !== filterScenario.value) {
      return false
    }
    if (filterStatus.value && rule.status !== filterStatus.value) {
      return false
    }
    return true
  }),
)

const needsReviewCount = computed(
  () => rules.value.filter((item) => item.status === 'needs_review').length,
)

onMounted(() => {
  void loadRules()
})

async function loadRules(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    rules.value = await listAdminRules()
  } catch (error) {
    loadError.value = errorMessage(error, '核对规则列表加载失败')
  } finally {
    loading.value = false
  }
}

async function handleRecheckAll(): Promise<void> {
  if (rechecking.value) {
    return
  }
  rechecking.value = true
  try {
    const res = await recheckAdminSources()
    await loadRules()
    emit('changed')
    if (res.flagged_count > 0) {
      ElMessage.warning(
        `已复查 ${res.checked_count} 条生效规则，发现 ${res.flagged_count} 条来源变更已标为待复核`,
      )
    } else {
      ElMessage.success(`已复查 ${res.checked_count} 条生效规则，来源均一致`)
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '来源复查失败'))
  } finally {
    rechecking.value = false
  }
}

function openCreateDialog(): void {
  editMode.value = 'create'
  editingRuleId.value = null
  form.rule_key = ''
  form.title = ''
  form.scenario = 'defer_exam'
  form.review_note = ''
  form.subject_scope_text = '{}'
  form.input_schema_text = '{\n  "fields": []\n}'
  form.expression_text = '{}'
  form.sources_text = '[]'
  form.actions_text = '{}'
  editError.value = ''
  editVisible.value = true
}

function openEditDialog(rule: AdminRuleItem): void {
  editMode.value = 'edit'
  editingRuleId.value = rule.id
  form.rule_key = rule.rule_key
  form.title = rule.title
  form.scenario = rule.scenario
  form.review_note = rule.review_note ?? ''
  form.subject_scope_text = JSON.stringify(rule.subject_scope, null, 2)
  form.input_schema_text = JSON.stringify(rule.input_schema_json, null, 2)
  form.expression_text = JSON.stringify(rule.expression_json, null, 2)
  form.sources_text = JSON.stringify(rule.sources_json, null, 2)
  form.actions_text = JSON.stringify(rule.actions_json, null, 2)
  editError.value = ''
  editVisible.value = true
}

function parseJsonField(raw: string, label: string, expectArray = false): unknown {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    throw new Error(`${label} 不是合法的 JSON`)
  }
  if (expectArray && !Array.isArray(parsed)) {
    throw new Error(`${label} 必须为 JSON 数组`)
  }
  if (!expectArray && (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))) {
    throw new Error(`${label} 必须为 JSON 对象`)
  }
  return parsed
}

async function handleSaveRule(): Promise<void> {
  if (savingRule.value) {
    return
  }
  editError.value = ''
  let subjectScope: Record<string, unknown>
  let inputSchema: Record<string, unknown>
  let expression: Record<string, unknown>
  let sources: Array<Record<string, unknown>>
  let actions: Record<string, unknown>

  try {
    if (!form.title.trim()) {
      throw new Error('规则标题不能为空')
    }
    if (editMode.value === 'create' && !form.rule_key.trim()) {
      throw new Error('请在「详细规则配置」中填写规则标识')
    }
    subjectScope = parseJsonField(form.subject_scope_text, 'subject_scope') as Record<
      string,
      unknown
    >
    inputSchema = parseJsonField(form.input_schema_text, 'input_schema_json') as Record<
      string,
      unknown
    >
    expression = parseJsonField(form.expression_text, 'expression_json') as Record<
      string,
      unknown
    >
    sources = parseJsonField(form.sources_text, 'sources_json', true) as Array<
      Record<string, unknown>
    >
    actions = parseJsonField(form.actions_text, 'actions_json') as Record<string, unknown>
  } catch (err) {
    editError.value = err instanceof Error ? err.message : '表单校验失败'
    return
  }

  savingRule.value = true
  try {
    if (editMode.value === 'create') {
      await createOrCloneAdminRule({
        rule_key: form.rule_key.trim(),
        title: form.title.trim(),
        scenario: form.scenario,
        subject_scope: subjectScope,
        input_schema_json: inputSchema,
        expression_json: expression,
        sources_json: sources,
        actions_json: actions,
      })
      ElMessage.success('已创建规则草稿')
    } else if (editingRuleId.value !== null) {
      await updateAdminRule(editingRuleId.value, {
        title: form.title.trim(),
        scenario: form.scenario,
        review_note: form.review_note.trim() || null,
        subject_scope: subjectScope,
        input_schema_json: inputSchema,
        expression_json: expression,
        sources_json: sources,
        actions_json: actions,
      })
      ElMessage.success('规则已更新')
    }
    editVisible.value = false
    await loadRules()
    emit('changed')
  } catch (error) {
    editError.value = errorMessage(error, '保存规则失败')
  } finally {
    savingRule.value = false
  }
}

async function handleClone(rule: AdminRuleItem): Promise<void> {
  if (busyRuleId.value !== null) {
    return
  }
  busyRuleId.value = rule.id
  try {
    await createOrCloneAdminRule({ base_rule_id: rule.id })
    ElMessage.success('已复制为新草稿')
    await loadRules()
  } catch (error) {
    ElMessage.error(errorMessage(error, '复制草稿失败'))
  } finally {
    busyRuleId.value = null
  }
}

function formatTodayIso(): string {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function resetTrialFormState(): void {
  for (const key of Object.keys(trialValues)) {
    delete trialValues[key]
  }
  for (const key of Object.keys(trialExpandedHelp)) {
    delete trialExpandedHelp[key]
  }
}

function initTrialValues(rule: AdminRuleItem): void {
  resetTrialFormState()
  const fields = parseInputFields(rule)
  for (const field of fields) {
    trialValues[field.key] = null
  }
  const userStudentType = auth.user?.student_type?.trim() ?? ''
  const userGrade = auth.user?.grade?.trim() ?? ''
  for (const field of fields) {
    if (field.default_from_user === 'student_type' && userStudentType) {
      const optionValues = new Set(field.options.map((opt) => opt.value))
      if (!optionValues.size || optionValues.has(userStudentType)) {
        trialValues[field.key] = userStudentType
      } else {
        const fallbacks = STUDENT_TYPE_FALLBACKS[userStudentType] ?? []
        const matched = fallbacks.find((candidate) => optionValues.has(candidate))
        if (matched !== undefined) {
          trialValues[field.key] = matched
        }
      }
    } else if (field.default_from_user === 'grade' && userGrade) {
      trialValues[field.key] = userGrade
    }
  }
  clearHiddenTrialValues()
}

function clearHiddenTrialValues(): void {
  const fields = trialFields.value
  let changed = true
  while (changed) {
    changed = false
    for (const field of fields) {
      if (!isFieldVisible(field.visible_when, trialValues) && trialValues[field.key] !== null) {
        trialValues[field.key] = null
        changed = true
      }
    }
  }
}

function clearTrialValues(): void {
  for (const field of trialFields.value) {
    trialValues[field.key] = null
  }
  trialError.value = ''
  trialPreview.value = null
}

function fillSampleValues(): void {
  const fields = trialFields.value
  if (!fields.length) {
    return
  }
  for (let round = 0; round < 10; round += 1) {
    let changed = false
    for (const field of fields) {
      if (!isFieldVisible(field.visible_when, trialValues)) {
        if (trialValues[field.key] !== null) {
          trialValues[field.key] = null
          changed = true
        }
        continue
      }
      const current = trialValues[field.key]
      if (current !== null && current !== undefined && current !== '') {
        continue
      }
      if (field.type === 'select') {
        if (field.options.length > 0) {
          trialValues[field.key] = field.options[0].value
          changed = true
        }
      } else if (field.type === 'boolean') {
        trialValues[field.key] = false
        changed = true
      } else if (field.type === 'integer' || field.type === 'number') {
        trialValues[field.key] = field.min_value ?? 0
        changed = true
      } else if (field.type === 'date') {
        trialValues[field.key] = formatTodayIso()
        changed = true
      } else {
        trialValues[field.key] = '示例'
        changed = true
      }
    }
    if (!changed) {
      break
    }
  }
  clearHiddenTrialValues()
  trialError.value = ''
}

function setTrialBooleanField(key: string, value: boolean | null): void {
  trialValues[key] = value
  clearHiddenTrialValues()
  trialError.value = ''
}

function handleTrialSelectChange(key: string, value: unknown): void {
  trialValues[key] =
    value === undefined || value === null || value === '' ? null : value
  clearHiddenTrialValues()
  trialError.value = ''
}

function handleTrialNumberInput(field: InputFieldSpec, raw: string): void {
  const trimmed = raw.trim()
  if (!trimmed) {
    trialValues[field.key] = null
  } else if (field.type === 'integer') {
    const parsed = Number(trimmed)
    trialValues[field.key] = Number.isInteger(parsed) ? parsed : trimmed
  } else {
    trialValues[field.key] = trimmed
  }
  clearHiddenTrialValues()
  trialError.value = ''
}

function handleTrialTextInput(key: string, raw: string): void {
  trialValues[key] = raw.trim() ? raw : null
  clearHiddenTrialValues()
  trialError.value = ''
}

function toggleTrialFieldHelp(key: string): void {
  trialExpandedHelp[key] = !trialExpandedHelp[key]
}

function buildEffectiveTrialInputs(): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  const visibleKeys = new Set(visibleTrialFields.value.map((field) => field.key))
  for (const field of trialFields.value) {
    if (!visibleKeys.has(field.key)) {
      payload[field.key] = null
      continue
    }
    const raw = trialValues[field.key]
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

function openValidateDialog(rule: AdminRuleItem): void {
  validatingRule.value = rule
  healthError.value = ''
  healthResult.value = null
  trialError.value = ''
  trialPreview.value = null
  initTrialValues(rule)
  validateVisible.value = true
  void runHealthCheck()
}

async function runHealthCheck(): Promise<void> {
  const targetRule = validatingRule.value
  if (!targetRule) {
    return
  }
  const seq = ++healthSeq
  healthError.value = ''
  healthChecking.value = true
  const noFields = parseInputFields(targetRule).length === 0
  try {
    const result = await validateAdminRule(targetRule.id, noFields ? {} : null)
    if (seq !== healthSeq || validatingRule.value?.id !== targetRule.id) {
      return
    }
    healthResult.value = result
    if (noFields && result.sample_preview) {
      trialPreview.value = result.sample_preview
    }
  } catch (error) {
    if (seq !== healthSeq || validatingRule.value?.id !== targetRule.id) {
      return
    }
    healthError.value = errorMessage(error, '规则体检失败，请稍后重试')
  } finally {
    if (seq === healthSeq) {
      healthChecking.value = false
    }
  }
}

async function runTrial(): Promise<void> {
  const targetRule = validatingRule.value
  if (!targetRule || trialRunning.value) {
    return
  }
  const seq = ++trialSeq
  trialError.value = ''
  trialRunning.value = true
  try {
    const result = await validateAdminRule(
      targetRule.id,
      buildEffectiveTrialInputs(),
    )
    if (seq !== trialSeq || validatingRule.value?.id !== targetRule.id) {
      return
    }
    healthResult.value = result
    trialPreview.value = result.sample_preview
  } catch (error) {
    if (seq !== trialSeq || validatingRule.value?.id !== targetRule.id) {
      return
    }
    trialError.value = errorMessage(error, '试算未通过，请检查填写的条件')
  } finally {
    if (seq === trialSeq) {
      trialRunning.value = false
    }
  }
}

async function handlePublish(rule: AdminRuleItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认发布「${rule.title}」？发布后将自动停用同一场景下正在生效的旧规则。`,
      '发布核对规则',
      {
        confirmButtonText: '确认发布',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyRuleId.value = rule.id
  try {
    await publishAdminRule(rule.id)
    ElMessage.success('规则已发布生效')
    await loadRules()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '发布规则失败'))
  } finally {
    busyRuleId.value = null
  }
}

async function handleEnable(rule: AdminRuleItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认重新启用「${rule.title}」？启用前会自动校验规则结构与绑定政策来源是否仍有效，通过后将重新对学生开放核对。`,
      '重新启用规则',
      {
        confirmButtonText: '确认启用',
        cancelButtonText: '取消',
        type: 'info',
      },
    )
  } catch {
    return
  }
  busyRuleId.value = rule.id
  try {
    await enableAdminRule(rule.id)
    ElMessage.success('规则已重新启用')
    await loadRules()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '重新启用规则失败'))
  } finally {
    busyRuleId.value = null
  }
}

async function handleDisable(rule: AdminRuleItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认停用「${rule.title}」？停用后不再对学生开放核对。`,
      '停用规则',
      {
        confirmButtonText: '停用',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyRuleId.value = rule.id
  try {
    await archiveAdminRule(rule.id)
    ElMessage.success('规则已停用')
    await loadRules()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '停用规则失败'))
  } finally {
    busyRuleId.value = null
  }
}

async function handleDelete(rule: AdminRuleItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认彻底删除「${rule.title}」？删除后规则不可恢复，学生已保存的核对报告不受影响。`,
      '删除核对规则',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  busyRuleId.value = rule.id
  try {
    await deleteAdminRule(rule.id)
    ElMessage.success('规则已删除')
    await loadRules()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除规则失败'))
  } finally {
    busyRuleId.value = null
  }
}
</script>

<template>
  <div class="rule-admin surface">
    <header class="admin-toolbar">
      <div class="toolbar-left">
        <h3>核对规则管理</h3>
        <span v-if="needsReviewCount" class="alert-pill">
          {{ needsReviewCount }} 条待复核
        </span>
      </div>

      <div class="toolbar-controls">
        <el-select
          v-model="filterScenario"
          clearable
          size="small"
          placeholder="全部场景"
          style="width: 148px"
        >
          <el-option
            v-for="opt in scenarioOptions"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <el-select
          v-model="filterStatus"
          clearable
          size="small"
          placeholder="全部状态"
          style="width: 120px"
        >
          <el-option
            v-for="opt in statusOptions"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <el-button size="small" :loading="rechecking" @click="handleRecheckAll">
          一键复查来源
        </el-button>
        <el-button size="small" type="primary" @click="openCreateDialog">
          新建规则
        </el-button>
      </div>
    </header>

    <div v-if="loading" class="panel-pad">
      <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="error-line">{{ loadError }}</p>

    <p v-else-if="!filteredRules.length" class="empty-line">暂无符合条件的核对规则</p>

    <div v-else class="rule-list">
      <article v-for="rule in filteredRules" :key="rule.id" class="rule-card">
        <div class="rule-card-main">
          <div class="rule-title-row">
            <span class="status-pill" :class="`is-${rule.status}`">
              {{ ADMIN_RULE_STATUS_LABELS[rule.status] }}
            </span>
            <span class="scenario-pill">{{ SCENARIO_LABELS[rule.scenario] }}</span>
            <span
              class="source-pill"
              :class="rule.source_check_ok ? 'is-ok' : 'is-bad'"
            >
              {{ rule.source_check_ok ? '来源一致' : '来源待核实' }}
            </span>
          </div>

          <h4>{{ rule.title }}</h4>
          <p class="rule-meta">更新时间：{{ formatDateTime(rule.updated_at) }}</p>

          <p v-if="rule.review_note" class="review-note">
            复核提示：{{ rule.review_note }}
          </p>
          <p v-else-if="!rule.source_check_ok && rule.source_check_reasons.length" class="review-note">
            来源检测：{{ rule.source_check_reasons.map(formatSourceReason).join('；') }}
          </p>
        </div>

        <div class="rule-actions">
          <el-button
            size="small"
            plain
            :loading="busyRuleId === rule.id"
            @click="handleClone(rule)"
          >
            复制草稿
          </el-button>
          <el-button
            v-if="rule.status === 'draft' || rule.status === 'needs_review'"
            size="small"
            plain
            @click="openEditDialog(rule)"
          >
            编辑
          </el-button>
          <el-button size="small" plain @click="openValidateDialog(rule)">
            校验试算
          </el-button>
          <el-button
            v-if="rule.status === 'draft' || rule.status === 'needs_review'"
            size="small"
            type="primary"
            :loading="busyRuleId === rule.id"
            @click="handlePublish(rule)"
          >
            发布
          </el-button>
          <el-button
            v-if="rule.status !== 'archived'"
            size="small"
            type="warning"
            plain
            :loading="busyRuleId === rule.id"
            @click="handleDisable(rule)"
          >
            停用
          </el-button>
          <el-button
            v-else
            size="small"
            type="primary"
            plain
            :loading="busyRuleId === rule.id"
            @click="handleEnable(rule)"
          >
            重新启用
          </el-button>
          <el-button
            size="small"
            type="danger"
            plain
            :loading="busyRuleId === rule.id"
            @click="handleDelete(rule)"
          >
            删除
          </el-button>
        </div>
      </article>
    </div>

    <el-dialog
      v-model="editVisible"
      :title="editMode === 'create' ? '新建核对规则草稿' : '编辑核对规则'"
      width="min(780px, 94vw)"
      destroy-on-close
    >
      <div class="dialog-form">
        <p v-if="editError" class="dialog-error">{{ editError }}</p>
        <div class="form-row-2">
          <div class="form-field">
            <label>规则名称</label>
            <el-input v-model="form.title" placeholder="请输入规则名称" />
          </div>
          <div class="form-field">
            <label>适用场景</label>
            <el-select v-model="form.scenario" style="width: 100%">
              <el-option
                v-for="opt in scenarioOptions"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </div>
        </div>

        <div v-if="editMode === 'edit'" class="form-field">
          <label>复核备注</label>
          <el-input v-model="form.review_note" placeholder="可选复核说明" />
        </div>

        <details class="advanced-panel">
          <summary>详细规则配置</summary>
          <div class="advanced-body">
            <div class="form-field">
              <label>规则标识（rule_key）</label>
              <el-input
                v-model="form.rule_key"
                :disabled="editMode === 'edit'"
                placeholder="例如 defer_exam"
              />
            </div>

            <div class="form-field">
              <label>输入表单定义（input_schema_json）</label>
              <el-input v-model="form.input_schema_text" type="textarea" :rows="5" />
            </div>

            <div class="form-field">
              <label>受限条件树（expression_json）</label>
              <el-input v-model="form.expression_text" type="textarea" :rows="6" />
            </div>

            <div class="form-field">
              <label>依据来源绑定（sources_json）</label>
              <el-input v-model="form.sources_text" type="textarea" :rows="5" />
            </div>

            <div class="form-field">
              <label>分支动作与提示模板（actions_json）</label>
              <el-input v-model="form.actions_text" type="textarea" :rows="4" />
            </div>

            <div class="form-field">
              <label>适用对象元数据（subject_scope）</label>
              <el-input v-model="form.subject_scope_text" type="textarea" :rows="2" />
            </div>
          </div>
        </details>
      </div>

      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingRule" @click="handleSaveRule">
          保存
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="validateVisible"
      :title="`校验试算 · ${validatingRule?.title ?? ''}`"
      width="min(800px, 94vw)"
      destroy-on-close
    >
      <div class="trial-dialog">
        <div
          v-if="healthChecking && !healthResult"
          class="health-bar is-loading"
        >
          <span>正在检查规则结构与依据来源…</span>
        </div>
        <div v-else-if="healthError" class="health-bar is-bad">
          <div class="health-bar-head">
            <span class="health-summary">规则体检暂未完成：{{ healthError }}</span>
            <button
              type="button"
              class="inline-link-btn"
              :disabled="healthChecking"
              @click="runHealthCheck"
            >
              重试
            </button>
          </div>
        </div>
        <div
          v-else-if="healthResult"
          class="health-bar"
          :class="healthPassed ? 'is-ok' : 'is-bad'"
        >
          <div class="health-bar-head">
            <span v-if="healthPassed" class="health-summary">
              规则体检通过：规则结构正常 · 依据来源有效
            </span>
            <div v-else class="health-summary-group">
              <span class="health-summary">规则体检存在异常</span>
              <span
                class="val-pill"
                :class="healthResult.definition_ok ? 'is-ok' : 'is-bad'"
              >
                规则结构：{{ healthResult.definition_ok ? '正常' : '异常' }}
              </span>
              <span
                class="val-pill"
                :class="healthResult.sources_ok ? 'is-ok' : 'is-bad'"
              >
                依据来源：{{ healthResult.sources_ok ? '有效' : '异常' }}
              </span>
            </div>
            <button
              type="button"
              class="inline-link-btn"
              :disabled="healthChecking"
              @click="runHealthCheck"
            >
              {{ healthChecking ? '检查中…' : '刷新体检' }}
            </button>
          </div>
          <ul
            v-if="
              !healthPassed &&
              (healthResult.definition_errors.length ||
                healthDisplaySourceReasons.length)
            "
            class="health-reasons"
          >
            <li
              v-for="(err, idx) in healthResult.definition_errors"
              :key="`def-${idx}`"
            >
              {{ err }}
            </li>
            <li
              v-for="(reason, idx) in healthDisplaySourceReasons"
              :key="`src-${idx}`"
            >
              {{ reason }}
            </li>
          </ul>
        </div>

        <section v-if="trialFields.length > 0" class="trial-section">
          <header class="trial-section-head">
            <div>
              <h4>模拟试算条件</h4>
              <p class="trial-section-sub">
                按学生视角填写以下条件，试算结果仅作预览，不会保存记录。
              </p>
            </div>
            <div class="trial-quick-actions">
              <button
                type="button"
                class="inline-link-btn"
                @click="fillSampleValues"
              >
                填充示例
              </button>
              <button
                type="button"
                class="inline-link-btn is-muted"
                @click="clearTrialValues"
              >
                清空
              </button>
            </div>
          </header>

          <div class="trial-field-grid">
            <div
              v-for="field in visibleTrialFields"
              :key="field.key"
              class="trial-field-card"
              :class="{ 'is-missing-focus': missingFieldSet.has(field.key) }"
            >
              <div class="trial-field-label-row">
                <div class="trial-field-label-main">
                  <label :for="`trial-${field.key}`">
                    {{ field.label }}
                    <em v-if="field.required">*</em>
                  </label>
                  <button
                    v-if="field.help_text"
                    type="button"
                    class="help-toggle-btn"
                    :class="{ 'is-active': Boolean(trialExpandedHelp[field.key]) }"
                    :aria-label="`查看「${field.label}」说明`"
                    :aria-expanded="Boolean(trialExpandedHelp[field.key])"
                    @click="toggleTrialFieldHelp(field.key)"
                  >
                    ?
                  </button>
                </div>
                <span v-if="trialValues[field.key] === null" class="unfilled-tag">
                  未填写
                </span>
              </div>

              <div v-if="field.type === 'boolean'" class="bool-group" role="group">
                <button
                  type="button"
                  class="bool-btn"
                  :class="{ active: trialValues[field.key] === null }"
                  @click="setTrialBooleanField(field.key, null)"
                >
                  未填写
                </button>
                <button
                  type="button"
                  class="bool-btn"
                  :class="{ active: trialValues[field.key] === true }"
                  @click="setTrialBooleanField(field.key, true)"
                >
                  是
                </button>
                <button
                  type="button"
                  class="bool-btn"
                  :class="{ active: trialValues[field.key] === false }"
                  @click="setTrialBooleanField(field.key, false)"
                >
                  否
                </button>
              </div>

              <el-select
                v-else-if="field.type === 'select'"
                :id="`trial-${field.key}`"
                :model-value="
                  (trialValues[field.key] as string | number | boolean | undefined) ??
                  undefined
                "
                clearable
                fit-input-width
                placeholder="未填写（请选择）"
                style="width: 100%"
                @update:model-value="handleTrialSelectChange(field.key, $event)"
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
                :id="`trial-${field.key}`"
                type="number"
                :step="field.step ?? (field.type === 'integer' ? 1 : 'any')"
                :min="field.min_value ?? undefined"
                :max="field.max_value ?? undefined"
                :model-value="
                  trialValues[field.key] === null ||
                  trialValues[field.key] === undefined
                    ? ''
                    : String(trialValues[field.key])
                "
                placeholder="未填写"
                @update:model-value="handleTrialNumberInput(field, $event)"
              />

              <el-date-picker
                v-else-if="field.type === 'date'"
                :id="`trial-${field.key}`"
                type="date"
                value-format="YYYY-MM-DD"
                clearable
                :model-value="
                  typeof trialValues[field.key] === 'string'
                    ? (trialValues[field.key] as string)
                    : ''
                "
                placeholder="未填写（请选择日期）"
                style="width: 100%"
                @update:model-value="handleTrialSelectChange(field.key, $event)"
              />

              <el-input
                v-else
                :id="`trial-${field.key}`"
                clearable
                :model-value="
                  trialValues[field.key] === null ||
                  trialValues[field.key] === undefined
                    ? ''
                    : String(trialValues[field.key])
                "
                placeholder="未填写"
                @update:model-value="handleTrialTextInput(field.key, $event)"
              />

              <p
                v-if="field.help_text && trialExpandedHelp[field.key]"
                class="trial-field-help"
              >
                {{ field.help_text }}
              </p>
            </div>
          </div>

          <div class="trial-run-bar">
            <el-button
              type="primary"
              :loading="trialRunning"
              :disabled="healthResult !== null && !healthResult.definition_ok"
              @click="runTrial"
            >
              开始试算
            </el-button>
            <span v-if="trialError" class="trial-error-inline">
              {{ trialError }}
            </span>
          </div>
        </section>

        <section v-else class="zero-field-summary">
          <h4>规则条件与依据摘要</h4>
          <p class="zero-field-note">
            该规则无需填写个人条件，以下为适用场景、条件要点与绑定依据。
          </p>
          <p v-if="validatingRule" class="zero-field-meta">
            适用场景：{{ SCENARIO_LABELS[validatingRule.scenario] }}
          </p>
          <ul v-if="trialConditionSummaries.length" class="zero-field-conditions">
            <li v-for="(label, idx) in trialConditionSummaries" :key="idx">
              {{ label }}
            </li>
          </ul>
          <CitationEvidence
            v-if="trialRuleSources.length"
            :sources="trialRuleSources"
            @navigate="validateVisible = false"
          />
        </section>

        <section v-if="trialPreview" class="trial-result-section">
          <h4 class="trial-result-title">试算核对结论</h4>
          <ConditionResultList
            :overall-status="trialPreview.overall_status"
            :result-summary="trialPreview.result_summary"
            :items="trialPreview.items"
            :sources="trialPreview.sources"
            :conflicts="trialPreview.conflicts"
            :advisory-notes="trialPreview.advisory_notes"
            :missing-fields="trialPreview.missing_fields"
            :disclaimer="trialPreview.disclaimer"
            @navigate-source="validateVisible = false"
          />
        </section>
        <p v-else-if="trialFields.length > 0" class="trial-empty-hint">
          填写上方模拟条件（或点击「填充示例」）后，点击「开始试算」查看核对结论与依据来源。
        </p>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.rule-admin {
  padding: 18px 20px 22px;
}

.admin-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.toolbar-left {
  display: flex;
  gap: 10px;
  align-items: center;
}

.toolbar-left h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
}

.alert-pill {
  padding: 2px 9px;
  color: var(--amber);
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.2);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.toolbar-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.panel-pad {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 0;
}

.error-line {
  padding: 18px 0;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13.5px;
}

.empty-line {
  padding: 28px 0;
  margin: 0;
  color: var(--ink-muted);
  font-size: 13.5px;
  text-align: center;
}

.rule-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 14px;
}

.rule-card {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.rule-card-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 5px;
  min-width: 220px;
}

.rule-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.rev-tag {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
}

.rule-meta {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.status-pill,
.scenario-pill,
.source-pill,
.val-pill {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.status-pill.is-active {
  color: var(--moss);
  background: var(--success-faint);
}

.status-pill.is-draft {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.status-pill.is-needs_review {
  color: var(--amber);
  background: var(--amber-faint);
}

.status-pill.is-archived {
  color: var(--ink-muted);
  background: var(--surface-muted);
}

.scenario-pill {
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
}

.source-pill.is-ok,
.val-pill.is-ok {
  color: var(--moss);
  background: var(--success-faint);
}

.source-pill.is-bad,
.val-pill.is-bad {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.rule-card-main h4 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15.5px;
  font-weight: 600;
}

.review-note {
  margin: 0;
  color: var(--cinnabar);
  font-size: 12.5px;
  line-height: 1.55;
}

.rule-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.form-row-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.form-field label {
  color: var(--ink-soft);
  font-size: 12.5px;
  font-weight: 600;
}

.advanced-panel {
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.advanced-panel summary {
  padding: 10px 12px;
  color: var(--ink-soft);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  user-select: none;
}

.advanced-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 2px 12px 12px;
  border-top: 1px solid var(--line);
}

.dialog-error {
  padding: 8px 10px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-radius: 8px;
  font-size: 12.5px;
}

.trial-dialog {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.health-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 13px;
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 13px;
}

.health-bar.is-loading {
  color: var(--ink-faint);
  background: var(--paper);
}

.health-bar.is-ok {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.22);
}

.health-bar.is-bad {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.22);
}

.health-bar-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
}

.health-summary-group {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.health-summary {
  font-weight: 600;
  line-height: 1.45;
}

.health-reasons {
  padding-left: 18px;
  margin: 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.6;
}

.inline-link-btn {
  padding: 2px 6px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.inline-link-btn:hover:not(:disabled) {
  background: var(--indigo-faint);
}

.inline-link-btn.is-muted {
  color: var(--ink-faint);
}

.inline-link-btn:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.trial-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.trial-section-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-start;
  justify-content: space-between;
}

.trial-section-head h4,
.trial-result-title,
.zero-field-summary h4 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 600;
}

.trial-section-sub,
.zero-field-note,
.zero-field-meta {
  margin: 2px 0 0;
  color: var(--ink-faint);
  font-size: 12.5px;
  line-height: 1.5;
}

.trial-quick-actions {
  display: flex;
  gap: 6px;
  align-items: center;
}

.trial-field-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.trial-field-card {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.trial-field-card.is-missing-focus {
  border-color: rgba(30, 58, 95, 0.28);
}

.trial-field-label-row {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  justify-content: space-between;
}

.trial-field-label-main {
  display: flex;
  flex: 1;
  gap: 5px;
  align-items: center;
  min-width: 0;
}

.trial-field-label-row label {
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.45;
}

.trial-field-label-row em {
  margin-left: 2px;
  color: var(--cinnabar);
  font-style: normal;
}

.help-toggle-btn {
  display: inline-grid;
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  padding: 0;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  place-items: center;
}

.help-toggle-btn:hover,
.help-toggle-btn.is-active {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.26);
}

.unfilled-tag {
  flex: 0 0 auto;
  padding: 1px 7px;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
  white-space: nowrap;
}

.bool-group {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}

.bool-btn {
  padding: 5px 8px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 12.5px;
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

.trial-field-help {
  margin: 0;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.5;
}

.trial-run-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.trial-error-inline {
  color: var(--cinnabar);
  font-size: 12.5px;
  line-height: 1.5;
}

.zero-field-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.zero-field-conditions {
  padding-left: 18px;
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
}

.trial-result-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.trial-empty-hint {
  padding: 14px 16px;
  margin: 0;
  color: var(--ink-faint);
  background: var(--paper);
  border: 1px dashed var(--line-strong);
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.55;
  text-align: center;
}

@media (max-width: 640px) {
  .rule-admin {
    padding: 14px;
  }

  .form-row-2,
  .trial-field-grid {
    grid-template-columns: 1fr;
  }
}
</style>
