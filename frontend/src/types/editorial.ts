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
  | 'unbound'
  /** 只有种子行、没有实现。与 unbound 不同：配了模型也不会跑。 */
  | 'unimplemented';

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
  /** false 时 activity 恒为 unimplemented，且只出现在 `planned_agents` 里。 */
  implemented: boolean;
}

export interface AgentGroupView {
  group: string;
  label: string;
  agents: AgentCard[];
  running_count: number;
}

export interface EditorialStatus {
  /** 已实现的 Agent 数。不含 `planned_agents`——那些永远不会跑，不进分母。 */
  total_agents: number;
  bound_agents: number;
  running_count: number;
  groups: AgentGroupView[];
  /** 规格里有、代码里还没实现的 Agent。单独列出，不混进 `groups`。 */
  planned_agents: AgentCard[];
  active_job_id: string | null;
  active_job_node: string | null;
  active_job_status: string | null;
  active_job_elapsed_ms: number | null;
  message: string;
}
