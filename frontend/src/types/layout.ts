/**
 * 工作台布局偏好类型（规格 18.1「三栏宽度可拖拽，可折叠左右栏，
 * 布局状态本地持久化」）。
 *
 * 这里刻意只描述「界面偏好」：栏宽、折叠、坞模式、专注模式。
 * 布局不是项目数据，只能落 localStorage，绝不写 SQLite，
 * 否则会污染项目导出导入。
 */

/** 侧栏标识。拖拽与折叠都按这个维度区分。 */
export type SidePane = 'left' | 'right';

/**
 * 右坞的五个模式（设计稿 `.dock-tabs`：助手 / 审阅 / 编辑部 / 上下文 / 日志）。
 *
 * assistant 放运行流与对话，inspector 放本章 Findings、Canon、伏笔，
 * editorial 放 31 个 Agent 的实时状态，context 放本次生成的上下文摘要，
 * log 放本章的 AI 调用时间线。
 * 改版前右栏是七个全折叠的抽屉，等于纯家具：七个空标题条平铺，
 * 没有任何一个能在不点开的情况下告诉用户「这里有没有东西」。
 *
 * 创作日志放在坞里而不是中栏：中栏是手稿，永不被替换（shell.css 原则 1）。
 * 设计稿把它画在中栏下半，那个位置在本外壳里不存在。
 *
 * ## `inspector` 这个名字
 *
 * 迁移前它叫 `review`。改成设计稿的 `inspector` 是为了与后端对齐——
 * 那一侧的数据来自 `inspector_router` / `inspectorClient`，而 `review` 同时
 * 又是 Agent 分组名（`agent_group = 'review'`，审校组）。两个不同的概念
 * 共用一个词，读代码时要靠上下文猜指的是哪个。
 *
 * 旧值仍在用户的 localStorage 里，由 `readDockMode` 迁移，见那里的说明。
 */
export type DockMode = 'assistant' | 'inspector' | 'editorial' | 'context' | 'log';

/** 持久化的布局偏好。读取时缺失字段由默认值补齐。 */
export interface LayoutPreferences {
  /** 左栏宽度（px，CSS 逻辑像素，高 DPI 下由浏览器缩放换算）。 */
  leftWidth: number;
  /** 右坞宽度（px）。 */
  rightWidth: number;
  leftCollapsed: boolean;
  rightCollapsed: boolean;
  /** 右坞当前模式。折叠后再展开要回到用户上次待的那一边。 */
  dockMode: DockMode;
  /**
   * 专注模式：只留手稿，两侧与状态线整体收掉。
   *
   * 刻意也持久化：用户按 Ctrl+Shift+F 进专注模式写了两小时，
   * 重启软件后回到满屏面板会让他再按一次——那是界面在忘事。
   */
  focusMode: boolean;
}

/** 单栏的宽度约束。中栏靠 grid 的 minmax 保底，不在这里描述。 */
export interface PaneWidthRange {
  min: number;
  max: number;
  /** 键盘调整时的步长（px）。拖拽的键盘替代路径用它。 */
  step: number;
}
