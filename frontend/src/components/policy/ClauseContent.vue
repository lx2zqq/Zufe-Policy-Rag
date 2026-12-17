<script setup lang="ts">
import { computed } from 'vue'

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

const props = defineProps<{
  content: string
}>()

const TABLE_LINE_RE = /^\s*\|.*\|\s*$/
const TABLE_SEPARATOR_CELL_RE = /^:?-{3,}:?$/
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

const blocks = computed<ContentBlock[]>(() => parseContent(props.content))

function parseContent(content: string): ContentBlock[] {
  const normalized = content
    .replace(/\r\n?/g, '\n')
    .replace(/[​-‍﻿]/g, '')
  const lines = normalized.split('\n')
  const result: ContentBlock[] = []
  let paragraph: string[] = []
  let key = 0

  function flushParagraph(): void {
    const text = joinParagraphLines(paragraph)
    paragraph = []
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
    if (TABLE_LINE_RE.test(line)) {
      let end = index + 1
      while (end < lines.length && TABLE_LINE_RE.test(lines[end] ?? '')) {
        end += 1
      }
      const tableLines = lines.slice(index, end)
      if (isTableBlock(tableLines)) {
        flushParagraph()
        result.push(parseTableBlock(tableLines, `t-${key}`))
        key += 1
      } else {
        // 不是标准 Markdown 表格时仍按普通正文保留，避免吞掉旧数据。
        paragraph.push(...tableLines)
      }
      index = end
      continue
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

function parseTableBlock(lines: string[], key: string): TableBlock {
  const rows = lines.map((line) => parseTableRow(line))
  const header = rows[0] ?? []
  const separator = rows[1] ?? []
  const width = Math.max(header.length, ...rows.slice(2).map((row) => row.length))
  const pad = (row: string[]): string[] => [
    ...row,
    ...Array.from({ length: Math.max(0, width - row.length) }, () => ''),
  ]

  return {
    type: 'table',
    key,
    header: pad(header),
    rows: rows.slice(2).map((row) => pad(row)),
    aligns: pad(separator).map((cell) => cellAlign(cell)),
  }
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
  <div class="clause-content">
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
          <thead>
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
