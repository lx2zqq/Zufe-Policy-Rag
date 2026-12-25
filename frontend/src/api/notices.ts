import http from './http'
import type { SourcePortal } from './policies'
import type { PageQuery, PaginatedResponse } from './types'

export type NoticeType = 'notice' | 'guide' | 'calendar'
export type NoticeSourcePortal = SourcePortal
export type { SourcePortal }
export type NoticeSortBy = 'publish_date' | 'fetched_at'

export interface NoticeAttachment {
  name: string
  url: string
}

export type NoticeAttachmentLink = string | NoticeAttachment

export interface NoticeListItem {
  id: number
  title: string
  source_portal: NoticeSourcePortal
  notice_type: NoticeType
  source_url: string
  publish_date: string | null
  fetched_at: string
  content: string | null
  attachment_links: NoticeAttachmentLink[]
  academic_year?: string | null
  is_expired: boolean
  is_pinned: boolean
  keep_forever: boolean
}

export interface NoticeListQuery extends PageQuery {
  notice_type?: NoticeType
  exclude_calendar?: boolean
  only_active?: boolean
  semester_only?: boolean
  expired_only?: boolean
  academic_year?: string
  source_portal?: NoticeSourcePortal
  keyword?: string
  locate_notice_id?: number
  sort_by?: NoticeSortBy
}

export interface NoticeListResponse extends PaginatedResponse<NoticeListItem> {
  semester_start_date?: string | null
  current_academic_year?: string | null
}

export async function listNotices(query: NoticeListQuery = {}): Promise<NoticeListResponse> {
  const { data } = await http.get<NoticeListResponse>('/notices', { params: query })
  return data
}
