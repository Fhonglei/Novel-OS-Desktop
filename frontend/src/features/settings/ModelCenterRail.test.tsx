/**
 * 模型中心左栏测试。
 *
 * ## 要守的三件事
 *
 * 1. **八项的文案与顺序对得上设计稿**，且每一项的说明拿得到。
 * 2. **未实现的菜单项仍可点，点开要说明为什么。** 一个没有解释的置灰项，
 *    用户会当成功能坏了。
 * 3. **类名取设计稿的那一套**（`.ov-nav-item` / `.on`），且 `mk` 不能和它们
 *    落在同一个元素上。这一条 jsdom 查不出「样式对不对」，但查得出
 *    「类名在不在、在谁身上」——而那正是之前出错的地方。
 *
 * ## 搬走的两组用例去哪了
 *
 * 原来这里还测「Provider 列表」与「本月用量」，因为那两块曾经画在左栏里。
 * 现在 Provider 选择归 `ProviderSection`（API 管理页），用量归 `UsagePage`，
 * 对应的守卫整组搬到 ProviderSection.test.tsx 与 UsagePage.test.tsx，
 * 一条没删——搬家时按新宿主的措辞重写了断言，守的还是同一件事。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { ModelCenterRail } from '@/features/settings/ModelCenterRail';
import {
  MODEL_CENTER_PAGES, pageMetaOf, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';

function renderRail(overrides: {
  page?: ModelCenterPage;
  onPageChange?: (page: ModelCenterPage) => void;
  unboundRequiredCount?: number;
} = {}) {
  const onPageChange = overrides.onPageChange ?? vi.fn();
  const result = render(<ModelCenterRail
    page={overrides.page ?? 'models'}
    onPageChange={onPageChange}
    unboundRequiredCount={overrides.unboundRequiredCount ?? 0}
  />);
  return { ...result, onPageChange };
}

describe('八项菜单', () => {
  /**
   * 顺序与项数必须与设计稿 `#scrModels` 左栏一致。
   *
   * 单独锁一份字面量而不是只断言长度：之前这里只有 `toHaveLength(7)`，
   * 于是「少了红线管理」和「备用策略/API 管理/调用统计 三项顺序与稿相反」
   * 两个差异都测不出来——数字对上了，内容和顺序没人管。
   *
   * 改这个数组前先确认稿也改了，别只改一边。
   */
  const EXPECTED_ORDER = [
    '模型管理', '模型路由', '模型验真', '备用策略',
    'API 管理', '调用统计', '记忆系统', '红线管理',
  ];

  it('八项全部列出，顺序与设计稿一致', () => {
    expect(MODEL_CENTER_PAGES.map(page => page.label)).toEqual(EXPECTED_ORDER);
  });

  it('八项全部列出，每项的说明都能拿到', () => {
    renderRail();
    expect(MODEL_CENTER_PAGES).toHaveLength(8);
    for (const item of MODEL_CENTER_PAGES) {
      const button = screen.getByRole('button', { name: new RegExp(`^${item.label}`) });
      expect(button).toBeTruthy();
      /*
       * 说明现在挂在 title 上，不再是菜单项里的第二行。
       *
       * 设计稿的左导航是单行（`.ov-nav-item`）——八项各带一整句说明会把
       * 左栏撑得很高，而那些说明用户看一次就够了。这条断言要保的是
       * 「说明没丢」，不是「说明在哪一行」，所以查 title 而不是查文本节点。
       */
      expect(button.getAttribute('title')).toBe(item.hint);
    }
  });

  it('当前页用 aria-current 标出，不只靠颜色', () => {
    renderRail();
    const active = screen.getByRole('button', { name: /^模型管理/ });
    expect(active.getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('button', { name: /^模型路由/ }).getAttribute('aria-current'))
      .toBeNull();
  });

  it('点菜单项上报页面切换', async () => {
    const { onPageChange } = renderRail();
    await userEvent.click(screen.getByRole('button', { name: /^调用统计/ }));
    expect(onPageChange).toHaveBeenCalledWith('usage');
  });

  it('未实现的项标出来，但仍然可点', async () => {
    /*
     * 一个点不动的灰字，用户会当成功能坏了。所以标记 + 可点 + 点开有解释，
     * 三者缺一不可。解释文案本身在 modelCenterPages.ts 里，
     * 由下面「未实现的页面」那一组断言。
     *
     * 设计稿这一项写的是 `disabled`（ui-mockup-redesign.html:2157）。
     * 这里刻意不照抄，理由如上；这条断言就是那个决定的记录。
     */
    const { onPageChange } = renderRail();
    const verify = screen.getByRole('button', { name: /^模型验真/ });
    expect((verify as HTMLButtonElement).disabled).toBe(false);
    expect(verify.textContent).toContain('未做');

    await userEvent.click(verify);
    expect(onPageChange).toHaveBeenCalledWith('verify');
  });

  it('备用策略已经落地，菜单上不再标未做', () => {
    /*
     * 文件头曾经把备用策略和验真并列成「还没做」，清单里却没有 pending。
     * 这一条锁住：未做标记只属于真正 pending 的页，现在就是验真。
     */
    expect(pageMetaOf('fallback').pending).toBeUndefined();
    expect(pageMetaOf('verify').pending).toBeDefined();
    renderRail();
    expect(screen.getByRole('button', { name: /^备用策略/ }).textContent).not.toContain('未做');
  });

  it('每一项带一个图标，不是八行纯文字', () => {
    /*
     * 八项都是名词短语，扫一眼分不出「模型管理」「模型路由」「模型验真」。
     * 设计稿每项都有前导图标（:2155-2162），这里逐项确认有 <use href>。
     */
    const { container } = renderRail();
    const items = container.querySelectorAll('.ov-nav-item');
    expect(items).toHaveLength(8);
    for (const item of items) {
      expect(item.querySelector('svg.icon-sm use')?.getAttribute('href')).toMatch(/^#i-/);
    }
  });
});

