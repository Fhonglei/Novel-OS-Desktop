import { useMemo, useState } from 'react';

interface Line {
  op: 'equal' | 'insert' | 'delete';
  text: string;
  left: number | null;
  right: number | null;
}

/** 按行比较模板，保留原始空白；大模板退为连续区块比较以限制内存。 */
function compareLines(before: string, after: string): Line[] {
  const left = before === '' ? [] : before.split('\n');
  const right = after === '' ? [] : after.split('\n');
  const lines: Line[] = [];
  let a = 0;
  let b = 0;
  const append = (op: Line['op']) => {
    lines.push({
      op,
      text: op === 'insert' ? right[b]! : left[a]!,
      left: op === 'insert' ? null : a + 1,
      right: op === 'delete' ? null : b + 1,
    });
    if (op !== 'insert') a += 1;
    if (op !== 'delete') b += 1;
  };
  if (left.length * right.length > 1_000_000) {
    while (a < left.length && b < right.length && left[a] === right[b]) append('equal');
    let suffix = 0;
    while (left.length - suffix > a && right.length - suffix > b
      && left[left.length - suffix - 1] === right[right.length - suffix - 1]) suffix += 1;
    while (a < left.length - suffix) append('delete');
    while (b < right.length - suffix) append('insert');
    while (a < left.length) append('equal');
    return lines;
  }
  const lengths = Array.from({ length: left.length + 1 }, () => new Uint32Array(right.length + 1));
  for (let i = left.length - 1; i >= 0; i -= 1) {
    for (let j = right.length - 1; j >= 0; j -= 1) {
      lengths[i]![j] = left[i] === right[j]
        ? lengths[i + 1]![j + 1]! + 1
        : Math.max(lengths[i + 1]![j]!, lengths[i]![j + 1]!);
    }
  }
  while (a < left.length || b < right.length) {
    if (a < left.length && b < right.length && left[a] === right[b]) append('equal');
    else if (a < left.length && (b === right.length || lengths[a + 1]![b]! >= lengths[a]![b + 1]!)) append('delete');
    else append('insert');
  }
  return lines;
}

const MARKS = {
  equal: { sign: '·', label: '未改' },
  insert: { sign: '＋', label: '新增' },
  delete: { sign: '−', label: '删除' },
};

export function PromptsWorkspaceDiff({ before, after, baseline }: {
  before: string; after: string; baseline: string;
}) {
  const [showUnchanged, setShowUnchanged] = useState(false);
  const lines = useMemo(() => compareLines(before, after), [before, after]);
  const inserted = lines.filter(line => line.op === 'insert').length;
  const removed = lines.filter(line => line.op === 'delete').length;
  const shown = showUnchanged ? lines : lines.filter(line => line.op !== 'equal');

  return <section aria-label="Prompt 版本差异">
    <p className="hint">
      {baseline} → 当前编辑内容 · {inserted === 0 && removed === 0
        ? '两版内容相同' : `新增 ${inserted} 行 · 删除 ${removed} 行`}
    </p>
    <label className="field">
      <span><input type="checkbox" checked={showUnchanged}
        onChange={event => setShowUnchanged(event.target.checked)} /> 显示未修改的行</span>
    </label>
    <div className="diff-body" style={{ maxHeight: 440, overflowY: 'auto' }}>
      {shown.map((line, index) => <div className={`diff-line is-${line.op}`} key={index}>
        <span className="diff-gutter" aria-hidden="true">{line.left ?? ''}</span>
        <span className="diff-gutter" aria-hidden="true">{line.right ?? ''}</span>
        <span className={`diff-mark is-${line.op}`} style={{ fontSize: 12 }}>
          <span aria-hidden="true">{MARKS[line.op].sign}</span>
          <span>{MARKS[line.op].label}</span>
        </span>
        <p className="diff-text mono" style={{ fontSize: 13, lineHeight: 1.7, textIndent: 0, margin: 0 }}>
          {line.op === 'delete' ? <del>{line.text || '\u00a0'}</del>
            : line.op === 'insert' ? <ins>{line.text || '\u00a0'}</ins>
              : line.text || '\u00a0'}
        </p>
      </div>)}
    </div>
  </section>;
}
