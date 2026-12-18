import http from './http'
import type { PageQuery, PaginatedResponse } from './types'

export type PolicyStatus = 'effective' | 'repealed' | 'pending_review'
// 四渠道统一来源；政策与通知共用同一套取值。
export type SourcePortal = 'open' | 'zufe' | 'xsgl' | 'jwc'
export type PolicySourcePortal = SourcePortal
export type RelationType = 'repeals' | 'amends' | 'supersedes'

export interface PolicyListItem {
  id: number
  title: string
  doc_number: string | null
  source_portal: PolicySourcePortal
  category: string | null
  source_url: string | null
  attachment_url: string | null
  issue_date: string | null
  effective_date: string | null
  status: PolicyStatus
  applicable_grades: string[]
  applicable_student_types: string[]
  created_at: string
}

export interface PolicyListQuery extends PageQuery {
  category?: string
  uncategorized?: boolean
  status?: PolicyStatus
  source_portal?: PolicySourcePortal
  keyword?: string
  locate_doc_id?: number
}

export type PolicyListResponse = PaginatedResponse<PolicyListItem>

export interface PolicyChunkItem {
  id: number
  clause_number: string | null
  section_title: string | null
  content: string
  token_count: number | null
  chunk_index: number
  metadata: Record<string, unknown>
}

export interface PolicyRelationLink {
  id: number
  relation_type: RelationType
  new_doc_id: number
  new_title: string
  new_doc_number: string | null
  old_doc_id: number
  old_title: string
  old_doc_number: string | null
  evidence_clause: string | null
}

export interface PolicyDetailResponse {
  document: PolicyListItem
  chunks: PolicyChunkItem[]
  relations: PolicyRelationLink[]
  version_chain: PolicyListItem[]
}

export interface ClauseDiffItem {
  clause_number: string | null
  section_title: string | null
  old_content: string | null
  new_content: string | null
  similarity: number | null
}

export interface PolicyCompareResponse {
  old_document: PolicyListItem
  new_document: PolicyListItem
  relations: PolicyRelationLink[]
  added: ClauseDiffItem[]
  removed: ClauseDiffItem[]
  changed: ClauseDiffItem[]
  unchanged_count: number
  old_clause_count: number
  new_clause_count: number
}

export interface PolicyMetaResponse {
  categories: string[]
  compare_pairs: PolicyRelationLink[]
}

export async function listPolicies(query: PolicyListQuery = {}): Promise<PolicyListResponse> {
  const { data } = await http.get<PolicyListResponse>('/policies', { params: query })
  return data
}

export async function getPolicyMeta(): Promise<PolicyMetaResponse> {
  const { data } = await http.get<PolicyMetaResponse>('/policies/meta')
  return data
}

export async function getPolicy(docId: number): Promise<PolicyDetailResponse> {
  const { data } = await http.get<PolicyDetailResponse>(`/policies/${docId}`)
  return data
}

export async function comparePolicies(
  oldDocId: number,
  newDocId: number,
): Promise<PolicyCompareResponse> {
  const { data } = await http.get<PolicyCompareResponse>('/policies/compare', {
    params: { old_doc_id: oldDocId, new_doc_id: newDocId },
  })
  return data
}
