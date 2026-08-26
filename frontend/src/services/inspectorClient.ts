/**
 * 右栏面板、左栏设定分类、控制台用量与归档的接口调用。
 *
 * 全部经 `callSidecar`（规格 19.2：所有请求必须带启动令牌）。
 * 这里不做数据加工——面板需要的聚合都在后端做完了，前端再算一遍就会
 * 出现两个口径。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  ActivityLog,
  AiStyleFindings,
  AssetHistoryEntry,
  AssetTypeSummary,
  AssetView,
  ContextPacketSummary,
  ChapterFindingMatrix,
  FindingsByChapter,
  ForeshadowReminders,
  InspectArchiveResult,
  JobListResponse,
  JobNodeEvents,
  NarrativeLineHealthReport,
  OutlineQueryResponse,
  ProjectExportResult,
  ProjectImportResult,
  RestorePoint,
  RestoreResult,
  SourceTypeBreakdown,
  StoryHealthReport,
  ThreePerspectiveReview,
  UsageSummary,
  VerifyResult,
} from '@/types/inspector';

const q = encodeURIComponent;

// ========================================================================
// 审校面板
// ========================================================================

/**
 * 章节维度状态矩阵（严重度 × 类别）。
 *
 * 与 `fetchChapterFindings` 分开取：那个给的是意见列表加两个一维计数，
 * 答不了「文风这一列查过吗」——它的 `has_any_run` 是**一个**布尔量。
 * 矩阵需要逐类的查验状态，那是后端按 `agent_runs` 算的。
 */
export function fetchChapterFindingMatrix(
  chapterId: string,
): Promise<ChapterFindingMatrix> {
  return callSidecar(`/api/chapters/${q(chapterId)}/finding-matrix`);
}

export function fetchChapterFindings(
  chapterId: string,
  options: { category?: string; includeResolved?: boolean } = {},
): Promise<FindingsByChapter> {
  const params = new URLSearchParams();
  if (options.category) params.set('category', options.category);
  if (options.includeResolved) params.set('include_resolved', 'true');
  const query = params.toString();
  return callSidecar(`/api/chapters/${q(chapterId)}/findings${query ? `?${query}` : ''}`);
}

export function fetchThreePerspectiveReview(chapterId: string): Promise<ThreePerspectiveReview> {
  return callSidecar(`/api/chapters/${q(chapterId)}/review`);
}

export function fetchAiStyleFindings(chapterId: string): Promise<AiStyleFindings> {
  return callSidecar(`/api/chapters/${q(chapterId)}/ai-style`);
}

export function fetchForeshadowReminders(
  projectId: string,
  lookahead?: number,
): Promise<ForeshadowReminders> {
  const suffix = lookahead === undefined ? '' : `?lookahead=${lookahead}`;
  return callSidecar(`/api/projects/${q(projectId)}/foreshadow-reminders${suffix}`);
}

export function fetchStoryHealth(projectId: string): Promise<StoryHealthReport> {
  return callSidecar(`/api/projects/${q(projectId)}/story-health`);
}

/**
 * 叙事线状态：进行中的线，以及其中哪些停滞了。
 *
 * 两个请求都要：`narrative-lines` 给全部进行中的线，`stalled` 给停滞告警。
 * 只取停滞的会让面板在一切正常时完全空白——用户看不出「线都在推进」
 * 和「一条线都没建」的区别。
 */
export async function fetchNarrativeLineStatus(
  projectId: string,
): Promise<{ lines: AssetView[]; health: NarrativeLineHealthReport }> {
  const [lines, health] = await Promise.all([
    callSidecar<AssetView[]>(`/api/projects/${q(projectId)}/narrative-lines`),
    callSidecar<NarrativeLineHealthReport>(
      `/api/projects/${q(projectId)}/narrative-lines/stalled`,
    ),
  ]);
  return { lines, health };
}

// ========================================================================
// 上下文来源
// ========================================================================

