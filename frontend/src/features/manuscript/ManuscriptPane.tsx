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

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { AiToolbar } from '@/features/manuscript/AiToolbar';
import type { OperationReadiness } from '@/types/models';
import { StyleDiagnosisPanel } from '@/features/manuscript/StyleDiagnosisPanel';
import { CandBar } from '@/features/manuscript/CandBar';
import { type AiCommand } from '@/features/manuscript/aiCommands';
import { DiffView } from '@/features/manuscript/DiffView';
import { ChapterTargetWords } from '@/features/manuscript/ChapterTargetWords';
import { GoalChecklist } from '@/features/manuscript/GoalChecklist';
import { InsertPicker } from '@/features/manuscript/InsertPicker';
import { ProseSurface, type ProseMark, type ProseSurfaceHandle } from '@/features/manuscript/ProseSurface';
import { useAutoSave, type SaveState } from '@/features/manuscript/useAutoSave';
import { saveStatusText } from '@/features/manuscript/saveStatusText';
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
import { getWorkflowState } from '@/services/wizardClient';
import { locateFinding, locatePassage, type FindingLocationRequest, type PassageLocationRequest } from '@/features/inspector/findingLocation';
import type { ChapterDiff, ChapterVersion } from '@/types/chapterVersion';
import type { RevisionPatch } from '@/types/phase8';
import { codePointRangeToUtf16, utf16ToCodePointOffset } from '@/utils/textOffsets';

