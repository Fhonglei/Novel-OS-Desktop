/** 提案卡展示实际批准内容；编辑只保存待批准载荷，不会替用户批准。 */

import { useState } from 'react';

import type { ActionCard, BatchApproval } from '@/types/chat';

import '@/styles/proposals.css';

export type ProposalStatus = 'pending' | 'confirmed' | 'executed' | 'rejected' | 'unavailable';

interface EditableField {
  path: (string | number)[];
  label: string;
  value: string;
}

export interface Proposal {
  id: string;
  title: string;
  body: string;
  segments: { id: string; label: string; before: string | null; after: string }[];
  source: string | null;
  basis: string | null;
  requestId: string | null;
  status: ProposalStatus;
  resultNote: string | null;
  impact: string;
  fields: EditableField[];
  card: ActionCard;
}

const FIELD_LABELS: Record<string, string> = {
  identity: '身份', gender: '性别', age: '年龄', appearance: '外貌', personality: '性格',
  motivation: '动机', goals: '目标', background: '经历', description: '描述', statement: '规则',
  content: '内容', summary: '摘要', name: '名称', suggested_name: '名称', instruction: '修改要求',
  custom_fields: '补充', proposal: '设定内容', evidence: '依据', source_text: '待整理内容',
  topic: '讨论主题', status: '状态', secret: '秘密', abilities: '能力', traits: '特征',
};

function labelFor(key: string): string {
  return FIELD_LABELS[key] ?? (/^[\u4e00-\u9fa5]/.test(key) ? key : '补充内容');
}

function asText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null;
}

function readable(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return value.map(readable).filter(Boolean).join('、');
  if (typeof value === 'object') return Object.entries(value).map(
    ([key, item]) => `${labelFor(key)}：${readable(item)}`,
  ).join('\n');
  return String(value);
}

function payloadFields(value: unknown, path: (string | number)[] = ['proposed_fields']): EditableField[] {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return [];
  return Object.entries(value).flatMap(([key, item]) => typeof item === 'string'
    ? [{ path: [...path, key], label: labelFor(key), value: item }]
    : payloadFields(item, [...path, key]));
}

/** 旧值为 null 只表示新增提案；不把另一个同名对象冒充即将被覆盖的旧值。 */
export function proposalFromCard(card: ActionCard, messageId: string): Proposal {
  const items = Array.isArray(card.items)
    ? card.items.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null)
    : [];
  const structured = card.proposed_fields !== null && typeof card.proposed_fields === 'object' ? card.proposed_fields : null;
  const proposedText = asText(card.content) ?? (structured ? readable(structured) : null);
  const instruction = asText(card.instruction);
  const isSetting = ['save_as_candidate', 'structure_as_character', 'structure_as_world_rule', 'structure_as_foreshadow', 'structure_as_redline'].includes(card.card_type);
  const segments = items.length > 0 ? items.map((item, index) => ({
    id: `${messageId}-${index}`, label: asText(item.name) ?? `第 ${index + 1} 项`,
    before: null, after: readable(item.content),
  })) : proposedText && (isSetting || card.card_type === 'save_as_plan') ? [{
    id: `${messageId}-content`, label: asText(card.name) ?? asText(card.suggested_name) ?? '提案内容',
    before: null, after: proposedText,
  }] : [];
  let impact = '批准后执行这项操作，请先核对目标。';
  if (isSetting) impact = `创建 ${items.length || 1} 条待确认设定，正式生效前还需在设定库确认。`;
  else if (card.card_type === 'save_as_plan') impact = '保存为剧情计划，供后续规划使用。';
  else if (card.card_type === 'review_chapter') impact = '启动本章审校，产出问题清单，正文保持不变。';
  else if (card.card_type === 'polish_selection' || card.card_type === 'rewrite_selection') {
    impact = `为选区 ${card.span_start ?? '?'}–${card.span_end ?? '?'} 生成修改建议，接受修订后才替换正文。`;
  } else if (card.card_type === 'open_canon_confirm_ui') impact = '打开本章确认清单，由你分别确认正文与设定变化。';
  else if (card.card_type === 'create_canon_change_proposal') impact = '提取本章待确认事实，需在确认清单中批准才正式生效。';
  else if (card.card_type === 'generate_plot_options') impact = `准备 ${card.option_count ?? 3} 个剧情候选，供你比较选择。`;

  let fields: EditableField[] = [];
  if (items.length > 0) fields = items.flatMap((item, index) => ['name', 'content'].map(key => ({
    path: ['items', index, key], label: `第 ${index + 1} 项${key === 'name' ? '名称' : '内容'}`, value: readable(item[key]),
  })));
  else {
    const nameKey = typeof card.name === 'string' ? 'name' : 'suggested_name';
    if (nameKey in card && (isSetting || card.card_type === 'save_as_plan')) {
      fields.push({ path: [nameKey], label: '提案名称', value: asText(card[nameKey]) ?? '' });
    }
    if (structured) fields.push(...payloadFields(structured));
    else {
      const key = typeof card.content === 'string' ? 'content'
        : typeof card.instruction === 'string' ? 'instruction'
          : typeof card.topic === 'string' ? 'topic'
            : isSetting && typeof card.source_text === 'string' ? 'source_text' : null;
      if (key) fields.push({ path: [key], label: labelFor(key), value: readable(card[key]) });
    }
  }
  const reasons = items.map(item => asText(item.rationale)).filter(Boolean).join('\n');
  return {
    id: String(card.card_id ?? `${messageId}-${card.title}`), title: card.title,
    body: asText(card.note) ?? instruction ?? asText(card.topic) ?? '', segments,
    source: asText(card.evidence) ?? asText(card.source_text), basis: reasons || asText(card.rationale),
    requestId: typeof card.request_id === 'string' ? card.request_id : null,
    status: card.request_id ? card.request_status ?? 'pending' : 'unavailable',
    resultNote: asText(card.reject_reason) ?? asText(card.result_note), impact, fields, card,
  };
}

