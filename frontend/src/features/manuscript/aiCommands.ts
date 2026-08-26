/**
 * 统一的 AI 命令层。
 *
 * ## 为什么必须统一
 *
 * 改版前「改写」这个词在界面上出现两次而通路不同：选区浮动栏那个把一句起手话
 * 塞进 AI 坞的输入框走对话通路，而 `/api/selection/rewrite` 这个真正的改写端点
 * **前端零调用**。同一个词、同一个动作、两种结果，用户在两个地方点「改写」
 * 会得到完全不同的东西。
 *
 * 所以两个界面（顶部工具栏 + 选区浮动栏）共用这一张表，底层只有一条通路。
 *
 * ## 三类命令，形态完全不同
 *
 * 这个区别必须在界面上看得见，否则用户会以为点「插入设定」也要等二十秒：
 *
 * | 类别 | 是否调模型 | 是否产生任务 | 结果怎么落地 |
 * |---|---|---|---|
 * | `job` | 是 | 是（202 + job_id） | RevisionPatch 逐条确认 |
 * | `insert` | 否 | 否 | 直接在光标处插入引用 |
 * | `panel` | 否 | 否 | 打开已有面板 |
 *
 * `job` 类必须有进度与可取消（规格 18.6），且结果**先显示 diff 再由用户逐条
 * 确认**（规格 25.1 不放宽项）——不能直接改正文。A 块已经把承载做好了：
 * ProseSurface 的标红与 RevisionPatch 的 offset 校验都在，`patchesChangedAt`
 * 这个计数器一变手稿就重载正文并重画标红。
 *
 * `insert` 类刻意不走 diff 确认：它插入的是用户自己选的一条既有设定，
 * 没有模型参与，让它走一遍「审阅 AI 修改」的流程是没有意义的仪式。
 *
 * ## `blocked` 字段留着
 *
 * 续写与总结曾经用它（卡在数据库约束与工作流图两道关上），现在两关都过了，
 * 所以没有命令再带这个字段。字段本身保留：下一个「存在但还没通」的功能仍然要
 * 走这条路——一个功能存在但受阻，与一个功能不存在，对用户是两件事。
 */

import type { SelectionOperation } from '@/types/chapterOps';

/** 命令的形态。见文件头那张表。 */
export type AiCommandKind = 'job' | 'insert' | 'panel';

/** 命令的操作对象。决定它出现在哪个界面上、以及禁用条件是什么。 */
export type AiCommandTarget =
  /** 选中的那段文字。没有选区时不可用。 */
  | 'selection'
  /** 光标位置加前文上下文。 */
  | 'cursor'
  /** 整章。 */
  | 'chapter';

export interface AiCommand {
  id: string;
  label: string;
  kind: AiCommandKind;
  target: AiCommandTarget;
  /** 一句说明这个命令做什么。挂在 title 上，也用于工具栏的分组说明。 */
  hint: string;
  /** `job` 类命令对应的后端选区操作。其余类别没有。 */
  operation?: SelectionOperation;
  /**
   * 受阻原因。有值表示这个命令现在点不了，界面要说明为什么。
   *
   * 与「禁用」不同：禁用是当前状态不满足（比如没有选区），受阻是功能还没通。
   * 两者的文案与颜色都不该一样——前者用户自己能解决，后者不能。
   */
  blocked?: string;
}

/**
 * 已经能用的三个选区操作。
 *
 * 后端端点在 `api/chapters_router.py` 的 `build_selection_router()`，
 * `main.py` 已注册。它们返回 202 + `job_id` + `stream_url`，是**异步**任务。
 */
export const SELECTION_COMMANDS: AiCommand[] = [
  {
    id: 'rewrite',
    label: '改写',
    kind: 'job',
    target: 'selection',
    hint: '按你的要求重写这一段，原文与新文并排给你确认',
    operation: 'rewrite',
  },
  {
    id: 'expand',
    label: '扩写',
    kind: 'job',
    target: 'selection',
    hint: '把这一段写得更详细，不改变它的意思',
    operation: 'expand',
  },
  {
    id: 'polish',
    label: '润色',
    kind: 'job',
    target: 'selection',
    hint: '只改文字不改内容：措辞、节奏、重复表达',
    operation: 'polish',
  },
];

