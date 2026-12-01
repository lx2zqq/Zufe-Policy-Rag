<script setup lang="ts">
import { computed } from 'vue'

import type { Citation } from '@/api/qa'

import InlineText from './InlineText.vue'

interface AnswerBlock {
  kind: 'paragraph' | 'heading' | 'list' | 'quote' | 'rule'
  text?: string
  level?: number
  ordered?: boolean
  items?: string[]
}

const props = defineProps<{
  content: string
  citations: Citation[]
}>()

const emit = defineEmits<{
  cite: [index: number]
}>()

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
      blocks.push({ kind: 'paragraph', text: paragraph.join(' ') })
      paragraph = []
    }
  }
  const flushList = (): void => {
    if (list && list.length) {
      blocks.push({ kind: 'list', ordered: listOrdered, items: list })
    }
    list = null
  }

  for (const rawLine of lines) {
    const line = rawLine.trimEnd()
    const trimmed = line.trim()

    if (!trimmed) {
      flushParagraph()
      flushList()
      continue
    }

    const heading = trimmed.match(/^(#{1,4})\s+(.*)$/)
    if (heading) {
      flushParagraph()
      flushList()
      blocks.push({
        kind: 'heading',
        level: Math.min(heading[1].length + 2, 5),
        text: heading[2],
      })
      continue
    }

    if (/^([-*_—])\1{2,}$/.test(trimmed)) {
      flushParagraph()
      flushList()
      blocks.push({ kind: 'rule' })
      continue
    }

    const quote = trimmed.match(/^>\s?(.*)$/)
    if (quote) {
      flushParagraph()
      flushList()
      blocks.push({ kind: 'quote', text: quote[1] })
      continue
    }

    const unordered = trimmed.match(/^[-*•]\s+(.*)$/)
    const ordered = trimmed.match(/^\d+[.、)]\s+(.*)$/)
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

  flushParagraph()
  flushList()
  return blocks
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
        />
      </h4>
      <blockquote v-else-if="block.kind === 'quote'">
        <InlineText
          :text="block.text ?? ''"
          :known-indices="knownIndices"
          @cite="emit('cite', $event)"
        />
      </blockquote>
      <ol v-else-if="block.kind === 'list' && block.ordered">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
          <InlineText
            :text="item"
            :known-indices="knownIndices"
            @cite="emit('cite', $event)"
          />
        </li>
      </ol>
      <ul v-else-if="block.kind === 'list'">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
          <InlineText
            :text="item"
            :known-indices="knownIndices"
            @cite="emit('cite', $event)"
          />
        </li>
      </ul>
      <hr v-else-if="block.kind === 'rule'" />
      <p v-else>
        <InlineText
          :text="block.text ?? ''"
          :known-indices="knownIndices"
          @cite="emit('cite', $event)"
        />
      </p>
    </template>
  </div>
</template>

<style scoped>
.rich-answer {
  color: #263244;
  font-size: 15px;
  line-height: 1.82;
  overflow-wrap: anywhere;
  font-feature-settings: 'kern' 1;
}

.rich-answer p {
  margin: 0 0 15px;
}

.rich-answer p:last-child {
  margin-bottom: 0;
}

.rich-answer strong {
  color: var(--ink);
  font-weight: 600;
}

.rich-answer h4 {
  margin: 26px 0 10px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.55;
  letter-spacing: 0.01em;
}

.rich-answer h4.level-1,
.rich-answer h4.level-2 {
  font-size: 18px;
}

.rich-answer h4:first-child {
  margin-top: 0;
}

.rich-answer ol,
.rich-answer ul {
  padding-left: 1.4em;
  margin: 0 0 15px;
}

.rich-answer li {
  padding-left: 3px;
  margin-bottom: 7px;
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
  padding: 12px 16px;
  margin: 16px 0;
  color: var(--ink-soft);
  background: linear-gradient(180deg, #faf8f2, #f7f4ed);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 10px;
  font-size: 14.5px;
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
</style>
