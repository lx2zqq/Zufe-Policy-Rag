<script setup lang="ts">
import { computed, ref } from 'vue'

const processes = [
  { name: '缓考申请', category: '教学事务' },
  { name: '勤工助学申请', category: '学生资助' },
  { name: '学籍异动办理', category: '学籍管理' },
  { name: '成绩证明开具', category: '教学服务' },
  { name: '奖助学金申请', category: '学生资助' },
]

const activeIndex = ref(0)
const activeProcess = computed(() => processes[activeIndex.value])
</script>

<template>
  <section class="page process-page">
    <header class="page-head">
      <div>
        <span class="folio">03 / 办事流程</span>
        <h1>把流程拆开，按步骤办。</h1>
        <p class="page-subtitle">步骤、材料、地点、时限与依据条款，逐项对照公开办事指南。</p>
      </div>
      <span class="phase-chip">Phase 1 · 清单骨架</span>
    </header>

    <div class="process-layout">
      <aside class="process-list surface">
        <div class="panel-heading">
          <h2>常见事项</h2>
          <span class="panel-kicker">5 项</span>
        </div>

        <div class="list-body">
          <button
            v-for="(process, index) in processes"
            :key="process.name"
            type="button"
            class="process-item"
            :class="{ active: index === activeIndex }"
            @click="activeIndex = index"
          >
            <span class="item-index">{{ String(index + 1).padStart(2, '0') }}</span>
            <span class="item-main">
              <strong>{{ process.name }}</strong>
              <small>{{ process.category }}</small>
            </span>
            <span class="item-arrow" aria-hidden="true">›</span>
          </button>
        </div>

        <div class="list-foot">
          <span>依据公开办事指南整理</span>
          <span class="status-tag">待入库</span>
        </div>
      </aside>

      <section class="process-detail surface">
        <div class="detail-head">
          <div>
            <span class="detail-kicker">{{ activeProcess.category }} · 结构示例</span>
            <h2>{{ activeProcess.name }}</h2>
          </div>
          <span class="status-tag is-notice">Phase 2 提取</span>
        </div>

        <div class="detail-body">
          <div class="step-section">
            <div class="section-label">
              <span>办理步骤</span>
              <i></i>
            </div>

            <div class="step-track" aria-hidden="true">
              <div v-for="index in 3" :key="index" class="step-node">
                <span class="step-number">{{ String(index).padStart(2, '0') }}</span>
                <div class="step-copy">
                  <span class="skeleton-line"></span>
                  <span class="skeleton-line short"></span>
                </div>
              </div>
            </div>
          </div>

          <div class="fact-grid">
            <div class="fact-card">
              <span class="fact-label">申请材料</span>
              <strong>未在公开材料中找到</strong>
              <p>材料清单将在办事指南解析后载入。</p>
            </div>
            <div class="fact-card">
              <span class="fact-label">办理地点</span>
              <strong>未在公开材料中找到</strong>
              <p>需登录或动态加载的栏目不自动抓取。</p>
            </div>
            <div class="fact-card">
              <span class="fact-label">办理时限</span>
              <strong>未在公开材料中找到</strong>
              <p>截止日期仅作当年办理参考。</p>
            </div>
            <div class="fact-card">
              <span class="fact-label">依据条款</span>
              <strong>待关联</strong>
              <p>正式政策入库后回填条款编号与原文链接。</p>
            </div>
          </div>

          <div class="basis-strip">
            <span class="basis-mark" aria-hidden="true">据</span>
            <div>
              <strong>来源与时效分开标注</strong>
              <p>流程字段缺失时固定标注“未在公开材料中找到”，不进行推测补全。</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.process-layout {
  display: grid;
  grid-template-columns: 292px minmax(0, 1fr);
  gap: 16px;
  align-items: stretch;
}

.process-list {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.list-body {
  flex: 1;
  padding: 10px;
}

.process-item {
  position: relative;
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 13px 10px;
  color: var(--ink);
  text-align: left;
  background: transparent;
  border: 0;
  border-bottom: 1px solid rgba(25, 36, 31, 0.06);
  cursor: pointer;
  transition:
    background-color 0.2s ease,
    color 0.2s ease;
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
  top: 10px;
  bottom: 10px;
  left: 0;
  width: 2px;
  content: '';
  background: var(--cinnabar);
}

.item-index {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 10px;
}

.item-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.item-main strong {
  font-size: 13px;
  font-weight: 600;
}

.item-main small {
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.08em;
}

.item-arrow {
  color: var(--line-strong);
  font-family: var(--font-display);
  font-size: 19px;
}

.process-item.active .item-arrow {
  color: var(--cinnabar);
}

.list-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 13px 16px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 9px;
  letter-spacing: 0.06em;
}

.process-detail {
  overflow: hidden;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 22px 24px;
  border-bottom: 1px solid var(--line);
  background:
    radial-gradient(circle at 82% 16%, rgba(170, 134, 82, 0.09), transparent 32%),
    rgba(251, 248, 241, 0.5);
}

.detail-kicker {
  display: block;
  margin-bottom: 6px;
  color: var(--cinnabar);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.14em;
}

.detail-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(25px, 2.5vw, 34px);
  font-weight: 600;
  letter-spacing: -0.02em;
}

.detail-body {
  padding: 22px 24px 24px;
}

.section-label {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

.section-label i {
  flex: 1;
  height: 1px;
  background: var(--line);
}

.step-track {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.step-node {
  position: relative;
  padding: 15px;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
}

.step-node:not(:last-child)::after {
  position: absolute;
  top: 30px;
  right: -13px;
  z-index: 1;
  width: 13px;
  height: 1px;
  content: '';
  background: var(--line-strong);
}

.step-number {
  display: inline-grid;
  width: 30px;
  height: 30px;
  margin-bottom: 16px;
  color: var(--cinnabar);
  border: 1px solid rgba(159, 49, 40, 0.3);
  border-radius: 50%;
  font-family: Georgia, serif;
  font-size: 9px;
  place-items: center;
}

.step-copy {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.step-copy .short {
  width: 55%;
}

.fact-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 18px;
}

.fact-card {
  padding: 15px 16px;
  background: rgba(255, 253, 248, 0.6);
  border: 1px solid var(--line);
}

.fact-label {
  display: block;
  margin-bottom: 7px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

.fact-card strong {
  display: block;
  color: var(--ink-soft);
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
}

.fact-card p {
  margin: 5px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
  line-height: 1.75;
}

.basis-strip {
  display: flex;
  align-items: flex-start;
  gap: 13px;
  padding: 15px 16px;
  margin-top: 18px;
  background: rgba(25, 36, 31, 0.045);
  border-left: 2px solid var(--cinnabar);
}

.basis-mark {
  display: grid;
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 12px;
  place-items: center;
}

.basis-strip strong {
  display: block;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
}

.basis-strip p {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
  line-height: 1.75;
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
    padding: 18px;
  }

  .detail-body {
    padding: 18px;
  }

  .step-track,
  .fact-grid {
    grid-template-columns: 1fr;
  }

  .step-node:not(:last-child)::after {
    top: auto;
    right: auto;
    bottom: -13px;
    left: 29px;
    width: 1px;
    height: 13px;
  }
}
</style>
