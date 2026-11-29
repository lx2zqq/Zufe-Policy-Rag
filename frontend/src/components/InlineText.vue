<script setup lang="ts">
import { computed } from 'vue'

type InlineToken =
  | { kind: 'text'; text: string }
  | { kind: 'strong'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'citation'; text: string; index: number }

const props = defineProps<{
  text: string
  knownIndices: number[]
}>()

const emit = defineEmits<{
  cite: [index: number]
}>()

const known = computed(() => new Set(props.knownIndices))
const tokens = computed<InlineToken[]>(() => tokenize(props.text))

function tokenize(text: string): InlineToken[] {
  const result: InlineToken[] = []
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\[\d{1,3}\])/g
  let lastIndex = 0
  for (const match of text.matchAll(pattern)) {
    const start = match.index ?? 0
    if (start > lastIndex) {
      result.push({ kind: 'text', text: text.slice(lastIndex, start) })
    }
    const raw = match[0]
    if (/^\[\d{1,3}\]$/.test(raw)) {
      result.push({
        kind: 'citation',
        text: raw,
        index: Number(raw.slice(1, -1)),
      })
    } else if (raw.startsWith('**')) {
      result.push({ kind: 'strong', text: raw.slice(2, -2) })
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
</script>

<template>
  <template v-for="(token, index) in tokens" :key="index">
    <strong v-if="token.kind === 'strong'">{{ token.text }}</strong>
    <code v-else-if="token.kind === 'code'" class="inline-code">{{ token.text }}</code>
    <button
      v-else-if="token.kind === 'citation' && known.has(token.index)"
      type="button"
      class="cite-badge"
      :aria-label="`定位第 ${token.index} 条原文证据`"
      @click="emit('cite', token.index)"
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
    <template v-else>{{ token.text }}</template>
  </template>
</template>

<style scoped>
.inline-code {
  padding: 1px 5px;
  color: var(--ink-soft);
  background: rgba(25, 36, 31, 0.06);
  border: 1px solid var(--line);
  border-radius: 2px;
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 0.88em;
}

.cite-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 4px;
  margin: 0 1px;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.07);
  border: 1px solid rgba(159, 49, 40, 0.3);
  border-radius: 2px;
  font-family: Georgia, serif;
  font-size: 10px;
  font-weight: 700;
  line-height: 1;
  vertical-align: 1px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    border-color 0.18s ease;
}

.cite-badge:hover {
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.cite-badge.is-unknown {
  color: var(--ink-faint);
  background: transparent;
  border-color: var(--line);
  cursor: help;
}
</style>
