/**
 * 数值档位守卫：字号、间距、控件尺寸。
 *
 * ## 为什么和 styleCoverage 分开
 *
 * `styleCoverage.test.ts` 文件头自己写着「样式存在 ≠ 样式正确：本守卫只回答
 * 有没有，不回答对不对」。那一份守的是类名与作用域，**完全不看数值**。
 * 于是 2026-09-10 的 UI 审查报出的第十章三条基线——字号档、间距栅格、
 * 控件尺寸——没有任何自动化在管，可以无声漂移。
 *
 * 实测到的漂移程度（本文件建立时）：项目 CSS 里 `font-size` 有 21 种取值，
 * 其中 ≤10.5px 占 122 处；单值 padding/margin/gap 里有一批落在
 * 4/8/12/16/24/32 栅格之外。这不是几处疏漏，是整体没有收敛。
 *
 * ## 两条线现在处在不同阶段
 *
 * **字号已经收敛，这里守的是白名单。** 2026-09-12 把那 21 种取值归并成
 * `tokens.css` 的九个令牌（`--fs-1..7` 加两个图形档），457 处字面量换成了
 * `var(--fs-*)`。`base.css` 文件头声明的固定字阶从此有了实体：档位改一次
 * 全局生效，而不是四百多处各改各的。所以下面的字号检查不再数「有多少处
 * 过小」，而是问「这个值在不在档上」——新写一个 10px 会当场失败。
 *
 * 之所以能改，是因为归并有权威依据（base.css 声明的字阶），不是审美偏好；
 * 且 122 处过小字号里压着 `.finding-severity`、`.task-status`、`.canon-status`、
 * `.status-pill small` 这类关键状态，报告第十章「关键状态不使用过小灰字」
 * 点的就是它们。
 *
 * **间距仍是封顶，不是达标。** off-grid 那批大多来自照抄设计稿
 * （`mockup.css` 本身就是 9/7/5px 那套非 4px 栅格），且 1/2/3px 的微调
 * 常常是 border 补偿或紧凑徽章，强行推到 4px 会改变外观而不是修正它。
 * 所以那条仍然只锁**当前基线不许变差**，封顶值只应下调。
 *
 * 硬下限在两个阶段都在：字号不得低于 8px（低于这个数中文已不可辨）。
 *
 * ## 为什么排除 mockup.css
 *
 * 它是设计稿 CSS 的近原样拷贝，保持与稿一致的价值高于符合本项目栅格
 * （理由见该文件头与 `styleCoverage.test.ts` 的反向守卫豁免）。对它设档位
 * 等于要求它偏离稿，方向就错了。
 */

import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const STYLES_DIR = join(__dirname, '..', 'styles');

/** 设计稿拷贝不参与档位守卫，见文件头。 */
const MOCKUP = 'mockup.css';

/** 常用间距层级（报告第 204 行）。 */
const SPACING_GRID = new Set([0, 4, 8, 12, 16, 24, 32]);

/**
 * 中文可辨认的字号下限。
 *
 * 比报告给的 12-13px 宽松得多，因为这一条是**硬错误**而非风格：8px 以下的
 * 汉字笔画会糊成一团，无论它承载什么内容都读不出来。风格档位由下面的计数
 * 封顶管。
 */
const MIN_FONT_PX = 8;

/**
 * 「过小字号」这条线来自报告的「次要说明 12-13px」——低于 11 的都已经明显偏离。
 *
 * 归并之前这里是个计数封顶（122，由本守卫自己数出）。现在字号走令牌，
 * 档位表里根本不存在这个区间的值，于是它退化成一句断言：最小的那一档
 * 也要在线上。真正拦住新增小字的是下面的「档位白名单」。
 */
const SMALL_FONT_PX = 10.5;

/**
 * 允许写字面量字号的地方。每条都要有「为什么这一处不能走字阶」的理由，
 * 且这份清单**只应变短**。
 */
