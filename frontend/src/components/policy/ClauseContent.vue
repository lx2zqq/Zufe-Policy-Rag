<script setup lang="ts">
import { computed } from 'vue'

import { stripLeadingClausePrefix } from '@/utils/clause'

type TextAlign = 'left' | 'center' | 'right'

type ParagraphLevel = 'normal' | 'clause' | 'sub-item' | 'numbered-item'

interface ParagraphBlock {
  type: 'paragraph'
  key: string
  text: string
  level: ParagraphLevel
}

interface TableBlock {
  type: 'table'
  key: string
  header: string[]
  rows: string[][]
  aligns: TextAlign[]
}

type ContentBlock = ParagraphBlock | TableBlock

const props = withDefaults(
  defineProps<{
    content: string
    compact?: boolean
    stripLeadingClause?: string | null
  }>(),
  {
    compact: false,
    stripLeadingClause: null,
  },
)

const TABLE_SEPARATOR_CELL_RE = /^:?-{3,}:?$/
// 存量 HTML/DOCX 表格缺少表头分隔行，按常见表头词判断首行是否为表头。
const TABLE_HEADER_HINT_RE =
  /学院|专业|项目|时间|比例|条件|对象|依据|名额|说明|序号|类别|分值|标准|备注|内容|名称|等级|金额|人数|方向|方式|方法|要求|结果|级别|代码|地点|课程|班级|安排/
function detectParagraphLevel(text: string): ParagraphLevel {
  if (/^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章节条]|附件\s*\d*)/.test(text)) {
    return 'clause'
  }
  if (/^(?:[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十]+[、.．])/.test(text)) {
    return 'sub-item'
  }
  if (/^\d{1,3}[、.．)）]/.test(text)) {
    return 'numbered-item'
  }
  return 'normal'
}

const BLOCK_START_RE =
  /^\s*(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章节条]|[一二三四五六七八九十]+[、.．]|[（(][一二三四五六七八九十\d]+[）)]|\d{1,3}[、.．)）]|附件\s*\d*|(?:注|备注)\s*[：:])/
const CLAUSE_TRAILING_SEPARATOR_RE = /^[：:、.．)）]*$/

function isClauseOnlyText(text: string, clause: string): boolean {
  const compactClause = clause.replace(/\s+/g, '')
  const compactText = text.replace(/\s+/g, '')
  if (!compactClause || !compactText || !compactText.startsWith(compactClause)) {
    return false
  }
  return CLAUSE_TRAILING_SEPARATOR_RE.test(compactText.slice(compactClause.length))
}

const blocks = computed<ContentBlock[]>(() =>
  parseContent(props.content, props.stripLeadingClause),
)

