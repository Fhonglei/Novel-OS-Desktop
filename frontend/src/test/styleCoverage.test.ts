/**
 * 样式覆盖守卫。
 *
 * ## 为什么需要它
 *
 * 组件里写了 `className="foo"`、样式表里没有 `.foo` —— 这类缺陷不会报错、
 * 不会让任何测试变红、typecheck 也管不到。它只表现为「这一块看起来不对劲」，
 * 而且要打开界面逐屏看才能发现。
 *
 * 首次实测规模：**480 个在用类名里有 185 个没有任何样式定义**。其中整块未接
 * 样式的有 `ModelSettingsPanel` 的外壳、`CanonConfirmPanel`、`BindingMatrix`，
 * 以及当时还在仓库里的 `StudioWorkspace` 与 `BottomConsole`（那两个已随同批
 * 无处渲染的组件一起删掉）。它们此前一直靠元素默认样式在显示。
 *
 * 这正是 CLAUDE.md「用测试守住，比 code review 可靠」说的那一类：
 * 违规不会立刻报错，只会在很久之后表现为「界面莫名其妙不对」。
 *
 * ## 白名单已清零，所以现在它是一条硬线
 *
 * `KNOWN_UNSTYLED` 现在是空数组。三条断言配合起来让它保持为空：
 *
 * 1. 新增的无样式类名直接失败 —— 加 className 就得同时加样式。
 * 2. 白名单里**已经有样式或已不再使用**的条目也失败 —— 往里加一条临时豁免，
 *    补完样式后忘了删也会红。
 * 3. 白名单本身没有重复条目。
 *
 * 清零经过是 `KNOWN_UNSTYLED` 上方那段注释。**不要往这个数组里加东西**：
 * 它一旦重新长出条目，「哪些还没补」这个信息就又失效了，而那正是它唯一的
 * 价值。真遇到「这个类名故意不需要样式」的情况，正确做法是把 className 删掉。
 *
 * ## 反方向也要守：样式表定义了、没人用
 *
 * 上面那条只查「组件用了 → 样式表有没有」。反方向（「样式表有 → 还有没有人用」）
 * 同样会咬人，而且咬法更隐蔽。真实例子：AI 工具栏迁到设计稿后组件渲染的是
 * `class="tool is-blocked"`，而受阻态的样式还挂在 `.ai-tool.is-blocked` 上。
 * `.ai-tool` 从此无人使用，于是**受阻命令的样式静默失效**——不压暗，hover 还
 * 给出可用命令的紫色。上面那条守卫查不到它（组件用的 `.tool` 确实有样式），
 * 只有反向扫描能看见「`.ai-tool` 已经没人用了」。
 *
 * 死规则的第二种代价是误导：改全局输入规则时，一条早已死掉的
 * `.radio-opt input{width:13px}` 会被当成活规则一起推理。
 *
 * 所以下面第二个 describe 从反方向扫。它**不追求零**——见那里的豁免清单。
 *
 * ## 覆盖不到的部分（如实记下来）
 *
 * - **动态拼接的类名**：`` `task-${task.status}` `` 这种，静态分析拿不到
 *   完整名字。它们被跳过，不算进任何一边。
 * - **CodeMirror 的类**：`.cm-content` / `.cm-gutters` 那些由
 *   `EditorView.theme` 在 JS 里给样式，不走 className，不在本守卫范围。
 *   `.cm-ai-pending` / `.cm-ai-applied` 在 manuscript.css，但引用方是
 *   `Decoration.mark({ class })` 而不是 className，同样不被扫到。
 * - **样式存在 ≠ 样式正确**：本守卫只回答「有没有」，不回答「对不对」。
 *   视觉正确性仍需打开界面看。
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const STYLES_DIR = join(SRC_DIR, 'styles');

/**
 * 已知没有样式的类名。按归属组件分组，给那个组件补样式时整组删掉。
 *
 * 加条目**不是**修 bug 的正确方式：只有在确认「这个类名故意不需要样式」时
 * 才该往里加，而那种情况应该直接把 className 删掉。
 *
 * ## 本轮清零
 *
 * 185 → 0。清偿方式有三种，按优先级：
 *
 * 1. **删掉组件**（14 条）：`features/editor/ProseEditor.tsx` 与
 *    `layouts/CenterWorkspace.tsx` 没有任何地方渲染，生产路径是
 *    App → DesktopShell → ManuscriptPane。给死代码写样式只会让下一个人
 *    以为屏幕上有那个东西。
 * 2. **改组件用已有类名**（1 条）：`active` 改成 `is-active`——全项目其余
 *    分段控件都用 `is-` 前缀，而 `.active` 作为选择器太泛，任何组件写上它
 *    都会意外命中。
 * 3. **补样式**（其余）：见 settings.css / panels.css / console.css /
 *    browser.css / dock.css 里对应的分节。
 *
 * 补的过程中查出四处「样式存在但选择器对不上」——这类缺陷本守卫**查不到**
 * （它只回答「有没有」，不回答「对不对」），记在这里备查：
 *   - `.test-result.is-fail` vs 组件渲染的 `is-bad`：失败与成功结果同色边框。
 *   - `.check-row.is-pass/.check-mark` vs 组件渲染的 `check-pass/check-icon`：
 *     通过、阻断、建议三态在屏幕上颜色完全相同。
 *   - `.model-row` 的四列栅格 vs 组件实际两个子元素。
 *   - `.log-row` 被两个文件同名定义，靠后的 panels.css 胜出，创作日志的
 *     时间线被套上了控制台的三列等宽栅格。已改为各自限定祖先容器。
 */
const KNOWN_UNSTYLED: string[] = [];

/** 递归收集某目录下的文件。 */
function walk(dir: string, suffix: string, skipTests = true): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      found.push(...walk(full, suffix, skipTests));
    } else if (entry.name.endsWith(suffix) && !(skipTests && entry.name.includes('.test.'))) {
      found.push(full);
    }
  }
  return found;
}

