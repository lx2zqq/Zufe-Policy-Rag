<script setup lang="ts">
import { computed } from 'vue'

import { safeExternalUrl } from '@/utils/display'

type InlineToken =
  | { kind: 'text'; text: string }
  | { kind: 'strong'; text: string }
  | { kind: 'italic'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'citation'; text: string; index: number }
  | { kind: 'link'; text: string; url: string }

const props = defineProps<{
  text: string
  knownIndices: number[]
}>()

const emit = defineEmits<{
  cite: [index: number]
  'cite-hover': [payload: { index: number; pointerType: string }]
}>()

const MAX_CITATION_RANGE = 50
const CITATION_ITEM = '\\d{1,3}(?:\\s*[-–—~]\\s*\\d{1,3})?'
const CITATION_CONTENT = `${CITATION_ITEM}(?:\\s*[,、，]\\s*${CITATION_ITEM})*`
// Markdown 链接必须排在 [n] 角标之前，避免 [1](url) 被拆成角标加普通文本。
const MARKDOWN_LINK = '\\[[^\\]\\n]+\\]\\([^)\\s]+\\)'
// 裸 URL 在中文标点、括号与空白处截断，避免把后续正文吞进链接。
const BARE_URL =
  "https?:\\/\\/[^\\s<>\"'`*()\\[\\]{}【】《》〈〉「」『』“”‘’…，。；：！？、（）]+"
const TOKEN_PATTERN = new RegExp(
  '(' +
    MARKDOWN_LINK +
    '|' +
    BARE_URL +
    '|' +
    '\\*\\*.+?\\*\\*|`[^`]+`|' +
    `\\[${CITATION_CONTENT}\\]|【${CITATION_CONTENT}】|［${CITATION_CONTENT}］` +
    '|\\*[^*\\n]+\\*)',
  'g',
)
const MARKDOWN_LINK_RE = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/
const URL_TRAILING_RE = /[.,;:!?，。；：！？、）\]】》]+$/

const known = computed(() => new Set(props.knownIndices))
const tokens = computed<InlineToken[]>(() => tokenize(props.text))

function parseCitationIndices(raw: string): number[] | null {
  const content = raw.slice(1, -1)
  const indices: number[] = []
  for (const part of content.split(/[,、，]/)) {
    const item = part.trim()
    const range = /^(\d{1,3})\s*[-–—~]\s*(\d{1,3})$/.exec(item)
    if (range) {
      const start = Number(range[1])
      const end = Number(range[2])
      // 与后端一致：倒序或跨度异常的范围不展开，按普通文本保留。
      if (start > end || end - start > MAX_CITATION_RANGE) {
        return null
      }
      for (let index = start; index <= end; index += 1) {
        indices.push(index)
      }
      continue
    }
    if (!/^\d{1,3}$/.test(item)) {
      return null
    }
    indices.push(Number(item))
  }
  return indices.length ? indices : null
}

function tokenize(text: string): InlineToken[] {
  const result: InlineToken[] = []
  let lastIndex = 0
  for (const match of text.matchAll(TOKEN_PATTERN)) {
    const start = match.index ?? 0
    if (start > lastIndex) {
      result.push({ kind: 'text', text: text.slice(lastIndex, start) })
    }
    const raw = match[0]
    const markdownLink = parseMarkdownLink(raw)
    if (markdownLink) {
      result.push(markdownLink)
    } else if (raw.startsWith('http://') || raw.startsWith('https://')) {
      pushBareUrl(result, raw)
    } else if (
      raw.startsWith('[') ||
      raw.startsWith('【') ||
      raw.startsWith('［')
    ) {
      const indices = parseCitationIndices(raw)
      if (indices) {
        // 复合角标拆成逐个独立可点击的 [n]，与后端解析规则保持一致。
        for (const index of indices) {
          result.push({ kind: 'citation', text: `[${index}]`, index })
        }
      } else {
        result.push({ kind: 'text', text: raw })
      }
    } else if (raw.startsWith('**')) {
      result.push({ kind: 'strong', text: raw.slice(2, -2) })
    } else if (raw.startsWith('*')) {
      result.push({ kind: 'italic', text: raw.slice(1, -1) })
    } else {
      result.push({ kind: 'code', text: raw.slice(1, -1) })
    }
    lastIndex = start + raw.length
  }
  if (lastIndex < text.length) {
    result.push({ kind: 'text', text: text.slice(lastIndex) })
  }
  return result
}

