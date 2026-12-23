<script setup lang="ts">
import { computed } from 'vue'

import type { Citation } from '@/api/qa'

import InlineText from './InlineText.vue'

type TableAlign = 'left' | 'center' | 'right' | null

interface AnswerBlock {
  kind: 'paragraph' | 'heading' | 'list' | 'quote' | 'rule' | 'table' | 'code'
  text?: string
  level?: number
  ordered?: boolean
  items?: string[]
  headers?: string[]
  aligns?: TableAlign[]
  rows?: string[][]
  language?: string
}

const props = defineProps<{
  content: string
  citations: Citation[]
}>()

const emit = defineEmits<{
  cite: [index: number]
  'cite-hover': [payload: { index: number; pointerType: string }]
}>()

const TABLE_DELIMITER_CELL = /^:?-{1,}:?$/

const knownIndices = computed(() => props.citations.map((item) => item.index))
const blocks = computed<AnswerBlock[]>(() => parseBlocks(props.content))

function parseBlocks(content: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = []
  const lines = content.replace(/\r\n/g, '\n').split('\n')
  let paragraph: string[] = []
  let list: string[] | null = null
  let listOrdered = false

  const flushParagraph = (): void => {
    if (paragraph.length) {
      blocks.push({ kind: 'paragraph', text: joinParagraph(paragraph) })
      paragraph = []
    }
  }
  const flushList = (): void => {
    if (list && list.length) {
      blocks.push({ kind: 'list', ordered: listOrdered, items: list })
    }
    list = null
  }
  const flushAll = (): void => {
    flushParagraph()
    flushList()
  }

  for (let index = 0; index < lines.length; index += 1) {
    const rawLine = lines[index]
    const line = rawLine.trimEnd()
    const trimmed = line.trim()

    if (!trimmed) {
      flushAll()
      continue
    }

    const fence = trimmed.match(/^(`{3,}|~{3,})(.*)$/)
    if (fence) {
      flushAll()
      const marker = fence[1]
      const fenceChar = marker[0]
      const language = fence[2].trim()
      const codeLines: string[] = []
      index += 1
      while (index < lines.length) {
        const candidate = lines[index].trim()
        const isClosingFence =
          candidate.length >= marker.length &&
          candidate.split('').every((char) => char === fenceChar)
        if (isClosingFence) {
          break
        }
        codeLines.push(lines[index])
        index += 1
      }
      blocks.push({
        kind: 'code',
        text: codeLines.join('\n'),
        language: language || undefined,
      })
      continue
    }

    const heading = trimmed.match(/^(#{1,6})\s+(.*)$/)
    if (heading) {
      flushAll()
      blocks.push({
        kind: 'heading',
        level: heading[1].length,
        text: heading[2],
      })
      continue
    }

    if (/^([-*_—])\1{2,}$/.test(trimmed)) {
      flushAll()
      blocks.push({ kind: 'rule' })
      continue
    }

    const quote = trimmed.match(/^>\s?(.*)$/)
    if (quote) {
      flushAll()
      const quoteLines = [quote[1]]
      // 连续引用行合并为同一个 blockquote，避免逐行生成多个引用块。
      while (index + 1 < lines.length) {
        const nextQuote = lines[index + 1].trim().match(/^>\s?(.*)$/)
        if (!nextQuote) {
          break
        }
        quoteLines.push(nextQuote[1])
        index += 1
      }
      blocks.push({ kind: 'quote', text: quoteLines.join('\n') })
      continue
    }

    const table =
      trimmed.includes('|') && index + 1 < lines.length
        ? parseTableShape(trimmed, lines[index + 1])
        : null
    if (table) {
      flushAll()
      const headers = [...table.headers]
      const aligns = [...table.aligns]
      const rawRows: string[][] = []
      index += 2
      while (index < lines.length) {
        const rowLine = lines[index].trim()
        if (!rowLine || !rowLine.includes('|') || isTableDelimiter(rowLine)) {
          break
        }
        rawRows.push(splitTableRow(rowLine))
        index += 1
      }
      index -= 1
      // 行内多出的单元格保留，并补齐表头与短板行，避免数据被静默丢弃。
      const columnCount = Math.max(
        headers.length,
        ...rawRows.map((row) => row.length),
      )
      while (headers.length < columnCount) {
        headers.push('')
        aligns.push(null)
      }
      const rows = rawRows.map((row) =>
        Array.from({ length: columnCount }, (_, cellIndex) => row[cellIndex] ?? ''),
      )
      blocks.push({ kind: 'table', headers, aligns, rows })
      continue
    }

    const unordered = trimmed.match(/^[-*•·]\s+(.*)$/)
    const ordered = trimmed.match(
      /^(?:\d{1,2}[.、)）](?!\d)|[（(]\d{1,2}[）)]|[①-⑳])\s*(.*)$/,
    )
    if (unordered || ordered) {
      flushParagraph()
      const nextOrdered = Boolean(ordered)
      if (!list || listOrdered !== nextOrdered) {
        flushList()
        listOrdered = nextOrdered
        list = []
      }
      list.push((unordered?.[1] ?? ordered?.[1] ?? '').trim())
      continue
    }

    flushList()
    paragraph.push(trimmed)
  }

  flushAll()
  return blocks
}

function splitTableRow(line: string): string[] {
  const value = line.trim()
  let start = 0
  let end = value.length
  if (value[start] === '|') {
    start += 1
  }
  // 末尾竖线若被反斜杠转义则属于单元格内容，不能当作表格外框剥离。
  if (end > start && value[end - 1] === '|' && !isEscaped(value, end - 1)) {
    end -= 1
  }

  const cells: string[] = []
  let cell = ''
  let codeFence = 0
  // 单次扫描状态机：反引号内的竖线与转义 \| 均不参与分列。
  for (let index = start; index < end; index += 1) {
    const char = value[index]
    if (char === '\\' && value[index + 1] === '|') {
      cell += '|'
      index += 1
      continue
    }
    if (char === '`') {
      let runLength = 1
      while (value[index + runLength] === '`') {
        runLength += 1
      }
      if (codeFence === 0) {
        codeFence = runLength
      } else if (codeFence === runLength) {
        codeFence = 0
      }
      cell += '`'.repeat(runLength)
      index += runLength - 1
      continue
    }
    if (char === '|' && codeFence === 0) {
      cells.push(cell.trim())
      cell = ''
      continue
    }
    cell += char
  }
  cells.push(cell.trim())
  return cells
}

function isEscaped(text: string, index: number): boolean {
  let backslashes = 0
  for (let cursor = index - 1; cursor >= 0 && text[cursor] === '\\'; cursor -= 1) {
    backslashes += 1
  }
  return backslashes % 2 === 1
}

function joinParagraph(lines: string[]): string {
  return lines.reduce((result, line) => {
    if (!result) {
      return line
    }
    return `${result}${needsParagraphSpace(result, line) ? ' ' : ''}${line}`
  }, '')
}

function needsParagraphSpace(left: string, right: string): boolean {
  if (!left || !right) {
    return false
  }
  // 中文软换行直接拼接，避免出现半角空格；中英混排仍保留必要空格。
  return (
    !isCjkCharacter(left[left.length - 1]) &&
    !isCjkCharacter(right[0])
  )
}

function isCjkCharacter(char: string): boolean {
  const code = char.charCodeAt(0)
  return (
    (code >= 0x2e80 && code <= 0x9fff) ||
    (code >= 0x3000 && code <= 0x303f) ||
    (code >= 0xff00 && code <= 0xffef)
  )
}

function parseTableShape(
  headerLine: string,
  delimiterLine: string,
): { headers: string[]; aligns: TableAlign[] } | null {
  const headers = splitTableRow(headerLine)
  const delimiterCells = splitTableRow(delimiterLine)
  if (
    !headers.length ||
    delimiterCells.length !== headers.length ||
    !delimiterCells.every((cell) => TABLE_DELIMITER_CELL.test(cell))
  ) {
    return null
  }
  return {
    headers,
    aligns: delimiterCells.map((cell) => parseTableAlign(cell)),
  }
}

function isTableDelimiter(line: string): boolean {
  const cells = splitTableRow(line)
  return cells.length > 0 && cells.every((cell) => TABLE_DELIMITER_CELL.test(cell))
}

function parseTableAlign(cell: string): TableAlign {
  const trimmed = cell.trim()
  const alignLeft = trimmed.startsWith(':')
  const alignRight = trimmed.endsWith(':')
  if (alignLeft && alignRight) {
    return 'center'
  }
  if (alignLeft) {
    return 'left'
  }
  if (alignRight) {
    return 'right'
  }
  return null
}

function alignClass(align?: TableAlign): string {
  return align ? `is-${align}` : ''
}
</script>

<template>
  <div class="rich-answer">
    <template v-for="(block, index) in blocks" :key="index">
      <h4 v-if="block.kind === 'heading'" :class="`level-${block.level}`">
        <InlineText
          :text="block.text ?? ''"
          :known-indices="knownIndices"
          @cite="emit('cite', $event)"
          @cite-hover="emit('cite-hover', $event)"
        />
      </h4>
      <blockquote v-else-if="block.kind === 'quote'">
        <InlineText
          :text="block.text ?? ''"
          :known-indices="knownIndices"
          @cite="emit('cite', $event)"
          @cite-hover="emit('cite-hover', $event)"
        />
      </blockquote>
      <ol v-else-if="block.kind === 'list' && block.ordered">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
          <InlineText
            :text="item"
            :known-indices="knownIndices"
            @cite="emit('cite', $event)"
            @cite-hover="emit('cite-hover', $event)"
          />
        </li>
      </ol>
      <ul v-else-if="block.kind === 'list'">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
          <InlineText
            :text="item"
            :known-indices="knownIndices"
            @cite="emit('cite', $event)"
            @cite-hover="emit('cite-hover', $event)"
          />
        </li>
      </ul>
      <div v-else-if="block.kind === 'table'" class="table-scroll">
        <table>
          <thead>
            <tr>
              <th
                v-for="(header, headerIndex) in block.headers"
                :key="headerIndex"
                :class="alignClass(block.aligns?.[headerIndex])"
              >
                <InlineText
                  :text="header"
                  :known-indices="knownIndices"
                  @cite="emit('cite', $event)"
                  @cite-hover="emit('cite-hover', $event)"
                />
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, rowIndex) in block.rows" :key="rowIndex">
              <td
                v-for="(cell, cellIndex) in row"
                :key="cellIndex"
                :class="alignClass(block.aligns?.[cellIndex])"
              >
                <InlineText
                  :text="cell"
                  :known-indices="knownIndices"
                  @cite="emit('cite', $event)"
                  @cite-hover="emit('cite-hover', $event)"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="block.kind === 'code'" class="code-block">
        <span v-if="block.language" class="code-language">{{ block.language }}</span>
        <pre><code>{{ block.text }}</code></pre>
      </div>
      <hr v-else-if="block.kind === 'rule'" />
      <p v-else>
        <InlineText
          :text="block.text ?? ''"
          :known-indices="knownIndices"
          @cite="emit('cite', $event)"
          @cite-hover="emit('cite-hover', $event)"
        />
      </p>
    </template>
  </div>
