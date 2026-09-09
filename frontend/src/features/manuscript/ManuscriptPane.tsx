/**
 * 手稿区。
 *
 * ## 它是一张纸，不是一个输入框
 *
 * 改版前这里是个带边框的 textarea，上面挂着字体/字号/行距/单页宽度四个
 * 常驻控件，下面一个绿色「保存草稿」按钮，再下面一句「请先选择一章」。
 * 无章节时那四个排版控件还在——文档不存在，排版控件没有意义。
 *
 * 现在：纸浮在略深的桌面上，去边框，柔和投影；章节身份内联在纸顶；
 * 排版收进浮层；保存自动；空态在纸正中给两个按钮。
 *
 * ## 正文层从 textarea 换成 CodeMirror 6
 *
 * textarea 做不到行内标记：AI 改过的字要标红（图 1 第 5 行「血红」），
 * 而 textarea 的内容只能是一整段无格式文本。选型理由见
 * `ProseSurface.tsx` 文件头。
 *
 * 草稿不是事实：这里保存的一律是草稿，不写入正式正文，也不进 Canon
 * （最高原则 13）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { AiToolbar } from '@/features/manuscript/AiToolbar';
import { CandBar } from '@/features/manuscript/CandBar';
import { type AiCommand } from '@/features/manuscript/aiCommands';
import { DiffView } from '@/features/manuscript/DiffView';
import { GoalChecklist } from '@/features/manuscript/GoalChecklist';
import { InsertPicker } from '@/features/manuscript/InsertPicker';
import { ProseSurface, type ProseMark, type ProseSurfaceHandle } from '@/features/manuscript/ProseSurface';
import { useAutoSave, type SaveState } from '@/features/manuscript/useAutoSave';
import { countWords } from '@/features/manuscript/wordCount';
import { VersionMenu } from '@/features/manuscript/VersionMenu';
import { TypePopover } from '@/features/manuscript/TypePopover';
import { SelectionBar } from '@/features/manuscript/SelectionBar';
import { useAiCommand } from '@/hooks/useAiCommand';
import { useChapterPresence } from '@/hooks/useChapterPresence';
import type { EditorDisplay } from '@/hooks/useEditorDisplay';
import type { ProsePreferences } from '@/hooks/useProsePreferences';
import { useUnloadGuard } from '@/hooks/useUnloadGuard';
import {
  getChapter, saveChapterDraft, saveChapterDraftOnUnload, saveChapterTitle,
} from '@/services/chapterClient';
import { ApiError } from '@/services/sidecarClient';
import {
  fetchChapterDiff, fetchChapterVersions, restoreChapterVersion,
} from '@/services/chapterVersionClient';
import { fetchRevisionPatches } from '@/services/phase8Client';
import type { ChapterDiff, ChapterVersion } from '@/types/chapterVersion';
import type { RevisionPatch } from '@/types/phase8';

export interface ManuscriptSelection {
  start: number;
  end: number;
  text: string;
}

interface Props {
  /**
   * 没有项目时点「新建项目」。
   *
   * 必须与 `onCreateVolume` 分开。原先这个按钮接的是 `onCreateVolume`，
   * 而新建卷的通路要求已经选中项目——于是无项目时点它，状态变了、
   * 界面上什么都不会发生（实测确认：左右栏与纸面文本均无变化）。
   * 新用户看到的第一个动作按钮点了没反应，是最不该省这一个 prop 的地方。
   */
  onCreateProject: () => void;
  /** 没有卷时点「新建第一卷」。 */
  onCreateVolume: () => void;
  /** 有卷但没章节时点「新建章节」。 */
  onCreateChapter: () => void;
  /** 选区变化通知 AI 坞：「引用选区」要知道选了哪一段。 */
  onSelectionChange: (selection: ManuscriptSelection | null) => void;
  /** 选中即问：把选区连同意图交给 AI 坞。 */
  onAskAboutSelection: (intent: string, selection: ManuscriptSelection) => void;
  /** 项目下是否已有卷。决定空态给哪个按钮。 */
  hasVolumes: boolean;
  /**
   * 项目里已有的章节，供纸面空态的第三档用。
   *
   * 「有章节但当前没选中」原先没有自己的一档，被并进了「还没有章节」——
   * 而后者是一句假话。这一档要说清有几章，并给出一个能直接开始写的动作。
   *
   * `resume` 是「点了会打开哪一章」。取不到时给 null：拿不出具体目标就不能
   * 声称有章节可续，那一档退回「还没有章节」的常规空态。
   *
   * 省略整个字段等于「树里没有章节」。
   */
  chapterSummary?: {
    count: number;
    resume: { chapterId: string; label: string } | null;
  } | undefined;
  projectId: string;
  /**
   * 字数与保存状态上报给底部状态线。
   *
   * 状态线在外壳层，手稿在这里，两者不是父子关系——所以由手稿往上报，
   * 而不是让状态线再读一份章节内容。读第二份就会有两个字数口径。
   */
  /**
   * 排版偏好由外壳层持有。
   *
   * 提上去的原因：设置页也要改这几项，而两处各 `useProsePreferences()` 会各持
   * 一份 useState——在设置里改完，手稿不会跟着变（要等重新挂载才读到 localStorage）。
   * 那正是「改了没反应」的典型。所以状态放外壳，这里和设置页共用同一份。
   */
  prose: ProsePreferences;
  onProseChange: (next: ProsePreferences) => void;
  /**
   * 显示开关，同一个理由由外壳层持有（见上）。
   *
   * 行号原先是这个组件自己的 `useState(true)`：关掉行号、切一次章节又回来了，
   * 而且设置页「编辑器 · 显示」里改不到它。现在工具条上那个钮与设置页里的
   * 复选框写的是同一份，改完两处都变、也记住。
   */
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
  onWordsChange: (words: number) => void;
  onSaveStateChange: (info: {
    state: SaveState; savedAt: string | null; error: string | null;
  }) => void;
  /**
   * 修订记录里确认 / 拒绝补丁的次数，由外壳递增。
   *
   * 用计数器而不是布尔量：连续确认两条补丁要能各触发一次重载，
   * 布尔量在第二次时值没变，effect 不会再跑。
   *
   * 0 表示本会话还没发生过，此时不做任何事——否则挂载即会重载一次章节。
   */
  patchesChangedAt: number;
  /**
   * 必需槽位未绑定的原因。null 表示已就绪。
   *
   * 由外壳传进来而不是这里自己读 readiness：外壳已经有一份，读第二份会在
   * 刷新时刻不同时显示两种就绪状态。未绑定时 AI 工具栏的按钮要禁用并说明
   * 需要先配置，不静默失败也不回退到任何内置模型（规格 18.5、3.2）。
   */
  notReady?: string | null;
  /** AI 工具栏的「AI 检查」：打开右坞审阅。 */
  onOpenReview?: () => void;
}