const FONT_LITERAL_EXEMPT: ReadonlyArray<{ file: string; selector: string; why: string }> = [
  {
    file: 'wizard.css',
    selector: '.wizard-flow .wizard-prose',
    why: '生成结果的正文预览是长文阅读，不是界面文字。报告第十章「长文正文独立设置」；'
      + '它与手稿区的 --prose-font-size 同属一类，跟着界面字阶走反而会让预览和成稿不一致。',
  },
];

/**
 * 字阶令牌表，从 `tokens.css` 现读。
 *
 * 不在这里硬写一份副本：档位改了而守卫里的副本没改，守的就是一个已经不存在
 * 的边界——这正是上一版「封顶 122」在字面量换成 var() 之后会遇到的问题
 * （统计不到了，处数自动归零，看起来像清理干净了，其实是守卫瞎了）。
 */
function fontScale(): Map<string, number> {
  const tokens = readFileSync(join(STYLES_DIR, 'tokens.css'), 'utf8');
  const scale = new Map<string, number>();
  for (const match of tokens.matchAll(/(--fs-[\w-]+):\s*([0-9.]+)px/g)) {
    scale.set(match[1]!, Number(match[2]));
  }
  return scale;
}

/**
 * off-grid 单值间距的当前封顶。
 *
 * 100 是本守卫口径下的实测数（163 个单值声明里的 100 个）。同样只应下调。
 *
 * 建立时先按「含多值简写」的口径数得 348，用它当封顶等于形同虚设——比实际
 * 宽松 3.5 倍，可以再加两百处 off-grid 而测试仍绿。封顶必须由**这条守卫
 * 自己的匹配规则**产出，换口径就要重算，否则守的是一个不存在的边界。
 */
const OFF_GRID_SPACING_BUDGET = 100;

function projectStyleFiles(): string[] {
  return readdirSync(STYLES_DIR)
    .filter(name => name.endsWith('.css') && name !== MOCKUP)
    .sort();
}

/**
 * 抹掉注释后的文件内容。注释里的示例数值不该被当成生效声明。
 *
 * 把注释换成**等量空白**而不是删掉：删掉会让多行注释后面的所有行号往前挪，
 * 于是报错里的 `panels.css:153` 指向的根本不是出事那一行，照着去看只会更迷惑。
 * 换成空格则行号、列号都与原文一一对应。
 */
function sourceOf(name: string): string {
  return readFileSync(join(STYLES_DIR, name), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, comment => comment.replace(/[^\n]/g, ' '));
}

interface Hit {
  file: string;
  line: number;
  value: number;
  text: string;
}

function collect(pattern: RegExp): Hit[] {
  const hits: Hit[] = [];
  for (const file of projectStyleFiles()) {
    const lines = sourceOf(file).split('\n');
    lines.forEach((text, index) => {
      for (const match of text.matchAll(pattern)) {
        hits.push({
          file, line: index + 1, value: Number(match[1]), text: text.trim(),
        });
      }
    });
  }
  return hits;
}

