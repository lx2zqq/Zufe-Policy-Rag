import http from './http'

export type Rating = 'helpful' | 'unhelpful'
export type IssueTag =
  | 'wrong_version'
  | 'missing_citation'
  | 'outdated_notice'
  | 'hallucination'
  | 'other'
export type AdminStatus = 'pending' | 'reviewed' | 'resolved'

export interface FeedbackCreate {
  qa_record_id: number
  rating: Rating
  issue_tag?: IssueTag | null
  comment?: string | null
}

export interface FeedbackResponse {
  id: number
  qa_record_id: number
  user_id: number | null
  rating: Rating
  issue_tag: IssueTag | null
  comment: string | null
  admin_status: AdminStatus
  admin_note: string | null
  created_at: string
}

export async function createFeedback(payload: FeedbackCreate): Promise<FeedbackResponse> {
  const { data } = await http.post<FeedbackResponse>('/feedback', payload)
  return data
}
