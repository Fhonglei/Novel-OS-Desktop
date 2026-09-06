/**
 * 「类名只在 `.mk` 里有定义，却被用在 `.mk` 之外」的检测。
 *
 * ## 守的是哪一类事故
 *
 * `mkScope.test.ts` 守的是反方向：**不该加 `mk` 的容器加了 `mk`**，结果
 * 设计稿的规则接管了结构不同的元素，把布局压塌。
 *
 * 这里守的是另一头：**元素用了只在 `.mk` 作用域里有定义的类名，而它的
 * 祖先里没有 `.mk`**。后果是那个类名一点样式都拿不到。同一个坑踩过两次：
 *
 * 1. 控制台空态手搓 `.state-box`，两段文字写的是稿的裸类名 `.why` / `.next`
 *    （项目自己的是 `.state-why` / `.state-next`）——两段和正文一个字号。
 * 2. 运行日志的结果标记用 `log-ok` / `log-warn`（只在 mockup.css:359 的 `.mk`
 *    内定义），于是四种状态**全是同一个灰色**：源码看着分了级，屏幕上分不出来。
 *
 * 两次的共同点是**不报错、不崩、测试全绿**——CSS 规则确实存在，只是没匹配
 * 上任何元素。`bits.css` 给子件加 `state-` 前缀正是为了避免这类误用。
 *
 * ## 为什么必须看渲染树而不是文件文本
 *
 * 作用域是**运行时的祖先关系**。`AssetDetailPane.tsx` 自己不写 MkScope，
 * 但它由 `BibleOverlay.tsx:124` 渲染，那一屏整屏包在 MkScope 里。按文件判
 * 会把这一类全判成违规——实测过一次，7 个候选全是假阳性。
 *
 * 所以这条守卫只做结构判断：元素带没带 mk 专属类名、祖先链里有没有 `.mk`。
 * 不需要 `getComputedStyle`——vitest 配置里 `css: false`，jsdom 拿不到样式表。
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const STYLES_DIR = join(dirname(dirname(fileURLToPath(import.meta.url))), 'styles');

/** 整份包在 `.mk` 里的样式表。其余样式表里的定义都算全局可用。 */
const SCOPED_SHEET = 'mockup.css';

/** 除 `SCOPED_SHEET` 外还要读的样式表：它们提供「这个类名也有非 mk 定义」的证据。 */
const GLOBAL_SHEETS = [
  'tokens.css', 'mockup-tokens.css', 'base.css', 'controls.css', 'bits.css',
  'shell.css', 'browser.css', 'manuscript.css', 'dock.css', 'overlay.css',
  'settings.css', 'panels.css', 'console.css', 'knowledge.css', 'agents.css',
  'stats.css', 'home.css',
];

/**
 * 从一段 CSS 里取出所有出现过的类名。
 *
 * **注释必须先剥掉。** 本项目的样式表注释密度很高，而且惯例是在注释里直接
 * 写类名讨论决策（「统一到 `.btn primary`」「原先是 `.home-quick .btn-primary`」）。
 * 不剥的话这些名字会被算成「有非 mk 定义」，从 mkOnly 差集里减掉——于是
 * 守卫对它们永远闭嘴。
 *
 * 这不是假想：`.btn` / `.primary` / `.small` 三个名字就是这么被漏掉的。它们
 * 的真实定义只在 mockup.css 的 `.mk {}` 内，而 controls.css 的文件头注释里
 * 出现过 `.btn primary`，守卫因此判定它们全局可用。实测后果是 `.mk` 外 10 处
 * `.btn` 一条稿规则都没吃到，主按钮与次按钮同色同高（修法见 controls.css
 * 那份全局定义）。
 *
 * 字符串也一起剥：`content: '.foo'` 里的点不是选择器。
 */
function classesIn(css: string): Set<string> {
  const code = css
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/'[^']*'|"[^"]*"/g, ' ');
  const found = new Set<string>();
  for (const match of code.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) {
    found.add(match[1]!);
  }
  return found;
}

/**
 * 只在 `.mk` 后代位置有定义的类名。
 *
 * 用差集而不是逐条判断：同一个类名在两边都有定义（`log-warn` /
 * `log-info` 就是这样，mockup.css 与 panels.css 各有一份）时，它在
 * `.mk` 外照样拿得到样式，不该算违规。差集天然处理这种情况。
 */
export function computeMkOnlyClasses(): Set<string> {
  const scoped = new Set<string>();
  const sheet = readFileSync(join(STYLES_DIR, SCOPED_SHEET), 'utf8');

  /*
    按 `}` 切块拿「选择器 + 声明」的粗粒度单元。mockup.css 用了 CSS 嵌套，
    精确解析要写个 parser；而这里只需要知道「这个类名出现在 mockup.css 里」——
    整份文件都在 `.mk {}` 内，所以出现即等于 mk 专属候选。
  */
  for (const name of classesIn(sheet)) scoped.add(name);
  scoped.delete('mk');

  const global = new Set<string>();
  for (const file of GLOBAL_SHEETS) {
    let css: string;
    try {
      css = readFileSync(join(STYLES_DIR, file), 'utf8');
    } catch {
      // 样式表被改名或删掉时不让守卫整体失效——少一份证据只会让它更严格。
      continue;
    }
    for (const name of classesIn(css)) global.add(name);
  }

  const mkOnly = new Set<string>();
  for (const name of scoped) {
    if (!global.has(name)) mkOnly.add(name);
  }
  return mkOnly;
}

export interface MkScopeViolation {
  /** 拿不到样式的类名。 */
  className: string;
  /** 从违规元素往上到 body 的简短路径，用来定位是哪一块。 */
  path: string;
}

/** 从元素往上拼一条短路径。只取标签名与第一个类名，够定位就行。 */
function pathOf(element: Element): string {
  const parts: string[] = [];
  let node: Element | null = element;
  while (node !== null && node.tagName !== 'BODY') {
    const first = node.classList.item(0);
    parts.unshift(first === null ? node.tagName.toLowerCase() : `${node.tagName.toLowerCase()}.${first}`);
    node = node.parentElement;
  }
  return parts.join(' > ');
}

/**
 * 在一棵已渲染的树里找违规元素。
 *
 * 用 `closest('.mk')` 而不是自己往上走：MkScope 渲染的是一个
 * `className="mk"` 且 `display: contents` 的 div——它在 DOM 里是真实存在的
 * 祖先（`display: contents` 只影响盒模型，不影响树），所以 `closest` 找得到。
 */
export function findMkScopeViolations(root: ParentNode, mkOnly: Set<string>): MkScopeViolation[] {
  const violations: MkScopeViolation[] = [];
  for (const element of root.querySelectorAll('[class]')) {
    if (element.closest('.mk') !== null) continue;
    for (const name of element.classList) {
      if (mkOnly.has(name)) {
        violations.push({ className: name, path: pathOf(element) });
      }
    }
  }
  return violations;
}
