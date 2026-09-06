import { callSidecar, callSidecarStream } from '@/services/sidecarClient';
import type { ChapterBlueprint } from '@/types/blueprint';
import type { CandidateListResponse } from '@/types/candidate';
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
}
export interface JobAcceptedResponse { job: JobView; stream_url: string; }
export const getJob = (id: string) => callSidecar<JobView>(`/api/jobs/${encodeURIComponent(id)}`);
export const listUnfinishedJobs = () => callSidecar<JobView[]>('/api/jobs/unfinished');
export const streamJob = (id: string, signal?: AbortSignal) => callSidecarStream(`/api/jobs/${encodeURIComponent(id)}/stream`, signal);
export const pauseJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/pause`, { method: 'POST', body: JSON.stringify({ reason: '用户暂停' }) });
export const resumeJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/resume`, { method: 'POST' });
export const cancelJob = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: JSON.stringify({ reason: '用户取消' }) });
export const rerunNode = (id: string, node_name: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/rerun-node`, { method: 'POST', body: JSON.stringify({ node_name }) });
export const generateBlueprint = (chapter_id: string, payload: unknown) => callSidecar<JobAcceptedResponse>(`/api/chapters/${encodeURIComponent(chapter_id)}/blueprint`, { method: 'POST', body: JSON.stringify(payload) });
export const saveBlueprint = (chapter_id: string, payload: unknown) => callSidecar(`/api/chapters/${encodeURIComponent(chapter_id)}/blueprint`, { method: 'PUT', body: JSON.stringify(payload) });
export const generateChapter = (chapter_id: string, payload: unknown) => callSidecar<JobAcceptedResponse>(`/api/chapters/${encodeURIComponent(chapter_id)}/generate`, { method: 'POST', body: JSON.stringify(payload) });
export const getFindings = (id: string) => callSidecar(`/api/jobs/${encodeURIComponent(id)}/findings`);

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
 * ⚠ 这个操作会**丢弃当前的审校结论**：后端 `select_candidate` 把 findings
 * 置换、`revision_patch` 清空、审校相关节点从 completed_nodes 里摘掉
 * （`services/jobs_service.py`）。理由是审校结论绑定在某一稿的内容哈希上，
 * 换了稿子还留着旧结论就是错的。所以调用方必须在已有 Findings 时先让用户确认。
 */
export const selectCandidate = (id: string, candidate_id: string) => callSidecar<CandidateListResponse>(`/api/jobs/${encodeURIComponent(id)}/candidates/select`, { method: 'POST', body: JSON.stringify({ candidate_id }) });
