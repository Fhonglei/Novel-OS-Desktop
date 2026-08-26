/**
 * 文风档案的两道门禁（阶段 7 改版后）。
 *
 * ## 两道闸门要分开报原因
 *
 * 缺云端传输授权、缺 `setting_structuring` 绑定，是两件不同的事，
 * 各自要说出自己的原因与去哪配（规格 18.5）。合成一个布尔量的话，
 * 用户看到按钮灰着但不知道该去哪一处。
 *
 * ## 置灰的按钮绝不能真的发请求
 *
 * 这一组每条都在点一下之后断言 `distillStyleProfile` 没被调用——
 * 「按钮看起来灰的但点了照样发」是最难发现的一种门禁失效。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { Phase8Workspace } from '@/features/phase8/Phase8Workspace';
import { distillStyleProfile } from '@/services/phase8Client';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessReport } from '@/types/models';

vi.mock('@/services/phase8Client', () => ({
  confirmRevisionPatch: vi.fn(), distillStyleProfile: vi.fn(), fetchCraftReference: vi.fn(),
  fetchRevisionPatches: vi.fn(), fetchStyleProfile: vi.fn(), rejectRevisionPatch: vi.fn(),
  saveCraftReference: vi.fn(),
}));

const operation = {
  busy: false,
  run: vi.fn(async (
    _label: string, action: (signal: AbortSignal) => Promise<void>,
  ) => action(new AbortController().signal)),
  reportError: vi.fn(),
  reportNotice: vi.fn(),
  operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false },
  entries: [],
  cancel: vi.fn(),
  beginBusy: vi.fn(),
  endBusy: vi.fn(),
  clearConsole: vi.fn(),
} as unknown as OperationController;

const bound: ReadinessReport = {
  ready: true, unbound_required_slots: [], unbound_optional_slots: [],
  blocked_features: [], degraded_features: [], provider_issues: [],
};
const unbound: ReadinessReport = {
  ...bound, ready: false, unbound_required_slots: ['setting_structuring'],
};

function renderWorkspace(readiness: ReadinessReport, consented: boolean) {
  return render(<Phase8Workspace
    view="style"
    projectId="project-1"
    chapterId="chapter-1"
    operation={operation}
    readiness={readiness}
    consentedToCloudTransmission={consented}
    onOpenSettings={vi.fn()}
  />);
}

function fillSample() {
  fireEvent.change(screen.getByLabelText('本人样章'), { target: { value: '样章内容' } });
}

const DISTILL = '蒸馏新版本';

describe('文风档案的门禁', () => {
  it('未绑定 setting_structuring 时置灰，说明是哪个槽位并给去处', () => {
    renderWorkspace(unbound, true);
    fillSample();

    const button = screen.getByRole('button', { name: DISTILL });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(button);
    expect(distillStyleProfile).not.toHaveBeenCalled();

    expect(screen.getByText(/「结构化提取」槽位还没绑定模型/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '打开模型设置' })).toBeTruthy();
  });

  it('已绑定但未同意云端传输时置灰，原因是授权不是绑定', () => {
    renderWorkspace(bound, false);
    fillSample();

    const button = screen.getByRole('button', { name: DISTILL });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(button);
    expect(distillStyleProfile).not.toHaveBeenCalled();

    expect(screen.getByText(/需要先在设置里同意云端传输告知/)).toBeTruthy();
    // 两道闸门不能互相冒充：这一条不该报成缺绑定。
    expect(screen.queryByText(/槽位还没绑定模型/)).toBeNull();
  });

  it('已绑定、已同意且样章非空时启用', () => {
    renderWorkspace(bound, true);
    fillSample();
    expect((screen.getByRole('button', { name: DISTILL }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('样章为空时也不能蒸馏——没有样本蒸不出基线', () => {
    renderWorkspace(bound, true);
    expect((screen.getByRole('button', { name: DISTILL }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('撤回同意后重新置灰，且不会发请求', () => {
    const { rerender } = renderWorkspace(bound, true);
    fillSample();
    rerender(<Phase8Workspace
      view="style"
      projectId="project-1"
      chapterId="chapter-1"
      operation={operation}
      readiness={bound}
      consentedToCloudTransmission={false}
      onOpenSettings={vi.fn()}
    />);

    const button = screen.getByRole('button', { name: DISTILL });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(button);
    expect(distillStyleProfile).not.toHaveBeenCalled();
  });
});

describe('样本来源规矩（阶段 7）', () => {
  it('常驻说明「AI 生成的章节默认不进样本」与它的后果', () => {
    renderWorkspace(bound, true);
    expect(screen.getByText(/样本只收你自己写的正文/)).toBeTruthy();
    // 后果要写出来：不写的话下一个人会「顺手」加一个用已生成章节蒸馏的按钮。
    expect(screen.getByText(/越写越像 AI/)).toBeTruthy();
  });

  it('界面上没有「用已生成章节蒸馏」这类入口', () => {
    renderWorkspace(bound, true);
    for (const name of [/用已生成章节/, /从正文蒸馏/, /用本章蒸馏/]) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });
});
