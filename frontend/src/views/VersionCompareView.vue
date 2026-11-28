<template>
  <section class="page version-page">
    <header class="page-head">
      <div>
        <span class="folio">02 / 政策版本</span>
        <h1>版本更替，条款有迹。</h1>
        <p class="page-subtitle">沿废止关系链对照新旧版本，定位每一条实质变化。</p>
      </div>
      <span class="phase-chip">Phase 1 · 对比骨架</span>
    </header>

    <div class="version-toolbar surface">
      <div class="toolbar-group">
        <span class="toolbar-label">效力筛选</span>
        <div class="filter-pills" aria-hidden="true">
          <span class="active">全部</span>
          <span>现行有效</span>
          <span>已废止</span>
          <span>待核验</span>
        </div>
      </div>
      <span class="toolbar-note">政策文档将在 Phase 2 入库后填充</span>
    </div>

    <section class="version-chain surface">
      <div class="chain-heading">
        <span class="folio">版本关系示例</span>
        <span class="status-tag is-active">关系链已建模</span>
      </div>

      <div class="chain-track">
        <article class="chain-node is-old">
          <div class="node-top">
            <span class="node-year">2020</span>
            <span class="status-tag is-repealed">已废止</span>
          </div>
          <h2>学生勤工助学管理办法</h2>
          <p>旧版 · 历史库保留</p>
        </article>

        <div class="chain-link" aria-hidden="true">
          <span>废止</span>
          <i></i>
        </div>

        <article class="chain-node is-current">
          <div class="node-top">
            <span class="node-year">2025</span>
            <span class="status-tag is-active">现行有效</span>
          </div>
          <h2>学生勤工助学管理办法</h2>
          <p>新版 · 进入问答主索引</p>
        </article>
      </div>
    </section>

    <div class="diff-grid">
      <article class="diff-column surface">
        <div class="diff-head">
          <div>
            <span class="diff-kicker">旧版文档</span>
            <h3>2020 版条款</h3>
          </div>
          <span class="status-tag is-repealed">已废止</span>
        </div>

        <div class="doc-meta" aria-hidden="true">
          <div><span>文号</span><i class="skeleton-line short"></i></div>
          <div><span>发布日期</span><i class="skeleton-line short"></i></div>
          <div><span>适用年级</span><i class="skeleton-line short"></i></div>
        </div>

        <div class="clause-stack">
          <div v-for="index in 3" :key="`old-${index}`" class="clause-card is-old">
            <span class="clause-no">第 {{ index + 1 }} 条</span>
            <div class="clause-lines" aria-hidden="true">
              <span class="skeleton-line"></span>
              <span class="skeleton-line medium"></span>
              <span class="skeleton-line short"></span>
            </div>
          </div>
        </div>
      </article>

      <article class="diff-column surface is-new">
        <div class="diff-head">
          <div>
            <span class="diff-kicker">新版文档</span>
            <h3>2025 版条款</h3>
          </div>
          <span class="status-tag is-active">现行有效</span>
        </div>

        <div class="doc-meta" aria-hidden="true">
          <div><span>文号</span><i class="skeleton-line short"></i></div>
          <div><span>发布日期</span><i class="skeleton-line short"></i></div>
          <div><span>适用年级</span><i class="skeleton-line short"></i></div>
        </div>

        <div class="clause-stack">
          <div v-for="index in 3" :key="`new-${index}`" class="clause-card is-new">
            <span class="clause-no">第 {{ index + 1 }} 条</span>
            <div class="clause-lines" aria-hidden="true">
              <span class="skeleton-line"></span>
              <span class="skeleton-line medium"></span>
              <span class="skeleton-line short"></span>
            </div>
          </div>
        </div>
      </article>
    </div>

    <div class="diff-footnote">
      <span aria-hidden="true">※</span>
      条款级 Diff、文号与废止依据将在政策文档入库后自动生成。
    </div>
  </section>
</template>

<style scoped>
.version-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 14px 18px;
  margin-bottom: 16px;
  box-shadow: none;
}

.toolbar-group {
  display: flex;
  align-items: center;
  gap: 15px;
  min-width: 0;
}

.toolbar-label {
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
  white-space: nowrap;
}

.filter-pills {
  display: flex;
  gap: 5px;
  padding: 3px;
  background: rgba(25, 36, 31, 0.045);
  border-radius: 999px;
}

.filter-pills span {
  padding: 4px 10px;
  color: var(--ink-faint);
  border-radius: 999px;
  font-size: 10px;
  white-space: nowrap;
}

