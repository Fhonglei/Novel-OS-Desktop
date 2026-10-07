/**
 * 正文编辑面：CodeMirror 6 的受控包装。
 *
 * ## 为什么是 CodeMirror 6 而不是 Tiptap
 *
 * 规格 25.1 的选型是「CodeMirror 6 或 Tiptap」，两者都满足「选区、diff
 * 高亮、大文本性能」。决定因素是**偏移量口径**：
 *
 * `RevisionPatch` 的 `start_offset` / `end_offset` 是**纯字符串字符偏移量**
 * （`backend/schemas/writing.py`，服务端用 `current[start:end]` 直接切片校验）。
 * CM6 的文档模型是一段纯文本，但 `from`/`to` 使用 UTF-16 码元，后端使用
 * Unicode 码点。含表情或扩展汉字时必须经 textOffsets 转换，不能直接套用。
 *
 * Tiptap 建在 ProseMirror 上，位置是「节点树里的 position」：每个段落节点
 * 的开闭标签各占 1，所以第 n 段的第 k 个字，其 PM position 与字符偏移量
 * 相差一个随段数累加的量。要么在前端维护一套换算，要么改数据库口径。
 * 换算一旦有偏差，标红会落在**错误的字**上——而这类错误不会报错，
 * 只会让用户看到一处莫名其妙的红字，然后怀疑整个 diff 功能。
 * 本仓库对这种「不报错的错」有明确态度（见 CLAUDE.md 架构红线那一段）。
 *
 * 其余考量：正文是纯文本，不需要富文本节点模型，Tiptap 的核心能力用不上；
 * CM6 只装 state/view/commands 三个包，Tiptap 至少要 core + starter-kit。
 *
 * ## 文档由 CM6 持有，不由 value prop 持有
 *
 * `value` 只在 `documentKey` 变化时被采纳，其余时候视为回声。理由见下面
 * 载入 effect 那一大段——按内容差异回灌会吃掉用户刚打的字，这是实测出来的
 * 缺陷，不是理论担忧。
 *
 * 另外 `view.composing` 期间一律不采纳：中文输入法在合成期，插入一次外部
 * transaction 会把候选词框打断，表现为「打一半的拼音突然消失」。
 */

import {
  Annotation, Compartment, EditorState, StateEffect, StateField, Transaction,
} from '@codemirror/state';
import { history, historyKeymap, redo, standardKeymap, undo } from '@codemirror/commands';
import {
  Decoration, EditorView, keymap, lineNumbers, placeholder as placeholderExt,
  type DecorationSet,
} from '@codemirror/view';
import { useCallback, useEffect, useImperativeHandle, useRef, type RefObject } from 'react';
import { utf16ToCodePointOffset } from '@/utils/textOffsets';

/** 一处要标出来的区间。使用编辑器 UTF-16 坐标，调用方须先转换后端码点。 */
export interface ProseMark {
  /** 用于 React key 与点击回传，通常是 patch_id。 */
  id: string;
  from: number;
  to: number;
  /**
   * 标记类型。
   *
   * `pending` = AI 改过、等用户确认（图 1 第 5 行「血红」那种标红）；
   * `applied` = 已应用，留痕但不抢眼。
   *
   * 没有「offset 已失效」这一类：那种补丁**不该出现在这个数组里**。
   * 位置对不上还画到正文上，红色会落在无关的字上，而用户看不出那是坐标
   * 失效，只会以为 AI 改了那里。过滤在调用方做（ManuscriptPane 的 marks），
   * 它才拿得到当前正文去比对 original_text。
   */
  kind: 'pending' | 'applied';
  /** 悬停提示，通常是修订理由。 */
  title?: string;
}

export interface ProseSurfaceHandle {
  /** 当前选区与滚动位置，供切章时记住；坐标为编辑器 UTF-16。 */
  snapshot: () => { selectionStart: number; selectionEnd: number; scrollTop: number };
  /** 恢复到某个位置。越界值会被钳到文档长度内。 */
  restore: (position: { selectionStart: number; selectionEnd: number; scrollTop: number }) => void;
  undo: () => void;
  redo: () => void;
  /** 把某个区间滚进视野并选中，供「跳到这处改动」用。 */
  revealRange: (from: number, to: number) => void;
  /**
   * 在光标处插入一段文字（插入设定 / 插入伏笔）。
   *
   * 走 CM6 的事务而不是让外层改 value 字符串：外层那条路要先算出新的完整
   * 文本再回灌，而回灌会被 `documentKey` 机制当成回声挡掉（那个机制是为了
   * 防止按内容差异回灌吃掉用户刚打的字）。事务是编辑器自己的通路，
   * 撤销栈也能正确记录这一步。
   */
  insertAtCursor: (text: string) => void;
}

