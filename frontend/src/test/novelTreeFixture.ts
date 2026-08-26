/**
 * `NovelTreeController` 的测试替身。
 *
 * 多个测试文件（TopBar / DesktopShell / VolumeTree / devResidue）都要它，
 * 所以抽出来。默认是「已成功取到空列表」这个状态——最中性的起点：
 * 既不是加载中，也不是失败。要测别的状态就用 overrides 覆盖。
 */

import { vi } from 'vitest';

import type { NovelTreeController } from '@/hooks/useNovelTree';
import type { ChapterSummary, ProjectSummary, VolumeWithChapters } from '@/types/novel';

export function novelTreeStub(
  overrides: Partial<NovelTreeController> = {},
): NovelTreeController {
  return {
    projects: [],
    projectsLoading: false,
    projectsError: null,
    tree: [],
    treeLoading: false,
    treeError: null,
    creating: false,
    createError: null,
    reloadProjects: vi.fn(async () => {}),
    reloadTree: vi.fn(async () => {}),
    addProject: vi.fn(async () => true),
    addVolume: vi.fn(async () => true),
    addChapter: vi.fn(async () => true),
    ...overrides,
  };
}

export function projectStub(overrides: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    project_id: 'proj-1',
    title: '测试项目',
    volume_count: 0,
    chapter_count: 0,
    ...overrides,
  };
}

export function chapterStub(overrides: Partial<ChapterSummary> = {}): ChapterSummary {
  return {
    chapter_id: 'chap-1',
    volume_id: 'vol-1',
    chapter_number: 1,
    title: '第一章标题',
    status: 'planned',
    word_count: 0,
    has_draft: false,
    ...overrides,
  };
}

/** 一卷带若干章的树节点。 */
export function volumeStub(
  volumeOverrides: Partial<VolumeWithChapters['volume']> = {},
  chapters: ChapterSummary[] = [],
): VolumeWithChapters {
  return {
    volume: {
      volume_id: 'vol-1',
      project_id: 'proj-1',
      volume_number: 1,
      title: '开篇',
      chapter_count: chapters.length,
      ...volumeOverrides,
    },
    chapters,
  };
}
