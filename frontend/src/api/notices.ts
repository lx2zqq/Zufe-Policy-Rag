import http from './http'
import type { PageQuery, PaginatedResponse } from './types'

export type NoticeType = 'notice' | 'guide' | 'calendar'
export type NoticeSourcePortal = 'xsgl' | 'jwc'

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
  is_expired: boolean
}

export interface NoticeListQuery extends PageQuery {
  notice_type?: NoticeType
  exclude_calendar?: boolean
  only_active?: boolean
  source_portal?: NoticeSourcePortal
  keyword?: string
}

export type NoticeListResponse = PaginatedResponse<NoticeListItem>

export async function listNotices(query: NoticeListQuery = {}): Promise<NoticeListResponse> {
  const { data } = await http.get<NoticeListResponse>('/notices', { params: query })
  return data
}
