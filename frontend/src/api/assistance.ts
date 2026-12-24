import http from './http'

export type RuleScenario =
  | 'defer_exam'
  | 'makeup_exam'
  | 'scholarship'
  | 'work_study'
  | 'discipline_appeal'
  | 'study_suspension'
  | 'resume_study'
  | 'major_transfer'
export type AdminRuleScenario = RuleScenario
export type AdminRuleStatus = 'draft' | 'active' | 'archived' | 'needs_review'
export type OverallStatus = 'satisfied' | 'unsatisfied' | 'incomplete' | 'needs_review'
export type ConditionItemStatus =
  | 'satisfied'
  | 'unsatisfied'
  | 'missing'
  | 'needs_review'
  | 'not_applicable'

export interface FieldOption {
  value: string | number | boolean
  label: string
}

export interface VisibilityPredicate {
  field: string
  op: 'eq' | 'in' | 'neq'
  value: unknown
}

export interface InputFieldSpec {
  key: string
  label: string
  type: 'boolean' | 'select' | 'number' | 'integer' | 'date' | 'text'
  required: boolean
  options: FieldOption[]
  min_value?: number | null
  max_value?: number | null
  step?: number | null
  help_text?: string | null
  default_from_user?: 'grade' | 'student_type' | null
  visible_when: VisibilityPredicate[]
}

export interface RuleInputSchema {
  fields: InputFieldSpec[]
}

export interface RuleSourceSpec {
  source_key: string
  kind: 'policy' | 'notice'
  document_id?: number | null
  notice_id?: number | null
  title: string
  doc_number?: string | null
  clause_number?: string | null
  excerpt: string
  source_url?: string | null
  content_hash?: string | null
  source_label?: string | null
}

export interface ScenarioCatalogItem {
  rule_id: number
  rule_key: string
  revision: number
  title: string
  scenario: RuleScenario
  subject_scope: Record<string, unknown>
  process_id: number | null
  process_name: string | null
  keywords: string[]
  disclaimer: string
}

export interface ScenarioSchemaResponse {
  rule_id: number
  rule_key: string
  revision: number
  title: string
  scenario: RuleScenario
  subject_scope: Record<string, unknown>
  process_id: number | null
  process_name: string | null
  input_schema: RuleInputSchema
  sources: RuleSourceSpec[]
  user_defaults: Record<string, unknown>
  disclaimer: string
}

export interface EvaluatedConditionItem {
  condition_key: string
  label: string
  status: ConditionItemStatus
  actual_value?: unknown
  expected_value?: unknown
  source_keys: string[]
  explanation: string
  sort_order: number
}

export interface ConflictDetail {
  condition_key: string
  label: string
  summary: string
  sources: RuleSourceSpec[]
}

export interface AdvisoryNoteOut {
  note_key: string
  title: string
  content: string
  source_keys: string[]
}

export interface RecommendedActionItem {
  item_key: string
  item_type: 'material' | 'step' | 'verify'
  label: string
  required: boolean
  source_keys: string[]
  sort_order: number
}

export interface AssistancePreviewResponse {
  rule_id: number
  rule_key: string
  revision: number
  title: string
  scenario: RuleScenario
  overall_status: OverallStatus
  is_draft: boolean
  result_summary: string
  items: EvaluatedConditionItem[]
  missing_fields: string[]
  conflicts: ConflictDetail[]
  advisory_notes: AdvisoryNoteOut[]
  recommended_items: RecommendedActionItem[]
  sources: RuleSourceSpec[]
  normalized_input: Record<string, unknown>
  disclaimer: string
}

export interface EvaluationSummaryItem {
  id: number
  rule_id: number | null
  rule_key: string
  revision: number
  title: string
  scenario: RuleScenario
  qa_record_id: number | null
  overall_status: OverallStatus
  is_draft: boolean
  result_summary: string
  source_changed: boolean
  source_change_reasons: string[]
  disclaimer: string
  created_at: string
}

