export const STUDENT_TYPE_OPTIONS = ['本科生', '硕士研究生', '博士研究生'] as const
export const GRADE_PATTERN = /^\d{4}$/

/**
 * 按当前年份动态生成近 7 个入学年份（如 2026 年为 2021–2027），
 * 并兼容历史账号已保存但超出当前范围的 4 位年份。
 */
export function buildGradeOptions(
  extraGrade?: string | null,
  referenceDate: Date = new Date(),
): string[] {
  const currentYear = referenceDate.getFullYear()
  const values = new Set<string>()
  for (let year = currentYear - 5; year <= currentYear + 1; year += 1) {
    values.add(String(year))
  }
  const normalizedExtra = extraGrade?.trim() ?? ''
  if (normalizedExtra && GRADE_PATTERN.test(normalizedExtra)) {
    values.add(normalizedExtra)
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
