/**
 * `.mk` 作用域边界上的两类静态守卫。
 *
 * 一份 CSS 被包进 `.mk {}` 之后，「元素在不在 `.mk` 底下」就成了样式能不能生效
 * 的前提条件。两边各有一种翻车方式，本文件各守一条：
 *
 * 1. **项目自己的修饰类用在 `.mk` 内** → 输掉层叠，颜色被抢走（下半场第一个
 *    describe）。
 * 2. **设计稿的结构用在 `.mk` 外** → 子件名照抄成裸名，完全没样式（文件末尾
 *    第二个 describe）。
 *
 * 两条都是真浏览器才能发现的失效，实测各踩中 6 处和 2 处。
 *
 * ## 第一类：守的是一类只有真浏览器能发现的失效
 *
 * `styles/mockup.css` 整份包在 `.mk {}` 里并使用 CSS 嵌套，里面的 `.tag{…}`
 * 编译出来是后代选择器 `.mk .tag`，**特异性 0,2,0**。本项目自己的修饰类
 * （`.tag-warn` / `.tag-bad` 这些）是裸类，**0,1,0**。
 *
 * 于是在任何 `.mk` 祖先底下：
 *
 * ```
 * <span className="tag tag-warn">已停用</span>
 * ```
 *
 * 的 `color` / `background` 来自 `.mk .tag`（中性灰），而不是 `.tag-warn`
 * （琥珀）。实测（真浏览器 `getComputedStyle`，同一对类名分别插进 `.mk` 内外比）：
 *
 * ```
 * 内 rgb(156,163,175) 灰      外 rgb(234,179,107) 琥珀
 * ```
 *
 * 这不是「颜色略有差异」：「已停用」「缺绑定」「已过期」这些标签**唯一的信息
 * 就是颜色**，灰掉之后它和旁边的中性标签长得一样，警示等于被删了。
 *
 * 三层现有测试都看不见它：typecheck 看不见字符串 className；样式覆盖守卫只问
 * 「这个类名有没有样式定义」，`.tag-warn` 确实有定义、只是输了层叠；jsdom 不做
 * 层叠计算。所以这里用静态扫描补上。
 *
 * ## 正确写法
 *
 * 用设计稿自己的修饰类：`.tag.amber` / `.tag.red` / `.tag.green` / `.tag.purple`。
 * 它们编译成 `.mk .tag.amber`（0,3,0），稳赢。需要等宽时叠 `.tag-mono`——
 * `.mk .tag` 没有声明 `font-family`，那一半不会被抢走。
 *
 * ## 名单怎么维护
 *
 * 「哪些修饰类只靠颜色传信息」由本守卫**从 CSS 里推导**，不写死：凡是形如
 * `.tag-*` 且声明了 `color` 或 `background` 的规则都算。所以新增这类修饰类不需要
 * 改这个文件。
 *
 * 需要手动维护的只有 `MK_SCOPED`——哪些源码文件渲染在 `.mk` 底下。给新的一屏套上
 * `MkScope` 时，把它加进去。
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const STYLES_DIR = join(SRC_DIR, 'styles');

/*
 * 渲染在 `.mk` 祖先底下的源码。目录项表示整个目录。
 *
 * - `features/settings`：模型配置屏的 `.ov-split` 必须落在最外层元素上（设计稿
 *   `#scrModels` 就是这么写的），而 `.mk` 必须是祖先，所以那一屏只能整屏包。
 * - `layouts/LeftRail.tsx`：`<nav className="mk side-pane-body">`，整个左栏在内。
 */
const MK_SCOPED = [
  'features/settings',
  'layouts/LeftRail.tsx',
];

function walk(dir: string, suffix: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) found.push(...walk(full, suffix));
    else if (entry.name.endsWith(suffix)) found.push(full);
  }
  return found;
}

/** 归一化成正斜杠的相对路径，Windows 上也能和 MK_SCOPED 比。 */
function rel(file: string): string {
  return relative(SRC_DIR, file).split('\\').join('/');
}

function isMkScoped(file: string): boolean {
  const path = rel(file);
  return MK_SCOPED.some(scope => path === scope || path.startsWith(`${scope}/`));
}

/**
 * 项目 CSS 里「只靠颜色传信息」的 `.tag-*` 修饰类。
 *
 * 判据是规则体里声明了 `color` 或 `background`——那正是会被 `.mk .tag` 抢走的
 * 两个属性。只改字体/字号的（`.tag-mono`）不算：`.mk .tag` 不声明 font-family，
 * 抢不走，叠着用是安全的。
 */
function colourModifiers(): Set<string> {
  const names = new Set<string>();
  for (const file of walk(STYLES_DIR, '.css')) {
    // mockup.css 是设计稿的逐字移植，它自己就在 .mk 里，不参与判定。
    if (file.endsWith('mockup.css')) continue;
    const text = readFileSync(file, 'utf8');
    for (const match of text.matchAll(/\.(tag-[a-z-]+)\s*\{([^}]*)\}/g)) {
      const body = match[2] as string;
      if (/(^|[\s;])(color|background(-color)?)\s*:/.test(body)) {
        names.add(match[1] as string);
      }
    }
  }
  return names;
}

