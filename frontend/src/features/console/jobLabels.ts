/**
 * 任务状态与类型的中文名。
 *
 * 控制台「后台任务」页与 Agent 中心「当前工作流」共用这两张表。
 * 原先 STATUS_LABEL 定义在 JobsTab 里，时间线上线后两处都要用——
 * 各写一份必然漂移（同一个状态在两屏叫两个名字，用户以为是两种状态）。
 *
 * key 与后端 `schemas/jobs.py` 的 JobStatus / JobType 枚举一致。
 * 后台任务页把未知值标为待核对，并在详情保留原值，避免悄悄归到「其他」。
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

/** `jobs.job_type` 的中文名。 */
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
  import: '内容导入',
};

/** 主行展示阶段名；原始节点标识留在可展开的任务详情中。 */
export const JOB_NODE_LABELS: Record<string, string> = {
  confirm_intent: '确认目标',
  build_context: '准备上下文',
  update_outline: '核对近纲',
  plan_chapter: '生成章节蓝图',
  plan_pacing: '规划节奏',
  plan_foreshadow: '规划伏笔',
  collect_constraints: '收集人物与世界约束',
  quality_gate_blueprint: '检查蓝图',
  write_prose: '撰写正文',
  prose_writer: '撰写正文',
  review_editorial: '综合审稿',
  validate_facts: '核验事实',
  review_specialists: '按需专项复核',
  review_selection: '综合检查选区',
  check_continuity: '检查连续性',
  check_redline: '检查红线',
  detect_ai_style: '检查文风',
  aggregate_findings: '汇总意见',
  quality_gate_revision: '评估修订结果',
  revise_draft: '生成修订补丁',
  apply_revision: '应用草稿修订',
  reset_review_cycle: '准备重新审校',
  human_review_gate: '等待作者审阅',
  prepare_canon_proposals: '准备本章确认清单',
  confirm_selection_intent: '确认选区操作',
  build_selection_context: '准备选区上下文',
  rewrite_selection: '生成选区修改',
  continue_prose: '续写正文',
  summarize_selection: '生成内容总结',
  check_selection_redline: '检查选区红线',
  check_selection_continuity: '检查选区连续性',
  persist_selection_patch: '保存修改建议',
};
