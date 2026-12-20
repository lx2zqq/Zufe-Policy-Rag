function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 剥离正文开头与左侧条款标签重复的前缀（如“第一条 ”、“一、”、“（一）”）。
 *
 * - 兼容空白差异（如“第 一 条” vs “第一条”）。
 * - 非右括号结尾的标签必须紧跟空白/换行或分隔标点，避免误伤“第一条规定了……”等正文主语。
 * - 若剥离后剩余内容为空，保留原文。
 */
export function stripLeadingClausePrefix(
  text: string,
  clause?: string | null,
): string {
  const compactClause = (clause ?? '').replace(/\s+/g, '')
  if (!compactClause || !text) {
    return text
  }
  const clausePattern = Array.from(compactClause)
    .map((char) => escapeRegExp(char))
    .join('\\s*')
  const endsWithClosingParen = compactClause.endsWith('）') || compactClause.endsWith(')')
  const pattern = endsWithClosingParen
    ? new RegExp(`^\\s*${clausePattern}[：:、.．]*\\s*`)
    : new RegExp(`^\\s*${clausePattern}(?:\\s+|[：:、.．)）]\\s*)`)
  const match = text.match(pattern)
  if (!match) {
    return text
  }
  const remainder = text.slice(match[0].length).trimStart()
  return remainder ? remainder : text
}
