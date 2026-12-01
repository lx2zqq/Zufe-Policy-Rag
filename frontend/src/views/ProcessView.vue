<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'

import { listProcesses } from '@/api/processes'
import type { ProcessChecklistItem } from '@/api/processes'
import { errorMessage, formatDateTime, isMissingField } from '@/utils/display'

const processes = ref<ProcessChecklistItem[]>([])
const loading = ref(true)
const loadError = ref('')
const activeCategory = ref('全部')
const activeId = ref<number | null>(null)
const detailRef = ref<HTMLElement | null>(null)

const categories = computed(() => {
  const values = Array.from(
    new Set(
      processes.value
        .map((item) => item.category)
        .filter((category): category is string => Boolean(category)),
    ),
  )
  return ['全部', ...values]
})

const filteredProcesses = computed(() => {
  if (activeCategory.value === '全部') {
    return processes.value
  }
  return processes.value.filter((item) => item.category === activeCategory.value)
})

const activeProcess = computed(
  () => processes.value.find((item) => item.id === activeId.value) ?? null,
)

const factItems = computed(() => {
  const item = activeProcess.value
  if (!item) {
    return []
  }
  return [
    { label: '申请材料', value: item.steps.materials },
    { label: '办理地点', value: item.steps.location },
    { label: '办理时限', value: item.steps.deadline },
    { label: '依据条款', value: item.steps.basis_clauses },
  ]
})

const missingFactCount = computed(
  () => factItems.value.filter((fact) => isMissingField(fact.value)).length,
)

const stepsMissing = computed(() => {
  const item = activeProcess.value
  if (!item) {
    return true
  }
  return item.steps.steps.every((step) => isMissingField(step))
})

onMounted(() => {
  void loadProcesses()
})

async function loadProcesses(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    processes.value = await listProcesses()
    activeId.value = processes.value[0]?.id ?? null
  } catch (error) {
    loadError.value = errorMessage(error, '办事清单加载失败')
  } finally {
    loading.value = false
  }
}

function selectCategory(category: string): void {
  activeCategory.value = category
  const first = filteredProcesses.value[0]
  if (first) {
    activeId.value = first.id
  }
}

