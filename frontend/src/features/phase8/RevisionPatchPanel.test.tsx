/**
 * 修订记录测试（交接文档阶段 4a）。
 *
 * ## 这里守的三件事
 *
 * 1. **修订必定挂在 Finding 上**。`target_finding_id` 是必填字段，
 *    助手里的 AI 回复不算修订、不产生版本（最高原则 17）。所以每条修订
 *    都要显示它对应的 finding_id——看不到就等于把 AI 回复当版本了。
 * 2. **应用到草稿 ≠ 写入 Canon**。补丁只改 `draft_content`
 *    （`revision_patch_service.py:3`）。用户若以为设定也跟着变了，
 *    会在后面几十章里按错误的设定继续写。
 * 3. **diff 三重编码**：颜色 + `−/+` 符号 + 「删除 / 新增」文字标签。
 *    只靠颜色在灰度打印与色觉障碍下完全读不出。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { RevisionPatchPanel } from '@/features/phase8/RevisionPatchPanel';
import type { RevisionPatch } from '@/types/phase8';

function patchStub(overrides: Partial<RevisionPatch> & { patch_id: string }): RevisionPatch {
  return {
    target_finding_id: 'fnd_3c91',
    original_text: '她的出现，绝非偶然。',
    replacement_text: '她的出现绝非偶然——那枚玉佩自他离开青云城起，就一直在等这一刻。',
    start_offset: 1842,
    end_offset: 1851,
    reason: '这一句信息量偏低，与上一段末句重复了「偶然」的语义。',
    status: 'pending',
    base_draft_hash: 'a'.repeat(64),
    created_at: '2026-08-24T14:12:38Z',
    reject_reason: null,
    unresolved_finding_ids: [],
    summary: '文风 · 第 9 段冗余',
    ...overrides,
  };
}

function renderPanel(props: Partial<Parameters<typeof RevisionPatchPanel>[0]> = {}) {
  return render(<RevisionPatchPanel
    patches={props.patches ?? [patchStub({ patch_id: 'p1' })]}
    loaded={props.loaded ?? true}
    loading={props.loading ?? false}
    error={props.error ?? null}
    onLoad={props.onLoad ?? vi.fn()}
    onConfirm={props.onConfirm ?? vi.fn()}
    onReject={props.onReject ?? vi.fn()}
    disabled={props.disabled ?? false}
  />);
}

describe('四种状态各自可辨', () => {
  it('还没读与读过但没有补丁是两件事', () => {
    const { unmount } = renderPanel({ loaded: false, patches: [] });
    expect(screen.getByText('还没有读取修订记录')).toBeTruthy();
    unmount();

    renderPanel({ loaded: true, patches: [] });
    expect(screen.getByText('这一章还没有修订')).toBeTruthy();
    // 「审校跑过但没检出问题」与「审校没跑过」也不能混。
    expect(screen.getByText(/这与「审校没跑过」是两件事/)).toBeTruthy();
  });

  it('读取失败时说清已应用的修订没有丢', () => {
    renderPanel({ error: 'HTTP 500', patches: [] });
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(alert.textContent).toContain('已应用的修订没有丢');
  });

  it('加载态说明在等什么', () => {
    renderPanel({ loading: true, loaded: false, patches: [] });
    expect(screen.getByRole('status').textContent).toContain('正在读取本章的修订记录');
  });
});

describe('修订必定挂在 Finding 上（最高原则 17）', () => {
  it('每条修订都显示它对应的 finding_id', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', target_finding_id: 'fnd_abc' })] });
    // 左栏清单里一处，详情里一处——两处都要有，因为它是这条修订存在的理由。
    expect(screen.getAllByText(/fnd_abc/).length).toBeGreaterThanOrEqual(2);
  });

  it('写明助手里的对话不产生修订也不产生版本', () => {
    renderPanel();
    expect(screen.getByText(/助手里的对话不产生修订，也不产生版本/)).toBeTruthy();
  });

  it('待你决定的排在最前——它们是待办，其余是记录', () => {
    renderPanel({
      patches: [
        patchStub({ patch_id: 'old', status: 'applied', created_at: '2026-08-24T14:00:00Z' }),
        patchStub({ patch_id: 'new', status: 'pending', created_at: '2026-08-24T13:00:00Z' }),
      ],
    });
    const items = screen.getAllByRole('button', { name: /AI 建议|已应用到草稿/ });
    expect(items[0]?.textContent).toContain('AI 建议 · 待你决定');
  });
});

describe('应用到草稿 ≠ 写入 Canon', () => {
  it('详情与右栏汇总都标明「无 Canon 变更」', () => {
    renderPanel();
    /*
     * 这句话在两处各出现一次：中栏当前修订的徽标，与右栏「Canon 状态」组。
     * 两处都该有——中栏回答「这一条改了设定吗」，右栏回答「这一屏会改设定吗」。
     * 右栏那一处刻意不给计数：补丁从不写 Canon，给个数字反而会让人以为
     * 修订会带出 Canon 提案。
     */
    expect(screen.getAllByText('无 Canon 变更').length).toBe(2);
    const side = screen.getByLabelText('修订汇总');
    expect(side.textContent).toContain('无 Canon 变更');
  });

  it('说明两件事的区别，并点明冲突项默认不勾选', () => {
    renderPanel();
    expect(screen.getByText(/两件事要分开看/)).toBeTruthy();
    expect(screen.getByText(/必须单独走 Canon 确认，且冲突项默认不勾选/)).toBeTruthy();
  });

  it('应用按钮旁写明「只改草稿，不写 Canon」', () => {
    renderPanel();
    expect(screen.getByText(/应用后只改草稿，不写 Canon/)).toBeTruthy();
  });

  it('已应用的那条说明设定没有跟着变', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', status: 'applied' })] });
    expect(screen.getByText(/设定没有跟着变/)).toBeTruthy();
  });
});

