export type AnswerPart =
  | { kind: 'text'; text: string }
  | { kind: 'cite'; id: number }

export type SourceKind = 'policy' | 'notice' | 'web'

export interface SourceCard {
  id: number
  title: string
  edition: string
  clause: string
  excerpt: string
  tag: string
  kind: SourceKind
  domain?: string
}

export interface ExcludedDoc {
  title: string
  edition: string
  reason: '已废止' | '身份不符'
  note: string
}

export interface WebSearchSpec {
  domains: string[]
  matchedDomains: string[]
}

export interface DemoStep {
  title: string
  detail: string
}

export interface TaskStep {
  label: string
  due: string
}

export interface TaskPreview {
  title: string
  dueLabel: string
  steps: TaskStep[]
}

export interface DemoCase {
  key: string
  tab: string
  question: string
  identity: string
  steps: DemoStep[]
  excludedDocs: ExcludedDoc[]
  sources: SourceCard[]
  answer: AnswerPart[]
  webSearch?: WebSearchSpec
  taskPreview?: TaskPreview
}

export const OFFICIAL_DOMAINS = [
  'www.zufe.edu.cn',
  'jwc.zufe.edu.cn',
  'xsgl.zufe.edu.cn',
  'open.zufe.edu.cn',
]

export const demoCases: DemoCase[] = [
  {
    key: 'version',
    tab: '版本裁决',
    question: '2024 级本科生转专业有哪些条件？',
    identity: '2024 级本科生',
    steps: [
      {
        title: '理解问题与身份',
        detail: '已识别身份：2024 级本科生',
      },
      {
        title: '检索条款与版本裁决',
        detail: '命中 2 条现行条款 · 已排除已废止旧版 1 份',
      },
      {
        title: '逐条溯源生成回答',
        detail: '2 条原文引用 · 可逐条回溯',
      },
    ],
    excludedDocs: [
      {
        title: '浙江财经大学本科生转专业管理办法',
        edition: '2021 年发布 · 第二章 申请条件',
        reason: '已废止',
        note: '旧版“仅限大一学年申请、第一学年无补考记录”的要求已失效',
      },
    ],
    sources: [
      {
        id: 1,
        title: '浙江财经大学本科生转专业管理办法',
        edition: '2024 年修订 · 第二章 申请条件',
        clause: '申请条件',
        excerpt:
          '已修课程平均学分绩点不低于 2.5，且在校期间无违纪处分记录的本科生，可于每学期规定时间内提出转专业申请。',
        tag: '现行有效',
        kind: 'policy',
      },
      {
        id: 2,
        title: '浙江财经大学本科生转专业管理办法',
        edition: '2024 年修订 · 第三章 工作程序',
        clause: '工作程序',
        excerpt:
          '接收学院可设置专业准入课程要求，并于申请学期前一学期随转专业通知一并公布；考核方式与时间由接收学院确定。',
        tag: '现行有效',
        kind: 'policy',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '2024 级本科生申请转专业，以现行《本科生转专业管理办法（2024 年修订）》为准：已修课程平均学分绩点不低于 2.5，且在校期间无违纪处分记录。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '每学期均可提出申请；接收学院可设置专业准入课程要求，但须提前一学期随转专业通知一并公布。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '旧版“仅限大一学年申请、第一学年无补考记录”的要求已不再适用。',
      },
    ],
  },
  {
    key: 'identity',
    tab: '身份分流',
    question: '硕士研究生学业奖学金评定标准是什么？',
    identity: '硕士研究生',
    steps: [
      {
        title: '理解问题与身份',
        detail: '已识别身份：硕士研究生',
      },
      {
        title: '检索条款与身份分流',
        detail: '命中 2 条研究生条款 · 已过滤本科生条款 1 份',
      },
      {
        title: '逐条溯源生成回答',
        detail: '2 条原文引用 · 可逐条回溯',
      },
    ],
    excludedDocs: [
      {
        title: '浙江财经大学本科生奖学金评定办法',
        edition: '2024 年修订 · 第三章 评定比例',
        reason: '身份不符',
        note: '本科生奖学金评定比例与金额不适用于硕士研究生',
      },
    ],
    sources: [
      {
        id: 1,
        title: '浙江财经大学研究生学业奖学金管理办法',
        edition: '2024 年修订 · 第二章 评定等级',
        clause: '评定等级',
        excerpt:
          '硕士研究生学业奖学金分一、二、三等，分别按参评人数的前 10%、20%、30% 评定；一等奖学金每生每学年 12000 元。',
        tag: '现行有效',
        kind: 'policy',
      },
      {
        id: 2,
        title: '浙江财经大学研究生学业奖学金管理办法',
        edition: '2024 年修订 · 第三章 评定条件',
        clause: '评定条件',
        excerpt:
          '申请者须完成培养方案规定的课程学习且无不及格课程，课程加权平均分排名位于本专业前 60%，无学术不端与违纪处分记录。',
        tag: '现行有效',
        kind: 'policy',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '硕士研究生学业奖学金按参评人数分一、二、三等评定，比例分别为前 10%、20%、30%，其中一等奖学金每生每学年 12000 元。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '申请须完成培养方案规定的课程且无不及格课程，课程加权平均分排名位于本专业前 60%，并无学术不端与违纪处分记录。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '本科生奖学金的评定比例与金额不适用于硕士研究生。',
      },
    ],
  },
  {
    key: 'web',
    tab: '官网实时兜底',
    question: '本学期转专业补充通知和奖助学金评定安排更新了吗？',
    identity: '在校本科生',
    steps: [
      {
        title: '理解问题与身份',
        detail: '已识别身份：在校本科生',
      },
      {
        title: '检索校内政策库',
        detail: '政策库暂未收录最新补充通知 · 转查校内官网',
      },
      {
        title: '官网实时检索补充',
        detail: '命中 jwc.zufe.edu.cn / xsgl.zufe.edu.cn 公开页面 · 2 条来源',
      },
    ],
    excludedDocs: [],
    webSearch: {
      domains: OFFICIAL_DOMAINS,
      matchedDomains: ['jwc.zufe.edu.cn', 'xsgl.zufe.edu.cn'],
    },
    sources: [
      {
        id: 1,
        title: '关于 2026 年转专业工作安排及补充通知',
        edition: '官网实时抓取 · 2026 年 12 月',
        clause: '工作安排',
        excerpt:
          '2026 年转专业申请时间为 12 月 15 日至 12 月 24 日，各学院接收计划与考核安排同步在教务处网站公布。',
        tag: '官网实时检索',
        kind: 'web',
        domain: 'jwc.zufe.edu.cn',
      },
      {
        id: 2,
        title: '关于 2026—2027 学年本科生奖助学金评定安排的补充通知',
        edition: '官网实时抓取 · 2026 年 12 月',
        clause: '奖助评定',
        excerpt:
          '本学期本科生国家助学金与校内奖学金评定材料提交截止时间调整为 12 月 20 日，具体名额与评审流程以学生处网站通知为准。',
        tag: '官网实时检索',
        kind: 'web',
        domain: 'xsgl.zufe.edu.cn',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '政策库暂未收录本学期的最新补充通知，已转查校内官网：教务处网站显示，2026 年转专业申请时间为 12 月 15 日至 12 月 24 日，各学院接收计划与考核安排同步公布。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '学生处网站也已发布本科生奖助学金评定补充通知，本学期国家助学金与校内奖学金材料提交截止时间调整为 12 月 20 日。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '具体安排以校内官网原文为准。',
      },
    ],
  },
  {
    key: 'task',
    tab: '问答转事项',
    question: '申请助学贷款或缓交学费需要准备哪些材料？',
    identity: '2025 级本科生',
    steps: [
      {
        title: '理解问题与身份',
        detail: '已识别身份：2025 级本科生',
      },
      {
        title: '检索条款与材料核对',
        detail: '命中 2 条现行条款 · 已核对材料清单',
      },
      {
        title: '逐条溯源生成回答',
        detail: '2 条原文引用 · 可在回答后生成个人待办',
      },
    ],
    excludedDocs: [],
    sources: [
      {
        id: 1,
        title: '浙江财经大学家庭经济困难学生助学贷款与学费缓交管理办法',
        edition: '2024 年修订 · 第二章 申请材料',
        clause: '申请材料',
        excerpt:
          '首次申请校园地国家助学贷款须提交：本人身份证及录取通知书复印件、家庭经济困难认定表、共同借款人身份证明与收入证明、贷款申请表。',
        tag: '现行有效',
        kind: 'policy',
      },
      {
        id: 2,
        title: '浙江财经大学家庭经济困难学生助学贷款与学费缓交管理办法',
        edition: '2024 年修订 · 第三章 办理流程',
        clause: '办理流程',
        excerpt:
          '申请学费缓交须于学期开学两周内向学院提交缓交申请表与困难认定材料，经学院初审、学生处复核后办理注册手续；缓交期限原则上不超过一学期。',
        tag: '现行有效',
        kind: 'policy',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '申请校园地国家助学贷款，需准备本人身份证及录取通知书复印件、家庭经济困难认定表、共同借款人身份证明与收入证明、贷款申请表。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '申请学费缓交，须在学期开学两周内向学院提交缓交申请表与困难认定材料，经学院初审、学生处复核后办理注册；缓交期限原则上不超过一学期。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '建议按“先认定、再申请、后复核”的顺序准备，避免错过开学窗口。',
      },
    ],
    taskPreview: {
      title: '申请助学贷款与学费缓交',
      dueLabel: '开学两周内',
      steps: [
        { label: '准备身份证、录取通知书与困难认定表', due: '12 月 26 日' },
        { label: '开具共同借款人身份与收入证明', due: '12 月 28 日' },
        { label: '填写贷款申请表并提交学院初审', due: '12 月 30 日' },
        { label: '学生处复核后办理缓交注册', due: '开学两周内' },
      ],
    },
  },
]
