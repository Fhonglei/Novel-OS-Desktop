/**
 * 顶栏（恒定深色 chrome）的前景守卫。
 *
 * ## 它守的是哪一类缺陷
 *
 * `.top-bar` 的底色**写死**在 shell.css 里（`#090d14`），不跟主题走；胶囊
 * 自己的底 `#0c111a` 同理。但栏内大量规则的前景用的是跟主题翻转的
 * `--ink-*` / `--warn` / `--accent` 这些令牌。深色主题下两边同向，看不出问题；
 * 切到浅色，底还是深的、字翻成了深的——前景和底叠在一起。
 *
 * 2026-09-06 走查实测：浅色主题下顶栏的「待确认 N」字样是 **1.21:1**
 * （shell.css 的 `.status-pill b` 用 `--ink-1`）。走查只记了三处，实际
 * 同一个陷阱在这一片里约 20 处：语义色胶囊（`.is-warn` 2.86:1、
 * `.is-down` 2.56:1、`.is-alert` 2.95:1）、状态点（2.41:1，图形档要 3:1）、
 * hover 底（浅色下 `--panel-2` 是近白，压在深栏上是一块亮斑）、
 * 栏底那条 `--ed-line`（浅色下变亮线）。
 *
 * ## 为什么 check-contrast.py 看不见这一类
 *
 * 那个脚本（规格 18.6 承诺的「实算脚本」）算的是 **tokens.css 内部的色对**：
 * 令牌 A 压在令牌 B 上。而这里的组合是「底色是别的文件里的字面量、前景是
 * 跟主题走的令牌」——跨文件，且底色根本不在它读的那份表里。于是脚本报
 * 「全部达到 WCAG AA」的同时，屏幕上有个 1.21:1 的顶栏。
 *
 * 这条守卫补的就是那个盲区，并且它在前端全量里跑（脚本是手动的，不进绿线）。
 *
 * ## 修的方向：给 chrome 一套不跟主题翻的前景令牌
 *
 * 不是把这三处的对比度调好——那样第四处照样会长出来。tokens.css 里现在有
 * 一组 `--chrome-*`，只在 `:root` 定义、**浅色块里刻意不覆写**。栏内规则
 * 一律用它们。第一条断言扫的就是这个：chrome 作用域内不允许出现任何跟主题
 * 翻转的令牌，不管它今天算出来是多少。
 *
 * 刻意不用降 opacity 处理次要文字：这套底色下前景与底会一起塌向父层，
 * 差被同比压缩（tokens.css 对 `--ink-disabled` 的注释里有实测的 2.30:1）。
 * 第四条断言把这条钉死。
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const STYLES_DIR = join(SRC_DIR, 'styles');

/** 正文 AA。 */
const NORMAL_TEXT = 4.5;
/** 大字与图形 AA。 */
const GRAPHIC = 3.0;

function css(name: string): string {
  return readFileSync(join(STYLES_DIR, name), 'utf8');
}

/** 剥注释。否则注释里提到的令牌名会被当成真的声明。 */
function stripComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, '');
}

/**
 * 读出深色与浅色两套令牌值。
 *
 * 与 check-contrast.py 的 `parse_tokens` 同一套做法（正则而非完整 CSS 解析：
 * 这个文件的结构由本项目维护，为读几个十六进制值引一个解析器不值得），
 * 但多做一步 —— **浅色是叠在深色之上的**：`:root[data-theme='light']` 只覆写
 * 它自己声明的那些，其余照旧继承 `:root`。
 *
 * 这一步是本守卫的地基：只在 `:root` 定义、浅色块里不出现的令牌
 * （`--chrome-*` 就是这么定义的），两套里解出来必须是同一个值，
 * 于是「跟不跟主题翻」变成一个可判定的问题，而不是靠读注释相信。
 */