describe('.mk 作用域内不许用项目自己的颜色修饰类', () => {
  it('判据本身要能认出已知的这几个，否则守卫是空转的', () => {
    const mods = colourModifiers();
    /*
     * 这几个都在 bits.css，都是「只靠颜色传信息」的裸类，被 `.mk .tag`
     * （0,2,0）压得住。认不出它们说明上面的正则失效了。
     *
     * 原来这里锚的是 `tag-warn` + `tag-bad`，因为那两个是当初实测被压掉的。
     * `.tag-bad` 后来随 settings.css 清理删掉了（错误分类标签改成
     * `tag red tag-mono`），所以换成同族里仍然活着的三个——锚点必须是活规则，
     * 否则下一次清理又会把守卫连带弄哑。
     */
    expect(mods.has('tag-warn')).toBe(true);
    expect(mods.has('tag-down')).toBe(true);
    expect(mods.has('tag-accent')).toBe(true);
    // 只改字体的不该进来，否则会禁掉安全的叠加写法。
    expect(mods.has('tag-mono')).toBe(false);
  });

  it('MkScope 覆盖的文件里，标签不许用这些修饰类', () => {
    const mods = colourModifiers();
    const offenders: string[] = [];

    for (const file of walk(SRC_DIR, '.tsx')) {
      if (file.endsWith('.test.tsx')) continue;
      if (!isMkScoped(file)) continue;
      const lines = readFileSync(file, 'utf8').split('\n');
      lines.forEach((line, index) => {
        // 只看 className 字面量，避免把注释里提到的类名当成使用。
        for (const attr of line.matchAll(/className=(?:"([^"]*)"|\{`([^`]*)`\})/g)) {
          const value = (attr[1] ?? attr[2] ?? '');
          const classes = value.split(/[\s${}?:'"]+/).filter(token => token !== '');
          if (!classes.includes('tag')) continue;
          for (const mod of classes) {
            if (mods.has(mod)) offenders.push(`${rel(file)}:${index + 1} 用了 .${mod}`);
          }
        }
      });
    }

    expect(offenders, [
      '这些标签在 `.mk` 底下，颜色会被 `.mk .tag`（0,2,0）压成中性灰。',
      '改用设计稿自己的修饰类：tag amber / tag red / tag green / tag purple。',
    ].join('\n')).toEqual([]);
  });

  it('设计稿确实提供了替代的修饰类，否则上一条无处可去', () => {
    const text = readFileSync(join(STYLES_DIR, 'mockup.css'), 'utf8');
    for (const name of ['purple', 'green', 'amber', 'red']) {
      expect(text, `mockup.css 里应有 .tag.${name}`).toContain(`.tag.${name}{`);
    }
  });
});

/*
 * 同一个隐患的另一面：手搓四态件。
 *
 * 上面守的是「项目类名在 `.mk` 内输掉层叠」；这里守的是反向——**照抄设计稿的
 * 子件名，而元素不在 `.mk` 下，一点样式都拿不到**。
 *
 * 设计稿的四态件子件写成 `.state-box .why` / `.state-box .next`；本项目在
 * `.mk` 外用的是加前缀的 `.state-why` / `.state-next`（见 bits.css 文件头）。
 * 手搓 `.state-box` 的人几乎一定会连子件名一起照抄成裸名，于是那两段正文
 * 和普通段落一个颜色一个字号——「为什么为空」「下一步做什么」读起来像正文的
 * 一部分，而这恰恰是四态件唯一的作用。
 *
 * 实测踩中两处（ConsoleOverlay、ErrorsTab），都是这个走法。
 *
 * ## 为什么守「容器」而不是守「裸名」
 *
 * 裸名本身不是错的：`.why` 在设计稿里还有 `.cx-r .why`（上下文报告的行），
 * `.acts` 还有 `.ov-hd .acts` / `.errow .acts`。这些父级底下用裸名完全正确，
 * 全项目有 6 处就是这么用的。按裸名扫会把它们全部误报。
 *
 * 容器名才是能判准的那一层：`.state-box` / `.state-mini` 只有 `StateBlock`
 * 该产出。别处出现就意味着有人在组件外重搭这套结构，前缀十有八九抄错。
 *
 * 样式覆盖守卫接不住：`.why` 在 mockup.css 里确实有定义，那个守卫只回答
 * 「有没有定义」，不回答「有没有匹配上这个元素」。
 */
describe('四态件只许由 StateBlock 产出', () => {
  /* 这些容器类名是四态件的结构骨架，只有组件自己该写。 */
  const CONTAINERS = ['state-box', 'state-mini'];

  /** 唯一允许写这些类名的实现文件。 */
  const OWNER = 'components/StateBlock.tsx';

  it('StateBlock 自己确实在产出这些类名，否则这条守卫盯错了文件', () => {
    const text = readFileSync(join(SRC_DIR, 'components', 'StateBlock.tsx'), 'utf8');
    for (const name of CONTAINERS) {
      expect(text, `StateBlock 应产出 .${name}`).toContain(name);
    }
  });

  it('别处不出现这些容器类名', () => {
    const offenders: string[] = [];
    for (const file of walk(SRC_DIR, '.tsx')) {
      if (file.endsWith('.test.tsx') || rel(file) === OWNER) continue;
      const lines = readFileSync(file, 'utf8').split('\n');
      lines.forEach((line, index) => {
        for (const attr of line.matchAll(/className=(?:"([^"]*)"|\{`([^`]*)`\})/g)) {
          const classes = (attr[1] ?? attr[2] ?? '').split(/[\s${}?:'"]+/);
          for (const cls of classes) {
            if (CONTAINERS.includes(cls)) {
              offenders.push(`${rel(file)}:${index + 1} 手搓了 .${cls}`);
            }
          }
        }
      });
    }
    expect(offenders, [
      '四态件（空/加载/错误/首次/正常）请用 StateBlock 组件，别手搓结构。',
      '手搓的会把设计稿的子件名照抄成裸名（.why / .next），',
      '而项目在 `.mk` 外用的是 .state-why / .state-next——抄错就完全没样式，',
      '且样式覆盖守卫查不出来（它只问「有没有定义」，不问「有没有匹配上」）。',
    ].join('\n')).toEqual([]);
  });
});
