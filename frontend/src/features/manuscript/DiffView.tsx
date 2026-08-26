/**
 * 版本对比视图（规格 25.1 不放宽项「所有 AI 修改先显示 diff」）。
 *
 * ## 行内合并式，不做左右分栏
 *
 * 中文正文一段常有几十上百字，左右分栏后每栏宽度减半，一行十几个字，
 * 视线要在两栏之间反复横跳才能拼出「改了哪几个字」。行内合并式把
 * 旧字（删除线）与新字（下划线）排在同一行的原位，改动落在上下文里。
 *
 * ## 未改动的段落默认折叠
 *
 * 一章 3000 字里 AI 通常只动两三段。全部平铺出来，用户要自己滚着找红色。
 * 所以默认只展开改动段与它前后各一段，其余折叠成「…… N 段未改动」，
 * 可点开。这是 diff 界面的通行做法，理由是**用户来这里是为了看差异**。
 */

import { useState } from 'react';

import { VERSION_SOURCE_LABELS } from '@/services/chapterVersionClient';
import type { ChapterDiff, ChapterVersion, DiffLine } from '@/types/chapterVersion';

/** 改动段前后各保留几段上下文。 */
const CONTEXT_LINES = 1;

interface Props {
  diff: ChapterDiff;
  /** 左侧那一版的元信息，用于标题里说清在和哪一版比。null 表示取不到。 */
  leftVersion: ChapterVersion | null;
  /** 右侧是草稿还是正式正文，由外层切换。 */
  rightKind: 'draft' | 'content';
  onRightKindChange: (kind: 'draft' | 'content') => void;
  onBack: () => void;
}

/** 一段连续的展示单元：要么是若干行，要么是一处折叠。 */
type Chunk =
  | { type: 'lines'; lines: DiffLine[] }
  | { type: 'collapsed'; count: number; lines: DiffLine[] };

/**
 * 把行序列切成「展开段」与「折叠段」。
 *
 * 折叠阈值取 `CONTEXT_LINES * 2 + 1`：比这更短的一段 equal 全部展开更划算，
 * 折起来只省一两行，却多给用户一个要点开的东西。
 */
function buildChunks(lines: DiffLine[]): Chunk[] {
  const keep = new Set<number>();
  lines.forEach((line, index) => {
    if (line.op === 'equal') return;
    for (let offset = -CONTEXT_LINES; offset <= CONTEXT_LINES; offset += 1) {
      const target = index + offset;
      if (target >= 0 && target < lines.length) keep.add(target);
    }
  });

  const chunks: Chunk[] = [];
  let index = 0;
  while (index < lines.length) {
    if (keep.has(index)) {
      const start = index;
      while (index < lines.length && keep.has(index)) index += 1;
      chunks.push({ type: 'lines', lines: lines.slice(start, index) });
      continue;
    }
    const start = index;
    while (index < lines.length && !keep.has(index)) index += 1;
    const hidden = lines.slice(start, index);
    if (hidden.length <= CONTEXT_LINES * 2 + 1) {
      chunks.push({ type: 'lines', lines: hidden });
    } else {
      chunks.push({ type: 'collapsed', count: hidden.length, lines: hidden });
    }
  }
  return chunks;
}

/**
 * 每种改动的三重编码：符号 + 文字标签（+ 行底色，由 CSS 给）。
 *
 * 交接文档 4b 要求 diff 用三重编码。只靠颜色在灰度打印与色觉障碍下完全
 * 读不出；只靠符号在小字号下容易漏看；只靠文字标签扫读时慢。三条叠加后
 * 任何一条通道失效都还剩两条。
 *
 * 「未改」也要标：不标的话用户看到一片没有标记的段落，无法区分
 * 「这一段没改」与「这一段的标记没渲染出来」。
 */
const OP_MARK: Record<string, { sign: string; text: string }> = {
  equal: { sign: '·', text: '未改' },
  insert: { sign: '＋', text: '新增' },
  delete: { sign: '−', text: '删除' },
  replace: { sign: '±', text: '改动' },
};

