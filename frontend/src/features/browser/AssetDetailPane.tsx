import { displayTime } from '@/utils/displayTime';
/**
 * 设定详情（设定页右栏，mockup `#scrBible` 的 `.ov-side`）。
 *
 * ## 四组内容，各有各的来源
 *
 * | 组 | 来源 | 说明 |
 * |---|---|---|
 * | 当前状态 / 设定 | 选中资产的 `payload` | 字段映射见 `assetFields.ts` |
 * | 关系 | `character_relation` 类型的资产 | **不在角色 payload 里**（见下） |
 * | 相关知识 | `POST /api/knowledge/{project_id}/search` | 语义检索，展开时才发（见下） |
 * | 出处 | `GET /api/bible/{type}/{id}/history` | 变更历史，含章节与原因 |
 *
 * ## 关系为什么要另发一次请求
 *
 * `schemas/bible.py:295` 明写：关系不放在角色 payload 里，它是第 2 类资产。
 * 理由是「一个角色有 N 条关系，塞进 payload 会让『查某条关系的变更历史』
 * 变成不可能——history 是按 asset_id 记的」。所以这里按 `from_asset_id` /
 * `to_asset_id` 过滤关系资产，而不是去 payload 里找一个不存在的字段。
 *
 * ## 稿的「有 1 项待确认变更：修为 炼气三层 → 炼气五层」为什么没有
 *
 * 稿在**正式设定**的字段表下面放一条 `.bb-editnote`（3631），列出针对这条
 * 已确认设定的待改字段；列表上还有配套的筛选钮「有待确认变更 1」（3536）。
 * 这需要「某个 candidate 提案指向某条 canon 资产」这层关系，而后端三条路
 * 都表达不了：
 *
 * 1. `bible_assets` 没有指向被改对象的列（001_initial_schema.sql:221-241
 *    全部列在此，只有 `proposed_by_agent` / `proposed_in_run` 记来源，
 *    没有 `supersedes_asset_id` 之类）。
 * 2. `update_asset()` 是**原地改**且明写「不改 status」
 *    （state_manager.py:797、:815），改 Canon 要 `confirmed_by`——
 *    也就是说「改既有设定」这件事没有中间的提案态。
 * 3. 同名不是提案关系：同类型两条同名资产被判为
 *    `duplicate_primary_name` 缺陷、要求合并（naming_consistency_service.py:30），
 *    按名字关联会把数据错误读成待确认变更。
 *
 * 所以这里只保留下面那条针对 candidate 自身的提示（`.bb-pending`）：
 * 它说的是「你正在看的这条还不是正式设定」，与稿那条不同——稿那条挂在
 * 正式设定上。差别不能用文案糊过去：编一条「有 N 项待确认变更」出来，
 * 用户会去 Canon 确认里找那 N 项，而那里什么都没有。
 *
 * ## 相关知识的相关度是后端给的
 *
 * 稿画的是「魔域设定补充.md 92%」这种语义检索结果，这一组现在真去检索
 * （`knowledge_router.py:117`），百分比取响应里的 `relevance`，不由前端
 * 拿 `distance` 换算——换算要假定后端用的是哪种距离度量，假错了就是一列
 * 看着合理的假数字。检索不可用时后端返回 200 且 `available=false`，
 * 所以「没绑 embedding」和「检索失败」是两条不同的分支，不能合并。
 */

