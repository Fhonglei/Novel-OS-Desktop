/**
 * Agent 中心（交接文档阶段 8，mockup `#scrAgents`）。
 *
 * ## 只读，且不加库表
 *
 * 展示：Agent / 所属组 / 能力槽位 / 当前模型 / 解析来源 / 输入输出要求。
 *
 * **不做**创建、删除、权限编辑。原因写在 `navDestinations.ts` 里：
 * 权限规则（规格 7.5）没有对应库表，做成可编辑就要先加表，而那属于
 * 「先定 Agent 权限模型」这件更大的事。加一个存不进去的编辑界面，
 * 比不做更糟——用户改完以为生效了。
 *
 * ## 数量与分类只能来自真实 API
 *
 * 四组 30 个（迁移 003）：planning 8 · writing 8 · review 7 · memory 7。
 * 组名从 `agent_group` 读，不在前端写死一份清单——写死的那份必然与库里漂移，
 * 而漂移的表现是「界面上有这个 Agent，实际不存在」。
 *
 * mockup 早期版本画的是 7 分类 26 个，那是编的；而且 7 分类与 4 组是交叉切分，
 * 不能作为子层。所以这里只按 `agent_group` 分组。
 *
 * ## 两个折叠区必须独立
 *
 * 「当前工作流」与「Agent 协作关系」各自独立展开，不是互斥 Accordion——
 * 用户经常要同时看这两块（对照「这一步是谁在跑」与「他把结果交给谁」）。
 */