interface Props {
  /**
   * 正文内容。
   *
   * **只在 `documentKey` 变化时被采纳**，其余时候视为回声——文档由 CM6
   * 自己持有。理由见下面载入 effect 那段：受控回路里这个 prop 必然滞后于
   * 文档，按内容差异回灌会吃掉用户刚打的字。
   */
  value: string;
  /**
   * 文档身份。换一份文档就换一个值。
   *
   * 通常是 `chapterId`；同一章需要重新载入（整篇回滚、丢弃改动）时，
   * 拼一个自增序号进去，例如 `${chapterId}:${loadCount}`。
   */
  documentKey: string;
  onChange: (next: string) => void;
  onBlur?: () => void;
  /** 选区变化。start === end 时给 null，与 textarea 时代的语义一致。 */
  /** 输出给业务层的选区使用 Python 码点，供局部改写与对话请求直接使用。 */
  onSelectionChange?: (selection: { start: number; end: number; text: string } | null) => void;
  readOnly?: boolean;
  ariaLabel: string;
  placeholder?: string;
  /** 是否显示行号（图 1 的正文带 1-12 行号）。 */
  showLineNumbers?: boolean;
  marks?: ProseMark[];
  ref?: RefObject<ProseSurfaceHandle | null>;
}

/** 换装饰集用的 effect。 */
const setMarks = StateEffect.define<DecorationSet>();

/**
 * 标记「这次改动是我灌进来的，不是用户敲的」。
 *
 * 少了它，采纳外部内容（换章、回滚）会走同一条 updateListener 上报给外层，
 * 外层把它当成用户编辑去 markDirty——于是**每次载入章节后状态线立刻显示
 * 「有改动，即将自动保存」**，并在 1.2 秒后白发一次 PUT。实测确认：载入后
 * 保存状态是 dirty 而不是 clean。
 */
const externalLoad = Annotation.define<boolean>();

const markField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(current, transaction) {
    // 文档变了要先把装饰跟着映射过去，否则用户在标记前面插字，
    // 标记会留在原偏移量上、指到错的字。
    let next = current.map(transaction.changes);
    for (const effect of transaction.effects) {
      if (effect.is(setMarks)) next = effect.value;
    }
    return next;
  },
  provide: field => EditorView.decorations.from(field),
});

function buildDecorations(marks: ProseMark[], docLength: number): DecorationSet {
  const ranges = marks
    // 越界或空区间一律丢掉：CM6 会对非法 range 抛错，而一处标不出来
    // 远好过整个编辑器白屏。
    .filter(mark => mark.from >= 0 && mark.to > mark.from && mark.to <= docLength)
    .sort((a, b) => a.from - b.from || a.to - b.to)
    .map(mark => Decoration.mark({
      class: mark.kind === 'pending' ? 'cm-ai-pending' : 'cm-ai-applied',
      attributes: mark.title ? { title: mark.title } : {},
    }).range(mark.from, mark.to));
  return Decoration.set(ranges, true);
}

/**
 * 排版偏好走 CSS 变量，不走 CM6 的 theme。
 *
 * CM6 的 theme 生成的是静态样式表，每次改字号都要重建 extension；
 * 用变量让 CSS 直接接管，字号行距改动零重建。变量由 `.sheet` 那一层给，
 * 与 textarea 时代同一套（manuscript.css）。
 */
