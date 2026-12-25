import http from './http'
import type { AdminStatus, IssueTag, Rating } from './feedback'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeSourcePortal,
  NoticeType,
} from './notices'
import type { ProcessChecklistItem, ProcessStepsMode } from './processes'
import type {
  PolicyListItem,
  PolicyRelationLink,
  PolicySourcePortal,
  PolicyStatus,
  RelationType,
} from './policies'
import type {
  Bm25Health,
  PageQuery,
  PaginatedResponse,
  User,
  UserRole,
} from './types'

export interface PolicyUploadMetadata {
  title?: string | null
  doc_number?: string | null
  category?: string | null
  source_portal: PolicySourcePortal
  source_url?: string | null
  attachment_url?: string | null
  issue_date?: string | null
  effective_date?: string | null
  status?: PolicyStatus | null
  applicable_grades?: string[] | null
  applicable_student_types?: string[] | null
}

export interface PolicyChunkPreview {
  clause_number: string | null
  section_title: string | null
  content: string
  token_count: number
  chunk_index: number
}

export interface PolicyUploadResponse {
  document: PolicyListItem
  created: boolean
  status: PolicyStatus
  review_reasons: string[]
  warnings: string[]
  chunk_count: number
  preview: PolicyChunkPreview[]
  embedded_chunks?: number
}

export interface PolicyUpdateRequest {
  title?: string
  doc_number?: string | null
  category?: string | null
  source_portal?: PolicySourcePortal
  source_url?: string | null
  attachment_url?: string | null
  issue_date?: string | null
  effective_date?: string | null
  status?: PolicyStatus
  applicable_grades?: string[]
  applicable_student_types?: string[]
}

export interface PolicyMutationResponse {
  document: PolicyListItem
  chunk_count: number
  message: string
}

export interface PolicyToNoticeRequest {
  notice_type?: NoticeType
  source_portal?: NoticeSourcePortal | null
  source_url?: string | null
  is_pinned?: boolean
  keep_forever?: boolean
}

export interface NoticeToPolicyRequest {
  source_portal?: PolicySourcePortal | null
  category?: string | null
  status?: PolicyStatus | null
  applicable_grades?: string[] | null
}

export interface ContentConversionResponse {
  source_kind: 'policy' | 'notice'
  target_kind: 'notice' | 'policy'
  notice: NoticeListItem | null
  document: PolicyListItem | null
  chunk_count: number
  source_portal: string
  migrated_checklists: number[]
  message: string
  warnings: string[]
}

export interface PolicyRechunkRequest {
  policy_id?: number | null
}

export interface PolicyRechunkResponse {
  policy_ids: number[]
  chunk_count: number
  embedded_chunks: number
  message: string
  warnings: string[]
}

export interface PolicyRelationRequest {
  new_doc_id: number
  old_doc_id: number
  relation_type: RelationType
  evidence_clause?: string | null
}

export interface PolicyRelationResponse {
  relation: PolicyRelationLink
  old_status: string
  new_status: string
  message: string
}

export interface PolicyRelationAdminItem {
  id: number
  relation_type: RelationType
  evidence_clause: string | null
  new_doc_id: number
  new_title: string
  new_doc_number: string | null
  new_status: PolicyStatus
  new_issue_date: string | null
  old_doc_id: number
  old_title: string
  old_doc_number: string | null
  old_status: PolicyStatus
  old_issue_date: string | null
  created_at: string
}

export interface PolicyRelationListQuery extends PageQuery {
  keyword?: string
}

export interface PolicyRelationListResponse {
  items: PolicyRelationAdminItem[]
  total: number
  page: number
  page_size: number
  pages: number
}

export interface IndexRebuildRequest {
  batch_size?: number
  force?: boolean
}

export interface IndexRebuildResponse {
  embedded_policy_chunks: number
  embedded_notices: number
  skipped_empty: number
  failed: number
  prompt_tokens: number
  elapsed_seconds: number
  bm25: Bm25Health
  errors: string[]
}

export interface NoticeRefreshRequest {
  mode: 'smoke' | 'full'
}

export interface NoticeRefreshResponse {
  mode: 'smoke' | 'full'
  notices_new: number
  notices_updated: number
  notices_skipped: number
  notices_failed: number
  total_notices: number
  elapsed_seconds: number
  bm25: Bm25Health
  log_tail: string | null
}

export type NoticeSyncMode = 'incremental' | 'full_semester'
export type NoticeSyncTrigger = 'scheduled' | 'startup' | 'manual'
export type NoticeSyncPortal = 'jwc' | 'xsgl'

export interface NoticeSyncRequest {
  mode?: NoticeSyncMode
  since_days?: number
}

