/** 只保存导航偏好；恢复前必须用当前作品目录校验，避免打开已删除或别的作品的章节。 */
export function readResumeChapter(projectId: string): string {
  try { return localStorage.getItem(`novel-os:resume-chapter:${projectId}`) ?? ''; }
  catch { return ''; }
}

export function rememberResumeChapter(projectId: string, chapterId: string): void {
  if (!projectId || !chapterId) return;
  try { localStorage.setItem(`novel-os:resume-chapter:${projectId}`, chapterId); }
  catch { /* 存储不可用时仍可正常编辑。 */ }
}
