<template>
  <section class="page notice-page">
    <header class="page-head">
      <div>
        <span class="folio">04 / 时效通知</span>
        <h1>新近动态，标明来处。</h1>
        <p class="page-subtitle">通知、办事指南与校历快照单独成库，保留发布时间和抓取时间。</p>
      </div>
      <span class="phase-chip">Phase 1 · 通知骨架</span>
    </header>

    <div class="channel-strip">
      <article class="channel-card surface">
        <span class="channel-mark">通</span>
        <div>
          <strong>学生处通知</strong>
          <p>勤工助学、奖助学金等公告</p>
        </div>
        <span class="status-tag">待采集</span>
      </article>
      <article class="channel-card surface">
        <span class="channel-mark">教</span>
        <div>
          <strong>教务处通知</strong>
          <p>缓考、学籍与教学安排</p>
        </div>
        <span class="status-tag">待采集</span>
      </article>
      <article class="channel-card surface">
        <span class="channel-mark">历</span>
        <div>
          <strong>校历快照</strong>
          <p>2026–2027 学年</p>
        </div>
        <span class="status-tag">待采集</span>
      </article>
    </div>

    <div class="notice-layout">
      <section class="notice-stream surface">
        <div class="panel-heading">
          <h2>最新通知</h2>
          <div class="stream-filters" aria-hidden="true">
            <span class="active">全部</span>
            <span>通知</span>
            <span>指南</span>
          </div>
        </div>

        <div class="stream-body">
          <div class="timeline" aria-hidden="true">
            <div v-for="index in 3" :key="index" class="timeline-row">
              <div class="timeline-axis">
                <span class="timeline-dot"></span>
                <i></i>
              </div>
              <div class="timeline-card">
                <div class="timeline-meta">
                  <span class="skeleton-line tag"></span>
                  <span class="skeleton-line date"></span>
                </div>
                <span class="skeleton-line title"></span>
                <span class="skeleton-line"></span>
                <span class="skeleton-line medium"></span>
                <div class="timeline-foot">
                  <span>抓取时间</span>
                  <span>—</span>
                </div>
              </div>
            </div>
          </div>

          <div class="stream-empty">
            <span class="empty-glyph">时</span>
            <div>
              <strong>通知快照等待入库</strong>
              <p>白名单栏目采集与校历解析将在 Phase 2 接入。</p>
            </div>
          </div>
        </div>
      </section>

      <aside class="calendar surface">
        <div class="calendar-head">
          <div>
            <span class="calendar-kicker">校历快照</span>
            <h2>2026–2027</h2>
            <p>学年</p>
          </div>
          <span class="calendar-seal" aria-hidden="true">历</span>
        </div>

        <div class="semester">
          <div class="semester-head">
            <span>第一学期</span>
            <small>待解析</small>
          </div>
          <div class="semester-lines" aria-hidden="true">
            <i v-for="index in 5" :key="`first-${index}`"></i>
          </div>
        </div>

        <div class="semester">
          <div class="semester-head">
            <span>第二学期</span>
            <small>待解析</small>
          </div>
          <div class="semester-lines" aria-hidden="true">
            <i v-for="index in 5" :key="`second-${index}`"></i>
          </div>
        </div>

        <div class="calendar-foot">
          <span class="status-tag is-notice">时效标签</span>
          <p>过期通知将自动标记，避免被误用为长期政策。</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.channel-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.channel-card {
  display: flex;
  align-items: center;
  gap: 13px;
  padding: 15px 16px;
  box-shadow: none;
}

.channel-mark {
  display: grid;
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.055);
  border: 1px solid rgba(159, 49, 40, 0.2);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.channel-card > div {
  flex: 1;
  min-width: 0;
}

.channel-card strong {
  display: block;
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
}

.channel-card p {
  margin: 1px 0 0;
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 9px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notice-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(270px, 0.75fr);
  gap: 16px;
  align-items: stretch;
}

.notice-stream {
  min-height: 500px;
  overflow: hidden;
}

.stream-filters {
  display: flex;
  gap: 9px;
  color: var(--ink-faint);
  font-size: 10px;
}

.stream-filters span {
  padding-bottom: 2px;
  border-bottom: 1px solid transparent;
}

.stream-filters .active {
  color: var(--cinnabar);
  border-bottom-color: var(--cinnabar);
}

.stream-body {
  position: relative;
  padding: 20px 22px;
}

.timeline {
  display: flex;
  flex-direction: column;
}

.timeline-row {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 10px;
}

.timeline-axis {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.timeline-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-top: 9px;
  background: var(--surface);
  border: 1px solid var(--line-strong);
  border-radius: 50%;
}

