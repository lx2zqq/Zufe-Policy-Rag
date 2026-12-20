<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'

import type { ConflictDetail, RuleSourceSpec } from '@/api/assistance'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import { safeExternalUrl } from '@/utils/display'

const props = withDefaults(
  defineProps<{
    sources: RuleSourceSpec[]
    sourceKeys?: string[]
    conflicts?: ConflictDetail[]
    compact?: boolean
  }>(),
  {
    sourceKeys: () => [],
    conflicts: () => [],
    compact: false,
  },
)

const emit = defineEmits<{
  navigate: []
}>()

const filteredSources = computed(() => {
  if (!props.sourceKeys.length) {
    return props.sources
  }
  const keySet = new Set(props.sourceKeys)
  return props.sources.filter((src) => keySet.has(src.source_key))
})

function sourceRoute(src: RuleSourceSpec) {
  if (src.kind === 'policy' && src.document_id) {
    return {
      path: '/versions',
      query: {
        doc: String(src.document_id),
        ...(src.clause_number ? { clause: src.clause_number } : {}),
      },
    }
  }
  if (src.kind === 'notice') {
    return {
      path: '/notices',
      query: { keyword: src.title },
    }
  }
  return null
}

function chipTitle(src: RuleSourceSpec): string {
  if (src.kind === 'policy') {
    const parts = [src.doc_number || src.title, src.clause_number].filter(Boolean)
    return parts.join(' · ')
  }
  return src.source_label || src.title
}
</script>

<template>
  <div class="evidence-wrap">
    <section
      v-for="conflict in conflicts"
      :key="conflict.condition_key"
      class="conflict-box"
    >
      <header class="conflict-head">
        <span class="conflict-tag">口径差异提示</span>
        <strong>{{ conflict.label }}</strong>
      </header>
      <p class="conflict-summary">{{ conflict.summary }}</p>
      <div class="conflict-grid">
        <article
          v-for="src in conflict.sources"
          :key="src.source_key"
          class="conflict-card"
        >
          <div class="conflict-card-head">
            <span class="kind-pill" :class="src.kind === 'policy' ? 'is-policy' : 'is-notice'">
              {{ src.kind === 'policy' ? '正式政策' : '办事指南/通知' }}
            </span>
            <RouterLink
              v-if="sourceRoute(src)"
              class="source-link"
              :to="sourceRoute(src)!"
              @click="emit('navigate')"
            >
              定位原文
            </RouterLink>
          </div>
          <h4>{{ src.doc_number ? `${src.doc_number} · ${src.title}` : src.title }}</h4>
          <span v-if="src.clause_number" class="clause-tag">{{ src.clause_number }}</span>
          <ClauseContent class="excerpt" :content="src.excerpt" compact />
        </article>
      </div>
    </section>

    <div v-if="filteredSources.length" class="chip-row" :class="{ 'is-compact': compact }">
      <template v-for="src in filteredSources" :key="src.source_key">
        <RouterLink
          v-if="sourceRoute(src)"
          class="evidence-chip"
          :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
          :to="sourceRoute(src)!"
          :title="src.excerpt"
          @click="emit('navigate')"
        >
          {{ chipTitle(src) }}
        </RouterLink>
        <a
          v-else-if="safeExternalUrl(src.source_url)"
          class="evidence-chip"
          :class="src.kind === 'notice' ? 'is-notice' : 'is-policy'"
          :href="safeExternalUrl(src.source_url)!"
          target="_blank"
          rel="noopener noreferrer"
          :title="src.excerpt"
        >
          {{ chipTitle(src) }}
        </a>
        <span
          v-else
          class="evidence-chip is-static"
          :title="src.excerpt"
        >
          {{ chipTitle(src) }}
        </span>
      </template>
    </div>
  </div>
</template>

<style scoped>
.evidence-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.conflict-box {
  padding: 12px 14px;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.22);
  border-radius: 12px;
}

.conflict-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.conflict-head strong {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 600;
}

.conflict-tag {
  padding: 2px 8px;
  color: #fff;
  background: var(--amber);
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.conflict-summary {
  margin: 0 0 10px;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
}

.conflict-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.conflict-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.08);
  border-radius: 10px;
}

.conflict-card-head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
}

.kind-pill {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.kind-pill.is-policy {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.kind-pill.is-notice {
  color: var(--amber);
  background: var(--amber-faint);
}

.source-link {
  color: var(--indigo);
  font-size: 12px;
  font-weight: 600;
}

.source-link:hover {
  text-decoration: underline;
}

.conflict-card h4 {
  margin: 0;
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.45;
}

.clause-tag {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.excerpt {
  color: var(--ink-soft);
}

.excerpt :deep(.clause-paragraph) {
  font-size: 12.5px;
  line-height: 1.6;
}

.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.evidence-chip {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.5;
  text-decoration: none;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.evidence-chip.is-policy {
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.14);
}

.evidence-chip.is-policy:hover {
  background: var(--indigo-soft);
}

.evidence-chip.is-notice {
  color: var(--amber);
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.18);
}

.evidence-chip.is-static {
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid var(--line);
}

.chip-row.is-compact .evidence-chip {
  padding: 1px 8px;
  font-size: 11.5px;
}

@media (max-width: 640px) {
  .conflict-grid {
    grid-template-columns: 1fr;
  }
}
</style>
