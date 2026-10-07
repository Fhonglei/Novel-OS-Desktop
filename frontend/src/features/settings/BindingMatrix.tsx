/**
 * 9 个能力槽位 × 31 个 Agent 的绑定矩阵（设计稿 `#scrModels` 的模型路由页）。
 *
 * ## 结构照设计稿的 `.rtbl` 两级栅格表
 *
 * 此前这里是一套本项目自造的弹性布局（`.matrix` / `.slot-line` / `.slot-ident`
 * / `.slot-bound` / `.slot-tail`），稿里那套类名一个都没用上。换过来的理由不是
 * 「类名要一致」，是**信息排布本身不同**：稿是一张表，九个槽位的「绑了什么、
 * 预算多少、几个 Agent、几个被覆盖、状态」按列对齐，扫一眼就能比较；
 * 弹性布局每行自己排，同一个数字在九行里的横向位置都不一样，只能一行行读。
 *
 * 表头与槽位行都带 `.slot`，共用 mockup.css:440 那套七列模板——
 * 不在这里写行内列宽，否则表头与数据行会各写一份、迟早错开。
 *
 * ## 槽位行是 `<div>` 而不是稿里的 `<button>`
 *
 * 稿里整行可点（点开 Agent 明细）。这里做不到：行内有 `<select>`（选模型），
 * `<button>` 里放表单控件会被 HTML 解析器提前闭合外层 button，整行结构散掉。
 * 所以行是 div，展开由第一格那个 `▾` 按钮负责——与归档屏还原点表同一个处理。
 *
 * ## Agent 子行只做四列，不做稿里的七列
 *
 * 稿的 `.rrow.agent` 是七列：名称 / 分类 / 模型 / 来源 / **温度** / **最大
 * token** / **版本**。后三列这里不做——`/api/models/agents` 返回的
 * `AgentModelStatus` 上没有这三个字段。温度在后端确实存在
 * （`agents.temperature`，prompt 元数据里的 `temperature_hint`），但只在服务端
 * 按 agent 读，没有接口出来，稿里还把它画成**可编辑输入框**，要做就得先加写接口。
 * 画三个填不进真数字的格子，比不画糟：用户会以为那是当前生效的值。
 */

import { useState, type ReactNode } from 'react';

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
 * Agent 子行的列宽。
 *
 * `.rrow.agent`（mockup.css:442）自带七列模板，这里只有四列有真数据
 * （见文件头），所以按稿里各页的做法用行内 `grid-template-columns` 覆盖，
 * 取的是稿那七列的前四个值。两个 `fr` 列会把剩下的宽度吸收掉，
 * 不会在行尾留一段空白。
 */
const AGENT_COLS = 'minmax(120px,1.5fr) 72px minmax(0,1.05fr) minmax(96px,auto)';

/**
 * 三级解析来源（规格 3.2）。
 *
 * ```
 * agent_run_overrides   本轮临时指定   ← 优先级最高
 * agent_model_bindings  Agent 独立绑定
 * capability_bindings   槽位绑定
 * 都没有                阻断，不回退任何内置模型
 * ```
 *
 * **三种都必须显示得出来**：没有它，用户看不出某个 Agent 的模型是哪一级定的，
 * 出问题时「为什么这个 Agent 用的不是我在槽位上绑的那个」无法定位——
 * 而临时覆盖恰恰是最容易被忘掉的一级。
 *
 * `pill` 是设计稿 `.src-pill` 的三个变体。稿里正好是 slot / agent / run 三个，
 * 与这三级一一对应（mockup.css:457-459）：灰底＝继承，紫底＝Agent 自己绑的，
 * 青底＝本轮临时压着的。颜色差异就是「这一行为什么和同组不一样」的答案。
 */
