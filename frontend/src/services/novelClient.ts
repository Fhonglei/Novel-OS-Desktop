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
  CreationParamsInput,
  GenerationParams,
  RecycleBinResponse,
  ProjectSummary,
  VolumeSummary,
  VolumeWithChapters,
} from '@/types/novel';

export function listProjects(): Promise<ProjectSummary[]> {
  return callSidecar<ProjectSummary[]>('/api/projects');
}

/**
 * 会管住这一轮生成的项目参数。
 *
 * 后端这个端点返回完整 `ProjectView`，字段远多于 `GenerationParams`；
 * 这里刻意只声明会真正生效的那几个（理由见类型定义）。
 */
export function fetchGenerationParams(projectId: string): Promise<GenerationParams> {
  return callSidecar<GenerationParams>(`/api/projects/${encodeURIComponent(projectId)}`);
}

/**
 * 新建项目。
 *
 * 只传 title 时其余创作参数走数据库默认值——顶栏那个「新建项目」就是这样，
 * 一个输入框、按回车就建好，不打断手头的事。
 *
 * `params` 是给冷启动向导用的：那一屏会让用户把题材、单章字数、视角这些
 * 填完再建。**只传用户真的填了的字段**：后端靠「字段缺席」与「字段为 null」
 * 区分「用默认值」和「显式设成这个值」，把没填的项当成 null 传过去会
 * 覆盖掉数据库默认值（见 `schemas/project.py` 里 ProjectUpdateRequest
 * 为什么要单独放宽 genre）。
 */
export function createProject(
  title: string,
  params: CreationParamsInput = {},
): Promise<ProjectSummary> {
  return callSidecar<ProjectSummary>('/api/projects', {
    method: 'POST',
    body: JSON.stringify({ title, ...params }),
  });
}

/**
 * 冷启动第 5 步：生成第一卷卷纲提案（规格 29.1）。
 *
 * 产出的是 **pending 提案**，不是直接落库的卷纲——用户要在大纲界面确认。
 * 这一步要用 planning_reasoning 槽位，没绑定时后端会拒绝，
 * 所以向导里它是可跳过的：跳过后手写卷纲，项目照样能用。
 */
export function proposeFirstVolumeOutline(projectId: string): Promise<{
  request_id?: string;
  message?: string;
}> {
  return callSidecar(
    `/api/projects/${encodeURIComponent(projectId)}/outline/coldstart/volume`,
    { method: 'POST' },
  );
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
