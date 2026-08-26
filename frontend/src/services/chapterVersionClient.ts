/**
 * 章节历史版本客户端（规格 26.2）。
 *
 * 与 `chapterClient` 分开：那个负责「当前这一章的正文与标题」，
 * 这个负责「这一章的历史」。两者的调用时机完全不同——正文随打字走，
 * 历史只在用户打开版本下拉时才需要。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  ChapterDiff, ChapterRestoreResult, ChapterVersion, ChapterVersionDetail, DiffSideRef,
} from '@/types/chapterVersion';

/**
 * 可选的取消信号（规格 18.6「所有耗时操作必须有进度、可取消」）。
 *
 * 只在 signal 存在时才写进 RequestInit：tsconfig 开了
 * exactOptionalPropertyTypes，显式传 undefined 会被判为类型错误。
 */
function withSignal(init: RequestInit, signal?: AbortSignal): RequestInit {
  return signal ? { ...init, signal } : init;
}

/** 版本列表，后端按版本号倒序返回。不含正文。 */
export function fetchChapterVersions(
  chapterId: string, signal?: AbortSignal,
): Promise<ChapterVersion[]> {
  return callSidecar<ChapterVersion[]>(
    `/api/chapters/${encodeURIComponent(chapterId)}/versions`,
    withSignal({}, signal),
  );
}

/** 单条版本，含完整正文。 */
export function fetchChapterVersion(
  chapterId: string, versionId: string, signal?: AbortSignal,
): Promise<ChapterVersionDetail> {
  return callSidecar<ChapterVersionDetail>(
    `/api/chapters/${encodeURIComponent(chapterId)}/versions/${encodeURIComponent(versionId)}`,
    withSignal({}, signal),
  );
}

/**
 * 两版正文比对。
 *
 * diff 由后端算（Python 标准库 difflib），前端只渲染。理由见
 * `backend/services/text_diff.py` 文件头。
 */
export function fetchChapterDiff(
  chapterId: string, left: DiffSideRef, right: DiffSideRef, signal?: AbortSignal,
): Promise<ChapterDiff> {
  return callSidecar<ChapterDiff>(
    `/api/chapters/${encodeURIComponent(chapterId)}/versions/diff`,
    withSignal({ method: 'POST', body: JSON.stringify({ left, right }) }, signal),
  );
}

/**
 * 回滚到某个历史版本。
 *
 * 后端只写草稿、不动正式正文，且回滚前会把当前内容留成一条版本快照。
 * 用户确认由调用方负责——这个函数一调用即执行（规格 30.5）。
 */
export function restoreChapterVersion(
  chapterId: string, versionId: string, signal?: AbortSignal,
): Promise<ChapterRestoreResult> {
  return callSidecar<ChapterRestoreResult>(
    `/api/chapters/${encodeURIComponent(chapterId)}/versions/${encodeURIComponent(versionId)}/restore`,
    withSignal({ method: 'POST' }, signal),
  );
}

/** 版本下拉里的标签，形如「v3 · AI 生成 · 2,842 字」。 */
export function versionLabel(version: ChapterVersion): string {
  return `v${version.version_number} · ${VERSION_SOURCE_LABELS[version.source]} · ${version.word_count.toLocaleString('zh-CN')} 字`;
}

/**
 * 四种来源说成四句不同的话。
 *
 * 都写「已保存」会让用户分不清哪一版是自己写的、哪一版是 AI 生成的——
 * 而这正是他打开版本列表最想知道的事。
 */
export const VERSION_SOURCE_LABELS: Record<ChapterVersion['source'], string> = {
  user: '手动保存',
  agent: 'AI 生成',
  commit: '已提交',
  import: '导入',
};
