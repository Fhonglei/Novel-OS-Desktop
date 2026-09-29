/**
 * 章节聚合上下文的前端类型。
 *
 * 与后端 `GET /api/chapters/{id}/context` 的响应一一对应。
 *
 * ## 为什么要一个聚合端点
 *
 * 每个面板自己拉会出现七八个 loading 依次闪烁，且切快了会有竞态：
 * 旧请求晚到会覆盖新章节的数据。一次请求 + 一个 AbortController
 * 把这两个问题一起解决。
 */

/**
 * 本章相关的一个实体。
 *
 * `source` 说明这条是怎么来的，前端要显示出来——用户需要知道
 * 「本章出场角色」是从已确认事实反查的，不是有人手工标注的。
 */
export interface ChapterEntityRef {
  asset_id: string;
  asset_type: string;
  name: string;
  /** 数据来源。truth_event 表示从该章的已确认事实反查。 */
  source: 'truth_event' | 'narrative_line' | 'outline';
  /** 该实体在本章被提及的次数，用于排序。 */
  mentions: number;
}

/** 本章相关的伏笔。过期与待回收要分开——前者需要立刻决定。 */
export interface ChapterForeshadowRef {
  asset_id: string;
  name: string;
  /** 计划回收章节号。未设置时为 null。 */
  due_chapter: number | null;
  /** 已过期：计划回收章节已经过去，但状态仍是未回收。 */
  overdue: boolean;
  status: string;
}

/** 本章大纲。三级里与本章直接相关的那一条。 */
export interface ChapterOutlineRef {
  outline_id: string;
  level: string;
  content: string;
  status: string;
}

/** 章节自身的身份与进度。 */
export interface ChapterIdentity {
  chapter_id: string;
  project_id: string;
  volume_id: string;
  volume_number: number;
  volume_title: string;
  chapter_number: number;
  title: string;
  status: string;
  word_count: number;
  /**
   * 本章单独设定的目标字数；没设过为 null（迁移 027）。
   * 不要拿 `default_target_words` 回填它：界面要分得清「本章定了 3000」与
   * 「本章跟随作品默认 3000」。
   */
  target_words: number | null;
  /** 作品默认的单章目标字数。本章没设时写手与字数判定用的就是它。 */
  default_target_words: number | null;
  has_draft: boolean;
}

/**
 * 相邻章节。纸底「上一章 / 下一章」用它。
 *
 * 跨卷也算相邻：按项目内 chapter_number 排序，不在卷边界断开——
 * 写完一卷最后一章，下一步就是下一卷第一章。
 */
export interface ChapterNeighbor {
  chapter_id: string;
  chapter_number: number;
  title: string;
}

/**
 * 某个区块不可用时的说明。
 *
 * 「暂不可用」必须说清缺什么。空数组与「这块功能还没接」是两件事，
 * 混成一句「暂无数据」是在陈述一个错误的事实。
 */
export interface ChapterContextUnavailable {
  block: string;
  reason: string;
}

export interface ChapterContextResponse {
  identity: ChapterIdentity;
  /** 本章出场角色等实体。为空数组表示确实没有，不是没接通。 */
  entities: ChapterEntityRef[];
  foreshadows: ChapterForeshadowRef[];
  outlines: ChapterOutlineRef[];
  /** 本项目生效中的红线条数。UI 只需让用户知道它在生效。 */
  redline_count: number;
  previous: ChapterNeighbor | null;
  next: ChapterNeighbor | null;
  /** 未接通或无法计算的区块。前端据此显示「暂不可用」并说明原因。 */
  unavailable: ChapterContextUnavailable[];
}
