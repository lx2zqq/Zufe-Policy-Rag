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
    {
      label: '申请材料',
      value: item.steps.materials,
      hint: '以办事指南与正式政策列明的材料为准。',
    },
    {
      label: '办理地点',
      value: item.steps.location,
      hint: '需登录或动态加载的栏目不自动抓取。',
    },
    {
      label: '办理时限',
      value: item.steps.deadline,
      hint: '截止日期仅作当年办理参考，不上升为长期政策。',
    },
    {
      label: '依据条款',
      value: item.steps.basis_clauses,
      hint: '正式政策入库后回填条款编号与原文链接。',
    },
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
    loadError.value = errorMessage(error, '办事流程加载失败')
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
  <section class="page process-page">
    <header class="page-head">
      <div>
        <span class="folio">03 / 办事流程</span>
        <h1>把流程拆开，按步骤办。</h1>
        <p class="page-subtitle">
          步骤、材料、地点、时限与依据条款，逐项对照公开办事指南。
        </p>
      </div>
      <span class="phase-chip">Phase 5 · 结构化清单</span>
    </header>

    <div v-if="loading" class="process-loading surface">
      <span v-for="index in 5" :key="index" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="process-error surface">{{ loadError }}</p>

    <div v-else-if="!processes.length" class="empty surface">
      <div>
        <div class="empty-mark" aria-hidden="true">流</div>
        <strong>流程清单尚未入库</strong>
        <p>请先完成办事指南解析与知识库初始化。</p>
      </div>
    </div>

    <div v-else class="process-layout">
      <aside class="process-list surface">
        <div class="panel-heading">
          <h2>常见事项</h2>
          <span class="panel-kicker">{{ processes.length }} 项</span>
        </div>

        <div class="category-strip">
          <button
            v-for="category in categories"
            :key="category"
            type="button"
            class="category-chip"
            :class="{ active: activeCategory === category }"
            @click="selectCategory(category)"
          >
            {{ category }}
            <small>{{ categoryCount(category) }}</small>
          </button>
        </div>

        <div class="list-body">
          <button
            v-for="(item, index) in filteredProcesses"
            :key="item.id"
            type="button"
            class="process-item"
            :class="{ active: item.id === activeId }"
            @click="selectProcess(item)"
          >
            <span class="item-index">{{ String(index + 1).padStart(2, '0') }}</span>
            <span class="item-main">
              <strong>{{ item.process_name }}</strong>
              <small>{{ item.category ?? '未分类' }}</small>
              <span v-if="isMissingField(item.steps.materials)" class="item-note">
                部分字段待核验
              </span>
            </span>
            <span class="item-arrow" aria-hidden="true">›</span>
          </button>
        </div>

        <div class="list-foot">
          <span>依据公开办事指南整理</span>
          <span class="status-tag">只呈现原文</span>
        </div>
      </aside>

      <section v-if="activeProcess" ref="detailRef" class="process-detail surface">
        <div class="detail-head">
          <div>
            <span class="detail-kicker">
              {{ activeProcess.category ?? '未分类' }} · 结构化清单
            </span>
            <h2>{{ activeProcess.process_name }}</h2>
            <p class="detail-updated">
              更新于 {{ formatDateTime(activeProcess.updated_at) }}
            </p>
          </div>
          <span
            class="status-tag"
            :class="missingFactCount || stepsMissing ? 'is-pending' : 'is-active'"
          >
            {{ missingFactCount || stepsMissing ? '部分字段待核验' : '字段完整' }}
          </span>
        </div>

        <div class="detail-body">
          <div class="step-section">
            <div class="section-label">
              <span>办理步骤</span>
              <i></i>
            </div>

            <div v-if="stepsMissing" class="missing-block">
              <span class="missing-mark">未</span>
              <div>
                <strong>未在公开材料中找到办理步骤</strong>
                <p>系统不对缺失步骤进行推测补全，请以学校正式通知与办事窗口说明为准。</p>
              </div>
            </div>

            <div v-else class="step-track">
              <div
                v-for="(step, index) in activeProcess.steps.steps"
                :key="index"
                class="step-node"
              >
                <span class="step-number">{{ String(index + 1).padStart(2, '0') }}</span>
                <p>{{ step }}</p>
              </div>
            </div>
          </div>

          <div class="fact-grid">
            <article
              v-for="fact in factItems"
              :key="fact.label"
              class="fact-card"
              :class="{ 'is-missing': isMissingField(fact.value) }"
            >
              <span class="fact-label">{{ fact.label }}</span>
              <strong>{{ fact.value }}</strong>
              <p>
                {{
                  isMissingField(fact.value)
                    ? '公开材料未提供，系统不做推测补全。'
                    : fact.hint
                }}
              </p>
            </article>
          </div>

          <div class="basis-strip">
            <span class="basis-mark" aria-hidden="true">据</span>
            <div>
              <strong>来源与时效分开标注</strong>
              <p>
                缺失字段固定标注“未在公开材料中找到”；通知中的截止日期、办理地点仅作当年办理参考。
              </p>
            </div>
          </div>

          <div class="source-strip">
            <span class="source-label">关联来源</span>
            <span v-if="activeProcess.source_doc_ids.length" class="source-group">
              政策
              <i v-for="docId in activeProcess.source_doc_ids" :key="docId">#{{ docId }}</i>
            </span>
            <span v-if="activeProcess.source_notice_ids.length" class="source-group">
              通知
              <i v-for="noticeId in activeProcess.source_notice_ids" :key="noticeId">
                #{{ noticeId }}
              </i>
            </span>
            <span
              v-if="
                !activeProcess.source_doc_ids.length &&
                !activeProcess.source_notice_ids.length
              "
              class="source-empty"
            >
              未关联来源编号
            </span>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.process-loading {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 30px;
}

