/**
 * 桌面外壳的 UI 类型（规格 18.6）。
 */

/**
 * 实际生效的主题。只有两个值——`<html data-theme>` 上永远只出现这两个之一，
 * 所以 tokens.css 不需要为「跟随系统」多写一套变量。
 */
export type Theme = 'dark' | 'light';

/**
 * 用户选的档位。比 `Theme` 多一个 `system`。
 *
 * 设置页的三选一绑这个；`system` 由 `useTheme` 解析成 dark 或 light
 * 之后才写到 DOM。默认深色（规格 18.6），所以没有存储值时不去读系统偏好。
 */
export type ThemeMode = Theme | 'system';

/**
 * 顶层两个位置：驾驶舱与工作区。
 *
 * 不引路由库：只有两个位置，且都不需要 URL 可分享（桌面应用没有地址栏）。
 * 加一个 react-router 会为两个分支引入一整套依赖与 history 抽象。
 *
 * 放在这里而不是 `App.tsx`：`useLastPlace` 要用它，而 `App` 又要用那个 hook，
 * 声明留在 App 里就成了循环引用。
 */
export type Place = 'home' | 'workspace';

/**
 * 覆盖层。
 *
 * ## 为什么这些不是中栏标签
 *
 * 改版前中栏有 9 个标签，其中只有 3 个是工作区（编辑器 / AI Studio /
 * 生成向导），其余 6 个是配置与参考面，却与编辑器平级。点开
 * 「Prompt 编辑器」写作区就整块消失了。
 *
 * 现在手稿常驻中栏永不被替换：
 *   - 向导是「进去、走完、出来」的东西 → 覆盖层
 *   - 参考面与配置是偶尔查一次的东西 → 覆盖层，从命令面板进
 * AI Studio 变成右侧的坞，不在这个联合类型里。
 */
/**
 * 打开设置覆盖层时要落在哪个控件上。
 *
 * ## 为什么「打开设置」不够
 *
 * 设置面板是一屏很长的东西：左栏八页，而**云端传输告知那一段常驻在
 * 当前页内容的最下面**（不属于任何一页）。面板默认落在模型管理页，
 * 于是「请先在设置中同意云端传输告知」这句提示把用户送进设置之后，
 * 他看到的是一屏模型列表——那枚同意按钮在 2551px 之外，得往下滚一屏半。
 * 提示说对了原因、也给了去处，用户仍然到不了目的地。
 *
 * 所以拦截提示传的不是「打开设置」而是「打开设置并落在这个控件上」：
 *   - `consent`    云端传输告知那一段（未同意时的落点）
 *   - `assignment` 模型路由页（必需槽位未绑定时的落点）
 *   - `usage`      调用统计页（token 与费用入口）
 *   - `memory`     记忆系统页（参考资料的嵌入模型入口）
 *
 * 两种成因的落点必须分开：缺绑定的用户被送到同意区段、或缺授权的用户
 * 被送到模型路由页，都是把他丢在一个与刚点的按钮无关的地方。
 *
 * `null` 表示「没有特定目标」——顶栏那枚齿轮、命令面板进来的用户没有被
 * 任何东西拦住，不该被抢走焦点。
 */
export type SettingsFocus = 'consent' | 'assignment' | 'usage' | 'memory';

export type OverlayView =
  | 'wizard'
  | 'prompts'
  | 'craft'
  | 'style'
  | 'patches'
  | 'canon'
  | 'archive'
  | 'settings'
  | 'bible'
  | 'asset-proposals'
  | 'context'
  | 'console'
  /*
   * 顶栏导航里三个还没做的去处（信息架构见 layouts/navDestinations.ts）。
   *
   * 它们做成覆盖层而不是空白页，是因为「点了要有反应，且那个反应要说清
   * 为什么还没有」。做成 OverlayView 还有一个附带好处：devResidue 那条
   * `it.each(Object.keys(OVERLAY_TITLES))` 会自动把它们的说明文案也扫一遍，
   * 不会漏进「将读取…」这类将来时占位。
   */
  | 'knowledge'
  | 'agents'
  | 'stats'
  /* 通用设置：主题、排版、默认行为。与「模型与设置」分开——那边管用哪个模型。 */
  | 'prefs'
  /* 当前作品的创作参数、文风与导出入口。 */
  | 'project-settings'
  /*
   * 冷启动向导：新建项目并一次填完创作参数（规格 29.1）。
   *
   * 与 `wizard`（章节生成向导）是两件事，名字容易混：这个建**项目**，
   * 那个写**一章**。顶栏那个一行输入框的「新建项目」保留——写到一半要开新项目时
   * 那条最快，这一屏是给「要把题材、字数、视角一次配好」用的。
   */
  | 'coldstart'
  /*
   * 导入旧稿：把 txt / md 旧文按章节标题切开，写成草稿章节（规格 5.3、29.1 第 2 步 c）。
   *
   * 与设定里的「导入设定文档」不是一件事：那边调模型抽设定提案，这边不调模型，
   * 产物是卷章树里的草稿章节。
   */
  | 'manuscript-import';

/** 覆盖层的中文标题。命令面板与覆盖层头部共用一份，避免两处分叉。 */
export const OVERLAY_TITLES: Record<OverlayView, string> = {
  wizard: '章节生成向导',
  prompts: 'Prompt 编辑器',
  // 三个英文名改中文：CraftReference / StyleProfile / RevisionPatch
  // 夹在中文标签里，用户读到的是三个不知道是什么的词。
  craft: '创作基线',
  style: '文风档案',
  patches: '修订记录',
  canon: 'Canon 变更确认',
  archive: '导出与还原点',
  settings: '模型与设置',
  bible: '设定',
  'asset-proposals': '待确认设定',
  context: '上下文明细',
  console: '运行日志与任务',
  knowledge: '知识库',
  agents: 'Agent 中心',
  stats: '数据统计',
  prefs: '设置',
  'project-settings': '作品设置',
  coldstart: '新建项目',
  'manuscript-import': '导入旧稿',
};

/**
 * 耗时操作状态（规格 18.6「所有耗时操作必须有进度、可取消、有错误提示」）。
 *
 * cancelling 与 idle 分开：用户点了取消但 fetch 还没落地时，
 * 界面必须显示「正在取消」，不能立刻装作没事发生。
 */
export type OperationStatus = 'idle' | 'running' | 'cancelling' | 'error';

/** 当前操作的公共承载。流式生成向导直接复用这套状态。 */
export interface OperationState {
  status: OperationStatus;
  /** 正在做什么，用于进度提示。idle 时为 null。 */
  label: string | null;
  /** 面向用户的中文错误（规格 23.1）。 */
  error: string | null;
  /** 成功或提示信息。 */
  notice: string | null;
  /** 当前操作是否可取消：只有前端 fetch 仍在等待时才为 true。 */
  cancellable: boolean;
}

/** 控制台日志级别。 */
export type ConsoleLevel = 'info' | 'warn' | 'error';

/** 运行日志条目。只记录前端自己的操作，不记录令牌与正文。 */
export interface ConsoleEntry {
  id: string;
  level: ConsoleLevel;
  message: string;
  /** 本地时间字符串，形如 16:04:05。 */
  time: string;
}
