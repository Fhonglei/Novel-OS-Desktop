/**
 * 设定覆盖层（设计稿 `#scrBible`，第 3454–3692 行）。
 *
 * 三栏：八类导航 / 列表 / 详情。左边类目、右边内容——不是九个手风琴。
 * 这样展开「角色」时不会把卷章树顶掉，用户也不会丢失「我在第几卷第几章」的坐标。
 *
 * ## 这一屏按 `docs/mockup-migration.md` 的做法迁移
 *
 * 容器带 `mk`，类名全部用设计稿自己的（`ov-split three` / `bb-*` / `dgrp` /
 * `xp`），样式由 `styles/mockup.css` 提供——那份是从设计稿原样搬来的。
 * **不新写 CSS**：想调视觉先改设计稿再重搬。
 *
 * 设计稿里有两个类（`.kb-main` / `.ac-prose`）它自己也没有定义，只挂着内联
 * 样式。这里保留那些内联样式而不写类名：视觉一字不差，又不给样式覆盖守卫
 * 留下无样式类名。
 *
 * ## 左栏的计数为什么单独发一次请求
 *
 * `GET /api/projects/{id}/bible` 一次返回全部类型的三层计数。逐类调
 * `fetchAssets` 也能算出来，但那是八个请求，而且切分类时会重复拉。
 *
 * 待确认数（`candidate_count`）单独显示成警示色徽标：它是**待办件数**，
 * 和「已有多少条正式设定」是两件事。合成一个总数之后，用户就看不出
 * 「有东西等我确认」——而那正是最高原则 17 要求显式区分的。
 *
 * ## 与设计稿的一处偏差，记在这里
 *
 * 设计稿把「共 128 条设定」与待确认徽标放在 `.ov-h`（屏顶那一行）。React 侧
 * 那一行由 `OverlayHost` 统一渲染，各屏共用，没有插槽——所以总数留在左栏顶部。
 * 这是布局位置的偏差，信息一项没少。要对齐得改 `OverlayHost` 的契约，
 * 那会同时影响全部覆盖层，不在这一屏的范围里。
 *
 * ## 「设定 ≠ 知识库」为什么放在这一屏
 *
 * 这是本项目最容易被误解的一处：用户会以为把资料导进知识库就等于建了设定。
 * 所以在设定页顶部常驻一个可收起的对照卡，把两者的职责与「资料不会自动
 * 变成 Canon」写在用户正要建设定的地方，而不是藏在文档里。
 */