import { useMemo, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import {
  WorkflowTimeline, workflowTitle, type WorkflowState,
} from '@/features/agents/WorkflowTimeline';
import { SLOT_LABELS } from '@/features/settings/slots';
import type { AgentModelStatus } from '@/types/models';

/**
 * 四组的中文名。key 与 `agents.agent_group` 的取值一致（迁移 003）。
 *
 * 未知组名原样显示：那说明库里加了新组而这里没跟上，显示原值比
 * 悄悄归到「其他」更容易被发现。
 */
const GROUP_LABEL: Record<string, string> = {
  planning: '规划与决策',
  writing: '写作',
  review: '审校',
  memory: '记忆与一致性',
};

/** 组的显示顺序＝创作流程顺序：先规划、再写、再审、最后落记忆。 */
const GROUP_ORDER = ['planning', 'writing', 'review', 'memory'];

/** 三级解析来源的中文名。与绑定矩阵同一套措辞，不另造。 */
const RESOLVED_BY_LABEL: Record<string, string> = {
  run_override: '本次任务临时指定',
  agent_binding: 'Agent 单独绑定',
  capability_slot: '继承槽位绑定',
};

interface Props {
  agents: AgentModelStatus[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  /** 去 Prompt 编辑器。那是这一页唯一真能改的东西。 */
  onOpenPrompts?: (() => void) | undefined;
  /** 去模型设置改绑定。 */
  onOpenSettings?: (() => void) | undefined;
  /**
   * `ai_style_detection` 槽位有没有绑定。
   *
   * 它是可选槽位（规格 3.1）：未绑定时降级为规则层加统计层，不是坏了。
   * 所以这个状态要显式展示三层，而不是一个「AI 味检测：不可用」。
   */
  aiStyleSlotBound: boolean;
  /**
   * 「当前工作流」的数据：展示哪个任务、它的节点事件。
   * 取数在外壳（活跃任务优先、运行中轮询），这里只渲染。
   */
  workflow: WorkflowState;
  onRetryWorkflow: () => void;
}

export function AgentCenter({
  agents, loading, error, onRetry, onOpenPrompts, onOpenSettings, aiStyleSlotBound,
  workflow, onRetryWorkflow,
}: Props) {
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set(GROUP_ORDER));
  /** 左栏搜索词。按 agent_name 与 agent_id 过滤已载入的清单。 */
  const [query, setQuery] = useState('');
  /* 两个折叠区各自独立的开关，不是一个 selectedPanel。 */
  const [showWorkflow, setShowWorkflow] = useState(false);
  const [showCollab, setShowCollab] = useState(false);
  /* 右栏详情选中的那一个。null = 还没选，右栏给一句说明而不是空白。 */
  const [selectedId, setSelectedId] = useState<string | null>(null);

  /** 按 agent_group 分组。组名与顺序都来自数据，未知组排在已知组之后。 */
  const groups = useMemo(() => {
    /*
     * 搜索先过滤，再分组。反过来（先分组再过滤组内）会留下空组标题，
     * 而一列「写作 0」「审校 0」的标题比不显示更难读。
     */
    const needle = query.trim().toLowerCase();
    const matched = needle === ''
      ? agents
      : agents.filter(agent =>
          agent.agent_name.toLowerCase().includes(needle)
          || agent.agent_id.toLowerCase().includes(needle));

    const byGroup = new Map<string, AgentModelStatus[]>();
    for (const agent of matched) {
      const list = byGroup.get(agent.agent_group) ?? [];
      list.push(agent);
      byGroup.set(agent.agent_group, list);
    }
    const known = GROUP_ORDER.filter(name => byGroup.has(name));
    const unknown = [...byGroup.keys()].filter(name => !GROUP_ORDER.includes(name)).sort();
    return [...known, ...unknown].map(name => ({
      name,
      items: (byGroup.get(name) ?? []).slice()
        .sort((a, b) => a.agent_id.localeCompare(b.agent_id)),
    }));
  }, [agents, query]);

  if (loading && agents.length === 0) {
    return <StateBlock type="loading" title="正在读取 Agent 清单……" />;
  }
  if (error !== null && agents.length === 0) {
    return <StateBlock
      type="error"
      title="读不到 Agent 清单"
      description={`${error} Agent 的定义在本地数据库里，读取失败不代表它们没了。`}
      nextStep="重试通常就能恢复。若数据库是新建的，检查迁移有没有跑完。"
      action={<button type="button" onClick={onRetry}>重试</button>}
    />;
  }
  if (agents.length === 0) {
    return <StateBlock
      type="error"
      title="Agent 清单是空的"
      /* 空清单不是正常状态：Agent 随迁移 003 种入库，空了说明迁移没跑完。 */
      description="Agent 定义随数据库迁移种入，正常情况下有四组共三十个。清单为空说明迁移没有跑完。"
      nextStep="重启应用让迁移重跑一次；若仍为空，看控制台里的启动日志。"
      action={<button type="button" onClick={onRetry}>重试</button>}
    />;
  }

  /*
   * 三栏（设计稿 `.ov-split.three`）：左分组树、中主区、右选中详情。
   *
   * 之前这一页是一列堆叠的文字块，因为覆盖层被做成了 980px 居中面板，
   * 三栏放不下。覆盖层改成整页之后，这里按设计稿铺开。
   */
  const selected = agents.find(item => item.agent_id === selectedId) ?? null;

  const blockedTotal = agents.filter(item => item.resolution === null).length;

  /*
   * 折叠头「执行中」标记的条件。提出来存变量，不写进 className 模板——
   * 样式覆盖守卫扫 className 表达式时会把内嵌数组的 'pending'/'running'
   * 误认成类名。
   */
  const workflowActive = workflow.job !== null
    && (workflow.job.status === 'pending' || workflow.job.status === 'running');

  /*
   * 用 MkScope 包裹，不把 mk 写在这个 div 上：mockup.css 的规则是后代
   * 选择器，mk 与设计稿类名落在同一个元素上**不匹配**（安装态实测同元素
   * 拿到的 gridTemplateColumns 是 none）。见 components/MkScope.tsx。
   */
  return <MkScope>
    <div className="ov-split three">
    <nav className="ov-nav" aria-label="Agent 分组">
      {/*
        搜索框（设计稿 `.tree-search`）。30 个 Agent 分四组，要找某一个
        得先猜它在哪组。搜索按 Agent 名与 id 过滤，匹配到的组自动展开——
        否则搜出结果却藏在收起的组里，看起来像没搜到。
      */}
      <div className="tree-search" style={{ margin: '0 0 10px' }}>
        <Icon name="search" small />
        <input
          value={query}
          onChange={event => setQuery(event.target.value)}
          placeholder="搜索 Agent"
          aria-label="搜索 Agent"
        />
      </div>
      <div className="ov-nav-head">
        <span>全部 Agent</span>
        <span className="count mono">{agents.length}</span>
      </div>
      {groups.map(group => {
        const open = expandedGroups.has(group.name);
        const blocked = group.items.filter(item => item.resolution === null).length;
        return <div key={group.name} className="ag-group">
          <button
            type="button"
            className="ag-group-h"
            aria-expanded={open}
            onClick={() => setExpandedGroups(current => {
              const next = new Set(current);
              if (next.has(group.name)) next.delete(group.name); else next.add(group.name);
              return next;
            })}
          >
            <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
            <span className="ag-group-name">{GROUP_LABEL[group.name] ?? group.name}</span>
            <span className="count">{group.items.length}</span>
          </button>
          {open && <div className="ag-kids">
            {group.items.map(agent => <button
              key={agent.agent_id}
              type="button"
              className={`ov-nav-item ag-item${
                agent.agent_id === selectedId ? ' on' : ''}`}
              onClick={() => setSelectedId(agent.agent_id)}
            >
              <span className="ag-item-name">{agent.agent_name}</span>
              {/*
                状态点：解析不出模型的那些是被阻断的，必须在树里就看得出来，
                否则用户要逐个点开才知道哪个不能跑。
              */}
              <span
                className={`dot ${agent.resolution === null ? 'dot-error' : 'dot-ready'}`}
                aria-hidden="true"
              />
            </button>)}
          </div>}
          {blocked > 0 && !open && <p className="ag-group-warn">{blocked} 个被阻断</p>}
        </div>;
      })}
      <div className="ag-foot">{groups.length} 个分组</div>
    </nav>

    <div className="ov-main">
      <AiStyleLayers bound={aiStyleSlotBound} onOpenSettings={onOpenSettings} />

      {/*
        当前工作流（设计稿 `.sec` + `.flow`）。
        这里**不显示百分比**——后端只给阶段与耗时，一个算出来的百分比
        会被当成「还剩多久」，而它并不是。没有任务在跑时走空态。

        时间线数据来自 `/api/jobs/{id}/node-events`（agent_runs 的回放），
        设计稿画的「等待中」行不画——后端没有计划节点清单（WorkflowTimeline
        文件头有完整理由）。
      */}
      <section className="ac-sec">
        <div className="flow">
          <button
            type="button"
            className="flow-h"
            aria-expanded={showWorkflow}
            onClick={() => setShowWorkflow(value => !value)}
          >
            <div>
              <span className="lbl">当前工作流</span>
              {/* 折叠着也要看得出「有没有任务、到哪一步了」，否则没人会点开。 */}
              <h4>{workflow.job === null
                ? '没有运行中的工作流'
                : workflowTitle(workflow.job)}</h4>
            </div>
            {workflowActive && <span className="tag purple sp">
              <i className="dot run" aria-hidden="true" style={{ marginRight: 5 }} />执行中
            </span>}
            <span
              className={`chev${workflowActive ? '' : ' sp'}`}
              aria-hidden="true"
            >{showWorkflow ? '▾' : '▸'}</span>
          </button>
          {showWorkflow && <div className="fbody">
            <WorkflowTimeline workflow={workflow} onRetry={onRetryWorkflow} />
          </div>}
        </div>
        <p className="hint">
          这一次任务现在怎么执行。不显示百分比——后端只给阶段与耗时。
        </p>
      </section>

      {/*
        Agent 协作关系（设计稿 `.lanes` 关系图）。
        它是**长期结构**，与有没有任务在跑无关，也与模型配好没有无关——
        所以首次启动时它照样完整可看。
      */}
      <section className="ac-sec">
        <div className="flow">
          <button
            type="button"
            className="flow-h"
            aria-expanded={showCollab}
            onClick={() => setShowCollab(value => !value)}
          >
            <div>
              <span className="lbl">Agent 协作关系</span>
              <h4>系统中的 Agent 长期怎么协作</h4>
            </div>
            <span className="chev sp" aria-hidden="true">{showCollab ? '▾' : '▸'}</span>
          </button>
          {showCollab && <div className="fbody">
            <div className="ac-lanes">
              {groups.map(group => <div className="ac-lane" key={group.name}>
                <span className="ac-lane-label">{GROUP_LABEL[group.name] ?? group.name}</span>
                <div className="ac-lane-items">
                  {group.items.map(agent => <button
                    key={agent.agent_id}
                    type="button"
                    className={`ac-node${agent.resolution === null ? ' is-blocked' : ''}${
                      agent.agent_id === selectedId ? ' on' : ''}`}
                    onClick={() => setSelectedId(agent.agent_id)}
                  >
                    <b>{agent.agent_name}</b>
                    <code>{agent.agent_id}</code>
                    <span className="ac-node-state">
                      <span
                        className={`dot ${agent.resolution === null ? 'dot-error' : 'dot-ready'}`}
                        aria-hidden="true"
                      />
                      {agent.resolution === null ? '阻断' : '就绪'}
                    </span>
                  </button>)}
                </div>
              </div>)}
            </div>
            <div className="ac-legend">
              <span><span className="dot dot-ready" aria-hidden="true" />就绪</span>
              <span><span className="dot dot-error" aria-hidden="true" />阻断（槽位未绑定）</span>
            </div>
          </div>}
        </div>
        <p className="hint">
          与「当前工作流」是两件事：这里是长期协作结构，上面是本次任务的执行进度。
          组之间不直接互调，产出经 LangGraph 的 state 传递；写入 Canon 必须经
          用户确认（最高原则 11、12）。
        </p>
      </section>

    {/* 分组清单 */}
    {groups.map(group => {
      const open = expandedGroups.has(group.name);
      return <section className="ac-group" key={group.name}>
        <button
          type="button"
          className="ac-group-h"
          aria-expanded={open}
          onClick={() => setExpandedGroups(current => {
            const next = new Set(current);
            if (next.has(group.name)) next.delete(group.name); else next.add(group.name);
            return next;
          })}
        >
          <span className="ac-group-name">{GROUP_LABEL[group.name] ?? group.name}</span>
          <code className="ac-group-key">{group.name}</code>
          <span className="ac-group-count">{group.items.length} 个</span>
          <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
        </button>

        {open && <div className="ac-rows">
          {group.items.map(agent => <AgentRow
            key={agent.agent_id}
            agent={agent}
            selected={agent.agent_id === selectedId}
            onSelect={() => setSelectedId(agent.agent_id)}
          />)}
        </div>}
      </section>;
    })}
    </div>

    {/*
      右栏：选中那一个的详情（设计稿 `.ov-aside`）。
      没选时不留空白，说明它是干什么用的——空白会被当成加载没完成。
    */}
    <aside className="ov-side" aria-label="Agent 详情">
      {selected === null
        ? <StateBlock
            size="mini"
            type="empty"
            title="选一个 Agent"
            description="左栏点任意一个，这里显示它的职责、能力槽位、当前模型与解析来源。"
          />
        : <AgentDetail
            agent={selected}
            onOpenPrompts={onOpenPrompts}
            onOpenSettings={onOpenSettings}
          />}

      {/*
        「这一页只读」原先是中栏顶部一大段说明，占掉第一屏。设计稿没有这段，
        它属于「用到时才需要知道」——所以收到右栏底部，靠近真正的动作按钮。
      */}
      <p className="ac-scope">
        <b>这一页只读。</b>建 / 删 Agent 与权限编辑不在这里——权限规则还没有
        对应的库表，做成可编辑会出现「改完存不进去」。
      </p>
    </aside>

    {/* 底部状态条（设计稿 `.ov-status`）：总数与阻断数常驻。 */}
    <footer className="ov-status">
      {/*
        总数用 `agents.length` 而不是过滤后的数量：搜索时状态条报的是
        「这个项目有多少 Agent」，不是「搜到几个」。后者已经体现在树里了，
        两个数字都叫「共 N 个」会让人以为 Agent 变少了。
      */}
      <span>共 {agents.length} 个 Agent · {groups.length} 组</span>
      <span className="ov-status-spacer" />
      {blockedTotal > 0
        ? <span className="ac-summary-warn">
            <span className="dot dot-error" aria-hidden="true" />
            {blockedTotal} 个解析不出模型，相关功能会被阻断
          </span>
        : <span>全部已解析出模型</span>}
    </footer>
    </div>
  </MkScope>;
}

/** 右栏详情。与中栏的行不同：这里逐项展开，不做压缩。 */
function AgentDetail({ agent, onOpenPrompts, onOpenSettings }: {
  agent: AgentModelStatus;
  onOpenPrompts?: (() => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
}) {
  const blocked = agent.resolution === null;
  return <div className="ag-detail">
    <header className="ag-detail-h">
      <h3>{agent.agent_name}</h3>
      <code>{agent.agent_id}</code>
      <span className={`tag ${blocked ? 'tag-down' : 'tag-accent'}`}>
        {blocked ? '解析不出模型' : '可运行'}
      </span>
    </header>

    <dl className="ag-detail-list">
      <div>
        <dt>能力槽位</dt>
        <dd>{SLOT_LABELS[agent.capability_slot] ?? agent.capability_slot}
          <code>{agent.capability_slot}</code>
        </dd>
      </div>
      <div>
        <dt>当前模型</dt>
        <dd>{agent.resolution === null
          ? <span className="ac-blocked-text">未解析出模型，这个 Agent 会被阻断</span>
          : <b>{agent.resolution.resolved_model.model_name}</b>}</dd>
      </div>
      {agent.resolution !== null && <div>
        <dt>来源</dt>
        {/* 三级解析：运行时覆盖 > Agent 绑定 > 能力槽位。来源不同，改的地方也不同。 */}
        <dd>{RESOLVED_BY_LABEL[agent.resolution.resolved_by] ?? agent.resolution.resolved_by}</dd>
      </div>}
      <div>
        <dt>输入输出要求</dt>
        <dd>
          {agent.requires_structured_output ? '需结构化输出' : '不要求结构化输出'}
          {' · '}
          {agent.requires_streaming ? '需流式' : '不要求流式'}
        </dd>
      </div>
      {agent.error !== null && <div>
        <dt>错误</dt>
        <dd className="ac-blocked-text">{agent.error}</dd>
      </div>}
    </dl>

    <div className="actions">
      {onOpenPrompts !== undefined
        && <button type="button" className="btn-sm" onClick={onOpenPrompts}>改 Prompt</button>}
      {onOpenSettings !== undefined
        && <button type="button" className="btn-sm" onClick={onOpenSettings}>改模型绑定</button>}
    </div>
    <p className="hint">
      单独运行某个 Agent 暂不可用：后端没有对应端点，做成按钮点了只会失败。
    </p>
  </div>;
}

/**
 * 一个可折叠区。
 *
 * 折叠头与内容是兄弟节点而非嵌套（交接文档 7.1：button 套 button 会让
 * HTML 解析器自动闭合外层，症状是「点了没反应」而源码标签是配平的）。
 */
function AgentRow({ agent, selected, onSelect }: {
  agent: AgentModelStatus;
  selected: boolean;
  /** 点行＝在右栏看它的详情。动作按钮在那边，这里不重复。 */
  onSelect: () => void;
}) {
  return <article
    className={`ac-row${agent.resolution === null ? ' is-blocked' : ''}${
      selected ? ' on' : ''}`}
    role="button"
    tabIndex={0}
    onClick={onSelect}
    onKeyDown={event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(); }
    }}
  >
    <div className="ac-row-main">
      <span className="ac-row-name">{agent.agent_name}</span>
      <code className="ac-row-key">{agent.agent_id}</code>
      <span className="tag">{SLOT_LABELS[agent.capability_slot] ?? agent.capability_slot}</span>
      {/* 输入输出要求：结构化与流式决定这个 Agent 能用哪些模型。 */}
      {agent.requires_structured_output && <span className="tag">需结构化输出</span>}
      {agent.requires_streaming && <span className="tag">需流式</span>}
    </div>

    <p className="ac-row-model">
      {agent.resolution === null
        ? <span className="ac-row-blocked">
            解析不出可用模型，这个 Agent 的相关功能会被阻断，不会回退到任何内置模型。
            {agent.error !== null && ` 原因：${agent.error}`}
          </span>
        : <>
            {/* wire_model_id 才是真正发给上游的那一串。 */}
            当前模型 <b>{agent.resolution.resolved_model.wire_model_id}</b>
            <span className="ac-row-by">
              {RESOLVED_BY_LABEL[agent.resolution.resolved_by] ?? agent.resolution.resolved_by}
            </span>
            {/*
              上下文窗口有数据源（`ResolvedModel.context_window`），显示它。

              温度与 top_p 刻意不显示：它们存在 `agents` 表里，但**没有 API 出口**
              （`ResolvedModel` 里没有这两个字段）。编一个数字出来是交接文档 3.3
              明令禁止的。要显示就得先给后端加字段，那属于改契约。
            */}
            <span className="ac-row-temp">
              上下文 {agent.resolution.resolved_model.context_window.toLocaleString('zh-CN')}
            </span>
          </>}
    </p>

    {/*
      这里**不再重复动作按钮**。设计稿把「改 Prompt / 改模型绑定」放在右侧
      详情栏里，对选中的那一个出现一次；平铺在 30 行上就是同一组按钮重复
      三十遍，屏幕被按钮塞满，而真正要读的信息（谁被阻断了）反而看不见。
    */}
  </article>;
}