.process-error {
  padding: 24px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 11px;
}

.process-layout {
  display: grid;
  grid-template-columns: 292px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.process-list {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.category-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--line);
}

.category-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 9px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease;
}

.category-chip small {
  font-family: Georgia, serif;
  font-size: 8px;
  opacity: 0.7;
}

.category-chip:hover {
  color: var(--ink-soft);
  border-color: var(--line);
}

.category-chip.active {
  color: var(--surface-strong);
  background: var(--ink);
}

.list-body {
  flex: 1;
  padding: 6px 10px 10px;
}

.process-item {
  position: relative;
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 12px 9px;
  color: var(--ink);
  text-align: left;
  background: transparent;
  border: 0;
  border-bottom: 1px solid rgba(25, 36, 31, 0.06);
  cursor: pointer;
  transition: background-color 0.18s ease;
}

.process-item:last-child {
  border-bottom: 0;
}

.process-item:hover {
  background: rgba(25, 36, 31, 0.035);
}

.process-item.active {
  background: rgba(159, 49, 40, 0.055);
}

.process-item.active::before {
  position: absolute;
  top: 9px;
  bottom: 9px;
  left: 0;
  width: 2px;
  content: '';
  background: var(--cinnabar);
}

.item-index {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 9px;
}

.item-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.item-main strong {
  font-size: 12px;
  font-weight: 600;
}

.item-main small {
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.05em;
}

.item-note {
  color: #9b631f;
  font-size: 8px;
}

.item-arrow {
  color: var(--line-strong);
  font-family: var(--font-display);
  font-size: 18px;
}

.process-item.active .item-arrow {
  color: var(--cinnabar);
}

.list-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 14px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 9px;
  letter-spacing: 0.04em;
}

.list-foot .status-tag {
  font-size: 8px;
}

.process-detail {
  overflow: hidden;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 20px 22px;
  border-bottom: 1px solid var(--line);
  background:
    radial-gradient(circle at 82% 16%, rgba(170, 134, 82, 0.09), transparent 32%),
    rgba(251, 248, 241, 0.5);
}

.detail-kicker {
  display: block;
  margin-bottom: 5px;
  color: var(--cinnabar);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

.detail-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(24px, 2.4vw, 32px);
  font-weight: 600;
  letter-spacing: -0.02em;
}

