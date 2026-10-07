/**
 * 纸顶 AI 工具栏测试。
 *
 * ## 要守的一件事：受阻 ≠ 禁用
 *
 * - **禁用**：当前状态不满足（没选区、没进编辑态、已有任务在跑）。用户自己能
 *   解决，所以 `disabled` 为真、`title` 说清缺什么。
 * - **受阻**：功能还没通（续写、总结缺工作流图里的「按光标 / 按选区」分支）。
 *   用户解决不了，所以按钮**仍然可点**，点开是一段说明。
 *
 * 混成一种的后果很具体：把受阻也做成 `disabled`，用户点不动又看不到原因，
 * 于是那两个按钮就是「置灰不说原因」——正是规格 18.5 与 23.1 要挡住的东西。
 * 反过来把禁用也做成可点，点下去会往后端发一个必然失败的请求。
 *
 * ## 为什么按 `.ed-toolbar` 限定查询
 *
 * 「改写」「润色」在纸上同时出现在工具栏与选区浮动栏（用户的设计稿里两处都有
 * ——工具栏可发现、浮动栏够快）。本文件只渲染工具栏，但把限定写出来是为了
 * 让下一个人知道这个同名不是重复。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { AiToolbar } from '@/features/manuscript/AiToolbar';

function setup(overrides: Partial<Parameters<typeof AiToolbar>[0]> = {}) {
  const onRunJob = vi.fn();
  const onInsert = vi.fn();
  const onOpenPanel = vi.fn();
  const view = render(<AiToolbar
    hasChapter
    hasSelection
    readOnly={false}
    running={false}
    notReady={null}
    onRunJob={onRunJob}
    onInsert={onInsert}
    onOpenPanel={onOpenPanel}
    {...overrides}
  />);
  return { ...view, onRunJob, onInsert, onOpenPanel };
}

const button = (name: string) => screen.getByRole('button', { name: new RegExp(name) });

describe('续写与总结现在通了', () => {
  it('按命令禁用缺模型或云端操作，保留本机总结和本地工具', () => {
    setup({ commandNotReady: command => command.id === 'continue' ? '续写需要云端告知' : command.operation ? '选区修订未配置模型' : null });
    expect((button('续写') as HTMLButtonElement).disabled).toBe(true);
    expect((button('改写') as HTMLButtonElement).disabled).toBe(true);
    expect((button('总结') as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByText('续写需要云端告知')).toBeTruthy();
  });
  it('两者都不再标「未通」，也不再有受阻说明', () => {
    /*
     * 曾经卡在两道关上：`jobs.job_type` 的 CHECK 约束（迁移 017 重建整表解决），
     * 与图里没有选区分支（现在有了）。这条锁住「卡点解决了但界面还说没通」。
     */
    const { container } = setup();
    for (const label of ['续写', '总结']) {
      expect(button(label).textContent).not.toContain('未通');
      expect(button(label).className).not.toContain('is-blocked');
    }
    expect(container.querySelector('.ai-tool-tag')).toBeNull();
    expect(container.querySelector('.ai-tool-why')).toBeNull();
  });

  it('点续写真的发任务', async () => {
    const { onRunJob } = setup();
    await userEvent.click(button('续写'));
    expect(onRunJob.mock.calls[0]?.[0]).toMatchObject({ id: 'continue', target: 'cursor' });
  });

  it('点总结真的发任务', async () => {
    const { onRunJob } = setup();
    await userEvent.click(button('总结'));
    expect(onRunJob.mock.calls[0]?.[0]).toMatchObject({ id: 'summarize', target: 'chapter' });
  });

  it('没有选区时两者仍可用——它们的对象不是选区', async () => {
    /*
     * 续写的对象是光标，总结的对象是整章。按 selection 类拦住它们，
     * 会让续写在最常见的用法（光标停在某处接着写）下点不动。
     */
    const { onRunJob } = setup({ hasSelection: false });
    for (const label of ['续写', '总结']) {
      expect(button(label).hasAttribute('disabled'), `${label} 不该被禁用`).toBe(false);
    }
    await userEvent.click(button('续写'));
    expect(onRunJob).toHaveBeenCalledTimes(1);
  });

  it('未就绪与已有任务在跑时它们照样被拦', () => {
    // 两者都要调模型，那两条门禁对它们同样成立。
    const notReady = setup({ notReady: '需要先绑定槽位：creative_longform。' });
    expect(button('续写').hasAttribute('disabled')).toBe(true);
    expect(button('续写').getAttribute('title')).toContain('creative_longform');
    notReady.unmount();

    setup({ running: true });
    expect(button('总结').hasAttribute('disabled')).toBe(true);
    expect(button('总结').getAttribute('title')).toContain('已经有一个 AI 任务在跑');
  });
});