function selectProcess(item: ProcessChecklistItem): void {
  activeId.value = item.id
  if (window.matchMedia('(max-width: 860px)').matches) {
    void nextTick(() => {
      detailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

function categoryCount(category: string): number {
  if (category === '全部') {
    return processes.value.length
  }
  return processes.value.filter((item) => item.category === category).length
}
</script>

<template>
  <section class="page-shell process-page">
    <div class="filter-bar">
      <div class="category-pills" role="group" aria-label="事项分类">
        <button
          v-for="category in categories"
          :key="category"
          type="button"
          :class="{ active: activeCategory === category }"
          @click="selectCategory(category)"
        >
          {{ category }}
          <span>{{ categoryCount(category) }}</span>
        </button>
      </div>
      <span class="filter-count">{{ filteredProcesses.length }} 项</span>
    </div>

    <div v-if="loading" class="loading-panel surface">
      <span v-for="index in 5" :key="index" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="error-panel surface">{{ loadError }}</p>

    <div v-else-if="!processes.length" class="empty surface">
      <div>
        <strong>暂无办事清单</strong>
        <p>完成办事指南解析后会显示在这里</p>
      </div>
    </div>

    <div v-else class="process-layout">
      <aside class="process-list surface">
        <div class="list-head">
          <span>事项</span>
          <span>{{ processes.length }}</span>
        </div>

        <div class="list-body">
          <button
            v-for="item in filteredProcesses"
            :key="item.id"
            type="button"
            class="process-item"
            :class="{ active: item.id === activeId }"
            @click="selectProcess(item)"
          >
            <span class="item-main">
              <strong>{{ item.process_name }}</strong>
              <small>{{ item.category ?? '未分类' }}</small>
            </span>
          </button>
        </div>
      </aside>

      <section v-if="activeProcess" ref="detailRef" class="process-detail surface">
        <header class="detail-head">
          <div>
            <span class="detail-category">{{ activeProcess.category ?? '未分类' }}</span>
            <h2>{{ activeProcess.process_name }}</h2>
          </div>
          <span
            class="status-tag"
            :class="missingFactCount || stepsMissing ? 'is-pending' : 'is-active'"
          >
            {{ missingFactCount || stepsMissing ? '待核验' : '完整' }}
          </span>
        </header>

        <div class="detail-body">
          <section class="step-section">
            <h3>办理步骤</h3>

            <p v-if="stepsMissing" class="missing-line">未在公开材料中找到</p>

            <ol v-else class="step-list">
              <li
                v-for="(step, index) in activeProcess.steps.steps"
                :key="index"
              >
                <span class="step-number">{{ index + 1 }}</span>
                <p>{{ step }}</p>
              </li>
            </ol>
          </section>

          <div class="fact-grid">
            <article
              v-for="fact in factItems"
              :key="fact.label"
              class="fact-card"
              :class="{ 'is-missing': isMissingField(fact.value) }"
            >
              <span>{{ fact.label }}</span>
              <strong>{{ fact.value }}</strong>
            </article>
          </div>

          <footer class="detail-foot">
            <span>更新于 {{ formatDateTime(activeProcess.updated_at) }}</span>
            <div class="source-list">
              <span v-for="docId in activeProcess.source_doc_ids" :key="`doc-${docId}`">
                政策 #{{ docId }}
              </span>
              <span v-for="noticeId in activeProcess.source_notice_ids" :key="`notice-${noticeId}`">
                通知 #{{ noticeId }}
              </span>
            </div>
          </footer>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.process-page {
  padding-top: 18px;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.category-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 3px;
  background: rgba(15, 23, 42, 0.045);
  border-radius: 999px;
}

.category-pills button {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 5px 11px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    box-shadow 0.18s ease;
}

.category-pills button:hover {
  color: var(--ink-soft);
}

.category-pills button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.1);
  font-weight: 500;
}

.category-pills button span {
  color: var(--ink-muted);
  font-size: 10px;
}

.filter-count {
  color: var(--ink-muted);
  font-size: 11px;
}

.loading-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 28px;
}

.error-panel {
  padding: 24px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
}

.process-layout {
  display: grid;
  grid-template-columns: minmax(240px, 0.68fr) minmax(0, 1.32fr);
  gap: 12px;
  align-items: start;
}

.process-list,
.process-detail {
  overflow: hidden;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  color: var(--ink-faint);
  border-bottom: 1px solid var(--line);
  font-size: 11px;
}

.list-body {
  display: flex;
  flex-direction: column;
  padding: 6px;
}

.process-item {
  display: flex;
  gap: 8px;
  align-items: center;
  width: 100%;
  padding: 10px 11px;
  text-align: left;
  background: transparent;
  border: 0;
  border-radius: 9px;
  cursor: pointer;
  transition: background-color 0.18s ease;
}

.process-item:hover {
  background: var(--surface-muted);
}

.process-item.active {
  background: var(--indigo-faint);
}

.item-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.item-main strong {
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
}

.process-item.active .item-main strong {
  color: var(--indigo);
}

.item-main small {
  color: var(--ink-muted);
  font-size: 10px;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 20px 22px 16px;
  border-bottom: 1px solid var(--line);
}

.detail-category {
  display: block;
  margin-bottom: 3px;
  color: var(--ink-muted);
  font-size: 11px;
}

.detail-head h2 {
  margin: 0;
  color: var(--ink);
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.02em;
}

.detail-body {
  padding: 20px 22px 24px;
}

.step-section h3,
.reader-section h3 {
  margin: 0 0 10px;
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 500;
}

.missing-line {
  padding: 13px 14px;
  margin: 0;
  color: var(--ink-muted);
  background: var(--surface-muted);
  border-radius: 9px;
  font-size: 12px;
}

.step-list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.step-list li {
  display: flex;
  gap: 11px;
  align-items: flex-start;
  padding: 9px 0;
  border-bottom: 1px solid var(--line);
}

.step-list li:last-child {
  border-bottom: 0;
}

.step-number {
  display: grid;
  flex: 0 0 auto;
  width: 22px;
  height: 22px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border-radius: 50%;
  font-size: 10px;
  font-weight: 600;
  place-items: center;
}

.step-list p {
  margin: 1px 0 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
}

.fact-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-top: 22px;
}

.fact-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 13px;
  background: var(--surface-muted);
  border-radius: 9px;
}

.fact-card > span {
  color: var(--ink-faint);
  font-size: 10px;
}

.fact-card strong {
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.6;
}

.fact-card.is-missing {
  background: var(--bg);
  border: 1px dashed var(--line);
}

.fact-card.is-missing strong {
  color: var(--ink-muted);
  font-weight: 400;
}

.detail-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  align-items: center;
  justify-content: space-between;
  padding-top: 14px;
  margin-top: 20px;
  color: var(--ink-muted);
  border-top: 1px solid var(--line);
  font-size: 10px;
}

.source-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.source-list span {
  padding: 1px 6px;
  background: var(--surface-muted);
  border-radius: 4px;
}

@media (max-width: 860px) {
  .process-layout {
    grid-template-columns: 1fr;
  }

  .process-detail {
    margin-top: 2px;
  }
}

@media (max-width: 620px) {
  .category-pills {
    max-width: 100%;
    overflow-x: auto;
  }

  .category-pills button {
    flex: 0 0 auto;
  }

  .detail-head {
    padding: 16px 16px 13px;
  }

  .detail-head h2 {
    font-size: 19px;
  }

  .detail-body {
    padding: 16px;
  }

  .fact-grid {
    grid-template-columns: 1fr;
  }
}
</style>
