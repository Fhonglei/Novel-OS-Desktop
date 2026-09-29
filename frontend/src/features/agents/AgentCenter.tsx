/**
 * Agent 中心（交接文档阶段 8，设计稿 `#scrAgents`）。
 *
 * ## 类名一律用设计稿那一套，不另造
 *
 * `.ag-tree` / `.ag-cat` / `.ag-row` / `.ag-item` / `.lanes` / `.lane` /
 * `.lane-lbl` / `.lane-nodes` / `.node` / `.ag-th` / `.ag-tr` / `.dhead` /
 * `.dico` / `.dgrp` / `.kv` / `.chips` / `.dnote` / `.dfoot` / `.legend`
 * ——**这些全都已经在 `styles/mockup.css` 里**，那份文件是设计稿 `<style>`
 * 块的原样搬运。
 *
 * 上一版在 agents.css 里另造了 `.ac-lanes` / `.ac-node` / `.ac-list` 去
 * 「复刻」它们的数值。那是错的：复刻出来的永远差一点（节点宽度、行高、
 * 灰阶各差一档，叠起来就是「看着不对」），而且设计稿改了这边不会跟着改。
 * 现在直接用稿的类名，视觉由 mockup.css 保证，这个文件只管把真实数据
 * 填进正确的结构里。
 *
 * ## 折叠默认展开，用 `.shut` 收起
 *
 * 设计稿的 `.fsec.shut .fbody{display:none}` 是**默认展开**、加类收起。
 * 上一版两个折叠区的初值都是 `false`，于是泳道图、图例、视图切换器全
 * 藏在收起的 body 里——屏幕上只剩两行折叠头，稿的主体内容一个也看不到。
 *
 * ## 以只读为主，可写的只有「有库表」的那两项
 *
 * 展示：Agent / 所属组 / 能力槽位 / 当前模型 / 解析来源 / 输入输出要求。
 *
 * **不做**创建、删除、权限编辑。原因写在 `navDestinations.ts` 里：
 * 权限规则（规格 7.5）没有对应库表，做成可编辑就要先加表，而那属于
 * 「先定 Agent 权限模型」这件更大的事。加一个存不进去的编辑界面，
 * 比不做更糟——用户改完以为生效了。
 *
 * 可写的是 Prompt（另一个页面）与运行限制（`AgentLimits`，本文件下方）。
 * 判据就是上一段那条：有库表、写进去真能生效的才做成可编辑。
 * `max_cost` / `max_retries` 从迁移 001 起就有列，此前只是没接口——
 * 而没有写入路径的成本闸门等于不存在。
 *
 * ## 数量与分类只能来自真实 API
 *
 * 四组 31 个：planning 8 · writing 8 · review 7 · memory 8。
 * 前 30 个来自迁移 003，memory 组的第 8 个是迁移 019 的 conversation_responder。
 * 组名从 `agent_group` 读，不在前端写死一份清单——写死的那份必然与库里
 * 漂移，而漂移的表现是「界面上有这个 Agent，实际不存在」。
 *
 * ## 两个折叠区必须独立
 *
 * 「当前工作流」与「Agent 协作关系」各自独立展开，不是互斥 Accordion——
 * 用户经常要同时看这两块（对照「这一步是谁在跑」与「他把结果交给谁」）。
 */

import { useEffect, useMemo, useState } from 'react';

import { Icon, type IconName } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import {
  WorkflowTimeline, workflowTitle, type WorkflowState,
} from '@/features/agents/WorkflowTimeline';
import { isOptionalSlot, SLOT_LABELS } from '@/features/settings/slots';
import { updateAgentLimits } from '@/services/modelsClient';
import { listPrompts } from '@/services/promptsClient';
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
  memory: '记忆与后处理',
};

/**
 * 分组沿用应用的线框图标体系，树、列表、泳道与详情共用映射。
 */
const GROUP_ICONS: Record<string, IconName> = {
  planning: 'layers',
  writing: 'book',
  review: 'search',
  memory: 'db',
};

/** 组的显示顺序＝创作流程顺序：先规划、再写、再审、最后落记忆。 */
const GROUP_ORDER = ['planning', 'writing', 'review', 'memory'];

