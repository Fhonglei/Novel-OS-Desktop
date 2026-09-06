/**
 * Phase 9 提交与闭环客户端（规格 26.6 的 5 个接口）。
 *
 * 全部经 callSidecar：令牌只在 sidecarClient 一处持有（规格 19.1、19.2）。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  CommitChapterResponse,
  ConflictView,
  PostcommitRetryResponse,
  PostcommitRunResponse,
  PostcommitTaskListResponse,
  PrepareCommitResponse,
  UnappliedMemoryUpdatesResponse,
} from '@/types/phase9';

export function prepareCommit(chapterId: string): Promise<PrepareCommitResponse> {
  return callSidecar<PrepareCommitResponse>(
    `/api/chapters/${encodeURIComponent(chapterId)}/prepare-commit`,
    { method: 'POST' },
  );
}

/**
 * 提交章节。
 *
 * 只传勾选的 proposal_id 与 base_draft_hash：正文与事实值由后端从库里反查，
 * 前端不构造 Canon payload（规格 18.4、最高原则 11）。
 */
export function commitChapter(
  chapterId: string,
  baseDraftHash: string,
  selectedProposalIds: string[],
): Promise<CommitChapterResponse> {
  return callSidecar<CommitChapterResponse>(
    `/api/chapters/${encodeURIComponent(chapterId)}/commit`,
    {
      method: 'POST',
      body: JSON.stringify({
        base_draft_hash: baseDraftHash,
        selected_proposal_ids: selectedProposalIds,
        explicit_confirmation: true,
      }),
    },
  );
}

export function markConflictIntentional(conflictId: string, reason: string): Promise<ConflictView> {
  return callSidecar<ConflictView>(
    `/api/conflicts/${encodeURIComponent(conflictId)}/mark-intentional`,
    { method: 'POST', body: JSON.stringify({ reason }) },
  );
}

export function fetchPostcommitTasks(chapterId: string): Promise<PostcommitTaskListResponse> {
  return callSidecar<PostcommitTaskListResponse>(
    `/api/postcommit-tasks?chapter_id=${encodeURIComponent(chapterId)}`,
  );
}

export function runPostcommitTasks(
  chapterId: string,
  limit = 10,
): Promise<PostcommitRunResponse> {
  return callSidecar<PostcommitRunResponse>(
    '/api/postcommit-tasks/run',
    {
      method: 'POST',
      body: JSON.stringify({ chapter_id: chapterId, limit }),
    },
  );
}

/**
 * 全项目未应用的记忆更新，按实体聚合。只读。
 *
 * 没有配套的「跨章批量应用」：写入路径仍然只有章提交那一条，
 * 绕过去就绕过了人审闸门（最高原则 12、13）。
 */
export function fetchUnappliedMemoryUpdates(
  projectId: string,
): Promise<UnappliedMemoryUpdatesResponse> {
  return callSidecar<UnappliedMemoryUpdatesResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/unapplied-memory-updates`,
  );
}

export function retryPostcommitTask(taskId: string): Promise<PostcommitRetryResponse> {
  return callSidecar<PostcommitRetryResponse>(
    `/api/postcommit-tasks/${encodeURIComponent(taskId)}/retry`,
    { method: 'POST' },
  );
}