const RESOLVED_BY_LABEL: Record<string, { short: string; pill: string; explain: string }> = {
  run_override: {
    short: '本轮指定',
    pill: 'run',
    explain: '这一级只对当前任务有效，优先级最高，会盖过下面两级。',
  },
  agent_binding: {
    short: 'Agent 绑定',
    pill: 'agent',
    explain: '这个 Agent 被单独指定了模型，不跟随槽位。',
  },
  capability_slot: {
    short: '继承槽位',
    pill: 'slot',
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
        本轮临时指定 → Agent 单独绑定 → 槽位绑定 → 都没有则阻断
      </span>
      。最后一级不会回退到任何内置模型。
    </p>
    <p className="hint">
      默认按五类核心职责运行，按实际操作检查模型。先配置剧情规划、正文写手、综合审稿与定向修订；
      设定与记忆整理可在记忆页单独选择本地小模型或 API 模型，专项复核按需配置。
    </p>
    <p className="hint">
      温度与 top_p 在 <b>Agent 级</b>，不在模型级：同一个模型在正文写手是 0.9、
      在连续性检查是 0.1。所以这张表只管「用哪个模型」，不管采样参数。
    </p>

    <div className="rtbl">
      {/* 表头也带 `.slot`：与槽位行共用同一套七列模板，不会错开。 */}
      <div className="rrow head slot">
        <span />
        <span>能力槽位</span>
        <span>绑定模型</span>
        <span>上下文预算</span>
        <span>Agent</span>
        <span>覆盖</span>
        <span>状态</span>
      </div>

      {SLOT_ORDER.map(slot => <SlotRows
        key={slot}
        slot={slot}
        binding={bindings.get(slot)}
        models={models}
        enabled={enabled}
        agents={agents.filter(agent => agent.capability_slot === slot && agent.implemented)}
        planned={agents.filter(agent => agent.capability_slot === slot && !agent.implemented)}
        missing={unboundRequired.has(slot)}
        disabled={disabled}
        open={expanded.has(slot)}
        onToggle={() => setExpanded(current => {
          const next = new Set(current);
          if (next.has(slot)) next.delete(slot); else next.add(slot);
          return next;
        })}
        onBindSlot={onBindSlot}
        onBindAgent={onBindAgent}
      />)}
    </div>
  </div>;
}

/**
 * 一个槽位：主行 + （可选的）降级说明 + 展开后的 Agent 子行。
 *
 * 拆成组件是因为主行要算六个派生值，塞在 `.map` 里会让那张表的 JSX
 * 读不出「哪几列」这个结构。
 */
function SlotRows({
  slot, binding, models, enabled, agents, planned, missing, disabled, open,
  onToggle, onBindSlot, onBindAgent,
}: {
  slot: CapabilitySlot;
  binding: CapabilityBinding | undefined;
  models: ModelConfig[];
  enabled: ModelConfig[];
  /** 这个槽位下**已实现**的 Agent。主行的计数、覆盖数、阻断数都只算它们。 */
  agents: AgentModelStatus[];
  /**
   * 这个槽位下只有种子行、没有实现的 Agent（后端 `implemented: false`）。
   * 不进任何计数、不给绑定下拉：编排图不调用它们，绑了不会生效。
   * 仍在展开区列出，否则用户会以为槽位下的 Agent 数和规格对不上是 bug。
   */
  planned: AgentModelStatus[];
  missing: boolean;
  disabled: boolean;
  open: boolean;
  onToggle: () => void;
  onBindSlot: (slot: CapabilitySlot, modelConfigId: string | null) => void;
  onBindAgent: (agentId: string, modelConfigId: string | null) => void;
}) {
  const bound = binding?.model_config_id
    ? models.find(model => model.model_config_id === binding.model_config_id)
    : undefined;
  const overridden = agents.filter(
    agent => agent.resolution?.resolved_by === 'agent_binding').length;
  /*
   * 临时覆盖单独计数。它是最容易被忘掉的一级：改了槽位却发现没生效，
   * 原因往往是还有一个 run_override 压在上面。所以在槽位主行就报出来。
   */
  const runOverridden = agents.filter(
    agent => agent.resolution?.resolved_by === 'run_override').length;
  /* 解析不出模型的 Agent 数。未绑定必需槽位是阻断项（规格 3.2、18.5）。 */
  const unresolved = agents.filter(agent => agent.resolution === null).length;
  const optional = isOptionalSlot(slot);

  /*
   * 状态列三档，与稿一致：
   * 必需槽位没绑 = 红「功能已停用」；可选槽位没绑 = 黄「降级运行」；绑了 = 绿「正常」。
   * 可选与必需必须分色：都标红的话，用户会去修一个本来就允许留空的槽位。
   */
  const state = bound
    ? { cls: 'done', text: '正常' }
    : optional
      ? { cls: 'wait', text: '降级运行' }
      : agents.length > 0 && unresolved === 0
        ? { cls: 'done', text: '使用独立绑定' }
        : { cls: 'wait', text: '使用时需配置' };

  /*
   * 例外提示。都是「表格的格子装不下、但不知道就会走弯路」的事。
   *
   * 刻意不做成常驻说明：九行里如果每行都挂两句话，真正异常的那一行就不
   * 突出了。所以每一条都有触发条件。
   */
  const notes: Array<{ key: string; body: ReactNode }> = [];
  /* 可选槽位留空是降级而不是坏了，必须明示降级到什么（规格 3.2）。 */
  if (optional && !bound && SLOT_DEGRADE_NOTE[slot]) {
    notes.push({ key: 'degrade', body: SLOT_DEGRADE_NOTE[slot] });
  }
  /*
   * 本轮临时指定是四级里最容易被忘掉的一级（见 RESOLVED_BY_LABEL），
   * 症状是「我在这行改了槽位，跑出来的还是别的模型」——用户会反复改这一行，
   * 而原因压在上面一级。「覆盖」列那个数字把它和持久的 Agent 绑定加在了
   * 一起，光看数字分不出哪一种。
   */
  if (runOverridden > 0) {
    notes.push({
      key: 'run',
      body: <>
        这个槽位下有 <b>{runOverridden} 个本轮临时指定</b>，
        优先级高于槽位绑定：改这一行不会影响它们，跑完这一轮才失效。
      </>,
    });
  }
  /*
   * 有 Agent 解析不出模型。不展开也要能看到：展开是个额外动作，
   * 而「这个槽位下有功能是停着的」属于结论。
   */
  if (unresolved > 0) {
    notes.push({
      key: 'unresolved',
      body: <>
        这个槽位下有 <b>{unresolved} 个 Agent 解析不出模型</b>，
        使用这些能力时需要配置；不会阻断不使用它们的操作，也不会回退到任何内置模型。
      </>,
    });
  }

  return <>
    <div className={`rrow slot${missing ? ' is-unbound' : ''}`}>
      {/*
        展开钮单独占第一格。稿里是整行可点，这里不行——行内有 select，
        button 套 select 会被解析器拆散（见文件头）。
        没有 Agent 用这个槽位时不给钮：点开是空的。
      */}
      {agents.length + planned.length > 0
        ? <button
            type="button"
            className="chev"
            aria-expanded={open}
            aria-label={`${SLOT_LABELS[slot]}：${open ? '收起' : '展开'} ${agents.length} 个 Agent`}
            onClick={onToggle}
          >{open ? '▾' : '▸'}</button>
        : <span />}

      <span>
        <b>{SLOT_LABELS[slot]}</b>
        {optional && <span className="tag">可留空</span>}
        <span className="slug">{slot}</span>
      </span>

      {/*
        稿里这一格是静态 `<span class="pick">主创模型 ▾</span>`。
        这里必须能改，所以是 `<select className="pick">`：`.pick` 的边框／圆角／
        底色在 select 上同样生效，稿里那个字面的 ▾ 由原生下拉箭头代替。
        `.pick.unset` 是虚线框——「这里还没填」比灰字更快被看见。
      */}
      <select
        className={`pick${bound ? '' : ' unset'}`}
        aria-label={`${SLOT_LABELS[slot]} 模型`}
        value={binding?.model_config_id ?? ''}
        disabled={disabled}
        onChange={event => onBindSlot(slot, event.target.value || null)}
      >
        <option value="">未绑定</option>
        {selectableFor(slot, enabled).map(model => (
          <option key={model.model_config_id} value={model.model_config_id}>
            {modelLabel(model)}
          </option>
        ))}
      </select>

      {/* 预算没设就是走模型默认，显示 — 而不是 0：0 会被读成「不给上下文」。 */}
      <span className="mono">
        {binding?.context_budget == null
          ? '—'
          : binding.context_budget.toLocaleString('zh-CN')}
      </span>
      <span className="mono">{agents.length}</span>
      {/*
        覆盖数 = Agent 单独绑定 + 本轮临时指定。两种性质不同（一个持久、
        一个跑完失效），所以 title 里分开说，真有临时指定时下面还有一条
        跨行提示——光一个合计数会让人去改错的那一级。
      */}
      <span
        className="mono"
        title={[
          overridden > 0 ? `${overridden} 个 Agent 单独绑定（持久）` : null,
          runOverridden > 0 ? `${runOverridden} 个本轮临时指定（跑完失效）` : null,
        ].filter(Boolean).join('；') || '全部继承槽位绑定'}
      >{overridden + runOverridden}</span>
      <span className={`route-st st-txt ${state.cls}`}>
        <i className={`dot${state.cls === 'done' ? '' : ` ${state.cls}`}`} aria-hidden="true" />
        {state.text}
      </span>
    </div>

    {/*
      跨整行的例外提示。三种都不塞进表格的格子里：状态格只有 104px、
      覆盖格只有 56px，而这几句都是要读完才有用的话。

      合成一处渲染而不是堆三个块：一个槽位最多同时命中两条
      （可选留空 + 有临时指定），分开写会在那种情况下叠出两条边框。
    */}
    {notes.map(note => <div className="rrow slot-note-row" key={note.key}>
      <p className="slot-note">{note.body}</p>
    </div>)}

    {open && <div className="agent-rows on">
      {agents.map(agent => <AgentRow
        key={agent.agent_id}
        agent={agent}
        models={models}
        disabled={disabled}
        onBindAgent={onBindAgent}
      />)}
      {planned.map(agent => <PlannedAgentRow
        key={agent.agent_id}
        agent={agent}
        disabled={disabled}
        onBindAgent={onBindAgent}
      />)}
    </div>}
  </>;
}

/**
 * 未实现的 Agent 一行。与 AgentRow 同列宽，但第三格不是下拉而是一句说明。
 *
 * 不给「为它单独绑模型」的入口：它没有 prompt，编排图不调用它，绑了等于没绑，
 * 后端也会拒绝（`model_config_store.bind_agent_model`）。库里若还留着早先的
 * 单独绑定，给一个清除钮——不替用户删，但给他删掉的路。
 */
function PlannedAgentRow({ agent, disabled, onBindAgent }: {
  agent: AgentModelStatus;
  disabled: boolean;
  onBindAgent: (agentId: string, modelConfigId: string | null) => void;
}) {
  const stale = agent.resolution?.resolved_by === 'agent_binding';
  return <div className="rrow agent" style={{ gridTemplateColumns: AGENT_COLS }}>
    <span>
      <b>{agent.agent_name}</b>
      <span className="slug">{agent.agent_id}</span>
    </span>
    <span>{agent.agent_group}</span>
    <span className="hint">未实现，绑定模型不会生效</span>
    {stale
      ? <button
          type="button"
          className="btn small"
          disabled={disabled}
          title="库里留着一条早先给它的单独绑定，不会被使用"
          onClick={() => onBindAgent(agent.agent_id, null)}
        >清除旧绑定</button>
      : <span className="src-pill slot" title="规格里有、代码里还没有；不计入这个槽位的 Agent 数">规划中</span>}
  </div>;
}

/**
 * 一个 Agent 一行。四列：名称+slug / 分类 / 模型 / 来源。
 *
 * 稿里还有温度、最大 token、版本三列，这里不做——数据不在
 * `AgentModelStatus` 上，见文件头。
 */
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

  return <>
    <div className="rrow agent" style={{ gridTemplateColumns: AGENT_COLS }}>
      <span>
        <b>{agent.agent_name}</b>
        <span className="slug">{agent.agent_id}</span>
      </span>
      {/* 分类（writing / review / …）。稿里这一列就是裸文本。 */}
      <span>{agent.agent_group}</span>

      <select
        className="pick"
        aria-label={`${agent.agent_id} 模型覆盖`}
        value={overrideValue}
        disabled={disabled}
        onChange={event => onBindAgent(agent.agent_id, event.target.value || null)}
      >
        <option value="">继承槽位</option>
        {models.map(model => (
          <option key={model.model_config_id} value={model.model_config_id}>
            {modelLabel(model)}
          </option>
        ))}
      </select>

      {/*
        来源标记 + 它下面那行**真正解析到的 wire ID**。

        两个都要可见，不能只留一个：来源说的是「哪一级定的」，wire ID 说的是
        「最后发给上游的是哪一串」。稿里这两件事分别由 `.pick.ro` 和
        `.src-pill` 承担；这里第三格已经是可改的下拉（稿那个 pick 是静态的），
        所以把 wire ID 挪到来源下面用 `.slug` 排——`.slug` 就是稿里
        「主行下面压一行等宽小字」的写法（mockup.css:445）。

        不能只挂在 title 里：继承槽位时下拉显示的是「继承槽位」四个字，
        那样整行看不到任何模型名，「这个 Agent 现在到底用哪个模型」
        就得靠悬停才能回答。
      */}
      {agent.resolution === null
        ? <span className="src-pill blocked">阻断</span>
        : <span>
            <span className={`src-pill ${by?.pill ?? 'slot'}`} title={by?.explain}>
              {by?.short ?? agent.resolution.resolved_by}
            </span>
            <span className="slug">{agent.resolution.resolved_model.wire_model_id}</span>
          </span>}
    </div>

    {/*
      解析不出来就是阻断，不回退任何内置模型（规格 3.2）。
      跨整行说完，不塞进 40px 的来源格、也不藏进 title：
      「为什么这个 Agent 点不动」是用户此刻唯一想知道的事。
    */}
    {agent.resolution === null && <div className="rrow agent-error-row">
      <p className="warning">
        解析不出可用模型 —— 这个 Agent 的相关功能会被阻断，不会回退到任何内置模型。
      </p>
    </div>}

    {/* 后端另外报的错也跨整行：挤在四列里读不完。 */}
    {agent.error && <div className="rrow agent-error-row">
      <p className="warning">{agent.error}</p>
    </div>}
  </>;
}