/** 样式表里定义过的类名。先剥注释，否则注释里提到的类名会被当成已定义。 */
function definedClasses(): Set<string> {
  const names = new Set<string>();
  for (const file of walk(STYLES_DIR, '.css', false)) {
    const text = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    for (const match of text.matchAll(/\.(-?[A-Za-z_][\w-]*)/g)) {
      names.add(match[1] as string);
    }
  }
  return names;
}

/**
 * 同上，但记住每个类名定义在哪几个文件里——反向守卫要按文件豁免。
 *
 * 比 `definedClasses` 多剥一层引号内的字符串：`@import './tokens.css'` 里的
 * `.css` 会被 `\.(...)` 当成类名。正向守卫不受影响（没有组件会用 `.css`
 * 这个类名，它只是白白待在集合里），反向守卫会把它报成「定义了没人用」。
 */
function definedClassesByFile(): Map<string, Set<string>> {
  const owners = new Map<string, Set<string>>();
  for (const file of walk(STYLES_DIR, '.css', false)) {
    const rel = relative(STYLES_DIR, file).replace(/\\/g, '/');
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/'[^']*'|"[^"]*"/g, ' ');
    for (const match of text.matchAll(/\.(-?[A-Za-z_][\w-]*)/g)) {
      const name = match[1] as string;
      const files = owners.get(name) ?? new Set<string>();
      files.add(rel);
      owners.set(name, files);
    }
  }
  return owners;
}

/**
 * 样式表里的**复合选择器** `.A.B`：同一个元素上要同时挂两个类才生效。
 *
 * 只取「同一个简单选择器内部连写」的两段，`.a .b`（后代）与 `.a > .b` 不算——
 * 那两种是两个元素，各自的存活由上面那份按类名的清单负责。
 *
 * 返回 `[基类, 变体]` 对。谁是基类无法从 CSS 本身判断（`.tool.is-blocked`
 * 与 `.is-blocked.tool` 等价），所以两个方向都返回，由调用方决定怎么用。
 */
function definedCompounds(): { pair: [string, string]; file: string }[] {
  const found: { pair: [string, string]; file: string }[] = [];
  for (const file of walk(STYLES_DIR, '.css', false)) {
    const rel = relative(STYLES_DIR, file).replace(/\\/g, '/');
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/'[^']*'|"[^"]*"/g, ' ');
    /*
     * 只看 `{` 之前的选择器串，否则会把声明里的小数（`.5rem`）与
     * `url(.../x.png)` 当成类名。
     */
    for (const rule of text.matchAll(/([^{}();]+)\{/g)) {
      for (const part of (rule[1] as string).split(',')) {
        /*
         * 按后代 / 子 / 兄弟分隔符切开，只在每一段内部找连写。
         * 伪类与伪元素先剥掉：`.tool.is-blocked:hover` 的 `:hover` 不是类。
         */
        for (const simple of part.split(/[\s>+~]+/)) {
          const names = [...simple.replace(/:{1,2}[\w-]+(\([^)]*\))?/g, ' ')
            .matchAll(/\.(-?[A-Za-z_][\w-]*)/g)].map(match => match[1] as string);
          if (names.length < 2) continue;
          for (const first of names) {
            for (const second of names) {
              if (first !== second) found.push({ pair: [first, second], file: rel });
            }
          }
        }
      }
    }
  }
  return found;
}

/**
 * 代码里出现过的字符串字面量（`.ts` 与 `.tsx` 全文，不限 className）。
 *
 * 反向守卫**必须**看这一层，因为类名常常存在常量表里：
 * `const ROW_CLASS = { pass: 'check-pass', ... }` 之后 `className={ROW_CLASS[kind]}`。
 * 只解析 className 的话，`.check-pass` 会被报成死类名——而它是活的，
 * 且正是 `required` 清单里钉着的配置检查三态之一。
 *
 * 这一层刻意宽松（任何字符串都算，不做「像不像类名」的判断）：在反方向上，
 * 误判成「在用」只是多留几行 CSS，误判成「死了」会让人删掉正在生效的样式。
 */
function stringLiterals(): Set<string> {
  const tokens = new Set<string>();
  for (const file of [...walk(SRC_DIR, '.tsx'), ...walk(SRC_DIR, '.ts')]) {
    /*
     * 先剥注释，理由和 `definedClasses` 剥 CSS 注释一样，但这里更要紧：
     * 本项目的注释**大量**用反引号引用类名（「用 `.btn primary` 而不是
     * `.btn-primary`」这种）。不剥的话，一个类名只要在注释里被提到过就算「在用」,
     * 于是 `.btn-primary` 这类真死的名字永远报不出来——而它恰好是刚刚
     * 才随按钮统一变死的，正是这条守卫该抓的东西。
     *
     * 只剥块注释与整行 `//`：行尾 `//` 少见，且贸然剥会切掉 URL 里的 `//`。
     */
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/^[ \t]*\/\/.*$/gm, ' ');
    for (const match of text.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`\n]*)`/g)) {
      const value = match[1] ?? match[2] ?? match[3] ?? '';
      for (const token of value.split(/\s+/)) if (token) tokens.add(token);
    }
  }
  return tokens;
}

/**
 * 同上，但保留「一个字符串里的若干 token 是一组」这层结构。
 *
 * 复合守卫要的正是这层：`const ROW = { pass: 'check-row check-pass' }` 说明
 * 这两个类名会挂在同一个元素上。拆散成两个独立 token（`stringLiterals` 那样）
 * 之后，`.check-row.check-pass` 会被报成「从没同元素出现」——而它是活的。
 */
