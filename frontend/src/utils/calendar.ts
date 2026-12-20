export interface CalendarMilestone {
  label: string
  detail: string
}

export interface CalendarHoliday {
  month: string
  name: string
  date: string
}

export interface TeachingScheduleItem {
  label: string
  time: string
}

export interface TeachingScheduleGroup {
  period: string
  items: TeachingScheduleItem[]
}

export interface CalendarSemester {
  title: string
  subheading: string
  milestones: CalendarMilestone[]
  holidays: CalendarHoliday[]
  holidayNote: string
  schedules: TeachingScheduleGroup[]
}

export interface ParsedCalendar {
  title: string
  yearRange: string
  semesters: CalendarSemester[]
}

type SectionMode = 'none' | 'milestones' | 'holidays' | 'schedule'

const SEMESTER_HEADING_RE = /^第([一二三四五六七八九十\d]+)学期$/
const MILESTONE_HEADING_RE = /^(?:第.+学期)?关键事项\s*[：:]?$/
const HOLIDAY_HEADING_RE = /^(?:第.+学期)?(?:日历)?节假日标注\s*[：:]?$/
const SCHEDULE_HEADING_RE = /^教学作息表\s*[：:]?$/
const HOLIDAY_NOTE_RE = /^法定节假日\s*[：:]\s*(.+)$/
const SEMESTER_SUBHEADING_RE = /^标题\s*[：:]\s*(.+)$/
const LABEL_VALUE_RE = /^([^：:]+?)\s*[：:]\s*(.+)$/
const PERIOD_RE = /^(上午|下午|晚上)\s*[：:]?$/
const YEAR_RANGE_RE = /(20\d{2})\s*[-–—~至]\s*(20\d{2})/

function normalizeHoliday(value: string): CalendarHoliday {
  const match = value.match(/^(.+?)\s*[（(](.+?)[）)]\s*$/)
  if (match) {
    return {
      month: '',
      name: (match[1] ?? '').trim(),
      date: (match[2] ?? '').trim(),
    }
  }
  return { month: '', name: value.trim(), date: '' }
}

function createSemester(title: string): CalendarSemester {
  return {
    title,
    subheading: '',
    milestones: [],
    holidays: [],
    holidayNote: '',
    schedules: [],
  }
}

function ensureScheduleGroup(semester: CalendarSemester, period: string): TeachingScheduleGroup {
  let group = semester.schedules.find((item) => item.period === period)
  if (!group) {
    group = { period, items: [] }
    semester.schedules.push(group)
  }
  return group
}

/**
 * 解析校历转写正文（分学期关键事项、节假日标注与教学作息表）。
 * 只要无法识别出任何有效学期内容即返回 null，交由调用方降级渲染原文。
 */
