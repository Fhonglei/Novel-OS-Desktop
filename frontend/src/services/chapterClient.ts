import { callSidecar } from '@/services/sidecarClient';

export interface ChapterResponse {
  chapter_id: string;
  project_id: string;
  title: string;
  content: string;
  draft_content: string | null;
  status: string;
  word_count: number;
  /**
   * 服务端最后修改时间（ISO 字符串）。乐观锁的 base：保存时原样带回去，
   * 后端发现它与当前值不一致就拒绝（409），说明这一章在别处被改过。
   * **不要解析再重新格式化**——比对发生在后端，改写字符串等于换了一个值。
   */
  updated_at: string;
  [key: string]: unknown;
}

export function getChapter(chapterId: string): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`);
}

/**
 * 保存草稿。
 *
 * `expectedUpdatedAt` 给了就启用并发防护：这一章若在别的标签页、修订确认
 * 或 AI 生成里被改过（updated_at 对不上），后端回 409 而不是静默覆盖。
 * 不给则维持「最后写入赢」——留给没有 base 可带的调用方，不是推荐路径。
 */
export function saveChapterDraft(
  chapterId: string,
  draftContent: string,
  expectedUpdatedAt?: string,
): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PUT',
    body: JSON.stringify({
      draft_content: draftContent,
      ...(expectedUpdatedAt !== undefined ? { expected_updated_at: expectedUpdatedAt } : {}),
    }),
  });
}

/**
 * 关页那一刻的最后一次保存（配合 useUnloadGuard 的 pagehide 用）。
 *
 * 与 saveChapterDraft 的差别只有 `keepalive`：页面销毁时普通 fetch 会被
 * 浏览器直接取消，keepalive 的请求则继续送达。但 keepalive 有约 64KB 的
 * 请求体上限，超限的 fetch 会**当场抛错、一个字节都不发**——所以超限时
 * 退回普通请求：beforeunload 已经弹了确认框，用户停留的那几秒里普通请求
 * 大概率能跑完，这比必然失败强。
 *
 * 返回值刻意不是 Promise 的结果：关页路径上没有任何 UI 能消费它。
 */
export function saveChapterDraftOnUnload(
  chapterId: string,
  draftContent: string,
  expectedUpdatedAt?: string,
): void {
  const body = JSON.stringify({
    draft_content: draftContent,
    ...(expectedUpdatedAt !== undefined ? { expected_updated_at: expectedUpdatedAt } : {}),
  });
  // 60_000 而不是 65_536：给请求头与其余字段留余量，宁可少算不可超。
  const keepalive = new Blob([body]).size < 60_000;
  void callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PUT',
    body,
    keepalive,
  }).catch(() => {
    // 页面都要没了，报错无处安放；正文安全由「后端要么存了要么没存」保证，
    // 没存住的话下次打开由用户看时间戳判断——这里吞掉是唯一能做的事。
  });
}

/**
 * 只改标题。
 *
 * 与 saveChapterDraft 分成两个函数而不是一个带可选参数的：标题在纸顶内联
 * 编辑，草稿在正文区自动保存，两条路径的触发时机与失败处理都不一样。
 * 合成一个会让「改标题」顺手把草稿也 PUT 一遍。
 */
export function saveChapterTitle(chapterId: string, title: string): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PUT',
    body: JSON.stringify({ title }),
  });
}
