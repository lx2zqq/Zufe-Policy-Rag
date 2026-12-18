import type { AdminStatus, IssueTag, Rating } from '@/api/feedback'
import { ApiRequestError } from '@/api/http'
import type { NoticeType } from '@/api/notices'
import type { PolicyStatus, RelationType, SourcePortal } from '@/api/policies'
import type { CitationSourceType } from '@/api/qa'

export const POLICY_STATUS_LABELS: Record<PolicyStatus, string> = {
  effective: '现行有效',
  repealed: '已废止',
  pending_review: '待核验',
}

export const INTERNAL_POLICY_CATEGORIES = new Set(['学生问答隔离'])

export function formatPolicyCategory(
  category?: string | null,
  isAdmin = false,
): string | null {
  const value = category?.trim()
  if (!value) {
    return null
  }
  if (!isAdmin && INTERNAL_POLICY_CATEGORIES.has(value)) {
    return null
  }
  return value
}

export const SOURCE_PORTAL_LABELS: Record<SourcePortal, string> = {
  open: '信息公开网',
  zufe: '学校官网',
  xsgl: '学生处',
  jwc: '教务处',
}

// 政策与通知共用同一套来源标签，保留通知侧别名减少调用方改动。
export const NOTICE_SOURCE_PORTAL_LABELS: Record<SourcePortal, string> = SOURCE_PORTAL_LABELS

export const SOURCE_PORTAL_OPTIONS: Array<{ value: SourcePortal; label: string }> = (
  Object.keys(SOURCE_PORTAL_LABELS) as SourcePortal[]
).map((value) => ({ value, label: SOURCE_PORTAL_LABELS[value] }))

export const NOTICE_TYPE_LABELS: Record<NoticeType, string> = {
  notice: '通知公告',
  guide: '办事指南',
  calendar: '校历',
}

export const RELATION_TYPE_LABELS: Record<RelationType, string> = {
  repeals: '废止',
  amends: '修订',
  supersedes: '替代',
}

export const CITATION_SOURCE_LABELS: Record<CitationSourceType, string> = {
  正式政策: '正式政策',
  时效通知: '时效通知',
  办事指南: '办事指南',
  校历: '校历',
}

export const ISSUE_TAG_LABELS: Record<IssueTag, string> = {
  wrong_version: '版本错误',
  missing_citation: '缺少引用',
  outdated_notice: '通知过时',
  hallucination: '内容编造',
  other: '其他问题',
}

export const ADMIN_STATUS_LABELS: Record<AdminStatus, string> = {
  pending: '待处理',
  reviewed: '已核验',
  resolved: '已解决',
}

export const RATING_LABELS: Record<Rating, string> = {
  helpful: '有用',
  unhelpful: '无用',
}

export const TOOL_LABELS: Record<string, string> = {
  search_policy: '检索政策',
  get_policy_clauses: '读取条款',
  compare_policy_versions: '版本对比',
  search_notices_and_calendar: '通知检索',
  get_process_checklist: '流程清单',
  ask_clarification: '发起追问',
}

export const STAGE_LABELS: Record<string, string> = {
  prepare: '准备',
  version: '版本解析',
  retrieval: '混合检索',
  citation_check: '引用校验',
  generate: '生成回答',
  agent_step: '检索步骤',
  fallback_to_g2: '回退基础检索',
  routing: '智能路由',
  fallback_suppressed: '检索回退',
}

const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/

export function formatGradeLabel(grade: string): string {
  const value = grade.trim()
  if (value === 'all') {
    return '全体年级'
  }
  const ranged = value.match(/^(\d{4})([+-])$/)
  if (ranged) {
    return `${ranged[1]}级${ranged[2] === '+' ? '及以后' : '及以前'}`
  }
  if (/^\d{4}$/.test(value)) {
    return `${value}级`
  }
  return value
}

export function formatApplicableGrades(grades: string[]): string {
  if (!grades.length) {
    return '未标注'
  }
  return grades.map(formatGradeLabel).filter(Boolean).join('、')
}

export function formatApplicableStudentTypes(types: string[]): string {
  if (!types.length) {
    return '未标注类别'
  }
  return types.map((type) => (type === 'all' ? '全体学生' : type)).join('、')
}