describe('字号档位', () => {
  it('字阶令牌本身都在可辨认范围内', () => {
    /*
     * 硬下限，不设豁免清单。低于 8px 的汉字读不出来——这与「是不是次要信息」
     * 无关，不可辨认的次要信息等于没写。
     *
     * 档位表只有九条，所以这里连带把「最小的那一档也得高于过小线」一起钉了：
     * 归并的全部意义就在于最小档从 8px 抬到了 11.5px，若有人把 --fs-1 改回
     * 10px，一次改动就能让 200 多处同时变回过小字，而其他检查都不会响。
     */
    const scale = fontScale();
    expect(scale.size, 'tokens.css 里找不到 --fs-* 字阶令牌').toBeGreaterThan(0);

    const tooSmall = [...scale].filter(([, px]) => px < MIN_FONT_PX)
      .map(([name, px]) => `  ${name}: ${px}px`);
    expect(tooSmall, [
      `${tooSmall.length} 个字阶令牌小于 ${MIN_FONT_PX}px：`, ...tooSmall,
      '', '这个尺寸的汉字笔画会糊成一团。装饰性字符（折叠箭头一类）用 --fs-glyph，',
      '或者改 SVG 图标（见 IconSprite），而不是把字缩到读不出来。',
    ].join('\n')).toEqual([]);

    const textScale = [...scale].filter(([name]) => !name.startsWith('--fs-glyph'));
    const smallest = Math.min(...textScale.map(([, px]) => px));
    expect(smallest, [
      `最小的文本档是 ${smallest}px，不高于过小线 ${SMALL_FONT_PX}px。`,
      '',
      '报告第十章要求「关键状态不使用过小灰字」。归并前有 122 处 ≤10.5px，',
      '其中就有 .finding-severity、.task-status、.canon-status、.status-pill small。',
      '把最小档降回去等于一次性把它们全部退回原状。',
    ].join('\n')).toBeGreaterThan(SMALL_FONT_PX);
  });

  it('界面字号一律引用字阶令牌', () => {
    /*
     * 白名单式检查：写字面量就是违规，不再计数封顶。
     *
     * 计数封顶在令牌化之后会**自己失效**——字面量换成 `var(--fs-1)` 以后
     * 正则就匹配不到了，处数归零，测试全绿，而实际上没有任何东西再拦得住
     * 新写的 `font-size: 9px`。所以这条必须换口径：不数多少处，只问在不在档上。
     */
    const exempt = new Set(FONT_LITERAL_EXEMPT.map(item => `${item.file}|${item.selector}`));
    const violations: string[] = [];

    for (const file of projectStyleFiles()) {
      const lines = sourceOf(file).split('\n');
      lines.forEach((text, index) => {
        // (?<![-\w]) 挡住 --prose-font-size：自定义属性名里含 font-size，
        // 它是手稿排版偏好的运行时值，由 ManuscriptPane 覆盖，不是界面字号。
        for (const match of text.matchAll(/(?<![-\w])font-size:\s*([0-9.]+)px/g)) {
          let selector = '?';
          for (let k = index; k >= 0; k--) {
            const inline = lines[k]!.match(/^\s*([^{}]+?)\s*\{[^}]*font-size/);
            const block = lines[k]!.match(/^\s*([^{}]+?)\s*\{\s*$/);
            if (k === index && inline) { selector = inline[1]!; break; }
            if (block) { selector = block[1]!; break; }
          }
          if (exempt.has(`${file}|${selector}`)) continue;
          violations.push(`  ${file}:${index + 1}  ${match[1]}px  {${selector}}`);
        }
      });
    }

    expect(violations, [
      `${violations.length} 处字号写了字面量而不是字阶令牌：`, ...violations,
      '',
      '档位见 tokens.css 的 --fs-1..--fs-7（11.5 / 12 / 13 / 14 / 16 / 20 / 24px），',
      '图形字符用 --fs-glyph / --fs-glyph-lg。就近选一档，不要新造中间值——',
      '21 种取值就是这么攒出来的。',
      '确实不能走字阶的，加进 FONT_LITERAL_EXEMPT 并写明理由。',
    ].join('\n')).toEqual([]);
  });

  it('font 简写里的字号也走字阶', () => {
    /*
     * `font: 700 11px/1.2 serif` 这种简写里的字号，上面那条**匹配不到**——
     * 它找的是 `font-size:`。归并当天漏了 8 处，其中 4 处是 ≤10.5px 的过小字号，
     * 而且它们从来没进过老守卫那个「122 处」的基线：口径从第一天起就少了一块。
     *
     * 是在真实数据的首页上撞见的（`.home-cover-label` 写着
     * `font: 700 11px/1.2`），不是数出来的——所以单独钉一条，别再靠撞。
     */
    const violations: string[] = [];
    for (const file of projectStyleFiles()) {
      sourceOf(file).split('\n').forEach((text, index) => {
        // (?<![-\w]) 挡住 font-size / font-family 等带连字符的属性名。
        for (const match of text.matchAll(/(?<![-\w])font:\s*[^;}]*?([0-9.]+)px/g)) {
          violations.push(`  ${file}:${index + 1}  ${match[1]}px  ${text.trim().slice(0, 72)}`);
        }
      });
    }

    expect(violations, [
      `${violations.length} 处 font 简写里写了字面量字号：`, ...violations,
      '',
      '简写里也可以用令牌：`font: 700 var(--fs-1)/1.2 var(--prose-serif, serif)`。',
      '注意 font 简写会重置未列出的字体属性，改的时候只换数字那一段，别动其余部分。',
    ].join('\n')).toEqual([]);
  });

  it('引用的字阶令牌都存在', () => {
    /*
     * 拼错的 `var(--fs-8)` 不会报错，只会**静默回退**到继承来的字号：
     * 页面还能看，只是那一处悄悄换了大小。这种缺陷肉眼几乎发现不了，
     * 所以在这里钉住——它比写错字面量更难查。
     */
    /*
     * 认的是 tokens.css 里**定义过的**字号令牌，不是只认 --fs-*：手稿正文那套
     * （--prose-font-size，由 ManuscriptPane 按用户偏好覆盖）也是合法引用，
     * 版本对比的 .diff-text 就得跟着它走，跟界面字阶走反而错。
     */
    const tokens = readFileSync(join(STYLES_DIR, 'tokens.css'), 'utf8');
    const defined = new Set(
      [...tokens.matchAll(/(--[\w-]*(?:fs|font-size)[\w-]*):\s*[0-9.]+px/g)].map(m => m[1]!),
    );
    const violations: string[] = [];

    for (const file of projectStyleFiles()) {
      const lines = sourceOf(file).split('\n');
      lines.forEach((text, index) => {
        for (const match of text.matchAll(/font-size:\s*var\((--[\w-]+)\)/g)) {
          const name = match[1]!;
          if (!defined.has(name)) violations.push(`  ${file}:${index + 1}  var(${name})`);
        }
      });
    }

    expect(violations, [
      `${violations.length} 处引用了没有定义的字号令牌：`, ...violations,
      '',
      `tokens.css 里定义过的是 ${[...defined].join(' / ')}。`,
      'CSS 变量解析不到不会报错，只会静默回退到继承字号——测试不钉就没人发现。',
    ].join('\n')).toEqual([]);
  });
});