import { useEffect, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { AssetSourceLink } from './AssetSourceLink';
import type { OutlineChapterNavigation } from './outlineChapters';
import { fieldsFor, formatFieldValue, ENUM_LABELS } from '@/features/browser/assetFields';
import { assetTypeLabel } from '@/features/browser/bibleSections';
import { fetchAssetHistory, fetchAssets } from '@/services/inspectorClient';
import { searchKnowledge } from '@/services/knowledgeClient';
import type { AssetHistoryEntry, AssetView } from '@/types/inspector';
import type { KnowledgeSearchResult } from '@/types/knowledge';

/** 三层的中文标签。与 AssetList 保持一致，不另造措辞。 */
const STATUS_LABEL: Record<string, string> = {
  canon: '正式',
  plan: '计划',
  candidate: '待确认',
};

interface Props {
  onAskAssistant?: ((asset: AssetView) => void) | undefined;
  onOpenChapter?: OutlineChapterNavigation | undefined;
  onEditRelation?: ((asset: AssetView) => void) | undefined;
  /** 选中的资产。null 表示还没选——右栏给出「选一条」的空态。 */
  asset: AssetView | null;
  /** 当前分类的中文名，用于空态文案。 */
  sectionLabel: string;
  /** 打开知识库覆盖层。相关知识那一组的出口。 */
  onOpenKnowledge?: (() => void) | undefined;
  /** 打开 Canon 确认覆盖层。待确认资产的出口。 */
  onOpenCanon?: (() => void) | undefined;
  /**
   * 编辑这一条。不传表示这一类还没有录入表单，此时不渲染编辑按钮。
   *
   * 不用置灰按钮：置灰要给「怎样才能不灰」的出路，而「这一类的表单还没实现」
   * 不是用户能处理的事。
   */
  onEdit?: (() => void) | undefined;
}

export function AssetDetailPane({
  asset, sectionLabel, onOpenKnowledge, onOpenCanon, onEdit, onEditRelation, onOpenChapter, onAskAssistant,
}: Props) {
  if (asset === null) {
    return <StateBlock
      size="mini"
      type="empty"
      title="还没有选中设定"
      description={`在中间的${sectionLabel}列表里点一条，这里显示它的完整内容。`}
      nextStep="可查看设定来源、关联章节与历史变更。"
    />;
  }

  const { state, profile } = fieldsFor(asset.asset_type);

  return <div className="bb-detail">
    {onAskAssistant && <button className="btn small" onClick={() => onAskAssistant(asset)}>让助手检查</button>}
    <div className="bb-hero">
      <div className="bb-hero-top">
        {/* 无图片管线，用名字首字承载视觉。CJK 首字比英文缩写更好认。 */}
        <span className="bb-av" aria-hidden="true">{asset.name.slice(0, 1)}</span>
        <div className="bb-hero-text">
          <h3>{asset.name}</h3>
          {/* 类型与 id 都给：出问题时用户要能报出 id。类型走中文名，
              id 保持原样——它就是要被复制粘贴的。 */}
          <p className="bb-hero-meta">{assetTypeLabel(asset.asset_type)} · {asset.asset_id}</p>
          <div className="bb-hero-tags">
            <span className={`tag asset-status-${asset.status}`}>
              {STATUS_LABEL[asset.status] ?? asset.status}
            </span>
            {/* 是否进上下文决定它会不会影响后续生成（规格 10.1 第 4 列）。 */}
            <span className="tag">
              {asset.affects_generation ? '会进入生成上下文' : '不进入生成上下文'}
            </span>
            {asset.tags.map(tag => <span className="tag" key={tag}>{tag}</span>)}
          </div>
        </div>
        {/*
          编辑入口放在 hero 右上：它作用于「这一条」，和下面按字段分组的内容
          不是同一层。放到底部会让长详情里的用户找不到——右栏是可滚动的。
        */}
        {onEdit !== undefined && <button
          type="button"
          className="btn small"
          onClick={onEdit}
        >编辑</button>}
      </div>
    </div>

    {/*
      待确认提案要显式给出「去哪确认」。最高原则 12：Agent 只能提提案，
      写入 Canon 必须经用户确认——所以这里不给「直接接受」按钮，
      那会绕开 Canon 确认这道闸门。
    */}
    {asset.status === 'candidate' && <div className="bb-pending" role="note">
      <p>
        这是{asset.proposed_by_agent !== null ? `由 ${asset.proposed_by_agent} ` : ''}
        提出的待确认变更，还不是正式设定。它不会进入生成上下文，也不会影响后续章节。
      </p>
      {/* 稿 3632 / 3890 的这个钮原句就是 `class="btn small"`。 */}
      {onOpenCanon !== undefined && <button type="button" className="btn small" onClick={onOpenCanon}>
        确认这条设定
      </button>}
    </div>}

    {asset.summary !== null && asset.summary !== '' && <section className="dgrp">
      <h4 className="dgrp-h">摘要</h4>
      <div className="dgrp-b"><p className="bb-prose">{asset.summary}</p></div>
    </section>}

    <FieldGroup
      title="当前状态" fields={state} payload={asset.payload} assetType={asset.asset_type}
    />
    <FieldGroup
      title="设定内容" fields={profile} payload={asset.payload} assetType={asset.asset_type}
    />

    {asset.canon_since_chapter !== null && <p className="hint">
      自第 {asset.canon_since_chapter} 章起生效。
    </p>}

    {/* 关系只对角色有意义：关系资产两端都是角色 asset_id。 */}
    {asset.asset_type === 'character' && <RelationGroup asset={asset} onEdit={onEditRelation} />}

    <KnowledgeGroup asset={asset} onOpenKnowledge={onOpenKnowledge} />

    <HistoryGroup asset={asset} />
    <AssetSourceLink asset={asset} onOpenChapter={onOpenChapter} />
  </div>;
}

/** 一组字段。整组没有任何填过的字段就整组不渲染——空标题是噪音。 */
function FieldGroup(
  { title, fields, payload, assetType }:
  {
    title: string;
    fields: { key: string; label: string }[];
    payload: Record<string, unknown>;
    /** 枚举值要按类型翻译：不同类型可以用同一个枚举值表示不同意思。 */
    assetType: string;
  },
) {
  const rows = fields
    .map(field => ({
      label: field.label,
      value: formatFieldValue(payload[field.key], { assetType, key: field.key }),
    }))
    .filter((row): row is { label: string; value: string } => row.value !== null);

  if (rows.length === 0) return null;

  return <section className="dgrp">
    <h4 className="dgrp-h">{title}</h4>
    <div className="dgrp-b">
      <dl className="bb-fields">
        {rows.map(row => <div className="bb-f" key={row.label}>
          <dt>{row.label}</dt>
          <dd>{row.value}</dd>
        </div>)}
      </dl>
    </div>
  </section>;
}

/**
 * 关系组。
 *
 * 取项目内全部 `character_relation` 资产再按两端 id 过滤。为什么不在后端过滤：
 * 没有「按角色查关系」的端点（`bible_router` 只有按类型列全部），
 * 而为一个只读面板加端点属于改后端契约，交接文档说明不要动。
 */
function RelationGroup({ asset, onEdit }: { asset: AssetView; onEdit?: ((asset: AssetView) => void) | undefined }) {
  const [relations, setRelations] = useState<AssetView[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setRelations(null);
    setError(null);
    fetchAssets(asset.project_id, 'character_relation')
      .then(loaded => {
        if (cancelled) return;
        setRelations(loaded.filter(item =>
          item.payload['from_asset_id'] === asset.asset_id
          || item.payload['to_asset_id'] === asset.asset_id));
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '读取关系失败。');
      });
    return () => { cancelled = true; };
  }, [asset.project_id, asset.asset_id]);

  return <section className="dgrp">
    <h4 className="dgrp-h">关系</h4>
    <div className="dgrp-b">
      {error !== null
        ? <p className="error-note" role="alert">{error}关系数据没有丢，重开这条设定会重新取。</p>
        : relations === null
          ? <p className="empty">正在读取关系……</p>
          : relations.length === 0
            ? <p className="empty">
                还没有记录这个角色的关系。关系由连续性检查或你手动确认后写入，
                不会凭正文自动产生。
              </p>
            : <div className="bb-rels">
                {relations.map(item => {
                  const type = item.payload['relation_type'];
                  const label = typeof type === 'string' ? ENUM_LABELS[type] ?? type : '关系';
                  const stateText = item.payload['current_state'];
                  return <details key={item.asset_id}><summary className="bb-rel">
                    <span className="bb-rel-who">{item.name}</span>
                    <span className="bb-rel-type">{label}</span>
                    {typeof stateText === 'string' && stateText !== ''
                      && <span className="bb-rel-state">{stateText}</span>}
                    {item.status === 'candidate'
                      && <span className="tag asset-status-candidate">待确认</span>}
                  </summary>
                    <p className="bb-prose">{String(item.payload.description ?? item.summary ?? '还没有补充关系说明。')}</p>
                    <p className="hint">建立：{String(item.payload.established_in_chapter ?? '未记录')} 章 · 最近变化：{String(item.payload.last_changed_in_chapter ?? '未记录')} 章</p>
                    {onEdit && <button className="btn small" type="button" onClick={() => onEdit(item)}>编辑关系</button>}
                  </details>;
                })}
              </div>}
    </div>
  </section>;
}

