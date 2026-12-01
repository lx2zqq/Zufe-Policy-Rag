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
  color: var(--ink);
  font-size: 15px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.rich-answer p {
  margin: 0 0 13px;
}

.rich-answer p:last-child {
  margin-bottom: 0;
}

.rich-answer h4 {
  margin: 22px 0 9px;
  font-family: var(--font-sans);
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.rich-answer h4.level-1,
.rich-answer h4.level-2 {
  font-size: 18px;
}

.rich-answer ol,
.rich-answer ul {
  padding-left: 22px;
  margin: 0 0 13px;
}

.rich-answer li {
  padding-left: 3px;
  margin-bottom: 6px;
}

.rich-answer li::marker {
  color: var(--indigo);
  font-family: Georgia, serif;
  font-size: 0.9em;
}

.rich-answer blockquote {
  padding: 10px 14px;
  margin: 14px 0;
  color: var(--ink-soft);
  background: var(--indigo-faint);
  border-left: 2px solid var(--indigo);
  border-radius: 0 8px 8px 0;
}

.rich-answer blockquote p {
  margin: 0;
}

.rich-answer hr {
  height: 1px;
  margin: 20px 0;
  background: var(--line);
  border: 0;
}
</style>