/**
 * AI 味检测的三层状态（交接文档阶段 8）。
 *
 * ## 为什么必须显示三层而不是一个开关
 *
 * `ai_style_detection` 是**可选槽位**（规格 3.1）。未绑定时检测降级为
 * 规则层加统计层，仍然在工作——只是少了模型层。
 *
 * 显示成「AI 味检测：不可用」是错的：用户会以为这个功能完全没跑，
 * 于是不再相信它给出的任何结论。而实际上规则层与统计层的结论是有效的。
 *
 * ## 用黄色而非红色
 *
 * 这不是坏了，是降级。红色会让用户去排查一个不存在的故障。
 */
function AiStyleLayers({ bound, onOpenSettings }: {
  bound: boolean;
  onOpenSettings?: (() => void) | undefined;
}) {
  const layers = [
    {
      name: '模型层',
      ok: bound,
      note: bound
        ? '已绑定，用模型判断 AI 味'
        : '未绑定 —— 这一层不启用',
    },
    {
      name: '规则层',
      ok: true,
      note: '固定规则匹配，不依赖模型',
    },
    {
      name: '统计层',
      ok: true,
      note: '与文风档案的统计基线比对；没有档案时这一层显示为跳过',
    },
  ];

  return <section className={`ac-aistyle${bound ? '' : ' is-degraded'}`}>
    <div className="ac-aistyle-h">
      <h4>AI 味检测</h4>
      <span className="ac-aistyle-mode">
        当前模式：{bound ? '模型 + 规则 + 统计检测' : '规则 + 统计检测'}
      </span>
    </div>
    <ul className="ac-layers">
      {layers.map(layer => <li key={layer.name} className={layer.ok ? 'is-on' : 'is-off'}>
        {/* 符号加颜色双编码：灰度下也要看得出哪一层没启用。 */}
        <span className="ac-layer-mark" aria-hidden="true">{layer.ok ? '✓' : '⚠'}</span>
        <span className="ac-layer-name">{layer.name}</span>
        <span className="ac-layer-note">{layer.note}</span>
      </li>)}
    </ul>
    {!bound && <p className="ac-aistyle-note">
      这是<b>降级运行</b>，不是故障：规则层与统计层的结论仍然有效。
      绑定模型层之后检测会更准，但不绑也能用。
      {onOpenSettings !== undefined && <button
        type="button"
        className="btn-sm"
        onClick={onOpenSettings}
      >去绑定 AI 味检测槽位</button>}
    </p>}
  </section>;
}