/** 三级解析来源的中文名。与绑定矩阵同一套措辞，不另造。 */
const RESOLVED_BY_LABEL: Record<string, string> = {
  run_override: '本次任务临时指定',
  agent_binding: 'Agent 单独绑定',
  capability_slot: '继承槽位绑定',
};

/**
 * 调度组（设计稿 LANES 的第一道）。
 *
 * 这两个 Agent 在 `agent_group` 上分属 planning 与 memory，但它们做的是
 * 「派活」而不是「干活」：总编拆解目标分派任务，Router 挑本章参与的 Agent。
 * 稿把它们抽成单独一道，因为泳道图回答的是「谁把结果交给谁」——调度层
 * 混在策划与记忆道里，那条线就看不出来了。
 *
 * 写 id 而不是从数据推：这层语义在库里没有字段。库里没有的东西只能在
 * 前端标注，那就标注得能被发现——这两个 id 若哪天改名，下面的 `LANES`
 * 会因为筛不到而让「调度」道整道消失（不会显示成空道），而不是静默错分。
 *
 * **目前这两个都未实现**（后端 `implemented: false`），泳道只画已实现的
 * Agent，所以「调度」道现在整道不出现。这是对的：画出来就是在声称「有人
 * 在派活」，而实际每章所有节点都跑、放行由确定性质量网关决定。哪天实现了，
 * 后端把 `implemented` 翻成 true，这一道自己回来，这里不用改。
 */
const DISPATCH_AGENT_IDS = ['chief_editor', 'agent_router'];

/**
 * 五条泳道（设计稿的 `LANES`）。
 *
 * 不是按 `agent_group` 分四道——那样总编与 Router 会混进策划道和记忆道。
 * 判定函数只读 `agent_id` 与 `agent_group`，两个字段都来自真实 API。
 */
const LANES: Array<[string, (agent: AgentModelStatus) => boolean]> = [
  ['调度', agent => DISPATCH_AGENT_IDS.includes(agent.agent_id)],
  ['策划', agent => agent.agent_group === 'planning'
    && !DISPATCH_AGENT_IDS.includes(agent.agent_id)],
  ['执笔', agent => agent.agent_group === 'writing'],
  ['质检', agent => agent.agent_group === 'review'],
  ['记忆', agent => agent.agent_group === 'memory'
    && !DISPATCH_AGENT_IDS.includes(agent.agent_id)],
];

/** 任务执行状态与模型配置分开，不能用模型已绑定推断任务已完成。 */
type AgentState = 'done' | 'run' | 'off' | 'err' | 'wait';

const STATE_LABEL: Record<AgentState, string> = {
  run: '运行中',
  done: '已完成',
  off: '未参与',
  err: '失败',
  wait: '状态未知',
};

/** 按 agent_name 与 agent_id 过滤。空搜索词原样返回。 */
function matchQuery(list: AgentModelStatus[], query: string): AgentModelStatus[] {
  const needle = query.trim().toLowerCase();
  if (needle === '') return list;
  return list.filter(agent =>
    agent.agent_name.toLowerCase().includes(needle)
    || agent.agent_id.toLowerCase().includes(needle));
}

function configurationOf(agent: AgentModelStatus) {
  /*
   * 未实现排在最前：它可能还挂着一条旧绑定（resolution 不为 null），
   * 那时显示「可运行」是假话——编排图根本不调用它。用灰不用红：
   * 不是配置坏了，是还没做。
   */
  if (!agent.implemented) return { className: 'off', label: '未实现' };
  if (agent.resolution !== null) return { className: 'done', label: '可运行' };
  return isOptionalSlot(agent.capability_slot)
    ? { className: 'off', label: '可选能力未配置' }
    : { className: 'err', label: '需配置模型' };
}