function literalGroups(): string[][] {
  const groups: string[][] = [];
  for (const file of [...walk(SRC_DIR, '.tsx'), ...walk(SRC_DIR, '.ts')]) {
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/^[ \t]*\/\/.*$/gm, ' ');
    for (const match of text.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`\n]*)`/g)) {
      const value = match[1] ?? match[2] ?? match[3] ?? '';
      const tokens = value.split(/\s+/).filter(token => /^[A-Za-z][\w-]*$/.test(token));
      if (tokens.length > 1) groups.push(tokens);
    }
  }
  return groups;
}

/**
 * 一处 className 属性：字面串，或花括号表达式（内部允许一层反引号模板）。
 *
 * 抽成常量是因为有三处扫描要用同一份口径。各写一遍正则一定会分叉——
 * 一处认得的写法另一处不认得，于是某条守卫静默漏检而没有任何迹象。
 */
const CLASS_NAME_ATTR = /className=(?:"([^"]*)"|\{((?:[^{}`]|`[^`]*`)*)\})/g;

/** className 属性在文件里的字节区间。 */
function classNameRanges(text: string): [number, number][] {
  const ranges: [number, number][] = [];
  for (const match of text.matchAll(CLASS_NAME_ATTR)) {
    ranges.push([match.index, match.index + match[0].length]);
  }
  return ranges;
}

/**
 * 走「间接途径」上元素的类名：出现在 className 之外的字符串里。
 *
 * 典型是常量表：
 * ```ts
 * const ICO_MODIFIER = { error: ' is-err', … };
 * <div className={`state-ico${ICO_MODIFIER[type]}`} />
 * ```
 *
 * 复合守卫**必须**把这些排除在「基类」之外。它的推理方式是「把带基类的元素
 * 全列出来，看有没有一个同时带变体」，而这类名字挂在哪些元素上静态看不到，
 * 列出来的那份天然不全——照样断言就会把活规则报成死的。
 */
function indirectClasses(): Set<string> {
  const names = new Set<string>();
  for (const file of [...walk(SRC_DIR, '.tsx'), ...walk(SRC_DIR, '.ts')]) {
    const text = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/^[ \t]*\/\/.*$/gm, ' ');
    const ranges = classNameRanges(text);
    for (const match of text.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`\n]*)`/g)) {
      if (ranges.some(([start, end]) => match.index >= start && match.index < end)) continue;
      const value = match[1] ?? match[2] ?? match[3] ?? '';
      for (const token of value.split(/\s+/)) {
        if (/^[A-Za-z][\w-]*$/.test(token)) names.add(token);
      }
    }
  }
  return names;
}

/**
 * 占位符：模板串里 `${…}` 的位置。
 *
 * 用 `␀`（U+2400「NUL 的图形记号」）而不是真的 `\0`：撞真类名的概率同样为零，
 * 但真 NUL 会让 grep 一类的工具把整个文件判成二进制，于是这个文件在命令行里
 * 读不了、也 grep 不了——守卫本身变得难维护。
 */
const HOLE = '␀';

/**
 * 从一处 className 的值里取出类名。
 *
 * 返回 `dynamic` 是为了把「拼出来的类名」和「真没样式的类名」分开——
 * 前者静态分析拿不到完整名字，混在一起会产生假报警。
 */
export function classTokens(
  value: string, isPlainString: boolean,
): { classes: string[]; dynamic: string[] } {
  if (isPlainString) {
    return { classes: value.split(/\s+/).filter(Boolean), dynamic: [] };
  }

  /*
   * 先剥掉比较运算的操作数。
   *
   * `rightKind === 'draft' ? 'is-active' : ''` 里的 'draft' 是被比较的值，
   * 不是类名。不剥会把它记成「用了但没样式」，于是白名单里混进一堆根本
   * 不存在的类名，守卫对这些名字就永久失效了。实测这一步消掉 14 个假报警
   * （'draft' / 'assistant' / 'error' / 'idle' / 'chat' / 'ok' / 'failed' …）。
   */
  const expression = value.replace(/[=!]==?\s*('[^']*'|"[^"]*")/g, ' ');

  const raw: string[] = [];
  for (const template of expression.matchAll(/`([^`]*)`/g)) {
    raw.push(
      ...(template[1] as string)
        .replace(/\$\{[^}]*\}/g, ` ${HOLE} `)
        .split(/\s+/)
        .filter(Boolean),
    );
  }
  for (const quoted of expression.matchAll(/'([^']*)'|"([^"]*)"/g)) {
    raw.push(...((quoted[1] ?? quoted[2] ?? '').split(/\s+/).filter(Boolean)));
  }

  const classes: string[] = [];
  const dynamic: string[] = [];
  for (const token of raw) {
    if (token === HOLE) continue;
    // 结尾是连字符，或本身含占位符 —— 说明这是拼出来的名字。
    if (token.endsWith('-') || token.includes(HOLE)) {
      dynamic.push(token.replace(new RegExp(HOLE, 'g'), ''));
      continue;
    }
    if (/^[A-Za-z][\w-]*$/.test(token)) classes.push(token);
  }
  return { classes, dynamic };
}

/**
 * 这处 className「看不透」——静态分析拿不到它可能挂上的类名。
 *
 * 复合守卫（`.A.B` 要求同元素）必须知道这件事：一个元素如果可能被塞进未知类名，
 * 就不能断言「它上面没有 B」。判成看不透只是少查一条规则，判错方向会让人删掉
 * 正在生效的样式。
 */
function isOpaque(expression: string): boolean {
  /*
   * 1) 模板里的占位符。内部带引号的不算——那些类名已被字面串扫描取到
   *    （`` `ov-nav-item${on ? ' on' : ''}` `` 的 `on` 是看得见的）。
   *
   *    剩下的只有一种情况不算看不透：紧跟在一个以 `-` 结尾的 token 后面，
   *    也就是 `` `asset-status-${status}` `` 这个惯用法——名字的形状已知，
   *    由动态前缀清单负责，信息比「看不透」精确。
   *
   *    其余一律看不透，**包括粘在完整类名后面的**：
   *    `` `state-ico${ICO_MODIFIER[type]}` `` 里那个常量的值是 `' is-err'`,
   *    带前导空格，等于往这个元素上又挂了一个类。漏判这种会让
   *    `.state-ico.is-err` 被报成「从不同现」——而它是活的，还有测试钉着。
   */
  for (const template of expression.matchAll(/`([^`]*)`/g)) {
    const body = template[1] as string;
    for (const hole of body.matchAll(/\$\{[^}]*\}/g)) {
      if (/['"`]/.test(hole[0])) continue;
      const glued = /\S*$/.exec(body.slice(0, hole.index))?.[0] ?? '';
      if (!glued.endsWith('-')) return true;
    }
  }

  /*
   * 2) 模板与字面串之外还剩标识符：`className={cls}`、`className={ROW_CLASS[k]}`。
   *
   *    先把**整个条件位**抹掉，而不只是紧挨 `?` 的那个标识符：
   *    `role === current ? 'is-active' : ''` 里的 `role === current` 是判断，
   *    它自己不产生类名。只抹一个 token 会剩下 `role`，于是这处被判成看不透，
   *    而 `is-active` 一旦落在任何一个看不透的元素上，它与谁的复合规则都不敢
   *    再判死——`.ov-nav-item.is-active` 这个真缺陷就是这样被漏掉的。
   *
   *    办法是吃掉「到 `?` / `&&` / `||` 为止、其间不含引号」的整段。不含引号
   *    是关键：那里面要是有字符串，就说明那段本身在产类名，不能当条件抹掉。
   */
  const residue = expression
    .replace(/`[^`]*`/g, ' ')
    .replace(/'[^']*'|"[^"]*"/g, ' ')
    .replace(/[^?&|'"`]*(?:\?|&&|\|\|)/g, ' ')
    .replace(/[^A-Za-z_$]/g, '');
  return residue.length > 0;
}

