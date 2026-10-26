/** 职责目录只展示当前配置；任务与历史调用由当前协作视图负责。 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { isWritingCore, roleGroup, roleNote, roleName, ROLE_GROUP_LABELS, ROLE_GROUP_ORDER } from '@/features/agents/roleCatalog';
import { Icon, type IconName } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { isOptionalSlot, SLOT_LABELS } from '@/features/settings/slots';
import { updateAgentLimits } from '@/services/modelsClient';
import { listPrompts } from '@/services/promptsClient';
import { AgentCustomization } from '@/features/agents/AgentCustomization';
import type { AgentModelStatus } from '@/types/models';

const GROUP_ICONS: Record<string, IconName> = {
  plot: 'layers', prose: 'book', review: 'search', revision: 'diff',
  memory: 'db', conversation: 'users', specialist: 'search', legacy: 'layers',
};
const RESOLVED_BY_LABEL: Record<string, string> = {
  run_override: '本次任务临时指定', agent_binding: 'Agent 单独绑定', capability_slot: '继承槽位绑定',
};
function configurationOf(agent: AgentModelStatus) {
  if (!agent.implemented) return { className: 'off', label: '未实现' };
  if (agent.resolution !== null) return { className: 'done', label: '配置可用' };
  if (isOptionalSlot(agent.capability_slot)) return { className: 'off', label: '可选能力未配置' };
  if (!isWritingCore(agent.agent_id)) return { className: 'off', label: '使用时需配置' };
  return { className: 'err', label: '需配置模型' };
}
interface Props {
  agents: AgentModelStatus[]; loading: boolean; error: string | null; onRetry: () => void;
  onOpenPrompts?: ((agentId: string) => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
  aiStyleSlotBound: boolean;
  initialAgentId?: string | null;
}
export function AgentCenter({ agents, loading, error, onRetry, onOpenPrompts, onOpenSettings,
  aiStyleSlotBound, initialAgentId = null }: Props) {
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(initialAgentId);
  const detailRef = useRef<HTMLElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  useEffect(() => { if (selectedId) detailRef.current?.focus(); }, [selectedId]);
  function closeDetail() { setSelectedId(null); returnFocus.current?.focus(); }
  const [showPermissions, setShowPermissions] = useState(false);
  const [promptVersions, setPromptVersions] = useState<Record<string, string>>({});
  useEffect(() => { if (initialAgentId) setSelectedId(initialAgentId); }, [initialAgentId]);
  useEffect(() => {
    let live = true;
    void listPrompts().then(rows => { if (live) setPromptVersions(Object.fromEntries(rows.map(x => [x.agent_id, x.current_version]))); }).catch(() => {});
    return () => { live = false; };
  }, []);
  const groups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matched = agents.filter(a => `${a.agent_id} ${a.agent_name} ${roleName(a)} ${ROLE_GROUP_LABELS[roleGroup(a)]}`.toLowerCase().includes(needle));
    const order = [...new Set([...ROLE_GROUP_ORDER, ...matched.filter(a => a.implemented).map(roleGroup), 'planned'])];
    return order.map(group => ({ group, items: matched.filter(a => group === 'planned' ? !a.implemented : a.implemented && roleGroup(a) === group) })).filter(g => g.items.length);
  }, [agents, query]);
  const selected = agents.find(a => a.agent_id === selectedId) ?? null;
  if (loading && !agents.length) return <StateBlock type="loading" title="正在读取 Agent 清单……" />;
  if (!agents.length) return <StateBlock type="error" title={error ? '读不到 Agent 清单' : 'Agent 清单是空的'} description={error ?? 'Agent 定义尚未载入，请检查数据库迁移。'} action={<button className="btn" onClick={onRetry}>重试</button>} />;
  return <MkScope><div className="agent-directory">
    <main className="agent-directory-main">
      <div className="tree-search"><Icon name="search" small /><input aria-label="搜索 Agent" placeholder="搜索职责、名称或 Agent ID" value={query} onChange={e => setQuery(e.target.value)} /></div>
      <section className="agent-coordinator"><h2>主助手</h2><p>理解你的要求，按需委派专业职责，跟进结果。已有蓝图可复用，独立章节可分别推进。</p>{onOpenSettings && <button className="btn small" onClick={onOpenSettings}>配置助手模型</button>}<button className="btn small" onClick={event => { returnFocus.current = event.currentTarget; setSelectedId('conversation_responder'); }}>助手指令与技能</button></section>
      {groups.map(({ group, items }) => {
        const extra = ['conversation', 'specialist', 'legacy', 'planned'].includes(group);
        const renderCards = (list: AgentModelStatus[]) => <div className="agent-role-grid">{list.map(a => {
          const config = configurationOf(a);
          return <button type="button" key={a.agent_id} className={`agent-role-card${selectedId === a.agent_id ? ' on' : ''}`} aria-pressed={selectedId === a.agent_id} onClick={event => { returnFocus.current = event.currentTarget; setSelectedId(a.agent_id); }}>
            <strong>{group === 'memory' && a.agent_id === 'memory_extractor' ? '设定与记忆整理' : roleName(a)}</strong><span>{roleNote(a.agent_id)}</span><small className={`st-txt ${config.className}`}>{config.label}</small>
          </button>;
        })}</div>;
        const primary = items.find(a => a.agent_id === 'memory_extractor') ?? items[0]!;
        const cards = group === 'memory' && items.length > 1 && !query.trim() ? <>{renderCards([primary])}<details><summary>设定整理与摘要等内部能力</summary>{renderCards(items.filter(a => a !== primary))}</details></> : renderCards(items);
        const title = group === 'planned' ? '规划中（未实现）' : ROLE_GROUP_LABELS[group] ?? group;
        return extra ? <details key={`${group}:${query !== ''}`} open={query !== '' || undefined}><summary>{title} · {items.length}</summary>{cards}</details>
          : <section key={group}><h3>{title}</h3>{cards}</section>;
      })}
      {!groups.length && <p>没有匹配的职责。可以搜索旧名称或 Agent ID。</p>}
      <p className="hint">共 {agents.filter(a => a.implemented).length} 个已实现的内部 Agent。五类职责按需调用，记忆提案经作者确认后生效。</p>
      {agents.some(a => a.implemented && isWritingCore(a.agent_id) && !a.resolution) && <p className="ac-summary-warn">{agents.filter(a => a.implemented && isWritingCore(a.agent_id) && !a.resolution).length} 个核心职责解析不出模型，使用前需要配置。</p>}
    </main>
    {selected && <aside ref={detailRef} tabIndex={-1} className="agent-directory-detail" aria-label="Agent 详情" onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); closeDetail(); } }}>
      <button className="btn small" onClick={closeDetail}>关闭详情</button>
      {selected.implemented && promptVersions[selected.agent_id] && <div className="acts">
        <button className="btn primary small" onClick={() => detailRef.current?.querySelector('.agent-customization')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>编辑指令与技能</button>
        {onOpenPrompts && <button className="btn small" onClick={() => onOpenPrompts(selected.agent_id)}>编辑内置提示词</button>}
      </div>}
      <AgentDetail key={selected.agent_id} agent={selected} promptVersion={promptVersions[selected.agent_id] ?? null} aiStyleSlotBound={aiStyleSlotBound} showPermissions={showPermissions} onTogglePermissions={() => setShowPermissions(v => !v)} onOpenPrompts={onOpenPrompts} onOpenSettings={onOpenSettings} onLimitsSaved={onRetry} />
      {selected.implemented && promptVersions[selected.agent_id] && <AgentCustomization key={`config:${selected.agent_id}`} agentId={selected.agent_id} />}
    </aside>}
  </div></MkScope>;
}

function AgentDetail({
  agent, promptVersion, aiStyleSlotBound,
  showPermissions, onTogglePermissions, onOpenPrompts, onOpenSettings, onLimitsSaved,
}: {
  agent: AgentModelStatus;
  promptVersion: string | null;
  aiStyleSlotBound: boolean;
  showPermissions: boolean;
  onTogglePermissions: () => void;
  onOpenPrompts?: ((agentId: string) => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
  /** 改完运行限制后重新拉清单，让界面上的值来自库而不是本地状态。 */
  onLimitsSaved: () => void;
}) {
  const blocked = agent.resolution === null;
  const optional = isOptionalSlot(agent.capability_slot);
  const config = configurationOf(agent);
  /*
   * AI 味检测的三层状态（规格 3.1）走这一支。
   *
   * 上一版把它做成中栏顶部一张常驻大卡，占掉第一屏——而它只跟三十个
   * Agent 里的一个有关。设计稿把它放在**右栏详情的「当前模型」分组里**，
   * 选中 ai_style_detector 时才出现，这是对的：它是那个 Agent 的属性。
   */
  const isAiStyle = agent.agent_id === 'ai_style_detector';

  /* 头部（设计稿 `.dhead`）：图标方块 + 名字 + mono id + 状态点。 */
  const head = <div className="dhead">
      <div className="dico" aria-hidden="true"><Icon name={GROUP_ICONS[roleGroup(agent)] ?? 'users'} /></div>
      <div className="who">
        <h2>{roleName(agent)}</h2>
        <p>{agent.agent_id}</p>
        <div className={`st-txt ${config.className}`}>配置：{config.label}</div>
      </div>
      {/*
        稿的右上角有一个「…」更多菜单。这里不做：那个菜单里稿没画内容，
        而这一页能做的动作（改 Prompt / 配置模型）已经在底部动作栏里。
        一个点开是空的菜单比没有菜单更糟。
      */}
    </div>;

  /*
   * 未实现的 Agent 只给头部、一句说明与槽位。
   *
   * 模型、运行限制、Prompt、「配置模型」这些都不给：它没有 prompt 目录，编排图
   * 不调用它，改什么都不会生效。留着那些入口，用户会配完再困惑为什么没用。
   * 后端也拒绝给它新建单独绑定（`model_config_store.bind_agent_model`）。
   */
  if (!agent.implemented) {
    return <>
      {head}
      <div className="dgrp">
        <div className="dgrp-h">实现状态</div>
        <div className="dgrp-b">
          <p className="note" style={{ margin: 0 }}>
            <b>规划中，尚未实现。</b>规格里有这个 Agent，代码里还没有：编排图不会调用它，
            给它绑定模型不会生效。它不计入「已绑定 / 总数」。
          </p>
          {agent.resolution?.resolved_by === 'agent_binding' && <p className="dnote">
            <Icon name="warn" small />
            库里还留着一条给它的单独绑定（{agent.resolution.resolved_model.wire_model_id}），
            不会被使用；不想留可以到模型设置里清除。
          </p>}
        </div>
      </div>
      <div className="dgrp">
        <div className="dgrp-h">能力槽位</div>
        <div className="dgrp-b">
          <div className="kv">
            <span>槽位</span>
            <strong className="mono" style={{ fontSize: 10 }}>{agent.capability_slot}</strong>
          </div>
          <div className="kv">
            <span>中文名</span>
            <strong>{SLOT_LABELS[agent.capability_slot] ?? agent.capability_slot}</strong>
          </div>
        </div>
      </div>
    </>;
  }

  return <>
    {head}

    {/* 当前配置模型。这一页最常被问的就是它。 */}
    <div className="dgrp">
      <div className="dgrp-h">当前配置模型</div>
      <div className="dgrp-b">
        {isAiStyle
          ? <AiStyleLayers bound={aiStyleSlotBound} />
          : blocked
            ? <>
                <p className="note red" style={{ margin: 0 }}>
                  {agent.error ?? `能力槽位 ${agent.capability_slot} 未绑定模型，无法解析。`}
                </p>
                <div className="kv" style={{ marginTop: 7 }}>
                  <span>影响</span>
                  {/*
                    可选槽位未绑定是**降级**，必需槽位未绑定才是停用。
                    两者用同一句「已停用」会让用户去排查一个不存在的故障。
                  */}
                  <strong className={optional ? 'st-txt off' : 'st-txt err'}>
                    {optional ? '降级运行，不影响其余功能' : isWritingCore(agent.agent_id) ? '使用该核心职责前需配置模型' : '使用该辅助能力前需配置模型'}
                  </strong>
                </div>
                {!optional && <p className="dnote">
                  <Icon name="warn" small />
                  不会回退到任何内置模型——系统不预置模型（规格第 3 章）。
                </p>}
              </>
            : <>
                {/* wire_model_id 才是真正发给上游的那一串。 */}
                <div className="kv">
                  <span>生效模型</span>
                  <strong className="mono">{agent.resolution!.resolved_model.wire_model_id}</strong>
                </div>
                <div className="kv">
                  <span>来源</span>
                  <strong>{RESOLVED_BY_LABEL[agent.resolution!.resolved_by]
                    ?? agent.resolution!.resolved_by}</strong>
                </div>
                <div className="kv">
                  <span>上下文窗口</span>
                  <strong className="mono">
                    {agent.resolution!.resolved_model.context_window.toLocaleString('zh-CN')}
                  </strong>
                </div>
              </>}
        <p className="dnote">
          <Icon name="settings" small />配置影响后续执行，不代表历史任务使用的模型
        </p>
        {onOpenSettings !== undefined && <button
          type="button"
          className="btn small"
          style={{ width: '100%', marginTop: 9 }}
          onClick={onOpenSettings}
        >查看模型路由 <Icon name="arrow" small /></button>}
      </div>
    </div>

    <details><summary>高级详情：槽位、Prompt 与运行限制</summary>
    {/* 能力槽位。三行都有真实数据：槽位名、中文名、是否可留空。 */}
    <div className="dgrp">
      <div className="dgrp-h">能力槽位</div>
      <div className="dgrp-b">
        <div className="kv">
          <span>槽位</span>
          <strong className="mono" style={{ fontSize: 10 }}>{agent.capability_slot}</strong>
        </div>
        <div className="kv">
          <span>中文名</span>
          <strong>{SLOT_LABELS[agent.capability_slot] ?? agent.capability_slot}</strong>
        </div>
        <div className="kv">
          <span>是否可留空</span>
          <strong>{optional ? '可留空（降级运行）' : '使用该能力时需要'}</strong>
        </div>
      </div>
    </div>

    {/* 输入输出要求。决定这个 Agent 能用哪些模型，所以紧跟槽位。 */}
    <div className="dgrp">
      <div className="dgrp-h">输入输出要求</div>
      <div className="dgrp-b">
        <div className="chips">
          <span className="chip">
            {agent.requires_structured_output ? '需结构化输出' : '不要求结构化输出'}
          </span>
          <span className="chip">{agent.requires_streaming ? '需流式' : '不要求流式'}</span>
        </div>
        <p className="dnote">
          <Icon name="shield" small />只读外部组装好的 ContextPacket，不直连数据库
        </p>
      </div>
    </div>

    {/*
      运行限制。**这一页唯一另一处可写的东西**（另一处是 Prompt）。

      为什么它在只读页里可写：右下角那句「这一页只读」讲的是建 / 删 Agent 与
      权限编辑——那些没有库表。而 `max_cost` / `max_retries` 从迁移 001 起
      就有列，之前只是没人读也没接口写，于是成本闸门永远不可能触发。
    */}
    <AgentLimits agent={agent} onSaved={onLimitsSaved} />

    <p className="hint">{roleNote(agent.agent_id)}</p>

    {/* Prompt。版本号来自 `GET /api/prompts`，读不到显示「—」。 */}
    <div className="dgrp">
      <div className="dgrp-h">Prompt</div>
      <div className="dgrp-b">
        <div className="kv">
          <span>版本</span>
          <strong className="mono">{promptVersion ?? '—'}</strong>
        </div>
        {onOpenPrompts !== undefined && <button
          type="button"
          className="btn small"
          style={{ width: '100%', marginTop: 9 }}
          onClick={() => onOpenPrompts(agent.agent_id)}
        >改 Prompt</button>}
        <p className="dnote">
          <Icon name="warn" small />改 Prompt 影响所有后续章节，会记录版本
        </p>
      </div>
    </div>

    {/*
      权限（只读），默认收起。
      这里就是原先那个「这一页只读」方框的去处——稿把它收在这个分组的
      一行 hint 里。它属于「用到时才需要知道」，做成常驻方框会占掉右栏
      顶部，而右栏顶部该给「这个 Agent 用哪个模型」。
    */}
    <div className={`dgrp${showPermissions ? '' : ' shut'}`}>
      <button
        type="button"
        className="dgrp-h"
        aria-expanded={showPermissions}
        onClick={onTogglePermissions}
      >
        权限（只读）<span className="chev" aria-hidden="true">▾</span>
      </button>
      <div className="dgrp-b">
        <div className="kv"><span>可读</span><strong>外部组装的 ContextPacket</strong></div>
        <div className="kv"><span>可写</span><strong>无 · 只输出提案</strong></div>
        <p className="hint" style={{ marginTop: 6 }}>
          <b>权限只读。</b>建 / 删 Agent 与权限编辑不在这里——权限规则（规格 7.5）
          还没有对应的库表，做成可编辑会出现「改完存不进去」。
          这一页能改的是 Prompt 与上面那组运行限制，它们都有库表。
        </p>
      </div>
    </div>

    </details>
    {/* 底部动作栏（设计稿 `.dfoot`）。 */}
    <div className="dfoot">
      {/*
        「单独运行」置灰并写明缺什么，而不是留一个点了会失败的按钮：
        后端没有「运行单个 Agent」的端点。disabled 加 title，读屏也读得到。
      */}
      <button
        type="button"
        className="btn small primary"
        disabled
        title="单独运行某个 Agent 暂不可用：后端没有对应端点，做成按钮点了只会失败。"
      >单独运行</button>
      {onOpenSettings !== undefined && <button
        type="button"
        className="btn small"
        onClick={onOpenSettings}
      >配置模型</button>}
    </div>
    <p className="hint" style={{ padding: '0 14px 12px' }}>
      单独运行某个 Agent 暂不可用：后端没有对应端点，做成按钮点了只会失败。
    </p>
  </>;
}