/** 运行角色由后端解析节点映射；成功与失败只认本次任务最近一条调用记录。 */
function stateOf(
  agent: AgentModelStatus,
  ran: Map<string, boolean>,
  workflow: WorkflowState,
  activeAgentIds: string[] | null,
): AgentState {
  // 未实现的不会出现在任何任务里，「状态未知」对它是假的不确定。
  if (!agent.implemented) return 'off';
  if (workflow.error !== null) return 'wait';
  const active = workflow.job?.status === 'running' || workflow.job?.status === 'pending';
  if (active && (activeAgentIds?.includes(agent.agent_id)
    || workflow.job?.current_node === agent.agent_id)) return 'run';
  if (workflow.events?.truncated || (workflow.loading && workflow.events === null)
    || (workflow.job !== null && workflow.events === null)) return 'wait';
  const succeeded = ran.get(agent.agent_id);
  if (succeeded === true) return 'done';
  if (succeeded === false) return 'err';
  if (active && activeAgentIds === null) {
    // 运行角色快照没取到时，不把未见调用记录的角色断言成未参与。
    return 'wait';
  }
  return 'off';
}

interface Props {
  agents: AgentModelStatus[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  /** 去 Prompt 编辑器。那是这一页唯一真能改的东西。 */
  onOpenPrompts?: ((agentId: string) => void) | undefined;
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
  /** 与当前任务 id 匹配的后端运行角色快照。null 表示尚未核实。 */
  activeAgentIds?: string[] | null;
  /** 从 Prompt 返回时恢复原先查看的角色。 */
  initialAgentId?: string | null;
}

export function AgentCenter({
  agents, loading, error, onRetry, onOpenPrompts, onOpenSettings, aiStyleSlotBound,
  workflow, onRetryWorkflow, activeAgentIds = null, initialAgentId = null,
}: Props) {
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set(GROUP_ORDER));
  /** 左栏搜索词。按 agent_name 与 agent_id 过滤已载入的清单。 */
  const [query, setQuery] = useState('');
  /*
   * 两个折叠区各自独立的开关，不是一个 selectedPanel。
   *
   * 初值 true＝**默认展开**，与设计稿一致（稿的 `aria-expanded="true"`，
   * 收起靠加 `.shut` 类）。上一版初值是 false，屏幕上只剩两行折叠头，
   * 泳道图、图例、视图切换器全看不到。
   */
  const [showWorkflow, setShowWorkflow] = useState(true);
  const [showCollab, setShowCollab] = useState(true);
  /*
   * 右栏详情选中的那一个。
   *
   * 载入后**自动选中第一个**（设计稿的 `let acSel='plot_planner'` 也是开屏就
   * 有选中项）。原来初值是 null、右栏给一句「选一个 Agent」的说明——那句说明
   * 本身没错，但它让右栏在开屏时是空的，而这一屏三分之一的宽度都是它。
   */
  const [selectedId, setSelectedId] = useState<string | null>(initialAgentId);
  /*
   * 协作区的视图（设计稿 `#acSeg` 的 graph / list）。
   * 默认关系图：它回答的「谁和谁在一条泳道上」是打开这一区最常想看的事，
   * 稿里也是它带 `.on`。
   */
  const [collabView, setCollabView] = useState<'graph' | 'list'>('graph');
  /** 右栏两个默认收起的分组（设计稿的 `.dgrp.shut`）。 */
  const [showPermissions, setShowPermissions] = useState(false);

  /*
   * 清单载入后自动选中第一个。
   *
   * 依赖里只放 `agents`：用户手动选过之后不能再被覆盖回第一个，所以有
   * `selectedId === null` 这个前置判断——它同时保证了「清单刷新后保持
   * 用户的选择」。
   */
  useEffect(() => {
    if (selectedId === null && agents.length > 0) {
      // 优先选已实现的：开屏右栏展示一个「未实现」的 Agent 没有信息量。
      setSelectedId((agents.find(agent => agent.implemented) ?? agents[0]!).agent_id);
    }
  }, [agents, selectedId]);

  /*
   * 已实现 / 规划中两批。判据只认后端的 `implemented`（它钉在 prompt 目录上，
   * 见 backend/schemas/agent_catalog.py），前端不另写 id 清单。
   *
   * 规划中的不进分组树、泳道、列表与底部统计：它们永远不会跑，混在里面
   * 会让「N 个解析不出模型」永远清不零，用户会去配一批配了也没用的东西。
   * 但不藏掉——左栏单独一个默认收起的分组，点进去看得到它们是什么、为什么不跑。
   */
  const implementedAgents = useMemo(() => agents.filter(agent => agent.implemented), [agents]);
  const plannedAgents = useMemo(() => agents.filter(agent => !agent.implemented), [agents]);
  const [showPlanned, setShowPlanned] = useState(false);