export interface EvaluationDetailResponse {
  id: number
  rule_id: number | null
  rule_key: string
  revision: number
  title: string
  scenario: RuleScenario
  process_id: number | null
  qa_record_id: number | null
  input_json: Record<string, unknown>
  overall_status: OverallStatus
  is_draft: boolean
  result_summary: string
  items: EvaluatedConditionItem[]
  missing_fields: string[]
  conflicts: ConflictDetail[]
  advisory_notes: AdvisoryNoteOut[]
  recommended_items: RecommendedActionItem[]
  sources: RuleSourceSpec[]
  source_changed: boolean
  source_change_reasons: string[]
  source_change_notice: string | null
  disclaimer: string
  created_at: string
}

export interface AdminRuleItem {
  id: number
  rule_key: string
  revision: number
  title: string
  scenario: AdminRuleScenario
  subject_scope: Record<string, unknown>
  input_schema_json: Record<string, unknown>
  expression_json: Record<string, unknown>
  sources_json: Array<Record<string, unknown>>
  actions_json: Record<string, unknown>
  process_id: number | null
  status: AdminRuleStatus
  review_note: string | null
  source_check_ok: boolean
  source_check_reasons: string[]
  created_by: number | null
  updated_by: number | null
  created_at: string
  updated_at: string
}

export interface AdminRuleCreatePayload {
  base_rule_id?: number
  rule_key?: string
  title?: string
  scenario?: AdminRuleScenario
  subject_scope?: Record<string, unknown>
  input_schema_json?: Record<string, unknown>
  expression_json?: Record<string, unknown>
  sources_json?: Array<Record<string, unknown>>
  actions_json?: Record<string, unknown>
  process_id?: number | null
}

export interface AdminRuleUpdatePayload {
  title?: string
  scenario?: AdminRuleScenario
  subject_scope?: Record<string, unknown>
  input_schema_json?: Record<string, unknown>
  expression_json?: Record<string, unknown>
  sources_json?: Array<Record<string, unknown>>
  actions_json?: Record<string, unknown>
  process_id?: number | null
  review_note?: string | null
}

export interface AdminRuleValidateResponse {
  rule_id: number
  definition_ok: boolean
  definition_errors: string[]
  sources_ok: boolean
  source_reasons: string[]
  source_details: Array<Record<string, unknown>>
  sample_preview: AssistancePreviewResponse | null
}

export interface AdminSourceRecheckFlaggedItem {
  rule_id: number
  rule_key: string
  revision: number
  title: string
  reasons: string[]
}

export interface AdminSourceRecheckResponse {
  checked_count: number
  ok_count: number
  flagged_count: number
  flagged_rules: AdminSourceRecheckFlaggedItem[]
}

export const SCENARIO_LABELS: Record<RuleScenario, string> = {
  defer_exam: '缓考申请',
  makeup_exam: '补考资格',
  scholarship: '优秀学生奖学金',
  work_study: '勤工助学',
  discipline_appeal: '违纪申诉',
  study_suspension: '休学办理',
  resume_study: '复学办理',
  major_transfer: '转专业与准入',
}

export const ADMIN_RULE_STATUS_LABELS: Record<AdminRuleStatus, string> = {
  draft: '草稿',
  active: '生效中',
  archived: '已停用',
  needs_review: '待复核',
}

export function isFieldVisible(
  predicates: VisibilityPredicate[] | undefined,
  inputs: Record<string, unknown>,
): boolean {
  if (!predicates?.length) {
    return true
  }
  for (const pred of predicates) {
    const actual = inputs[pred.field]
    if (actual === null || actual === undefined || actual === '') {
      return false
    }
    if (pred.op === 'eq' && actual !== pred.value) {
      return false
    }
    if (pred.op === 'neq' && actual === pred.value) {
      return false
    }
    if (pred.op === 'in') {
      if (!Array.isArray(pred.value) || !pred.value.includes(actual)) {
        return false
      }
    }
  }
  return true
}

export async function listAssistanceScenarios(): Promise<ScenarioCatalogItem[]> {
  const { data } = await http.get<ScenarioCatalogItem[]>('/assistance/scenarios')
  return data
}

