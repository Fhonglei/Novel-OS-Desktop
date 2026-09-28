/**
 * 「受阻」这套机制的组件级测试。
 *
 * ## 为什么单独一个文件
 *
 * 续写与总结曾经是受阻状态，它们现在通了，于是命令表里**没有任何受阻的命令**。
 * 但机制还在（`AiCommand.blocked` 字段 + 工具栏的 `is-blocked` 分支），
 * 下一个「存在但还没通」的功能仍然要走它。
 *
 * 不测它的后果很具体：那段分支变成没人验证过的死代码，下次真要用时才发现
 * 「点开没有说明」或者「它被当成禁用了」。而受阻与禁用混成一种，就是
 * 「置灰不说原因」——规格 18.5、23.1 要挡住的正是这个。
 *
 * 所以这里 mock 掉命令表注入一个受阻命令。mock 是文件级提升的，
 * 所以与 `AiToolbar.test.tsx`（测真实命令表）分开放。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { AiCommand } from '@/features/manuscript/aiCommands';

const BLOCKED: AiCommand = {
  id: 'probe-blocked',
  label: '探针命令',
  kind: 'job',
  target: 'cursor',
  hint: '仅用于测试受阻机制',
  blocked: '这一项还没通，卡在一处约束上：这里说明具体卡点。',
};

const READY_COMMAND: AiCommand = {
  id: 'probe-ready',
  label: '可用命令',
  kind: 'job',
  target: 'selection',
  hint: '仅用于测试',
  operation: 'rewrite',
};

vi.mock('@/features/manuscript/aiCommands', async () => {
  // commandBlocker 是被测逻辑的一部分，保留真实实现，只替掉命令表。
  const real = await import('@/features/manuscript/aiCommands');
  return {
    ...real,
    CURSOR_COMMANDS: [BLOCKED],
    SELECTION_COMMANDS: [READY_COMMAND],
    LOCAL_COMMANDS: [],
  };
});

const { AiToolbar } = await import('@/features/manuscript/AiToolbar');

function setup(overrides: Partial<Parameters<typeof AiToolbar>[0]> = {}) {
  const onRunJob = vi.fn();
  const view = render(<AiToolbar
    hasChapter
    hasSelection
    readOnly={false}
    running={false}
    notReady={null}
    onRunJob={onRunJob}
    onInsert={vi.fn()}
    onOpenPanel={vi.fn()}
    {...overrides}
  />);
  return { ...view, onRunJob };
}

const probe = () => screen.getByRole('button', { name: /探针命令/ });

describe('受阻 ≠ 禁用', () => {
  it('受阻的命令标「未通」、可点、且不发任务', async () => {
    const { onRunJob } = setup();
    expect(probe().hasAttribute('disabled')).toBe(false);
    expect(probe().textContent).toContain('未通');
    expect(probe().className).toContain('is-blocked');

    await userEvent.click(probe());
    // 可点，但点下去不会往后端发一个必然被拒的请求。
    expect(onRunJob).not.toHaveBeenCalled();
  });

  it('点开就地展开说明，与被解释的按钮同屏', async () => {
    const { container } = setup();
    await userEvent.click(probe());

    const why = container.querySelector('.ai-tool-why');
    expect(why?.textContent).toContain('这里说明具体卡点');
    // 弹窗会把它解释的那个按钮挡在后面，而用户需要同时看到两者。
    expect(container.querySelector('.ed-toolbar')?.contains(why as Node)).toBe(true);
    expect(probe().getAttribute('aria-expanded')).toBe('true');
  });

  it('再点一次收起', async () => {
    const { container } = setup();
    await userEvent.click(probe());
    await userEvent.click(probe());
    expect(container.querySelector('.ai-tool-why')).toBeNull();
  });

  it('受阻不随状态改变——没选区、只读、未就绪时它仍是「点开有说明」', async () => {
    /*
     * 受阻是功能级的，与当前状态无关。若它被状态判断压过去，用户会看到
     * 「请先选中一段文字」，选了之后按钮还是不能用。
     */
    const { onRunJob, container } = setup({
      hasSelection: false, readOnly: true, notReady: '需要先绑定槽位。',
    });
    expect(probe().hasAttribute('disabled')).toBe(false);
    await userEvent.click(probe());
    expect(container.querySelector('.ai-tool-why')).not.toBeNull();
    expect(onRunJob).not.toHaveBeenCalled();
  });

  it('同屏上受阻与禁用是两种外观', async () => {
    /*
     * 两者都灰的话，用户会以为可用的那个也永久坏了。差别必须看得见：
     * 受阻带标记且可点，禁用无标记且点不动。
     */
    // 选区命令只在有选区时出现；只读状态使其禁用，功能受阻命令仍可展开说明。
    const { container, onRunJob } = setup({ hasSelection: true, readOnly: true });
    const disabled = screen.getByRole('button', { name: /可用命令/ });

    expect(probe().hasAttribute('disabled')).toBe(false);
    expect(disabled.hasAttribute('disabled')).toBe(true);
    expect(disabled.title).toContain('预览或只读状态');
    expect(disabled.className).not.toContain('is-blocked');
    // 只有受阻那一个带「未通」标记。
    expect(container.querySelectorAll('.ai-tool-tag')).toHaveLength(1);
    await userEvent.click(disabled);
    expect(onRunJob).not.toHaveBeenCalled();
    expect(container.querySelector('.ai-tool-why')).toBeNull();
    await userEvent.click(probe());
    expect(container.querySelector('.ai-tool-why')?.textContent).toContain('这里说明具体卡点');
    expect(onRunJob).not.toHaveBeenCalled();
  });
});
