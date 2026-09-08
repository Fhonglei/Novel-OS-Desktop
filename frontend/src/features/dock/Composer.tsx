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

import { useEffect, useRef, useState } from 'react';

import { InterceptBar } from '@/components/InterceptBar';
import {
  buildMentionCandidates, filterMentions, findMentionQuery, type MentionCandidate,
} from '@/features/dock/mentions';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';
import type { SettingsFocus } from '@/types/ui';

/** 这一条消息想要什么。 */
export type SendIntent = 'answer' | 'prose';

interface Props {
  context: ChapterContextResponse | null;
  hasSelection: boolean;
  /** 运行中：按钮变停止。 */
  running: boolean;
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
  seed: { content: string; tags: string[] } | null;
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
  context, hasSelection, running, intercept, onSend, onStop, seed, onSeedConsumed,
  onOpenSettings,
}: Props) {
  const blockedReason = intercept?.reason ?? '';
  const [content, setContent] = useState('');
  const [tags, setTags] = useState<string[]>([]);
  const [intent, setIntent] = useState<SendIntent>('answer');
  const [mentionQuery, setMentionQuery] = useState<{ start: number; query: string } | null>(null);
  const [cursor, setCursor] = useState(0);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);

  /**
   * 选中即问塞进来的内容：直接进输入框与标签，用户还能改一改再发。
   *
   * 必须在 effect 里做。渲染期间调 setState 会立刻再触发一次渲染，
   * 而 seed 还没被消费掉，于是无限循环。
   */
  useEffect(() => {
    if (seed === null) return;
    setContent(seed.content);
    setTags(seed.tags);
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
    setContent(value);
    setMentionQuery(findMentionQuery(value, caret));
    setCursor(0);
  }

  async function submit() {
    const trimmed = content.trim();
    if (trimmed === '' || blockedReason !== '') return;
    // 提及面板收掉可以立刻做，它和「送没送到」无关。
    setMentionQuery(null);
    const sent = await onSend(trimmed, tags, intent);
    // 只有真送出去了才清空。失败时原内容留着，用户改一改就能重发。
    if (!sent) return;
    setContent('');
    setTags([]);
  }

  return <div className="composer" style={{ position: 'relative' }}>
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
          {found?.label ?? tag}
          <button
            type="button"
            aria-label={`移除引用 ${found?.label ?? tag}`}
            onClick={() => setTags(current => current.filter(item => item !== tag))}
          >×</button>
        </span>;
      })}
    </div>}

    <textarea
      ref={areaRef}
      value={content}
      aria-label="输入消息"
      placeholder="说你想让编辑部做什么。"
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
        title={intent === 'prose'
          ? '派活：倾向把这句话理解成写作请求，产出一张待确认的任务卡（不会当场给正文）。仍以你这句话本身为准。'
          : '回答：倾向给出回答或讨论，不动笔。仍以你这句话本身为准。'}
        value={intent}
        onChange={event => setIntent(event.target.value as SendIntent)}
      >
        <option value="answer">回答</option>
        <option value="prose">派活</option>
      </select>

      {/* 空闲是发送，运行中变停止。同一个位置，同一个按钮。 */}
      {/*
        `.btn small` 档：同行的 `.intent-select` 现在是 30px（照稿改的，
        见 controls.css 那条输入规则），29px 的按钮与它差 1px，正是稿的配对。
        改之前输入框是 26px，那时换套会让按钮比 select 高 3px，所以卡着没动。

        稿的发送键是 39×39 的图标钮 `.send`，这里刻意用文字「发送」——
        纯图标对读屏不友好，且停止/发送两态用文字更不容易误触。
      */}
      {running
        ? <button type="button" className="btn danger small send-button" onClick={onStop}>停止</button>
        : <button
            type="button"
            className="btn primary small send-button"
            disabled={content.trim() === '' || blockedReason !== ''}
            title={blockedReason || undefined}
            onClick={() => void submit()}
          >发送</button>}
    </div>

    {/*
      「派活」时把后果说在眼前，而不是只挂在 title 上：用户选了这个档位、
      期待的却是一段正文，这个误解要在他按发送之前就消掉。
    */}
    <p className="composer-hint">
      {intent === 'prose'
        ? '派活会产出一张待确认的任务卡，正文在向导里生成。Ctrl+Enter 发送。'
        : '输入 @ 引用角色、章节或选区。Ctrl+Enter 发送。'}
    </p>
    {/*
      整个右坞只有这一条拦截提示：它紧贴发送钮，也就是用户真正被挡住的
      那个动作。起始区曾经再复述一遍，同一句在一屏上出现两次（缺陷 B3）。
    */}
    {intercept !== null && <InterceptBar
      reason={intercept.reason}
      focus={intercept.focus}
      onOpenSettings={onOpenSettings}
    />}
  </div>;
}