export function parseCalendarContent(content: string): ParsedCalendar | null {
  const normalized = content
    .replace(/\r\n?/g, '\n')
    .replace(/[​-‍﻿]/g, '')
  const lines = normalized
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  if (!lines.length) {
    return null
  }

  const firstLine = lines[0] ?? ''
  const title = SEMESTER_HEADING_RE.test(firstLine) ? '' : firstLine
  const yearMatch = normalized.match(YEAR_RANGE_RE)

  const semesters: CalendarSemester[] = []
  let current: CalendarSemester | null = null
  let mode: SectionMode = 'none'
  let currentPeriod = ''
  let pendingMilestone = ''

  function flushPendingMilestone(): void {
    if (!pendingMilestone || !current) {
      pendingMilestone = ''
      return
    }
    current.milestones.push({ label: pendingMilestone, detail: '' })
    pendingMilestone = ''
  }

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index] ?? ''
    if (index === 0 && line === title) {
      continue
    }
    const semesterMatch = line.match(SEMESTER_HEADING_RE)
    if (semesterMatch) {
      flushPendingMilestone()
      const rawNumber = semesterMatch[1] ?? ''
      current = createSemester(`第${rawNumber}学期`)
      semesters.push(current)
      mode = 'none'
      currentPeriod = ''
      continue
    }
    if (!current) {
      continue
    }
    if (MILESTONE_HEADING_RE.test(line)) {
      flushPendingMilestone()
      mode = 'milestones'
      continue
    }
    if (HOLIDAY_HEADING_RE.test(line)) {
      flushPendingMilestone()
      mode = 'holidays'
      continue
    }
    if (SCHEDULE_HEADING_RE.test(line)) {
      flushPendingMilestone()
      mode = 'schedule'
      currentPeriod = ''
      continue
    }
    const holidayNoteMatch = line.match(HOLIDAY_NOTE_RE)
    if (holidayNoteMatch) {
      current.holidayNote = (holidayNoteMatch[1] ?? '').trim()
      continue
    }
    const subheadingMatch = line.match(SEMESTER_SUBHEADING_RE)
    if (subheadingMatch) {
      current.subheading = (subheadingMatch[1] ?? '').trim()
      continue
    }

    if (mode === 'milestones') {
      const labelMatch = line.match(/^时间\s*[：:]\s*(.+)$/)
      if (labelMatch) {
        flushPendingMilestone()
        pendingMilestone = (labelMatch[1] ?? '').trim()
        continue
      }
      const detailMatch = line.match(/^事项\s*[：:]\s*(.+)$/)
      if (detailMatch) {
        current.milestones.push({
          label: pendingMilestone,
          detail: (detailMatch[1] ?? '').trim(),
        })
        pendingMilestone = ''
        continue
      }
      continue
    }

    if (mode === 'holidays') {
      const holidayMatch = line.match(LABEL_VALUE_RE)
      if (!holidayMatch) {
        continue
      }
      const rawMonth = (holidayMatch[1] ?? '').trim()
      const monthNumber = Number.parseInt(rawMonth.replace(/月$/, ''), 10)
      const month = Number.isFinite(monthNumber) ? `${monthNumber}月` : rawMonth
      const holiday = normalizeHoliday((holidayMatch[2] ?? '').trim())
      current.holidays.push({ ...holiday, month })
      continue
    }

    if (mode === 'schedule') {
      if (PERIOD_RE.test(line)) {
        currentPeriod = line.replace(/[：:]\s*$/, '').trim()
        ensureScheduleGroup(current, currentPeriod)
        continue
      }
      const scheduleMatch = line.match(LABEL_VALUE_RE)
      if (scheduleMatch) {
        const group = ensureScheduleGroup(current, currentPeriod || '作息')
        group.items.push({
          label: (scheduleMatch[1] ?? '').trim(),
          time: (scheduleMatch[2] ?? '').trim(),
        })
      }
    }
  }
  flushPendingMilestone()

  const parsedSemesters = semesters.filter((semester) => {
    const hasSchedule = semester.schedules.some((group) => group.items.length > 0)
    return (
      semester.milestones.length > 0 ||
      semester.holidays.length > 0 ||
      hasSchedule
    )
  })
  if (!parsedSemesters.length) {
    return null
  }
  return {
    title,
    yearRange: yearMatch ? `${yearMatch[1]}–${yearMatch[2]}` : '',
    semesters: parsedSemesters,
  }
}

/** 9 月–次年 1 月默认第一学期，2 月–8 月默认第二学期。 */
export function defaultSemesterIndex(
  semesters: CalendarSemester[],
  now: Date = new Date(),
): number {
  if (!semesters.length) {
    return 0
  }
  const month = now.getMonth() + 1
  const preferFirst = month >= 9 || month === 1
  const target = preferFirst ? '第一学期' : '第二学期'
  const matched = semesters.findIndex((semester) => semester.title.includes(target))
  if (matched >= 0) {
    return matched
  }
  return preferFirst ? 0 : Math.min(1, semesters.length - 1)
}
