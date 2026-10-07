/**
 * 顶栏导航的信息架构测试。
 *
 * ## 为什么这些要用测试钉住
 *
 * 两张设计稿的顶栏导航项本来是**不一致**的（图 1 五项、图 2 六项，重叠只有
 * 两项）。定下来的那一版写在 `navDestinations.ts`，而「设定 ≠ 知识库」
 * 「Agent 中心 ≠ 右坞编辑部」「数据统计 ≠ 调用统计」这三条边界是决定，
 * 不是实现细节——它们一旦被悄悄合并，用户会以为导进去的参考小说自动成了
 * 自己的设定（原则 17），或者在一个每天盯着看进度的面板里改到影响所有后续
 * 章节的 Prompt。
 *
 * 所以这里断言的是**边界本身**：三对概念各自有独立的去处，且未实现的项
 * 点开必须说清为什么。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { NavRail } from '@/layouts/NavRail';
import { NAV_DESTINATIONS, navMetaOf, type NavDestination } from '@/layouts/navDestinations';
import { PENDING_VIEWS } from '@/layouts/OverlayRouter';
import { OVERLAY_TITLES, type OverlayView } from '@/types/ui';

describe('六个去处的清单', () => {
  it('六项，顺序固定', () => {
    expect(NAV_DESTINATIONS.map(item => item.id)).toEqual([
      'home', 'write', 'knowledge', 'agents', 'stats', 'models',
    ]);
  });

  it('每一项都有中文标签与一句说明', () => {
    for (const item of NAV_DESTINATIONS) {
      expect(item.label.length, item.id).toBeGreaterThan(0);
      expect(item.hint.length, `${item.id} 缺说明`).toBeGreaterThan(4);
    }
  });

  it('navMetaOf 对未知 id 抛错，不静默回落', () => {
    // 静默回落会让「清单与类型脱节」变成一个看不见的缺陷。
    expect(() => navMetaOf('nope' as NavDestination)).toThrow(/NAV_DESTINATIONS/);
  });
});

describe('三条信息架构边界', () => {
  it('知识库与设定是两个去处，不是一个', () => {
    /*
     * 设定是小说本体的结构化数据，改动要走 Canon 确认（原则 11、12、13）；
     * 知识库是外部资料，只是检索材料，不进小说记忆（原则 17）。
     * 合成一个入口，用户会以为导进去的参考小说成了自己的设定。
     *
     * 知识库现在有真实现了（features/knowledge/ 加迁移 016 的两张表），
     * 所以它指向自己的覆盖层 `knowledge`——而**不是** `bible`。
     * 这一条现在锁的是「两者各有独立的覆盖层」，比原先锁「知识库还没做」更强。
     */
    const knowledge = navMetaOf('knowledge');
    expect(knowledge.overlay).toBe('knowledge');
    // 「设定」有自己的覆盖层，且不在导航里——它的入口是左栏与命令面板。
    expect(OVERLAY_TITLES.bible).toBe('设定');
    expect(NAV_DESTINATIONS.some(item => item.overlay === 'bible')).toBe(false);
    // 两个覆盖层是不同的两个，不能指向同一个。
    expect(knowledge.overlay).not.toBe('bible');
  });

  it('Agent 中心说明核心职责与可调整配置', () => {
    /*
     * 阶段 8 之前这里断言的是 `pending` 文案里含「编辑部」——用来区分
     * 「管人」与「看他们干活」两件事。那条说明随 pending 字段一起去掉了
     * （页面已落地），边界改由页面自己承载：`AgentCenter` 顶部的范围说明
     * 写了「这一页只读」，「当前工作流」折叠区写了运行时实况在控制台看。
     *
     * 这里改成钉住 hint 里的「只读」：用户点进去之前就该知道这一页不能改，
     * 否则他会带着「去改权限」的预期进来。
     */
    expect(navMetaOf('agents').hint).toContain('五类核心职责');
    expect(navMetaOf('agents').hint).toContain('高级角色配置');
    expect(navMetaOf('agents').pending).toBeUndefined();
  });

  it('数据统计与调用统计是两个东西', () => {
    /*
     * 前者是「我写了多少」，后者是「我花了多少钱」（在模型中心里）。
     *
     * 这条原先钉在 `pending` 文案里的「调用统计」四个字上。阶段 9 把这一页
     * 做出来了，`pending` 随之去掉，所以边界改由两处承载：
     *
     * - 这里钉 hint 只谈作者视角的数据，不含 token 与费用的字样；
     * - 「不放 token 与费用、但说清它在哪」由 `StatsPanel.test.tsx` 钉住
     *   （那句话来自后端下发的 unavailable 清单）。
     *
     * 拆成两处而不是继续钉一个字符串：边界本身是「两屏各管什么」，
     * 而不是「某段文案里出现过某个词」。
     */
    const stats = navMetaOf('stats');
    expect(stats.pending).toBeUndefined();
    expect(stats.overlay).toBe('stats');
    expect(stats.hint).toContain('字数');
    for (const infra of ['token', '费用', '调用']) {
      expect(stats.hint, `hint 不该谈 ${infra}`).not.toContain(infra);
    }
  });

  it('创作不是可跳转的目标页，它是工作台本身', () => {
    /*
     * 手稿常驻中栏、永不被替换（shell.css 原则 1）。所以「创作」没有 overlay：
     * 点它是关掉覆盖层回到手稿。给它一个 overlay 会造出一个「创作页」，
     * 而那个页面和它要替换掉的中栏是同一块地方。
     */
    const write = navMetaOf('write');
    expect(write.overlay).toBeUndefined();
    expect(write.place).toBe('workspace');
    expect(write.pending).toBeUndefined();
  });
});

