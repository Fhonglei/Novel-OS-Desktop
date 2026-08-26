/**
 * `mk` 作用域守卫。
 *
 * ## 守的是一类「加一个类名就把布局压塌」的事故
 *
 * `styles/mockup.css` 整份包在 `.mk` 里，因为设计稿与本项目有 **51 个同名类**
 * （`.shell` / `.dock-tabs` / `.tag` / `.dot` / `.hint` …）。`.mk` 下的规则
 * 特异性是 (0,2,0)，压得过项目自己的全局规则 (0,1,0)。
 *
 * 这带来一个很容易踩的坑：**给一个本项目已有同名类的容器加 `mk`，
 * 会让设计稿那条规则接管它**。而两边的结构未必一样。
 *
 * 实际发生过一次（`mockup.css` 文件头记着）：设计稿的
 * `.shell{grid-template-columns:268px 1fr 360px}` 压在本项目那个「顶栏 + 主体 +
 * 状态线」的 `.shell` 上，右坞标签与状态线全被挤进顶栏一行。
 *
 * 迁移工作区时又差点踩第二次：本项目的 `.shell-main` 是**五列**
 * （左栏 · 分隔条 · 手稿 · 分隔条 · 坞），设计稿的 `.shell` 是三列。
 * 给 `.shell` 加 `mk` 会让两条可拖拽的分隔条所在的列直接消失。
 *
 * ## 为什么必须是静态守卫
 *
 * jsdom 不做布局——`getComputedStyle` 的 `gridTemplateColumns` 在它那里
 * 拿不到真实计算值。所以渲染测试**永远发现不了**这类事故：组件照样挂载、
 * 断言照样绿，只有真跑起来才看得见列塌了。
 *
 * 这条守卫因此只做一件静态的事：**盯住那几个「同名且结构不同」的类名，
 * 不许它们与 `mk` 出现在同一个 className 里。**
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const MOCKUP_CSS = join(SRC_DIR, 'styles', 'mockup.css');

/**
 * 加了 `mk` 就会被设计稿接管、而两边结构不同的类名。
 *
 * 判据不是「同名」而是「同名**且**本项目的结构与设计稿不一致」——
 * 同名但结构一致的（`.tag` / `.dot` / `.hint` / `.btn`）正是迁移要用的，
 * 拦它们等于拦掉整个迁移。
 */
const FORBIDDEN_WITH_MK: { cls: string; why: string }[] = [
  {
    cls: 'shell',
    why: '本项目 .shell 是「顶栏 + 主体 + 状态线」三行；设计稿 .shell 是三列栅格。'
      + '加 mk 会让状态线与右坞被挤进顶栏一行（mockup.css 文件头记录的原始事故）。',
  },
  {
    cls: 'shell-main',
    why: '本项目 .shell-main 是五列（含两条可拖拽分隔条）；设计稿没有分隔条。'
      + '加 mk 会让分隔条所在的列消失，侧栏也不再可拖。',
  },
  {
    cls: 'status-line',
    why: 'StatusLine 横跨三栏，而设计稿的 .ed-footer 在中栏内部。'
      + '加 mk 会让它按中栏宽度排版。',
  },
  {
    cls: 'manuscript-scroll',
    why: '设计稿 .ed-paper 硬编码 font: 15px/2.18；本项目的字体/字号/行距是'
      + '运行时 CSS 变量（编辑器设置页在用）。加 mk 会让那些设置静默失效——'
      + '那是功能回归，不是视觉差异。',
  },
];

function walk(dir: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) found.push(...walk(full));
    else if (entry.name.endsWith('.tsx') && !entry.name.includes('.test.')) found.push(full);
  }
  return found;
}

/** 一处 className 的原始文本（含模板串与条件表达式）。 */
function classNameValues(text: string): string[] {
  const values: string[] = [];
  for (const match of text.matchAll(/className=(?:"([^"]*)"|\{((?:[^{}`]|`[^`]*`)*)\})/g)) {
    values.push((match[1] ?? match[2] ?? ''));
  }
  return values;
}

