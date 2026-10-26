/**
 * 输入区。
 *
 * ## 三个改动
 *
 * 1. 四个引用按钮改成 @ 提及。引用出现在它在句子里该出现的位置。
 * 2. 「临时切换模型」移出引用区：它是配置不是引用，做成会话头部的模型芯片。
 * 3. 停止与发送合并为一个按钮：空闲是发送，运行中变停止。常驻占位，
 *    不进菜单，不靠 hover——31 个 Agent 按 token 计费，停止必须永远可见。
 *
 * 意图选择器是对**这一条消息**的声明，不是对整个会话的模式声明。
 * 这是「合并对话模式与创作模式」的落点：区别在 AI 返回了什么，
 * 不在用户事先选了哪个模式。
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';

import { Icon } from '@/components/IconSprite';
import { ReferencePreview } from '@/features/dock/ReferencePreview';
import {
  buildMentionCandidates, filterMentions, findMentionQuery, type MentionCandidate,
} from '@/features/dock/mentions';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';
import type { SettingsFocus } from '@/types/ui';

/** 这一条消息想要什么。 */
export type SendIntent = 'answer' | 'prose' | 'workflow' | 'execute';

interface Props {
  attachmentButton?: ReactNode;
  draftKey?: string;
  context: ChapterContextResponse | null;
  hasSelection: boolean;
  selectionText?: string | undefined;
  /** 运行中：按钮变停止。 */
  running: boolean;
  stopping?: boolean;
  loading?: boolean;
  showScope?: boolean;
  /**
   * 被什么挡住了，以及去哪解决。`null` = 没被挡。
   *
   * 原因与去处一起传，不是两个 prop：只有原因没有去处正是缺陷 B1 的形状，
   * 合成一个可空对象之后类型上就不可能再出现「有红字、没按钮」。
   */
  intercept: { reason: string; focus: SettingsFocus } | null;
  /**
   * 发送。返回「这条消息是否已经交给后端」。
   *
   * 必须有这个返回值：`false` 时输入框保留原内容。原先这里的签名是
   * `=> void`，`submit()` 调完立刻清空输入框——而调用方是
   * `onSend={(...) => void submit(...)}`，同步返回，清空发生在网络请求
   * 有结果之前。于是发送失败时用户看到一句红字加一个**空的输入框**，
   * 刚打的话没了，只能凭记忆重打。
   *
   * 写作软件里最不能原谅的事就是弄丢用户刚写的字，所以这条通路上
   * 「清空」必须由「已送达」触发，不能由「已提交」触发。
   */
  onSend: (content: string, tags: string[], intent: SendIntent) => Promise<boolean>;
  onStop: () => void;
  /** 外部塞进来的内容（选中即问）。 */
  seed: { content: string; tags: string[]; intent?: SendIntent } | null;
  onSeedConsumed: () => void;
  /**
   * 打开设置。给拦截提示配一个能点的去处。
   *
   * 两种拦截成因（槽位未绑定 / 未同意云端传输）都在设置面板里解决，但**不在
   * 同一处**：一个在模型路由页，一个在常驻最底部的同意区段。所以带落点，
   * 只说原因不给去处会让用户卡在一句正确的话上，只把设置打开会把他丢在
   * 一屏模型列表里（缺陷 B2）。
   */
  onOpenSettings: (focus: SettingsFocus) => void;
}

