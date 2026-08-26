/**
 * 9 个能力槽位 × 30 个 Agent 的绑定矩阵。
 *
 * ## 为什么按槽位分组而不是铺 30 张卡
 *
 * 用户在这一屏要回答的问题只有两个：**哪个槽位还缺绑定**、
 * **哪个 Agent 没走继承而是被单独覆盖了**。30 个 Agent 平铺成 30 行，
 * 这两个问题都得靠一行行翻才能回答。
 *
 * 所以：九行槽位是主结构，每行直接给结论（绑了什么、几个 Agent 继承它、
 * 几个被覆盖）；Agent 明细默认折叠，需要改覆盖时才展开。
 */

import { useState } from 'react';

import type { AgentModelStatus, CapabilityBinding, CapabilitySlot, ModelConfig } from '@/types/models';
import { SLOT_DEGRADE_NOTE, SLOT_LABELS, SLOT_ORDER, isOptionalSlot } from '@/features/settings/slots';

interface BindingMatrixProps {
  models: ModelConfig[];
  bindings: Map<CapabilitySlot, CapabilityBinding>;
  agents: AgentModelStatus[];
  /** readiness 报的未绑定必需槽位。 */
  unboundRequired: Set<CapabilitySlot>;
  disabled: boolean;
  onBindSlot: (slot: CapabilitySlot, modelConfigId: string | null) => void;
  onBindAgent: (agentId: string, modelConfigId: string | null) => void;
}

/**
 * 三级解析来源的中文名（规格 3.2）。
 *
 * ```
 * agent_run_overrides   本次任务临时指定   ← 优先级最高
 * agent_model_bindings  Agent 独立绑定
 * capability_bindings   槽位绑定
 * 都没有                阻断，不回退任何内置模型
 * ```
 *
 * **三种都必须显示得出来**：没有它，用户看不出某个 Agent 的模型是哪一级定的。
 * 出问题时「为什么这个 Agent 用的不是我在槽位上绑的那个」无法定位——
 * 而临时覆盖恰恰是最容易被忘掉的一级。
 */
const RESOLVED_BY_LABEL: Record<string, { short: string; explain: string }> = {
  run_override: {
    short: '本次任务临时指定',
    explain: '这一级只对当前任务有效，优先级最高，会盖过下面两级。',
  },
  agent_binding: {
    short: 'Agent 单独绑定',
    explain: '这个 Agent 被单独指定了模型，不跟随槽位。',
  },
  capability_slot: {
    short: '继承槽位绑定',
    explain: '跟随上面那一行的槽位绑定，改槽位这个 Agent 就跟着变。',
  },
};

/** 模型的展示名。display_name 只用于显示，永不参与请求。 */
function modelLabel(model: ModelConfig): string {
  return model.display_name ?? model.wire_model_id;
}

/**
 * 某个槽位能选哪些模型。
 *
 * 只有 embedding 槽位有硬性限制：必须勾了「支持 embedding」。后端两个写入口
 * 都会拒绝（`ModelConfigStore.bind_capability_slot` 与
 * `memory_service.bind_embedding_model`），所以这里把聊天模型从下拉里去掉——
 * 让用户选一个必然被拒的选项，然后读一句错误，是把校验当交互用。
 *
 * 其余八个槽位不在这里做「够不够格」的过滤：那属于兼容性警告
 * （规格 3.4，`ModelResolver._check_compatibility` 产出，警告不阻断运行）。
 * 在下拉里藏掉一个能用但不理想的模型，用户会以为它坏了。
 */
function selectableFor(slot: CapabilitySlot, enabled: ModelConfig[]): ModelConfig[] {
  return slot === 'embedding'
    ? enabled.filter(model => model.supports_embedding)
    : enabled;
}