function parseContent(
  content: string,
  stripLeadingClause?: string | null,
): ContentBlock[] {
  const normalized = content
    .replace(/\r\n?/g, '\n')
    .replace(/[​-‍﻿]/g, '')
  const lines = normalized.split('\n')
  const result: ContentBlock[] = []
  let paragraph: string[] = []
  let key = 0

  function flushParagraph(): void {
    const rawLines = paragraph
    paragraph = []
    if (!rawLines.length) {
      return
    }
    let text = joinParagraphLines(rawLines)
    if (result.length === 0 && stripLeadingClause) {
      const compactClause = stripLeadingClause.replace(/\s+/g, '')
      const firstLine = (rawLines[0] ?? '').replace(/\s+/g, '')
      if (compactClause && rawLines.length >= 2 && firstLine === compactClause) {
        const tail = joinParagraphLines(rawLines.slice(1))
        if (tail) {
          text = tail
        } else {
          text = stripLeadingClausePrefix(text, stripLeadingClause)
        }
      } else {
        text = stripLeadingClausePrefix(text, stripLeadingClause)
      }
    }
    if (text) {
      result.push({
        type: 'paragraph',
        key: `p-${key}`,
        text,
        level: detectParagraphLevel(text),
      })
      key += 1
    }
  }

  let index = 0
  while (index < lines.length) {
    const line = lines[index] ?? ''
    if (isPipeRow(line)) {
      let end = index + 1
      while (end < lines.length && isPipeRow(lines[end] ?? '')) {
        end += 1
      }
      if (end - index >= 2) {
        flushParagraph()
        const pipeLines = lines.slice(index, end)
        const nextTableKey = (): string => {
          const id = `t-${key}`
          key += 1
          return id
        }
        // 标准 Markdown 表格保持原解析逻辑；存量松散竖线块按表格渲染，
        // 避免被 joinParagraphLines 吞掉换行后粘连成一整段正文。
        const parsedTables = isTableBlock(pipeLines)
          ? parseTableBlocks(pipeLines, nextTableKey)
          : [buildLooseTableBlock(pipeLines, nextTableKey())]
        for (const tableBlock of parsedTables) {
          const prev = result[result.length - 1]
          if (
            prev &&
            prev.type === 'table' &&
            isSameHeaderRow(tableBlock.header, prev.header)
          ) {
            mergeTableBlocks(prev, tableBlock)
          } else {
            result.push(tableBlock)
          }
        }
        index = end
        continue
      }
    }

    const trimmed = line.trim()
    if (!trimmed) {
      flushParagraph()
      index += 1
      continue
    }
    if (BLOCK_START_RE.test(trimmed) && paragraph.length) {
      flushParagraph()
    }
    paragraph.push(trimmed)
    index += 1
  }

  flushParagraph()
  const firstBlock = result[0]
  if (
    stripLeadingClause &&
    result.length > 1 &&
    firstBlock?.type === 'paragraph' &&
    isClauseOnlyText(firstBlock.text, stripLeadingClause)
  ) {
    // 条款号已由左侧标签展示，跳过独立成段的重复条款号，避免重复显示。
    result.shift()
  }
  return result
}

/**
 * PDF 抽取常见“硬折行”：中文之间直接拼接，ASCII 词之间补一个空格。
 * 段落边界由空行和条款/序号行决定，不再依赖 pre-wrap 保留换行。
 */
function joinParagraphLines(lines: string[]): string {
  let merged = ''
  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (!line) {
      continue
    }
    if (!merged) {
      merged = line
      continue
    }
    if (merged.endsWith('-') && /^[a-z]/.test(line)) {
      merged = `${merged.slice(0, -1)}${line}`
      continue
    }
    if (/[A-Za-z0-9]$/.test(merged) && /^[A-Za-z0-9]/.test(line)) {
      merged += ` ${line}`
    } else {
      merged += line
    }
  }
  return merged
}

function isPipeRow(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed || !trimmed.includes('|')) {
    return false
  }
  const wrapped = trimmed.startsWith('|') && trimmed.endsWith('|')
  if (!wrapped && !trimmed.includes(' | ')) {
    return false
  }
  const cells = parseTableRow(trimmed)
  return cells.length >= 2 && cells.some((cell) => cell.length > 0)
}

function isLikelyHeaderRow(cells: string[]): boolean {
  const nonEmpty = cells.filter(Boolean)
  if (nonEmpty.length < 2) {
    return false
  }
  const hinted = nonEmpty.filter((cell) => TABLE_HEADER_HINT_RE.test(cell))
  return hinted.length >= 2
}

function buildLooseTableBlock(lines: string[], key: string): TableBlock {
  const rows = lines.map((line) => parseTableRow(line))
  const width = Math.max(1, ...rows.map((row) => row.length))
  const paddedRows = rows.map((row) => padRow(row, width))
  const firstRow = paddedRows[0] ?? []
  const hasHeader = isLikelyHeaderRow(firstRow)
  return {
    type: 'table',
    key,
    header: hasHeader ? firstRow : [],
    rows: hasHeader ? paddedRows.slice(1) : paddedRows,
    aligns: Array.from({ length: width }, () => 'left'),
  }
}

function isTableBlock(lines: string[]): boolean {
  if (lines.length < 2) {
    return false
  }
  const separator = parseTableRow(lines[1] ?? '')
  if (!separator.length || !separator.every((cell) => TABLE_SEPARATOR_CELL_RE.test(cell))) {
    return false
  }
  return parseTableRow(lines[0] ?? '').length > 0
}