describe('diff 三重编码', () => {
  it('颜色之外还有符号与文字标签', () => {
    const { container } = renderPanel();

    // 文字标签
    expect(screen.getByText('删除')).toBeTruthy();
    expect(screen.getByText('新增')).toBeTruthy();
    // 符号
    // 设计稿的符号列是 `.dv-l .sign`（迁移前这里叫 `.dv-sign`）。
    const signs = [...container.querySelectorAll('.dv-l .sign')].map(node => node.textContent);
    expect(signs).toContain('−');
    expect(signs).toContain('+');
    // 语义标签：读屏软件靠它说出「删除」「插入」
    expect(container.querySelector('del')).not.toBeNull();
    expect(container.querySelector('ins')).not.toBeNull();
  });

  it('旧文与新文都完整显示，不截断', () => {
    renderPanel();
    expect(screen.getByText('她的出现，绝非偶然。')).toBeTruthy();
    expect(screen.getByText(/那枚玉佩自他离开青云城起/)).toBeTruthy();
  });

  it('显示偏移范围——用户要能定位到正文哪一处', () => {
    renderPanel();
    expect(screen.getByText(/偏移 1,842 – 1,851/)).toBeTruthy();
  });
});

describe('动作闸门', () => {
  it('只有待决定的补丁能应用或拒绝', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', status: 'applied' })] });
    expect((screen.getByRole('button', { name: '应用到草稿' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '拒绝' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('点应用与拒绝各自回调一次', async () => {
    const onConfirm = vi.fn();
    const onReject = vi.fn();
    const user = userEvent.setup();
    renderPanel({ onConfirm, onReject });

    await user.click(screen.getByRole('button', { name: '应用到草稿' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: '拒绝' }));
    expect(onReject).toHaveBeenCalledTimes(1);
  });

  it('拒绝过的补丁显示拒绝原因，不静默丢掉', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', status: 'rejected', reject_reason: '改后语气不对' })],
    });
    expect(screen.getByText(/改后语气不对/)).toBeTruthy();
    expect(screen.getByText(/这条已拒绝，草稿没有被改动/)).toBeTruthy();
  });

  it('左栏切换选中项，中栏跟着换', async () => {
    const user = userEvent.setup();
    renderPanel({
      patches: [
        patchStub({ patch_id: 'p1', target_finding_id: 'fnd_一', original_text: '甲甲甲' }),
        patchStub({ patch_id: 'p2', target_finding_id: 'fnd_二', original_text: '乙乙乙' }),
      ],
    });

    expect(screen.getByText('甲甲甲')).toBeTruthy();
    const items = screen.getAllByRole('button', { name: /AI 建议/ });
    await user.click(items[1]!);
    expect(screen.getByText('乙乙乙')).toBeTruthy();
  });

  it('应用后仍未解决的意见数要说出来', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', unresolved_finding_ids: ['a', 'b'] })],
    });
    expect(screen.getByText('2 条意见')).toBeTruthy();
  });
});