/** 一处 className 出现点。 */
type ClassSite = {
  file: string;
  /** 静态可见的类名。三元的两个分支会合并——在反方向上宁可多算。 */
  classes: string[];
  /** 拼接前缀，形如 `is-`、`asset-status-`。 */
  prefixes: string[];
  opaque: boolean;
};

/**
 * 扫出所有 className 出现点。
 *
 * 正向守卫（类名有没有样式）与复合守卫（`.A.B` 有没有同元素）**共用**这一份，
 * 是因为两处各写一遍正则一定会分叉：一处认得的写法另一处不认得，于是
 * 「正向扫得到、复合扫不到」，复合守卫静默漏检而没有任何迹象。
 */
function classSites(): ClassSite[] {
  const sites: ClassSite[] = [];
  for (const file of walk(SRC_DIR, '.tsx')) {
    const rel = relative(SRC_DIR, file).replace(/\\/g, '/');
    const text = readFileSync(file, 'utf8');
    for (const match of text.matchAll(CLASS_NAME_ATTR)) {
      const isPlain = match[1] !== undefined;
      const value = (isPlain ? match[1] : match[2]) as string;
      const { classes, dynamic } = classTokens(value, isPlain);
      sites.push({
        file: rel,
        classes,
        prefixes: dynamic.filter(name => name.endsWith('-')),
        opaque: isPlain ? false : isOpaque(value),
      });
    }
  }
  return sites;
}

/** 组件里用到的类名 → 用它的文件。 */
function usedClasses(): { used: Map<string, Set<string>>; dynamic: Set<string> } {
  const used = new Map<string, Set<string>>();
  const dynamic = new Set<string>();

  for (const site of classSites()) {
    for (const name of site.prefixes) dynamic.add(name);
    for (const name of site.classes) {
      const owners = used.get(name) ?? new Set<string>();
      owners.add(site.file);
      used.set(name, owners);
    }
  }
  return { used, dynamic };
}