function isSeparatorRow(cells: string[]): boolean {
  return cells.length > 0 && cells.every((cell) => TABLE_SEPARATOR_CELL_RE.test(cell))
}

function normalizeHeaderCells(cells: string[]): string[] {
  const normalized = cells.map((cell) => cell.replace(/\s+/g, ''))
  while (normalized.length > 0 && !normalized[normalized.length - 1]) {
    normalized.pop()
  }
  return normalized
}

function isSameHeaderRow(candidate: string[], header: string[]): boolean {
  const a = normalizeHeaderCells(candidate)
  const b = normalizeHeaderCells(header)
  if (!a.length || a.length !== b.length || !a.some(Boolean)) {
    return false
  }
  return a.every((cell, idx) => cell === b[idx])
}

function padRow(row: string[], width: number): string[] {
  return [
    ...row,
    ...Array.from({ length: Math.max(0, width - row.length) }, () => ''),
  ]
}

function buildTableBlock(
  header: string[],
  separator: string[],
  body: string[][],
  key: string,
): TableBlock {
  const width = Math.max(header.length, ...body.map((row) => row.length))
  return {
    type: 'table',
    key,
    header: padRow(header, width),
    rows: body.map((row) => padRow(row, width)),
    aligns: padRow(separator, width).map((cell) => cellAlign(cell)),
  }
}

function mergeTableBlocks(target: TableBlock, incoming: TableBlock): void {
  const width = Math.max(target.header.length, incoming.header.length)
  if (width > target.header.length) {
    target.header = padRow(target.header, width)
    target.rows = target.rows.map((row) => padRow(row, width))
    target.aligns = [
      ...target.aligns,
      ...Array.from(
        { length: width - target.aligns.length },
        (_, idx) => incoming.aligns[target.aligns.length + idx] ?? 'left',
      ),
    ]
  }
  target.rows.push(...incoming.rows.map((row) => padRow(row, width)))
}

function parseTableBlocks(lines: string[], nextKey: () => string): TableBlock[] {
  const rows = lines.map((line) => parseTableRow(line))
  const tables: TableBlock[] = []
  let currentHeader = rows[0] ?? []
  let currentSeparator = rows[1] ?? []
  let currentBody: string[][] = []

  let index = 2
  while (index < rows.length) {
    const row = rows[index] ?? []
    const nextRow = rows[index + 1]
    if (nextRow && isSeparatorRow(nextRow)) {
      if (isSameHeaderRow(row, currentHeader)) {
        // 跨页续表重复出现的表头行与分隔行直接跳过，合并为连续表体。
        index += 2
        continue
      }
      if (row.length > 0 && row.length === nextRow.length) {
        tables.push(buildTableBlock(currentHeader, currentSeparator, currentBody, nextKey()))
        currentHeader = row
        currentSeparator = nextRow
        currentBody = []
        index += 2
        continue
      }
    }
    currentBody.push(row)
    index += 1
  }

  tables.push(buildTableBlock(currentHeader, currentSeparator, currentBody, nextKey()))
  return tables
}

function parseTableRow(line: string): string[] {
  let stripped = line.trim()
  if (stripped.startsWith('|')) {
    stripped = stripped.slice(1)
  }
  if (stripped.endsWith('|')) {
    stripped = stripped.slice(0, -1)
  }

  const cells: string[] = []
  let current = ''
  for (let index = 0; index < stripped.length; index += 1) {
    const char = stripped[index]
    if (char === '\\' && stripped[index + 1] === '|') {
      current += '|'
      index += 1
      continue
    }
    if (char === '|') {
      cells.push(current.trim())
      current = ''
      continue
    }
    current += char
  }
  cells.push(current.trim())
  return cells
}

function cellAlign(cell: string): TextAlign {
  const alignLeft = cell.startsWith(':')
  const alignRight = cell.endsWith(':')
  if (alignLeft && alignRight) {
    return 'center'
  }
  return alignRight ? 'right' : 'left'
}
</script>