/** 纸面当前显示什么。对比视图不是「另一个工作区」，是同一章的另一种看法。 */
type SheetMode = 'edit' | 'diff';

/**
 * 章节状态的中文标签。
 *
 * 六个值取自 `001_initial_schema.sql:182` chapters.status 的 CHECK 约束，
 * 与那份清单一一对应。加状态要同时改这里，否则会掉到下面的兜底分支。
 *
 * 只在**只读预览**的头条里用。编辑态那一格显示的是保存状态——正在写的时候
 * 「存上了没有」才是要随时能看到的事实（见 `.ed-tab` 那段注释）。
 */
const CHAPTER_STATUS_LABEL: Record<string, string> = {
  planned: '已规划',
  drafting: '起草中',
  reviewing: '审阅中',
  revising: '修订中',
  awaiting_confirm: '待确认',
  committed: '已提交',
};

export function ManuscriptPane({
  onCreateProject, onCreateVolume, onCreateChapter, onSelectionChange, onAskAboutSelection,
  hasVolumes, chapterSummary, projectId, prose, onProseChange, onWordsChange,
  onSaveStateChange, patchesChangedAt,
  display, onDisplayChange, notReady = null, onOpenReview,
}: Props) {
  const chapter = useChapterContext();
  const [draft, setDraft] = useState('');
  const [title, setTitle] = useState('');
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [typeOpen, setTypeOpen] = useState(false);
  const [selection, setSelection] = useState<ManuscriptSelection | null>(null);
  /** 行号取自共享的显示偏好，不再是组件内 state。 */
  const showLineNumbers = display.lineNumbers;

  /**
   * 文档身份，交给编辑面判断「这是另一份文档了」。
   *
   * 不能直接用 chapterId：读章节是异步的，切章那一刻 chapterId 已经变了
   * 而正文还是上一章的，编辑面会先采纳一次旧正文。所以由「读完一章」
   * 这个事件递增，与实际拿到的内容同步。
   *
   * 同一章重新载入（将来的整篇回滚）也走这个计数器，chapterId 没变也能
   * 触发一次采纳。
   */
  const [loadTick, setLoadTick] = useState(0);

  const [mode, setMode] = useState<SheetMode>('edit');
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [versions, setVersions] = useState<ChapterVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [versionsError, setVersionsError] = useState<string | null>(null);
  const [diffLeftVersionId, setDiffLeftVersionId] = useState<string | null>(null);
  const [diffRightKind, setDiffRightKind] = useState<'draft' | 'content'>('draft');
  const [diff, setDiff] = useState<ChapterDiff | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [patches, setPatches] = useState<RevisionPatch[]>([]);
  const [restoring, setRestoring] = useState(false);
  /** 回滚 / 补丁应用后的一句说明。与 loadError 分开：这些不是错误。 */
  const [notice, setNotice] = useState<string | null>(null);
  /**
   * 服务端草稿已被改动、但本地有未保存内容，不能自动覆盖。
   *
   * 置位时给一个手动重载按钮。静默重载会吞掉用户没存住的字，
   * 静默不重载会让下一次自动保存把服务端的改动覆盖回去——两个都不行，
   * 所以必须让用户来选。
   */
  const [staleDraft, setStaleDraft] = useState(false);

  const surfaceRef = useRef<ProseSurfaceHandle | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const draftRef = useRef('');
  /** 恢复光标要等内容渲染完；用它记住待恢复的目标章节。 */
  const pendingRecallRef = useRef<string | null>(null);
  /**
   * 这一章**载入时**的内容，只在读取/重载时写，用户打字不动它。
   *
   * 用途单一：判断「现在编辑器空了」是异常还是正常。载入时有字而此刻空了，
   * 说明内容是被删掉或撤销掉的，此时自动保存不该把空串落盘（详见
   * `useAutoSave` 的 `doSave`）。载入时本来就空则是新章节，空内容正常。
   */
  const loadedContentRef = useRef('');
  /**
   * 乐观锁的 base：读取或保存成功时服务端给的 updated_at，下次保存原样带回。
   * 对不上时后端拒绝写入（409 chapter_conflict）——说明这一章在别处
   * （另一个标签页、修订确认、AI 生成）被改过，静默覆盖会吃掉那边的字。
   */
  const baseUpdatedAtRef = useRef<string | null>(null);

  const chapterId = chapter.displayChapterId;
  const readOnly = chapter.isPreview;

  /**
   * 草稿保存（自动保存与关页保护共用的语义）。
   *
   * 撞上乐观锁冲突时置 staleDraft（横幅让用户选重载还是先不管），错误本身
   * 仍然抛给 useAutoSave 置 failed——状态线要如实说「没存上」，
   * 只弹横幅不置 failed 的话，底部还写着「已保存」，两处陈述互相打架。
   */
  const saveDraftWithBase = useCallback(async (id: string, content: string) => {
    try {
      const saved = await saveChapterDraft(id, content, baseUpdatedAtRef.current ?? undefined);
      baseUpdatedAtRef.current = saved.updated_at;
      return saved;
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === 'chapter_conflict') {
        setStaleDraft(true);
      }
      throw caught;
    }
  }, []);

  const autoSave = useAutoSave({
    chapterId,
    getContent: () => draftRef.current,
    save: saveDraftWithBase,
    disabled: readOnly,
    // 见 useAutoSave 里 doSave 的说明：载入时有正文的章节被清空是异常信号
    // （撤销撤过头了），不能把空串落盘去遮住 content。
    hadContentOnLoad: () => loadedContentRef.current !== '',
  });

  // draftRef 与 state 同步：autoSave 的 getContent 必须拿到最新内容，
  // 走 state 会抓到闭包里的旧值。
  const updateDraft = useCallback((value: string) => {
    draftRef.current = value;
    setDraft(value);
  }, []);

  /** 注册 flush：切章前 ChapterContextProvider 会调它，失败就拦住切换。 */
  useEffect(() => chapter.registerFlush(autoSave.flush), [chapter, autoSave.flush]);

  /**
   * 字数上报给状态线。
   *
   * 走 `countWords`，与后端 `count_chinese_words` 同口径（规格 29.3：排除空白
   * 与常见标点）。曾经只去空白、纸面那条还用裸 `draft.length`，同一章在界面上
   * 出现三个值（缺陷 C1）。口径的权威在后端，镜像由 `wordCount.ts` 守。
   */
  useEffect(() => {
    onWordsChange(countWords(draft));
  }, [draft, onWordsChange]);

  useEffect(() => {
    onSaveStateChange({
      state: autoSave.state,
      savedAt: autoSave.savedAt,
      error: autoSave.error,
    });
  }, [autoSave.state, autoSave.savedAt, autoSave.error, onSaveStateChange]);

  /**
   * 保存状态的 ref 镜像。
   *
   * 补丁变更那个 effect 要读「此刻有没有未保存改动」，但它不能把
   * autoSave.state 放进依赖——那样每次保存状态跳动都会重跑一次重载。
   */
  const autoSaveStateRef = useRef<SaveState>(autoSave.state);
  autoSaveStateRef.current = autoSave.state;

  /**
   * 同一章在另一个标签页打开时的在场警告（预防层；后端乐观锁是兜底）。
   * 预览态传空串：只读的纸不参与互踩，也不该吓到只是开着预览的用户。
   */
  const duplicateTab = useChapterPresence(readOnly ? '' : chapterId);

  /**
   * 关页保护（浏览器模式）：自动保存是「空闲 1.2 秒 + 失焦」触发的，
   * Ctrl+W / 关机不保证先失焦，最后一段字可能只在内存里。
   * failed 也算未落盘——失败恰恰意味着内容还没到服务端。
   */
  useUnloadGuard({
    hasPendingWork: () => !readOnly && chapterId !== ''
      && (autoSaveStateRef.current === 'dirty'
        || autoSaveStateRef.current === 'saving'
        || autoSaveStateRef.current === 'failed'),
    onLeave: () => {
      const content = draftRef.current;
      // 清空闸门与 useAutoSave.doSave 同款：载入时有字、现在空了，是撤销
      // 过头的形状，最后一搏也不能把空串写上去遮住正文。
      if (content === '' && loadedContentRef.current !== '') return;
      saveChapterDraftOnUnload(chapterId, content, baseUpdatedAtRef.current ?? undefined);
    },
  });

  /**
   * 从服务端重新读一遍章节内容，覆盖编辑器。
   *
   * 与下面「读章节」那个 effect 分开：这个是**主动重载**（回滚、补丁应用后），
   * 那个是切章。两者都要递增 loadTick，否则编辑面会把新内容当成回声忽略。
   */
  const reloadChapter = useCallback(async (): Promise<boolean> => {
    if (!chapterId) return false;
    try {
      const loaded = await getChapter(chapterId);
      const reloaded = loaded.draft_content ?? loaded.content ?? '';
      loadedContentRef.current = reloaded;
      baseUpdatedAtRef.current = loaded.updated_at;
      updateDraft(reloaded);
      setTitle(loaded.title);
      autoSave.reset();
      setLoadTick(tick => tick + 1);
      setStaleDraft(false);
      return true;
    } catch (caught) {
      setLoadError(caught instanceof Error ? caught.message : '重新读取章节失败。');
      return false;
    }
    // autoSave 的方法引用每次渲染都会变。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterId, updateDraft]);

  /** 读章节。 */
  useEffect(() => {
    let active = true;
    // 切章要把版本、对比、补丁一并清掉。留着上一章的会让用户看到
    // 「这一章有 3 处 AI 改动」而实际那是别章的。
    setMode('edit');
    setVersionsOpen(false);
    setVersions([]);
    setVersionsError(null);
    setDiff(null);
    setDiffError(null);
    setDiffLeftVersionId(null);
    setPatches([]);
    setNotice(null);
    setStaleDraft(false);
    if (!chapterId) {
      loadedContentRef.current = '';
      baseUpdatedAtRef.current = null;
      updateDraft('');
      setTitle('');
      setLoadError(null);
      autoSave.reset();
      setLoadTick(tick => tick + 1);
      return () => { active = false; };
    }
    setLoading(true);
    setLoadError(null);
    void getChapter(chapterId).then(loaded => {
      if (!active) return;
      const value = loaded.draft_content ?? loaded.content ?? '';
      loadedContentRef.current = value;
      baseUpdatedAtRef.current = loaded.updated_at;
      updateDraft(value);
      setTitle(loaded.title);
      autoSave.reset();
      // 与 updateDraft 同一批：编辑面要在拿到这一章正文的同时采纳它。
      setLoadTick(tick => tick + 1);
      pendingRecallRef.current = chapterId;
    }).catch(caught => {
      if (!active) return;
      setLoadError(caught instanceof Error ? caught.message : '读取章节失败。');
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
    // autoSave 的方法引用每次渲染都会变，放进依赖会让这个 effect 反复触发。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterId, updateDraft]);

  /**
   * 读本章的修订补丁，用于正文标红。
   *
   * 失败不打断写作：标红是辅助信息，拿不到就不标。把它做成阻塞式错误
   * 会让「补丁接口挂了」变成「这一章写不了」。
   */
  const loadPatches = useCallback(async () => {
    if (!chapterId) return;
    try {
      const result = await fetchRevisionPatches(chapterId);
      // `?? []` 不是防御性冗余：标红只是辅助信息，响应形状不对时应该
      // 「不标」而不是让整个手稿区崩掉——写作界面挂掉的代价远高于少一层标记。
      setPatches(result?.items ?? []);
    } catch {
      setPatches([]);
    }
  }, [chapterId]);

  useEffect(() => { void loadPatches(); }, [loadPatches]);

  /**
   * 修订记录里确认或拒绝了补丁之后。
   *
   * ## 为什么不能只刷新标红
   *
   * 确认补丁会让服务端**改写 draft_content**
   * （`revision_patch_service.confirm`：把 replacement_text 应用进草稿）。
   * 此刻编辑器缓冲区里还是旧文本，下一次自动保存就会把刚应用的补丁
   * 整个覆盖回去——用户看到的是「我确认了，可它又变回去了」，而且没有任何报错。
   *
   * 所以必须重载章节内容。但本地有未保存改动时不能自动重载（会吞掉那些字），
   * 此时置 staleDraft，把选择交给用户。
   */
  useEffect(() => {
    if (patchesChangedAt === 0 || !chapterId) return;
    void loadPatches();
    if (autoSaveStateRef.current === 'dirty' || autoSaveStateRef.current === 'failed') {
      setStaleDraft(true);
      return;
    }
    void reloadChapter().then(ok => {
      if (ok) setNotice('已应用修订记录里的改动，正文已重新载入。');
    });
    // reloadChapter / loadPatches 的引用随 chapterId 变化，已在依赖里。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [patchesChangedAt, chapterId]);

  /**
   * AI 命令（改写 / 扩写 / 润色）的任务生命周期。
   *
   * `onCompleted` 只重载补丁、不重载正文：这三个操作**不改 draft_content**，
   * 它们产出的是待确认的 `RevisionPatch`。正文要等用户在修订记录里逐条确认
   * 之后才变，而那条通路已经由上面那个 `patchesChangedAt` effect 管着。
   *
   * 在这里顺手重载正文会白丢用户刚打的字——他在等改写结果的这几十秒里
   * 完全可以继续写别的段落。
   */
  const aiCommand = useAiCommand({ onCompleted: () => { void loadPatches(); } });

  /**
   * 执行一个 job 类命令。
   *
   * 发起前先把草稿刷盘。理由是后端拿的是**库里那份**正文：
   * `operate_selection` 读 `draft_content or content` 并按 offset 切片。
   * 本地有未保存改动时，那份和屏幕上的不是同一份文本，切出来的
   * `selected_text` 就是别的字——而这个错误不会报，只会让改写结果对不上。
   */
  const runAiCommand = useCallback(async (command: AiCommand) => {
    if (!chapterId) return;
    /*
     * 三类 job 命令的对象不同，所以先按 id 分派再各自校验：
     * 改写类要选区，续写要光标位置，总结两者都不强求（没选区就整章）。
     *
     * 发起前一律先把草稿刷盘。后端拿的是**库里那份**正文并按 offset 切片，
     * 本地有未保存改动时那份和屏幕上的不是同一份文本，切出来的就是别的字
     * ——而这个错误不会报，只会让结果对不上。
     */
    const ok = await autoSave.flush();
    if (!ok) {
      setNotice(null);
      return;
    }

    if (command.id === 'continue') {
      /*
       * 光标位置。
       *
       * 不能只看 `selection`：那个 prop 在折叠选区（也就是「只有光标、没选中
       * 任何字」）时是 null（见 ProseSurface 的 onSelectionChange 语义），
       * 而续写最常用的场景恰恰是没有选区。所以从编辑面直接问一次。
       *
       * 有选区时接在选区末尾——用户选了一段又点续写，意思是「从这段之后接着写」。
       */
      const snapshot = surfaceRef.current?.snapshot();
      const cursor = selection?.end ?? snapshot?.selectionEnd ?? draft.length;
      await aiCommand.runContinue({ projectId, chapterId, cursorOffset: cursor });
      return;
    }
    if (command.id === 'summarize') {
      await aiCommand.runSummarize({
        projectId,
        chapterId,
        ...(selection !== null
          ? { selectionStart: selection.start, selectionEnd: selection.end }
          : {}),
      });
      return;
    }
    if (command.operation === undefined || selection === null) return;
    await aiCommand.run(command.operation, {
      projectId,
      chapterId,
      selectionStart: selection.start,
      selectionEnd: selection.end,
    });
  }, [aiCommand, autoSave, chapterId, projectId, selection, draft.length]);

  /** 正在用哪个插入选择器。null 表示没开。 */
  const [inserting, setInserting] = useState<string | null>(null);

  /**
   * 标红哪些区间。
   *
   * ## 只标 offset 与 original_text 对得上的
   *
   * `RevisionPatch` 的 offset 是生成补丁那一刻算的。用户之后在补丁前面
   * 插入或删除了字，offset 就指到别的位置了。此时若照旧标红，红色会落在
   * **完全无关的字**上——用户看不出这是坐标失效，只会以为 AI 改了那里。
   *
   * 所以判据是「该区间当前的文本是否等于 original_text」。这与后端
   * `_validate_against_text` 的判据一致（`revision_patch_service.py`），
   * 只是前端不必再算一次 sha256。
   */
  const marks = useMemo<ProseMark[]>(() => patches
    .filter(patch => patch.status === 'pending')
    .filter(patch => draft.slice(patch.start_offset, patch.end_offset) === patch.original_text)
    .map(patch => ({
      id: patch.patch_id,
      from: patch.start_offset,
      to: patch.end_offset,
      kind: 'pending' as const,
      title: patch.reason,
    })), [patches, draft]);

  /** offset 已失效的 pending 补丁条数。要说出来，不能静默少标几处。 */
  const driftedPatchCount = useMemo(() => patches.filter(patch =>
    patch.status === 'pending'
    && draft.slice(patch.start_offset, patch.end_offset) !== patch.original_text,
  ).length, [patches, draft]);

  /** 恢复该章的光标与滚动位置。 */
  useEffect(() => {
    const target = pendingRecallRef.current;
    if (target === null || loading) return;
    pendingRecallRef.current = null;
    const cursor = chapter.recallCursor(target);
    if (cursor === null) return;
    surfaceRef.current?.restore(cursor);
  }, [chapter, loading, draft]);

  /** 离开这一章之前记下位置。 */
  useEffect(() => {
    const id = chapterId;
    if (!id) return;
    return () => {
      const snapshot = surfaceRef.current?.snapshot();
      chapter.rememberCursor(id, snapshot ?? {
        selectionStart: 0, selectionEnd: 0, scrollTop: 0,
      });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterId]);

  /** Ctrl+S 保留给肌肉记忆。不阻止浏览器默认之外的任何东西。 */
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        void autoSave.flush();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [autoSave]);

  const pushSelection = useCallback((next: ManuscriptSelection | null) => {
    setSelection(next);
    onSelectionChange(next);
  }, [onSelectionChange]);

  async function commitTitle() {
    const next = title.trim();
    const identity = chapter.context?.identity;
    if (!chapterId || readOnly || !identity || next === '' || next === identity.title) return;
    try {
      await saveChapterTitle(chapterId, next);
      await chapter.refresh();
    } catch (caught) {
      // 标题保存失败要说出来，但不回滚输入框：用户刚打的字不能丢。
      setLoadError(caught instanceof Error ? caught.message : '保存章节标题失败。');
    }
  }

  const loadVersions = useCallback(async () => {
    if (!chapterId) return;
    setVersionsLoading(true);
    setVersionsError(null);
    try {
      setVersions(await fetchChapterVersions(chapterId));
    } catch (caught) {
      setVersionsError(caught instanceof Error ? caught.message : '读取版本列表失败。');
    } finally {
      setVersionsLoading(false);
    }
  }, [chapterId]);

  function openVersions() {
    if (versionsOpen) { setVersionsOpen(false); return; }
    setVersionsOpen(true);
    void loadVersions();
  }

  const loadDiff = useCallback(async (versionId: string, rightKind: 'draft' | 'content') => {
    if (!chapterId) return;
    setDiffError(null);
    try {
      setDiff(await fetchChapterDiff(
        chapterId,
        { kind: 'version', version_id: versionId },
        { kind: rightKind },
      ));
    } catch (caught) {
      setDiff(null);
      setDiffError(caught instanceof Error ? caught.message : '比对版本失败。');
    }
  }, [chapterId]);

  async function startCompare(versionId: string) {
    // 先把待保存内容落盘，否则「和当前草稿比」比的是服务端的旧草稿，
    // 而用户看着自己刚打的字，会觉得 diff 算错了。
    const saved = await autoSave.flush();
    if (!saved) {
      setVersionsOpen(false);
      setLoadError('草稿还没保存成功，先解决保存问题再比对，否则比的是旧草稿。');
      return;
    }
    setVersionsOpen(false);
    setDiffLeftVersionId(versionId);
    setMode('diff');
    await loadDiff(versionId, diffRightKind);
  }

  async function changeRightKind(kind: 'draft' | 'content') {
    setDiffRightKind(kind);
    if (diffLeftVersionId !== null) await loadDiff(diffLeftVersionId, kind);
  }

  /**
   * 回滚到某个历史版本。用户已在版本菜单里确认过。
   *
   * 先 flush：服务端要拿当前草稿去留快照，没落盘的字它看不见，
   * 那些字就会真的丢掉——这正是回滚最危险的地方。flush 失败就整个中止。
   */
  async function restore(versionId: string) {
    if (!chapterId || restoring) return;
    setRestoring(true);
    setLoadError(null);
    setNotice(null);
    try {
      const saved = await autoSave.flush();
      if (!saved) {
        setLoadError('草稿没保存成功，已取消回滚——否则没存住的内容会真的丢掉。');
        return;
      }
      const result = await restoreChapterVersion(chapterId, versionId);
      // 回滚也是一次载入：基线要换成回滚后的内容，否则清空保护会拿旧基线判断。
      loadedContentRef.current = result.content;
      updateDraft(result.content);
      autoSave.reset();
      // 换文档身份，编辑面才会采纳这份内容（见 ProseSurface 的 documentKey）。
      setLoadTick(tick => tick + 1);
      setVersionsOpen(false);
      setMode('edit');
      setNotice(result.message);
      // 版本列表变了（多了一条快照），重取一次，否则工具栏上的 vN 是旧的。
      await loadVersions();
      await loadPatches();
    } catch (caught) {
      setLoadError(caught instanceof Error ? caught.message : '回滚失败，编辑器内容未改动。');
    } finally {
      setRestoring(false);
    }
  }

  const identity = chapter.context?.identity ?? null;
  const leftVersion = versions.find(item => item.version_id === diffLeftVersionId) ?? null;

  return <div className="manuscript" ref={scrollRef} style={{ position: 'relative' }}>
    {/*
      章节头条（设计稿 `.ed-tab`）：当前是哪一章、什么状态、存到什么时候。
      常驻在手稿区顶部，与正文一起滚出去是不行的——「有没有存上」这个问题
      用户在写的过程中随时会问，答案必须一直在视线里。
    */}
    {chapterId !== '' && <MkScope><div className="ed-tab">
      <span>{identity
        ? `第 ${identity.chapter_number} 章 ${title || '未命名'}`
        : title || '未命名章节'}</span>
      {readOnly
        ? <span className="tag">只读</span>
        : <span className="tag purple">创作中</span>}
      {/*
        只读预览这一格不谈保存，因为没有可保存的东西。

        预览态 `disabled: readOnly` 关掉了自动保存，于是 `savedAt` 恒为 null，
        下面那条三元链永远落到最后一档「尚未保存」——而库里这一章有正文，
        这句话是假的，同时底部状态线还在说「与已保存内容一致」，两处互相矛盾。

        换成章节状态：只读时用户真正想知道的是「这一章走到哪一步了」。
        状态取自已经在手上的聚合上下文，不额外发请求。
      */}
      <span className="sp hint">
        {readOnly
          ? (identity === null
              ? '只读预览'
              : CHAPTER_STATUS_LABEL[identity.status] ?? identity.status)
          : autoSave.state === 'saving' ? '保存中…'
          : autoSave.state === 'failed' ? '未保存'
          : autoSave.savedAt !== null ? `自动保存 ${autoSave.savedAt}`
          : '尚未保存'}
      </span>

      {/*
        排版入口收进这一行，不再浮在手稿区右上角。

        原先它是 `position: absolute; top: 8px; right: 12px`，而保存状态靠
        `.sp{margin-left:auto}` 也贴右上——实测两者水平重叠 24px，按钮正好压住
        「自动保存 hh:mm」的后半截。同时它作为绝对定位子元素会随内容滚走，
        而上面那条头已经 sticky 常驻了，两者会脱节。

        放进头条后位置由 flex 决定，不需要任何魔数（与 AI 坞的 ⋯ 菜单同一条
        教训：`top: 68` 那种对齐一改栏高就错位）。

        `.mk button{border:0}` 会剥掉 `.btn-icon` 那层透明边框——实测尺寸与
        观感不变（左栏树里那两个图标钮本来就在 mk 内），所以不补样式。
      */}
      <span className="type-anchor">
        <button
          type="button"
          className="btn-icon"
          aria-label="排版设置"
          aria-expanded={typeOpen}
          onClick={() => setTypeOpen(!typeOpen)}
        >Aa</button>

        {typeOpen && <TypePopover
          preferences={prose}
          onChange={onProseChange}
          onClose={() => setTypeOpen(false)}
        />}
      </span>
    </div></MkScope>}

    <div className="manuscript-scroll">
      <div
        className={`sheet ${readOnly ? 'is-preview' : ''}`}
        style={{
          ['--prose-font' as string]: prose.font,
          ['--prose-font-size' as string]: `${prose.fontSize}px`,
          ['--prose-line-height' as string]: String(prose.lineHeight),
          ['--prose-page-width' as string]: `${prose.pageWidth}px`,
        }}
      >
        {readOnly && <div className="sheet-preview-bar">
          <span>预览中 · 第 {identity?.volume_number ?? '—'} 卷第 {identity?.chapter_number ?? '—'} 章</span>
          <button type="button" onClick={() => void chapter.open(chapterId)}>开始编辑</button>
          <button type="button" onClick={chapter.cancelPreview}>退出预览</button>
        </div>}

        {loadError !== null && <p className="op-error" role="alert">{loadError}</p>}

        {/*
          同一章开在多个标签页里（预防层，配合后端乐观锁的兜底）。
          只警告不锁编辑：探测靠广播，可能有假阳性残留（对端崩溃没来得及
          说再见），锁住纸面的代价高于让用户自己确认。
        */}
        {duplicateTab && <div className="sheet-stale-bar" role="alert">
          <span>
            这一章正同时在另一个窗口或标签页里打开。两边同时编辑会互相覆盖——
            请只保留一处编辑，另一处关掉或切去别的章。
          </span>
        </div>}

        {/*
          服务端草稿变了但本地有未保存改动。两条路都会丢东西，所以让用户选：
          自动重载吞掉他没存住的字，不重载则下一次自动保存会把服务端的改动
          覆盖回去（带乐观锁时表现为保存一直 409）。
        */}
        {staleDraft && <div className="sheet-stale-bar" role="alert">
          <span>
            服务端的这一章刚被别处更新过（修订确认、AI 生成或另一个标签页），
            而你这里还有未保存的内容。重新载入会用服务端那份覆盖当前内容。
          </span>
          <button type="button" onClick={() => void reloadChapter()}>重新载入</button>
          <button type="button" onClick={() => setStaleDraft(false)}>先不管</button>
        </div>}

        {notice !== null && <p className="sheet-notice" role="status">{notice}</p>}

        {chapterId === ''
          ? <EmptySheet
              hasProject={projectId !== ''}
              hasVolumes={hasVolumes}
              chapterSummary={chapterSummary}
              onCreateProject={onCreateProject}
              onCreateVolume={onCreateVolume}
              onCreateChapter={onCreateChapter}
              /* 打开哪一章由这一层决定，Provider 已经在手上，不用再加回调。 */
              onResume={id => { void chapter.open(id); }}
            />
          : <>
              <p className="sheet-eyebrow">
                {identity
                  ? `第 ${identity.volume_number} 卷 · 第 ${identity.chapter_number} 章`
                  : '　'}
              </p>
              <input
                className="sheet-title"
                aria-label="章节标题"
                value={title}
                disabled={readOnly || loading}
                placeholder="给这一章起个标题"
                onChange={event => setTitle(event.target.value)}
                onBlur={() => void commitTitle()}
                onKeyDown={event => { if (event.key === 'Enter') void commitTitle(); }}
              />

              {/*
                章节信息条（设计稿 `.chapter-meta`）：当前字数常驻在标题下。
                「预计字数 / 预计时长」不做——后端没有这两个数据源，
                编一个出来会被当成计划值。只显示真有的那个。
              */}
              <p className="sheet-meta">
                <span>当前字数 {countWords(draft).toLocaleString('zh-CN')}</span>
                {readOnly && <span className="sheet-meta-flag">只读</span>}
              </p>

              {/*
                章节目标清单（设计稿 `.chapter-goals`），挂在标题与字数下面、
                正文工具栏上面。默认收起——纸是用来写字的，这块不该常占地方。

                只挂这一处。曾经在编辑态分支里又挂了一次，纸上就会叠两行
                「章节目标」，折叠标题点哪一个都不清楚。对比视图也要看见
                这一章要交代什么，所以放在 mode 分支外面。

                可以在「设置 · 编辑器 · 显示」里关掉。
              */}
              {display.goal && <GoalChecklist chapterId={chapterId} readOnly={readOnly} />}

              {mode === 'diff'
                ? (diff !== null
                    ? <DiffView
                        diff={diff}
                        leftVersion={leftVersion}
                        rightKind={diffRightKind}
                        onRightKindChange={kind => void changeRightKind(kind)}
                        onBack={() => setMode('edit')}
                      />
                    /*
                      比对未就绪时只给这一条，不再渲染编辑器。
                      两者同屏会让用户以为下面那份正文就是比对结果的一侧。
                    */
                    : <div className="diff-view">
                        <div className="diff-bar">
                          <button type="button" onClick={() => setMode('edit')}>← 回到编辑</button>
                        </div>
                        {diffError !== null
                          ? <p className="op-error" role="alert">{diffError}</p>
                          : <p className="helper" role="status">正在比对……</p>}
                      </div>)
                : <>
                    <SheetToolbar
                      versionsOpen={versionsOpen}
                      latestVersion={versions[0] ?? null}
                      showLineNumbers={showLineNumbers}
                      readOnly={readOnly}
                      /*
                        关掉「AI 修改标记」时这里传 0，于是工具条上那个
                        「跳到下一处改动」的入口一并消失。只藏高亮、留着跳转钮
                        会更糟：点了会跳到一处看不见的改动上。
                      */
                      pendingMarkCount={display.aiMarks ? marks.length : 0}
                      driftedPatchCount={driftedPatchCount}
                      onToggleVersions={openVersions}
                      onToggleLineNumbers={() => onDisplayChange('lineNumbers')}
                      onUndo={() => surfaceRef.current?.undo()}
                      onRedo={() => surfaceRef.current?.redo()}
                      onJumpToMark={() => {
                        const first = marks[0];
                        if (first) surfaceRef.current?.revealRange(first.from, first.to);
                      }}
                    />

                    {/*
                      AI 工具栏。与选区浮动栏共用同一张命令表（aiCommands.ts），
                      所以「改写」在两处点下去得到的是同一个东西——改版前这两处
                      通路不同，是这一块要修的主要缺陷。
                    */}
                    <AiToolbar
                      hasChapter={chapterId !== ''}
                      hasSelection={selection !== null}
                      readOnly={readOnly}
                      running={aiCommand.running}
                      notReady={notReady}
                      onRunJob={command => runAiCommand(command)}
                      onInsert={command => setInserting(command.id)}
                      onOpenPanel={() => onOpenReview?.()}
                    />

                    {/*
                      候选条（设计稿 `.cand-bar`）。本章有活跃生成任务且已产出
                      候选时出现，否则整条不渲染。数据流与暂缓解除的理由见
                      CandBar.tsx 文件头。
                    */}
                    <CandBar
                      projectId={projectId}
                      chapterId={chapterId}
                      readOnly={readOnly}
                      /*
                        生成跑完时重载：后端在人审批准后把定稿写进
                        `chapters.draft_content`，而这一条在任务离开活跃状态的
                        同一刻就整条卸掉，中栏那边没有任何东西通知它库里变了。
                        不重载的话用户看到进度走完、候选条消失、纸面全白。

                        编辑器里有未保存改动时不覆盖：那是用户自己的字。
                      */
                      onJobFinished={() => {
                        if (autoSaveStateRef.current === 'dirty'
                          || autoSaveStateRef.current === 'failed') {
                          setStaleDraft(true);
                          return;
                        }
                        void reloadChapter().then(ok => {
                          if (ok) setNotice('生成已完成，正文已载入。');
                        });
                      }}
                    />

                    {/* 任务进度与取消（规格 18.6）。失败时错误原文不折叠。 */}
                    {/*
                      这条里的三个钮**刻意留在 `.btn-sm`**，没跟着全局统一到 `.btn` 那套：
                      条底是 `--sheet-accent-soft`，属纸面色板，而纸面的紫
                      (`--sheet-accent` #6b3fe8) 是对纸底 #faf9f6 单独实算过的，
                      与界面档不是一个值。转过去得先补一层 `.ai-run .btn` 的纸面覆盖
                      并重算对比度；三个钮本身同为 22px，这一条内部是齐的。
                    */}
                    {(aiCommand.running || aiCommand.error !== null
                      || aiCommand.notice !== null) && <div className="ai-run">
                      {aiCommand.running && <>
                        <span className="dot dot-busy is-live" aria-hidden="true" />
                        <span className="ai-run-note" role="status">
                          {aiCommand.job?.progress_note ?? '正在请求模型…'}
                        </span>
                        <button
                          type="button"
                          className="btn-sm"
                          onClick={() => void aiCommand.cancel()}
                        >取消</button>
                      </>}
                      {aiCommand.error !== null && <>
                        <span className="ai-run-error" role="alert">{aiCommand.error}</span>
                        <button type="button" className="btn-sm" onClick={aiCommand.dismiss}>
                          知道了
                        </button>
                      </>}
                      {aiCommand.notice !== null && !aiCommand.running && <>
                        <span className="ai-run-note" role="status">{aiCommand.notice}</span>
                        <button type="button" className="btn-sm" onClick={aiCommand.dismiss}>
                          知道了
                        </button>
                      </>}
                    </div>}

                    {/*
                      总结结果。
                      只显示不落库——`chapters.summary` 是已提交正文的派生物，
                      而这里总结的是草稿（最高原则 13：草稿不是事实）。
                      所以要明确告诉用户它不会被保存，否则他会以为章节摘要已经
                      更新了，而下一次提交后闭环会用另一份覆盖它。
                    */}
                    {aiCommand.summary !== null && <div
                      className="ai-summary"
                      role="group"
                      aria-label="总结结果"
                    >
                      <div className="ai-summary-head">
                        <span className="ai-summary-title">
                          总结 · {aiCommand.summary.covered_chars.toLocaleString('zh-CN')} 字
                        </span>
                        <button
                          type="button"
                          className="btn-icon"
                          aria-label="关闭总结"
                          onClick={aiCommand.dismissSummary}
                        >×</button>
                      </div>
                      <p className="ai-summary-text">{aiCommand.summary.summary}</p>
                      {aiCommand.summary.key_points.length > 0 && <ul className="ai-summary-points">
                        {aiCommand.summary.key_points.map((point, index) => (
                          <li key={index}>{point}</li>
                        ))}
                      </ul>}
                      <p className="ai-summary-note">
                        这份摘要只显示在这里，不会写进章节摘要——它总结的是草稿，
                        而章节摘要是已提交正文的派生物。要留存请自己复制。
                      </p>
                    </div>}

                    {/*
                      插入设定 / 插入伏笔的选择器。
                      不调模型、不产生任务，所以也不走 diff 确认。
                    */}
                    {inserting !== null && <InsertPicker
                      commandId={inserting}
                      projectId={projectId}
                      onClose={() => setInserting(null)}
                      onInsert={text => {
                        surfaceRef.current?.insertAtCursor(text);
                        setInserting(null);
                        autoSave.markDirty();
                      }}
                    />}

                    {versionsOpen && <VersionMenu
                      versions={versions}
                      loading={versionsLoading}
                      error={versionsError}
                      onCompare={id => void startCompare(id)}
                      onRestore={id => void restore(id)}
                      restoring={restoring}
                      onClose={() => setVersionsOpen(false)}
                      onRetry={() => void loadVersions()}
                    />}

                    <ProseSurface
                      ref={surfaceRef}
                      value={draft}
                      documentKey={`${chapterId}:${loadTick}`}
                      readOnly={readOnly || loading}
                      ariaLabel="章节草稿"
                      placeholder={loading ? '' : '在这里写这一章。'}
                      showLineNumbers={showLineNumbers}
                      /* 关掉显示开关时不下发标记，正文里就没有高亮。 */
                      marks={display.aiMarks ? marks : []}
                      onChange={next => { updateDraft(next); autoSave.markDirty(); }}
                      onBlur={() => { void autoSave.flush(); }}
                      onSelectionChange={pushSelection}
                    />

                    <ChapterNav />
                  </>}
            </>}
      </div>
    </div>

    {selection !== null && !readOnly && mode === 'edit' && <SelectionBar
      onRunCommand={command => void runAiCommand(command)}
      onAsk={intent => onAskAboutSelection(intent, selection)}
      running={aiCommand.running}
      notReady={notReady}
    />}
  </div>;
}

/**
 * 纸顶那一行控件。
 *
 * 图 1 的工具栏有 AI 续写/扩写/润色等一排按钮，那些属于生成通路，
 * 这里只放与「这份文档本身」有关的：版本、撤销重做、行号。
 *
 * ## 「生成动作不放这里」这条已经改了
 *
 * 原先这行注释写的是「生成动作在 AI 坞与章节向导里，放两处会出现两条不同的
 * 触发路径」。那个担心是对的，但结论反了——实际发生的是：选区浮动栏那四个
 * 按钮走对话通路，而 `/api/selection/*` 三个真端点**前端零调用**，于是
 * 「改写」在界面上出现两次而结果不同。
 *
 * 现在生成动作在下面那个 `AiToolbar` 里，与选区浮动栏共用同一张命令表
 * （`aiCommands.ts`）。两个界面、一条通路——这才是那条担心的正确解法。
 */
function SheetToolbar({
  versionsOpen, latestVersion, showLineNumbers, readOnly,
  pendingMarkCount, driftedPatchCount,
  onToggleVersions, onToggleLineNumbers, onUndo, onRedo, onJumpToMark,
}: {
  versionsOpen: boolean;
  latestVersion: ChapterVersion | null;
  showLineNumbers: boolean;
  readOnly: boolean;
  pendingMarkCount: number;
  driftedPatchCount: number;
  onToggleVersions: () => void;
  onToggleLineNumbers: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onJumpToMark: () => void;
}) {
  return <div className="sheet-toolbar">
    <button
      type="button"
      aria-expanded={versionsOpen}
      onClick={onToggleVersions}
    >
      {/*
        没读过版本列表时按钮上不写 vN。写「v1」会在这一章其实有 5 版时
        撒谎，而列表还没拉回来时前端并不知道有几版。
      */}
      版本{latestVersion !== null ? ` v${latestVersion.version_number}` : ''} ▾
    </button>

    {/* 只读态没有可撤销的东西，两个按钮直接不渲染而不是置灰。 */}
    {!readOnly && <>
      <button type="button" onClick={onUndo} title="撤销（Ctrl+Z）">撤销</button>
      {/*
        标 Ctrl+Y 而不是 Ctrl+Shift+Z：CodeMirror 的 historyKeymap 里
        `Ctrl-Shift-z` 只绑给 Linux，Windows 走的是 `Mod-y`。在 Windows 上按
        Ctrl+Shift+Z 毫无反应，而用户会因此以为撤销不可逆——正是这个误解让人
        接着去连按 Ctrl+Z 找回内容，把事情变得更糟。
      */}
      <button type="button" onClick={onRedo} title="重做（Ctrl+Y）">重做</button>
    </>}

    <button
      type="button"
      aria-pressed={showLineNumbers}
      onClick={onToggleLineNumbers}
    >行号</button>

    <span style={{ flex: 1 }} />

    {pendingMarkCount > 0 && <button
      type="button"
      className="mark-jump"
      onClick={onJumpToMark}
    >{pendingMarkCount} 处待确认改动</button>}

    {/*
      失效的补丁必须说出来。静默少标几处，用户会以为 AI 只改了标出来的那些。
    */}
    {driftedPatchCount > 0 && <span
      className="mark-drift"
      title="正文改动后这些补丁的位置已对不上，不能标在正文里。可在修订记录中重新生成。"
    >{driftedPatchCount} 处位置已失效</span>}
  </div>;
}

/**
 * 纸内空态。
 *
 * 给动作而不是指路。改版前写「请先在左栏卷章树选择一章」——
 * 那是让用户去看另一个面板，而不是让他能在这里做点什么。
 */
function EmptySheet({
  hasProject, hasVolumes, chapterSummary,
  onCreateProject, onCreateVolume, onCreateChapter, onResume,
}: {
  hasProject: boolean;
  hasVolumes: boolean;
  chapterSummary?: {
    count: number;
    resume: { chapterId: string; label: string } | null;
  } | undefined;
  onCreateProject: () => void;
  onCreateVolume: () => void;
  onCreateChapter: () => void;
  onResume: (chapterId: string) => void;
}) {
  if (!hasProject) {
    return <div className="sheet-empty">
      <span className="empty-mark" aria-hidden="true">□</span>
      <strong>还没有项目</strong>
      <p>一个项目是一部小说。新建之后就能开始写第一章。</p>
      <div className="empty-actions">
        {/* 接 onCreateProject 而不是 onCreateVolume：见 Props 里那段说明。 */}
        {/* 纸面空态的钮统一到 `.btn` 那套；配色仍由 manuscript.css 的
            `.sheet-empty .empty-actions` 两条覆盖成纸面色板。 */}
        <button type="button" className="btn primary small" onClick={onCreateProject}>
          新建项目
        </button>
      </div>
    </div>;
  }
  /*
    有章节、只是当前没选中。

    这一档原先不存在，于是「未选中」被并进了「不存在」，纸面在一个有章节的
    项目里说「还没有章节」。而这是**稳定态**：切项目会主动清空章节选择
    （TopBar / DesktopShell / useNovelTree 三处刻意为之，理由是上个项目的章节
    留着会让手稿继续显示别的项目的正文），而卷章树加载完不会自动选中任何一章。
    所以它会一直显示，直到用户自己去左栏点一章。

    按现有原则「给动作而不是指路」，这里给的是直接开始写，而不是让用户回左栏找。
    按钮名写成它实际会打开的那一章——写成「打开最近编辑的一章」而实际打开的是
    别的章，等于用一句新的假话替换旧的假话。

    `resume` 为 null 时不进这一档：拿不出具体目标就不能声称有章节可续。
  */
  const resume = chapterSummary?.resume ?? null;
  if (chapterSummary !== undefined && chapterSummary.count > 0 && resume !== null) {
    return <div className="sheet-empty">
      <span className="empty-mark" aria-hidden="true">□</span>
      <strong>选一章开始写</strong>
      <p>这个项目有 {chapterSummary.count} 章，当前没有打开任何一章。</p>
      <div className="empty-actions">
        <button
          type="button"
          className="btn primary small"
          onClick={() => onResume(resume.chapterId)}
        >继续写 {resume.label}</button>
        {hasVolumes && <button type="button" className="btn small" onClick={onCreateChapter}>
          新建章节
        </button>}
      </div>
    </div>;
  }

  return <div className="sheet-empty">
    <span className="empty-mark" aria-hidden="true">□</span>
    <strong>还没有章节</strong>
    <p>{hasVolumes ? '这个项目已经有卷了，加一章就能开始写。' : '先建一卷，再往里加章节。'}</p>
    <div className="empty-actions">
      {hasVolumes
        ? <button type="button" className="btn primary small" onClick={onCreateChapter}>新建章节</button>
        : <button type="button" className="btn primary small" onClick={onCreateVolume}>新建第一卷</button>}
      {hasVolumes && <button type="button" className="btn small" onClick={onCreateVolume}>新建卷</button>}
    </div>
  </div>;
}

/** 纸底的上一章 / 下一章。写完一章直接往下走，不用回左栏找。 */
function ChapterNav() {
  const chapter = useChapterContext();
  const context = chapter.context;
  if (context === null) return null;
  const { previous, next } = context;
  if (previous === null && next === null) return null;

  return <nav className="sheet-nav" aria-label="章节导航">
    {previous !== null
      ? <button type="button" onClick={() => void chapter.open(previous.chapter_id)}>
          ← 第 {previous.chapter_number} 章 {previous.title}
        </button>
      : <span />}
    {next !== null
      ? <button type="button" onClick={() => void chapter.open(next.chapter_id)}>
          第 {next.chapter_number} 章 {next.title} →
        </button>
      : <span />}
  </nav>;
}
