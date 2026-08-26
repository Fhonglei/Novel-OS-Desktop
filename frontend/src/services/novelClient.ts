/**
 * 项目 / 卷 / 章节接口客户端（规格 26.2）。
 *
 * 全部经 `callSidecar`，令牌与地址由它统一处理——不要在这里手写 fetch。
 *
 * 后端没有「一次取整棵卷章树」的接口，只有 `GET /api/projects/{id}/volumes`
 * 与 `GET /api/volumes/{id}/chapters`。所以树是 1 + N 次请求拼出来的
 * （见 `loadVolumeTree`）。本轮不新增后端聚合端点：那属于后端接口设计变更，
 * 不在「接通选择器」的范围内。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  ChapterSummary,
  RecycleBinResponse,
  ProjectSummary,
  VolumeSummary,
  VolumeWithChapters,
} from '@/types/novel';

export function listProjects(): Promise<ProjectSummary[]> {
  return callSidecar<ProjectSummary[]>('/api/projects');
}

/**
 * 新建项目。
 *
 * 只传 title：其余创作参数（规格 29.2 的 10 项）留给设置界面，
 * 后端会用数据库默认值填充。这里传空值反而会覆盖掉默认值。
 */
export function createProject(title: string): Promise<ProjectSummary> {
  return callSidecar<ProjectSummary>('/api/projects', {
    method: 'POST',
    body: JSON.stringify({ title }),
  });
}

export function listVolumes(projectId: string): Promise<VolumeSummary[]> {
  return callSidecar<VolumeSummary[]>(
    `/api/projects/${encodeURIComponent(projectId)}/volumes`,
  );
}

/** 新建卷。`volume_number` 留空，由后端取下一个可用卷号。 */
export function createVolume(projectId: string, title: string): Promise<VolumeSummary> {
  return callSidecar<VolumeSummary>(
    `/api/projects/${encodeURIComponent(projectId)}/volumes`,
    { method: 'POST', body: JSON.stringify({ title }) },
  );
}

export function listChapters(volumeId: string): Promise<ChapterSummary[]> {
  return callSidecar<ChapterSummary[]>(
    `/api/volumes/${encodeURIComponent(volumeId)}/chapters`,
  );
}

/** 新建章节。`chapter_number` 留空，由后端取项目内下一个可用章节号。 */
export function createChapter(volumeId: string, title: string): Promise<ChapterSummary> {
  return callSidecar<ChapterSummary>(
    `/api/volumes/${encodeURIComponent(volumeId)}/chapters`,
    { method: 'POST', body: JSON.stringify({ title }) },
  );
}

/**
 * 把章节移进回收站（K-3，软删除）。
 *
 * ## 与「删除」不是同一件事
 *
 * 这是**可撤销**的：正文与历史版本都还在，只是不再出现在卷章树、字数统计与
 * 全文检索里。真删走 `DELETE /api/chapters/{id}`（那条路会连带删掉本章产生的
 * 事实与审计记录，不可撤销）。
 *
 * 已提交章节会被后端拒掉并回 409：已提交 = Canon，软删它意味着本章提取的事实
 * 仍在生效，而用户以为那一章已经删了。
 */
export function recycleChapter(
  chapterId: string, reason?: string,
): Promise<{ chapter_id: string; message: string }> {
  return callSidecar(`/api/chapters/${encodeURIComponent(chapterId)}/recycle`, {
    method: 'POST',
    body: JSON.stringify(reason ? { reason } : {}),
  });
}

/** 从回收站恢复章节。恢复后回到原来的章节号位置。 */
export function restoreChapter(
  chapterId: string,
): Promise<{ chapter_id: string; message: string }> {
  return callSidecar(`/api/chapters/${encodeURIComponent(chapterId)}/restore`, {
    method: 'POST',
  });
}

/** 回收站列表。按删除时间倒序——最近删的最可能是误删。 */
export function listRecycleBin(projectId: string): Promise<RecycleBinResponse> {
  return callSidecar<RecycleBinResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/recycle-bin`,
  );
}

/**
 * 取整棵卷章树。
 *
 * 卷按 `volume_number` 升序、章按 `chapter_number` 升序。
 * **不依赖后端的返回顺序**：后端目前是按号排的，但顺序是展示语义，
 * 由展示方保证比依赖上游默契更可靠。
 *
 * 章节请求用 `Promise.all` 并发：卷数是个位数量级，串行只是白等。
 * 任一卷的章节请求失败就整体抛出——半棵树比明确的错误更糟，
 * 用户会以为某卷真的没有章节。
 */
export async function loadVolumeTree(projectId: string): Promise<VolumeWithChapters[]> {
  const volumes = await listVolumes(projectId);
  const sortedVolumes = [...volumes].sort((a, b) => a.volume_number - b.volume_number);
  // 每个卷各自解析成完整的树节点，避免事后按下标把两个数组对起来
  // （`noUncheckedIndexedAccess` 下下标访问本来就是 `T | undefined`，
  //  而且下标对齐本身就是容易写错的写法）。
  return Promise.all(
    sortedVolumes.map(async volume => ({
      volume,
      chapters: [...(await listChapters(volume.volume_id))].sort(
        (a, b) => a.chapter_number - b.chapter_number,
      ),
    })),
  );
}