describe('未实现的项', () => {
  const pending = NAV_DESTINATIONS.filter(item => item.pending !== undefined);

  it('一项都不剩', () => {
    /*
     * 知识库、Agent 中心、数据统计原先都在这一类里，做完之后必须从这里
     * 消失——否则一个能用的页面会被占位说明盖住。
     *
     * Agent 中心在阶段 8 落地（只读形态）。「只读」不算「没做」：它就是
     * 这一页的最终形态，权限编辑不在它范围内。
     * 数据统计在阶段 9 落地，于是这份清单空了。
     *
     * 断言留着而不是删掉：它现在的作用是「新增导航项时别偷偷留个占位」——
     * 真要加一项未实现的去处，这条会红，迫使人同时改 PENDING_VIEWS
     * 并写清为什么还没有。
     */
    expect(pending.map(item => item.id)).toEqual([]);
  });

  it('与 OverlayRouter 的 PENDING_VIEWS 完全一致', () => {
    /*
     * 「哪些还没做」写在两处：这里的 `pending` 字段，与 OverlayRouter 的
     * `PENDING_VIEWS`。两处分叉各有一种后果，且都不报错：
     *
     * - 做好了但忘了从 PENDING_VIEWS 删 → 能用的页面被占位说明整块盖住；
     * - 忘了加 pending → 点进去是一片空白覆盖层。
     *
     * 直接比对两个导出的数组，不从源码里抠字符串——抠字符串的提取器自己
     * 会有 bug（归档那条守卫踩过：它把「注释行 + 紧跟的表名」整块丢掉，
     * 然后把矛头指向错误的一侧）。
     */
    expect([...PENDING_VIEWS].sort()).toEqual(pending.map(item => item.id).sort());
  });

  it('每一项都说清了「为什么还没有」，不只是标记未做', () => {
    for (const item of pending) {
      // 一个没有解释的灰色菜单项，用户会当成功能坏了。
      expect(item.pending!.length, `${item.id} 的说明太短`).toBeGreaterThan(60);
      expect(item.pending, `${item.id} 应说明现状`).toMatch(/还没做|做不全/);
    }
  });

  it('三项都是真的 OverlayView，点开有承载', () => {
    // 少了这一条，pending 项点下去会打开一个 OverlayHost 找不到标题的空壳。
    for (const item of pending) {
      expect(OVERLAY_TITLES[item.id as OverlayView], item.id).toBeTruthy();
    }
  });
});

describe('NavRail 渲染', () => {
  function renderRail(current: NavDestination = 'write') {
    const onNavigate = vi.fn();
    render(<NavRail current={current} onNavigate={onNavigate} />);
    return { onNavigate };
  }

  it('六个按钮都可点，含未实现的三项', async () => {
    const user = userEvent.setup();
    const { onNavigate } = renderRail();

    for (const item of NAV_DESTINATIONS) {
      const button = screen.getByRole('button', { name: new RegExp(item.label) });
      // 未实现的项**不禁用**：它点开是有内容的（一段说明）。
      expect((button as HTMLButtonElement).disabled, item.id).toBe(false);
    }

    await user.click(screen.getByRole('button', { name: /知识库/ }));
    expect(onNavigate).toHaveBeenCalledWith('knowledge');
  });

  it('当前项标 aria-current，其余不标', () => {
    renderRail('models');
    expect(screen.getByRole('button', { name: /模型配置/ }).getAttribute('aria-current'))
      .toBe('page');
    expect(screen.getByRole('button', { name: /首页/ }).getAttribute('aria-current'))
      .toBeNull();
  });

  it('未实现的项带「未做」标记，已实现的不带', () => {
    renderRail();
    /*
     * 数量跟着 pending 清单走，不写死：做完一项就该少一个标记。
     *
     * 用 queryAllByText 而不是 getAllByText——清单已经空了，而 getAllBy*
     * 在零命中时抛错。抛错会让「全都做完了」这个正常状态变成测试失败。
     */
    const pendingCount = NAV_DESTINATIONS.filter(item => item.pending !== undefined).length;
    expect(screen.queryAllByText('未做')).toHaveLength(pendingCount);
    // 已实现的项不该有标记，否则这个标记没有信息量。
    for (const label of ['首页', '创作', '知识库', '数据统计', '模型配置']) {
      const button = screen.getByRole('button', { name: new RegExp(label) });
      expect(button.textContent, label).not.toContain('未做');
    }
  });
});