  /*
   * Prompt 版本。
   *
   * 真实来源是 `GET /api/prompts` 的 `current_version`——`AgentModelStatus`
   * 里没有这个字段（那是模型解析状态）。
   *
   * 开屏就拉一次，不再懒加载：上一版只在切到列表视图时拉，因为当时只有
   * 那一列用得到。现在右栏详情的「Prompt」分组也要显示版本号，而右栏是
   * 开屏就有内容的（自动选中第一个），懒加载会让那一行长期显示「—」。
   *
   * 拉失败不给整页报错：版本号缺失时显示「—」，其余信息照常可读。
   * 为一个可选字段把整屏判死是不合适的取舍。
   */
  const [promptVersions, setPromptVersions] = useState<Record<string, string> | null>(null);
  useEffect(() => {
    let cancelled = false;
    void listPrompts()
      .then(list => {
        if (cancelled) return;
        setPromptVersions(Object.fromEntries(
          list.map(item => [item.agent_id, item.current_version])));
      })
      .catch(() => {
        // 读不到就留空表：下面按 agent_id 取不到时显示「—」。
        if (!cancelled) setPromptVersions({});
      });
    return () => { cancelled = true; };
  }, []);

  /*
   * 「这个 Agent 在本次任务里跑过吗、成功没有」。
   *
   * 来自 `/api/jobs/{id}/node-events` 的调用记录（每次调用结束落库）。
   * 同一个 Agent 可能重试多次。当前状态以最新记录为准；过去的失败
   * 仍完整保留在上方时间线，不把已经成功的重试永久显示成失败。
   */
  const ranAgents = useMemo(() => {
    const map = new Map<string, boolean>();
    for (const entry of workflow.events?.entries ?? []) {
      map.set(entry.agent_id, entry.succeeded);
    }
    return map;
  }, [workflow.events]);

  /** 按 agent_group 分组。组名与顺序都来自数据，未知组排在已知组之后。 */
  const groups = useMemo(() => {
    /*
     * 搜索先过滤，再分组。反过来（先分组再过滤组内）会留下空组标题，
     * 而一列「写作 0」「审校 0」的标题比不显示更难读。
     */
    const matched = matchQuery(implementedAgents, query);

    const byGroup = new Map<string, AgentModelStatus[]>();
    for (const agent of matched) {
      const list = byGroup.get(agent.agent_group) ?? [];
      list.push(agent);
      byGroup.set(agent.agent_group, list);
    }
    const known = GROUP_ORDER.filter(name => byGroup.has(name));
    const unknown = [...byGroup.keys()].filter(name => !GROUP_ORDER.includes(name)).sort();
    /*
     * 组内**保持接口给的顺序**，不按 agent_id 排字母序。
     *
     * 后端按迁移 003 的插入顺序返回，那是创作流程顺序（总编 → 大纲导演 →
     * 剧情策划 → …），与设计稿左栏一致。按 id 排字母序会把它打乱成
     * 「人物/总编/伏笔/叙事线/大纲导演」——读起来像随机排列。
     */
    return [...known, ...unknown].map(name => ({
      name,
      items: byGroup.get(name) ?? [],
    }));
  }, [implementedAgents, query]);
  const plannedMatched = useMemo(() => matchQuery(plannedAgents, query), [plannedAgents, query]);
  /* 搜索命中规划中的 Agent 时自动展开，否则搜出结果却藏在收起的组里，看起来像没搜到。 */
  const plannedOpen = showPlanned || (query.trim() !== '' && plannedMatched.length > 0);