const surfaceTheme = EditorView.theme({
  '&': { height: '100%', backgroundColor: 'transparent', color: 'inherit' },
  '&.cm-focused': { outline: 'none' },
  '.cm-scroller': {
    fontFamily: 'var(--prose-font)',
    fontSize: 'var(--prose-font-size)',
    lineHeight: 'var(--prose-line-height)',
    overflowY: 'auto',
  },
  '.cm-content': { padding: '0', caretColor: 'var(--sheet-ink)' },
  // 首行缩进 2em 落在每一行上。textarea 时代靠 text-indent 只缩第一行，
  // 而中文小说每个自然段都要缩——CM6 里一行就是一段，正好对上。
  '.cm-line': { padding: '0', textIndent: '2em' },
  /*
   * 行号槽（设计稿 `.line-no`：`font:10px/2.5 var(--mono)`、色 #65748a、
   * 右对齐、槽宽 30px）。
   *
   * 这里用等宽字体而不是只用 tabular-nums——设计稿明确写了 var(--mono)，
   * 而行号列是纯数字纵列，等宽字体的竖直对齐比 tabular-nums 更稳。
   *
   * 色与字号**刻意偏离稿**，理由同 `mockup-tokens.css` 文件头那条先例
   * （照抄稿，但无障碍不退让）：
   *
   *   - 稿的 #65748a 压在稿纸底上实测 4.1:1，正文 AA 要 4.5:1。而且它是写死的，
   *     深浅主题拿到同一个值——浅色稿纸底下本该换一档墨色。改用 --sheet-ink-3
   *     后两个主题分别是 6.40:1 与 4.75:1，都过线，肉眼几乎看不出差别。
   *   - 稿的 10px 落在字阶之下。行号是次要信息但仍要读得出来，抬到最小档 --fs-1。
   *
   * 这两处此前谁都管不到：`check-contrast.py` 只读 tokens.css，
   * `styleScale.test.ts` 只扫 styles/*.css，而这里是 CSS-in-JS。
   * 现由 `cssInJsScale.test.ts` 覆盖。
   */
  '.cm-gutters': {
    backgroundColor: 'transparent',
    border: 'none',
    color: 'var(--sheet-ink-3)',
    fontFamily: 'var(--mono)',
    fontSize: 'var(--fs-1)',
    fontVariantNumeric: 'tabular-nums',
  },
  '.cm-lineNumbers .cm-gutterElement': {
    padding: '0 16px 0 0',
    minWidth: '30px',
    textAlign: 'right',
  },
  '.cm-activeLine': { backgroundColor: 'transparent' },
  '.cm-activeLineGutter': { backgroundColor: 'transparent', color: 'var(--sheet-ink-2)' },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground': {
    background: 'var(--sheet-select)',
  },
  '.cm-cursor, .cm-dropCursor': { borderLeftColor: 'var(--sheet-ink)' },
  '.cm-placeholder': { color: 'var(--sheet-ink-3)', textIndent: '2em' },
});

/**
 * 只读态相关的三条扩展。
 *
 * `EditorState.readOnly` 拦编辑事务，`EditorView.editable` 摘掉
 * contenteditable，`aria-readonly` 让读屏软件说得出来——三者缺一不可：
 * 只设前两条，读屏软件会把只读的纸念成可编辑。
 */
function readOnlyExtensions(readOnly: boolean, ariaLabel: string) {
  return [
    EditorState.readOnly.of(readOnly),
    EditorView.editable.of(!readOnly),
    EditorView.contentAttributes.of({
      'aria-label': ariaLabel,
      'aria-readonly': readOnly ? 'true' : 'false',
    }),
  ];
}

