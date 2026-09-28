/**
 * 左栏设定分类的列表（规格 18.1 小说浏览器、10.1 三层分层）。
 *
 * ## 三层必须看得见
 *
 * 每条资产带 canon / plan / candidate 三层之一（规格 10.1）。这个区别不能
 * 只放在 title 里：`candidate` 是「Agent 提的，等你确认」，
 * 它和已确认的正式设定混在一起显示，用户就会把提案当成既有事实去写后续
 * 章节——等到发现时已经写了几章（最高原则 17：候选设定不得自动进入上下文）。
 *
 * 所以分层用文字标签常驻显示，并且待确认的排在最前：它们是待办。
 *
 * ## 空态分四种
 *
 * 未选项目 / 正在读 / 读失败 / 确实没有。与卷章树同一个原则——
 * 把读取失败显示成「还没有数据」是在陈述一个错误的事实。
 */

import { useEffect, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import {
  fetchAssets, fetchForeshadowReminders, fetchNarrativeLineStatus, updateAssetPayload,
} from '@/services/inspectorClient';
import type { AssetStatus, AssetView, ForeshadowReminder, NarrativeLineStallAlert } from '@/types/inspector';

/** 分层的中文标签。用户看到的是这个，不是英文枚举值。 */
const STATUS_LABEL: Record<AssetStatus, string> = {
  canon: '正式',
  plan: '计划',
  candidate: '待确认',
};

/** 待确认排最前：它们是待办事项，不是资料。 */
const STATUS_ORDER: Record<AssetStatus, number> = {
  candidate: 0,
  plan: 1,
  canon: 2,
};

/* ============================================================================
 * 人物分类（K-1）
 *
 * ## 复用 payload 里已有的 role_type，不另造字段
 *
 * `CharacterPayload.role_type` 早就存在（`schemas/bible.py`），默认
 * `supporting`，五个取值也已经是品类中立的。此前前端**一次都没读过它**——
 * 存了但既不显示也不能设。所以 K-1 是把它接出来，不是加新字段：
 * 再造一个「角色定位」会让同一件事在库里有两个来源，而两者必然漂移。
 *
 * ## 为什么不叫「女主 / 女二 / 女三」
 *
 * 那是男频修仙的行文习惯，而且「女二」其实是**角色内序号**，不是一种角色——
 * 它回答「这是第几个重要女角」，与「这个角色在叙事里承担什么」是两个维度。
 * 混成一个枚举的后果：换成女频或群像题材时整套值都不适用，而且没法表达
 * 「两个并列的女主」。
 *
 * 序号那一维用 `tags` 承载（资产本来就有 tags），不占枚举。
 * ========================================================================= */

/** 五个取值与 `CharacterRole` 逐项对应。 */
const ROLE_LABEL: Record<string, string> = {
  protagonist: '主角',
  deuteragonist: '主要配角',
  supporting: '配角',
  antagonist: '反派',
  minor: '龙套',
};

/**
 * 「待确认」这一档的 key。
 * 与 `ROLE_LABEL` 共用一个筛选位，所以取一个不可能撞上 role_type 的名字。
 */
const PENDING_TIER = '@candidate';

/** 分组顺序：戏份重的在前。这也是用户扫列表时的心理顺序。 */
const ROLE_ORDER: string[] = [
  'protagonist', 'deuteragonist', 'antagonist', 'supporting', 'minor',
];

/**
 * 伏笔生命周期分组顺序（规格 7.1）。逾期单独一组，排最前——它是待办。
 *
 * 其余按 `ForeshadowState`：已规划 → 已埋设 → 已强化 → 已回收 → 已放弃。
 * 逾期判定不在这里重算：后端 `foreshadow-reminders` 已经按当前进度章号算过，
 * 前端再算一遍就会出现两个口径。
 */
const FORESHADOW_ORDER: string[] = [
  '@overdue', 'planned', 'planted', 'reinforced', 'paid_off', 'abandoned',
];
const FORESHADOW_LABEL: Record<string, string> = {
  '@overdue': '已过期',
  planned: '已规划',
  planted: '已埋设',
  reinforced: '已强化',
  paid_off: '已回收',
  abandoned: '已放弃',
};

/** 叙事线状态分组。停滞单独一组排最前，判定走既有停滞接口，不复制阈值。 */
const NARRATIVE_ORDER: string[] = [
  '@stalled', 'active', 'not_started', 'paused', 'resolved', 'abandoned',
];
const NARRATIVE_LABEL: Record<string, string> = {
  '@stalled': '停滞',
  not_started: '未开始',
  active: '推进中',
  paused: '暂停',
  resolved: '已收束',
  abandoned: '已废弃',
};

function payloadString(item: AssetView, key: string): string | null {
  const value = item.payload[key];
  return typeof value === 'string' && value !== '' ? value : null;
}

function payloadNumber(item: AssetView, key: string): number | null {
  const value = item.payload[key];
  return typeof value === 'number' && Number.isInteger(value) ? value : null;
}

function foreshadowStateOf(item: AssetView, overdueIds: Set<string>): string {
  if (overdueIds.has(item.asset_id)) return '@overdue';
  const state = payloadString(item, 'state');
  return state !== null && state in FORESHADOW_LABEL ? state : 'planned';
}

function narrativeStateOf(item: AssetView, stalledIds: Set<string>): string {
  if (stalledIds.has(item.asset_id)) return '@stalled';
  const state = payloadString(item, 'state');
  return state !== null && state in NARRATIVE_LABEL ? state : 'not_started';
}

/** 读一条资产的角色定位。缺失或不认识的值都按 supporting 算——与后端默认一致。 */
function roleOf(item: AssetView): string {
  const raw = item.payload?.['role_type'];
  return typeof raw === 'string' && raw in ROLE_LABEL ? raw : 'supporting';
}

interface AssetListProps {
  projectId: string;
  /** 资产类型，对应后端 AssetType 枚举值。 */
  assetType: string;
  /** 这个分类的中文名，用于空态与错误文案。 */
  label: string;
  /**
   * 空态的第二句：告诉用户「边写边攒」这条路。
   *
   * 改版前八个分类的空态是同一句式填八次（「本项目还没有角色。」），
   * 而且只给「新建」表单——但写小说的人不会先填三十张角色卡再开始写。
   */
  emptyHint?: string;
  /**
   * 受控选中项（设定页三栏形态）。
   *
   * 传了 `onSelect` 就切成「选中 → 详情在右栏」，不再原地展开：
   * 三栏布局下原地展开会把列表推得很长，而右栏那块地方是空的。
   * 不传时保持原有的原地展开行为——坞与左栏还在用那个形态。
   */
  selectedId?: string | null;
  onSelect?: (asset: AssetView) => void;
  /**
   * 搜索词，按名字与摘要过滤（设定页中栏的搜索框）。
   *
   * 在**已载入的这一类**里过滤，不发新请求：后端没有搜索端点
   * （`bible_router` 只有按类型列全部），而一类通常几十条，客户端过滤够用
   * 且即时响应。跨八类检索要等后端有端点。
   */
  query?: string;
  /**
   * 外部触发重取。值变化就重新拉这一类。
   *
   * 录入表单保存成功后由上层加一。不能靠 `assetType` 变化来带出刷新——
   * 新建的那条就在当前分类里，分类根本没变，列表会一直显示旧数据，
   * 而用户刚看到「保存成功」。
   */
  reloadToken?: number;
}

export function AssetList({
  projectId, assetType, label, emptyHint, selectedId, onSelect, query = '',
  reloadToken = 0,
}: AssetListProps) {
  const [items, setItems] = useState<AssetView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  /*
   * 重取计数器。改完角色定位要刷新列表——分组是按 role_type 算的，
   * 不刷新的话用户改了定位但那一条还留在原来的组里。
   *
   * 用计数器而不是布尔量：连着改两个角色要能各触发一次重取，
   * 布尔量第二次的值没变，effect 不会再跑。
   */
  const [refreshAt, setRefreshAt] = useState(0);
  const [overdueById, setOverdueById] = useState<Record<string, ForeshadowReminder>>({});
  const [stallById, setStallById] = useState<Record<string, NarrativeLineStallAlert>>({});
  /**
   * 筛选胶囊选中的那一档。`null` = 全部。
   *
   * 设计稿 `#scrBible` 的 `.bb-filters` 是「全部 42 / 主角 3 / 重要 11 /
   * 配角 28 / 本章出场 4 / 有待确认变更 1」。这里**只做有真数据的那几档**：
   *
   * - 角色定位（`payload.role_type`）：有，五档，用项目自己的词表
   *   （主角/主要配角/反派/配角/龙套），不硬凑成设计稿的三档。
   * - 待确认（`status === 'candidate'`）：有。
   * - 「本章出场」：**没有**。`AssetView` 里没有按章出场的数据，
   *   设计稿那个 4 是静态演示值。做一个永远算不出来的筛选比没有更糟。
   */
  const [tier, setTier] = useState<string | null>(null);
  /* 换分类时清掉筛选：在「角色」筛了主角，切到「地点」那一档没有任何意义。 */
  useEffect(() => { setTier(null); }, [assetType]);

  useEffect(() => {
    if (!projectId) {
      setItems([]);
      setError(null);
      setOverdueById({});
      setStallById({});
      return;
    }
    let cancelled = false;
    setLoading(true);
    fetchAssets(projectId, assetType)
      .then(loaded => {
        if (cancelled) return;
        setItems(loaded);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        // 不清空已有列表：上次成功取到的内容仍然比空列表有用。
        setError(caught instanceof Error ? caught.message : `读取${label}失败。`);
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    if (assetType === 'foreshadow') {
      fetchForeshadowReminders(projectId)
        .then(extra => {
          if (cancelled) return;
          const map: Record<string, ForeshadowReminder> = {};
          for (const item of extra.items) if (item.is_overdue) map[item.asset_id] = item;
          setOverdueById(map);
          setStallById({});
        })
        .catch(() => {
          // 逾期判定失败时按生命周期分组仍可用，不能把整份列表变成错误页。
          if (!cancelled) setOverdueById({});
        });
    } else if (assetType === 'narrative_line') {
      fetchNarrativeLineStatus(projectId)
        .then(extra => {
          if (cancelled) return;
          const map: Record<string, NarrativeLineStallAlert> = {};
          for (const alert of extra.health.alerts) map[alert.line_asset_id] = alert;
          setStallById(map);
          setOverdueById({});
        })
        .catch(() => {
          if (!cancelled) setStallById({});
        });
    } else {
      setOverdueById({});
      setStallById({});
    }
    return () => { cancelled = true; };
  }, [projectId, assetType, label, refreshAt, reloadToken]);

  if (!projectId) {
    return <StateBlock
      type="empty"
      title="还没有选择项目"
      description="请先在顶栏选择项目。"
      nextStep={`选定项目后，这里显示它的${label}。`}
    />;
  }
  if (loading && items.length === 0) {
    // 骨架屏而不是转圈：它占住最终高度，不产生布局跳动。
    /* rows 骨架：设定列表每条是「首字方块 + 名字 + 摘要」，见稿 3573。 */
    return <StateBlock type="loading" title={`正在读取${label}……`} skeleton="rows" />;
  }
  if (error !== null && items.length === 0) {
    return <StateBlock
      type="error"
      title={`读取${label}失败`}
      /* 明确「数据有没有丢」：设定在本地 SQLite 里，读取失败不等于数据没了。 */
      description={`${error} ${label}数据没有丢——它在本地数据库里，这次只是没读出来。`}
      nextStep="重试通常就能恢复。若一直失败，看一眼后端是否还在运行。"
      action={<button type="button" className="btn primary small" onClick={() => setRefreshAt(count => count + 1)}>重试</button>}
    />;
  }
  if (items.length === 0) {
    return <StateBlock
      type="empty"
      title={`还没有${label}`}
      description={emptyHint}
      /*
       * 两个入口都在受控模式（设定页三栏）的工具条上，非受控模式（窄栏）没有。
       * 在窄栏里指路「上面那一排」，用户会去找一个不存在的按钮。
       */
      nextStep={onSelect !== undefined
        ? `上面那一排有两个入口：「新建${label}」自己填，「从正文提取」让 AI 读一章已确认的正文抽出来。两条路都不会自动改设定——AI 只输出提案，写入 Canon 前一定要你确认。`
        : `到设定页可以新建${label}，也可以从已确认的正文里提取。AI 只输出提案，写入 Canon 前一定要你确认。`}
    />;
  }

  /*
   * 搜索过滤。名字与摘要都搜——用户记得「那个用断剑的」而不一定记得名字。
   * 大小写不敏感，中文无影响但英文名与 id 有。
   */
  const needle = query.trim().toLowerCase();
  const matched = needle === ''
    ? items
    : items.filter(item =>
        item.name.toLowerCase().includes(needle)
        || (item.summary ?? '').toLowerCase().includes(needle));

  const sorted = [...matched].sort((a, b) => {
    const byStatus = STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
    return byStatus !== 0 ? byStatus : a.name.localeCompare(b.name, 'zh-Hans-CN');
  });
  const pending = sorted.filter(item => item.status === 'candidate').length;
  const overdueIds = new Set(Object.keys(overdueById));
  const stalledIds = new Set(Object.keys(stallById));
  const isForeshadow = assetType === 'foreshadow';
  const isNarrative = assetType === 'narrative_line';

  /*
   * 胶囊上的数字从 `sorted` 数（也就是搜索之后），不是从 `items` 数。
   * 否则「搜『剑』→ 主角 3」，点下去只出来 1 条，那个 3 就是在骗人。
   */
  const tiers: Array<{ key: string; label: string; count: number }> = [
    ...(assetType === 'character'
      ? ROLE_ORDER
          .map(role => ({
            key: role,
            label: ROLE_LABEL[role] ?? role,
            count: sorted.filter(item => roleOf(item) === role).length,
          }))
          .filter(entry => entry.count > 0)
      : []),
    ...(isForeshadow
      ? FORESHADOW_ORDER
          .map(state => ({
            key: state,
            label: FORESHADOW_LABEL[state] ?? state,
            count: sorted.filter(item => foreshadowStateOf(item, overdueIds) === state).length,
          }))
          .filter(entry => entry.count > 0)
      : []),
    ...(isNarrative
      ? NARRATIVE_ORDER
          .map(state => ({
            key: state,
            label: NARRATIVE_LABEL[state] ?? state,
            count: sorted.filter(item => narrativeStateOf(item, stalledIds) === state).length,
          }))
          .filter(entry => entry.count > 0)
      : []),
    ...(pending > 0 && !isForeshadow && !isNarrative
      ? [{ key: PENDING_TIER, label: '待确认', count: pending }]
      : []),
  ];
  /*
   * 只剩一档时整排不显示：唯一的胶囊等于「全部」，点了也筛不掉任何东西。
   * 八类里有七类没有 role_type，那些分类下这一排本来就只会剩「待确认」。
   */
  const showFilters = tiers.length > 1;
  const activeTier = showFilters && tier !== null && tiers.some(entry => entry.key === tier)
    ? tier
    : null;
  const shown = activeTier === null
    ? sorted
    : activeTier === PENDING_TIER
      ? sorted.filter(item => item.status === 'candidate')
      : isForeshadow
        ? sorted.filter(item => foreshadowStateOf(item, overdueIds) === activeTier)
        : isNarrative
          ? sorted.filter(item => narrativeStateOf(item, stalledIds) === activeTier)
          : sorted.filter(item => roleOf(item) === activeTier);

  /*
   * 搜索把结果过滤空了 ≠ 这一类是空的。分开说，否则用户以为设定丢了。
   * 这一条不能与上面 `items.length === 0` 合并：那一支说的是「确实没有」。
   */
  if (sorted.length === 0) {
    return <StateBlock
      size="mini"
      type="empty"
      title={`没有匹配「${query.trim()}」的${label}`}
      description={`这一类共有 ${items.length} 条，但没有名字或摘要含这个词的。`}
      nextStep="换个词，或者清空搜索框看全部。"
    />;
  }

  /*
   * 分组：人物按角色定位，伏笔按生命周期，叙事线按推进状态。
   * 已经筛到某一档时不再分组，组标题会与胶囊说同一件事。
   */
  const isCharacter = assetType === 'character';
  const groups = isCharacter && activeTier === null
    ? ROLE_ORDER
        .map(role => ({
          key: role,
          label: ROLE_LABEL[role] ?? role,
          items: shown.filter(item => roleOf(item) === role),
        }))
        .filter(group => group.items.length > 0)
    : isForeshadow && activeTier === null
      ? FORESHADOW_ORDER
          .map(state => ({
            key: state,
            label: FORESHADOW_LABEL[state] ?? state,
            items: shown.filter(item => foreshadowStateOf(item, overdueIds) === state),
          }))
          .filter(group => group.items.length > 0)
      : isNarrative && activeTier === null
        ? NARRATIVE_ORDER
            .map(state => ({
              key: state,
              label: NARRATIVE_LABEL[state] ?? state,
              items: shown.filter(item => narrativeStateOf(item, stalledIds) === state),
            }))
            .filter(group => group.items.length > 0)
        : [{ key: '', label: '', items: shown }];

  const controlledMode = onSelect !== undefined;

  /*
   * 受控模式（设定页三栏）走设计稿的行样式：`.bb-items` / `.bb-item` 三列栅格
   * （头像 · 名字与元信息 · 右侧状态点）。非受控模式（坞与左栏）保持原样——
   * 那两处是窄栏，三列栅格放不下。
   */
  if (controlledMode) {
    return <div className="mk">
      {error !== null && <p className="error-note" role="alert">{error}</p>}

      {/*
        设计稿 `.bb-filters` 那一排。数字都是当场算的，没有写死的档。
        用 `aria-pressed` 而不是 `aria-current`：这是开关，不是「你在这一页」。
      */}
      {showFilters && <div className="bb-filters">
        <button
          aria-pressed={activeTier === null}
          className={`chipf${activeTier === null ? ' on' : ''}`}
          onClick={() => setTier(null)}
          type="button"
        >全部 {sorted.length}</button>
        {tiers.map(entry => <button
          aria-pressed={activeTier === entry.key}
          className={`chipf${activeTier === entry.key ? ' on' : ''}`}
          key={entry.key}
          onClick={() => setTier(activeTier === entry.key ? null : entry.key)}
          type="button"
        >{entry.label} {entry.count}</button>)}
      </div>}

      <div className="bb-listhead">
        <span>{label}</span>
        <span className="n">
          {needle === '' ? `${items.length} 条` : `${sorted.length} / ${items.length} 条`}
          {pending > 0 && ` · ${pending} 条待确认`}
        </span>
      </div>

      {groups.map(group => <div key={group.key || 'all'}>
        {group.key !== '' && <div className="bb-listhead">
          <span>{group.label}</span>
          <span className="n">{group.items.length}</span>
        </div>}
        <div className="bb-items">
          {group.items.map(item => {
            const picked = selectedId === item.asset_id;
            const overdue = overdueById[item.asset_id];
            const stall = stallById[item.asset_id];
            const planted = payloadNumber(item, 'planted_in_chapter');
            const expected = payloadNumber(item, 'expected_payoff_chapter');
            const paid = payloadNumber(item, 'paid_off_in_chapter');
            const lastActive = payloadNumber(item, 'last_active_chapter');
            const stage = payloadString(item, 'current_stage');
            return <button
              key={item.asset_id}
              type="button"
              className={`bb-item${picked ? ' on' : ''}`}
              aria-current={picked ? 'true' : undefined}
              onClick={() => onSelect(item)}
            >
              {/* 无图片管线，用名字首字承载视觉。CJK 首字比英文缩写更好认。 */}
              <span className={`bb-av${item.status === 'candidate' ? '' : ' purple'}`}>
                {item.name.slice(0, 1)}
              </span>
              <span>
                <span className="bb-top">
                  <span className="bb-nm">{item.name}</span>
                  {/* 待确认必须常驻可见，不能只放 title（最高原则 17）。 */}
                  {item.status === 'candidate'
                    && <span className="tag amber asset-status-candidate">待确认</span>}
                  {item.status === 'plan' && <span className="tag">计划</span>}
                  {/* 逾期与停滞是待办，必须常驻可见而不是只在右栏详情里。 */}
                  {overdue !== undefined && <span className="tag amber">
                    已过期 {Math.abs(overdue.chapters_until_due ?? 0)} 章
                  </span>}
                  {stall !== undefined && <span className="tag amber">
                    停滞 {stall.inactive_chapters} 章
                  </span>}
                </span>
                <span className="bb-meta">
                  {item.summary !== null && item.summary !== ''
                    && <span>{item.summary.slice(0, 24)}</span>}
                  {isForeshadow && planted !== null && <>
                    <span className="sep">·</span>
                    <span>埋于第 {planted} 章</span>
                  </>}
                  {isForeshadow && paid !== null ? <>
                    <span className="sep">·</span>
                    <span>已于第 {paid} 章回收</span>
                  </> : isForeshadow && expected !== null ? <>
                    <span className="sep">·</span>
                    <span>预计第 {expected} 章回收</span>
                  </> : null}
                  {isNarrative && stage !== null && <>
                    <span className="sep">·</span>
                    <span>{stage}</span>
                  </>}
                  {isNarrative && lastActive !== null && <>
                    <span className="sep">·</span>
                    <span>最近推进第 {lastActive} 章</span>
                  </>}
                  {item.canon_since_chapter !== null && <>
                    <span className="sep">·</span>
                    <span>自第 {item.canon_since_chapter} 章</span>
                  </>}
                  {/* 不进上下文的设定不会影响后续生成，这件事要看得见。 */}
                  {!item.affects_generation && <>
                    <span className="sep">·</span>
                    <span>不进上下文</span>
                  </>}
                </span>
              </span>
              <span className="bb-right">
                {item.affects_generation
                  && <i className="dot run" title="会进入生成上下文" />}
              </span>
            </button>;
          })}
        </div>
      </div>)}
    </div>;
  }

  return <div className="asset-list">
    {/* 读取失败但仍有旧数据时，提示要留着——否则用户以为看的是最新的。 */}
    {error !== null && <p className="tree-error" role="alert">{error}</p>}

    <p className="asset-count">
      共 {items.length} 条
      {pending > 0 && <span className="tag tag-accent">{pending} 条待确认</span>}
    </p>

    {groups.map(group => <div key={group.key || 'all'} className="asset-group">
      {group.key !== '' && <p className="asset-group-head">
        {group.label}
        <span className="asset-group-count">{group.items.length}</span>
      </p>}
      <ul className="asset-items">
      {group.items.map(item => {
        const open = expandedId === item.asset_id;
        return <li key={item.asset_id}>
          <button
            type="button"
            className={`asset-item status-${item.status}`}
            aria-expanded={open}
            onClick={() => setExpandedId(open ? null : item.asset_id)}
          >
            <span className="asset-name">{item.name}</span>
            <span className={`asset-status asset-status-${item.status}`}>
              {STATUS_LABEL[item.status]}
            </span>
          </button>

          {open && <div className="asset-detail">
            {item.summary
              ? <p className="asset-summary">{item.summary}</p>
              : <p className="hint">这条设定还没有写摘要。</p>}

            {/* 逾期与停滞的原文说明由后端给出，前端不另编一句。 */}
            {overdueById[item.asset_id] !== undefined && <p className="op-error" role="alert">
              已过预期回收章节。{overdueById[item.asset_id]!.payoff_description === null
                ? '这条伏笔还没写怎么回收，容易变成填不上的坑。'
                : `计划回收：${overdueById[item.asset_id]!.payoff_description}`}
            </p>}
            {stallById[item.asset_id] !== undefined && <p className="op-error" role="alert">
              {stallById[item.asset_id]!.message}
            </p>}

            {item.canon_since_chapter !== null
              && <p className="hint">自第 {item.canon_since_chapter} 章起生效</p>}

            {item.tags.length > 0 && <p className="asset-tags">
              {item.tags.map(tag => <span className="tag" key={tag}>{tag}</span>)}
            </p>}

            {/* 是否进上下文是用户最需要知道的一件事（规格 10.1 第 4 列）：
                它决定这条设定会不会影响后续生成。 */}
            <p className="hint">
              {item.affects_generation
                ? '会进入生成上下文。'
                : '不会进入生成上下文。'}
            </p>

            {item.proposed_by_agent !== null && <p className="hint">
              由 {item.proposed_by_agent} 提出，需要你确认后才会成为正式设定。
            </p>}

            {isCharacter && <RolePicker
              asset={item}
              onSaved={() => setRefreshAt(count => count + 1)}
            />}
          </div>}
        </li>;
      })}
      </ul>
    </div>)}
  </div>;
}

/**
 * 改一个角色的定位。
 *
 * ## 为什么要填原因
 *
 * 改 Canon 资产时后端强制要求 `reason`（`bible_router.update_asset`）：
 * 没有原因的 Canon 变更在几十章之后无法回溯，等于没留痕。这里替用户生成一句
 * 具体的（「角色定位由 X 改为 Y」），而不是塞一个空串或者「用户修改」——
 * 后者在变更历史里等于没写。
 *
 * ## 为什么整份 payload 回传
 *
 * 端点按整份替换处理 payload。只传 `{role_type}` 会把 identity、motivation
 * 那些字段全部清掉——而那不会报错，用户要到下次打开才发现设定没了。
 */
function RolePicker({ asset, onSaved }: { asset: AssetView; onSaved: () => void }) {
  const current = roleOf(asset);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);

  async function pick(next: string) {
    if (next === current || saving) return;
    setSaving(true);
    setFailed(null);
    try {
      await updateAssetPayload(asset.asset_type, asset.asset_id, {
        // 整份 payload 加上改动的那一个键，见函数说明。
        payload: { ...asset.payload, role_type: next },
        reason: `角色定位由「${ROLE_LABEL[current]}」改为「${ROLE_LABEL[next]}」。`,
      });
      onSaved();
    } catch (caught) {
      setFailed(caught instanceof Error ? caught.message : '保存角色定位失败。');
    } finally {
      setSaving(false);
    }
  }

  return <div className="role-picker">
    <span className="role-picker-label">角色定位</span>
    <div className="role-picker-options" role="group" aria-label="角色定位">
      {ROLE_ORDER.map(role => <button
        key={role}
        type="button"
        /* 尺寸由 `.role-picker-options button` 给（照稿的分段筛选片），
           不再挂 `.btn-sm`——那是按钮体系的遗留类，见 controls.css 文件头。 */
        className={role === current ? 'is-active' : ''}
        aria-pressed={role === current}
        disabled={saving}
        onClick={() => void pick(role)}
      >{ROLE_LABEL[role]}</button>)}
    </div>
    {failed !== null && <p className="error-note" role="alert">{failed}</p>}
  </div>;
}
