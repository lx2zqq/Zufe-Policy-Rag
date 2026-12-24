export const STUDENT_TYPE_OPTIONS = ['本科生', '硕士研究生', '博士研究生'] as const
export const GRADE_PATTERN = /^\d{4}$/
export const GRADE_MIN_YEAR = 2000
export const GRADE_FORMAT_ERROR = '请输入 4 位入学年份，例如 2022'

const GRADE_INPUT_PATTERN = /^(\d{4})\s*级?$/

export function maxGradeYear(referenceDate: Date = new Date()): number {
  return referenceDate.getFullYear() + 1
}

/**
 * 兼容用户输入 `2019` 或 `2019级`，去除空白与“级”后缀。
 */
export function normalizeGradeInput(raw?: string | null): string {
  const trimmed = (raw ?? '').trim()
  if (!trimmed) {
    return ''
  }
  const match = GRADE_INPUT_PATTERN.exec(trimmed)
  return match ? match[1] : trimmed
}

/**
 * 校验入学年份格式（4 位数字）与合理范围（2000 至 当前年份 + 1）。
 * 空值返回 null，表示未设置/不限。
 */
export function validateGradeInput(
  raw?: string | null,
  referenceDate: Date = new Date(),
): string | null {
  const normalized = normalizeGradeInput(raw)
  if (!normalized) {
    return null
  }
  if (!GRADE_PATTERN.test(normalized)) {
    return GRADE_FORMAT_ERROR
  }
  const year = Number(normalized)
  const upper = maxGradeYear(referenceDate)
  if (year < GRADE_MIN_YEAR || year > upper) {
    return `入学年份需在 ${GRADE_MIN_YEAR}–${upper} 之间`
  }
  return null
}

/**
 * 按当前年份动态生成近 7 个入学年份（如 2026 年为 2021–2027），
 * 并兼容历史账号或手动输入的合法自定义 4 位年份。
 */
export function buildGradeOptions(
  extraGrades?: string | null | Array<string | null | undefined>,
  referenceDate: Date = new Date(),
): string[] {
  const currentYear = referenceDate.getFullYear()
  const values = new Set<string>()
  for (let year = currentYear - 5; year <= currentYear + 1; year += 1) {
    values.add(String(year))
  }
  const extras = Array.isArray(extraGrades) ? extraGrades : [extraGrades]
  for (const extra of extras) {
    const normalized = normalizeGradeInput(extra)
    if (normalized && validateGradeInput(normalized, referenceDate) === null) {
      values.add(normalized)
    }
  }
  return Array.from(values).sort()
}

export function buildStudentTypeOptions(extraType?: string | null): string[] {
  const normalized = extraType?.trim() ?? ''
  if (normalized && !(STUDENT_TYPE_OPTIONS as readonly string[]).includes(normalized)) {
    return [normalized, ...STUDENT_TYPE_OPTIONS]
  }
  return [...STUDENT_TYPE_OPTIONS]
}
