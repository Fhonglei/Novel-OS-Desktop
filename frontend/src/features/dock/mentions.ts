/**
 * @ 提及。
 *
 * ## 为什么不是四个引用按钮
 *
 * 改版前「引用当前章 / 引用选区 / 引用角色 / 引用大纲」四个按钮常驻占一整行，
 * 部分还是禁用态且用户不知道为什么灰。而且引用出现在句子外面，
 * 用户没法表达「参考 @林渊 的性格改写 @选区」这种带位置的意思。
 *
 * 现在：输入框里打 @ 弹出可搜索列表，选中后变成内联标签，可点删。
 */

import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';

export type MentionKind = 'chapter' | 'selection' | 'character' | 'location' | 'foreshadow' | 'outline';

export interface MentionCandidate {
  /** 发给后端的引用标签。格式与既有 tags 参数一致。 */
  tag: string;
  /** 界面上显示的名字。 */
  label: string;
  kind: MentionKind;
  /** 类别的中文名，显示在选项左侧。 */
  kindLabel: string;
}

const KIND_LABELS: Record<MentionKind, string> = {
  chapter: '章节',
  selection: '选区',
  character: '角色',
  location: '地点',
  foreshadow: '伏笔',
  outline: '大纲',
};

/**
 * 组装候选项。
 *
 * 数据全部来自已经拿到的聚合上下文与当前选区——不为了填这个列表再发请求。
 * 拿不到的类别就不出现，而不是出现一个点了没反应的禁用项。
 */
export function buildMentionCandidates(options: {
  context: ChapterContextResponse | null;
  hasSelection: boolean;
}): MentionCandidate[] {
  const { context, hasSelection } = options;
  const items: MentionCandidate[] = [];

  if (hasSelection) {
    items.push({
      tag: 'selection',
      label: '当前选区',
      kind: 'selection',
      kindLabel: KIND_LABELS.selection,
    });
  }

  if (context !== null) {
    const { identity } = context;
    items.push({
      tag: `chapter_id:${identity.chapter_id}`,
      label: `第 ${identity.chapter_number} 章 ${identity.title}`,
      kind: 'chapter',
      kindLabel: KIND_LABELS.chapter,
    });
    if (context.previous !== null) {
      items.push({
        tag: `chapter_id:${context.previous.chapter_id}`,
        label: `第 ${context.previous.chapter_number} 章 ${context.previous.title}`,
        kind: 'chapter',
        kindLabel: KIND_LABELS.chapter,
      });
    }
    for (const entity of context.entities) {
      const kind: MentionKind = entity.asset_type === 'location' ? 'location' : 'character';
      items.push({
        tag: `asset_id:${entity.asset_id}`,
        label: entity.name,
        kind,
        kindLabel: KIND_LABELS[kind],
      });
    }
    for (const foreshadow of context.foreshadows) {
      items.push({
        tag: `asset_id:${foreshadow.asset_id}`,
        label: foreshadow.name,
        kind: 'foreshadow',
        kindLabel: KIND_LABELS.foreshadow,
      });
    }
    for (const outline of context.outlines) {
      items.push({
        tag: `outline_id:${outline.outline_id}`,
        label: outline.content.slice(0, 24),
        kind: 'outline',
        kindLabel: KIND_LABELS.outline,
      });
    }
  }

  return items;
}

/**
 * 找出光标前那个未完成的 @ 词。
 *
 * 返回 null 表示当前不该弹提及面板。规则：@ 之后到光标之间不能有空白
 * ——用户打完 @林渊 又打了空格，说明他已经写完了。
 */
export function findMentionQuery(
  value: string,
  caret: number,
): { start: number; query: string } | null {
  const before = value.slice(0, caret);
  const at = before.lastIndexOf('@');
  if (at === -1) return null;
  const fragment = before.slice(at + 1);
  if (/\s/.test(fragment)) return null;
  return { start: at, query: fragment };
}

export function filterMentions(
  candidates: MentionCandidate[],
  query: string,
): MentionCandidate[] {
  const needle = query.trim().toLowerCase();
  if (needle === '') return candidates.slice(0, 20);
  return candidates
    .filter(item => item.label.toLowerCase().includes(needle))
    .slice(0, 20);
}