export function BindingMatrix({
  models, bindings, agents, unboundRequired, disabled, onBindSlot, onBindAgent,
}: BindingMatrixProps) {
  const [expanded, setExpanded] = useState<Set<CapabilitySlot>>(new Set());
  const enabled = models.filter(model => model.enabled);

  return <div className="matrix">
    {/*
      解析优先级说明常驻。
      「改了槽位却没生效」是这一屏最常见的困惑，原因几乎总是有更高一级压着。
      把四级顺序摆在最上面，用户自己就能看出该去哪一级改。
    */}
    <p className="matrix-priority">
      <b>槽位是主体，模型是资源。</b>
      每个 Agent 的模型按四级依次解析：
      <span className="matrix-priority-chain">
        本次任务临时指定 → Agent 单独绑定 → 槽位绑定 → 都没有则阻断
      </span>
      。最后一级不会回退到任何内置模型。
    </p>
    <p className="hint">
      温度与 top_p 在 <b>Agent 级</b>，不在模型级：同一个模型在正文写手是 0.9、
      在连续性检查是 0.1。所以这张表只管「用哪个模型」，不管采样参数。
    </p>

    {SLOT_ORDER.map(slot => {
      const binding = bindings.get(slot);
      const bound = binding?.model_config_id
        ? models.find(model => model.model_config_id === binding.model_config_id)
        : undefined;
      const slotAgents = agents.filter(agent => agent.capability_slot === slot);
      const overridden = slotAgents.filter(
        agent => agent.resolution?.resolved_by === 'agent_binding',
      ).length;
      /*
       * 临时覆盖单独计数。它是最容易被忘掉的一级：改了槽位却发现没生效，
       * 原因往往是还有一个 run_override 压在上面。所以在槽位主行就报出来。
       */
      const runOverridden = slotAgents.filter(
        agent => agent.resolution?.resolved_by === 'run_override',
      ).length;
      /* 解析不出模型的 Agent 数。未绑定必需槽位是阻断项（规格 3.2、18.5）。 */
      const unresolved = slotAgents.filter(agent => agent.resolution === null).length;
      const optional = isOptionalSlot(slot);
      const missing = unboundRequired.has(slot);
      const open = expanded.has(slot);
      const selectable = selectableFor(slot, enabled);

      return <section
        className={`slot-group ${missing ? 'is-unbound' : ''} ${optional && !bound ? 'is-optional-empty' : ''}`}
        key={slot}
      >
        <div className="slot-line">
          <div className="slot-ident">
            <span className="slot-name">
              {SLOT_LABELS[slot]}
              {optional && <span className="tag">可留空</span>}
              {missing && <span className="tag tag-warn">缺绑定</span>}
            </span>
            <code className="slot-key">{slot}</code>
          </div>

          <div className="slot-bound">
            <span className={`slot-bound-value ${bound ? '' : 'is-empty'}`}>
              {bound ? modelLabel(bound) : '未绑定'}
            </span>
            <span className="slot-agent-count">
              {slotAgents.length === 0
                ? '没有 Agent 直接使用这个槽位'
                : [
                    `${slotAgents.length} 个 Agent 使用`,
                    overridden > 0 ? `${overridden} 个单独绑定` : null,
                    runOverridden > 0 ? `${runOverridden} 个本次任务临时指定` : null,
                    unresolved > 0 ? `${unresolved} 个解析不出模型` : null,
                    overridden === 0 && runOverridden === 0 && unresolved === 0 ? '全部继承' : null,
                  ].filter(Boolean).join(' · ')}
            </span>
          </div>

          <div className="slot-tail">
            <select
              aria-label={`${slot} 模型`}
              value={binding?.model_config_id ?? ''}
              disabled={disabled}
              onChange={event => onBindSlot(slot, event.target.value || null)}
            >
              <option value="">解除绑定</option>
              {selectable.map(model => (
                <option key={model.model_config_id} value={model.model_config_id}>
                  {modelLabel(model)}
                </option>
              ))}
            </select>
            {slotAgents.length > 0 && <button
              type="button"
              className="btn-quiet btn-sm"
              aria-expanded={open}
              onClick={() => setExpanded(current => {
                const next = new Set(current);
                if (next.has(slot)) next.delete(slot); else next.add(slot);
                return next;
              })}
            >
              {open ? '收起 Agent' : `展开 ${slotAgents.length} 个 Agent`}
            </button>}
          </div>
        </div>

        {/* 可选槽位留空时的降级说明。不能静默降级（规格 3.2）。 */}
        {optional && !bound && SLOT_DEGRADE_NOTE[slot] && (
          <p className="slot-note">{SLOT_DEGRADE_NOTE[slot]}</p>
        )}

        {open && <div className="agent-rows">
          {slotAgents.map(agent => <AgentRow
            key={agent.agent_id}
            agent={agent}
            models={enabled}
            disabled={disabled}
            onBindAgent={onBindAgent}
          />)}
        </div>}
      </section>;
    })}
  </div>;
}

function AgentRow({ agent, models, disabled, onBindAgent }: {
  agent: AgentModelStatus;
  models: ModelConfig[];
  disabled: boolean;
  onBindAgent: (agentId: string, modelConfigId: string | null) => void;
}) {
  const overrideValue = agent.resolution?.resolved_by === 'agent_binding'
    ? agent.resolution.resolved_model.model_config_id
    : '';
  const by = agent.resolution === null ? null : RESOLVED_BY_LABEL[agent.resolution.resolved_by];

  return <div className="agent-row">
    <div className="agent-ident">
      <span className="agent-name">{agent.agent_name}</span>
      <code className="agent-key">{agent.agent_id}</code>
    </div>

    <span className="agent-resolved">
      {agent.resolution === null
        /*
          解析不出来就是阻断，不回退任何内置模型（规格 3.2）。
          这句话要说清「为什么点不动」，不能只显示一个空值。
        */
        ? <span className="agent-blocked">
            解析不出可用模型 —— 这个 Agent 的相关功能会被阻断，不会回退到任何内置模型。
          </span>
        : <>
            {/* 展示 wire_model_id：这一串才是真正发给上游的东西。 */}
            当前解析 <b>{agent.resolution.resolved_model.wire_model_id}</b>
            {/*
              resolved_by 必须显示。没有它用户看不出某个 Agent 的模型是哪一级
              定的，出问题时无法定位（交接文档阶段 5 的验收项）。
            */}
            <span
              className={`agent-resolved-by is-${agent.resolution.resolved_by}`}
              title={by?.explain}
            >{by?.short ?? agent.resolution.resolved_by}</span>
          </>}
    </span>

    <select
      aria-label={`${agent.agent_id} 模型覆盖`}
      value={overrideValue}
      disabled={disabled}
      onChange={event => onBindAgent(agent.agent_id, event.target.value || null)}
    >
      <option value="">继承槽位</option>
      {models.map(model => (
        <option key={model.model_config_id} value={model.model_config_id}>
          {model.display_name ?? model.wire_model_id}
        </option>
      ))}
    </select>

    {agent.error && <p className="warning">{agent.error}</p>}
  </div>;
}