/**
 * 相关知识组（设计稿 3644-3657）。
 *
 * 折叠且默认收起：这一组要发一次语义检索，而多数时候用户只看设定本身。
 *
 * ## 之前为什么不列条目，现在为什么能列了
 *
 * 这里原先写着「检索接口本身也还没接通」——那句话是错的。
 * `POST /api/knowledge/{project_id}/search` 一直存在（`knowledge_router.py:117`），
 * 前端的 `searchKnowledge` 也早就有了，只是这一组没去调。所以现在真检索，
 * 并按稿上的样子列出相关度。
 *
 * ## 边界仍然要写在这一组里
 *
 * 「设定 ≠ 知识库」是本项目最容易被误解的一处（最高原则 17：对话、资料、
 * 自然语言输入都不能自动污染小说记忆）。列出条目之后这句话**更**要说：
 * 用户看到一串 92% / 87% 的命中，第一反应会是「这些已经算进我的设定了」。
 * 稿自己也在 3653-3655 写了这句，位置就在条目下面。
 *
 * ## 用什么当查询词
 *
 * 用设定名，不用整个 payload 拼出来的长文本。payload 里含字段标签
 * （「修为」「位置」），把它们拼进查询词会让检索去匹配这些标签本身，
 * 命中一堆同样带标签的资料——相关度看着很高，实际是模板在自我匹配。
 */
