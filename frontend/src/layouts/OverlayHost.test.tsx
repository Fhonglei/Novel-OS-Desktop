/**
 * 覆盖层外壳的结构守卫。
 *
 * ## 守的是什么
 *
 * 设计稿每一屏的标题行都是同一套：图标 · 页名 · 竖分隔线 · 当前对象 · 右端状态 ·
 * 关闭。`overlay.css` 的文件头记着一次真实事故：那条竖分隔线与「当前在处理什么」
 * 的样式一直躺在样式表里、却没有任何组件用过——**屏幕上从未出现过**，而样式表
 * 看起来像已经做了。样式覆盖守卫查不出这一类（它只问「类名有没有定义」，
 * 那两个确实有定义），所以这里从渲染结果反过来钉。
 *
 * 右端状态用的是插槽而不是字符串：设计稿每屏这一句都不一样。插槽的风险是
 * 「传了但没渲染」和「渲染到了错的位置」——两者在截图上都看不出来（一个空白、
 * 一个挤在页名后面），所以要断言它落在 `.ov-h .r` 里。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { OverlayHost } from '@/layouts/OverlayHost';

function renderHost(overrides: Partial<Parameters<typeof OverlayHost>[0]> = {}) {
  return render(<OverlayHost
    view="settings"
    onClose={vi.fn()}
    {...overrides}
  >
    <p>内容</p>
  </OverlayHost>);
}

describe('覆盖层标题行照设计稿的 .ov-h 搭', () => {
  it('页名、图标、关闭按钮都在同一行里', () => {
    const { container } = renderHost();
    const head = container.querySelector('.ov-h');
    expect(head).not.toBeNull();
    expect(head?.querySelector('h2')?.textContent).toBe('模型与设置');
    // 图标是装饰件，走 sprite；直接写 <use> 会绕过 Icon 的类型检查。
    expect(head?.querySelector('svg.icon-sm use[href^="#i-"]')).not.toBeNull();
    expect(head?.querySelector('button[aria-label="关闭"]')).not.toBeNull();
  });

  it('当前对象带着那条竖分隔线一起出现', () => {
    const { container } = renderHost({ work: '《九天剑主》' });
    const head = container.querySelector('.ov-h');
    expect(head?.querySelector('.bar')).not.toBeNull();
    expect(head?.querySelector('.work')?.textContent).toBe('《九天剑主》');
  });

  it('当前对象为空时不留一条悬空的竖线', () => {
    /*
     * 反面用例。`.bar` 只是一条 1px 竖线，它单独出现时用户无法解释——
     * 而这正是此前那次事故的另一半：样式在、语义不在。
     */
    // 三种「没有对象」都要覆盖：显式 null、空串、以及整个属性不传。
    // 不能把 undefined 塞进 overrides —— exactOptionalPropertyTypes 下
    // 「传 undefined」和「不传」是两件事，前者过不了类型检查。
    for (const work of [null, '']) {
      const { container, unmount } = renderHost({ work });
      expect(container.querySelector('.ov-h .bar')).toBeNull();
      expect(container.querySelector('.ov-h .work')).toBeNull();
      unmount();
    }
    const { container } = renderHost();
    expect(container.querySelector('.ov-h .bar')).toBeNull();
    expect(container.querySelector('.ov-h .work')).toBeNull();
  });

  it('右端状态渲染在 .ov-h .r 里，而不是跟在页名后面', () => {
    const { container } = renderHost({ status: <span>必需槽位已全部绑定</span> });
    const right = container.querySelector('.ov-h .r');
    expect(right?.textContent).toContain('必需槽位已全部绑定');
    /*
     * `.sp` 就是 margin-left:auto，它把这一格推到右端并顺带把关闭按钮顶到最右。
     * 没有它的话状态会紧贴页名，读起来像页名的一部分。
     */
    expect(right?.classList.contains('sp')).toBe(true);
  });

  it('状态为空时那一格仍在，否则关闭按钮会贴到页名后面', () => {
    const { container } = renderHost();
    const right = container.querySelector('.ov-h .r.sp');
    expect(right).not.toBeNull();
    expect(right?.textContent).toBe('');
  });
});

describe('mk 作用域只包标题行', () => {
  it('标题行有 mk 祖先，内容区没有', () => {
    /*
     * mockup.css 编译成后代选择器（`.mk X`），所以 `.mk` 必须是祖先。
     * 同时它不该罩住内容区：那会让 `.mk X`（0,2,0）盖过各屏自己的同名裸类
     * （0,1,0）。需要整屏包的屏自己在内部再包一层（模型配置屏就是这样，
     * 因为设计稿把 `.ov-split` 放在它的最外层元素上）。
     */
    const { container } = renderHost();
    expect(container.querySelector('.ov-h')?.closest('.mk')).not.toBeNull();
    expect(screen.getByText('内容').closest('.mk')).toBeNull();
  });
});