  if (loading && agents.length === 0) {
    /* rows 骨架：接下来出现的是「图标 + 名字 + 一句说明」的列表，见稿 1844。 */
    return <StateBlock type="loading" title="正在读取 Agent 清单……" skeleton="rows" />;
  }
  if (error !== null && agents.length === 0) {
    return <StateBlock
      type="error"
      title="读不到 Agent 清单"
      description={`${error} Agent 的定义在本地数据库里，读取失败不代表它们没了。`}
      nextStep="重试通常就能恢复。若数据库是新建的，检查迁移有没有跑完。"
      action={<button type="button" className="btn primary small" onClick={onRetry}>重试</button>}
    />;
  }
  if (agents.length === 0) {
    return <StateBlock
      type="error"
      title="Agent 清单是空的"
      /* 空清单不是正常状态：Agent 随迁移 003 种入库，空了说明迁移没跑完。 */
      description="Agent 定义随数据库迁移种入，正常情况下有四组共三十个。清单为空说明迁移没有跑完。"
      nextStep="重启应用让迁移重跑一次；若仍为空，看控制台里的启动日志。"
      action={<button type="button" className="btn primary small" onClick={onRetry}>重试</button>}
    />;
  }

  const selected = agents.find(item => item.agent_id === selectedId) ?? null;
  /* 两个统计都只算已实现的：未实现的永远解析不出「能跑」，算进来这条红字永远清不掉。 */
  const blockedTotal = implementedAgents.filter(item => item.resolution === null
    && !isOptionalSlot(item.capability_slot)).length;
  const optionalUnbound = implementedAgents.filter(item => item.resolution === null
    && isOptionalSlot(item.capability_slot)).length;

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
    <div className="ov-split three agent-center-workspace">
    <nav className="ov-nav" aria-label="Agent 分组">
      {/*
        搜索框（设计稿 `.tree-search`）。31 个 Agent 分四组，要找某一个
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
        <span>全部 AGENT</span>
        <span className="count mono">{implementedAgents.length}</span>
      </div>

      {/* 分组树（设计稿 `.ag-tree` / `.ag-cat` / `.ag-row` / `.ag-item`）。 */}
      <div className="ag-tree">
        {groups.map(group => {
          const open = expandedGroups.has(group.name);
          return <div key={group.name} className={`ag-cat${open ? '' : ' shut'}`}>
            <button
              type="button"
              className="ag-row"
              aria-expanded={open}
              onClick={() => setExpandedGroups(current => {
                const next = new Set(current);
                if (next.has(group.name)) next.delete(group.name); else next.add(group.name);
                return next;
              })}
            >
              <span className="chev" aria-hidden="true">▾</span>
              <span className="emo" aria-hidden="true"><Icon name={GROUP_ICONS[group.name] ?? 'users'} small /></span>
              <span>{GROUP_LABEL[group.name] ?? group.name}</span>
              <span className="n">{group.items.length}</span>
            </button>
            {/*
              收起靠 `.ag-cat.shut .ag-kids{display:none}`（设计稿），
              不做条件渲染：CSS 收起时子项仍在 DOM 里，读屏的浏览顺序
              与展开时一致，展开也不会重新挂载一遍。
            */}
            <div className="ag-kids">
              {group.items.map(agent => {
                const config = configurationOf(agent);
                return <button
                  key={agent.agent_id}
                  type="button"
                  className={`ag-item${agent.agent_id === selectedId ? ' on' : ''}`}
                  title={`配置：${config.label}`}
                  onClick={() => setSelectedId(agent.agent_id)}
                >
                  <span className="nm">{agent.agent_name}</span>
                  {/*
                    状态点：解析不出模型的那些是被阻断的，必须在树里就看得出来，
                    否则用户要逐个点开才知道哪个不能跑。
                  */}
                  <i className={`dot ${config.className}`} aria-hidden="true" />
                </button>;
              })}
            </div>
          </div>;
        })}