export interface ManuscriptSelection {
  /** Python Unicode 码点，供 API 使用；编辑器原生坐标只在 ProseSurface 内保留。 */
  start: number;
  end: number;
  text: string;
  chapterId?: string;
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
  consented?: boolean;
  operationReadiness?: Record<string, OperationReadiness> | null;
  workspaceLocked?: boolean;
  /** AI 工具栏的「AI 检查」：打开右坞审阅。 */
  onOpenReview?: () => void;
  onOpenPatches?: () => void;
  onOpenWizard?: () => void;
  onOpenWorkflow?: ((jobId: string) => void) | undefined;
  findingLocation?: FindingLocationRequest | null;
  passageLocation?: PassageLocationRequest | null;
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
  display, onDisplayChange, workspaceLocked = false, notReady = null, consented = false, operationReadiness, onOpenReview, onOpenPatches, onOpenWizard, onOpenWorkflow, findingLocation = null, passageLocation = null,
}: Props) {
  const chapter = useChapterContext();
  const [draft, setDraft] = useState('');
  const [title, setTitle] = useState('');
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  /**
   * 这一章的正文**没读出来**。与 `loadError` 分开：那个还承载标题保存失败、
   * 回滚失败这些「读到了但别的事没成」的错误，用它当只读判据会把
   * 「改标题失败」也变成「不能写正文」。
   *
   * 置位时纸面只读且清空。留着上一章的正文更糟：它会挂在新章的身份下接受
   * 输入，而后端的 `expected_updated_at` 是可选的——首次打开就读失败时
   * 本地没有 base，保存不带 base 就不启乐观锁，那些字会直接覆盖掉这一章
   * 真实的 draft_content。
   */
  const [loadFailed, setLoadFailed] = useState(false);
  /** 重试计数。递增即重跑读章节 effect。 */
  const [loadAttempt, setLoadAttempt] = useState(0);
  /**
   * 缓冲区里这份内容属于哪一章。只在读取/重载/清空时写，用户打字不动它。
   *
   * 存在的理由是时序：`setLoading(true)` 写在 effect 体里，而 effect 在渲染
   * 提交之后才跑。于是切章后必然有一帧「章号已经是新的、loading 还是 false、
   * 缓冲区还是上一章的内容」——那一帧纸面可写且内容不对，这时打的字会在载入
   * 落地时被 documentKey 重建掉，用户看到的是「刚写的一句话凭空消失」。
   *
   * 有了它，「这份内容还不是这一章的」在渲染期就能算出来，不必等 effect 补状态。
   */
  const [bufferChapterId, setBufferChapterId] = useState('');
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
  const [locationMessage, setLocationMessage] = useState<string | null>(null);
  const locatedRequestRef = useRef<FindingLocationRequest | null>(null);
  /**
   * 服务端草稿已被改动、但本地有未保存内容，不能自动覆盖。
   *
   * 置位时给一个手动重载按钮。静默重载会吞掉用户没存住的字，
   * 静默不重载会让下一次自动保存把服务端的改动覆盖回去——两个都不行，
   * 所以必须让用户来选。
   */
  const [staleDraft, setStaleDraft] = useState(false);

  /**
   * 被预览那一章的只读快照。
   *
   * 独立于 `draft` / `title` / `loadedContentRef` / `baseUpdatedAtRef`：
   * 预览只是「临时把纸换成只读的另一章」，不该碰编辑器手上的任何东西
   * （那正是 09-08 评审第 2 条那个丢字缺陷）。所以另开一份状态，
   * 退出预览时整份丢掉即可，不必回滚什么。
   *
   * `chapterId` 一并存着：请求是异步的，回来时用户可能已经换了预览目标
   * 或退出了预览，对不上就不采纳（异步竞态的判据，与 loadTick 同一类）。
   */
  const [previewDoc, setPreviewDoc] = useState<{
    chapterId: string; content: string; title: string;
  } | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  /** 预览读取失败的中文原因。与 loadError 分开：那条属于编辑中那一章。 */
  const [previewError, setPreviewError] = useState<string | null>(null);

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
  /**
   * 当前编辑章的 ref 镜像。
   *
   * 章节切换不会卸载手稿组件；旧章节的保存/重载请求可能在新章载入后才
   * 返回。异步回调不能只相信它创建时捕获的 id，否则迟到结果会把旧正文、
   * 标题或乐观锁基线写进新章。
   */
  const editChapterIdRef = useRef(chapter.activeChapterId);
  editChapterIdRef.current = chapter.activeChapterId;
  /** 主动重载的序号，同一章连续重载时也只接受最后一次结果。 */
  const reloadIntentRef = useRef(0);
  /** 补丁读取序号；切章或重复刷新时只接受当前章最后一次请求。 */
  const patchLoadIntentRef = useRef(0);
  /**
   * 回滚序号。
   *
   * `restoring` 只挡住重复点回滚，挡不住卷章树换章：回滚请求在飞的那几百毫秒里
   * 切走，迟到的响应会把旧章的历史正文写进新章的缓冲区，而此时基线是新章的
   * 合法值，乐观锁拦不住——下一个键击就把旧稿存进新章的 draft_content。
   */
  const restoreIntentRef = useRef(0);
  /** 已消费过的补丁变更 tick。切章不算变更，见下面那个 effect 的说明。 */
  const seenPatchTickRef = useRef(patchesChangedAt);

  /*
   * 两个章节身份，刻意分开。合成一个是 09-08 评审第 2 条那个丢字缺陷的根。
   *
   * `editChapterId`   编辑器**拥有**的那一章：草稿缓冲、自动保存、关页保护、
   *                   在场探测、标题、版本、补丁、AI 命令、光标记忆全跟它。
   * `displayChapterId` 纸上**显示**的那一章：预览时是被预览的那一章。
   *
   * 曾经两者都取 `displayChapterId`，于是单击预览（卷章树里最高频的操作）
   * 会把整套编辑机制搬到别章上：读章节 effect 跑一遍覆盖缓冲区、
   * `autoSave.reset()` 清掉待触发的定时器。自动保存要空闲 1.2 秒才动，
   * 所以「敲几个字、顺手点一下别章」就会丢——那几个字既没进库也不在内存，
   * 退出预览后刷新也回不来。
   *
   * 现在预览只换纸，不碰编辑器：被预览那一章的正文进 `previewDoc`（另一份
   * 只读状态），编辑中那一章的草稿、脏标记、定时器全部原样留着，
   * 预览期间自动保存照常落盘。
   */
  const editChapterId = chapter.activeChapterId;
  const displayChapterId = chapter.displayChapterId;
  const readOnly = chapter.isPreview;

  /*
   * 纸面这一侧的取值：预览态取只读快照，编辑态取草稿。
   *
   * 集中在这里而不是散在 JSX 里各写一遍三元：纸上的内容、标题、字数、
   * 载入态必须同时来自同一章，混着取会造出「预览章的章号配编辑章的标题」
   * 这种自相矛盾的一行——本仓库已经为这类事故付过一次代价（首页那条
   * 「最近活动 未记录」与标记里的时间互相打脸）。
   *
   * 预览快照还没回来时纸面为空且只读，不回落到草稿：把编辑中那一章的正文
   * 摆在「预览中 · 第 N 章」的标题下，比空白危险得多。
   */
  const previewReady = previewDoc !== null && previewDoc.chapterId === displayChapterId;
  /**
   * 缓冲区里还不是这一章的内容。等价于「这一章正在载入」，但它在渲染期就成立，
   * 不像 `loading` 要等 effect 跑完才置位（见 `bufferChapterId`）。
   */
  const bufferPending = bufferChapterId !== editChapterId;
  /*
   * 编辑态载入期同样不回落到上一章的内容——与上面预览那条是同一条规矩。
   *
   * 章号跟着 `chapter.context` 先变，而 `draft`/`title` 要等 GET 的 `.then`
   * 才换，中间那几百毫秒纸上是上一章的正文、标题和字数，配着新章的章号。
   * 写入侧本就安全（`bufferPending` → `sheetReadOnly` 拦住打字、标题、AI 命令），
   * 但 `countWords(sheetContent)` 报的是上一章的数值，用户会读成「这一章已经
   * 写了 2800 字」。
   */
  const sheetContent = readOnly
    ? (previewReady ? previewDoc.content : '')
    : (bufferPending ? '' : draft);
  const sheetTitle = readOnly
    ? (previewReady ? previewDoc.title : '')
    : (bufferPending ? '' : title);
  const sheetLoading = readOnly ? (previewLoading || !previewReady) : (loading || bufferPending);
  const sheetError = readOnly ? previewError : loadError;
  /**
   * 整条写入通路是否该关掉。两种情形：预览（要写的是别人的章）、
   * 载入失败（不知道自己在写哪一章）。
   *
   * 「可写」的前提是**纸上这份内容与可写入的章节身份同源**。载入失败时这个
   * 前提不成立：缓冲区已清空，而库里那一章的正文还在，此时任何写入通路
   * （打字、标题、AI 命令、候选应用）都是拿来源不明的内容去覆盖它。
   * 缺 base 的保存不启乐观锁（`expected_updated_at` 在后端是可选的），
   * 所以这里不拦就没有第二道。
   */
  const writeBlocked = readOnly || loadFailed || workspaceLocked;
  /**
   * 纸面能不能收字。比 `writeBlocked` 多算一种「载入中」——还不知道内容。
   *
   * 两者分开是为了不让工具栏按钮跟着载入闪：载入通常只有一瞬，那一瞬里
   * 按钮本来也点不着，让它们消失再出现只是抖动。
   */
  const sheetReadOnly = writeBlocked || sheetLoading;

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
      // 保存响应可能在切章之后才回来；旧章的时间戳不能污染新章的 base。
      if (editChapterIdRef.current === id) baseUpdatedAtRef.current = saved.updated_at;
      return saved;
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === 'chapter_conflict') {
        setStaleDraft(true);
      }
      throw caught;
    }
  }, []);

  /*
   * 自动保存认编辑中那一章，且**不因预览而停**。
   *
   * `disabled` 曾经是 `readOnly`（预览态就停表）。配上「预览会覆盖缓冲区」
   * 那半边，结果是最坏的组合：字被换掉了，而本该抢救它的自动保存正好关着。
   * 现在预览不碰缓冲区，编辑中那一章的待保存内容在预览期间照常落盘——
   * 用户停在预览态里关掉页面也不丢。
   */
  const autoSave = useAutoSave({
    chapterId: editChapterId,
    getContent: () => draftRef.current,
    save: saveDraftWithBase,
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
   *
   * 认编辑中那一章，且预览期间继续宣告在场：那一章的编辑权确实还在这边
   * 手上（缓冲区、脏标记、自动保存都还挂着它），此刻对外说「我没开着它」
   * 会让另一个标签页以为可以放心编辑，而两边其实都在写同一章。
   * 只读的纸本身不参与互踩——被预览那一章没有进入这个探测。
   */
  const duplicateTab = useChapterPresence(editChapterId);

  /**
   * 关页保护（浏览器模式）：自动保存是「空闲 1.2 秒 + 失焦」触发的，
   * Ctrl+W / 关机不保证先失焦，最后一段字可能只在内存里。
   * failed 也算未落盘——失败恰恰意味着内容还没到服务端。
   *
   * 预览态同样要保护：纸只读不代表编辑中那一章没有悬着的字，而用户看到的
   * 是一张只读的纸，更不会想到有东西没存。
   */
  /*
   * 载入失败态的 ref 镜像。关页那条回调在 effect 里注册，读 state 会抓到
   * 注册那一刻的旧值，而「读失败」恰恰是注册之后才发生的。
   */
  const loadFailedRef = useRef(loadFailed);
  loadFailedRef.current = loadFailed;

  useUnloadGuard({
    hasPendingWork: () => editChapterId !== ''
      && (autoSaveStateRef.current === 'dirty'
        || autoSaveStateRef.current === 'saving'
        || autoSaveStateRef.current === 'failed'),
    onLeave: () => {
      // 读失败的那一章一个字都不写。这条通路用 sendBeacon，发出去就没有
      // 回执，而它带的 base 是 null（不启乐观锁）——写错了没人会知道。
      if (loadFailedRef.current) return;
      const content = draftRef.current;
      // 清空闸门与 useAutoSave.doSave 同款：载入时有字、现在空了，是撤销
      // 过头的形状，最后一搏也不能把空串写上去遮住正文。
      if (content === '' && loadedContentRef.current !== '') return;
      saveChapterDraftOnUnload(editChapterId, content, baseUpdatedAtRef.current ?? undefined);
    },
  });

  /**
   * 从服务端重新读一遍章节内容，覆盖编辑器。
   *
   * 与下面「读章节」那个 effect 分开：这个是**主动重载**（回滚、补丁应用后），
   * 那个是切章。两者都要递增 loadTick，否则编辑面会把新内容当成回声忽略。
   */
  const reloadChapter = useCallback(async (): Promise<boolean> => {
    const targetId = editChapterId;
    if (!targetId) return false;
    const intent = ++reloadIntentRef.current;
    try {
      const loaded = await getChapter(targetId);
      // 章节已切换，或同一章又发起了更新的重载：迟到结果一律丢弃。
      if (editChapterIdRef.current !== targetId || intent !== reloadIntentRef.current) return false;
      const reloaded = loaded.draft_content ?? loaded.content ?? '';
      loadedContentRef.current = reloaded;
      baseUpdatedAtRef.current = loaded.updated_at;
      updateDraft(reloaded);
      setTitle(loaded.title);
      autoSave.reset();
      setLoadTick(tick => tick + 1);
      setStaleDraft(false);
      // 主动重载成功也算「这一章读出来了」：它与切章走的是两条路，
      // 但恢复可写的条件是同一个——手上这份内容确实来自这一章。
      setLoadFailed(false);
      setLoadError(null);
      return true;
    } catch (caught) {
      if (editChapterIdRef.current !== targetId || intent !== reloadIntentRef.current) return false;
      setLoadError(caught instanceof Error ? caught.message : '重新读取章节失败。');
      return false;
    }
    // autoSave 的方法引用每次渲染都会变。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editChapterId, updateDraft]);

  /**
   * 读章节。认 `editChapterId`——预览换纸不该触发它。
   *
   * 曾经认 `displayChapterId`，于是单击预览会跑完整套：覆盖缓冲区、
   * 清掉自动保存定时器。被预览那一章的正文现在走下面 `previewDoc` 那条
   * 独立通路，与这里互不相干。
   */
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
    setLoadFailed(false);
    if (!editChapterId) {
      loadedContentRef.current = '';
      baseUpdatedAtRef.current = null;
      updateDraft('');
      setTitle('');
      setLoadError(null);
      autoSave.reset();
      setLoadTick(tick => tick + 1);
      // 没有章节可编辑：空缓冲区确实就是「这个身份」的内容，不算待载入。
      setBufferChapterId('');
      return () => {
        active = false;
        // 切章（包括离开后又迅速切回同一章）时使旧的主动重载失效。
        reloadIntentRef.current += 1;
      };
    }
    setLoading(true);
    setLoadError(null);
    void getChapter(editChapterId).then(loaded => {
      if (!active) return;
      const value = loaded.draft_content ?? loaded.content ?? '';
      loadedContentRef.current = value;
      baseUpdatedAtRef.current = loaded.updated_at;
      updateDraft(value);
      setTitle(loaded.title);
      autoSave.reset();
      // 与 updateDraft 同一批：编辑面要在拿到这一章正文的同时采纳它。
      setLoadTick(tick => tick + 1);
      // 缓冲区从这一刻起属于这一章，纸面可以收字了。
      setBufferChapterId(editChapterId);
      pendingRecallRef.current = editChapterId;
    }).catch(caught => {
      if (!active) return;
      setLoadError(caught instanceof Error ? caught.message : '读取章节失败。');
      setLoadFailed(true);
      /*
       * 清空缓冲区与基线。留着上一章的正文会让它挂在这一章的身份下接受输入，
       * 而缺 base 的保存不启乐观锁，那些字会覆盖掉这一章真实的草稿。
       *
       * 清掉不丢东西：切章走 `open()`，它在换 id 之前已经把上一章 flush 落盘
       * 了（flush 的契约见 useAutoSave）。`autoSave.reset()` 让 savedContentRef
       * 跟着变空，这样即使有别的路径绕过只读闸门，也不会拿旧内容去发请求。
       */
      loadedContentRef.current = '';
      baseUpdatedAtRef.current = null;
      updateDraft('');
      setTitle('');
      autoSave.reset();
      setLoadTick(tick => tick + 1);
      // 读失败也要结束「待载入」，否则纸面会一直转圈而不是给出错误提示与重试。
      // 此时禁止写入靠的是 `loadFailed`，不是这个标记——两者管的不是一件事。
      setBufferChapterId(editChapterId);
    }).finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
      // 切章（包括离开后又迅速切回同一章）时使旧的主动重载失效。
      reloadIntentRef.current += 1;
    };
    // autoSave 的方法引用每次渲染都会变，放进依赖会让这个 effect 反复触发。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editChapterId, updateDraft, loadAttempt]);

  /**
   * 读被预览那一章。整条通路与上面读章节那个 effect 平行且互不相干：
   * 只写 `previewDoc`，一个字都不碰编辑器的缓冲、脏标记、基线、定时器。
   *
   * 退出预览时清掉快照。留着的话，下一次预览别章的瞬间纸上会先闪一下
   * 上一次预览的正文——用户会以为点错了章。
   */
  useEffect(() => {
    if (!readOnly) {
      setPreviewDoc(null);
      setPreviewError(null);
      setPreviewLoading(false);
      return;
    }
    const target = displayChapterId;
    let active = true;
    setPreviewLoading(true);
    setPreviewError(null);
    void getChapter(target).then(loaded => {
      if (!active) return;
      setPreviewDoc({
        chapterId: target,
        // 与编辑态同一口径：草稿优先，没有草稿看已提交正文。
        content: loaded.draft_content ?? loaded.content ?? '',
        title: loaded.title,
      });
    }).catch(caught => {
      if (!active) return;
      // 预览读不出来就说读不出来，不能把纸留在上一份内容上冒充这一章。
      setPreviewDoc(null);
      setPreviewError(caught instanceof Error ? caught.message : '读取预览章节失败。');
    }).finally(() => { if (active) setPreviewLoading(false); });
    return () => { active = false; };
  }, [readOnly, displayChapterId]);

  /**
   * 读本章的修订补丁，用于正文标红。
   *
   * 失败不打断写作：标红是辅助信息，拿不到就不标。把它做成阻塞式错误
   * 会让「补丁接口挂了」变成「这一章写不了」。
   */
  const loadPatches = useCallback(async () => {
    const targetId = editChapterId;
    // 旧任务的完成回调可能仍持有上一章的 loadPatches；不要让它发起旧章读取，
    // 更不能用那次结果覆盖当前章的标红。
    if (targetId !== editChapterIdRef.current) return;
    const intent = ++patchLoadIntentRef.current;
    if (!targetId) {
      setPatches([]);
      return;
    }
    try {
      const result = await fetchRevisionPatches(targetId);
      if (editChapterIdRef.current !== targetId || intent !== patchLoadIntentRef.current) return;
      // `?? []` 不是防御性冗余：标红只是辅助信息，响应形状不对时应该
      // 「不标」而不是让整个手稿区崩掉——写作界面挂掉的代价远高于少一层标记。
      setPatches(result?.items ?? []);
    } catch {
      if (editChapterIdRef.current !== targetId || intent !== patchLoadIntentRef.current) return;
      setPatches([]);
    }
  }, [editChapterId]);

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
    if (patchesChangedAt === 0 || !editChapterId) return;
    /*
     * 只在 tick **递增**时消费。
     *
     * `editChapterId` 必须留在依赖里（要拿到新的 reloadChapter 引用），但它同时
     * 把「换章」也变成了触发源：本次会话确认过任意一条补丁后 `patchesChangedAt`
     * 恒不为 0，于是之后每次切章都会重跑这段。两个后果都是假的——不走 flush 的
     * 换章路径（左栏新建章节）会带着旧章的 dirty/saving 状态，在刚建好的空章上
     * 弹「服务端的这一章刚被别处更新过，而你这里还有未保存的内容」；状态干净时
     * 则对新章多发一次 reloadChapter()，报「已应用修订记录里的改动」——那一章
     * 一条补丁都没应用过，而这次 GET 还会与读章 effect 的 GET 争着写缓冲区。
     */
    if (patchesChangedAt === seenPatchTickRef.current) return;
    seenPatchTickRef.current = patchesChangedAt;
    void loadPatches();
    if (autoSaveStateRef.current === 'dirty'
      || autoSaveStateRef.current === 'saving'
      || autoSaveStateRef.current === 'failed') {
      setStaleDraft(true);
      return;
    }
    void reloadChapter().then(ok => {
      if (ok) setNotice('修订状态已更新，正文已重新载入。');
    });
    // reloadChapter / loadPatches 的引用随 editChapterId 变化，已在依赖里。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [patchesChangedAt, editChapterId]);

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
  const aiCommand = useAiCommand({
    consented,
    scopeKey: `${projectId}:${editChapterId}`,
    onCompleted: () => { void loadPatches(); },
  });

  /**
   * 执行一个 job 类命令。
   *
   * 发起前先把草稿刷盘。理由是后端拿的是**库里那份**正文：
   * `operate_selection` 读 `draft_content or content` 并按 offset 切片。
   * 本地有未保存改动时，那份和屏幕上的不是同一份文本，切出来的
   * `selected_text` 就是别的字——而这个错误不会报，只会让改写结果对不上。
   */
  const [polishGoal, setPolishGoal] = useState('对话自然度');
  const [polishRequirement, setPolishRequirement] = useState('');
  const commandNotReady = (command: AiCommand): string | null => {
    if (command.kind !== 'job') return null;
    if (notReady) return notReady;
    if (operationReadiness === undefined) return null;
    const operation = command.id === 'continue' ? 'chapter_continue' : command.id === 'summarize' ? 'summary' : 'selection_polish';
    const ready = operationReadiness?.[operation];
    if (!ready) return '正在读取本次操作的模型配置，请稍候。';
    if (!ready.ready) return ready.issues.join('；') || '本次操作的模型尚未配置。';
    if (ready.requires_cloud_consent && !consented) return '本次操作使用云端模型，请先在模型设置中确认云端传输告知。';
    return null;
  };
  const polishNotReady = commandNotReady({ id: 'polish', kind: 'job', target: 'selection', label: '重点打磨', hint: '' });
  const runAiCommand = useCallback(async (command: AiCommand, instruction?: string) => {
    /*
     * 认编辑章：AI 命令按 offset 切库里那份正文，对象必须是编辑器手上这一章。
     * 预览态本来就不给入口（选区栏与工具栏都吃 readOnly），这里是第二道。
     *
     * 取 `sheetReadOnly` 而不是 `readOnly`：读取失败时缓冲区是空的，
     * 但库里那一章的正文还在。此时 job 会先 `flush()` 把空串写下去，
     * 再拿着空缓冲区的 offset 去切库里的原文——两步都错，且都不报错。
     */
    if (!editChapterId || sheetReadOnly) return;
    /*
     * 三类 job 命令的对象不同，所以先按 id 分派再各自校验：
     * 改写类要选区，续写要光标位置，总结两者都不强求（没选区就整章）。
     *
     * 发起前一律先把草稿刷盘。后端拿的是**库里那份**正文并按 offset 切片，
     * 本地有未保存改动时那份和屏幕上的不是同一份文本，切出来的就是别的字
     * ——而这个错误不会报，只会让结果对不上。
     */
    const ok = await autoSave.flush();
    if (!ok || editChapterIdRef.current !== editChapterId) {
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
      const cursor = utf16ToCodePointOffset(draftRef.current, snapshot?.selectionEnd ?? draftRef.current.length);
      if (cursor === null) {
        setNotice('光标没有落在完整字符边界，请重新定位后续写。');
        return;
      }
      await aiCommand.runContinue({
        projectId, chapterId: editChapterId, cursorOffset: cursor,
      });
      return;
    }
    if (command.id === 'summarize') {
      await aiCommand.runSummarize({
        projectId,
        chapterId: editChapterId,
        ...(selection !== null
          ? { selectionStart: selection.start, selectionEnd: selection.end }
          : {}),
      });
      return;
    }
    if (command.operation === undefined || selection === null) return;
    await aiCommand.run(command.operation, {
      projectId,
      chapterId: editChapterId,
      selectionStart: selection.start,
      selectionEnd: selection.end,
      ...(instruction ? { instruction } : {}),
    });
  }, [aiCommand, autoSave, editChapterId, sheetReadOnly, projectId, selection, draft.length]);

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
  const pendingPatchLocations = useMemo(() => patches
    .filter(patch => patch.status === 'pending')
    .map(patch => {
      const range = codePointRangeToUtf16(draft, patch.start_offset, patch.end_offset);
      return { patch, range: range !== null && draft.slice(range.from, range.to) === patch.original_text ? range : null };
    }), [patches, draft]);
  const marks = useMemo<ProseMark[]>(() => pendingPatchLocations.flatMap(({ patch, range }) =>
    range === null ? [] : [{ id: patch.patch_id, ...range, kind: 'pending' as const, title: patch.reason }]),
  [pendingPatchLocations]);

  /** offset 已失效的 pending 补丁条数。要说出来，不能静默少标几处。 */
  const driftedPatchCount = pendingPatchLocations.filter(item => item.range === null).length;

  /** 退出预览时先排队，再由下面的恢复副作用落回编辑章。 */
  const wasPreviewRef = useRef(readOnly);
  useEffect(() => {
    const leaving = wasPreviewRef.current && !readOnly;
    wasPreviewRef.current = readOnly;
    if (leaving && editChapterId) pendingRecallRef.current = editChapterId;
  }, [readOnly, editChapterId]);

  /** 恢复该章的光标与滚动位置，只能落在已经载入的编辑正文上。 */
  useEffect(() => {
    const target = pendingRecallRef.current;
    if (target === null || target !== editChapterId || sheetReadOnly || mode !== 'edit') return;
    const surface = surfaceRef.current;
    if (surface === null) return;
    pendingRecallRef.current = null;
    const cursor = chapter.recallCursor(target);
    if (cursor === null) return;
    surface.restore(cursor);
    if (scrollRef.current && cursor.pageScrollTop !== undefined) {
      scrollRef.current.scrollTop = cursor.pageScrollTop;
    }
    // 依赖 sheetContent 而不是 draft：退出预览时纸面内容从预览快照切回草稿，
    // 而草稿本身一个字没变。只认 draft 的话这一轮不重跑，光标恢复就落空。
  }, [chapter, editChapterId, sheetReadOnly, sheetContent, mode]);

  /**
   * 记下编辑章的光标位置，在「纸面即将不再显示这一章的草稿」那一刻。
   *
   * 几种时机共用这一个 cleanup，因为要防的是同一件事：
   *   切去别章   editChapterId 变
   *   进入预览   readOnly 变 false → true（编辑面被换成只读快照）
   *   回到首页   手稿区卸载
   *
   * 只有本章成功载入后才注册。StrictMode 重放挂载副作用时正文尚未读入，
   * 若也记下空编辑器的位置，重挂时就会先用 0 覆盖离开前的记录。
   * 读取失败、预览和对比视图同样不能覆盖编辑章的位置。
   *
   * 有效性取注册时的状态：切章或进入预览的 cleanup 仍要记下旧正文的位置，
   * 不能读取渲染时已变成新章或预览态的 ref。
   */
  useLayoutEffect(() => {
    const id = editChapterId;
    if (!id || sheetReadOnly || mode !== 'edit') return;
    function remember() {
      const snapshot = surfaceRef.current?.snapshot();
      // 编辑面销毁前读取位置，不能用空快照覆盖已记住的位置。
      if (snapshot) chapter.rememberCursor(id, {
        ...snapshot, pageScrollTop: scrollRef.current?.scrollTop ?? 0,
      });
    }
    window.addEventListener('pagehide', remember);
    return () => {
      remember();
      window.removeEventListener('pagehide', remember);
    };
  }, [chapter.rememberCursor, editChapterId, sheetReadOnly, mode]);

  /**
   * 离开这一章时的兜底落盘。
   *
   * 正路是 `chapter.open()`：它 await flush，保存失败还会拦住切换。但有几条
   * 路不经过它，因为它们不是「切章」而是「章节选择被别的动作带着变了」：
   *   清空章节选择（切项目、恢复的章节已被删）
   *   新建项目后跳过去
   *   章节向导开在另一章上
   *   整个手稿区卸载（回首页、关掉工作区）
   * 这些路径上自动保存的定时器会随读章 effect 一起被清掉，那几个字既没进库
   * 也不在内存里——与单击预览那个缺陷同形。
   *
   * 这里只能 fire-and-forget（cleanup 不能 await），所以它是兜底而不是正路：
   * 失败了没人能重试。但「发一次可能失败的请求」严格优于「确定丢掉」。
   *
   * 正路走过时这里不会重复发请求：`open()` 已经 flush 过，
   * `autoSave.state` 此刻是 saved / clean，下面第一个条件就挡住了。
   */
  useEffect(() => {
    const id = editChapterId;
    if (!id) return;
    return () => {
      const pending = autoSaveStateRef.current;
      if (pending !== 'dirty' && pending !== 'saving' && pending !== 'failed') return;
      // 读失败的那一章一个字都不写，理由同关页那条。
      if (loadFailedRef.current) return;
      const content = draftRef.current;
      // 清空闸门：与 useAutoSave.doSave 同款，别把空串写上去遮住正文。
      if (content === '' && loadedContentRef.current !== '') return;
      void saveChapterDraft(id, content, baseUpdatedAtRef.current ?? undefined)
        // 兜底路径没有重试机会，也没有可显示的位置（这一章已经不在纸上了）。
        // 咽掉是为了不产生一个没人处理的 unhandled rejection。
        .catch(() => undefined);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editChapterId]);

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
    const scoped = next === null ? null : { ...next, chapterId: displayChapterId };
    setSelection(scoped);
    onSelectionChange(scoped);
  }, [onSelectionChange, displayChapterId]);

  useEffect(() => {
    if (!findingLocation || findingLocation === locatedRequestRef.current || sheetLoading
      || readOnly || findingLocation.finding.chapter_id !== displayChapterId) return;
    let active = true;
    const request = findingLocation;
    setLocationMessage('正在核对审阅来源稿…');
    void getWorkflowState(request.finding.job_id).catch(() => null).then(snapshot => {
      if (!active) return;
      locatedRequestRef.current = request;
      // 同一修订轮也可能换过候选，只能使用哈希一致的来源稿解释偏移。
      // 旧意见没有来源版本时，交给唯一 evidence 片段定位，不能借用当前稿。
      const source = request.finding.source_draft_hash
        && snapshot?.draft_hash === request.finding.source_draft_hash
        ? snapshot.prose_draft : null;
      const range = locateFinding(draftRef.current, request.finding, source);
      if (range === null) {
        setLocationMessage('无法在当前稿中确认这条意见的位置。原文可能已修改，请查看依据或重新审阅。');
        return;
      }
      setMode('edit');
      // 对比视图切回正文后，等编辑面完成挂载再选中原文。
      requestAnimationFrame(() => {
        if (!active) return;
        surfaceRef.current?.revealRange(range.from, range.to);
        setLocationMessage(range.moved ? '已根据原文片段重新定位，请结合当前稿核对意见。' : '已定位这条审阅意见的原文。');
      });
    });
    return () => {
      active = false;
    };
  }, [findingLocation, displayChapterId, sheetLoading, readOnly]);

  useEffect(() => { setLocationMessage(null); }, [displayChapterId]);

  const locatedPassage = useRef<PassageLocationRequest | null>(null);
  useEffect(() => {
    if (!passageLocation || passageLocation === locatedPassage.current || sheetLoading
      || passageLocation.chapterId !== bufferChapterId || readOnly) return;
    locatedPassage.current = passageLocation;
    const range = locatePassage(draftRef.current, passageLocation.excerpt);
    if (!range) {
      setLocationMessage('已打开埋设章节，但线索描述未能唯一匹配当前原文。请在本章核对，未自动选择任何段落。');
      return;
    }
    setMode('edit');
    const frame = requestAnimationFrame(() => {
      surfaceRef.current?.revealRange(range.from, range.to);
      setLocationMessage('已定位伏笔埋设原文。');
    });
    return () => cancelAnimationFrame(frame);
  }, [passageLocation, bufferChapterId, sheetLoading, readOnly]);

  async function commitTitle() {
    const next = title.trim();
    const identity = chapter.context?.identity;
    // 认编辑章。预览态与读取失败态标题框都是只读的，走不到这里；真走到了
    // 也绝不能拿编辑章的标题去改被预览那一章，或把空标题写给读失败的那一章。
    if (!editChapterId || sheetReadOnly || !identity || next === '' || next === identity.title) return;
    try {
      /*
       * 改标题走的是同一张 chapters 行，后端 update_chapter_meta 会推进
       * `updated_at`（state_manager.py:2526）。基线不跟着换，之后每一次存草稿
       * 都带着过期 base，后端一律判 409：横幅会谎称「被别处更新过」，而改它的
       * 是我们自己；用户照提示点「重新载入」，刚写的字就真的没了。
       *
       * `chapter.refresh()` 补不上这个洞——它读的是聚合上下文接口，不带
       * `updated_at`。这里认 saveChapterTitle 返回的整行。
       */
      const saved = await saveChapterTitle(editChapterId, next);
      // 迟到的标题响应不能把别章的 updated_at 写成当前章的基线。
      if (editChapterIdRef.current === editChapterId) {
        baseUpdatedAtRef.current = saved.updated_at;
      }
      await chapter.refresh();
    } catch (caught) {
      // 标题保存失败要说出来，但不回滚输入框：用户刚打的字不能丢。
      setLoadError(caught instanceof Error ? caught.message : '保存章节标题失败。');
    }
  }

  const loadVersions = useCallback(async () => {
    if (!editChapterId) return;
    setVersionsLoading(true);
    setVersionsError(null);
    try {
      setVersions(await fetchChapterVersions(editChapterId));
    } catch (caught) {
      setVersionsError(caught instanceof Error ? caught.message : '读取版本列表失败。');
    } finally {
      setVersionsLoading(false);
    }
  }, [editChapterId]);

  function openVersions() {
    if (versionsOpen) { setVersionsOpen(false); return; }
    setVersionsOpen(true);
    void loadVersions();
  }

  const loadDiff = useCallback(async (versionId: string, rightKind: 'draft' | 'content') => {
    if (!editChapterId) return;
    setDiffError(null);
    try {
      setDiff(await fetchChapterDiff(
        editChapterId,
        { kind: 'version', version_id: versionId },
        { kind: rightKind },
      ));
    } catch (caught) {
      setDiff(null);
      setDiffError(caught instanceof Error ? caught.message : '比对版本失败。');
    }
  }, [editChapterId]);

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
    if (!editChapterId || restoring) return;
    const targetId = editChapterId;
    const intent = ++restoreIntentRef.current;
    setRestoring(true);
    setLoadError(null);
    setNotice(null);
    try {
      const saved = await autoSave.flush();
      if (!saved) {
        setLoadError('草稿没保存成功，已取消回滚——否则没存住的内容会真的丢掉。');
        return;
      }
      const result = await restoreChapterVersion(targetId, versionId);
      // 章节已切换，或同一章又发起了更新的回滚：迟到结果一律丢弃。
      if (editChapterIdRef.current !== targetId || intent !== restoreIntentRef.current) return;
      /*
       * 不自己拼状态，改走 reloadChapter()。
       *
       * 回滚经后端 save_chapter_draft 落盘（project_service.py:648），
       * `updated_at` 必然变，而 ChapterRestoreResult 里没有这个字段——手动赋值
       * 取不到值，基线就会停在回滚前，之后每次存草稿都 409。reloadChapter 会把
       * 基线、`loadFailed`、`loadError` 三样一起归位，也带着它自己的竞态守卫。
       */
      const reloaded = await reloadChapter();
      if (!reloaded) return;
      setVersionsOpen(false);
      setMode('edit');
      setNotice(result.message);
      // 版本列表变了（多了一条快照），重取一次，否则工具栏上的 vN 是旧的。
      await loadVersions();
      await loadPatches();
    } catch (caught) {
      if (editChapterIdRef.current !== targetId || intent !== restoreIntentRef.current) return;
      setLoadError(caught instanceof Error ? caught.message : '回滚失败，编辑器内容未改动。');
    } finally {
      setRestoring(false);
    }
  }

  const identity = chapter.context?.identity ?? null;
  const leftVersion = versions.find(item => item.version_id === diffLeftVersionId) ?? null;

  return <div className="manuscript" ref={scrollRef} style={{ position: 'relative' }}>
    <div className="manuscript-heading">
    {/*
      章节头条（设计稿 `.ed-tab`）：当前是哪一章、什么状态、存到什么时候。
      常驻在手稿区顶部，与正文一起滚出去是不行的——「有没有存上」这个问题
      用户在写的过程中随时会问，答案必须一直在视线里。
    */}
    {displayChapterId !== '' && <MkScope><div className="ed-tab">
      {/*
        标题取 `sheetTitle`：与章号同源。取编辑态的 `title` 会在预览时
        拼出「预览章的章号 + 编辑章的标题」，而 identity 跟着显示章走。
      */}
      <span>{identity
        ? `第 ${identity.chapter_number} 章 ${sheetTitle || '未命名'}`
        : sheetTitle || '未命名章节'}</span>
      {readOnly
        ? <span className="tag">只读</span>
        : <span className="tag purple">创作中</span>}
      {/*
        只读预览这一格谈的是「被预览那一章走到哪一步了」，不谈保存——
        纸上这一章没有可保存的东西。

        编辑中那一章的保存状态在预览期间仍然在跑（自动保存不再因预览停表），
        它由底部状态线如实报告，那里认的是编辑章。这一格只说纸面。
      */}
      <span className="sp hint" role="status" aria-live="polite" title={readOnly ? undefined : autoSave.error ?? undefined}>
        {readOnly
          ? (identity === null
              ? '只读预览'
              : CHAPTER_STATUS_LABEL[identity.status] ?? identity.status)
          : saveStatusText(autoSave.state, autoSave.savedAt, autoSave.error)}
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

    {autoSave.emptyBlocked && !readOnly && <div className="sheet-stale-bar manuscript-empty-save" role="alert">
      <span>{autoSave.error}</span>
      <button type="button" disabled={sheetReadOnly} onClick={() => {
        // 清空被阻止后没有保存链在运行，恢复最近成功落盘的本地快照。
        // 不重新取服务端正文，避免取数期间的新输入被迟到响应覆盖。
        updateDraft(autoSave.getSavedContent());
        setLoadTick(count => count + 1);
        autoSave.reset();
        chapter.clearSwitchBlocked();
      }}>恢复上次已保存正文</button>
    </div>}
    </div>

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
          {/* 「开始编辑」打开纸上这一章，所以认显示章。 */}
          <button type="button" onClick={() => void chapter.open(displayChapterId)}>
            开始编辑
          </button>
          <button type="button" onClick={chapter.cancelPreview}>退出预览</button>
        </div>}

        {/*
          纸面这一条错误也认纸面：预览读失败时报预览的错，编辑态报编辑章的错。
          两者分开存（previewError / loadError），否则退出预览后会残留一条
          指着别章的报错。
        */}
        {sheetError !== null && <p className="op-error" role="alert">
          {sheetError}
          {/*
            正文没读出来时必须给出路。只拦住写入的话，用户面对一张读不出来
            又不能写的纸，唯一的办法是切走再切回——而 503 这类瞬时故障，
            重试一次就好了。
          */}
          {loadFailed && !readOnly && <>
            {' '}
            <button type="button" onClick={() => setLoadAttempt(count => count + 1)}>
              重试
            </button>
          </>}
        </p>}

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
        {locationMessage !== null && <div className="sheet-notice finding-location-note" role="status">
          <span>{locationMessage}</span>
          <button type="button" className="btn small" onClick={() => setLocationMessage(null)}>知道了</button>
        </div>}

        {displayChapterId === ''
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
              <div className="sheet-heading">
              <input
                className="sheet-title"
                aria-label="章节标题"
                value={sheetTitle}
                disabled={sheetReadOnly}
                placeholder="给这一章起个标题"
                /*
                  不可写时不写回 state：预览态那会把被预览那一章的标题写进
                  编辑章的 `title`，退出预览后标题框里就是别章的名字，而下一次
                  失焦会把它当成用户的修改提交上去。载入失败时同理，那个身份
                  下的标题不属于我们。
                */
                onChange={event => { if (!sheetReadOnly) setTitle(event.target.value); }}
                onBlur={() => void commitTitle()}
                onKeyDown={event => { if (event.key === 'Enter') void commitTitle(); }}
              />

              {/*
                章节信息条（设计稿 `.chapter-meta`）：当前字数常驻在标题下。
                「预计字数 / 预计时长」不做——后端没有这两个数据源，
                编一个出来会被当成计划值。只显示真有的那个。
              */}
              {/* 字数认纸面：预览时数的是被预览那一章，与标题、章号同源。 */}
              <p className="sheet-meta">
                <span>当前字数 {countWords(sheetContent).toLocaleString('zh-CN')}</span>
                {/* 目标认显示章，与字数同源；预览或只读时只显示不能改。 */}
                <ChapterTargetWords chapterId={displayChapterId} readOnly={readOnly} />
                {readOnly && <span className="sheet-meta-flag">只读</span>}
              </p>
              </div>

              {/*
                章节目标清单（设计稿 `.chapter-goals`），挂在标题与字数下面、
                正文工具栏上面。默认收起——纸是用来写字的，这块不该常占地方。

                只挂这一处。曾经在编辑态分支里又挂了一次，纸上就会叠两行
                「章节目标」，折叠标题点哪一个都不清楚。对比视图也要看见
                这一章要交代什么，所以放在 mode 分支外面。

                可以在「设置 · 编辑器 · 显示」里关掉。
              */}
              {/*
                目标清单认显示章：预览时用户看的是那一章，问「这一章要交代
                什么」问的也是那一章。`readOnly` 已经让它不可改。
              */}
              {display.goal && <GoalChecklist chapterId={displayChapterId} readOnly={readOnly} />}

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
                    <div className="sheet-controls">
                    <SheetToolbar
                      versionsOpen={versionsOpen}
                      latestVersion={versions[0] ?? null}
                      showLineNumbers={showLineNumbers}
                      readOnly={writeBlocked}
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
                    {/* hasChapter 认编辑章：命令的对象是编辑器手上这一章。 */}
                    {/*
                      readOnly 取 `writeBlocked`：AI 命令会先 flush 再按 offset
                      切库里那份正文，载入失败时两步都错（见 runAiCommand）。
                      入口在那时必须看得出来是关着的，否则用户点了没反应。
                    */}
                    <AiToolbar
                      hasChapter={editChapterId !== ''}
                      hasSelection={selection !== null}
                      readOnly={writeBlocked}
                      running={aiCommand.running}
                      notReady={notReady}
                      commandNotReady={commandNotReady}
                      onRunJob={command => runAiCommand(command)}
                      onInsert={command => setInserting(command.id)}
                      onOpenPanel={() => onOpenReview?.()}
                      onGenerate={onOpenWizard ? () => {
                        void chapter.prepareToLeave().then(saved => { if (saved) onOpenWizard(); });
                      } : undefined}
                    />
                    </div>

                    {selection !== null && !writeBlocked && <details className="hint">
                      <summary>重点打磨选区</summary>
                      <label>打磨目标<select aria-label="打磨目标" value={polishGoal} onChange={event => setPolishGoal(event.target.value)}>
                        {['对话自然度', '叙事节奏', '信息密度', '动作描写', '心理描写', '减少重复表达'].map(goal => <option key={goal}>{goal}</option>)}
                      </select></label>
                      <label>补充要求<input aria-label="打磨补充要求" value={polishRequirement} maxLength={2000}
                        onChange={event => setPolishRequirement(event.target.value)} placeholder="例如保留人物口头禅" /></label>
                      <p>仅修改当前选区，整章作为参考。结果进入修改对比，由你接受或拒绝；会调用修订与审稿模型，用量可在任务记录查看。</p>
                      <button type="button" className="btn small" disabled={aiCommand.running || Boolean(polishNotReady)} title={polishNotReady ?? undefined}
                        onClick={() => void runAiCommand({ id: 'polish', label: '重点打磨', kind: 'job', target: 'selection', operation: 'polish', hint: '' },
                          `重点打磨：${polishGoal}。${polishRequirement.trim()} 保留事实、设定、情节结果与人物立场，只调整选区表达。`)}>生成打磨建议</button>
                      {polishNotReady && <p>{polishNotReady}</p>}
                    </details>}
                    <StyleDiagnosisPanel key={`${projectId}:${editChapterId}`} chapterId={editChapterId}
                      projectId={projectId} text={draft} flush={() => autoSave.flush()} disabled={writeBlocked || aiCommand.running} consented={consented} />

                    {/*
                      候选条（设计稿 `.cand-bar`）。本章有活跃生成任务且已产出
                      候选时出现，否则整条不渲染。数据流与暂缓解除的理由见
                      CandBar.tsx 文件头。
                    */}
                    {/*
                      认编辑章。它的 `onJobFinished` 会去重载正文、动编辑缓冲，
                      喂显示章的话预览别章时可能拿别章的任务去覆盖用户正在写的
                      这一章——它的取数 effect 不看 readOnly，所以这里必须钉死。
                    */}
                    <CandBar
                      projectId={projectId}
                      chapterId={editChapterId}
                      onOpenWorkflow={onOpenWorkflow ? jobId => {
                        /*
                          同章 `chapter.open()` 只退出预览，不会 flush。任务入口
                          虽然不切章，也会把用户带离正文；必须显式等当前草稿落盘，
                          保存失败时留在原处。
                        */
                        void chapter.prepareToLeave().then(saved => {
                          if (saved) onOpenWorkflow(jobId);
                        });
                      } : undefined}
                      /* 应用候选是写入通路，载入失败时一并关掉。 */
                      readOnly={writeBlocked}
                      /*
                        生成跑完时重载：后端在人审批准后把定稿写进
                        `chapters.draft_content`，而这一条在任务离开活跃状态的
                        同一刻就整条卸掉，中栏那边没有任何东西通知它库里变了。
                        不重载的话用户看到进度走完、候选条消失、纸面全白。

                        编辑器里有未保存改动时不覆盖：那是用户自己的字。
                      */
                      onJobFinished={() => {
                        if (autoSaveStateRef.current === 'dirty'
                          || autoSaveStateRef.current === 'saving'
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
                        {onOpenPatches && patches.some(patch => patch.status === 'pending') && <button
                          type="button" className="btn-sm" onClick={() => {
                            void autoSave.flush().then(saved => { if (saved) onOpenPatches(); });
                          }}>
                          查看修改对比
                        </button>}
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

                    {/*
                      编辑与预览共用这一个编辑面，靠 `documentKey` 换文档。

                      为什么不给预览另挂一个 ProseSurface：那样编辑面得在预览
                      期间保持挂载才能留住撤销栈，而 CM6 在 `display:none` 容器里
                      量不准尺寸，恢复显示时要额外补 requestMeasure，风险高于收益。
                      代价说清楚：进出一次预览，编辑章的**撤销栈**会重建
                      （正文、光标、滚动都不丢——光标由下面那个 effect 接回来）。
                      撤销栈重建不是数据丢失，与「整段字消失」不是一个量级。

                      `documentKey` 带 `preview:` 前缀：预览别章与编辑本章可能
                      是同一个 loadTick，不区分前缀会让编辑面把预览内容当成
                      「同一份文档的回声」而不采纳。
                    */}
                    <ProseSurface
                      ref={surfaceRef}
                      value={sheetContent}
                      documentKey={readOnly
                        ? `preview:${displayChapterId}:${previewReady ? 'ready' : 'loading'}`
                        // 待载入期带 `loading` 段，与预览那条对称：`sheetContent`
                        // 此时是空串，key 不变 CM6 会当成同一份文档而不重绘，
                        // 上一章的正文就留在纸上。
                        : `edit:${editChapterId}:${bufferPending ? 'loading' : loadTick}`}
                      readOnly={sheetReadOnly}
                      ariaLabel="章节草稿"
                      placeholder={sheetLoading || loadFailed
                        ? ''
                        : '在这里写这一章。'}
                      showLineNumbers={showLineNumbers}
                      /*
                        标记只在编辑态下发：补丁的 offset 是按编辑章的正文算的，
                        套到被预览那一章上会把红色标在无关的字上。
                      */
                      marks={!writeBlocked && display.aiMarks ? marks : []}
                      /*
                        不可写时一律不写回：CM6 的 readOnly 已经拦住键盘输入，
                        但程序化 dispatch 仍会触发 onChange，那时把预览内容
                        写进 draftRef 就等于用别章的正文覆盖了用户的草稿。
                        载入失败时同理——那份内容不属于这个章节身份。
                      */
                      onChange={next => {
                        if (sheetReadOnly) return;
                        updateDraft(next);
                        autoSave.markDirty();
                      }}
                      onBlur={() => { if (!sheetReadOnly) void autoSave.flush(); }}
                      onSelectionChange={pushSelection}
                    />

                    <ChapterNav />
                  </>}
            </>}
      </div>
    </div>

    {/* 浮动栏也认 writeBlocked：它上面全是改写类命令，与 AI 工具栏同一条通路。 */}
    {selection !== null && !writeBlocked && mode === 'edit' && <SelectionBar
      onRunCommand={command => void runAiCommand(command)}
      onAsk={intent => onAskAboutSelection(intent, selection)}
      running={aiCommand.running}
      notReady={notReady}
      commandNotReady={commandNotReady}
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
