/**
 * 守卫本身的测试。
 *
 * 一条守卫如果抓不出它声称要抓的那个回归，就是摆设——而摆设比没有更糟，
 * 因为它会让人以为这一类事故已经被守住了。所以这里第一条就是拿真实发生过
 * 的那个 bug（日志标记四色变一色）当样本。
 */

import { describe, expect, it } from 'vitest';

import { computeMkOnlyClasses, findMkScopeViolations } from '@/test/mkClassScope';

const mkOnly = computeMkOnlyClasses();

/** 造一棵离屏的树。不用 render，这条守卫只看结构。 */
function tree(html: string): HTMLElement {
  const host = document.createElement('div');
  host.innerHTML = html;
  return host;
}

describe('mk 专属类名的作用域守卫', () => {
  it('mockup.css 里确实有一批只在 .mk 内定义的类名', () => {
    // 这个集合空了说明差集算错了，后面每一条都会变成永远通过。
    expect(mkOnly.size).toBeGreaterThan(50);
  });

  it('两边都有定义的类名不算专属——它在 .mk 外照样拿得到样式', () => {
    /*
      `log-warn` / `log-info` 在 mockup.css 与 panels.css 各有一份。后者是
      给控制台（不在 MkScope 里）补的颜色。`.log-ok` 曾经也是，后来从
      panels.css 删了——ConsoleLevel 没有「已完成」这一档，绿勾会让用户
      以为操作已经成功。删掉之后它只剩稿里那份，所以**是** mk 专属；
      用它当「两边都有」的样本会把这条断言钉在一个已经不成立的事实上。
    */
    expect(mkOnly.has('log-warn')).toBe(false);
    expect(mkOnly.has('log-info')).toBe(false);
  });

  it('抓出「用了 mk 专属类名但祖先里没有 .mk」的元素', () => {
    /*
      `why` / `next` 是稿的裸类名，项目自己的是 `state-why` / `state-next`。
      控制台空态曾经手搓过这两个，结果两段文字和正文一个字号。
    */
    const [first] = [...mkOnly];
    const found = findMkScopeViolations(tree(`<div class="${first!}">x</div>`), mkOnly);
    expect(found).toHaveLength(1);
    expect(found[0]!.className).toBe(first);
  });

  it('祖先里有 .mk 就不算违规——哪怕隔了好几层', () => {
    const [first] = [...mkOnly];
    const found = findMkScopeViolations(
      tree(`<div class="mk"><div class="a"><div class="b"><i class="${first!}"></i></div></div></div>`),
      mkOnly,
    );
    expect(found).toHaveLength(0);
  });

  it('项目自己的类名不报——否则守卫会把整个代码库都标红', () => {
    const found = findMkScopeViolations(
      tree('<div class="state-box"><p class="state-why">为什么为空</p></div>'),
      mkOnly,
    );
    expect(found).toHaveLength(0);
  });

  it('违规路径能定位到具体位置', () => {
    const [first] = [...mkOnly];
    const found = findMkScopeViolations(
      tree(`<div class="console-log"><div class="log-row"><span class="${first!}">·</span></div></div>`),
      mkOnly,
    );
    expect(found[0]!.path).toContain('console-log');
    expect(found[0]!.path).toContain('log-row');
  });

  it('一个元素带两个专属类名时两条都报', () => {
    const [a, b] = [...mkOnly];
    const found = findMkScopeViolations(tree(`<div class="${a!} ${b!}"></div>`), mkOnly);
    expect(found).toHaveLength(2);
  });

  it('没有 class 属性的元素不参与检查', () => {
    const found = findMkScopeViolations(tree('<div><p>纯文本</p></div>'), mkOnly);
    expect(found).toHaveLength(0);
  });

  it('注释里出现的类名不算「有非 mk 定义」', () => {
    /*
     * 缺陷原状：`classesIn` 不剥注释。controls.css 文件头写着
     * 「统一到 `.btn primary`」，于是 `.btn` / `.primary` 被当成全局可用，
     * 守卫对它们永远闭嘴。主按钮在 `.mk` 外一条稿规则都吃不到。
     *
     * 现在 `.btn` 已在 controls.css 里有真实定义，差集把它减掉是对的。
     * 这条钉的是「剥注释」这件事本身：稿里专属、全局文件只在注释里提过
     * 的名字，必须仍算 mk 专属。`.send` 是稿输入区那个 39px 图标钮，
     * 项目刻意没用它（Composer 用文字「发送」），全局样式表里没有真实规则。
     */
    expect(mkOnly.has('send')).toBe(true);
    // 对照：有了全局定义之后，`.btn` 不再专属——否则这条守卫会把所有没包
    // MkScope 的按钮全标红，而它们现在拿得到样式。
    expect(mkOnly.has('btn')).toBe(false);
  });
});