        {/*
          规划中（未实现）。结构与上面四组相同（`.ag-cat` / `.shut`），只是默认收起：
          这些 Agent 规格里有、代码里没有，常驻展开会把在用的挤到下面去。
        */}
        {plannedMatched.length > 0 && <div className={`ag-cat${plannedOpen ? '' : ' shut'}`}>
          <button
            type="button"
            className="ag-row"
            aria-expanded={plannedOpen}
            onClick={() => setShowPlanned(value => !value)}
          >
            <span className="chev" aria-hidden="true">▾</span>
            <span className="emo" aria-hidden="true"><Icon name="more" small /></span>
            <span>规划中（未实现）</span>
            <span className="n">{plannedMatched.length}</span>
          </button>
          <div className="ag-kids">
            {plannedMatched.map(agent => <button
              key={agent.agent_id}
              type="button"
              className={`ag-item${agent.agent_id === selectedId ? ' on' : ''}`}
              title="未实现：编排图不会调用它，绑定模型不会生效"
              onClick={() => setSelectedId(agent.agent_id)}
            >
              <span className="nm">{agent.agent_name}</span>
              <i className="dot off" aria-hidden="true" />
            </button>)}
          </div>
        </div>}
      </div>

      <div className="ag-foot">
        <Icon name="layers" small />
        <span>{groups.length} 个分组</span>
      </div>
    </nav>

    <div className="ov-main">
      {/*
        当前工作流（设计稿 `.sec.fsec` + `.flow`）。
        这里**不显示百分比**——后端只给阶段与耗时，一个算出来的百分比
        会被当成「还剩多久」，而它并不是。没有任务在跑时走空态。
      */}
      <section className={`sec fsec${showWorkflow ? '' : ' shut'}`}>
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
            >▾</span>
          </button>
          <div className="fbody">
            <WorkflowTimeline workflow={workflow} onRetry={onRetryWorkflow} />
          </div>
        </div>
        <p className="hint" style={{ marginTop: 8 }}>
          这一次任务现在怎么执行。不显示百分比——后端只给阶段与耗时。
        </p>
      </section>

      {/*
        Agent 协作关系（设计稿 `.sec.fsec` 里的 `.lanes`）。
        它是**长期结构**，与有没有任务在跑无关，也与模型配好没有无关——
        所以首次启动时它照样完整可看。
      */}
      <section className={`sec fsec${showCollab ? '' : ' shut'}`}>
        <div className="flow">
          {/*
            折叠头与段控件必须是**兄弟**，不能嵌套：button 里再放 button
            会被 HTML 解析器自动闭合外层，整棵树被拆散（交接文档 7.1）。
            设计稿为此专门有一个 `.flow-h-row` 容器。
          */}
          <div className="flow-h-row">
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
              <span className="chev sp" aria-hidden="true">▾</span>
            </button>
            {/*
              关系图 / 列表两个视图（设计稿的 `#acSeg`）。它在折叠头**同一行
              的右端**、折叠头外面——放进 fbody 里的话收起就看不见了。

              两者看的是同一批 Agent，回答的问题不同：关系图看「谁和谁在
              一条泳道上」，列表看「槽位与 Prompt 版本这些逐项字段」。
              选中态两个视图**共用** `selectedId`。
            */}
            <div className="seg" role="group" aria-label="协作视图">
              <button
                type="button"
                className={collabView === 'graph' ? 'on' : ''}
                aria-pressed={collabView === 'graph'}
                onClick={() => setCollabView('graph')}
              >关系图</button>
              <button
                type="button"
                className={collabView === 'list' ? 'on' : ''}
                aria-pressed={collabView === 'list'}
                onClick={() => setCollabView('list')}
              >列表</button>
            </div>
          </div>