export function formatDate(value?: string | null): string {
  if (!value) {
    return '未标注'
  }
  if (DATE_ONLY_RE.test(value)) {
    return value
  }
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return value
  }
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(parsed)
}

export function formatDateTime(value?: string | null): string {
  if (!value) {
    return '未标注'
  }
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return value
  }
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(parsed)
}

export function formatRelativeTime(value: string): string {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return value
  }
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const target = parsed.getTime()
  if (target >= startOfToday) {
    return new Intl.DateTimeFormat('zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(parsed)
  }
  if (target >= startOfToday - 86_400_000) {
    return '昨天'
  }
  return formatDate(value)
}

export function dateGroupLabel(value: string): string {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return '更早'
  }
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  if (parsed.getTime() >= startOfToday) {
    return '今天'
  }
  if (parsed.getTime() >= startOfToday - 86_400_000) {
    return '昨天'
  }
  return '更早'
}

export function formatLatency(ms?: number | null): string {
  if (ms === null || ms === undefined) {
    return '—'
  }
  if (ms < 1000) {
    return `${ms} ms`
  }
  return `${(ms / 1000).toFixed(1)} s`
}

export function formatTokenCount(value?: number | null): string {
  if (value === null || value === undefined) {
    return '0'
  }
  return value.toLocaleString('zh-CN')
}

export function statusLabel(status: string): string {
  if (status === 'active') {
    return '有效'
  }
  if (status === 'expired') {
    return '已过期'
  }
  return POLICY_STATUS_LABELS[status as PolicyStatus] ?? status
}

export function statusToneClass(status: string): string {
  if (status === 'effective' || status === 'active') {
    return 'is-active'
  }
  if (status === 'pending_review') {
    return 'is-pending'
  }
  if (status === 'repealed') {
    return 'is-repealed'
  }
  if (status === 'expired') {
    return 'is-expired'
  }
  return 'is-neutral'
}

export function citationSourceClass(source: CitationSourceType): string {
  const mapping: Record<CitationSourceType, string> = {
    正式政策: 'is-policy',
    时效通知: 'is-notice',
    办事指南: 'is-guide',
    校历: 'is-calendar',
  }
  return mapping[source]
}

export function isMissingField(value?: string | null): boolean {
  const trimmed = value?.trim() ?? ''
  return !trimmed || trimmed.includes('未在公开材料中找到')
}

/**
 * 外链协议白名单：仅放行 http/https，阻断 javascript:、data: 等伪协议。
 * 非法或相对链接返回 null，由调用方降级为纯文本或隐藏。
 */
export function safeExternalUrl(raw?: string | null): string | null {
  const value = raw?.trim()
  if (!value) {
    return null
  }
  try {
    const parsed = new URL(value)
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href
    }
  } catch {
    // 相对地址或非法字符串一律拒绝。
  }
  return null
}

export function truncate(value: string, length: number): string {
  if (value.length <= length) {
    return value
  }
  return `${value.slice(0, length)}…`
}

interface FieldErrorEntry {
  loc?: unknown
  msg?: unknown
}

function formatDetailLocation(loc: unknown): string {
  if (!Array.isArray(loc)) {
    return ''
  }
  return loc
    .filter((part) => part !== 'body' && part !== 'query' && part !== 'path')
    .map((part) => String(part))
    .join('.')
}

function fieldErrorMessages(detail: unknown): string[] {
  if (!Array.isArray(detail)) {
    return []
  }
  return detail
    .map((entry) => {
      if (typeof entry === 'string') {
        return entry.trim()
      }
      if (!entry || typeof entry !== 'object') {
        return ''
      }
      const { loc, msg } = entry as FieldErrorEntry
      if (typeof msg !== 'string' || !msg.trim()) {
        return ''
      }
      const field = formatDetailLocation(loc)
      return field ? `${field}：${msg.trim()}` : msg.trim()
    })
    .filter(Boolean)
}

export function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiRequestError) {
    const fieldErrors = fieldErrorMessages(error.detail)
    if (fieldErrors.length) {
      const summary = fieldErrors.join('；')
      return error.message ? `${error.message}：${summary}` : summary
    }
  }
  return error instanceof Error && error.message ? error.message : fallback
}