.timeline-row:first-child .timeline-dot {
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.timeline-axis i {
  width: 1px;
  height: calc(100% - 7px);
  background: var(--line);
}

.timeline-card {
  padding: 13px 14px;
  margin-bottom: 12px;
  background: rgba(255, 253, 248, 0.52);
  border: 1px solid var(--line);
}

.timeline-meta {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 13px;
}

.timeline-meta .tag {
  width: 54px;
  height: 7px;
}

.timeline-meta .date {
  width: 72px;
  height: 6px;
}

.timeline-card > .title {
  display: block;
  width: 58%;
  height: 11px;
  margin-bottom: 11px;
}

.timeline-card > .skeleton-line {
  display: block;
  width: 92%;
  margin-bottom: 8px;
}

.timeline-card > .skeleton-line.medium {
  width: 73%;
}

.timeline-foot {
  display: flex;
  gap: 6px;
  margin-top: 11px;
  color: var(--ink-faint);
  font-size: 8px;
  letter-spacing: 0.06em;
}

.stream-empty {
  position: absolute;
  inset: 50% 25px auto;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 14px 18px;
  background: rgba(240, 234, 223, 0.94);
  border: 1px solid var(--line);
  box-shadow: 0 10px 24px rgba(47, 41, 28, 0.08);
  transform: translateY(-50%);
  backdrop-filter: blur(8px);
}

.empty-glyph {
  display: grid;
  flex: 0 0 auto;
  width: 36px;
  height: 36px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 15px;
  place-items: center;
}

.stream-empty strong {
  display: block;
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
}

.stream-empty p {
  margin: 2px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
}

.calendar {
  display: flex;
  flex-direction: column;
  padding: 22px 20px;
  color: #eee6d7;
  background:
    radial-gradient(circle at 88% 10%, rgba(201, 101, 85, 0.18), transparent 35%),
    #1c2822;
  border-color: rgba(255, 255, 255, 0.06);
}

.calendar-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 20px;
  border-bottom: 1px solid rgba(238, 230, 215, 0.13);
}

.calendar-kicker {
  display: block;
  margin-bottom: 8px;
  color: rgba(238, 230, 215, 0.4);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.16em;
}

.calendar-head h2 {
  margin: 0;
  font-family: Georgia, var(--font-display);
  font-size: clamp(31px, 3.5vw, 44px);
  font-weight: 400;
  letter-spacing: -0.04em;
  line-height: 1;
}

.calendar-head p {
  margin: 4px 0 0;
  color: rgba(238, 230, 215, 0.38);
  font-size: 10px;
  letter-spacing: 0.18em;
}

.calendar-seal {
  display: grid;
  width: 37px;
  height: 37px;
  color: #f3e9d9;
  border: 1px solid rgba(238, 230, 215, 0.24);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 15px;
  place-items: center;
}

.semester {
  padding: 17px 0;
  border-bottom: 1px solid rgba(238, 230, 215, 0.09);
}

.semester-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 11px;
}

.semester-head span {
  color: rgba(238, 230, 215, 0.74);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.semester-head small {
  color: rgba(238, 230, 215, 0.28);
  font-size: 8px;
}

.semester-lines {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.semester-lines i {
  height: 4px;
  background: rgba(238, 230, 215, 0.075);
  border-radius: 999px;
}

.semester-lines i:nth-child(2) {
  width: 84%;
}

.semester-lines i:nth-child(3) {
  width: 93%;
}

.semester-lines i:nth-child(4) {
  width: 70%;
}

.semester-lines i:nth-child(5) {
  width: 88%;
}

.calendar-foot {
  padding-top: 18px;
  margin-top: auto;
}

.calendar-foot p {
  margin: 10px 0 0;
  color: rgba(238, 230, 215, 0.38);
  font-size: 9px;
  line-height: 1.8;
}

@media (max-width: 1020px) {
  .notice-layout {
    grid-template-columns: minmax(0, 1fr) 270px;
  }

  .channel-card {
    padding: 12px;
  }
}

@media (max-width: 840px) {
  .channel-strip {
    grid-template-columns: 1fr;
  }

  .notice-layout {
    grid-template-columns: 1fr;
  }

  .notice-stream {
    min-height: 430px;
  }

  .calendar {
    min-height: 360px;
  }
}

@media (max-width: 540px) {
  .stream-body {
    padding: 16px 12px;
  }

  .stream-empty {
    right: 16px;
    left: 16px;
    padding: 12px;
  }

  .timeline-row {
    grid-template-columns: 15px minmax(0, 1fr);
    gap: 6px;
  }

  .stream-filters {
    gap: 6px;
  }
}
</style>
