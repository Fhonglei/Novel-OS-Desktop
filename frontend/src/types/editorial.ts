/**
 * AI 编辑部面板契约。与 `backend/schemas/editorial.py` 一一对应。
 *
 * 刻意**没有**进度百分比字段：一次 LLM 调用只有四态，不上报中间进度，
 * 任何百分比都是编的。真实可得的是 `elapsed_ms`（已耗时）与
 * `last_latency_ms`（上次同一个 Agent 跑完用了多久）。
 */

export type AgentActivity =
  | 'running'
  | 'done'
  | 'failed'
  | 'idle'
  | 'never_run'
  | 'unbound';

export interface AgentCard {
  agent_id: string;
  agent_name: string;
  agent_group: string;
  capability_slot: string;
  duty: string;
  activity: AgentActivity;
  current_node: string | null;
  /** 本次运行已耗时。只有 running 时有值，是真实经过的时间。 */
  elapsed_ms: number | null;
  /** 上次跑完用了多久，作为「大概还要多久」的参照。 */
  last_latency_ms: number | null;
  last_run_at: string | null;
  run_count: number;
  failed_count: number;
  tokens: number;
  model_name: string | null;
  note: string | null;
}

export interface AgentGroupView {
  group: string;
  label: string;
  agents: AgentCard[];
  running_count: number;
}

export interface EditorialStatus {
  /** 恒为 30（规格第 27 章）。 */
  total_agents: number;
  bound_agents: number;
  running_count: number;
  groups: AgentGroupView[];
  active_job_id: string | null;
  active_job_node: string | null;
  active_job_status: string | null;
  active_job_elapsed_ms: number | null;
  message: string;
}