function editedChanges(proposal: Proposal, values: Record<string, string>): Record<string, unknown> {
  const changes: Record<string, unknown> = {};
  for (const field of proposal.fields) {
    const root = String(field.path[0]);
    if (!(root in changes)) changes[root] = structuredClone(proposal.card[root]);
    if (field.path.length === 1) { changes[root] = values[field.path.join('.')]; continue; }
    let target = changes[root] as Record<string | number, unknown>;
    for (const key of field.path.slice(1, -1)) target = target[key] as Record<string | number, unknown>;
    target[field.path.at(-1)!] = values[field.path.join('.')];
  }
  // 提案同时携带两个名称字段时保持一致，防止卡面名称与执行器读取的名称不同。
  if (typeof changes.name === 'string' && 'suggested_name' in proposal.card) changes.suggested_name = changes.name;
  return changes;
}

const STATUS_LABELS: Record<ProposalStatus, string> = {
  pending: '等你拍板', confirmed: '已批准，待执行', executed: '已处理', rejected: '已拒绝', unavailable: '缺少操作信息',
};

export function ProposalCard({ proposal, onAccept, onReject, onEdit }: {
  proposal: Proposal;
  onAccept: (selection?: BatchApproval) => Promise<void>;
  onReject: () => Promise<void>;
  onEdit: (changes: Record<string, unknown>) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [excluded, setExcluded] = useState<Set<number>>(new Set());
  const pending = proposal.status === 'pending';
  const actionable = pending || proposal.status === 'confirmed';
  const selectable = pending && Array.isArray(proposal.card.items) && Boolean(proposal.card.payload_hash);
  const selected = proposal.segments.map((_, index) => index).filter(index => !excluded.has(index));
  const partial = proposal.card.batch_results?.some(item => item.state === 'failed');
  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    try { await action(); } finally { setBusy(false); }
  }
  async function save() {
    if (proposal.fields.some(field => !values[field.path.join('.')]?.trim())) {
      setError('名称和内容不能为空，请补充后保存。'); return;
    }
    setError(''); setBusy(true);
    try {
      if (await onEdit(editedChanges(proposal, values))) setEditing(false);
    } finally { setBusy(false); }
  }

  return <article className={`proposal ${pending ? 'is-pending' : ''} ${open ? 'is-open' : ''}`} aria-busy={busy}>
    <div className="proposal-head">
      <strong className="proposal-title">{proposal.title}</strong>
      <span className={`tag ${pending ? 'tag-accent' : ''}`}>{STATUS_LABELS[proposal.status]}</span>
    </div>
    <p className="proposal-basis">影响：{proposal.impact}</p>
    {proposal.body && <p className="proposal-preview">{proposal.body}</p>}
    {proposal.body.length > 160 && <button className="btn small" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '收起说明' : '展开说明'}
    </button>}
    {proposal.segments.map((segment, index) => <details className="proposal-content" key={segment.id} open={proposal.segments.length === 1}>
      <summary>{segment.label}</summary>
      {selectable && <label className="proposal-selection">
        <input type="checkbox" checked={!excluded.has(index)} disabled={busy || editing} aria-label={`批准${segment.label}`} onChange={event => {
          const checked = event.target.checked;
          setExcluded(current => { const next = new Set(current); if (checked) next.delete(index); else next.add(index); return next; });
        }} />批准此项
      </label>}
      <div className="proposal-diff">
        <div><p className="diff-label">原值</p><p className="diff-old">{segment.before ?? '新增提案，无旧值'}</p></div>
        <div><p className="diff-label">拟保存内容</p><p className="diff-new">{segment.after}</p></div>
      </div>
      {proposal.card.batch_results?.filter(item => item.item_index === index).map(item => <p className="proposal-result" key={item.item_index}>
        {item.state === 'succeeded' ? '已保存' : item.state === 'rejected' ? '未批准' : item.state === 'failed' ? `失败：${item.error}` : '已批准，待执行'}
      </p>)}
    </details>)}
    <details className="proposal-source">
      <summary>查看来源与依据</summary>
      <p>{proposal.source ?? '来自这条对话操作卡，历史记录未附原文。'}</p>
      {proposal.basis && <p>提案说明：{proposal.basis}</p>}
    </details>
    {editing && <form className="proposal-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
      <p className="hint">修改后仍需批准，保存不会执行操作。</p>
      {proposal.fields.map(field => <label key={field.path.join('.')}>
        <span>{field.label}</span>
        <textarea
          value={values[field.path.join('.')] ?? ''}
          onChange={event => setValues(current => ({ ...current, [field.path.join('.')]: event.target.value }))}
          rows={field.path.at(-1) === 'name' || field.path.at(-1) === 'suggested_name' ? 1 : 4}
          disabled={busy}
        />
      </label>)}
      {error && <p role="alert" className="op-error">{error}</p>}
      <div className="proposal-editor-actions">
        <button type="submit" className="btn small primary" disabled={busy}>保存修改</button>
        <button type="button" className="btn small" disabled={busy} onClick={() => setEditing(false)}>取消编辑</button>
      </div>
    </form>}
    {proposal.resultNote && <p className="proposal-result" role={proposal.status === 'confirmed' ? 'alert' : 'status'}>{proposal.resultNote}</p>}
    {!editing && actionable && <div className="proposal-actions">
      <button type="button" className="btn small primary" disabled={busy || (selectable && selected.length === 0)} onClick={() => void perform(() => onAccept(
        selectable ? { selected_item_indices: selected, expected_payload_hash: proposal.card.payload_hash! } : undefined,
      ))}>
        {busy ? '处理中…' : proposal.status === 'confirmed' ? partial ? '重试失败项' : '重试执行' : selectable && selected.length < proposal.segments.length ? `批准所选（${selected.length} 项）` : '批准并继续'}
      </button>
      {pending && proposal.fields.length > 0 && <button type="button" className="btn small" disabled={busy} onClick={() => {
        setValues(Object.fromEntries(proposal.fields.map(field => [field.path.join('.'), field.value])));
        setError(''); setEditing(true);
      }}>改一改</button>}
      <button type="button" className="btn small" disabled={busy} onClick={() => void perform(onReject)}>拒绝</button>
    </div>}
    {proposal.status === 'unavailable' && <p className="proposal-result">这条历史卡缺少操作编号，请重新提出请求。</p>}
  </article>;
}