function KnowledgeGroup({ asset, onOpenKnowledge }: {
  asset: AssetView;
  onOpenKnowledge?: (() => void) | undefined;
}) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  /*
    项目 id 取自资产自身的 `project_id`，不从上层再传一次：同一个值传两遍
    就有对不上的可能，而对不上的表现是「检索到了别的项目的资料」——那是
    最难看出来的一种错，因为结果看着完全正常。
  */
  const projectId = asset.project_id;

  useEffect(() => {
    // 收起时不发请求，与出处组同一个理由。
    if (!open || projectId === '') return;
    let cancelled = false;
    setResult(null);
    setError(null);
    searchKnowledge(projectId, asset.name, 5)
      .then(loaded => { if (!cancelled) setResult(loaded); })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '检索相关资料失败。');
      });
    return () => { cancelled = true; };
  }, [open, projectId, asset.name]);

  return <section className="dgrp">
    {/*
      折叠头与内容做成兄弟而非嵌套：交接文档 7.1，<button> 里套 <button>
      会让 HTML 解析器自动闭合外层，症状是「点了没反应」而源码标签是配平的。
    */}
    <button
      type="button"
      className="dgrp-h is-fold"
      aria-expanded={open}
      onClick={() => setOpen(value => !value)}
    >
      相关知识
      <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
    </button>
    {open && <div className="dgrp-b">
      {error !== null
        ? <p className="op-error" role="alert">{error}</p>
        : result === null
          ? <p className="hint" role="status">正在检索相关资料…</p>
          /*
            三档分得很细，因为下一步完全不同：
              · available=false → 去绑 embedding 槽位
              · available=true 且 hits 空 → 检索跑了，知识库里确实没有相关资料
              · 有命中 → 列出来
            合成一句「没有结果」会让第一种情况的用户以为是知识库空的，
            于是去导入资料——而导入完仍然检索不到。
          */
          : !result.available
            ? <p className="hint">
                语义检索没开：{result.unavailable_reason ?? '未绑定 embedding 槽位'}。
                绑定之后这里会按相关度列出知识库里的相关资料。
              </p>
            : result.hits.length === 0
              ? <p className="hint">
                  检索跑了，但知识库里没有与「{asset.name}」相关的资料。
                </p>
              : <>
                  {result.hits.map(hit => <div className="xrel" key={`${hit.source_type}-${hit.source_id}`}>
                    {/*
                      来源类型缩写。稿用 MD / CH 两种（3647/3651），分别是
                      知识库资料与章节原文——它们的性质不同：前者是外部参考，
                      后者是本书已写的内容。混成一种图标会让用户以为都是外部资料。
                    */}
                    <span className="ic">{SOURCE_ABBR[hit.source_type] ?? '??'}</span>
                    <span className="nm">{hit.snippet}</span>
                    {/*
                      相关度取后端的 `relevance`，不拿 `distance` 自己换算：
                      距离到相关度的映射取决于用的是余弦还是 L2，前端算会算出
                      一份和后端不一致的数。
                    */}
                    <span className="sim">{(hit.relevance * 100).toFixed(0)}%</span>
                  </div>)}
                </>}
      {/*
        这句话在有命中时最重要，所以不放在条件分支里——它对四档都成立。
        用户看到一串 92% 的命中，第一反应是「这些已经算进我的设定了」。
      */}
      <p className="hint">
        这些是<b>知识库资料</b>，不属于本条设定。检索到它们<b>不会</b>改动 Canon，
        也不会自动成为正式设定。
      </p>
      {onOpenKnowledge !== undefined && <button type="button" className="btn small" onClick={onOpenKnowledge}>
        在知识库中查看
      </button>}
    </div>}
  </section>;
}

