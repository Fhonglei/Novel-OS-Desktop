/**
 * readiness 五态判定，以及它的两套样式类。
 *
 * ## 为什么值得单独测
 *
 * 这份判定是为了修一个实测过的缺陷才拎出来的（见 readinessState.ts 的文件头）：
 * 顶栏曾显示「模型未就绪 · 未绑定 0 个必需槽位」——`?? 0` 把「请求失败」
 * 当成了「0 个未绑定」，文案自相矛盾，还把后端不可达误报成模型配置问题。
 *
 * 所以「取不到状态」与「取到了且未绑定数为 0」必须始终是两件事。
 * 这里把五态各钉一条，防止哪天有人把判定顺序调一下就重新合流。
 */

import { describe, expect, it } from 'vitest';

import { resolveReadiness } from '@/features/settings/readinessState';
import type { ReadinessReport } from '@/types/models';

function report(overrides: Partial<ReadinessReport> = {}): ReadinessReport {
  return {
    ready: true,
    unbound_required_slots: [],
    blocked_features: [],
    ...overrides,
  } as ReadinessReport;
}

describe('resolveReadiness 五态', () => {
  it('加载中优先于一切', () => {
    // 就算同时有 error 和 readiness，加载中也要先说加载中——判定顺序即优先级。
    const state = resolveReadiness(report(), true, '某个错误');
    expect(state.phase).toBe('loading');
  });

  it('请求失败与「状态未知」是两件事', () => {
    const failed = resolveReadiness(null, false, '连接被拒绝');
    const unknown = resolveReadiness(null, false, null);
    expect(failed.phase).toBe('failed');
    expect(unknown.phase).toBe('unknown');
    // 两者文案不能一样：一个是后端不可达，一个是还没拿到数据。
    expect(failed.label).not.toBe(unknown.label);
  });

  it('请求失败时不谎报「未绑定 0 个」', () => {
    const state = resolveReadiness(null, false, '连接被拒绝');
    /*
      这一条就是当初那个缺陷本身：readiness 为 null 被 `?? 0` 读成 0 个未绑定，
      于是顶栏显示「模型未就绪 · 未绑定 0 个必需槽位」。
    */
    expect(state.label).not.toContain('0 个');
    expect(state.label).not.toContain('未绑定');
  });

  it('就绪与未绑定各自的文案带数量', () => {
    expect(resolveReadiness(report({ ready: true }), false, null).phase).toBe('ready');
    const unbound = resolveReadiness(
      report({ ready: false, unbound_required_slots: ['extraction_structured', 'continuity_check'] }),
      false, null,
    );
    expect(unbound.phase).toBe('unbound');
    expect(unbound.label).toContain('2 个必需槽位');
  });
});

describe('两套样式类并存', () => {
  /*
    `chipClass` 给顶栏那颗 `.status-chip`，`stClass` 给模型中心的 `.st-txt`。
    两个都要有值：漏掉任一个，对应那一屏的状态灯会没有颜色——
    而没有颜色的状态灯看起来只是「浅一点」，不像坏了。
  */
  it('五态都同时给出两个类名', () => {
    const states = [
      resolveReadiness(report(), true, null),
      resolveReadiness(null, false, '错误'),
      resolveReadiness(null, false, null),
      resolveReadiness(report({ ready: true }), false, null),
      resolveReadiness(
        report({ ready: false, unbound_required_slots: ['continuity_check'] }), false, null),
    ];
    for (const state of states) {
      expect(state.chipClass).not.toBe('');
      expect(state.stClass).not.toBe('');
    }
  });

  it('未绑定必需槽位在模型中心是红的，不是琥珀', () => {
    const state = resolveReadiness(
      report({ ready: false, unbound_required_slots: ['extraction_structured'] }),
      false, null,
    );
    /*
      未绑定必需槽位是**阻断**：相关功能就地停用，不回退任何内置模型（规格 3.2）。
      `chipClass` 那一列历史上给的是 connecting（琥珀，读作「等一下就好」），
      模型中心这一侧必须是 err。这两个值故意不同，不要「统一」掉。
    */
    expect(state.stClass).toBe('err');
    expect(state.chipClass).toBe('status-connecting');
  });

  it('「状态未知」在模型中心是灰的，不与请求失败同色', () => {
    const unknown = resolveReadiness(null, false, null);
    const failed = resolveReadiness(null, false, '连接被拒绝');
    /*
      两者的 `chipClass` 历史上都是 status-error。模型中心这一侧分开：
      未知是「还没拿到数据」（灰），失败是「后端不可达」（红）。
      把未知染成红色会把用户送去查模型配置，而那里没有问题。
    */
    expect(unknown.stClass).toBe('none');
    expect(failed.stClass).toBe('err');
  });
});