export interface NoticeSyncSourcesPayload {
  enabled_portals: NoticeSyncPortal[]
}

export interface NoticeSyncChangeItem {
  id: number
  title: string
  source_portal: NoticeSourcePortal
  notice_type: NoticeType
  publish_date: string | null
  is_expired: boolean
  source_url: string
}

export interface NoticeSyncRunItem {
  ran_at: string
  trigger: NoticeSyncTrigger
  mode: string
  added_count: number
  updated_count: number
  image_updated_count: number
  elapsed_seconds: number
  status: 'success' | 'failed'
  error: string | null
  added_items: NoticeSyncChangeItem[]
  updated_items: NoticeSyncChangeItem[]
}

export interface NoticeSyncStatusResponse {
  last_sync_at: string | null
  last_success_date: string | null
  added_count: number
  updated_count: number
  auth_expired: boolean
  auth_message: string | null
  last_error: string | null
  last_mode: string | null
  last_elapsed_seconds: number
  sync_hour: number
  next_scheduled_at: string | null
  last_trigger: NoticeSyncTrigger | null
  last_scheduled_at: string | null
  last_scheduled_status: 'success' | 'failed' | null
  last_scheduled_error: string | null
  enabled_portals: NoticeSyncPortal[]
  recent_runs: NoticeSyncRunItem[]
  running: boolean
  auth_state_exists: boolean
  semester_start_date: string | null
  current_academic_year?: string | null
  sync_enabled: boolean
  message: string | null
  warnings: string[]
}

export interface NoticeImageParseResponse {
  notice: NoticeListItem
  updated: boolean
  message: string
  warnings: string[]
}

export interface NoticeCreateRequest {
  title: string
  notice_type?: Exclude<NoticeType, 'guide'>
  source_portal?: Exclude<NoticeSourcePortal, 'open'>
  source_url: string
  publish_date?: string | null
  content?: string | null
  attachment_links?: NoticeAttachmentLink[]
  is_expired?: boolean
  is_pinned?: boolean
  keep_forever?: boolean
}

export interface NoticeUpdateRequest {
  title?: string
  notice_type?: NoticeType
  source_portal?: NoticeSourcePortal
  source_url?: string
  publish_date?: string | null
  content?: string | null
  attachment_links?: NoticeAttachmentLink[]
  is_expired?: boolean
  is_pinned?: boolean
  keep_forever?: boolean
}

export interface NoticeUpdateResponse {
  notice: NoticeListItem
  embedding_cleared: boolean
  message: string
  warnings?: string[]
}

export interface NoticeSemesterRolloverRequest {
  dry_run?: boolean
  current_semester_start?: string | null
  archive_before?: string | null
  academic_year?: string | null
  archive_only?: boolean
  only_current_semester?: boolean
}

export interface NoticeSemesterRolloverResponse {
  dry_run: boolean
  current_semester_start: string
  archive_before: string | null
  target_academic_year?: string | null
  archive_count: number
  delete_count: number
  deleted_chunk_count: number
  skipped_pinned_count: number
  skipped_referenced_count: number
  protected_count: number
  archived_titles: string[]
  deleted_titles: string[]
  referenced_titles: string[]
  pinned_titles: string[]
  warnings: string[]
  bm25: Bm25Health | null
  message: string | null
}

export interface AdminFeedbackItem {
  id: number
  qa_record_id: number
  user_id: number | null
  username: string | null
  rating: Rating
  issue_tag: IssueTag | null
  comment: string | null
  admin_status: AdminStatus
  admin_note: string | null
  created_at: string
  question: string | null
  answer: string | null
}

export interface AdminFeedbackListQuery extends PageQuery {
  admin_status?: AdminStatus
}

export type AdminFeedbackListResponse = PaginatedResponse<AdminFeedbackItem>

export interface AdminFeedbackUpdate {
  admin_status?: AdminStatus
  admin_note?: string | null
}

export interface AdminFeedbackResponse {
  feedback: AdminFeedbackItem
  message: string
}

export interface ProcessChecklistCreatePayload {
  process_name: string
  category?: string | null
  steps?: string[] | null
  steps_mode?: ProcessStepsMode | null
  materials?: string | null
  location?: string | null
  deadline?: string | null
  basis_clauses?: string | null
  source_doc_ids?: number[]
  source_notice_ids?: number[]
}

export type ProcessChecklistUpdatePayload = Partial<ProcessChecklistCreatePayload>

export interface AdminUserItem extends User {
  session_count: number
  qa_count: number
}

export interface AdminUserListQuery extends PageQuery {
  q?: string
  role?: UserRole
}

export type AdminUserListResponse = PaginatedResponse<AdminUserItem>

export interface AdminUserUpdate {
  role?: UserRole
  grade?: string | null
  student_type?: string
  is_active?: boolean
}