/**
 * 来源类型到两字缩写。稿 3647/3651 用的是 MD 与 CH。
 *
 * 取不到时显示 `??` 而不是猜一个：后端将来加新来源类型时，一个错的缩写
 * 比一个明显的占位更难发现。
 */
const SOURCE_ABBR: Record<string, string> = {
  knowledge_document: 'MD',
  knowledge_chunk: 'MD',
  chapter: 'CH',
  chapter_summary: 'CH',
};

/**
 * 出处组：这条设定被谁、在哪一章、因为什么改过。
 *
 * 折叠且默认收起——它是回溯用的，不是日常要看的。但必须能打开：
 * 没有原因的 Canon 变更在几十章之后无法回溯，而 `reason` 是后端强制要求的，
 * 这里是它唯一的出口。
 */
function HistoryGroup({ asset }: { asset: AssetView }) {
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<AssetHistoryEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // 收起时不发请求：右栏每换一条设定都拉一次历史，而多数时候用户不看。
    if (!open) return;
    let cancelled = false;
    setEntries(null);
    setError(null);
    fetchAssetHistory(asset.asset_type, asset.asset_id)
      .then(loaded => { if (!cancelled) setEntries(loaded); })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '读取变更历史失败。');
      });
    return () => { cancelled = true; };
  }, [open, asset.asset_type, asset.asset_id]);

  const CHANGED_BY: Record<string, string> = {
    user: '你',
    state_manager: 'State Manager',
    import: '导入',
  };
  const CHANGE_TYPE: Record<string, string> = {
    create: '创建',
    update: '修改',
    status_change: '状态变更',
    delete: '删除',
  };

  return <section className="dgrp">
    <button
      type="button"
      className="dgrp-h is-fold"
      aria-expanded={open}
      onClick={() => setOpen(value => !value)}
    >
      出处与变更历史
      <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
    </button>
    {open && <div className="dgrp-b">
      {error !== null
        ? <p className="error-note" role="alert">{error}</p>
        : entries === null
          ? <p className="empty">正在读取变更历史……</p>
          : entries.length === 0
            ? <p className="empty">还没有变更记录。</p>
            : <div className="bb-srcs">
                {entries.map(entry => <div className="bb-src" key={entry.history_id}>
                  <span className="bb-src-when">
                    {entry.chapter_id !== null ? `章节 ${entry.chapter_id}` : displayTime(entry.changed_at)}
                  </span>
                  <span className="bb-src-what">
                    {CHANGE_TYPE[entry.change_type] ?? entry.change_type}
                    {' · '}
                    {CHANGED_BY[entry.changed_by] ?? entry.changed_by}
                    {entry.reason !== null && entry.reason !== '' ? ` · ${entry.reason}` : ''}
                  </span>
                </div>)}
              </div>}
    </div>}
  </section>;
}
