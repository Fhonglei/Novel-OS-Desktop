/**
 * 设计稿样式的作用域包裹层。
 *
 * ## 为什么需要它：一个只有真浏览器能发现的缺陷
 *
 * `styles/mockup.css` 整份包在 `.mk {}` 里，而它用的是 **CSS 嵌套**。
 * 嵌套里的 `.ov-split{…}` 编译出来是 `.mk & .ov-split`，也就是
 * **后代选择器**——`.mk` 必须是祖先，不能是同一个元素。
 *
 * 于是这样写是**不生效**的：
 *
 * ```tsx
 * <div className="mk ov-split three">   // ✗ 栅格根本没应用
 * ```
 *
 * 实测（安装态 CDP，见下）：
 *
 * ```
 * same-element = none
 * descendant   = 210px 900px 330px
 * ```
 *
 * 这个缺陷极其隐蔽：
 *
 * - **typecheck 管不到**——className 是字符串。
 * - **样式覆盖守卫管不到**——它只回答「这个类名有没有样式定义」，
 *   `.ov-split` 确实有定义，只是没匹配上这个元素。
 * - **组件测试管不到**——jsdom 不做布局，`getComputedStyle` 拿不到
 *   `gridTemplateColumns` 的真实计算值。968 例全绿的同时，屏幕上那些三栏
 *   其实是一列堆叠的。
 *
 * 只有在真浏览器里量 `getComputedStyle` 才看得见。
 *
 * ## 为什么用 display: contents
 *
 * 直接套一层普通 `<div className="mk">` 也能让选择器匹配上，但会**断掉高度链**：
 * 实测那种写法下 `.ov-split` 的高度从 600px 塌成 20px——因为设计稿给三栏的是
 * `height:100%`，而它现在参照的是包裹层，包裹层自己没有高度。
 *
 * `display: contents` 让包裹层从布局里消失（子元素直接参与祖父的布局），
 * 但 DOM 关系还在，所以后代选择器照样匹配。实测两者兼得：
 *
 * ```
 * contents-wrapper: cols=210px 860px 330px  kidWidths=210/860/330
 * plain-wrapper:    cols=210px 860px 330px  height=20   ← 高度塌了
 * ```
 *
 * 这也正是设计稿自己的写法——每个 `section.screen` 里面都套着一层
 * `<div style="display:contents">`。
 *
 * ## 什么时候不需要它
 *
 * 只在**内层**用设计稿类名时，`mk` 直接加在外层容器上就够了（那本来就是
 * 后代关系）。例如 `LeftRail` 的 `<nav className="mk side-pane-body">`：
 * `side-pane-body` 是本项目自己的类，内部的 `tree-head` / `tree-search`
 * 是后代，正常匹配。
 *
 * 需要它的场合只有一种：**设计稿的类名必须落在最外层那个元素上**
 * （`ov-split` / `cx-wrap` / `rv-wrap` / `ed-toolbar` 这些栅格容器）。
 */

interface Props {
  children: React.ReactNode;
}

export function MkScope({ children }: Props) {
  /*
   * `display: contents` 不能写进 CSS 类里再引用——那样又多一次「类名有没有
   * 匹配上」的不确定。内联样式在这里是最短的可靠路径，而且它与设计稿
   * 逐字一致（设计稿写的就是 style="display:contents"）。
   */
  return <div className="mk" style={{ display: 'contents' }}>{children}</div>;
}