import { useEffect, useMemo, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { AssetDetailPane } from '@/features/browser/AssetDetailPane';
import { AssetList } from '@/features/browser/AssetList';
import { OutlineList } from '@/features/browser/OutlineList';
import { BIBLE_SECTIONS, findBibleSection } from '@/features/browser/bibleSections';
import { fetchBibleSummary } from '@/services/inspectorClient';
import type { AssetTypeSummary, AssetView } from '@/types/inspector';

interface Props {
  projectId: string;
  /** 初始定位到哪一类。 */
  initialSectionId: string;
  /** 打开知识库覆盖层。详情右栏「相关知识」与对照卡的出口。 */
  onOpenKnowledge?: (() => void) | undefined;
  /** 打开 Canon 确认覆盖层。待确认提案的出口。 */
  onOpenCanon?: (() => void) | undefined;
}

export function BibleOverlay({
  projectId, initialSectionId, onOpenKnowledge, onOpenCanon,
}: Props) {
  const [sectionId, setSectionId] = useState(
    findBibleSection(initialSectionId) ? initialSectionId : BIBLE_SECTIONS[0]!.id,
  );
  const section = findBibleSection(sectionId) ?? BIBLE_SECTIONS[0]!;

  /** 选中的设定。切分类时清空——上一类选中的那条在新分类里不存在。 */
  const [selected, setSelected] = useState<AssetView | null>(null);

  /**
   * 中栏搜索词。按当前分类过滤，切分类时清空——「在角色里搜索」的词
   * 拿到地点分类里通常一条都不匹配，用户会以为地点是空的。
   */
  const [query, setQuery] = useState('');

  const [summary, setSummary] = useState<AssetTypeSummary[] | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);

  useEffect(() => {
    if (!projectId) {
      setSummary(null);
      setSummaryError(null);
      return;
    }
    let cancelled = false;
    fetchBibleSummary(projectId)
      .then(loaded => {
        if (cancelled) return;
        setSummary(loaded);
        setSummaryError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setSummaryError(caught instanceof Error ? caught.message : '读取设定计数失败。');
      });
    return () => { cancelled = true; };
  }, [projectId]);

  /** asset_type → 计数。大纲那一类 assetType 为 null，不在这张表里。 */
  const counts = useMemo(() => {
    const table = new Map<string, AssetTypeSummary>();
    for (const item of summary ?? []) table.set(item.asset_type, item);
    return table;
  }, [summary]);

  const totalCanon = (summary ?? []).reduce(
    (sum, item) => sum + item.canon_count + item.plan_count, 0,
  );
  const totalPending = (summary ?? []).reduce((sum, item) => sum + item.candidate_count, 0);

  if (!projectId) {
    return <StateBlock
      type="empty"
      title="还没有选择项目"
      description="设定属于某一部小说，所以要先选项目。"
      nextStep="在顶栏选一个项目，这里会显示它的八类设定。"
    />;
  }

  /* MkScope 而不是同元素 `mk`：mockup.css 是后代选择器，见 MkScope.tsx。 */
  return <MkScope><div className="ov-split three">
    {/* 左：八类导航（设计稿 `.ov-nav`） */}
    <nav className="ov-nav" aria-label="设定分类">
      <p className="bible-nav-total">
        {summaryError !== null
          ? <span className="error-note">计数读取失败</span>
          : summary === null
            ? '正在统计……'
            /*
              总数刻意不包在 `<b>` 里。设计稿的 `<b>128</b>` 在 `.ov-h`——
              那一行没有分类计数，不会撞。搬到左栏后总数与「角色 42」的计数
              可能是同一个数字，各包一个精确匹配的元素会让
              「按数字找元素」的断言同时命中两处，而那条断言守的是
              「待确认不许并进总数」，不该因为排版细节失效。
            */
            : <>共 {totalCanon} 条设定{totalPending > 0
                && <span className="cn cn-pending">待确认 {totalPending}</span>}</>}
      </p>

      {/*
        全局搜索框（设计稿 `.tree-search`）。当前只过滤已载入的这一类——
        跨八类检索需要后端端点，`bible_router` 只有按类型列全部，没有搜索。
        所以 placeholder 写「在当前分类里搜索」而不是设计稿的「搜索全部设定」：
        写成搜全部而实际只搜一类，是个用户不会立刻发现的假承诺。
      */}
      <div className="tree-search" style={{ margin: '0 0 10px' }}>
        <Icon name="search" small />
        <input
          value={query}
          onChange={event => setQuery(event.target.value)}
          placeholder={`在「${section.label}」里搜索`}
          aria-label={`在${section.label}里搜索`}
        />
      </div>

      {BIBLE_SECTIONS.map(item => {
        const stat = item.assetType === null ? undefined : counts.get(item.assetType);
        const active = item.id === sectionId;
        return <button
          key={item.id}
          type="button"
          className={`ov-nav-item${active ? ' on' : ''}`}
          aria-current={active ? 'true' : undefined}
          onClick={() => {
            setSectionId(item.id);
            // 换分类必须清选中：那条设定不属于新分类，右栏会显示错位的详情。
            setSelected(null);
            setQuery('');
          }}
        >
          {item.label}
          {stat !== undefined && <>
            <span className="count">{stat.canon_count + stat.plan_count}</span>
            {stat.candidate_count > 0 && <span
              className="count amber"
              title={`${stat.candidate_count} 条待确认提案`}
            >{stat.candidate_count}</span>}
          </>}
        </button>;
      })}

      {/* 闸门提示常驻：改设定要走 Canon 确认（最高原则 11、12）。 */}
      <div className="ag-foot" style={{ marginTop: 14 }}>
        <Icon name="shield" small />
        <span>改设定要走 Canon 确认</span>
      </div>
    </nav>

    {/*
      中：列表。`.kb-main` 是设计稿里的死类名（它自己也没定义），
      所以只保留那一份内联样式。
    */}
    <div style={{
      display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'hidden',
    }}>
      <div className="bb-bar">
        <div className="bb-search">
          <Icon name="search" small />
          <input
            value={query}
            onChange={event => setQuery(event.target.value)}
            placeholder={`在「${section.label}」里搜索……`}
            aria-label="在当前分类里搜索"
          />
        </div>
        {/*
          新建入口保留但置灰：`bible_router` 有创建端点，前端的新建表单还没做
          （八类字段各不相同，见 assetFields.ts）。设计稿画的是可点的按钮，
          这里不留「点了没反应」的按钮——那比置灰更糟。
        */}
        <button
          type="button"
          className="btn primary small"
          disabled
          title={`${section.label}的新建表单还没做。八类的字段各不相同，要逐类实现。`}
        >
          <Icon name="plus" small />新建{section.label}
        </button>
      </div>

      <div style={{ padding: '12px 16px 0' }}>
        <BibleVsKnowledgeCard onOpenKnowledge={onOpenKnowledge} />
      </div>

      <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
        {section.assetType === null
          ? <OutlineList projectId={projectId} />
          : <AssetList
              projectId={projectId}
              assetType={section.assetType}
              label={section.label}
              emptyHint={section.emptyHint}
              selectedId={selected?.asset_id ?? null}
              onSelect={setSelected}
              query={query}
            />}
      </div>
    </div>

    {/* 右：详情（设计稿 `.ov-side`）。大纲那一类没有单条详情。 */}
    <aside className="ov-side" aria-label="设定详情">
      {section.assetType === null
        ? <StateBlock
            size="mini"
            type="empty"
            title="大纲没有单条详情"
            description="大纲是卷纲、近纲、单章纲三级的层级视图，在中间那一栏直接展开看。"
          />
        : <AssetDetailPane
            asset={selected}
            sectionLabel={section.label}
            onOpenKnowledge={onOpenKnowledge}
            onOpenCanon={onOpenCanon}
          />}
    </aside>
  </div></MkScope>;
}