/**
 * 最近一次为某章组装的上下文来源。
 *
 * 串两个现成接口：先取该章的 packet 列表（最新在前），再取第一条的分解。
 * 后端已有 `breakdown_by_source`，前端不重算一份——重算出来的第二份口径
 * 迟早与「上下文预算」页面对不上。
 *
 * 没有 packet 时返回 null：那表示这一章还没组装过上下文，
 * 与「组装过但十类都是 0」是两件事。
 */
export async function fetchLatestContextSources(
  chapterId: string,
): Promise<{ packet: ContextPacketSummary; breakdown: SourceTypeBreakdown[] } | null> {
  const packets = await callSidecar<ContextPacketSummary[]>(
    `/api/chapters/${q(chapterId)}/context-packets?limit=1`,
  );
  const packet = packets[0];
  if (packet === undefined) return null;
  const breakdown = await callSidecar<SourceTypeBreakdown[]>(
    `/api/context-packets/${q(packet.packet_id)}/breakdown`,
  );
  return { packet, breakdown };
}

// ========================================================================
// 控制台
// ========================================================================

export function fetchUsageSummary(projectId?: string): Promise<UsageSummary> {
  const suffix = projectId ? `?project_id=${q(projectId)}` : '';
  return callSidecar(`/api/usage/summary${suffix}`);
}

/**
 * 某一章的创作日志，倒序。
 *
 * 与 `fetchUsageSummary` 的 `recent_runs` 分工：那个按项目聚合、服务于
 * 用量账单、显示原始 agent_id；这个按章节、带 Agent 中文名，
 * 回答「刚才这一章都发生了什么」。
 */
export function fetchActivityLog(
  chapterId: string,
  options: { status?: string; limit?: number } = {},
): Promise<ActivityLog> {
  const params = new URLSearchParams();
  if (options.status) params.set('status', options.status);
  if (options.limit !== undefined) params.set('limit', String(options.limit));
  const suffix = params.toString() ? `?${params.toString()}` : '';
  return callSidecar(`/api/chapters/${q(chapterId)}/activity-log${suffix}`);
}

export function fetchJobs(
  options: { projectId?: string; status?: string; limit?: number } = {},
): Promise<JobListResponse> {
  const params = new URLSearchParams();
  if (options.projectId) params.set('project_id', options.projectId);
  if (options.status) params.set('status', options.status);
  params.set('limit', String(options.limit ?? 50));
  return callSidecar(`/api/jobs?${params.toString()}`);
}

/**
 * 一次任务的节点执行时间线，**正序**（Agent 中心「当前工作流」）。
 *
 * SSE（`streamJob`）断开就没有回放；这个接口就是回放——每次调用结束时
 * 落库，跨重启仍在。运行中的节点还没有记录，靠响应里的 `current_node` 画。
 */
export function fetchJobNodeEvents(jobId: string): Promise<JobNodeEvents> {
  return callSidecar(`/api/jobs/${q(jobId)}/node-events`);
}

export function pauseJob(jobId: string): Promise<unknown> {
  return callSidecar(`/api/jobs/${q(jobId)}/pause`, { method: 'POST', body: JSON.stringify({}) });
}

export function resumeJob(jobId: string): Promise<unknown> {
  return callSidecar(`/api/jobs/${q(jobId)}/resume`, { method: 'POST', body: JSON.stringify({}) });
}

export function cancelJob(jobId: string): Promise<unknown> {
  return callSidecar(`/api/jobs/${q(jobId)}/cancel`, { method: 'POST', body: JSON.stringify({}) });
}

// ========================================================================
// 设定资产（左栏分类）
// ========================================================================

/**
 * 某类资产。
 *
 * 不传 status 时后端返回三层全部（含 candidate 待确认提案）——
 * 左栏浏览器要让用户看到「有东西等你确认」，这正是提案的意义。
 */
