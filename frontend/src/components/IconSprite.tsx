/**
 * 图标 sprite，**原样搬运**自 `ui-mockup-redesign.html` 第 1007–1033 行。
 *
 * ## 为什么需要它
 *
 * 设计稿全篇用 `<svg><use href="#i-xxx"/></svg>` 画图标，25 个 symbol 定义在
 * 文件开头一个隐藏的 `<svg><defs>` 里。React 侧此前**一个 SVG 都没有**——
 * 图标位置全用字符顶着（品牌标是字母 `N`、折叠箭头是 `▾`）。
 *
 * 于是「照着设计稿做」在图标这一项上永远不可能达成：`<use>` 指向的 id
 * 在文档里不存在，浏览器静默画不出任何东西（不报错、不占位、也不留痕）。
 * 这是横跨全部 15 屏的系统性缺口，不是某一屏的问题，所以单独搬一次。
 *
 * ## 搬运规则与 mockup.css 相同
 *
 * 逐字一致，不「改进」。想换图标先改设计稿再重搬。
 * 唯一的改动是 `style` 写成 React 的对象形式——JSX 不接受字符串。
 *
 * ## 挂载位置
 *
 * `App` 的根，只此一处。`<use>` 是同文档引用，sprite 必须在 DOM 里，
 * 而且只能有一份——挂两次会得到重复 id，浏览器取第一个，
 * 表现为「改了图标没生效」。
 */

/** 25 个图标的名字。用联合类型而不是 string：拼错的名字画不出东西且不报错。 */
export type IconName =
  | 'search' | 'plus' | 'more' | 'close' | 'send' | 'check' | 'arrow' | 'play'
  | 'trash' | 'restore' | 'file' | 'cpu' | 'users' | 'db' | 'settings'
  | 'upload' | 'warn' | 'layers' | 'chart' | 'home' | 'book' | 'globe'
  | 'shield' | 'cloud' | 'diff';

/**
 * 画一个图标。
 *
 * `aria-hidden` 默认为真：图标旁边基本都有文字，读屏再读一遍图标名是噪音。
 * 纯图标按钮的可访问名由按钮自己的 `aria-label` 承担（设计稿也是这么写的）。
 */
export function Icon(
  { name, small = false, className, style }:
  {
    name: IconName;
    /** 设计稿的 `.icon-sm`：14px，用在按钮内与行内。默认 16px。 */
    small?: boolean;
    className?: string;
    style?: React.CSSProperties;
  },
) {
  const classes = [small ? 'icon-sm' : '', className ?? ''].filter(Boolean).join(' ');
  return <svg
    className={classes === '' ? undefined : classes}
    style={style}
    aria-hidden="true"
    focusable="false"
  ><use href={`#i-${name}`} /></svg>;
}

/**
 * sprite 本体。挂在 `App` 根上一次。
 *
 * 隐藏方式沿用设计稿：绝对定位 + 零尺寸 + 溢出隐藏。不用 `display:none`——
 * 那会让部分浏览器不解析 `<defs>` 里的 symbol，图标全部消失。
 */
export function IconSprite() {
  return <svg
    aria-hidden="true"
    style={{ position: 'absolute', width: 0, height: 0, overflow: 'hidden' }}
  ><defs>
    <symbol id="i-search" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></symbol>
    <symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14" /></symbol>
    <symbol id="i-more" viewBox="0 0 24 24"><circle cx="5" cy="12" r="1" fill="currentColor" stroke="none" /><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none" /><circle cx="19" cy="12" r="1" fill="currentColor" stroke="none" /></symbol>
    <symbol id="i-close" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18" /></symbol>
    <symbol id="i-send" viewBox="0 0 24 24"><path d="m4 4 16 8-16 8 3-8zM7 12h13" /></symbol>
    <symbol id="i-check" viewBox="0 0 24 24"><path d="m5 12 4 4L19 6" /></symbol>
    <symbol id="i-arrow" viewBox="0 0 24 24"><path d="M5 12h13M13 6l6 6-6 6" /></symbol>
    <symbol id="i-play" viewBox="0 0 24 24"><path d="m8 5 11 7-11 7z" /></symbol>
    <symbol id="i-trash" viewBox="0 0 24 24"><path d="M4 7h16M9 7V5h6v2M6 7l1 13h10l1-13M10 11v6M14 11v6" /></symbol>
    <symbol id="i-restore" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7M3 4v5h5" /></symbol>
    <symbol id="i-file" viewBox="0 0 24 24"><path d="M6 3h8l4 4v14H6zM14 3v5h5" /></symbol>
    <symbol id="i-cpu" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2" /><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3" /></symbol>
    <symbol id="i-users" viewBox="0 0 24 24"><path d="M16 20v-1.5A3.5 3.5 0 0 0 12.5 15h-5A3.5 3.5 0 0 0 4 18.5V20M10 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM16 5.2a3 3 0 0 1 0 5.6M17 15h1.5a3.5 3.5 0 0 1 3.5 3.5V20" /></symbol>
    <symbol id="i-db" viewBox="0 0 24 24"><ellipse cx="12" cy="6" rx="8" ry="3" /><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" /></symbol>
    <symbol id="i-settings" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3.2" /><path d="M12 3v2.5M12 18.5V21M4.6 7.5l2.2 1.3M17.2 15.2l2.2 1.3M4.6 16.5l2.2-1.3M17.2 8.8l2.2-1.3" /></symbol>
    <symbol id="i-upload" viewBox="0 0 24 24"><path d="M12 16V4m-5 5 5-5 5 5M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /></symbol>
    <symbol id="i-warn" viewBox="0 0 24 24"><path d="M12 3 2 20h20L12 3zM12 9v5M12 17h.01" /></symbol>
    <symbol id="i-layers" viewBox="0 0 24 24"><path d="m12 3 9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5" /></symbol>
    <symbol id="i-chart" viewBox="0 0 24 24"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2" /></symbol>
    <symbol id="i-home" viewBox="0 0 24 24"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" /></symbol>
    <symbol id="i-book" viewBox="0 0 24 24"><path d="M4 4.5A2.5 2.5 0 0 1 6.5 2H20v17H6.5A2.5 2.5 0 0 0 4 21.5z" /><path d="M4 4.5v17M7 6h8" /></symbol>
    <symbol id="i-globe" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c2.1 2.4 3.2 5.4 3.2 9s-1.1 6.6-3.2 9c-2.1-2.4-3.2-5.4-3.2-9S9.9 5.4 12 3z" /></symbol>
    <symbol id="i-shield" viewBox="0 0 24 24"><path d="M12 3l7 3v6c0 4.5-3 7.7-7 9-4-1.3-7-4.5-7-9V6z" /></symbol>
    <symbol id="i-cloud" viewBox="0 0 24 24"><path d="M7 18h10a4 4 0 0 0 .5-8 6 6 0 0 0-11.6 1.5A3.5 3.5 0 0 0 7 18z" /></symbol>
    <symbol id="i-diff" viewBox="0 0 24 24"><path d="M12 3v18M5 8h5M5 16h5M14 12h5" /></symbol>
  </defs></svg>;
}