          <div className="fbody">
            {collabView === 'graph' && <div style={{ padding: '0 12px 12px' }}>
              <div className="lanes">
                {LANES.map(([label, belongs]) => {
                  /* 只画已实现的：泳道回答「谁把结果交给谁」，不跑的 Agent 不交接任何东西。 */
                  const items = implementedAgents.filter(belongs);
                  /* 空道不画：一条只有标签的空泳道看起来像渲染坏了。 */
                  if (items.length === 0) return null;
                  return <div className="lane" key={label}>
                    <span className="lane-lbl">{label}</span>
                    <div className="lane-nodes">
                      {items.map(agent => {
                        const state = stateOf(agent, ranAgents, workflow, activeAgentIds);
                        const config = configurationOf(agent);
                        return <button
                          key={agent.agent_id}
                          type="button"
                          className={`node${agent.agent_id === selectedId ? ' on' : ''}`}
                          onClick={() => setSelectedId(agent.agent_id)}
                        >
                          <b>
                            <span className="emo" aria-hidden="true">
                              <Icon name={GROUP_ICONS[agent.agent_group] ?? 'users'} small />
                            </span>
                            {agent.agent_name}
                          </b>
                          <i>{agent.agent_id}</i>
                          <em><span className={`st-txt ${config.className}`}>配置：{config.label}</span></em>
                          <em>
                            <i className={`dot ${state}`} aria-hidden="true" />
                            <span className={`st-txt ${state}`}>任务：{STATE_LABEL[state]}</span>
                          </em>
                        </button>;
                      })}
                    </div>
                  </div>;
                })}
              </div>
              {/* 图例仅解释任务执行；模型能否运行在每个角色上单独标注。 */}
              <div className="legend">
                <span><i className="dot run" aria-hidden="true" />运行中</span>
                <span><i className="dot" aria-hidden="true" />已完成</span>
                <span><i className="dot off" aria-hidden="true" />未参与</span>
                <span><i className="dot err" aria-hidden="true" />失败</span>
                <span><i className="dot wait" aria-hidden="true" />状态未知</span>
              </div>
            </div>}

            {/*
              列表视图（设计稿 `#acList`）。五列与稿一致：
              Agent / 组 / 状态 / 能力槽位 / Prompt 版本。

              用 `<table>` 而不是稿里的 div：这是五列的表格数据，屏幕阅读器
              需要列头关联（规格要求无障碍合规）。视觉靠稿的 `.ag-th` /
              `.ag-tr` 类——它们本身就是 `display:grid`，套在 table 元素上
              一样生效（grid 会覆盖 table 的默认 display）。
            */}
            {collabView === 'list' && <table
              className="ag-list"
              aria-label="Agent 列表"
              style={{ padding: '0 12px 12px' }}
            >
              <thead>
                <tr className="ag-th">
                  <th scope="col">Agent</th>
                  <th scope="col">组</th>
                  <th scope="col">配置 / 本次任务</th>
                  <th scope="col">能力槽位</th>
                  <th scope="col">Prompt 版本</th>
                </tr>
              </thead>
              <tbody>
                {implementedAgents.map(agent => {
                  const state = stateOf(agent, ranAgents, workflow, activeAgentIds);
                  const config = configurationOf(agent);
                  return <tr
                    key={agent.agent_id}
                    className={`ag-tr${agent.agent_id === selectedId ? ' on' : ''}`}
                  >
                    <th scope="row" className="nm">
                      <i className="emo" aria-hidden="true">
                        <Icon name={GROUP_ICONS[agent.agent_group] ?? 'users'} small />
                      </i>
                      <button
                        type="button"
                        aria-pressed={agent.agent_id === selectedId}
                        onClick={() => setSelectedId(agent.agent_id)}
                      >
                        {agent.agent_name}
                      </button>
                    </th>
                    <td>{GROUP_LABEL[agent.agent_group] ?? agent.agent_group}</td>
                    <td>
                      <div className={`st-txt ${config.className}`}>配置：{config.label}</div>
                      <div className={`st-txt ${state}`}>任务：{STATE_LABEL[state]}</div>
                    </td>
                    {/*
                      槽位与 Prompt 版本用 mono：它们是标识符，等宽下逐字符
                      对比才看得出差异（稿里也是 .mono）。
                    */}
                    <td className="mono">{agent.capability_slot}</td>
                    <td className="mono">{promptVersions?.[agent.agent_id] ?? '—'}</td>
                  </tr>;
                })}
              </tbody>
            </table>}
          </div>
        </div>
        <p className="hint" style={{ marginTop: 8 }}>
          与「当前工作流」是两件事：这里是长期协作结构，上面是本次任务的执行进度。
          组之间不直接互调，产出经 LangGraph 的 state 传递；写入 Canon 必须经
          用户确认（最高原则 11、12）。两个区域可以同时展开或分别收起。
        </p>
      </section>
    </div>