export async function getScenarioSchema(
  ruleKey: string,
): Promise<ScenarioSchemaResponse> {
  const { data } = await http.get<ScenarioSchemaResponse>(
    `/assistance/scenarios/${encodeURIComponent(ruleKey)}/schema`,
  )
  return data
}

export async function previewAssistance(
  ruleKey: string,
  inputs: Record<string, unknown>,
): Promise<AssistancePreviewResponse> {
  const { data } = await http.post<AssistancePreviewResponse>('/assistance/preview', {
    rule_key: ruleKey,
    inputs,
  })
  return data
}

export async function saveEvaluation(payload: {
  rule_key: string
  inputs: Record<string, unknown>
  qa_record_id?: number | null
  task_id?: number | null
}): Promise<EvaluationDetailResponse> {
  const { data } = await http.post<EvaluationDetailResponse>('/assistance/evaluations', {
    rule_key: payload.rule_key,
    inputs: payload.inputs,
    ...(payload.qa_record_id ? { qa_record_id: payload.qa_record_id } : {}),
    ...(payload.task_id ? { task_id: payload.task_id } : {}),
  })
  return data
}

export async function listEvaluations(): Promise<EvaluationSummaryItem[]> {
  const { data } = await http.get<EvaluationSummaryItem[]>('/assistance/evaluations')
  return data
}

export async function getEvaluation(
  evaluationId: number,
): Promise<EvaluationDetailResponse> {
  const { data } = await http.get<EvaluationDetailResponse>(
    `/assistance/evaluations/${evaluationId}`,
  )
  return data
}

export async function deleteEvaluation(evaluationId: number): Promise<void> {
  await http.delete(`/assistance/evaluations/${evaluationId}`)
}

export async function listAdminRules(params?: {
  scenario?: AdminRuleScenario
  status?: AdminRuleStatus
  rule_key?: string
}): Promise<AdminRuleItem[]> {
  const { data } = await http.get<AdminRuleItem[]>('/admin/assistance/rules', {
    params,
  })
  return data
}

export async function createOrCloneAdminRule(
  payload: AdminRuleCreatePayload,
): Promise<AdminRuleItem> {
  const { data } = await http.post<AdminRuleItem>('/admin/assistance/rules', payload)
  return data
}

export async function updateAdminRule(
  ruleId: number,
  payload: AdminRuleUpdatePayload,
): Promise<AdminRuleItem> {
  const { data } = await http.patch<AdminRuleItem>(
    `/admin/assistance/rules/${ruleId}`,
    payload,
  )
  return data
}

export async function validateAdminRule(
  ruleId: number,
  sampleInputs?: Record<string, unknown> | null,
): Promise<AdminRuleValidateResponse> {
  const { data } = await http.post<AdminRuleValidateResponse>(
    `/admin/assistance/rules/${ruleId}/validate`,
    sampleInputs !== undefined && sampleInputs !== null
      ? { sample_inputs: sampleInputs }
      : {},
  )
  return data
}

export async function publishAdminRule(ruleId: number): Promise<AdminRuleItem> {
  const { data } = await http.post<AdminRuleItem>(
    `/admin/assistance/rules/${ruleId}/publish`,
  )
  return data
}

export async function enableAdminRule(ruleId: number): Promise<AdminRuleItem> {
  const { data } = await http.post<AdminRuleItem>(
    `/admin/assistance/rules/${ruleId}/enable`,
  )
  return data
}

export async function archiveAdminRule(ruleId: number): Promise<AdminRuleItem> {
  const { data } = await http.post<AdminRuleItem>(
    `/admin/assistance/rules/${ruleId}/archive`,
  )
  return data
}

export async function deleteAdminRule(ruleId: number): Promise<void> {
  await http.delete(`/admin/assistance/rules/${ruleId}`)
}

export async function recheckAdminSources(): Promise<AdminSourceRecheckResponse> {
  const { data } = await http.post<AdminSourceRecheckResponse>(
    '/admin/assistance/recheck-sources',
  )
  return data
}