function themeTokens(): { dark: Record<string, string>; light: Record<string, string> } {
  const text = css('tokens.css');
  const collect = (block: string): Record<string, string> => {
    const found: Record<string, string> = {};
    for (const match of block.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
      const name = match[1];
      const value = match[2];
      if (name === undefined || value === undefined) continue;
      found[name] = value.trim();
    }
    return found;
  };

  const dark: Record<string, string> = {};
  const lightOnly: Record<string, string> = {};
  for (const match of text.matchAll(/:root(?!\[)\s*\{([\s\S]*?)\n\}/g)) {
    if (match[1] !== undefined) Object.assign(dark, collect(match[1]));
  }
  for (const match of text.matchAll(/:root\[data-theme='light'\]\s*\{([\s\S]*?)\n\}/g)) {
    if (match[1] !== undefined) Object.assign(lightOnly, collect(match[1]));
  }

  // 读不到就直接失败，不静默用半份表算出「达标」。
  expect(Object.keys(dark).length).toBeGreaterThan(40);
  expect(Object.keys(lightOnly).length).toBeGreaterThan(20);

  return { dark, light: { ...dark, ...lightOnly } };
}

/**
 * 取一个令牌的最终值，跟着 `var(--other)` 一层层解开。
 *
 * 需要它是因为令牌里有别名（`--ink-disabled: var(--ink-3)` 声明的是意图而不是
 * 又抄一遍色值）。解不开返回 null，由调用处决定当失败还是跳过。
 */
function resolve(values: Record<string, string>, name: string, depth = 0): string | null {
  if (depth > 8 || !(name in values)) return null;
  const raw = (values[name] ?? '').trim();
  const alias = /^var\(\s*(--[\w-]+)\s*\)$/.exec(raw);
  if (alias !== null) return resolve(values, alias[1] ?? '', depth + 1);
  return raw;
}

function lin(channel: number): number {
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
}

function rgbOf(value: string): [number, number, number] {
  let raw = value.trim().replace(/^#/, '');
  if (raw.length === 3) raw = [...raw].map(ch => ch + ch).join('');
  return [0, 2, 4].map(i => parseInt(raw.slice(i, i + 2), 16)) as [number, number, number];
}

function luminance(rgb: [number, number, number]): number {
  const [r, g, b] = rgb.map(channel => lin(channel / 255)) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function ratio(fg: string, bg: string): number {
  const a = luminance(rgbOf(fg));
  const b = luminance(rgbOf(bg));
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

/** `rgba(r, g, b, .14)` 压在不透明底上的实际颜色。半透明底必须先合成再算。 */
function composite(over: string, base: string): string {
  const parts = /rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)(?:[\s,/]+([\d.]+))?\s*\)/.exec(over.trim());
  if (parts === null) return over;
  const alpha = parts[4] === undefined ? 1 : Number(parts[4]);
  const baseRgb = rgbOf(base);
  const hex = [1, 2, 3]
    .map(i => Math.round(Number(parts[i]) * alpha + (baseRgb[i - 1] ?? 0) * (1 - alpha)))
    .map(channel => channel.toString(16).padStart(2, '0'))
    .join('');
  return `#${hex}`;
}

interface Rule {
  file: string;
  selector: string;
  /** 声明列表，属性名小写。 */
  decls: { prop: string; value: string }[];
}

/**
 * 把几个样式表拍平成规则列表。
 *
 * 只匹配**最内层**的块（花括号里不再有花括号），于是 `@media` 自动被拍平
 * （它的 body 含花括号，匹配不到它自己，只匹配到里面的规则）。`@keyframes`
 * 先整块剥掉：它的「选择器」是 `0%, 100%` 这种，不是选择器，混进来只会噪声。
 */
function rules(files: string[]): Rule[] {
  const found: Rule[] = [];
  for (const file of files) {
    const text = stripComments(css(file)).replace(/@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, '');
    for (const [, selector, body] of text.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
      const decls = (body ?? '')
        .split(';')
        .map(part => part.trim())
        .filter(part => part.includes(':'))
        .map(part => {
          const at = part.indexOf(':');
          return { prop: part.slice(0, at).trim().toLowerCase(), value: part.slice(at + 1).trim() };
        })
        // 自定义属性声明（`--x: y`）不是前景/底色的应用点，跳过。
        .filter(decl => !decl.prop.startsWith('--'));
      if (decls.length > 0) {
        found.push({ file, selector: (selector ?? '').trim().replace(/\s+/g, ' '), decls });
      }
    }
  }
  // 哨兵：解析路径一旦坏掉（正则失配、文件改名），下面所有断言都会「零违规通过」。
  // 按文件数缩放，别写死一个只对当前调用点成立的数。
  expect(found.length).toBeGreaterThan(20 * files.length);
  return found;
}

/** 会把颜色落到像素上的属性。`box-shadow` 在这里当图形色（顶栏当前项的下划线）。 */
const COLOR_PROPS = new Set([
  'color', 'background', 'background-color', 'border-color', 'border', 'border-top',
  'border-bottom', 'border-left', 'border-right', 'box-shadow', 'outline-color', 'fill', 'stroke',
]);

/**
 * 只属于 chrome 的类名。选择器里出现其中任何一个，这条规则就落在恒定深底上。
 *
 * 刻意只列**专属**类名。像 `.btn-icon` / `.dot` 这种通用件也渲染在顶栏里，
 * 但它们同时出现在几十个主题化面板上，不能一概禁止用主题令牌——那一类由
 * 第五条断言单独管：要求顶栏内有一条限定作用域的覆写。
 */
const CHROME_CLASSES = [
  'top-bar', 'top-actions', 'brand', 'brand-mark', 'brand-name', 'proj-btn', 'top-bar-chapter',
  'nav-rail', 'nav-item', 'nav-tag', 'status-pill', 'pill-count', 'pill-warn', 'status-summary',
];

/**
 * 排除项：`.status-popover`。
 *
 * 它由 TopBar 渲染、DOM 上是 `.top-bar` 的直接子节点，但它**自己声明了不透明
 * 底色**（`background: var(--bg)`），所以它内部不在恒定深底上，用主题令牌是对的。
 * 这条排除不写死，由 `it('浮层自己声明了底色…')` 现场验证。
 */
const POPOVER_SELECTOR = '.status-popover';

function isChromeSelector(selector: string): boolean {
  if (selector.includes(POPOVER_SELECTOR)) return false;
  return CHROME_CLASSES.some(name => new RegExp(`\\.${name}(?![\\w-])`).test(selector));
}

/** 声明值里引用到的令牌名。 */
function tokensIn(value: string): string[] {
  return [...value.matchAll(/var\(\s*(--[\w-]+)/g)].map(match => match[1] ?? '');
}


/** 这个令牌跟主题翻转吗。跟着别名链解，两套值不同即为翻转。 */
function flips(name: string, themes: ReturnType<typeof themeTokens>): boolean {
  const dark = resolve(themes.dark, name);
  const light = resolve(themes.light, name);
  if (dark === null || light === null) return false;
  return dark !== light;
}

/** 顶栏这一片涉及的样式表。 */
const CHROME_FILES = ['shell.css', 'controls.css', 'bits.css'];

/** 渲染顶栏的两个组件。类名从这里取，不在测试里手列。 */
const CHROME_SOURCES = [
  join(SRC_DIR, 'layouts', 'TopBar.tsx'),
  join(SRC_DIR, 'layouts', 'NavRail.tsx'),
];

/**
 * 顶栏组件里出现的类名。
 *
 * 先剥注释（本项目注释大量用反引号引类名，不剥会把注释里提到的名字当成在用），
 * 再取所有字符串字面量、按空白拆开。`PILL_DOT` 那种「状态 → 类名」的常量表
 * 也是字符串字面量，所以一并拿到。
 */
function chromeClassNames(): Set<string> {
  const names = new Set<string>();
  for (const file of CHROME_SOURCES) {
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/^[ \t]*\/\/.*$/gm, ' ');
    for (const match of text.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`\n]*)`/g)) {
      const value = match[1] ?? match[2] ?? match[3] ?? '';
      for (const token of value.split(/\s+/)) {
        if (/^[a-z][\w-]*$/.test(token)) names.add(token);
      }
    }
  }
  return names;
}

/**
 * 只在浮层里出现的通用件。
 *
 * 它们由 TopBar 渲染，但渲染位置在 `.status-popover` 内部——那里自己铺了
 * 不透明底（上面那条断言在验），所以它们用主题令牌是对的，不需要顶栏覆写。
 *
 * 这份清单是本守卫唯一的手工豁免。加条目前先确认那个类名真的只出现在浮层里：
 * 判据是它在 TopBar.tsx 里的渲染位置在 `{pickerOpen && …}` 或
 * `{detailOpen && …}` 之内。
 */
const POPOVER_ONLY = [
  // 浮层本体与它的行容器。它自己那条规则也算豁免：它**就是**换底的那一层。
  'status-popover', 'status-popover-row',
  'field', 'inline-field', 'op-error', 'hint',
  /*
   * 状态芯片一族。TopBar.tsx:572 / :580 / :590 三处渲染，全部在
   * `{detailOpen && …}`（:569 起）之内。注意它们与顶栏的 `.dot` 不同名也不同族：
   * `.dot` 在 `.top-actions` 里（:405），所以那个要覆写。
   */
  'status-chip', 'status-ready', 'status-connecting', 'status-error', 'status-idle',
];

/**
 * 从规则表里取某条声明的**最终色值**，跟着令牌解到十六进制。
 *
 * 现场读而不是在测试里写一份底色常量：写死的话，改了 CSS 而忘了改这里，
 * 守卫会拿着旧底色算出「达标」——那正是它要防的那类脱节。
 * 取不到就返回 null，由调用处报失败，不静默跳过。
 */
function declared(
  all: Rule[], selector: string, prop: string, values: Record<string, string>,
): string | null {
  // 后出现的同名规则覆盖先出现的，所以从后往前找。
  const hit = [...all].reverse().find(
    rule => rule.selector === selector && rule.decls.some(decl => decl.prop === prop),
  );
  const raw = [...(hit?.decls ?? [])].reverse().find(decl => decl.prop === prop)?.value;
  if (raw === undefined) return null;
  // 简写里挑出颜色那一段（`border: 1px solid #202a38`、`box-shadow: inset 0 -2px var(--x)`）。
  const piece = /var\(\s*--[\w-]+\s*\)|#[0-9a-fA-F]{3,8}|rgba?\([^)]*\)/.exec(raw);
  const value = piece?.[0] ?? raw.trim();
  const token = /^var\(\s*(--[\w-]+)\s*\)$/.exec(value);
  const resolved = token !== null ? resolve(values, token[1] ?? '') : value;
  if (resolved === null) return null;
  return /^#|^rgba?\(/.test(resolved) ? resolved : null;
}

/**
 * 实测的文字/底色对。
 *
 * `ground` 是这段文字**实际压在什么上面**：
 *   - `{ selector, prop }`  —— 从 CSS 现场读那条声明（不透明底）。
 *   - 带 `over`             —— 半透明底叠在另一层上，先合成再算。
 *
 * 只列真的会同时出现的组合。`.status-pill b` 有两种处境：素胶囊里压在栏底上、
 * 琥珀胶囊里压在 warn-soft 合成底上，所以它出现两行。
 */
const BAR = { selector: '.top-bar', prop: 'background' } as const;
const PILL = { selector: '.status-pill', prop: 'background' } as const;

interface Ground {
  selector: string;
  prop: string;
  over?: { selector: string; prop: string };
}

const TEXT_PAIRS: { fg: { selector: string; prop: string }; ground: Ground; min: number }[] = [
  { fg: { selector: '.brand', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  { fg: { selector: '.proj-btn', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  { fg: { selector: '.proj-btn .chev', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  {
    fg: { selector: '.proj-btn .chev', prop: 'color' },
    ground: { selector: '.proj-btn:hover', prop: 'background' }, min: NORMAL_TEXT,
  },
  { fg: { selector: '.top-bar-chapter', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  { fg: { selector: '.nav-item', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  { fg: { selector: '.nav-item.is-active', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  // 当前项的 2px 下划线是图形。
  { fg: { selector: '.nav-item.is-active', prop: 'box-shadow' }, ground: BAR, min: GRAPHIC },
  {
    fg: { selector: '.nav-tag', prop: 'color' },
    ground: { selector: '.nav-tag', prop: 'background', over: BAR }, min: NORMAL_TEXT,
  },
  { fg: { selector: '.status-pill', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  { fg: { selector: '.status-pill b', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  { fg: { selector: '.status-pill small', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  { fg: { selector: '.status-pill.is-usage b', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  // 三个语义胶囊：is-warn / is-down 不换底（底仍是胶囊底），is-alert 自带 soft 底。
  { fg: { selector: '.status-pill.is-warn', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  { fg: { selector: '.status-pill.is-warn b', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  { fg: { selector: '.status-pill.is-down', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  {
    fg: { selector: '.status-pill.is-alert', prop: 'color' },
    ground: { selector: '.status-pill.is-alert', prop: 'background', over: PILL },
    min: NORMAL_TEXT,
  },
  { fg: { selector: '.pill-warn', prop: 'color' }, ground: PILL, min: NORMAL_TEXT },
  {
    fg: { selector: '.pill-count', prop: 'color' },
    ground: { selector: '.pill-count', prop: 'background' }, min: NORMAL_TEXT,
  },
  { fg: { selector: '.status-summary', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  {
    fg: { selector: '.status-summary', prop: 'color' },
    ground: { selector: '.status-summary:hover:not(:disabled)', prop: 'background' },
    min: NORMAL_TEXT,
  },
  // 顶栏的图标钮与状态点：通用件，但顶栏内必须有覆写（见第五条断言）。
  { fg: { selector: '.top-actions .btn-icon', prop: 'color' }, ground: BAR, min: NORMAL_TEXT },
  {
    fg: { selector: '.top-actions .btn-icon:hover:not(:disabled)', prop: 'color' },
    ground: { selector: '.top-actions .btn-icon:hover:not(:disabled)', prop: 'background' },
    min: NORMAL_TEXT,
  },
  // 状态点是 7px 图形，按 3:1。
  { fg: { selector: '.top-actions .dot-ready', prop: 'background' }, ground: PILL, min: GRAPHIC },
  { fg: { selector: '.top-actions .dot-warn', prop: 'background' }, ground: PILL, min: GRAPHIC },
  { fg: { selector: '.top-actions .dot-error', prop: 'background' }, ground: PILL, min: GRAPHIC },
  // `.dot-busy` 刻意不在此列：`PILL_DOT`（TopBar.tsx:120）只映射到 ready/warn/error
  // 三个，顶栏不渲染 busy。列进来会去读一条不存在的覆写，把守卫变成噪声。
];

describe('顶栏前景不跟主题翻转', () => {
  it('chrome 作用域内没有任何跟主题翻转的颜色令牌', () => {
    const themes = themeTokens();
    const offenders: string[] = [];

    for (const rule of rules(CHROME_FILES)) {
      if (!isChromeSelector(rule.selector)) continue;
      for (const decl of rule.decls) {
        if (!COLOR_PROPS.has(decl.prop)) continue;
        for (const token of tokensIn(decl.value)) {
          if (!flips(token, themes)) continue;
          const dark = resolve(themes.dark, token);
          const light = resolve(themes.light, token);
          offenders.push(
            `${rule.file} ${rule.selector} { ${decl.prop}: ${token} } `
            + `深 ${dark} → 浅 ${light}`,
          );
        }
      }
    }

    // 失败信息里带上实际值：这条报出来时，读的人要能直接看出「底没动、字翻了」。
    expect(
      offenders,
      `顶栏底色写死在 shell.css（#090d14），这些规则的前景却跟着主题翻。`
      + `浅色主题下前景与底会叠在一起。改用 tokens.css 里的 --chrome-* 一族`
      + `（只在 :root 定义、浅色块刻意不覆写）。\n  ${offenders.join('\n  ')}`,
    ).toEqual([]);
  });

  /*
   * 上一条只保证「不翻转」，不保证「够亮」——两个主题一起 1.2:1 也满足不翻转。
   * 这一条实算。两个主题各算一遍：值相同的话两遍结果必然一样，那正是
   * 上一条成立的数值证据；哪天有人在浅色块里覆写了某个 --chrome-*，
   * 这里会先于人眼报出来。
   */
  it('顶栏每一对文字与底色实算达 AA，且两个主题结果一致', () => {
    const themes = themeTokens();
    const all = rules(CHROME_FILES);
    const failures: string[] = [];
    const measured: { dark: string[]; light: string[] } = { dark: [], light: [] };

    for (const theme of ['dark', 'light'] as const) {
      const values = themes[theme];
      const label = theme === 'dark' ? '深色' : '浅色';

      for (const pair of TEXT_PAIRS) {
        const fg = declared(all, pair.fg.selector, pair.fg.prop, values);
        let ground = declared(all, pair.ground.selector, pair.ground.prop, values);
        if (pair.ground.over !== undefined && ground !== null) {
          const base = declared(all, pair.ground.over.selector, pair.ground.over.prop, values);
          if (base === null) {
            failures.push(`${label} 取不到底色 ${pair.ground.over.selector}`);
            continue;
          }
          ground = composite(ground, base);
        }
        const name = `${pair.fg.selector} { ${pair.fg.prop} } on ${pair.ground.selector}`;
        if (fg === null || ground === null) {
          // 取不到就是失败：可能是选择器改了名，而那正是要报的事。
          failures.push(`${label} ${name}：取不到色值（前景 ${fg}、底 ${ground}）`);
          continue;
        }
        const got = ratio(composite(fg, ground), ground);
        measured[theme]?.push(`${name} = ${got.toFixed(2)}`);
        if (got < pair.min) {
          failures.push(`${label} ${name}：${got.toFixed(2)}:1，需 ${pair.min}`);
        }
      }
    }

    expect(failures, `\n  ${failures.join('\n  ')}`).toEqual([]);
    // 两个主题的实算结果逐项相同 —— 「不跟主题翻」的数值证据。
    expect(measured.light).toEqual(measured.dark);
    expect(measured.dark.length).toBe(TEXT_PAIRS.length);
  });

  /*
   * 排除项的自证。
   *
   * `.status-popover` 由 TopBar 渲染、DOM 上挂在 `.top-bar` 下，却**不**受上面
   * 两条约束——因为它自己铺了一层不透明底，它内部不在恒定深底上。
   * 这条断言把那个前提钉住：哪天有人把它的 background 删掉或改成半透明，
   * 排除就不再成立，这里先报。
   */
  it('浮层自己声明了不透明底色，所以它内部用主题令牌是对的', () => {
    const themes = themeTokens();
    const all = rules(['shell.css']);
    const ground = declared(all, POPOVER_SELECTOR, 'background', themes.dark);

    expect(
      ground,
      `${POPOVER_SELECTOR} 不再声明不透明底色。它内部的主题令牌就不能再豁免了`
      + `（现在整片会压在顶栏的 #090d14 上）。`,
    ).not.toBeNull();
    // 半透明底会让下层的深栏透上来，等于没换底。
    expect(ground).toMatch(/^#[0-9a-fA-F]{6}$/);
  });

  /*
   * 不许用 opacity 表达顶栏里的次要/禁用文字。
   *
   * opacity 作用在整个元素上，前景与底**一起**混向父层，差被同比压缩。
   * tokens.css 对 `--ink-disabled` 的注释里记了实测值：右坞按钮那一处
   * 从声明上的 4.5 掉到 2.30:1。顶栏底色更暗，塌得更快。
   *
   * 所以顶栏这一片只允许两种表达次要的方式：换一档 --chrome-ink-*，或者换底。
   * liveness 呼吸动画（`.dot-busy.is-live`）是例外：它是动画关键帧，
   * 不是静态的次要态，且那一处不承载文字。
   */
  it('顶栏不用 opacity 表达次要或禁用文字', () => {
    const offenders: string[] = [];
    for (const rule of rules(CHROME_FILES)) {
      if (!isChromeSelector(rule.selector)) continue;
      for (const decl of rule.decls) {
        if (decl.prop !== 'opacity') continue;
        if (Number(decl.value) === 1) continue;
        offenders.push(`${rule.file} ${rule.selector} { opacity: ${decl.value} }`);
      }
    }
    expect(
      offenders,
      `顶栏用 opacity 压暗文字。这套底色下前景与底会一起塌向父层，`
      + `差被同比压缩（tokens.css 记的实测：2.30:1）。改用低一档的 --chrome-ink-*。`
      + `\n  ${offenders.join('\n  ')}`,
    ).toEqual([]);
  });

  /*
   * 这一条才是防「第四处」的那道闸。
   *
   * 前面几条只管选择器里带 chrome 专属类名的规则。但顶栏里还渲染着通用件：
   * `.btn-icon`（主题、设置两颗齿轮）与 `.dot`（后端状态点）。它们在几十个
   * 主题化面板上也用，所以不能一概禁止它们用主题令牌——只能要求顶栏内**另有
   * 一条限定作用域的覆写**。
   *
   * 走查时这两处正是漏的：`.btn-icon` 的 `--ink-3` 在浅色下变深灰压在深栏上，
   * 状态点四色全部低于图形档 3:1。shell.css 里那条「只覆写尺寸不覆写颜色」的
   * 注释就是当时的判断，而它漏掉了「颜色跟主题翻」这一层。
   *
   * 类名从组件源码取：往顶栏里加一个新的通用件，这里会立刻报出来，
   * 而不是等到有人切浅色主题。
   */
  it('顶栏里的通用件都有限定作用域的颜色覆写', () => {
    const themes = themeTokens();
    const all = rules(CHROME_FILES);
    const rendered = chromeClassNames();
    const missing: string[] = [];

    for (const rule of all) {
      // 只看**没**限定在 chrome 里的那些规则——它们是通用档。
      if (isChromeSelector(rule.selector)) continue;
      // 选择器必须正好是「一个类名 + 可选的伪类/伪元素」，再复杂的组合
      // （后代、兄弟）说明它已经限定了别的祖先，不是裸的通用档。
      const shape = /^\.([\w-]+)((?::[^\s>+~]*)?)$/.exec(rule.selector);
      if (shape === null) continue;
      const [, name = '', state = ''] = shape;
      if (!rendered.has(name)) continue;
      if (POPOVER_ONLY.includes(name)) continue;

      for (const decl of rule.decls) {
        if (!COLOR_PROPS.has(decl.prop)) continue;
        const flipping = tokensIn(decl.value).filter(token => flips(token, themes));
        if (flipping.length === 0) continue;

        // 顶栏内是否有一条同状态、同属性的覆写。
        const covered = all.some(other =>
          isChromeSelector(other.selector)
          && new RegExp(`\\.${name}(?![\\w-])`).test(other.selector)
          && other.selector.endsWith(`.${name}${state}`)
          && other.decls.some(item => item.prop === decl.prop),
        );
        if (!covered) {
          missing.push(
            `${rule.file} ${rule.selector} { ${decl.prop}: ${flipping.join(' ')} } `
            + `→ 缺 \`.top-actions .${name}${state} { ${decl.prop}: … }\``,
          );
        }
      }
    }

    expect(
      missing,
      `顶栏里渲染的通用件，颜色仍跟主题翻。它们坐在恒定深底上，`
      + `需要在 shell.css 的顶栏分节里加一条限定作用域的覆写（用 --chrome-*）。`
      + `\n  ${missing.join('\n  ')}`,
    ).toEqual([]);
  });
});