export interface AdminUserResponse {
  user: AdminUserItem
  message: string
}

export interface AdminPasswordResetResponse {
  user_id: number
  message: string
}

export interface ZufeAuthSessionPayload {
  cookie_header?: string
  storage_state?: Record<string, unknown> | string
}

export interface HealthReportResponse {
  generated_at: string
  pending_review_documents: number
  repealed_documents: number
  expired_notices: number
  missing_policy_embeddings: number
  missing_notice_embeddings: number
  pending_feedbacks: number
  total_users: number
  active_users: number
  total_policy_chunks: number
  total_notices: number
  bm25: Bm25Health
  bm25_synced: boolean
}

export type ImportTarget = 'policy' | 'notice'

export interface ImportPreviewResponse {
  target: ImportTarget
  title: string | null
  doc_number: string | null
  notice_type: Exclude<NoticeType, 'guide'> | null
  source_portal: NoticeSourcePortal
  source_url: string | null
  attachment_url: string | null
  publish_date: string | null
  issue_date: string | null
  effective_date: string | null
  status: PolicyStatus | null
  applicable_grades: string[]
  applicable_student_types: string[]
  content: string
  attachment_links: NoticeAttachmentLink[]
  warnings: string[]
}

export async function previewImportUrl(
  url: string,
  target: ImportTarget,
): Promise<ImportPreviewResponse> {
  const { data } = await http.post<ImportPreviewResponse>(
    '/admin/import/preview-url',
    { url, target },
    { timeout: 60_000 },
  )
  return data
}

export async function previewImportFile(
  file: File,
  target: ImportTarget,
): Promise<ImportPreviewResponse> {
  const form = new FormData()
  form.append('file', file)
  form.append('target', target)
  const { data } = await http.post<ImportPreviewResponse>(
    '/admin/import/preview-file',
    form,
    { timeout: 60_000 },
  )
  return data
}

export async function uploadPolicy(
  file: File,
  metadata: PolicyUploadMetadata,
): Promise<PolicyUploadResponse> {
  const form = new FormData()
  form.append('file', file)
  form.append('metadata', JSON.stringify(metadata))
  const { data } = await http.post<PolicyUploadResponse>('/admin/policies/upload', form, {
    timeout: 120_000,
  })
  return data
}

export async function patchPolicy(
  docId: number,
  payload: PolicyUpdateRequest,
): Promise<PolicyMutationResponse> {
  const { data } = await http.patch<PolicyMutationResponse>(`/admin/policies/${docId}`, payload)
  return data
}

export async function deletePolicy(docId: number): Promise<void> {
  await http.delete(`/admin/policies/${docId}`)
}

export async function convertPolicyToNotice(
  policyId: number,
  payload: PolicyToNoticeRequest = {},
): Promise<ContentConversionResponse> {
  const { data } = await http.post<ContentConversionResponse>(
    `/admin/policies/${policyId}/convert-to-notice`,
    payload,
    { timeout: 300_000 },
  )
  return data
}

export async function convertNoticeToPolicy(
  noticeId: number,
  payload: NoticeToPolicyRequest = {},
): Promise<ContentConversionResponse> {
  const { data } = await http.post<ContentConversionResponse>(
    `/admin/notices/${noticeId}/convert-to-policy`,
    payload,
    { timeout: 300_000 },
  )
  return data
}

export async function rechunkPolicy(
  payload: PolicyRechunkRequest = {},
): Promise<PolicyRechunkResponse> {
  const { data } = await http.post<PolicyRechunkResponse>(
    '/admin/policies/rechunk',
    payload,
    { timeout: 300_000 },
  )
  return data
}

export async function createProcess(
  payload: ProcessChecklistCreatePayload,
): Promise<ProcessChecklistItem> {
  const { data } = await http.post<ProcessChecklistItem>('/admin/processes', payload)
  return data
}

export async function updateProcess(
  processId: number,
  payload: ProcessChecklistUpdatePayload,
): Promise<ProcessChecklistItem> {
  const { data } = await http.patch<ProcessChecklistItem>(
    `/admin/processes/${processId}`,
    payload,
  )
  return data
}

export async function deleteProcess(processId: number): Promise<void> {
  await http.delete(`/admin/processes/${processId}`)
}

export async function createPolicyRelation(
  payload: PolicyRelationRequest,
): Promise<PolicyRelationResponse> {
  const { data } = await http.post<PolicyRelationResponse>('/admin/policy-relations', payload)
  return data
}

export async function listPolicyRelations(
  query: PolicyRelationListQuery = {},
): Promise<PolicyRelationListResponse> {
  const { data } = await http.get<PolicyRelationListResponse>('/admin/policy-relations', {
    params: query,
  })
  return data
}