describe('间距栅格', () => {
  it('off-grid 间距的处数没有增加', () => {
    /*
     * 只看单值声明（`padding: 6px` / `gap: 10px`），不拆多值简写。
     *
     * 多值简写（`padding: 8px 10px 4px`）里混着 on/off-grid 很常见，拆开统计
     * 会让这个数字随「怎么拆」浮动，而这条守卫要的是一个稳定可比的基线。
     * 单值声明足以反映漂移趋势：新写的规则若用了 7px 这类值，多半是单值。
     */
    const offGrid = collect(/(?:^|[;{\s])(?:padding|margin|gap|row-gap|column-gap):\s*([0-9.]+)px\s*(?=[;}]|$)/g)
      .filter(hit => !SPACING_GRID.has(hit.value));

    expect(offGrid.length, [
      `off-grid 单值间距有 ${offGrid.length} 处，封顶 ${OFF_GRID_SPACING_BUDGET}。`,
      '',
      `常用层级是 ${[...SPACING_GRID].join(' / ')}（令牌 --s1..--s6，见 tokens.css）。`,
      '优先用令牌而不是字面值：改一次栅格就能全局生效。',
      '这个封顶只应变小。',
    ].join('\n')).toBeLessThanOrEqual(OFF_GRID_SPACING_BUDGET);
  });

  it('间距令牌都还在', () => {
    // 档位守卫的前提是那套令牌存在。被重命名或删掉时，上面那条会因为
    // 「大家都改回字面值」而缓慢失效，所以单独钉住。
    const tokens = readFileSync(join(STYLES_DIR, 'tokens.css'), 'utf8');
    for (const [name, px] of [
      ['--s1', 4], ['--s2', 8], ['--s3', 12], ['--s4', 16], ['--s5', 24], ['--s6', 32],
    ] as const) {
      expect(
        new RegExp(`${name}:\\s*${px}px`).test(tokens),
        `tokens.css 里找不到 ${name}: ${px}px。改动间距令牌要同步 SPACING_GRID。`,
      ).toBe(true);
    }
  });
});

