/**
 * 章节聚合上下文的测试替身。
 *
 * 多个测试文件都要它（DesktopShell / ManuscriptPane / ChapterContextProvider /
 * devResidue），所以抽出来。
 *
 * ## 默认形状照抄一章「没单独设目标字数」的真实响应
 *
 * `target_words = null`、`default_target_words = 3000`（作品默认）。这是新章节
 * 最常见的状态，也是最容易写错的一种：把默认值当成本章设定显示，用户就分不清
 * 这一章是定过了还是在跟随作品默认。
 *
 * 迁移 027 之前这里还有一条 `identity.target_words` 的 unavailable（数据库没有
 * 章节级目标字段）。后端已不再返回它，替身也不能留：留着会让「目标字数不显示」
 * 这类断言在替身上通过、在真接口上失败。
 */

import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';

export function chapterContextStub(
  overrides: Partial<ChapterContextResponse> = {},
): ChapterContextResponse {
  return {
    identity: {
      chapter_id: 'chapter-1',
      project_id: 'project-1',
      volume_id: 'vol-1',
      volume_number: 1,
      volume_title: '开篇',
      chapter_number: 1,
      title: '起风了',
      status: 'drafting',
      word_count: 0,
      target_words: null,
      default_target_words: 3000,
      has_draft: false,
      ...overrides.identity,
    },
    entities: [],
    foreshadows: [],
    outlines: [],
    redline_count: 0,
    previous: null,
    next: null,
    unavailable: [],
    ...overrides,
  };
}