describe('禁用的命令是真的 disabled，且说清缺什么', () => {
  it('没有选区时收起三个选区命令，避免占用写作工具栏', () => {
    const { onRunJob } = setup({ hasSelection: false });
    for (const label of ['改写', '扩写', '润色']) {
      expect(screen.queryByRole('button', { name: label })).toBeNull();
    }
    expect(onRunJob).not.toHaveBeenCalled();
  });

  it('未绑定槽位时禁用，并把槽位名透出来，不回退到任何内置模型', () => {
    // 规格 18.5、3.2：置灰并提示需要先配置，不静默失败。
    setup({ notReady: '需要先在「模型配置」里绑定这些能力槽位：creative_longform。' });
    const element = button('改写');
    expect(element.hasAttribute('disabled')).toBe(true);
    expect(element.getAttribute('title')).toContain('creative_longform');
  });

  it('已有任务在跑时禁用，原因说明怎么解开', () => {
    // 并发两个改写会让两份补丁指向同一段文字，见 useAiCommand 的说明。
    setup({ running: true });
    const element = button('改写');
    expect(element.hasAttribute('disabled')).toBe(true);
    expect(element.getAttribute('title')).toContain('已经有一个 AI 任务在跑');
  });

  it('只读态禁用，且原因告诉用户怎么进编辑态', () => {
    setup({ readOnly: true });
    expect(button('改写').getAttribute('disabled')).not.toBeNull();
    expect(button('改写').getAttribute('title')).toContain('双击左栏章节');
  });

  it('没选区时只收起选区类命令，光标类与整章类不受影响', () => {
    /*
     * 这一条守的是「禁用范围不能扩大到不该管的命令」。改版初期三个选区命令与
     * 续写、总结混在一起判，于是没选区时整栏都点不动——而续写最常用的场景
     * 恰恰是没有选区。
     */
    setup({ hasSelection: false });
    for (const label of ['改写', '扩写', '润色']) {
      expect(screen.queryByRole('button', { name: label })).toBeNull();
    }
    for (const label of ['续写', '总结', '插入设定', 'AI 检查']) {
      expect(button(label).hasAttribute('disabled'), `${label} 不该被禁用`).toBe(false);
    }
  });
});

describe('三类命令分组，且各走各的回调', () => {
  it('调模型的与不调模型的之间有分隔，且整条工具栏可被读屏软件识别', () => {
    /*
     * 分组不是装饰：`insert` 类是本地即时插入，混在 job 类里用户会以为点
     * 「插入设定」也要等二十秒。
     *
     * 设计稿用 `.toolbar-sep` 竖线表达这个分界，而不是三个文字标签
     * （按光标 / 按选区 / 不调模型）——那三个标签占的横向空间比按钮还多，
     * 而它们的信息已经由「按钮能不能点」传达了：没选区时选区类自然是灰的。
     * 所以这里断言的是分界**存在**，不再锁定它用什么形式表达。
     */
    const { container } = setup();
    expect(container.querySelectorAll('.toolbar-sep').length).toBeGreaterThan(0);
    // 整条工具栏仍要有可访问名，否则读屏软件读不出这是什么。
    expect(screen.getByRole('toolbar', { name: 'AI 工具栏' })).toBeTruthy();
  });

  it('改写走 onRunJob，插入设定走 onInsert，AI 检查走 onOpenPanel', async () => {
    const { onRunJob, onInsert, onOpenPanel } = setup();

    await userEvent.click(button('改写'));
    expect(onRunJob.mock.calls[0]?.[0]).toMatchObject({ id: 'rewrite', operation: 'rewrite' });

    await userEvent.click(button('插入设定'));
    expect(onInsert.mock.calls[0]?.[0]).toMatchObject({ id: 'insert-asset' });

    await userEvent.click(button('AI 检查'));
    expect(onOpenPanel).toHaveBeenCalledTimes(1);
    // 三条回调互不串线：插入类不该触发任务。
    expect(onRunJob).toHaveBeenCalledTimes(1);
  });

  it('插入设定在已有任务在跑时仍可用', async () => {
    // 本地插入与模型任务无关，跟着一起禁用会让两件无关的事绑在一起。
    const { onInsert } = setup({ running: true });
    await userEvent.click(button('插入设定'));
    expect(onInsert).toHaveBeenCalledTimes(1);
  });
});