/**
 * 运行限制：单次成本上限与总尝试次数（`agents.max_cost` / `max_retries`，
 * 规格 3.3）。
 *
 * ## 为什么必须把「上限不会生效」明说出来
 *
 * 成本闸门按**真实 usage 乘单价**累计。模型配置里没填输入或输出单价时，
 * 每次调用算出来都是 0，于是上限永远不会被触发。
 *
 * 这种情况下静默接受一个数字是最坏的做法：用户以为自己设了防线，而防线
 * 根本不存在。所以缺单价时这里给一条黄色提示，并指出去哪补。
 *
 * ## 为什么「取消上限」是单独一个按钮
 *
 * 输入框清空之后是「不改」还是「取消上限」，看不出来。做成两个动作，
 * 用户点的那一个就是他要的那一个。
 */
function AgentLimits({
  agent, onSaved,
}: { agent: AgentModelStatus; onSaved: () => void }) {
  /*
   * 输入框存字符串而不是 number：受控数字输入框在「清空」这一刻拿到的是
   * 空串，转成 number 会变 NaN 或 0，于是用户删不掉里面的字。
   */
  const [cost, setCost] = useState('');
  const [attempts, setAttempts] = useState('');
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  /*
   * 切换 Agent 时把输入框拉回那个 Agent 的当前值。
   *
   * 依赖里带上两个值本身，不只是 agent_id：保存成功后外壳会重拉清单，
   * 新值到达时输入框要跟着更新，否则界面上显示的是用户刚才输入的字符串
   * 而不是库里真正生效的值——两者不一致时（比如被夹过）用户该看到后者。
   */
  useEffect(() => {
    setCost(agent.max_cost === null ? '' : String(agent.max_cost));
    setAttempts(String(agent.max_retries));
    setFeedback(null);
  }, [agent.agent_id, agent.max_cost, agent.max_retries]);

  /*
   * 单价缺失＝闸门形同虚设。未绑定模型时不判这一条：那时更要紧的问题是
   * 「没绑模型」，右栏顶部已经在说了，这里再叠一条黄字只是噪音。
   */
  const model = agent.resolution?.resolved_model ?? null;
  const pricesMissing = model !== null
    && (model.price_input_per_1m === null || model.price_output_per_1m === null);

  async function submit(payload: Parameters<typeof updateAgentLimits>[1]) {
    setSaving(true);
    try {
      const view = await updateAgentLimits(agent.agent_id, payload);
      setFeedback({ ok: true, text: view.message });
      onSaved();
    } catch (caught) {
      setFeedback({
        ok: false,
        text: caught instanceof Error ? caught.message : '保存运行限制失败。',
      });
    } finally {
      setSaving(false);
    }
  }

  const costText = cost.trim();
  const attemptsText = attempts.trim();

  return <div className="dgrp">
    <div className="dgrp-h">运行限制</div>
    <div className="dgrp-b">
      <label className="kv" htmlFor={`limit-cost-${agent.agent_id}`}>
        <span>单次成本上限</span>
        <input
          id={`limit-cost-${agent.agent_id}`}
          className="mono"
          type="number"
          min="0"
          step="0.01"
          value={cost}
          onChange={event => setCost(event.target.value)}
          placeholder="不限"
          style={{ width: 88, textAlign: 'right' }}
        />
      </label>
      <label className="kv" htmlFor={`limit-attempts-${agent.agent_id}`}>
        <span>总尝试次数</span>
        <input
          id={`limit-attempts-${agent.agent_id}`}
          className="mono"
          type="number"
          min="1"
          max="10"
          step="1"
          value={attempts}
          onChange={event => setAttempts(event.target.value)}
          style={{ width: 88, textAlign: 'right' }}
        />
      </label>
      <p className="hint" style={{ marginTop: 6 }}>
        成本上限拦的是<b>失败后的重试</b>：这一次的钱已经花掉了，拦不住，
        能拦的是下一次。已经拿到的合格产出不会因为超限被作废。
        尝试次数是<b>总次数</b>，不是「再试几次」。
      </p>
      {pricesMissing && <p className="note warn" style={{ marginTop: 7 }}>
        <Icon name="warn" small />
        当前模型没有填输入 / 输出单价，每次调用算出来的花费都是 0，
        <b>成本上限不会生效</b>。要让它起作用，先去模型配置里补上单价。
      </p>}
      <div style={{ display: 'flex', gap: 6, marginTop: 9 }}>
        <button
          type="button"
          className="btn small primary"
          disabled={saving || (costText === '' && attemptsText === '')}
          onClick={() => {
            /*
             * 只提交填了的那一项。空的成本框不当成「取消」——取消走下面那个
             * 按钮，见本组件的文件头说明。
             */
            const payload: Parameters<typeof updateAgentLimits>[1] = {};
            if (costText !== '') payload.max_cost = Number(costText);
            if (attemptsText !== '') payload.max_retries = Number(attemptsText);
            void submit(payload);
          }}
        >{saving ? '保存中……' : '保存'}</button>
        <button
          type="button"
          className="btn small"
          disabled={saving || agent.max_cost === null}
          title={agent.max_cost === null
            ? '当前没有成本上限，无需取消。'
            : '清除成本上限，改回不限。尝试次数不受影响。'}
          onClick={() => void submit({ clear_max_cost: true })}
        >取消上限</button>
      </div>
      {feedback !== null && <p
        className={feedback.ok ? 'note' : 'note red'}
        style={{ marginTop: 7 }}
      >{feedback.text}</p>}
    </div>
  </div>;
}

