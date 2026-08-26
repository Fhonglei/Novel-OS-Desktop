/**
 * 设定详情（设定页右栏，mockup `#scrBible` 的 `.ov-side`）。
 *
 * ## 四组内容，各有各的来源
 *
 * | 组 | 来源 | 说明 |
 * |---|---|---|
 * | 当前状态 / 设定 | 选中资产的 `payload` | 字段映射见 `assetFields.ts` |
 * | 关系 | `character_relation` 类型的资产 | **不在角色 payload 里**（见下） |
 * | 相关知识 | 尚无检索端点 | 只说明它是什么，不编数字（见下） |
 * | 出处 | `GET /api/bible/{type}/{id}/history` | 变更历史，含章节与原因 |
 *
 * ## 关系为什么要另发一次请求
 *
 * `schemas/bible.py:295` 明写：关系不放在角色 payload 里，它是第 2 类资产。
 * 理由是「一个角色有 N 条关系，塞进 payload 会让『查某条关系的变更历史』
 * 变成不可能——history 是按 asset_id 记的」。所以这里按 `from_asset_id` /
 * `to_asset_id` 过滤关系资产，而不是去 payload 里找一个不存在的字段。
 *
 * ## 相关知识为什么不显示相关度
 *
 * mockup 画的是「魔域设定补充.md 92%」这种语义检索结果。后端**没有**
 * 知识库检索端点（`knowledge_router` 只有总览、导入、分块、重建索引、删除），
 * 语义检索还依赖 embedding 槽位已绑定。编一个百分比出来是交接文档 3.3
 * 明令禁止的「不编造」。所以这一组只承担它真正的职责：说清「这些是资料、
 * 不是设定，检索到也不会改 Canon」，并给去知识库的入口。
 */

import { useEffect, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { fieldsFor, formatFieldValue, ENUM_LABELS } from '@/features/browser/assetFields';
import { fetchAssetHistory, fetchAssets } from '@/services/inspectorClient';
import type { AssetHistoryEntry, AssetView } from '@/types/inspector';

/** 三层的中文标签。与 AssetList 保持一致，不另造措辞。 */
const STATUS_LABEL: Record<string, string> = {
  canon: '正式',
  plan: '计划',
  candidate: '待确认',
};

interface Props {
  /** 选中的资产。null 表示还没选——右栏给出「选一条」的空态。 */
  asset: AssetView | null;
  /** 当前分类的中文名，用于空态文案。 */
  sectionLabel: string;
  /** 打开知识库覆盖层。相关知识那一组的出口。 */
  onOpenKnowledge?: (() => void) | undefined;
  /** 打开 Canon 确认覆盖层。待确认资产的出口。 */
  onOpenCanon?: (() => void) | undefined;
}

export function AssetDetailPane({ asset, sectionLabel, onOpenKnowledge, onOpenCanon }: Props) {
  if (asset === null) {
    return <StateBlock
      size="mini"
      type="empty"
      title="还没有选中设定"
      description={`在中间的${sectionLabel}列表里点一条，这里显示它的完整内容。`}
      nextStep="列表与详情是两次请求，选中后才会去取这一条的关系与出处。"
    />;
  }

  const { state, profile } = fieldsFor(asset.asset_type);

  return <div className="bb-detail">
    <div className="bb-hero">
      <div className="bb-hero-top">
        {/* 无图片管线，用名字首字承载视觉。CJK 首字比英文缩写更好认。 */}
        <span className="bb-av" aria-hidden="true">{asset.name.slice(0, 1)}</span>
        <div className="bb-hero-text">
          <h3>{asset.name}</h3>
          {/* 类型与 id 都给：出问题时用户要能报出 id。 */}
          <p className="bb-hero-meta">{asset.asset_type} · {asset.asset_id}</p>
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
      {onOpenCanon !== undefined && <button type="button" className="btn-sm" onClick={onOpenCanon}>
        去 Canon 确认
      </button>}
    </div>}

    {asset.summary !== null && asset.summary !== '' && <section className="dgrp">
      <h4 className="dgrp-h">摘要</h4>
      <div className="dgrp-b"><p className="bb-prose">{asset.summary}</p></div>
    </section>}

    <FieldGroup title="当前状态" fields={state} payload={asset.payload} />
    <FieldGroup title="设定内容" fields={profile} payload={asset.payload} />

    {asset.canon_since_chapter !== null && <p className="hint">
      自第 {asset.canon_since_chapter} 章起生效。
    </p>}

    {/* 关系只对角色有意义：关系资产两端都是角色 asset_id。 */}
    {asset.asset_type === 'character' && <RelationGroup asset={asset} />}

    <KnowledgeGroup onOpenKnowledge={onOpenKnowledge} />

    <HistoryGroup asset={asset} />
  </div>;
}

/** 一组字段。整组没有任何填过的字段就整组不渲染——空标题是噪音。 */
function FieldGroup(
  { title, fields, payload }:
  { title: string; fields: { key: string; label: string }[]; payload: Record<string, unknown> },
) {
  const rows = fields
    .map(field => ({ label: field.label, value: formatFieldValue(payload[field.key]) }))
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
function RelationGroup({ asset }: { asset: AssetView }) {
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
                  return <div className="bb-rel" key={item.asset_id}>
                    <span className="bb-rel-who">{item.name}</span>
                    <span className="bb-rel-type">{label}</span>
                    {typeof stateText === 'string' && stateText !== ''
                      && <span className="bb-rel-state">{stateText}</span>}
                    {item.status === 'candidate'
                      && <span className="tag asset-status-candidate">待确认</span>}
                  </div>;
                })}
              </div>}
    </div>
  </section>;
}

/**
 * 相关知识组。
 *
 * 折叠且默认收起：它是概念澄清，不是常驻信息。内容刻意只讲边界——
 * 「设定 ≠ 知识库」这条界线是本项目最容易被用户误解的一处（最高原则 17：
 * 对话、资料、自然语言输入都不能自动污染小说记忆）。
 */
function KnowledgeGroup({ onOpenKnowledge }: { onOpenKnowledge?: (() => void) | undefined }) {
  const [open, setOpen] = useState(false);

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
      <p className="hint">
        知识库里可能有与这条设定相关的资料（参考文档、旧章节、章节摘要）。
        它们是<b>资料</b>，不属于这条设定：被检索到<b>不会</b>自动成为正式设定，
        也不会改动 Canon。
      </p>
      <p className="hint">
        按相关度列出资料需要语义检索，而语义检索要先绑定 embedding 槽位；
        检索接口本身也还没接通，所以这里不列条目——列一个编出来的相关度
        比不列更糟。
      </p>
      {onOpenKnowledge !== undefined && <button type="button" className="btn-sm" onClick={onOpenKnowledge}>
        打开知识库
      </button>}
    </div>}
  </section>;
}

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
                    {entry.chapter_id !== null ? `章节 ${entry.chapter_id}` : entry.changed_at.slice(0, 10)}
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