describe('控件尺寸档位', () => {
  /**
   * 按钮两档：`.btn` 34px、`.btn.small` 29px。
   *
   * 这两个数不是随手定的：`controls.css` 那段注释记录了来由——曾经同一个
   * 「重试」在不同屏上有 22/26/29/34px 四种高度，因为 `.mk` 外的 `.btn`
   * 一条规则都吃不到。改这两个值要连同 `StateBlock` 的组件契约一起改。
   */
  it('按钮高度还是那两档', () => {
    const controls = sourceOf('controls.css');
    expect(/\.btn\s*\{[^}]*height:\s*34px/.test(controls), '.btn 不再是 34px 高').toBe(true);
    expect(/\.btn\.small\s*\{[^}]*height:\s*29px/.test(controls), '.btn.small 不再是 29px 高').toBe(true);
  });

  it('图标按钮的点击区不低于 WCAG 2.5.8 的 24px', () => {
    /*
     * `.btn-icon` 通用档是 26px（紧凑区：树头、卡片操作、dock），顶栏另有
     * 一条覆写到 32px 与状态胶囊齐平（`shell.css` 有注释说明）。
     *
     * 判据取 WCAG 2.5.8 的 24×24px（AA 级）而不是 2.5.5 的 44px（AAA）：
     * 后者会把这套桌面密度的界面整体推翻，而这不是本项目的目标等级。
     * 26px 过线，但余量只有 2px——所以钉住，别让它继续缩。
     */
    const violations = collect(/(?:width|height|min-width|min-height):\s*([0-9.]+)px/g)
      .filter(hit => /\bbtn-icon\b/.test(hit.text) || /\bicon-btn\b/.test(hit.text))
      .filter(hit => hit.value < 24)
      .map(hit => `  ${hit.file}:${hit.line}  ${hit.value}px  ${hit.text}`);

    expect(violations, [
      `${violations.length} 处图标按钮的尺寸低于 24px：`,
      ...violations,
      '',
      'WCAG 2.5.8（AA）要求可点目标至少 24×24px。视觉上要更小的话，',
      '用 padding 把点击区撑到 24px，而不是缩小整个按钮。',
    ].join('\n')).toEqual([]);
  });

  it('焦点可见性没有被 outline: none 抹掉', () => {
    /*
     * 报告第 206 行要求图标按钮「保证足够点击区域与键盘焦点」。
     * `base.css` 的全局 `:focus-visible` 已经给了 2px 描边，注释也写明
     * 「不允许任何地方 outline:none 抹掉」——但那只是注释。
     *
     * 允许的例外是同时给了替代指示（box-shadow 或 border 变化）的那种写法，
     * 所以这里只报「光秃秃的 outline: none」。
     */
    const violations: string[] = [];
    for (const file of projectStyleFiles()) {
      const text = sourceOf(file);
      for (const match of text.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const body = match[2] ?? '';
        if (!/outline:\s*(none|0)\b/.test(body)) continue;
        // 有替代指示就放过：描边被换成了阴影或边框，焦点仍然看得见。
        if (/box-shadow|border|outline-offset/.test(body)) continue;
        violations.push(`  ${file}  ${(match[1] ?? '').trim().replace(/\s+/g, ' ')}`);
      }
    }

    expect(violations, [
      `${violations.length} 处用 outline: none 去掉了焦点描边，且没有替代指示：`,
      ...violations,
      '',
      '键盘用户靠这圈描边知道焦点在哪。要改样式就换一种可见指示',
      '（box-shadow 或 border），不能只去掉。见 base.css 的 :focus-visible。',
    ].join('\n')).toEqual([]);
  });
});
