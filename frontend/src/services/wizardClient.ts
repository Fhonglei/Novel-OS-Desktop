import { callSidecar, callSidecarStream } from '@/services/sidecarClient';
import type { ChapterBlueprint } from '@/types/blueprint';
import type { CandidateListResponse } from '@/types/candidate';
import type { GenerationParams } from '@/types/novel';
/**
 * 任务视图。字段名与后端 `schemas/jobs.py` 的 `JobView` 对齐。
 *
 * `error_type` / `error_detail` 曾经漏在这里：后端一直在返回，前端类型里没有，
 * 于是失败时只能读 `progress_note`——而终态迁移不动 progress_note，它还停在
 * 启动时那句「任务已开始执行」。结果是任务失败了，界面上却是一句过期的进度提示。
 */
export interface JobView {
  job_id: string;
  project_id: string;
  chapter_id: string | null;
  status: string;
  current_node: string | null;
  progress_note: string | null;
  error_type?: string | null;
  error_detail?: string | null;
  job_type?: string;
  created_at?: string;
  revision_round?: number;
}
export interface JobAcceptedResponse { job: JobView; stream_url: string; }
export type SpecialistCheck = 'continuity' | 'redline';
export interface GenerateChapterPayload {
  project_id: string;
  instruction?: string | null;
  blueprint_job_id?: string | null;
  blueprint_hash?: string | null;
  generation_params?: GenerationParams;
  specialist_checks?: SpecialistCheck[];
}
export const getJob = (id: string) => callSidecar<JobView>(`/api/jobs/${encodeURIComponent(id)}`);
export const listUnfinishedJobs = () => callSidecar<JobView[]>('/api/jobs/unfinished');
export const streamJob = (id: string, signal?: AbortSignal) => callSidecarStream(`/api/jobs/${encodeURIComponent(id)}/stream`, signal);
export const pauseJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/pause`, { method: 'POST', body: JSON.stringify({ reason: '用户暂停' }) });
export const resumeJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/resume`, { method: 'POST' });
export const cancelJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: JSON.stringify({ reason: '用户取消' }) });
export const rerunNode = (id: string, node_name: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/rerun-node`, { method: 'POST', body: JSON.stringify({ node_name }) });
export const generateBlueprint = (chapter_id: string, payload: unknown) => callSidecar<JobAcceptedResponse>(`/api/chapters/${encodeURIComponent(chapter_id)}/blueprint`, { method: 'POST', body: JSON.stringify(payload) });
export const saveBlueprint = (chapter_id: string, payload: unknown) => callSidecar(`/api/chapters/${encodeURIComponent(chapter_id)}/blueprint`, { method: 'PUT', body: JSON.stringify(payload) });
export const generateChapter = (chapter_id: string, payload: GenerateChapterPayload) => callSidecar<JobAcceptedResponse>(`/api/chapters/${encodeURIComponent(chapter_id)}/generate`, { method: 'POST', body: JSON.stringify(payload) });
/**
 * 审校已有正文：不规划、不重写，审完停在人审，批准后可以提交。
 * 手写或导入的章节只有走这一步才能提交（提交闸门要求本章有一次已批准的人审）。
 */
export const reviewChapter = (chapter_id: string, project_id: string, specialist_checks: SpecialistCheck[] = []) => callSidecar<JobAcceptedResponse>(`/api/chapters/${encodeURIComponent(chapter_id)}/review`, { method: 'POST', body: JSON.stringify({ project_id, specialist_checks }) });
export const getFindings = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/findings`);

export interface WorkflowSnapshot {
  job_id: string;
  operation: string | null;
  instruction: string | null;
  blueprint: ChapterBlueprint | null;
  blueprint_hash: string | null;
  blueprint_source_job_id: string | null;
  specialist_checks?: SpecialistCheck[];
  pacing_plan: Record<string, unknown> | null;
  foreshadow_plan: Record<string, unknown> | null;
  generation_params: Partial<GenerationParams>;
  completed_nodes: string[];
  prose_draft: string | null;
  draft_hash: string | null;
  selected_candidate_id: string | null;
  revision_round: number;
  human_review_decision: string | null;
  awaiting_explicit_commit: boolean;
  /** 本任务的这一稿已确认；老版本服务端未提供时不推断。 */
  prose_committed?: boolean;
}

export const getWorkflowState = (id: string) => callSidecar<WorkflowSnapshot>(`/api/jobs/${encodeURIComponent(id)}/workflow-state`);
export const resolveHumanReview = (id: string, decision: 'approved' | 'revise' | 'abort', payload: {
  draft_hash: string; candidate_id: string | null; feedback?: string;
}) => callSidecar<{ job: JobView; message: string }>(`/api/jobs/${encodeURIComponent(id)}/resolve-interrupt`, {
  method: 'POST', body: JSON.stringify({ decision, payload }),
});

export const saveGenerationDefaults = (projectId: string, params: GenerationParams) => callSidecar<GenerationParams>(
  `/api/projects/${encodeURIComponent(projectId)}`, { method: 'PUT', body: JSON.stringify(params) },
);

/** 章节蓝图（Planning Crew 的产出）。`blueprint` 为空时 `message` 说明原因。 */
export interface BlueprintResponse { blueprint: ChapterBlueprint | null; message: string | null }

/**
 * 检查点里的章节蓝图。
 *
 * 注意它和 `getJob` 的区别：`JobView` 只有状态与计量字段，产物一个都没有。
 * 向导第 3 步要核对的是产物，所以走这个口。
 */
export const getBlueprint = (id: string) => callSidecar<BlueprintResponse>(`/api/jobs/${encodeURIComponent(id)}/blueprint`);

/**
 * 草稿候选。响应已带完整正文，三卡并排不必再逐个取。
 *
 * 原先返回 `unknown`，调用处自己写了个只有四个字段的局部 interface，
 * 于是 `content` / `status` 这些实际存在的字段在类型层面「不存在」。
 */
export const getCandidates = (id: string) => callSidecar<CandidateListResponse>(`/api/jobs/${encodeURIComponent(id)}/candidates`);

/**
 * 选用某个候选。
 *
 * 后端按所选稿重新审校，旧稿意见标记失效并保留在历史中。
 * 意见与修订绑定到具体稿件，不能沿用到新候选；已有意见时先确认换稿。
 */
export const selectCandidate = (id: string, candidate_id: string) => callSidecar<CandidateListResponse>(`/api/jobs/${encodeURIComponent(id)}/candidates/select`, { method: 'POST', body: JSON.stringify({ candidate_id }) });
