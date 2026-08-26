/**
 * 章节聚合上下文的测试替身。
 *
 * 多个测试文件都要它（DesktopShell / ManuscriptPane / ChapterContextProvider /
 * devResidue），所以抽出来。
 *
 * ## 为什么默认 unavailable 里就有一条
 *
 * 后端 `GET /api/chapters/{id}/context` 恒定返回
 * `identity.target_words = null` 并附一条 `identity.target_words` 的
 * unavailable（chapters 表没有这一列）。测试替身照抄这个真实形状——
 * 造一个「什么都齐」的假响应会让「目标字数不显示」这类断言在替身上通过、
 * 在真接口上失败。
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
      has_draft: false,
      ...overrides.identity,
    },
    entities: [],
    foreshadows: [],
    outlines: [],
    redline_count: 0,
    previous: null,
    next: null,
    unavailable: [
      {
        block: 'identity.target_words',
        reason: '数据库暂无章节级目标字数字段，因此本章不显示目标。',
      },
    ],
    ...overrides,
  };
}