function LineRow({ line }: { line: DiffLine }) {
  const mark = OP_MARK[line.op] ?? { sign: '?', text: line.op };
  return <div className={`diff-line is-${line.op}`}>
    {/*
      两个行号列。纯新增没有左行号、纯删除没有右行号，此时留空而不是补 0——
      「第 0 段」是个不存在的位置。
    */}
    <span className="diff-gutter" aria-hidden="true">{line.left_line ?? ''}</span>
    <span className="diff-gutter" aria-hidden="true">{line.right_line ?? ''}</span>
    {/* 符号与文字标签同一格：符号扫读快，文字标签保证读得准。 */}
    <span className={`diff-mark is-${line.op}`}>
      <span className="diff-mark-sign" aria-hidden="true">{mark.sign}</span>
      <span className="diff-mark-text">{mark.text}</span>
    </span>
    <p className="diff-text">
      {line.segments.map((segment, index) => {
        if (segment.op === 'equal') {
          return <span key={index}>{segment.text}</span>;
        }
        // 删除用 <del>、新增用 <ins>：语义标签让读屏软件能说出「删除」
        // 「插入」，只靠颜色的话色觉障碍用户完全读不出差异。
        return segment.op === 'delete'
          ? <del key={index}>{segment.text}</del>
          : <ins key={index}>{segment.text}</ins>;
      })}
      {/* 空段落要占一行高度，否则连续空行在 diff 里会塌成一条缝。 */}
      {line.segments.every(segment => segment.text === '') && <span>&nbsp;</span>}
    </p>
    {line.char_level_skipped && <span className="diff-note" title="这一段过长，只显示整段替换">
      整段替换
    </span>}
  </div>;
}

export function DiffView({
  diff, leftVersion, rightKind, onRightKindChange, onBack,
}: Props) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const chunks = buildChunks(diff.lines);

  const leftLabel = leftVersion === null
    ? '历史版本'
    : `v${leftVersion.version_number} · ${VERSION_SOURCE_LABELS[leftVersion.source]}`;
  const rightLabel = rightKind === 'draft' ? '当前草稿' : '正式正文';

  return <div className="diff-view">
    <div className="diff-bar">
      <button type="button" onClick={onBack}>← 回到编辑</button>
      <span className="diff-title">
        {leftLabel} → {rightLabel}
      </span>
      <div className="diff-side-switch" role="group" aria-label="右侧比什么">
        <button
          type="button"
          className={rightKind === 'draft' ? 'is-active' : ''}
          aria-pressed={rightKind === 'draft'}
          onClick={() => onRightKindChange('draft')}
        >当前草稿</button>
        <button
          type="button"
          className={rightKind === 'content' ? 'is-active' : ''}
          aria-pressed={rightKind === 'content'}
          onClick={() => onRightKindChange('content')}
        >正式正文</button>
      </div>
    </div>

    {/*
      结论先行。「完全相同」不能靠让用户看三个 0 自己推断——
      而且草稿为空时后端不回退到正文，这里会如实显示成整章删除，
      文案必须让用户看懂那是「草稿还没写」。
    */}
    <p className="diff-summary" role="status">
      {diff.identical
        ? '两侧内容完全相同。'
        : `${diff.lines_changed} 段改动 · ${diff.lines_added} 段新增 · ${diff.lines_removed} 段删除`
          + ` · 新增 ${diff.chars_inserted} 字 · 删除 ${diff.chars_deleted} 字`}
      <span className="diff-words">
        {' '}（{diff.left_word_count.toLocaleString('zh-CN')} 字 → {diff.right_word_count.toLocaleString('zh-CN')} 字）
      </span>
    </p>

    {!diff.identical && rightKind === 'draft' && diff.right_word_count === 0
      && <p className="helper">
        右侧草稿是空的。草稿不是正文，没写过草稿时这里会显示成整章删除
        —— 那不代表正文丢了。
      </p>}

    <div className="diff-body">
      {chunks.map((chunk, index) => {
        if (chunk.type === 'lines') {
          return <div key={index}>
            {chunk.lines.map((line, inner) => <LineRow key={inner} line={line} />)}
          </div>;
        }
        if (expanded.has(index)) {
          return <div key={index}>
            {chunk.lines.map((line, inner) => <LineRow key={inner} line={line} />)}
          </div>;
        }
        return <button
          key={index}
          type="button"
          className="diff-fold"
          onClick={() => setExpanded(current => new Set(current).add(index))}
        >…… {chunk.count} 段未改动，点开查看</button>;
      })}
    </div>
  </div>;
}