export function Composer({
  context, hasSelection, running, stopping = false, intercept, onSend, onStop, seed, onSeedConsumed,
  onOpenSettings, draftKey, selectionText, loading = false, showScope = true, attachmentButton,
}: Props) {
  const blockedReason = loading ? '正在读取会话，请稍候。' : intercept?.reason ?? '';
  const initialDraft = useRef(readDraft(draftKey));
  const [content, setContent] = useState(initialDraft.current.content);
  const [tags, setTags] = useState<string[]>(initialDraft.current.tags);
  const [intent, setIntent] = useState<SendIntent>(initialDraft.current.intent);
  const [mentionQuery, setMentionQuery] = useState<{ start: number; query: string } | null>(null);
  const [cursor, setCursor] = useState(0);
  const [previewTag, setPreviewTag] = useState<string | null>(null);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const editVersion = useRef(0);

  useEffect(() => {
    if (!draftKey) return;
    try { sessionStorage.setItem(draftKey, JSON.stringify({ content, tags, intent })); }
    catch { /* 存储受限时仍保留当前输入，不影响发送。 */ }
  }, [draftKey, content, tags, intent]);

  /**
   * 选中即问塞进来的内容：直接进输入框与标签，用户还能改一改再发。
   *
   * 必须在 effect 里做。渲染期间调 setState 会立刻再触发一次渲染，
   * 而 seed 还没被消费掉，于是无限循环。
   */
  useEffect(() => {
    if (seed === null) return;
    if (seed.intent) setIntent(seed.intent);
    setContent(current => current.trim() ? `${current}\n\n${seed.content}` : seed.content);
    setTags(current => [...new Set([...current, ...seed.tags])]);
    editVersion.current += 1;
    onSeedConsumed();
    areaRef.current?.focus();
  }, [seed, onSeedConsumed]);

  const candidates = buildMentionCandidates({ context, hasSelection });
  const matched = mentionQuery === null ? [] : filterMentions(candidates, mentionQuery.query);

  function insertMention(item: MentionCandidate) {
    if (mentionQuery === null) return;
    const area = areaRef.current;
    const caret = area?.selectionStart ?? content.length;
    // 把 @片段 替换成标签名，标签本身进 tags——发给后端的是 tag，
    // 显示给用户的是名字。
    const next = `${content.slice(0, mentionQuery.start)}@${item.label} ${content.slice(caret)}`;
    setContent(next);
    setTags(current => (current.includes(item.tag) ? current : [...current, item.tag]));
    setMentionQuery(null);
    setCursor(0);
  }

  function handleChange(value: string, caret: number) {
    editVersion.current += 1;
    setContent(value);
    setMentionQuery(findMentionQuery(value, caret));
    setCursor(0);
  }

  async function submit() {
    const trimmed = content.trim();
    if (trimmed === '' || blockedReason !== '' || running) return;
    // 提及面板收掉可以立刻做，它和「送没送到」无关。
    setMentionQuery(null);
    const submittedVersion = editVersion.current;
    const sent = await onSend(trimmed, tags, intent);
    // 只有真送出去了才清空。失败时原内容留着，用户改一改就能重发。
    if (!sent || editVersion.current !== submittedVersion) return;
    setContent('');
    setTags([]);
  }

  return <div className="composer" style={{ position: 'relative' }}>
    {(showScope || hasSelection || tags.length > 0) && <p className="composer-hint" aria-live="polite" style={{ marginBottom: 8 }}>
      {showScope && (context ? `作用范围：第 ${context.identity.chapter_number} 章` : '作用范围：当前作品')}
      {hasSelection ? ' · 已附选中段落' : ''}
      {tags.length > 0 ? ` · ${tags.length} 项引用` : ''}
    </p>}
    {mentionQuery !== null && matched.length > 0 && <div className="mention-picker" role="listbox">
      {matched.map((item, index) => <button
        key={`${item.kind}-${item.tag}`}
        type="button"
        role="option"
        aria-selected={index === cursor}
        className={`mention-option ${index === cursor ? 'is-cursor' : ''}`}
        onMouseEnter={() => setCursor(index)}
        onClick={() => insertMention(item)}
      >
        <span className="mention-kind">{item.kindLabel}</span>
        <span>{item.label}</span>
      </button>)}
    </div>}

    {tags.length > 0 && <div className="context-bar" style={{ border: 0, padding: 0 }}>
      {tags.map(tag => {
        const found = candidates.find(item => item.tag === tag);
        return <span className="mention-chip" key={tag}>
          <button type="button" aria-label={`查看引用 ${found?.label ?? tag}`}
            style={{ width: 'auto', height: 'auto', maxWidth: '100%', whiteSpace: 'normal', lineHeight: 1.5, textAlign: 'left' }}
            onClick={() => setPreviewTag(previewTag === tag ? null : tag)}>{found?.label ?? tag}</button>
          <button
            type="button"
            aria-label={`移除引用 ${found?.label ?? tag}`}
            onClick={() => setTags(current => current.filter(item => item !== tag))}
          >×</button>
        </span>;
      })}
    </div>}

    {previewTag !== null && tags.includes(previewTag) && <ReferencePreview
      tag={previewTag} label={candidates.find(item => item.tag === previewTag)?.label ?? previewTag}
      context={context} selectionText={selectionText} onClose={() => setPreviewTag(null)} />}

    <div className="composer-input-shell">
    <textarea
      rows={2}
      title="Ctrl+Enter 发送，Enter 换行；输入 @ 引用资料"
      ref={areaRef}
      value={content}
      aria-label="输入消息"
      placeholder="输入消息，@ 引用资料"
      onChange={event => handleChange(event.target.value, event.target.selectionStart)}
      onKeyDown={event => {
        if (mentionQuery !== null && matched.length > 0) {
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            setCursor(current => Math.min(matched.length - 1, current + 1));
            return;
          }
          if (event.key === 'ArrowUp') {
            event.preventDefault();
            setCursor(current => Math.max(0, current - 1));
            return;
          }
          if (event.key === 'Enter' || event.key === 'Tab') {
            event.preventDefault();
            const item = matched[cursor];
            if (item !== undefined) insertMention(item);
            return;
          }
          if (event.key === 'Escape') { event.preventDefault(); setMentionQuery(null); return; }
        }
        // Ctrl+Enter 发送。裸 Enter 留给换行——这里要写多行的话。
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          void submit();
        }
      }}
    />

    <div className="composer-row">
      {attachmentButton}
      {/*
        档位名要说清用户会拿到什么。

        原先两项叫「回答」与「写正文」，而选「写正文」**不会当场给出正文**：
        它只是让意图判断更偏向写作类，产出的是一张待确认的任务卡（整章生成
        走向导那条 17 节点的链，规格 18.3 不允许一键黑盒生成后直接入库）。
        用户按字面理解就会等一段正文，然后觉得功能坏了。

        所以第二项改叫「派活」，并在 title 里写明它是**偏好而非命令**——
        后端把它翻译成一句「用户倾向于…」塞进 prompt，仍以这句话本身为准
        （见 `ChatService._render_requested_action`）。
      */}
      <select
        className="intent-select"
        aria-label="这条消息想要什么"
        title={intent === 'workflow'
          ? '准备生成、审校或选区修改操作，确认后才执行。'
          : intent === 'prose' ? 'AI 可多步查资料、追问并整理设定提案，批准后才创建候选。'
            : '只回答：可查询资料或讨论，不生成操作卡、不派发任务。'}
        value={intent}
        disabled={running}
        onChange={event => setIntent(event.target.value as SendIntent)}
      >
        <option value="execute">执行任务</option>
        <option value="answer">只回答</option>
        <option value="prose">协作提案</option>
        <option value="workflow">写作操作</option>
      </select>

      {/* 空闲是发送，运行中变停止。同一个位置，同一个按钮。 */}
      {/* 图标节省横向空间，可访问名称保持发送与停止的完整语义。 */}
      {running
        ? <button type="button" className="btn danger small send-button" aria-label={stopping ? '正在停止…' : '停止'} title="停止" disabled={stopping} onClick={onStop}><span aria-hidden="true">■</span></button>
        : <button
            type="button"
            className="btn primary small send-button"
            aria-label="发送"
            disabled={content.trim() === '' || blockedReason !== ''}
            title={blockedReason || undefined}
            onClick={() => void submit()}
          ><Icon name="send" style={{ width: 18, height: 18, fill: 'none', stroke: 'currentColor', strokeWidth: 1.8 }} /></button>}
      <details className="composer-help"><summary aria-label="输入与模式说明" title="输入与模式说明">ⓘ</summary>    <p className="composer-hint">
      {intent === 'execute' ? '可连续操作工作台；重要变更确认后继续。Ctrl+Enter 发送。' : intent === 'workflow'
        ? '准备生成、审校或选区修改，确认后才执行。'
        : intent === 'prose' ? 'AI 可查询、追问并整理设定提案，批准后才创建候选。'
        : '仅回答与讨论。输入 @ 附加引用，Ctrl+Enter 发送。'}
    </p></details>
    </div>
    </div>

    {/*
      整个右坞只有这一条拦截提示：它紧贴发送钮，也就是用户真正被挡住的
      那个动作。起始区曾经再复述一遍，同一句在一屏上出现两次（缺陷 B3）。
    */}
    {intercept !== null && <div className="composer-config-notice">
      <details><summary>暂不可发送 · 查看原因</summary><p role="note">{intercept.reason}</p></details>
      <button type="button" className="btn-quiet" onClick={() => onOpenSettings(intercept.focus)}>去设置</button>
    </div>}
  </div>;
}

function readDraft(key?: string): { content: string; tags: string[]; intent: SendIntent } {
  const empty = { content: '', tags: [], intent: 'execute' as const };
  if (!key) return empty;
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(key) ?? 'null');
    if (!value || typeof value !== 'object') return empty;
    const draft = value as Record<string, unknown>;
    return {
      content: typeof draft.content === 'string' ? draft.content : '',
      tags: Array.isArray(draft.tags) ? draft.tags.filter((tag): tag is string => typeof tag === 'string') : [],
      intent: draft.intent === 'prose' || draft.intent === 'workflow' || draft.intent === 'execute' ? draft.intent : 'answer',
    };
  } catch { return empty; }
}