describe('样式覆盖守卫', () => {
  it('组件用到的每个类名都有样式定义（白名单之外）', () => {
    const defined = definedClasses();
    const { used } = usedClasses();
    const allowed = new Set(KNOWN_UNSTYLED);

    const violations: string[] = [];
    for (const [name, owners] of [...used].sort()) {
      if (defined.has(name) || allowed.has(name)) continue;
      violations.push(`  .${name} —— 用在 ${[...owners].sort().join('、')}`);
    }

    expect(violations, [
      `${violations.length} 个类名在组件里用了，但样式表里没有定义：`,
      ...violations,
      '',
      '要么在 src/styles/ 下给它写样式，要么把这个 className 删掉。',
      '不要往 KNOWN_UNSTYLED 里加 —— 那份清单是存量债务，只应变短。',
    ].join('\n')).toEqual([]);
  });

  it('白名单里没有过期条目', () => {
    /*
     * 这一条让清单只能变短。
     *
     * 少了它，给某个面板补完样式之后旧条目会一直留着，清单永远停在初始的
     * 185 行，于是「哪些还没补」这个信息就失效了——而那正是它唯一的价值。
     * 现在清单已空，这条转为防止它重新长出条目。
     */
    const defined = definedClasses();
    const { used } = usedClasses();

    const nowStyled = KNOWN_UNSTYLED.filter(name => defined.has(name));
    const noLongerUsed = KNOWN_UNSTYLED.filter(name => !used.has(name));

    expect({ nowStyled, noLongerUsed }).toEqual({ nowStyled: [], noLongerUsed: [] });
  });

  it('白名单本身没有重复条目', () => {
    const seen = new Set<string>();
    const duplicated = KNOWN_UNSTYLED.filter(name => {
      if (seen.has(name)) return true;
      seen.add(name);
      return false;
    });
    expect(duplicated).toEqual([]);
  });

  it('本轮补齐的共用工具类确实有了样式', () => {
    /*
     * 回归锁。这五个类此前在 60 多处使用而样式表里完全没有定义，于是
     * 「这是提示」「这是错误」「这是拦截原因」三种消息在屏幕上长得一样，
     * 空态看起来像一条正常列表项，按钮行不换行会让最右边的按钮溢出到屏幕外。
     */
    const defined = definedClasses();
    for (const name of ['actions', 'empty', 'notice', 'error-note', 'warning']) {
      expect(defined.has(name), `.${name} 应有样式定义`).toBe(true);
    }
  });

  it('向导外壳的类名全部有样式', () => {
    /*
     * 章节生成向导此前渲染 18 个类名而 12 个没有样式，七步流程在屏幕上是
     * 一叠默认流式排版的按钮和段落，看不出「现在在第几步」。
     */
    const defined = definedClasses();
    const wizardClasses = [
      'wizard', 'step-rail', 'step-chip', 'step-panel', 'step-panel-head',
      'rail-phase', 'rail-phase-name', 'rail-steps',
      'finding-group', 'finding-row', 'job-line', 'job-output',
    ];
    const missing = wizardClasses.filter(name => !defined.has(name));
    expect(missing).toEqual([]);
  });

  /**
   * 状态修饰选择器必须真的存在。
   *
   * 上一条只查「基础类名有没有样式」。但状态是靠 `.base.is-x` 这种复合
   * 选择器表达的，而**基础类有样式、状态修饰拼错**是这个守卫的盲区：
   * `.test-result` 有样式，`.test-result.is-fail` 写错成了组件不渲染的名字，
   * 于是连接测试失败和成功长着同一个边框——本轮清偿时查出四处这类缺陷。
   *
   * 这几行组合都是「两种状态的区别决定用户下一步做什么」的地方，
   * 所以按完整选择器逐条钉住。
   */
  it('状态修饰选择器与组件实际渲染的类名一致', () => {
    const css = walk(STYLES_DIR, '.css', false)
      .map(file => readFileSync(file, 'utf8'))
      .join('\n')
      .replace(/\/\*[\s\S]*?\*\//g, '');

    const required = [
      // 连接测试失败 ≠ 成功。组件渲染的是 is-bad，不是 is-fail。
      '.test-result.is-bad',
      // 配置检查三态。组件渲染 check-pass/check-block/check-advice + check-icon。
      '.check-pass .check-icon', '.check-block .check-icon', '.check-advice .check-icon',
      /*
       * 未绑定必需槽位是阻断项，必须能在九行里被扫到（规格 3.2、18.5）。
       *
       * 选择器换了名字：绑定矩阵换成设计稿的 `.rtbl` 栅格表之后，行是
       * `.rrow.slot`，不再是 `.slot-group`。守的是同一件事——那一行有底色。
       */
      '.rrow.slot.is-unbound',
      /*
       * 「未绑定」三个字不能和一个真的模型名长得一样。
       *
       * 现在由 `.pick.unset` 的虚线框承担（原来是 `.slot-bound-value.is-empty`
       * 的灰字）。虚线比灰字更快被扫到，而这一格的作用就是被扫到。
       * 同一个类在备用策略页的「主模型未绑定」上也用着，两处一致。
       */
      '.pick.unset',
      /*
       * 停用的模型仍要完整可读，但看得出已停用。
       *
       * 选择器换了名字：模型列表换成设计稿的 `.mcard` 卡片之后是
       * `.mk .mcard.is-off`，不再是 `.model-row.is-off`。守的是同一件事。
       *
       * 这条守卫刚刚真的抓到了一次：换类名的时候压暗那一条成了死规则，
       * 停用卡与启用卡只差 `.mcard.on` 那条紫边框，而紫边框读作「选中」。
       */
      '.mcard.is-off',
      // 待确认设定是待办，不是资料（最高原则 17）。
      '.asset-status-candidate',
      /*
       * 受阻的 AI 命令要看得出与可用命令不同。
       *
       * 这条也是真抓到过一次：工具栏迁到设计稿后组件渲染 `tool is-blocked`，
       * 而样式还留在 `.ai-tool.is-blocked` 上（`.ai-tool` 已无人使用）。
       * 于是受阻命令不压暗，hover 还给出 `.tool:hover` 的紫色——和一个真能
       * 点的命令手感一样，用户只能靠「未通」那个小徽标分辨。
       */
      '.tool.is-blocked',
      // 已过期伏笔要求用户做决定（规格 24.3）。
      '.foreshadow-list .is-overdue',
      // 未注入的上下文来源压暗但不隐藏。
      '.source-list .is-absent',
      /*
       * 两份 .log-row 各自限定祖先：控制台的界面操作日志（三列等宽）与
       * 创作日志的时间线（时刻·符号·内容）结构不同，同名不限定时靠后的
       * 文件会静默覆盖靠前的。
       */
      '.console-log .log-row', '.log-list .log-row',
    ];

    const missing = required.filter(selector => !css.includes(selector));
    expect(missing, `这些选择器在样式表里找不到：\n${missing.join('\n')}`).toEqual([]);
  });
});

/**
 * 反方向：样式表定义了，但组件里已经没人用。
 *
 * 为什么和上面那条同等重要，见文件头「反方向也要守」那节：`.ai-tool` 这类
 * 名字失去引用之后，挂在它上面的**状态样式会静默失效**，而正向守卫看不见。
 *
 * ## 这一条不追求零，豁免是有意的
 *
 * 与 `KNOWN_UNSTYLED` 不同，这里的豁免不是存量债务，是三类结构性例外：
 *
 * 1. `mockup.css` —— 设计稿 CSS 的近原样拷贝（见该文件头）。稿里有项目
 *    渲染方式不同的屏，那些类名注定没人用，而**保持与稿一致的价值高于删净**：
 *    照着稿对样式时，能在同一个文件里查到稿的原值。
 * 2. 动态拼接 —— `` `asset-status-${status}` `` 拼出的名字静态分析拿不到，
 *    凡是以某个 `前缀-` 开头而该前缀出现在拼接里的，一律放过。
 * 3. 非 className 途径 —— `cm-*` 由 CodeMirror 的 `Decoration.mark({ class })`
 *    或 `EditorView.theme` 施加，不走 className。
 */
describe('反向样式守卫：定义了但没人用', () => {
  /** 只在 mockup.css 里出现的类名一律放过——那是设计稿拷贝，见本节文档。 */
  const MOCKUP_FILE = 'mockup.css';

  /**
   * 迁移遗留的死类名。**这份清单只应变短。**
   *
   * 来历：组件按设计稿重写后改用了稿的类名，旧的项目自写样式留在原处。
   * 它们不影响渲染（没有元素带这些类），但会误导后续分析——改全局输入规则时，
   * 一条早已死掉的 `.radio-opt input{width:13px}` 会被当成活规则一起推理。
   *
   * 清偿方式只有一种：**删掉那段 CSS**。往清单里加新条目等于让这条守卫失效，
   * 和 `KNOWN_UNSTYLED` 同一个道理。
   */
  const KNOWN_ORPHANED: string[] = [];

  /**
   * 已知不可能命中的复合选择器（形如 `.base.variant`）。**同样只应变短。**
   *
   * 见下面那条守卫的说明：这里的每一条都意味着一个状态样式失效，
   * 所以往里加条目的代价比 `KNOWN_ORPHANED` 更高——那是死代码，这是缺陷。
   */
  const KNOWN_DEAD_COMPOUNDS: string[] = [];

  /** 动态拼接用到的前缀，形如 `asset-status-`。 */
  function dynamicPrefixes(): string[] {
    const { dynamic } = usedClasses();
    return [...dynamic].filter(name => name.endsWith('-'));
  }

  function orphaned(): { name: string; files: string[] }[] {
    const { used } = usedClasses();
    const literals = stringLiterals();
    const prefixes = dynamicPrefixes();
    const found: { name: string; files: string[] }[] = [];

    for (const [name, files] of [...definedClassesByFile()].sort()) {
      if (used.has(name) || literals.has(name)) continue;
      // 只由设计稿拷贝定义的，放过；同时也出现在项目文件里的仍要查。
      const projectFiles = [...files].filter(file => file !== MOCKUP_FILE);
      if (projectFiles.length === 0) continue;
      if (name.startsWith('cm-')) continue;
      if (prefixes.some(prefix => name.startsWith(prefix))) continue;
      found.push({ name, files: projectFiles.sort() });
    }
    return found;
  }

  it('项目自写的样式里没有失去引用的类名', () => {
    const violations = orphaned()
      .filter(entry => !KNOWN_ORPHANED.includes(entry.name))
      .map(entry => `  .${entry.name} —— 定义在 ${entry.files.join('、')}`);

    expect(violations, [
      `${violations.length} 个类名在样式表里定义了，但组件里已经没人用：`,
      ...violations,
      '',
      '删掉那段 CSS。它不影响渲染，但会让下一个人把死规则当成活的一起推理，',
      '而如果它上面挂着状态样式（`.x.is-y`），那个状态其实已经失效了。',
      '不要往 KNOWN_ORPHANED 里加 —— 那份清单只应变短。',
    ].join('\n')).toEqual([]);
  });

  it('豁免清单里没有过期条目', () => {
    // 同 KNOWN_UNSTYLED 的第二条：删完 CSS 忘了删清单条目也要红，
    // 否则清单会一直停在初始长度，「哪些还没清」这个信息就失效了。
    const stillOrphaned = new Set(orphaned().map(entry => entry.name));
    const stale = KNOWN_ORPHANED.filter(name => !stillOrphaned.has(name));
    expect(stale, `这些条目已不再是死类名，从 KNOWN_ORPHANED 里删掉：\n${stale.join('\n')}`)
      .toEqual([]);
  });

  it('设计稿拷贝不参与这条守卫', () => {
    /*
     * 回归锁。`mockup.css` 里有 60 多个项目没用的类名（稿有项目渲染方式
     * 不同的屏），一旦豁免失效，这条守卫会给出一份没人会去清的名单，
     * 然后被整体跳过——那等于白写。
     */
    const onlyInMockup = [...definedClassesByFile()]
      .filter(([, files]) => files.size === 1 && files.has(MOCKUP_FILE))
      .map(([name]) => name);
    expect(onlyInMockup.length, '设计稿拷贝里应当有一批项目未使用的类名').toBeGreaterThan(20);

    const reported = new Set(orphaned().map(entry => entry.name));
    const leaked = onlyInMockup.filter(name => reported.has(name));
    expect(leaked, `这些只在设计稿拷贝里的类名不该被报出来：\n${leaked.join('\n')}`).toEqual([]);
  });

  /**
   * `.A.B` 这类复合选择器：两个类名各自都活着，但从来不落在同一个元素上。
   *
   * ## 为什么按类名扫不出来
   *
   * 上面那条守卫的粒度是「类名」。而实际发生过的缺陷是这个形状：
   *
   * ```css
   * .ov-nav-item.is-active { … }
   * ```
   * ```tsx
   * className={`ov-nav-item${active ? ' on' : ''}`}   // 组件按稿改成了 on
   * ```
   *
   * `ov-nav-item` 活着（到处在用），`is-active` 也活着（别的组件在用），
   * 于是**两个类名都不是孤儿**，按类名的守卫全绿。但这条规则一辈子不会命中：
   * 选中态实际由稿的 `.ov-nav-item.on` 提供。同一个形状还有 `.cx-cell.is-warn`
   * 对 `cx-cell warn`。
   *
   * 更糟的是 `is-` 这个前缀出现在某处拼接里（`` `kb-chunk is-${status}` ``），
   * 于是上面那条守卫的动态前缀豁免会放过**所有** `is-*` 单类名——这类变体
   * 在按类名的方向上是结构性漏检，不是碰巧没抓到。
   *
   * ## 为什么它比多余的 CSS 严重
   *
   * 孤儿类名只是死代码；变体级死规则是**功能性缺陷**：状态样式静默失效，
   * 界面看起来正常，只是那个状态永远不显示。`.tool.is-blocked` 就是这么发现的
   * （受阻命令与可用命令长得一样，hover 还给可用色）。
   */
  it('复合选择器的两个类名确实会落在同一个元素上', () => {
    /*
     * 把「一处 className」与「一个多 token 的字符串常量」一视同仁地当成一个
     * 元素。后者是 `const ROW = { pass: 'check-row check-pass' }` 这种——
     * 那两个类名确实会挂在同一个元素上，拆散了就会把活规则报成死的。
     */
    const sites = [
      ...classSites(),
      ...literalGroups().map(classes => ({ classes, prefixes: [], opaque: false })),
    ];
    const indirect = indirectClasses();
    const orphanNames = new Set(orphaned().map(entry => entry.name));

    /** 这个元素上可能同时出现这两个类名吗。 */
    function possibleAt(
      site: { classes: string[]; prefixes: string[]; opaque: boolean }, ...pair: string[]
    ): boolean {
      const reach = (name: string): boolean => site.classes.includes(name)
        || site.prefixes.some(prefix => name.startsWith(prefix));
      // 看不透的元素：只要一个类名在，另一个就可能被那段表达式塞进来。
      if (site.opaque && pair.some(reach)) return true;
      return pair.every(reach);
    }

    /**
     * 这个类名的「所在元素」能不能列全。列不全就推不出「从不同现」。
     *
     * 不看拼接前缀：前缀能拼出哪些名字是**已知**的，由 `possibleAt` 逐个元素
     * 判断，比整体放弃精确。真正列不全的只有常量表那条途径。
     */
    function enumerable(name: string): boolean {
      return !indirect.has(name) && sitesByClass.has(name);
    }

    /*
     * 按类名建索引，而不是每条复合规则都把全部出现点线性扫一遍（还要扫两遍）：
     * 那是「规则数 × 出现点数」，组件一多这条守卫就越过 5 秒超时，报红的是
     * 超时而不是断言，看着像守卫坏了。
     *
     * 语义不变：`possibleAt` 要成立，这个元素要么直接含其中一个类名，要么带
     * 动态前缀或看不透的表达式（前缀拼出、或表达式塞进来）。其余元素两个
     * 类名都够不着，不可能成立，所以只查这两类元素就等价于查全部。
     */
    const sitesByClass = new Map<string, typeof sites>();
    for (const site of sites) {
      for (const name of site.classes) {
        const list = sitesByClass.get(name) ?? [];
        list.push(site);
        sitesByClass.set(name, list);
      }
    }
    const looseSites = sites.filter(site => site.opaque || site.prefixes.length > 0);
    function candidateSites(first: string, second: string): typeof sites {
      return [...(sitesByClass.get(first) ?? []), ...(sitesByClass.get(second) ?? []), ...looseSites];
    }

    const dead = new Map<string, Set<string>>();
    for (const { pair, file } of definedCompounds()) {
      const [first, second] = pair;
      if (file === MOCKUP_FILE) continue;             // 设计稿拷贝，同上一条
      if (first.startsWith('cm-') || second.startsWith('cm-')) continue;
      // 整个类名已经是孤儿的，交给上面那条守卫报——那边会连这条规则一起删掉。
      if (orphanNames.has(first) || orphanNames.has(second)) continue;
      if (candidateSites(first, second).some(site => possibleAt(site, first, second))) continue;
      /*
       * 至少一头要能列全。两头都列不全时「没找到同现」可能只是没看见，
       * 不是没发生——宁可漏报：漏一条只是留下一条失效的状态样式（现状），
       * 误报一条会让人删掉正在生效的样式，那是看得见的界面回退。
       */
      if (!enumerable(first) && !enumerable(second)) continue;
      // 键按字典序规范化，否则同一条规则会以两个方向各报一遍。
      const key = [first, second].sort().map(name => `.${name}`).join('');
      const files = dead.get(key) ?? new Set<string>();
      files.add(file);
      dead.set(key, files);
    }

    const violations = [...dead]
      .filter(([key]) => !KNOWN_DEAD_COMPOUNDS.includes(key))
      .sort()
      .map(([key, files]) => `  ${key} —— 定义在 ${[...files].sort().join('、')}`);

    expect(violations, [
      `${violations.length} 条复合选择器不可能命中（两个类名不在同一个元素上）：`,
      ...violations,
      '',
      '这不是多余的 CSS，是**状态样式已经失效**：界面看着正常，那个状态永远不显示。',
      '先确认组件实际用的变体名（多半是设计稿的 `on` / `warn` / `ok`），',
      '再决定是改 CSS 跟上组件，还是这条规则本就该随迁移一起删。',
    ].join('\n')).toEqual([]);
  });
});

/**
 * 省略号截断三件套必须配 `min-width: 0`。
 *
 * ## 这条守的是一个安装态才暴露、且不报错的缺陷
 *
 * `flex: 1` + `white-space: nowrap` + `overflow: hidden` + `text-overflow:
 * ellipsis` 是标准的「一行放不下就打省略号」写法，但它在 flex 容器里**缺一
 * 不可**：flex 项默认 `min-width: auto`，意思是「不得收缩到 min-content 以下」，
 * 而 `nowrap` 让 min-content 等于整行文字的完整宽度。于是这一行拒绝变窄，
 * 反过来把祖先一路顶宽。
 *
 * 症状不是「文字没截断」这么温和。`base.css` 里 `html, body` 是
 * `overflow-x: clip`（刻意选 clip 而非 hidden，见那里的注释），所以顶出去的
 * 部分被**静默切掉**，既没有滚动条也没有任何提示——屏幕上的表现是
 * 「右边的东西不见了」。
 *
 * 实测代价：首页卡片右侧的「继续写 / 打开项目」两个主按钮就是这样消失的。
 * 用户在首页点不进工作区，而界面上没有任何迹象说明那里本该有按钮。同一个
 * 缺陷在 `.editorial-row-name`（编辑部坞）上还有第二份。
 *
 * ## 为什么必须是静态守卫
 *
 * 这类缺陷不报错、不影响 typecheck、组件测试也照绿——jsdom 不做布局，
 * 算不出 min-content，所以渲染测试**永远发现不了它**。只有真跑起来、
 * 且数据恰好够长时才看得见。正是 CLAUDE.md 说的「用测试守住比 code review
 * 可靠」那一类。
 */
describe('省略号截断必须配 min-width: 0', () => {
  /** 粗粒度地把样式表切成一条条规则：选择器 + 声明块。 */
  function rules(): { file: string; selector: string; body: string }[] {
    const found: { file: string; selector: string; body: string }[] = [];
    for (const file of walk(STYLES_DIR, '.css', false)) {
      const text = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
      for (const match of text.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        found.push({
          file: relative(STYLES_DIR, file).replace(/\\/g, '/'),
          selector: (match[1] as string).trim().replace(/\s+/g, ' '),
          body: match[2] as string,
        });
      }
    }
    return found;
  }

  it('凡是 flex 项里用 nowrap 截断的，都声明了 min-width: 0', () => {
    const violations = rules()
      .filter(rule => /white-space:\s*nowrap/.test(rule.body))
      .filter(rule => /flex:\s*(1|0 1|[1-9])/.test(rule.body))
      .filter(rule => !/min-width:\s*0/.test(rule.body))
      .map(rule => `  ${rule.file}  ${rule.selector}`);

    expect(violations, [
      `${violations.length} 处在 flex 项里写了 nowrap 截断但没有 min-width: 0：`,
      ...violations,
      '',
      '缺这一行时省略号永远不会出现，取而代之的是整块布局被顶宽，',
      '超出视口的部分被 base.css 的 overflow-x: clip 静默切掉。',
      '补上 `min-width: 0;`，或者这一项本来就不该收缩的话，去掉 flex 增长。',
    ].join('\n')).toEqual([]);
  });

  it('本轮修掉的两处确实带上了 min-width: 0', () => {
    /*
     * 回归锁，钉住具体选择器。上一条是通用规则，改写选择器名之后仍然通过；
     * 这两处是真出过问题的地方，值得单独按名字守住。
     *
     * 首页按设计稿重写后，出过问题的 .home-task-label 已不存在，锁移到
     * 接替它的 .home-project-meta（同一种「flex 行内单行截断」形态）。
     */
    const byName = new Map(rules().map(rule => [rule.selector, rule.body]));
    for (const selector of ['.home-project-meta', '.editorial-row-name']) {
      const body = byName.get(selector);
      expect(body, `找不到规则 ${selector}`).toBeDefined();
      expect(/min-width:\s*0/.test(body ?? ''), `${selector} 缺 min-width: 0`).toBe(true);
    }
  });
});

describe('提取器本身', () => {
  it('比较运算的操作数不算类名', () => {
    // 这是白名单质量的前提：混进假名字，守卫对它们就永久失效。
    const { classes } = classTokens("rightKind === 'draft' ? 'is-active' : ''", false);
    expect(classes).toEqual(['is-active']);
    expect(classes).not.toContain('draft');
  });

  it('模板串里的静态部分与条件分支都算类名', () => {
    const { classes } = classTokens(
      '`step-chip ${current ? \'is-current\' : done ? \'is-done\' : \'\'}`', false,
    );
    expect(new Set(classes)).toEqual(new Set(['step-chip', 'is-current', 'is-done']));
  });

  it('拼出来的类名被归为 dynamic，不算无样式', () => {
    const { classes, dynamic } = classTokens('`task-status task-${task.status}`', false);
    expect(classes).toEqual(['task-status']);
    expect(dynamic).toEqual(['task-']);
  });

  it('字面串按空白切分', () => {
    const { classes } = classTokens('side-pane left-pane', true);
    expect(classes).toEqual(['side-pane', 'left-pane']);
  });

  /*
   * 下面四条钉的是复合守卫的判断边界。它们不是「测测辅助函数」——
   * 这四种写法各自对应一次实际的误判，方向都是**放过真缺陷**：
   * 一处被判成看不透，那个类名与谁的复合规则就都不敢再判死了。
   */

  it('比较运算整段是条件，不算类名来源', () => {
    // 曾把 `role` 当成塞类名的表达式，于是 `.ov-nav-item.is-active` 漏检。
    expect(isOpaque("role === current ? 'is-active' : ''")).toBe(false);
    expect(isOpaque('`ov-nav-item${on ? \' on\' : \'\'}`')).toBe(false);
  });

  it('拿不到值的表达式算看不透', () => {
    expect(isOpaque('ROW_CLASS[kind]')).toBe(true);
    expect(isOpaque('`row ${ROW_CLASS[kind]}`')).toBe(true);
  });

  it('粘在完整类名后的占位符算看不透', () => {
    /*
     * `ICO_MODIFIER[type]` 的值是 `' is-err'`，带前导空格 —— 等于又挂一个类。
     * 判成看不透才不会把活着的 `.state-ico.is-err` 报成死规则。
     */
    expect(isOpaque('`state-ico${ICO_MODIFIER[type]}`')).toBe(true);
  });

  it('以连字符结尾的前缀拼接不算看不透', () => {
    // 这种名字的形状已知，交给动态前缀清单，比整体放弃精确。
    expect(isOpaque('`asset-status-${status}`')).toBe(false);
    expect(isOpaque('`kb-chunk is-${chunk.index_status}`')).toBe(false);
  });
});