    {/*
      右栏：选中那一个的详情（设计稿 `.ov-side`）。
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
            state={stateOf(selected, ranAgents, workflow, activeAgentIds)}
            promptVersion={promptVersions?.[selected.agent_id] ?? null}
            aiStyleSlotBound={aiStyleSlotBound}
            showPermissions={showPermissions}
            onTogglePermissions={() => setShowPermissions(value => !value)}
            onOpenPrompts={onOpenPrompts}
            onOpenSettings={onOpenSettings}
            onLimitsSaved={onRetry}
          />}
    </aside>

    {/* 底部状态条（设计稿 `.ov-status`）：总数与阻断数常驻。 */}
    <footer className="ov-status">
      {/*
        总数用 `agents.length` 而不是过滤后的数量：搜索时状态条报的是
        「这个项目有多少 Agent」，不是「搜到几个」。后者已经体现在树里了，
        两个数字都叫「共 N 个」会让人以为 Agent 变少了。
      */}
      <span>共 {implementedAgents.length} 个 Agent · {groups.length} 组</span>
      {/* 分母为什么比规格的 31 少，要在这一行就答得上来。 */}
      {plannedAgents.length > 0 && <span>另有 {plannedAgents.length} 个规划中（未实现）</span>}
      <span className="sp" />
      {blockedTotal > 0
        ? <span className="ac-summary-warn">
            <i className="dot err" aria-hidden="true" />
            {blockedTotal} 个解析不出模型，相关功能会被阻断
          </span>
        : <span>{optionalUnbound > 0 ? '必需模型已配置' : '全部已解析出模型'}</span>}
      {optionalUnbound > 0 && <span>{optionalUnbound} 个可选能力未配置，可降级运行</span>}
    </footer>
    </div>
  </MkScope>;
}

/**
 * 右栏详情（设计稿 `#acDetail` 的 `.dhead` + 多个 `.dgrp` + `.dfoot`）。
 *
 * ## 稿有九个分组，这里只做有数据源的那些
 *
 * 稿的「当前任务」「职责」「输入」「运行日志」四个分组，数据来自它自己
 * 那份演示数组的 `task` / `duty` / `inputs` 字段。**库里没有这三列**
 * （`agents` 表见 001_initial_schema.sql：只有 id / 名字 / 组 / 槽位 /
 * 输入输出要求 / prompt_version / 上限与重试那些）。所以：
 *
 * - 「职责」「输入」「运行日志」不做——编一段职责描述出来，用户会拿它
 *   当规格读，而它是我写的。
 * - 「当前任务」只在这个 Agent 真在跑（或本次任务里跑过）时出现，内容是
 *   调用记录里确实有的：状态与耗时。
 *
 * 其余五个分组（当前模型 / 能力槽位 / Prompt / 权限 / 底部动作）数据齐全，
 * 按稿的结构做。
 */
function AgentDetail({
  agent, state, promptVersion, aiStyleSlotBound,
  showPermissions, onTogglePermissions, onOpenPrompts, onOpenSettings, onLimitsSaved,
}: {
  agent: AgentModelStatus;
  state: AgentState;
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
      <div className="dico" aria-hidden="true"><Icon name={GROUP_ICONS[agent.agent_group] ?? 'users'} /></div>
      <div className="who">
        <h2>{agent.agent_name}</h2>
        <p>{agent.agent_id}</p>
        <div className="st">
          <i className={`dot ${state}`} aria-hidden="true" />
          <span className={`st-txt ${state}`}>本次任务：{STATE_LABEL[state]}</span>
        </div>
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

    {/* 当前模型（只读）。这一页最常被问的就是它。 */}
    <div className="dgrp">
      <div className="dgrp-h">当前模型（只读）</div>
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
                    {optional ? '降级运行，不影响其余功能' : '该 Agent 的相关功能被阻断'}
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
          <Icon name="settings" small />模型由模型配置统一管理
        </p>
        {onOpenSettings !== undefined && <button
          type="button"
          className="btn small"
          style={{ width: '100%', marginTop: 9 }}
          onClick={onOpenSettings}
        >查看模型路由 <Icon name="arrow" small /></button>}
      </div>
    </div>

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
          <strong>{optional ? '可留空（降级运行）' : '必需'}</strong>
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