/**
 * AI 味检测的三层状态（交接文档阶段 8，规格 3.1）。
 *
 * ## 为什么必须显示三层而不是一个开关
 *
 * `ai_style_detection` 是**可选槽位**。未绑定时检测降级为规则层加统计层，
 * 仍然在工作——只是少了模型层。
 *
 * 显示成「AI 味检测：不可用」是错的：用户会以为这个功能完全没跑，
 * 于是不再相信它给出的任何结论。而实际上规则层与统计层的结论是有效的。
 *
 * ## 用黄色而非红色
 *
 * 这不是坏了，是降级。红色会让用户去排查一个不存在的故障。
 *
 * 结构按设计稿 `renderDetail` 里的那一支：三行 `.kv` + 一条 `.note.warn`。
 */
function AiStyleLayers({ bound }: { bound: boolean }) {
  return <div className="ac-aistyle">
    {/* 符号加颜色双编码：灰度下也要看得出哪一层没启用。 */}
    <div className="kv">
      <span>模型层</span>
      <strong className={bound ? 'st-txt done' : 'st-txt wait'}>
        {bound ? '✓ 已绑定' : '⚠ 未绑定'}
      </strong>
    </div>
    <div className="kv">
      <span>规则层</span>
      <strong className="st-txt done">✓ 可用</strong>
    </div>
    <div className="kv">
      <span>统计层</span>
      <strong className="st-txt done">✓ 可用</strong>
    </div>
    {bound
      ? <p className="note" style={{ marginTop: 9 }}>
          当前模式：<b>模型 + 规则 + 统计检测</b>。三层齐全。
        </p>
      : <p className="note warn" style={{ marginTop: 9 }}>
          当前模式：<b>规则 + 统计检测</b>。这是<b>降级运行</b>，不是故障：
          规则层与统计层的结论仍然有效。绑定 ai_style_detection 槽位后三层齐全。
        </p>}
  </div>;
}