.filter-pills .active {
  color: var(--ink);
  background: var(--surface-strong);
  box-shadow: 0 1px 3px rgba(25, 36, 31, 0.08);
  font-weight: 600;
}

.toolbar-note {
  color: var(--ink-faint);
  font-size: 10px;
  text-align: right;
}

.version-chain {
  padding: 18px 20px 22px;
  margin-bottom: 16px;
  background:
    radial-gradient(circle at 50% 30%, rgba(170, 134, 82, 0.09), transparent 38%),
    rgba(251, 248, 241, 0.9);
}

.chain-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 18px;
}

.chain-heading .folio {
  margin: 0;
  font-size: 10px;
}

.chain-track {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 112px minmax(0, 1fr);
  gap: 16px;
  align-items: center;
}

.chain-node {
  position: relative;
  padding: 16px 18px;
  overflow: hidden;
  background: rgba(255, 253, 248, 0.62);
  border: 1px solid var(--line);
}

.chain-node::before {
  position: absolute;
  top: 0;
  left: 0;
  width: 3px;
  height: 100%;
  content: '';
  background: var(--line-strong);
}

.chain-node.is-current::before {
  background: var(--cinnabar);
}

.node-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.node-year {
  color: var(--gold);
  font-family: Georgia, serif;
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 0.04em;
}

.chain-node h2 {
  margin: 8px 0 2px;
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 600;
}

.chain-node p {
  margin: 0;
  color: var(--ink-faint);
  font-size: 10px;
}

.chain-link {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: var(--cinnabar);
  font-size: 9px;
  letter-spacing: 0.16em;
}

.chain-link i {
  position: relative;
  display: block;
  width: 76%;
  height: 1px;
  background: linear-gradient(90deg, transparent, var(--cinnabar-soft), transparent);
}

.chain-link i::after {
  position: absolute;
  top: -3px;
  right: 0;
  width: 7px;
  height: 7px;
  content: '';
  border-top: 1px solid var(--cinnabar-soft);
  border-right: 1px solid var(--cinnabar-soft);
  transform: rotate(45deg);
}

.diff-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.diff-column {
  position: relative;
  padding: 20px;
  overflow: hidden;
}

.diff-column.is-new {
  border-top: 2px solid var(--cinnabar);
}

.diff-column:first-child {
  border-top: 2px solid var(--line-strong);
}

.diff-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  margin-bottom: 18px;
}

.diff-kicker {
  display: block;
  margin-bottom: 4px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.14em;
}

.diff-head h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 600;
}

.doc-meta {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  padding: 12px;
  margin-bottom: 14px;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
}

.doc-meta > div {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.doc-meta span {
  color: var(--ink-faint);
  font-size: 9px;
}

.doc-meta i {
  display: block;
  width: 70%;
}

.clause-stack {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.clause-card {
  padding: 14px;
  border: 1px solid var(--line);
  border-left: 2px solid var(--line);
}

.clause-card.is-old {
  background: rgba(25, 36, 31, 0.025);
}

.clause-card.is-new {
  background: rgba(159, 49, 40, 0.025);
  border-left-color: rgba(159, 49, 40, 0.35);
}

.clause-no {
  display: block;
  margin-bottom: 11px;
  color: var(--ink-faint);
  font-family: var(--font-display);
  font-size: 11px;
  letter-spacing: 0.08em;
}

.clause-lines {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.clause-lines .short {
  width: 44%;
}

.clause-lines .medium {
  width: 78%;
}

.diff-footnote {
  padding: 16px 4px;
  color: var(--ink-faint);
  font-size: 10px;
  text-align: center;
}

.diff-footnote span {
  margin-right: 6px;
  color: var(--cinnabar);
}

@media (max-width: 980px) {
  .chain-track {
    grid-template-columns: 1fr;
  }

  .chain-link {
    flex-direction: row;
    justify-content: flex-start;
    padding-left: 22px;
  }

  .chain-link i {
    width: 52px;
    transform: rotate(90deg);
  }

  .diff-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 680px) {
  .version-toolbar {
    align-items: flex-start;
    flex-direction: column;
    gap: 10px;
  }

  .toolbar-group {
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
  }

  .filter-pills {
    max-width: 100%;
    overflow-x: auto;
  }

  .toolbar-note {
    text-align: left;
  }

  .chain-heading {
    align-items: flex-start;
    flex-direction: column;
  }

  .doc-meta {
    grid-template-columns: 1fr;
  }

  .diff-column {
    padding: 16px;
  }
}
</style>