describe('mk 作用域', () => {
  it('mockup.css 仍然整份包在 .mk 里', () => {
    /*
     * 这一条是下面所有断言的前提。哪天有人把 `.mk {` 那层去掉，
     * 设计稿的 51 个同名类会全局生效，而本守卫的清单就完全不够用了。
     */
    const css = readFileSync(MOCKUP_CSS, 'utf8');
    expect(css).toContain('.mk {');
    // @keyframes 提到作用域外是刻意的（不能嵌套），所以它在 .mk 之前。
    expect(css.indexOf('@keyframes')).toBeLessThan(css.indexOf('.mk {'));
  });

  it('结构不同的同名类不与 mk 同时出现在一个 className 里', () => {
    const violations: string[] = [];

    for (const file of walk(SRC_DIR)) {
      const rel = relative(SRC_DIR, file).replace(/\\/g, '/');
      for (const value of classNameValues(readFileSync(file, 'utf8'))) {
        // 只看确实带 mk 的那些 className。
        if (!/\bmk\b/.test(value)) continue;
        for (const rule of FORBIDDEN_WITH_MK) {
          if (new RegExp(`\\b${rule.cls}\\b`).test(value)) {
            violations.push(`  ${rel}\n    className 里同时有 mk 与 .${rule.cls}\n    ${rule.why}`);
          }
        }
      }
    }

    expect(violations, [
      `${violations.length} 处把 mk 加在了会被设计稿压塌的容器上：`,
      ...violations,
      '',
      'jsdom 不做布局，所以这类事故渲染测试查不出来——组件照样挂载、断言照样绿，',
      '只有真跑起来才看得见列塌了。',
      '正确做法：mk 加在那一栏的内层容器上，不加在这些跨栏骨架上。',
    ].join('\n')).toEqual([]);
  });

  it('工作区三栏的骨架类确实没有 mk（回归锁）', () => {
    /*
     * 上一条是通用规则，改个类名就绕过去了。这几个是真出过问题或差点出问题的
     * 具体位置，按文件钉住。
     */
    const shell = readFileSync(join(SRC_DIR, 'layouts', 'DesktopShell.tsx'), 'utf8');
    for (const value of classNameValues(shell)) {
      if (/\bshell\b|\bshell-main\b/.test(value)) {
        expect(/\bmk\b/.test(value), `DesktopShell 的 ${value} 不该带 mk`).toBe(false);
      }
    }

    // 坞标签条用 MkScope 包裹（见下一条为什么不能同元素）。
    expect(shell).toContain('<MkScope><div className="dock-tabs"');
  });

  /**
   * 设计稿类名**不能与 mk 同元素**——这是比上面那条更普遍的一个坑。
   *
   * `mockup.css` 用 CSS 嵌套，编译出来是 `.mk & .ov-split`，即**后代选择器**。
   * 所以 `className="mk ov-split three"` 根本不匹配，栅格完全没应用。
   *
   * 安装态实测（这是发现它的唯一途径）：
   *
   * ```
   * same-element = none
   * descendant   = 210px 900px 330px
   * ```
   *
   * 这个坑踩过一次：整轮迁移有 13 处这么写，968 例单元测试全绿，而屏幕上
   * 那些三栏其实是一列堆叠的。jsdom 不做布局，`getComputedStyle` 拿不到
   * `gridTemplateColumns` 的真实值，所以渲染测试**永远发现不了**。
   *
   * 正确写法是 `<MkScope>`（`display:contents` 的包裹层，见 MkScope.tsx）。
   */
  it('设计稿的栅格容器类不与 mk 同元素', () => {
    /*
     * 只列**必须落在最外层元素上**的那些设计稿类。内层用的（`sec` / `tag` /
     * `kv` / `tree-head` …）本来就是后代关系，正常匹配，不该拦。
     */
    const gridClasses = [
      'ov-split', 'cx-wrap', 'rv-wrap', 'ed-toolbar', 'ed-tab',
      'dock-tabs', 'mcards', 'note',
    ];
    const violations: string[] = [];

    for (const file of walk(SRC_DIR)) {
      const rel = relative(SRC_DIR, file).replace(/\\/g, '/');
      // MkScope 自己的文件头里举了反例，跳过。
      if (rel === 'components/MkScope.tsx') continue;
      for (const value of classNameValues(readFileSync(file, 'utf8'))) {
        if (!/\bmk\b/.test(value)) continue;
        for (const cls of gridClasses) {
          if (new RegExp(`\\b${cls}\\b`).test(value)) {
            violations.push(`  ${rel}: className="${value}" —— .${cls} 与 mk 同元素，不匹配`);
          }
        }
      }
    }

    expect(violations, [
      `${violations.length} 处把设计稿类名与 mk 写在同一个元素上：`,
      ...violations,
      '',
      'mockup.css 是 CSS 嵌套，编译成 `.mk & .x` 后代选择器——同元素不匹配，',
      '样式完全不生效，而 jsdom 测不出来（它不做布局）。',
      '改用 <MkScope>：display:contents 的包裹层，既让选择器匹配又不断高度链。',
    ].join('\n')).toEqual([]);
  });
});
