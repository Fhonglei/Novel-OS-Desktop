/**
 * 任务状态与类型的中文名。
 *
 * 控制台「后台任务」页与 Agent 中心「当前工作流」共用这两张表。
 * 原先 STATUS_LABEL 定义在 JobsTab 里，时间线上线后两处都要用——
 * 各写一份必然漂移（同一个状态在两屏叫两个名字，用户以为是两种状态）。
 *
 * key 与后端 `schemas/jobs.py` 的 JobStatus / JobType 枚举一致。
 * 未知值由调用方原样显示（与 AgentCenter 的 GROUP_LABEL 同一约定：
 * 原样显示才能被发现，悄悄归到「其他」就永远没人知道枚举加了值）。
 */

import type { JobStatus } from '@/types/inspector';

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  pending: '排队中',
  running: '进行中',
  paused: '已暂停',
  awaiting_user: '等你处理',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

/** `jobs.job_type` 的中文名（迁移 017 后共 10 种）。 */
export const JOB_TYPE_LABELS: Record<string, string> = {
  chapter_generate: '章节生成',
  chapter_review: '章节审校',
  chapter_revise: '章节修订',
  chapter_continue: '章节续写',
  chapter_summarize: '章节总结',
  selection_polish: '选区润色',
  selection_rewrite: '选区改写',
  selection_expand: '选区扩写',
  chat_message: '对话消息',
  memory_extract: '记忆提取',
};