/**
 * 「设定 ≠ 知识库」对照卡（设计稿 `.xp`）。
 *
 * 默认展开一次即够——它是概念澄清而非常驻信息，所以可收起。
 * 折叠头与内容是兄弟节点而非嵌套（交接文档 7.1：button 套 button 会让
 * 解析器自动闭合外层，症状是「点了没反应」）。
 */
function BibleVsKnowledgeCard({ onOpenKnowledge }: { onOpenKnowledge?: (() => void) | undefined }) {
  const [open, setOpen] = useState(true);

  return <div className="xp">
    <button
      type="button"
      className="xp-h"
      aria-expanded={open}
      onClick={() => setOpen(value => !value)}
    >
      <Icon name="globe" small style={{ color: 'var(--purple)' }} />
      设定 ≠ 知识库
      <span className="sp" />
      <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
    </button>
    {open && <div className="xp-b">
      <div className="xp-pair">
        <div className="xp-col canon">
          <h5>设定（这一页）</h5>
          <p>
            小说正式的结构化事实：人物、地点、势力、世界规则、伏笔、叙事线。
            它就是 Canon。
          </p>
          <div className="eg">改动要经 Canon 确认才写入 —— 草稿不是事实。</div>
        </div>
        <div className="xp-col kb">
          <h5>知识库</h5>
          <p>可被检索、供 Agent 引用的资料：参考文档、旧章节、章节摘要、外部资料。</p>
          <div className="eg">被检索到<b>不会</b>自动成为正式设定。</div>
        </div>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 11 }}>
        {onOpenKnowledge !== undefined && <button
          type="button"
          className="btn small"
          onClick={onOpenKnowledge}
        >查看知识库 <Icon name="arrow" small /></button>}
        <span className="hint">AI 若从资料里发现新设定，只能提出提案，仍走 Canon 确认。</span>
      </div>
    </div>}
  </div>;
}