</template>

<style scoped>
.rich-answer {
  color: #263244;
  font-size: 15px;
  line-height: 1.8;
  overflow-wrap: anywhere;
  font-feature-settings: 'kern' 1;
}

.rich-answer p {
  margin: 0 0 16px;
}

.rich-answer p:last-child {
  margin-bottom: 0;
}

.rich-answer strong {
  color: var(--ink);
  font-weight: 600;
}

.rich-answer h4 {
  margin: 28px 0 11px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 17px;
  font-weight: 600;
  line-height: 1.55;
  letter-spacing: 0.01em;
}

.rich-answer h4.level-1,
.rich-answer h4.level-2 {
  font-size: 20px;
}

.rich-answer h4:first-child {
  margin-top: 0;
}

.rich-answer ol,
.rich-answer ul {
  padding-left: 1.45em;
  margin: 0 0 16px;
}

.rich-answer li {
  padding-left: 4px;
  margin-bottom: 8px;
  line-height: 1.8;
}

.rich-answer li::marker {
  color: var(--indigo);
  font-family: var(--font-serif);
  font-size: 0.92em;
}

.rich-answer ol li::marker {
  font-family: var(--font-mono);
  font-size: 0.82em;
  font-variant-numeric: tabular-nums;
}

.rich-answer blockquote {
  padding: 14px 17px;
  margin: 18px 0;
  color: var(--ink-soft);
  background: linear-gradient(180deg, #faf8f2, #f7f4ed);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 12px;
  font-size: 15px;
  line-height: 1.8;
  white-space: pre-wrap;
}

.rich-answer blockquote p {
  margin: 0;
}

.rich-answer hr {
  height: 1px;
  margin: 24px 0;
  background: var(--line);
  border: 0;
}

.table-scroll {
  max-width: 100%;
  margin: 18px 0 20px;
  overflow-x: auto;
  overscroll-behavior-x: contain;
  -webkit-overflow-scrolling: touch;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 8px 20px -22px rgba(30, 58, 95, 0.28);
  scrollbar-width: thin;
}

.rich-answer table {
  width: 100%;
  border-collapse: collapse;
  table-layout: auto;
  font-size: 14px;
  line-height: 1.7;
}

.rich-answer th,
.rich-answer td {
  min-width: 4.5em;
  padding: 10px 13px;
  text-align: left;
  vertical-align: top;
  border: 1px solid rgba(16, 24, 40, 0.07);
  overflow-wrap: break-word;
  word-break: break-word;
}

.rich-answer th {
  color: var(--ink-soft);
  background: #f5f2eb;
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}

.rich-answer tbody tr:nth-child(even) {
  background: #fbfaf6;
}

.rich-answer tbody tr:hover {
  background: var(--indigo-faint);
}

.rich-answer th.is-left,
.rich-answer td.is-left {
  text-align: left;
}

.rich-answer th.is-center,
.rich-answer td.is-center {
  text-align: center;
}

.rich-answer th.is-right,
.rich-answer td.is-right {
  text-align: right;
}

.code-block {
  position: relative;
  margin: 18px 0 20px;
  overflow: hidden;
  background: linear-gradient(160deg, #1d2a39, #152230);
  border: 1px solid rgba(16, 24, 40, 0.18);
  border-radius: 14px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.06),
    0 10px 24px -22px rgba(15, 23, 42, 0.7);
}

.code-language {
  display: block;
  padding: 7px 14px 0;
  color: rgba(214, 178, 122, 0.82);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.code-block pre {
  padding: 12px 16px 15px;
  margin: 0;
  overflow-x: auto;
  scrollbar-width: thin;
}

.code-block code {
  color: #e7edf5;
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.75;
  white-space: pre;
}
</style>
