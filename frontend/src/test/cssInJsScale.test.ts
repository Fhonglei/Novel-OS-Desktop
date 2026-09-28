/**
 * CSS-in-JS 的色值与字号守卫。
 *
 * ## 为什么单独有这一份
 *
 * 项目里管视觉数值的两条守卫都有同一个盲区——它们只看 CSS 文件：
 *
 *   - `scripts/check-contrast.py`（每次 pytest 跑）**只读 tokens.css**；
 *   - `styleScale.test.ts` 只扫 `src/styles/*.css`。
 *
 * 于是写在组件里的 CSS-in-JS 谁都管不到。2026-09-12 的实机全覆盖量测就在
 * 这个缝里逮到一处：CodeMirror 主题的行号槽 `.cm-gutters` 写死了
 * `color: '#65748a'` 与 `fontSize: '10px'`，实测 4.1:1——正文 AA 要 4.5:1，
 * 而且写死色不随主题切换，深浅两套稿纸底拿的是同一个墨色。
 *
 * 它躲过检查躲了很久，因为**两头都觉得是对方的地盘**。所以这里补上第三份，
 * 口径与那两条一致：色值一律走 tokens.css 的令牌，字号一律走 `--fs-*` 字阶。
 *
 * ## 只管色和字号，不管间距
 *
 * `ContextBar` 那颗按钮的 `minHeight: 20` / `padding: '1px 6px'` 是内联尺寸，
 * 组件注释里写明了为什么要压到 20px（上下文摘要行不是动作区）。间距那条线
 * 在 `styleScale.test.ts` 里仍是「封顶不恶化」而不是白名单，这里不越过它
 * 单独给 CSS-in-JS 设一套更严的规矩——两份守卫对同一件事给不同判据，
 * 最后一定是其中一份被改松。
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(__dirname, '..');
const STYLES_DIR = join(SRC_DIR, 'styles');

/**
 * 剥掉注释后的源码。
 *
 * 必须剥，而且必须**保住行号**：修复 `.cm-gutters` 时把稿的原值
 * （#65748a、10px/2.5）写进了注释当依据，不剥就会被自己的说明文字告警；
 * 而删掉注释又会让报错行号指向别处。所以换成等量空白。
 *
 * 字符串里的 `//` 不是注释（`'https://…'`），先把字符串整体遮掉再剥行注释，
 * 否则会从 URL 中间截断，后半行的声明凭空消失——那种漏报比误报更难发现。
 */
function stripComments(source: string): string {
  const blank = (text: string) => text.replace(/[^\n]/g, ' ');
  return source
    .replace(/\/\*[\s\S]*?\*\//g, blank)
    .replace(/(['"`])(?:\\.|(?!\1)[^\\])*\1|\/\/[^\n]*/g, match =>
      match.startsWith('//') ? blank(match) : match);
}

function sourceFiles(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) { sourceFiles(full, found); continue; }
    if (!/\.tsx?$/.test(name) || /\.test\.tsx?$/.test(name)) continue;
    found.push(full);
  }
  return found;
}

/** 仓库相对路径，报错里好定位。 */
const rel = (full: string) => full.slice(SRC_DIR.length + 1).replace(/\\/g, '/');

interface Hit { file: string; line: number; text: string }

function scan(pattern: RegExp): Hit[] {
  const hits: Hit[] = [];
  for (const full of sourceFiles(SRC_DIR)) {
    stripComments(readFileSync(full, 'utf8')).split('\n').forEach((text, index) => {
      if (pattern.test(text)) hits.push({ file: rel(full), line: index + 1, text: text.trim() });
      pattern.lastIndex = 0;
    });
  }
  return hits;
}

describe('CSS-in-JS 的视觉数值', () => {
  it('没有写死的色值', () => {
    /*
     * tokens.css 文件头写着「整个界面里不允许出现这个文件之外的色值字面量」。
     * 那句话此前只对 CSS 生效。
     */
    const violations = scan(/(?:^|[\s{,])(?:color|backgroundColor|borderColor|background|fill|stroke|caretColor|outlineColor)\s*:\s*(['"`])#[0-9a-fA-F]{3,8}\1/)
      .map(hit => `  ${hit.file}:${hit.line}  ${hit.text}`);

    expect(violations, [
      `${violations.length} 处在组件里写死了色值：`, ...violations,
      '',
      '改用 tokens.css 的令牌（var(--ink-2)、var(--sheet-ink-3) 一类）。',
      '写死色除了绕开对比度实算，还有一个更难发现的后果：它不随主题切换，',
      '深色和浅色会拿到同一个值——.cm-gutters 就是这么来的。',
    ].join('\n')).toEqual([]);
  });

  it('没有写死的字号', () => {
    const violations = scan(/fontSize\s*:\s*(['"`])[0-9.]+(?:px|rem|em)\1/)
      .map(hit => `  ${hit.file}:${hit.line}  ${hit.text}`);

    expect(violations, [
      `${violations.length} 处在组件里写死了字号：`, ...violations,
      '',
      '改用字阶令牌：fontSize: \'var(--fs-1)\'（11.5px）一类，档位见 tokens.css。',
      'styles/*.css 那 457 处已经在 2026-09-12 归并完，组件里这几处当时漏在外面，',
      '其中两处正好是 10px 与 10.5px——报告第十章点名的过小字号。',
    ].join('\n')).toEqual([]);
  });

  it('引用的字号令牌都存在', () => {
    /*
     * 与 `styleScale.test.ts` 同款检查，理由也一样：拼错的 var() 不会报错，
     * 只会静默回退到继承字号。CSS-in-JS 里更不容易看出来——那里没有样式表
     * 可以对照着翻。
     */
    const tokens = readFileSync(join(STYLES_DIR, 'tokens.css'), 'utf8');
    const defined = new Set(
      [...tokens.matchAll(/(--[\w-]*(?:fs|font-size)[\w-]*):\s*[0-9.]+px/g)].map(m => m[1]!),
    );
    const violations: string[] = [];

    for (const full of sourceFiles(SRC_DIR)) {
      stripComments(readFileSync(full, 'utf8')).split('\n').forEach((text, index) => {
        for (const match of text.matchAll(/fontSize\s*:\s*['"`]var\((--[\w-]+)\)['"`]/g)) {
          if (!defined.has(match[1]!)) violations.push(`  ${rel(full)}:${index + 1}  var(${match[1]})`);
        }
      });
    }

    expect(violations, [
      `${violations.length} 处引用了没有定义的字号令牌：`, ...violations,
      '', `tokens.css 里定义过的是 ${[...defined].join(' / ')}。`,
    ].join('\n')).toEqual([]);
  });
});