export async function deletePolicyRelation(relationId: number): Promise<void> {
  await http.delete(`/admin/policy-relations/${relationId}`)
}

export async function rebuildIndex(
  payload: IndexRebuildRequest = {},
): Promise<IndexRebuildResponse> {
  const { data } = await http.post<IndexRebuildResponse>('/admin/index/rebuild', payload, {
    timeout: 300_000,
  })
  return data
}

export async function refreshNotices(
  payload: NoticeRefreshRequest = { mode: 'smoke' },
): Promise<NoticeRefreshResponse> {
  const { data } = await http.post<NoticeRefreshResponse>('/admin/notices/refresh', payload, {
    timeout: 300_000,
  })
  return data
}

export async function fetchNoticeSyncStatus(): Promise<NoticeSyncStatusResponse> {
  const { data } = await http.get<NoticeSyncStatusResponse>('/admin/notices/sync-status')
  return data
}

export async function syncNotices(
  payload: NoticeSyncRequest = { mode: 'incremental', since_days: 2 },
): Promise<NoticeSyncStatusResponse> {
  const { data } = await http.post<NoticeSyncStatusResponse>('/admin/notices/sync', payload, {
    timeout: 900_000,
  })
  return data
}

export async function updateNoticeSyncSources(
  payload: NoticeSyncSourcesPayload,
): Promise<NoticeSyncStatusResponse> {
  const { data } = await http.patch<NoticeSyncStatusResponse>(
    '/admin/notices/sync-sources',
    payload,
  )
  return data
}

export async function createNotice(
  payload: NoticeCreateRequest,
): Promise<NoticeUpdateResponse> {
  const { data } = await http.post<NoticeUpdateResponse>('/admin/notices', payload, {
    timeout: 120_000,
  })
  return data
}

export async function patchNotice(
  noticeId: number,
  payload: NoticeUpdateRequest,
): Promise<NoticeUpdateResponse> {
  const { data } = await http.patch<NoticeUpdateResponse>(`/admin/notices/${noticeId}`, payload, {
    timeout: 120_000,
  })
  return data
}

export async function deleteNotice(noticeId: number): Promise<void> {
  await http.delete(`/admin/notices/${noticeId}`)
}

export async function parseNoticeImage(noticeId: number): Promise<NoticeImageParseResponse> {
  const { data } = await http.post<NoticeImageParseResponse>(
    `/admin/notices/${noticeId}/parse-image`,
    null,
    { timeout: 300_000 },
  )
  return data
}

export async function rolloverNotices(
  payload: NoticeSemesterRolloverRequest = { dry_run: true },
): Promise<NoticeSemesterRolloverResponse> {
  const { data } = await http.post<NoticeSemesterRolloverResponse>(
    '/admin/notices/semester-rollover',
    payload,
    { timeout: 300_000 },
  )
  return data
}

export async function listAdminFeedbacks(
  query: AdminFeedbackListQuery = {},
): Promise<AdminFeedbackListResponse> {
  const { data } = await http.get<AdminFeedbackListResponse>('/admin/feedbacks', {
    params: query,
  })
  return data
}

export async function updateAdminFeedback(
  feedbackId: number,
  payload: AdminFeedbackUpdate,
): Promise<AdminFeedbackResponse> {
  const { data } = await http.patch<AdminFeedbackResponse>(
    `/admin/feedbacks/${feedbackId}`,
    payload,
  )
  return data
}

export async function fetchAdminUsers(
  query: AdminUserListQuery = {},
): Promise<AdminUserListResponse> {
  const { data } = await http.get<AdminUserListResponse>('/admin/users', {
    params: query,
  })
  return data
}

export async function updateAdminUser(
  userId: number,
  payload: AdminUserUpdate,
): Promise<AdminUserResponse> {
  const { data } = await http.patch<AdminUserResponse>(`/admin/users/${userId}`, payload)
  return data
}

export async function resetAdminUserPassword(
  userId: number,
  newPassword: string,
): Promise<AdminPasswordResetResponse> {
  const { data } = await http.post<AdminPasswordResetResponse>(
    `/admin/users/${userId}/reset-password`,
    { new_password: newPassword },
  )
  return data
}

export async function updateZufeAuthSession(
  payload: ZufeAuthSessionPayload,
): Promise<NoticeSyncStatusResponse> {
  const { data } = await http.post<NoticeSyncStatusResponse>(
    '/admin/notices/auth-session',
    payload,
    { timeout: 60_000 },
  )
  return data
}

export async function fetchHealthReport(): Promise<HealthReportResponse> {
  const { data } = await http.get<HealthReportResponse>('/admin/health-report')
  return data
}