/**
 * 光标 / 整章类命令。
 *
 * ## 这两个曾经是受阻状态，现在通了
 *
 * 卡过两道关，都已经过：
 *
 * 1. `jobs.job_type` 的 CHECK 约束锁死在九个值里。迁移 017 重建整张任务表，
 *    加了 `chapter_continue` 与 `chapter_summarize`。
 * 2. LangGraph 只有一条整章生成的链，选区与光标位置传进去之后没有节点读它
 *    ——发起它会跑一遍整章生成。现在图里有了选区分支
 *    （`workflows/graph.py` 的 `_entry_route`）。
 *
 * 留下这段记录是因为「为什么当初不能用」比「现在能用了」更容易被问第二次。
 *
 * ## 两者的 operation 与三个选区操作不同名
 *
 * 后端端点是 `/api/selection/continue` 与 `/api/selection/summarize`，
 * 请求体形状也与那三个不同（续写给 `cursor_offset`，总结的 offset 可空）。
 * 所以它们不带 `operation` 字段——那个字段专指 `SelectionOperation` 那三个值，
 * 混进来会让类型系统以为它们能走 `startSelectionOperation`。
 */
export const CURSOR_COMMANDS: AiCommand[] = [
  {
    id: 'continue',
    label: '续写',
    kind: 'job',
    target: 'cursor',
    hint: '从光标处接着写，带上前文、章节目标与相关记忆',
  },
  {
    id: 'summarize',
    label: '总结',
    kind: 'job',
    target: 'chapter',
    hint: '总结整章或选区。结果只给你看，不会写进章节摘要',
  },
];

/**
 * 不调模型的三个。
 *
 * `insert` 两项是「从设定里选一条，在光标处插入引用」——本地操作，
 * 没有模型参与，所以不产生任务、不需要 diff 确认。
 *
 * `panel` 那一项就是已有的审校通路（findings），只是把入口摆到工具栏上。
 */
export const LOCAL_COMMANDS: AiCommand[] = [
  {
    id: 'insert-asset',
    label: '插入设定',
    kind: 'insert',
    target: 'cursor',
    hint: '从人物、地点、势力、世界规则里选一条，插入到光标处',
  },
  {
    id: 'insert-foreshadow',
    label: '插入伏笔',
    kind: 'insert',
    target: 'cursor',
    hint: '插入一条已有伏笔的引用',
  },
  {
    id: 'review',
    label: 'AI 检查',
    kind: 'panel',
    target: 'chapter',
    hint: '打开本章审校意见（右坞审阅）',
  },
];

/** 工具栏上的全部命令，按类别分组的顺序。 */
export const TOOLBAR_COMMANDS: AiCommand[] = [
  ...CURSOR_COMMANDS,
  ...SELECTION_COMMANDS,
  ...LOCAL_COMMANDS,
];

/**
 * 这个命令现在能不能点，不能的话原因是什么。
 *
 * 返回 `null` 表示可点。返回字符串时，调用方要把它同时用作 `title` 与
 * 界面上可见的说明——只挂 title 的话，用户不会去 hover 一个他不知道有问题的
 * 按钮（规格 23.1）。
 */
export function commandBlocker(
  command: AiCommand,
  state: {
    hasChapter: boolean;
    hasSelection: boolean;
    /** 章节是只读（预览态或已提交）。 */
    readOnly: boolean;
    /** 已有任务在跑。同时跑两个改写会让两份补丁指向同一段文字。 */
    running: boolean;
    /** 必需槽位未绑定时的原因。null 表示已就绪。 */
    notReady: string | null;
  },
): string | null {
  // 功能级受阻优先：它与当前状态无关，说别的都是次要的。
  if (command.blocked !== undefined) return command.blocked;

  if (!state.hasChapter) return '请先选择一个章节。';

  if (command.target === 'selection' && !state.hasSelection) {
    return '请先在正文里选中一段文字。';
  }

  // panel 类只是打开面板，只读与就绪状态都不影响它。
  if (command.kind === 'panel') return null;

  if (state.readOnly) {
    return '当前是预览或只读状态，双击左栏章节进入编辑后再操作。';
  }

  if (command.kind === 'insert') return null;

  /*
   * 未绑定必需槽位时不静默失败、也不回退到任何内置模型（规格 18.5、3.2）。
   * 原因由 readiness 给出，直接透出。
   */
  if (state.notReady !== null) return state.notReady;

  if (state.running) {
    /*
     * 不允许并发跑两个。
     *
     * 两个改写任务同时对同一段文字产出补丁时，先确认的那一条会改写
     * draft_content，于是后一条的 offset 指到了别的字上——而 RevisionPatch
     * 的 offset 校验只能发现「对不上」，不能告诉用户是这个原因。
     */
    return '已经有一个 AI 任务在跑。等它结束或取消它之后再来。';
  }

  return null;
}