export function ProseSurface({
  value, documentKey, onChange, onBlur, onSelectionChange, readOnly = false,
  ariaLabel, placeholder = '', showLineNumbers = true, marks = [], ref,
}: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  /** 上一次采纳过的文档身份。变了才把 value 灌进文档。 */
  const adoptedKeyRef = useRef(documentKey);

  // 回调放进 ref：它们每次渲染都是新函数，进 extension 会让整个编辑器重建，
  // 重建就会丢光标、丢撤销历史。
  const onChangeRef = useRef(onChange);
  const onBlurRef = useRef(onBlur);
  const onSelectionRef = useRef(onSelectionChange);
  onChangeRef.current = onChange;
  onBlurRef.current = onBlur;
  onSelectionRef.current = onSelectionChange;

  const readOnlyCompartment = useRef(new Compartment());
  const lineNumberCompartment = useRef(new Compartment());
  const placeholderCompartment = useRef(new Compartment());

  const pushSelection = useCallback((view: EditorView) => {
    const report = onSelectionRef.current;
    if (report === undefined) return;
    const range = view.state.selection.main;
    if (range.empty) { report(null); return; }
    const content = view.state.doc.toString();
    const start = utf16ToCodePointOffset(content, range.from);
    const end = utf16ToCodePointOffset(content, range.to);
    if (start === null || end === null) { report(null); return; }
    report({
      start,
      end,
      text: view.state.sliceDoc(range.from, range.to),
    });
  }, []);

  /** 建视图。只在挂载时跑一次。 */
  useEffect(() => {
    const host = hostRef.current;
    if (host === null) return;

    const view = new EditorView({
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumberCompartment.current.of(showLineNumbers ? lineNumbers() : []),
          history(),
          // standardKeymap 而不是 defaultKeymap：后者带一批代码编辑专用绑定
          // （按缩进层级选择、注释切换之类），写小说用不上，而且多一条绑定
          //  就多一次和外壳快捷键撞车的机会。
          keymap.of([...standardKeymap, ...historyKeymap]),
          EditorView.lineWrapping,
          surfaceTheme,
          markField,
          placeholderCompartment.current.of(placeholder ? placeholderExt(placeholder) : []),
          // contentAttributes 也放进这个隔舱：aria-readonly 必须随只读态变化。
          // 放在隔舱外的话它在建视图那一刻就定死了，切到预览态读屏软件
          // 仍会说「可编辑」。
          readOnlyCompartment.current.of(readOnlyExtensions(readOnly, ariaLabel)),
          EditorView.updateListener.of(update => {
            // 我自己灌进来的内容不回报给外层：外层本来就是那个值的来源，
            // 报回去只会被当成一次用户编辑。见 externalLoad 的说明。
            const selfInflicted = update.transactions.some(
              transaction => transaction.annotation(externalLoad) === true,
            );
            if (update.docChanged && !selfInflicted) {
              onChangeRef.current(update.state.doc.toString());
            }
            if (update.selectionSet || update.docChanged) pushSelection(update.view);
          }),
          EditorView.domEventHandlers({
            blur: () => { onBlurRef.current?.(); return false; },
          }),
        ],
      }),
      parent: host,
    });
    viewRef.current = view;
    return () => { view.destroy(); viewRef.current = null; };
    // 建视图只跑一次；后续变化各由下面的 effect 用 compartment 热替换。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /**
   * 载入外部内容。**只在 documentKey 变化时**做。
   *
   * ## 为什么不能按「value 与文档不一致」来判断
   *
   * 那样会吃掉用户的字。实测日志（连打「夜里」两字）：
   *
   *     onChange "夜白月光"          ← 打了「夜」
   *     onChange "夜里白月光"        ← 打了「里」，React 还没提交上一次 setState
   *     回灌！prop="夜白月光" doc="夜里白月光"   ← effect 拿着旧 prop 覆盖文档
   *     最终 "夜白月光"              ← 「里」没了
   *
   * 打字快过一次 React 提交周期就会这样，中文输入法一次上屏两三个字即可
   * 稳定触发。根因是**受控回路里 prop 必然滞后于文档**：文档是当下的，
   * prop 是上一次提交时的。
   *
   * 试过「记住自己上报过的值，prop 命中就不回灌」——不成立。切到一个空章节时
   * prop 是 `''`，而 `''` 恰好是本组件挂载时上报过的值，于是被当成回声忽略，
   * 上一章的正文留在纸上（实测：`writingChain.test.tsx` 的「换章时按新章的
   * id 重新读取」直接红）。靠内容猜意图这条路本身是错的。
   *
   * 现在由调用方显式给出**文档身份**：换章、整篇回滚这类「这是另一份文档了」
   * 的时刻把 documentKey 换掉，此时才采纳 value。其余时候 value 只是回声，
   * 文档由 CM6 自己持有。这样判据与时序、与内容都无关。
   */
  useEffect(() => {
    const view = viewRef.current;
    if (view === null) return;
    if (documentKey === adoptedKeyRef.current) return;
    // 见文件头：合成期不能插 transaction，会打断中文输入法。
    // 此时先不采纳，等下一次 effect（合成结束后必有一次改动）再来。
    if (view.composing) return;
    adoptedKeyRef.current = documentKey;
    const current = view.state.doc.toString();
    if (current === value) return;
    view.dispatch({
      changes: { from: 0, to: current.length, insert: value },
      annotations: [
        // 标成外部载入：不回报给外层，因而不会被当成一次用户编辑。
        externalLoad.of(true),
        /*
          这一步绝不能进撤销栈。

          进了会丢整章正文，实测链路：挂载时文档是空的（外层 `useState('')`，
          正文要等异步请求回来），于是「填入正文」成了撤销栈里的一步。用户打
          几个字再连按 Ctrl+Z，越过那一步就回到空文档——而撤销出来的空内容会
          被 updateListener 当成用户编辑上报，1.2 秒后自动保存把空串写进
          `draft_content`。之后每次打开都读到空草稿，正文再也显示不出来。

          `addToHistory.of(false)` 让 CM6 的 history 字段跳过这次事务
          （`@codemirror/commands` 只认这个注解与 `isolateHistory`，不认我们
          自定义的 `externalLoad`）。于是撤销栈的底就是「这一章载入完成时的
          正文」，Ctrl+Z 最多退回到那里，退不到空文档。

          比清空整个 history 更可取：清空要重建 state 或换 compartment，会顺带
          丢掉选区与滚动位置；而这里只需要让这一步不可撤销。
        */
        Transaction.addToHistory.of(false),
      ],
    });
  }, [documentKey, value]);

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: readOnlyCompartment.current.reconfigure(
        readOnlyExtensions(readOnly, ariaLabel),
      ),
    });
  }, [readOnly, ariaLabel]);

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: lineNumberCompartment.current.reconfigure(
        showLineNumbers ? lineNumbers() : [],
      ),
    });
  }, [showLineNumbers]);

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: placeholderCompartment.current.reconfigure(
        placeholder ? placeholderExt(placeholder) : [],
      ),
    });
  }, [placeholder]);

  /** 标记同步。 */
  useEffect(() => {
    const view = viewRef.current;
    if (view === null) return;
    view.dispatch({
      effects: setMarks.of(buildDecorations(marks, view.state.doc.length)),
    });
  }, [marks]);

  useImperativeHandle(ref, () => ({
    snapshot: () => {
      const view = viewRef.current;
      if (view === null) return { selectionStart: 0, selectionEnd: 0, scrollTop: 0 };
      const range = view.state.selection.main;
      return {
        selectionStart: range.from,
        selectionEnd: range.to,
        scrollTop: view.scrollDOM.scrollTop,
      };
    },
    restore: position => {
      const view = viewRef.current;
      if (view === null) return;
      // 钳到文档长度内：换章后同一份光标位置可能已经越界，
      // 越界 selection 会让 CM6 抛错。
      const limit = view.state.doc.length;
      const from = Math.min(Math.max(position.selectionStart, 0), limit);
      const to = Math.min(Math.max(position.selectionEnd, from), limit);
      view.dispatch({ selection: { anchor: from, head: to } });
      view.scrollDOM.scrollTop = position.scrollTop;
    },
    undo: () => { const view = viewRef.current; if (view) undo(view); },
    redo: () => { const view = viewRef.current; if (view) redo(view); },
    revealRange: (from, to) => {
      const view = viewRef.current;
      if (view === null) return;
      const limit = view.state.doc.length;
      if (from < 0 || to > limit || to < from) return;
      view.dispatch({
        selection: { anchor: from, head: to },
        effects: EditorView.scrollIntoView(from, { y: 'center' }),
      });
      view.focus();
    },
    insertAtCursor: text => {
      const view = viewRef.current;
      if (view === null || text === '') return;
      const range = view.state.selection.main;
      /*
       * 用 `insert` 而不是 `changes: {from, to}`：有选区时替换掉它是另一种
       * 语义（「用这条设定替换我选的文字」），而这个按钮说的是「插入」。
       * 所以从选区末尾插进去，不动已有内容。
       */
      view.dispatch({
        changes: { from: range.to, insert: text },
        // 光标落到插入内容之后，用户可以接着写。
        selection: { anchor: range.to + text.length },
        scrollIntoView: true,
      });
      view.focus();
    },
  }), []);

  return <div className="prose-surface" ref={hostRef} />;
}
