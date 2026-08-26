/**
 * 图标 sprite 守卫。
 *
 * ## 守的是一类静默失效
 *
 * 图标全部走 `<use href="#i-xxx">`，而 `<use>` 指向一个不存在的 id 时浏览器
 * **什么都不画，也什么都不说**：不报错、不占位、控制台没有警告。屏幕上的
 * 表现只是「这里本该有个图标」，而且只有打开那一屏、盯着那个位置才看得出来。
 *
 * `Icon` 的 `name` 是联合类型，拼错在 typecheck 就会红——所以这一层已经有
 * 保护。这个守卫补的是 typecheck 管不到的两侧：
 *
 * 1. **联合类型与 sprite 本体对不上**。往 `IconName` 加一个名字但忘了搬对应的
 *    `<symbol>`，typecheck 全绿，图标画不出来。
 * 2. **绕过 `Icon` 直接写 `<use href="#i-...">`**。那条路不过类型系统。
 *
 * 顺带钉住「sprite 只有一份」：`<use>` 是同文档引用，挂两次得到重复 id，
 * 浏览器取第一个，症状是「改了图标没生效」。
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const SPRITE_FILE = join(SRC_DIR, 'components', 'IconSprite.tsx');

function walk(dir: string, suffix: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) found.push(...walk(full, suffix));
    else if (entry.name.endsWith(suffix)) found.push(full);
  }
  return found;
}

/** sprite 里真正定义了的 symbol id（去掉 `i-` 前缀）。 */
function spriteNames(): Set<string> {
  const text = readFileSync(SPRITE_FILE, 'utf8');
  const names = new Set<string>();
  for (const match of text.matchAll(/<symbol id="i-([a-z-]+)"/g)) {
    names.add(match[1] as string);
  }
  return names;
}

/** `IconName` 联合类型里列出的名字。 */
function declaredNames(): Set<string> {
  const text = readFileSync(SPRITE_FILE, 'utf8');
  const block = /export type IconName =([\s\S]*?);/.exec(text);
  if (block === null) throw new Error('IconSprite.tsx 里找不到 IconName 的定义。');
  const names = new Set<string>();
  for (const match of (block[1] as string).matchAll(/'([a-z-]+)'/g)) {
    names.add(match[1] as string);
  }
  return names;
}

describe('图标 sprite', () => {
  it('sprite 不是空的，否则下面的断言等于空转', () => {
    expect(spriteNames().size).toBeGreaterThan(20);
  });

  it('IconName 声明的每个名字都有对应的 symbol', () => {
    const sprite = spriteNames();
    const missing = [...declaredNames()].filter(name => !sprite.has(name));
    expect(missing, [
      `${missing.length} 个名字在 IconName 里声明了，但 sprite 里没有 symbol：`,
      ...missing.map(name => `  '${name}' —— 缺 <symbol id="i-${name}">`),
      '',
      '这类缺陷 typecheck 查不出来：类型对得上，但 <use> 指向不存在的 id，',
      '浏览器静默什么都不画。去设计稿里把那个 symbol 搬过来。',
    ].join('\n')).toEqual([]);
  });

  it('sprite 里的每个 symbol 都在 IconName 里声明了', () => {
    /*
     * 反向那条同样必要：搬了 symbol 但没加进联合类型，那个图标用不了
     * （写 name 会被 typecheck 拦），于是它成了一段没人能用的死代码。
     */
    const declared = declaredNames();
    const undeclared = [...spriteNames()].filter(name => !declared.has(name));
    expect(undeclared, `这些 symbol 没在 IconName 里声明，没人能用：${undeclared.join('、')}`)
      .toEqual([]);
  });

  it('没有组件绕过 Icon 直接写 <use href="#i-...">', () => {
    /*
     * 直接写 `<use>` 不过类型系统，是上面那两条守不到的口子。
     * sprite 本体除外——它就是定义 symbol 的地方。
     */
    const offenders: string[] = [];
    for (const file of walk(SRC_DIR, '.tsx')) {
      if (file === SPRITE_FILE) continue;
      const text = readFileSync(file, 'utf8');
      if (/<use\s+href=/.test(text)) {
        offenders.push(relative(SRC_DIR, file).replace(/\\/g, '/'));
      }
    }
    expect(offenders, [
      '这些文件直接写了 <use href>，绕过了 Icon 的类型检查：',
      ...offenders.map(name => `  ${name}`),
      '',
      '改用 <Icon name="…" />：拼错名字会在 typecheck 就红，而直接写 <use>',
      '拼错只会让图标静默消失。',
    ].join('\n')).toEqual([]);
  });

  it('sprite 只在 App 里挂一次', () => {
    /*
     * 重复 id 时浏览器取第一个，症状是「改了图标没生效」——很难往
     * 「挂了两份 sprite」这个方向想。
     *
     * App 有两条 place 分支（首页 / 工作区），各自 return，所以源码里
     * `<IconSprite />` 出现两次是对的：两条分支互斥，运行时只渲染一个。
     */
    const users: string[] = [];
    for (const file of walk(SRC_DIR, '.tsx')) {
      if (file === SPRITE_FILE) continue;
      const text = readFileSync(file, 'utf8');
      const hits = [...text.matchAll(/<IconSprite\s*\/>/g)].length;
      if (hits > 0) users.push(`${relative(SRC_DIR, file).replace(/\\/g, '/')}（${hits} 处）`);
    }
    expect(users).toEqual(['app/App.tsx（2 处）']);
  });
});