describe('类名按设计稿来', () => {
  /**
   * 这一组守的是两个已经犯过的错：
   *
   * 1. 选中态曾写成 `.is-active`。它只在本项目 overlay.css 里有一份形状不同的
   *    实现，而设计稿与另外五处 `.ov-nav-item` 用的都是 `.on`
   *    （mockup.css:399，紫底 + 左侧 2px 紫条）。于是这一栏的选中态和别处不一样。
   * 2. 曾写成 `className="mk ov-nav-item"`——`mk` 与设计稿类名在同一个元素上。
   *    mockup.css 用 CSS 嵌套，编译出来是 `.mk .ov-nav-item`（后代选择器），
   *    那样写整栏拿不到任何设计稿样式，而且没有任何测试会报错。
   */
  it('选中态是设计稿的 on，不是自造的 is-active', () => {
    const { container } = renderRail({ page: 'usage' });
    const on = container.querySelectorAll('.ov-nav-item.on');
    expect(on).toHaveLength(1);
    expect(on[0]?.textContent).toContain('调用统计');
    expect(container.querySelector('.is-active')).toBeNull();
  });

  it('mk 不与设计稿类名同元素，由外层 MkScope 提供祖先', () => {
    const { container } = renderRail();
    expect(container.querySelector('.ov-nav.mk')).toBeNull();
    expect(container.querySelector('.ov-nav-item.mk')).toBeNull();
    expect(container.querySelector('.mk')).toBeNull();
  });
});

describe('必需槽位没绑时在导航上就能看见', () => {
  it('有未绑定的必需槽位时，模型路由挂一个告警标记', () => {
    /*
     * 这一栏里唯一需要用户马上去做点什么的项就是模型路由。
     * 标出来省一次点击——否则用户得先点进去才知道有东西没配。
     */
    renderRail({ unboundRequiredCount: 2 });
    const route = screen.getByRole('button', { name: /^模型路由/ });
    const mark = route.querySelector('.warn-i');
    expect(mark).toBeTruthy();
    expect(mark?.getAttribute('title')).toContain('2 个必需槽位');
  });

  it('全部绑好了就不挂标记', () => {
    // 常驻一个告警标记等于没有告警：用户会学会无视它。
    renderRail({ unboundRequiredCount: 0 });
    expect(screen.getByRole('button', { name: /^模型路由/ }).querySelector('.warn-i'))
      .toBeNull();
  });
});

describe('未实现的页面必须给出理由', () => {
  it('模型验真的理由说清「为什么这个做法是错的」', () => {
    // 只写「暂未实现」等于没说。用户下次还会问同一个问题。
    const reason = pageMetaOf('verify').pending ?? '';
    expect(reason).toContain('能力');
    expect(reason).toContain('身份');
    expect(reason).toContain('分词器');
  });

  it('只有模型验真一项标为未做', () => {
    /*
     * 备用策略已经做了（候选登记 + 失败时弹确认）。模型验真仍未做，
     * 理由是最直观的那个做法本身是错的——见上一条用例。
     */
    const pending = MODEL_CENTER_PAGES.filter(item => item.pending !== undefined);
    expect(pending.map(item => item.id)).toEqual(['verify']);
  });
});

describe('左栏只放去处，不放选择器与数据', () => {
  /**
   * 曾经这一栏底下还挂着「供应商」列表与「用量」小结。
   *
   * - 供应商是**选择器**不是去处：同一列里两种点击语义，上面八项换页、
   *   下面几项换「当前 Provider」而页面不变。它归 API 管理页。
   * - 用量是数据，且「调用统计」整页就在讲它。导航里放一份缩水摘要，
   *   等于同一个数字有两个来源。
   *
   * 这条断言防的是它们被顺手加回来。
   */
  it('导航里只有八个按钮，没有别的可点项', () => {
    const { container } = renderRail();
    expect(container.querySelectorAll('button')).toHaveLength(8);
    expect(container.querySelector('progress')).toBeNull();
  });

  it('导航不显示任何金额或 token 数', () => {
    const { container } = renderRail();
    expect(container.textContent).not.toMatch(/\$|token|Token|[0-9]+\.[0-9]M/);
  });
});