export function fetchAssets(
  projectId: string,
  assetType: string,
  options: { status?: string; nameContains?: string } = {},
): Promise<AssetView[]> {
  const params = new URLSearchParams();
  if (options.status) params.set('status', options.status);
  if (options.nameContains) params.set('name_contains', options.nameContains);
  const query = params.toString();
  return callSidecar(
    `/api/projects/${q(projectId)}/bible/${q(assetType)}${query ? `?${query}` : ''}`,
  );
}

/**
 * 改一条设定的 payload 字段（规格 26.3）。
 *
 * ## `reason` 不是可选的礼节
 *
 * 改 Canon 资产时后端要求填原因：没有原因的 Canon 变更在几十章之后无法回溯，
 * 等于没留痕。所以调用方必须给出一句人能读的理由，不能塞空串糊过去。
 *
 * payload 是**整份替换**还是合并由后端定；这里按整份传，调用方要先取到现有
 * payload 再改其中一个键——只传一个键会把其余字段清掉。
 */
export function updateAssetPayload(
  assetType: string,
  assetId: string,
  body: {
    payload: Record<string, unknown>;
    reason: string;
  },
): Promise<AssetView> {
  return callSidecar(`/api/bible/${q(assetType)}/${q(assetId)}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

/**
 * 十六类资产的三层计数总览。
 *
 * 设定页左栏的分类徽标用它，一次请求拿全八个分类的数字——逐类各发一次
 * `fetchAssets` 也能算出来，但那是八个请求，且切分类时会重复拉。
 *
 * 后端返回全部 16 类（含数量为 0 的），调用方按 `BIBLE_SECTIONS` 取自己
 * 要的八类；多出来的那几类不是错误，不要过滤成异常。
 */
export function fetchBibleSummary(projectId: string): Promise<AssetTypeSummary[]> {
  return callSidecar(`/api/projects/${q(projectId)}/bible`);
}

/**
 * 一条设定的变更历史。
 *
 * 设定详情的「出处」用它：哪一章改了这条设定、改的原因是什么。
 * 已删除的资产也查得到——「它当时为什么被删」正是最需要的信息。
 */
export function fetchAssetHistory(
  assetType: string,
  assetId: string,
): Promise<AssetHistoryEntry[]> {
  return callSidecar(`/api/bible/${q(assetType)}/${q(assetId)}/history`);
}

export function fetchOutline(projectId: string): Promise<OutlineQueryResponse> {
  return callSidecar(`/api/projects/${q(projectId)}/outline`);
}

// ========================================================================
// 导出 / 导入 / 还原点
// ========================================================================

export function exportProject(projectId: string): Promise<ProjectExportResult> {
  return callSidecar(`/api/projects/${q(projectId)}/export`, { method: 'POST' });
}

export function inspectArchive(archivePath: string): Promise<InspectArchiveResult> {
  return callSidecar('/api/projects/import/inspect', {
    method: 'POST',
    body: JSON.stringify({ archive_path: archivePath }),
  });
}

export function importArchive(
  archivePath: string,
  title?: string,
): Promise<ProjectImportResult> {
  return callSidecar('/api/projects/import', {
    method: 'POST',
    body: JSON.stringify(title ? { archive_path: archivePath, title } : { archive_path: archivePath }),
  });
}

export function createRestorePoint(projectId: string, label: string): Promise<RestorePoint> {
  return callSidecar(`/api/projects/${q(projectId)}/backup`, {
    method: 'POST',
    body: JSON.stringify({ label }),
  });
}

export function listRestorePoints(): Promise<RestorePoint[]> {
  return callSidecar('/api/backups');
}

export function verifyRestorePoint(backupId: string): Promise<VerifyResult> {
  return callSidecar(`/api/backups/${q(backupId)}/verify`, { method: 'POST' });
}

export function restoreBackup(backupId: string): Promise<RestoreResult> {
  return callSidecar(`/api/backups/${q(backupId)}/restore`, { method: 'POST' });
}