function parseMarkdownLink(raw: string): InlineToken | null {
  const match = MARKDOWN_LINK_RE.exec(raw)
  if (!match) {
    return null
  }
  const url = safeExternalUrl(match[2])
  if (!url) {
    return null
  }
  return { kind: 'link', text: match[1], url }
}

function handlePointerEnter(event: PointerEvent, index: number): void {
  emit('cite-hover', {
    index,
    pointerType: event.pointerType || 'mouse',
  })
}

function pushBareUrl(result: InlineToken[], raw: string): void {
  const cleaned = raw.replace(URL_TRAILING_RE, '')
  const url = safeExternalUrl(cleaned)
  if (!url) {
    result.push({ kind: 'text', text: raw })
    return
  }
  const trailing = raw.slice(cleaned.length)
  result.push({ kind: 'link', text: cleaned, url })
  if (trailing) {
    // URL 后紧跟的标点不属于链接，原样保留。
    result.push({ kind: 'text', text: trailing })
  }
}
</script>

<template>
  <template v-for="(token, index) in tokens" :key="index">
    <strong v-if="token.kind === 'strong'">
      <InlineText
        :text="token.text"
        :known-indices="knownIndices"
        @cite="emit('cite', $event)"
        @cite-hover="emit('cite-hover', $event)"
      />
    </strong>
    <em v-else-if="token.kind === 'italic'">
      <InlineText
        :text="token.text"
        :known-indices="knownIndices"
        @cite="emit('cite', $event)"
        @cite-hover="emit('cite-hover', $event)"
      />
    </em>
    <code v-else-if="token.kind === 'code'" class="inline-code">{{ token.text }}</code>
    <button
      v-else-if="token.kind === 'citation' && known.has(token.index)"
      type="button"
      class="cite-badge"
      :aria-label="`定位第 ${token.index} 条原文证据`"
      @pointerenter="handlePointerEnter($event, token.index)"
      @click.stop="emit('cite', token.index)"
    >
      {{ token.text }}
    </button>
    <span
      v-else-if="token.kind === 'citation'"
      class="cite-badge is-unknown"
      :title="`第 ${token.index} 条证据不在本轮引用列表中`"
    >
      {{ token.text }}
    </span>
    <a
      v-else-if="token.kind === 'link'"
      class="inline-link"
      :href="token.url"
      target="_blank"
      rel="noopener noreferrer"
      @click.stop
    >
      {{ token.text }}
    </a>
    <template v-else>{{ token.text }}</template>
  </template>
</template>

<style scoped>
.inline-code {
  padding: 1px 5px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: max(12px, 0.86em);
}

.cite-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 19px;
  height: 18px;
  padding: 0 5px;
  margin: 0 1.5px;
  color: var(--cinnabar);
  background: #f9ebe8;
  border: 1px solid rgba(178, 58, 43, 0.2);
  border-radius: 5px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.75);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  line-height: 1;
  vertical-align: 1px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.cite-badge:hover {
  color: #fff;
  background: var(--cinnabar);
  border-color: var(--cinnabar);
  box-shadow: 0 3px 8px -3px rgba(178, 58, 43, 0.55);
  transform: translateY(-1px) scale(1.08);
}

.cite-badge:active {
  transform: translateY(0) scale(0.98);
}

.cite-badge.is-unknown {
  color: var(--ink-muted);
  background: var(--surface-muted);
  border-color: transparent;
  box-shadow: none;
  cursor: help;
}

.cite-badge.is-unknown:hover {
  color: var(--ink-muted);
  background: var(--surface-muted);
  transform: none;
}

.inline-link {
  color: var(--indigo);
  text-decoration: underline;
  text-decoration-color: rgba(30, 58, 95, 0.35);
  text-underline-offset: 3px;
  overflow-wrap: anywhere;
  transition: color var(--dur-fast) var(--ease);
}

.inline-link:hover {
  color: var(--indigo-deep);
  text-decoration-color: currentColor;
}
</style>