<template>
  <div class="clause-content" :class="{ 'is-compact': props.compact }">
    <template v-for="block in blocks" :key="block.key">
      <p
        v-if="block.type === 'paragraph'"
        class="clause-paragraph"
        :class="`is-${block.level}`"
      >
        {{ block.text }}
      </p>
      <div v-else-if="block.type === 'table'" class="clause-table-wrap">
        <table class="clause-table">
          <thead v-if="block.header.length">
            <tr>
              <th
                v-for="(cell, cellIndex) in block.header"
                :key="cellIndex"
                :style="{ textAlign: block.aligns[cellIndex] ?? 'left' }"
              >
                {{ cell }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, rowIndex) in block.rows" :key="rowIndex">
              <td
                v-for="(cell, cellIndex) in row"
                :key="cellIndex"
                :style="{ textAlign: block.aligns[cellIndex] ?? 'left' }"
              >
                {{ cell }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<style scoped>
.clause-content {
  display: flex;
  flex-direction: column;
  gap: 9px;
  min-width: 0;
}

.clause-paragraph {
  margin: 0;
  color: inherit;
  font-size: 15px;
  line-height: 1.85;
  overflow-wrap: anywhere;
}

.clause-paragraph.is-sub-item {
  padding-left: 1.5em;
  text-indent: -1.5em;
}

.clause-paragraph.is-numbered-item {
  padding-left: 2.2em;
  text-indent: -1.2em;
}

.clause-table-wrap {
  max-width: 100%;
  overflow-x: auto;
  background: #fffdf8;
  border: 1px solid var(--line);
  border-radius: 8px;
  scrollbar-color: rgba(30, 58, 95, 0.22) transparent;
  scrollbar-width: thin;
}

.clause-table-wrap::-webkit-scrollbar {
  height: 7px;
}

.clause-table-wrap::-webkit-scrollbar-thumb {
  background: rgba(30, 58, 95, 0.18);
  border-radius: 999px;
}

.clause-table {
  width: max-content;
  min-width: 100%;
  border-collapse: collapse;
  color: var(--ink-soft);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.65;
}

.clause-table th,
.clause-table td {
  min-width: 62px;
  padding: 7px 10px;
  text-align: left;
  vertical-align: top;
  border-right: 1px solid rgba(16, 24, 40, 0.055);
  border-bottom: 1px solid var(--line);
  overflow-wrap: anywhere;
}

.clause-table th {
  color: var(--ink-soft);
  background: #f3f0e7;
  font-weight: 600;
  white-space: nowrap;
}

.clause-table thead th {
  border-bottom-color: rgba(30, 58, 95, 0.12);
}

.clause-table tbody tr:nth-child(even) {
  background: rgba(30, 58, 95, 0.018);
}

.clause-table tbody tr:last-child td {
  border-bottom: 0;
}

.clause-table th:last-child,
.clause-table td:last-child {
  border-right: 0;
}

.clause-content.is-compact {
  gap: 6px;
}

.clause-content.is-compact .clause-paragraph {
  font-size: 13.5px;
  line-height: 1.72;
}

.clause-content.is-compact .clause-paragraph.is-sub-item {
  padding-left: 1.25em;
  text-indent: -1.25em;
}

.clause-content.is-compact .clause-paragraph.is-numbered-item {
  padding-left: 1.8em;
  text-indent: -1em;
}

.clause-content.is-compact .clause-table-wrap {
  border-radius: 7px;
  -webkit-overflow-scrolling: touch;
  overscroll-behavior-x: contain;
}

.clause-content.is-compact .clause-table-wrap::-webkit-scrollbar {
  height: 5px;
}

.clause-content.is-compact .clause-table {
  font-size: 12px;
  line-height: 1.55;
}

.clause-content.is-compact .clause-table th,
.clause-content.is-compact .clause-table td {
  min-width: 48px;
  padding: 5px 7px;
}

.clause-content.is-compact .clause-table td {
  max-width: 200px;
}

@media (max-width: 760px) {
  .clause-paragraph {
    font-size: 14.5px;
    line-height: 1.8;
  }

  .clause-table {
    font-size: 12.5px;
  }

  .clause-table th,
  .clause-table td {
    min-width: 56px;
    padding: 6px 8px;
  }
}
</style>