.detail-updated {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
}

.detail-body {
  padding: 20px 22px 22px;
}

.section-label {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.section-label i {
  flex: 1;
  height: 1px;
  background: var(--line);
}

.missing-block {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 13px 14px;
  background: rgba(25, 36, 31, 0.03);
  border: 1px dashed var(--line-strong);
}

.missing-mark {
  display: grid;
  flex: 0 0 auto;
  width: 27px;
  height: 27px;
  color: var(--ink-faint);
  border: 1px solid var(--line-strong);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 10px;
  place-items: center;
}

.missing-block strong {
  display: block;
  color: var(--ink-soft);
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.missing-block p {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  line-height: 1.7;
}

.step-track {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.step-node {
  position: relative;
  padding: 13px;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
}

.step-node:not(:last-child)::after {
  position: absolute;
  top: 27px;
  right: -11px;
  z-index: 1;
  width: 11px;
  height: 1px;
  content: '';
  background: var(--line-strong);
}

.step-number {
  display: inline-grid;
  width: 27px;
  height: 27px;
  margin-bottom: 10px;
  color: var(--cinnabar);
  border: 1px solid rgba(159, 49, 40, 0.3);
  border-radius: 50%;
  font-family: Georgia, serif;
  font-size: 8px;
  place-items: center;
}

.step-node p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 10px;
  line-height: 1.75;
}

.fact-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
  margin-top: 16px;
}

.fact-card {
  padding: 13px 14px;
  background: rgba(255, 253, 248, 0.6);
  border: 1px solid var(--line);
}

.fact-card.is-missing {
  background: rgba(25, 36, 31, 0.02);
  border-style: dashed;
}

.fact-label {
  display: block;
  margin-bottom: 5px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.fact-card strong {
  display: block;
  color: var(--ink-soft);
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.6;
}

.fact-card.is-missing strong {
  color: var(--ink-faint);
  font-family: var(--font-sans);
  font-size: 11px;
  font-weight: 400;
}

.fact-card p {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  line-height: 1.7;
}

.basis-strip {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 13px 14px;
  margin-top: 16px;
  background: rgba(25, 36, 31, 0.04);
  border-left: 2px solid var(--cinnabar);
}

.basis-mark {
  display: grid;
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 11px;
  place-items: center;
}

.basis-strip strong {
  display: block;
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.basis-strip p {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  line-height: 1.7;
}

.source-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px 12px;
  padding-top: 13px;
  margin-top: 14px;
  border-top: 1px solid var(--line);
}

.source-label {
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.source-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--ink-faint);
  font-size: 9px;
}

.source-group i {
  padding: 1px 5px;
  color: var(--ink-soft);
  background: rgba(25, 36, 31, 0.05);
  border-radius: 2px;
  font-family: Georgia, serif;
  font-size: 8px;
  font-style: normal;
}

.source-empty {
  color: var(--ink-faint);
  font-size: 9px;
}

@media (max-width: 1080px) {
  .process-layout {
    grid-template-columns: 250px minmax(0, 1fr);
  }
}

@media (max-width: 860px) {
  .process-layout {
    grid-template-columns: 1fr;
  }

  .list-body {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 2px;
    padding: 8px;
  }

  .process-item {
    border: 1px solid rgba(25, 36, 31, 0.06);
  }

  .process-item.active::before {
    top: 0;
    bottom: 0;
  }

  .list-foot {
    display: none;
  }
}

@media (max-width: 660px) {
  .list-body {
    grid-template-columns: 1fr;
  }

  .detail-head {
    align-items: flex-start;
    flex-direction: column;
    padding: 17px;
  }

  .detail-body {
    padding: 17px;
  }

  .step-track,
  .fact-grid {
    grid-template-columns: 1fr;
  }

  .step-node:not(:last-child)::after {
    top: auto;
    right: auto;
    bottom: -11px;
    left: 26px;
    width: 1px;
    height: 11px;
  }
}
</style>
