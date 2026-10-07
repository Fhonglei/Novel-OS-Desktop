/**
 * 冷启动向导测试（规格 29.1，设计稿 `#scrColdstart`）。
 *
 * ## 这里守的四件事
 *
 * 1. **没填的参数不能传给后端**。后端靠「字段缺席」用数据库默认值，
 *    传 null 或 0 会覆盖掉默认值（`chapter_target_words` 下限是 200，
 *    传 0 直接 422）。这条错了的表现是「新项目的默认参数全变空」，
 *    而界面上什么都看不出来。
 * 2. **项目在第 2 步就落库，后两步失败不影响它**。生成卷纲要模型，
 *    没配模型的人也该能把项目建起来。
 * 3. **失败留在原地**。建不出来就不能跳到第 3 步——那一步要 project_id。
 * 4. **不放填了不存的输入框**。设计稿第 1 步有「一句话简介」，后端没有
 *    这个字段。有那个框，用户会以为 Agent 读得到那句话。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ColdstartWizard } from '@/features/coldstart/ColdstartWizard';
import { createProject, proposeFirstVolumeOutline } from '@/services/novelClient';

vi.mock('@/services/novelClient', () => ({
  createProject: vi.fn(),
  proposeFirstVolumeOutline: vi.fn(),
}));

const mockedCreate = vi.mocked(createProject);
const mockedOutline = vi.mocked(proposeFirstVolumeOutline);

beforeEach(() => {
  mockedCreate.mockReset();
  mockedOutline.mockReset();
  mockedCreate.mockResolvedValue({
    project_id: 'p-new', title: '九天剑主', volume_count: 0, chapter_count: 0,
  });
  mockedOutline.mockResolvedValue({ message: '卷纲提案已生成。' });
});

function renderWizard(overrides: {
  onClose?: () => void;
  onCreated?: (project: { project_id: string; title: string }) => void;
  onProjectsChanged?: () => void;
  onOpenModels?: () => void;
  onOpenManuscriptImport?: () => void;
} = {}) {
  return render(<ColdstartWizard
    onClose={overrides.onClose ?? (() => { /* noop */ })}
    onCreated={overrides.onCreated ?? (() => { /* noop */ })}
    {...(overrides.onProjectsChanged === undefined ? {} : { onProjectsChanged: overrides.onProjectsChanged })}
    onOpenModels={overrides.onOpenModels ?? (() => { /* noop */ })}
    {...(overrides.onOpenManuscriptImport === undefined
      ? {} : { onOpenManuscriptImport: overrides.onOpenManuscriptImport })}
  />);
}

/** 走到第 2 步（填了项目名）。 */
async function toParams(title = '九天剑主') {
  await userEvent.type(screen.getByLabelText('项目名'), title);
  await userEvent.click(screen.getByRole('button', { name: '下一步：创作参数' }));
}

/**
 * 右栏当前那一段的标题。
 *
 * 不能用 `getByText('生成卷纲')`：左边步骤栏里也有这四个词，一直都在。
 * 按 `.sec-h` 取的是右栏当前显示的那一段——「现在在第几步」问的是这个。
 */
function currentSection(container: HTMLElement): string {
  return container.querySelector('.wiz-main .sec-h')?.textContent ?? '';
}

describe('第 1 步：基本信息', () => {
  it('没填项目名时不能进下一步', () => {
    renderWizard();
    expect(screen.getByRole('button', { name: '下一步：创作参数' })).toHaveProperty(
      'disabled', true,
    );
  });

  it('填了名字就能进下一步', async () => {
    renderWizard();
    await userEvent.type(screen.getByLabelText('项目名'), '九天剑主');
    expect(screen.getByRole('button', { name: '下一步：创作参数' })).toHaveProperty(
      'disabled', false,
    );
  });

  it('不放「一句话简介」输入框——后端没有这个字段', () => {
    /*
     * 设计稿第 1 步有这一项。填了会被后端直接丢掉，而用户会以为
     * Agent 读得到它——这比没有这个框糟得多。
     */
    renderWizard();
    expect(screen.queryByLabelText(/简介/)).toBeNull();
  });

  it('总字数按字数说，不按章数', () => {
    // 后端存的是 target_total_words，完成率也按字数算。
    renderWizard();
    expect(screen.getByLabelText('预计总字数')).toBeTruthy();
    expect(screen.queryByLabelText(/总章数/)).toBeNull();
  });
});

describe('只提交用户真的填了的参数', () => {
  it('全部留空时只传 title、题材、视角与钩子', async () => {
    /*
     * 题材、视角、钩子有默认选中值（下拉与复选框总有一个状态），传过去
     * 与数据库默认值一致；其余四个数字项留空就**整个不出现在请求里**。
     */
    renderWizard();
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalled());
    const [title, params] = mockedCreate.mock.calls[0]!;
    expect(title).toBe('九天剑主');
    expect(Object.keys(params!).sort())
      .toEqual(['genre', 'hook_required', 'pov_mode'].sort());
  });

  it('填了的数字项按数字传，不传字符串', async () => {
    renderWizard();
    await toParams();
    await userEvent.type(screen.getByLabelText('单章目标字数'), '3200');
    await userEvent.type(screen.getByLabelText('修订轮数上限'), '2');
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalled());
    const params = mockedCreate.mock.calls[0]![1]!;
    expect(params.chapter_target_words).toBe(3200);
    expect(params.revision_max_rounds).toBe(2);
    // 没填的那两个仍然缺席，不是 0。
    expect('candidate_count' in params).toBe(false);
    expect('target_total_words' in params).toBe(false);
  });

  it('题材传后端的取值，不是中文标签', async () => {
    // 传「玄幻」会被 422：genre 是枚举值，中文只是显示用的标签。
    renderWizard();
    await userEvent.type(screen.getByLabelText('项目名'), '测试');
    await userEvent.selectOptions(screen.getByLabelText('题材'), 'fantasy');
    await userEvent.click(screen.getByRole('button', { name: '下一步：创作参数' }));
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalled());
    expect(mockedCreate.mock.calls[0]![1]!.genre).toBe('fantasy');
  });
});

describe('项目在第 2 步就落库', () => {
  it('建成后通知外面选中它，并进第 3 步', async () => {
    const onCreated = vi.fn();
    const onProjectsChanged = vi.fn();
    const { container } = renderWizard({ onCreated, onProjectsChanged });
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(
      expect.objectContaining({ project_id: 'p-new' }),
    ));
    await waitFor(() => expect(currentSection(container)).toBe('生成卷纲'));
    expect(onProjectsChanged).toHaveBeenCalledTimes(1);
  });

  it('创建中离开后仍刷新落库结果，但不抢走后来选择的项目', async () => {
    let finish!: (project: Awaited<ReturnType<typeof createProject>>) => void;
    mockedCreate.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const onCreated = vi.fn();
    const onProjectsChanged = vi.fn();
    const { unmount } = renderWizard({ onCreated, onProjectsChanged });
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));
    expect(mockedCreate).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => {
      finish({ project_id: 'late-project', title: '晚到的新作品', volume_count: 0, chapter_count: 0 });
    });
    expect(onProjectsChanged).toHaveBeenCalledTimes(1);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it('建失败时留在第 2 步，说明原因', async () => {
    /*
     * 不能跳到第 3 步：那一步要 project_id，跳过去只会是一屏点不动的按钮。
     * 已填的内容也要留着——重新打一遍是最容易让人放弃的一步。
     */
    mockedCreate.mockRejectedValue(new Error('项目名已存在。'));
    const { container } = renderWizard();
    await toParams();
    await userEvent.type(screen.getByLabelText('单章目标字数'), '3200');
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));

    expect(await screen.findByText('创建项目失败')).toBeTruthy();
    expect(screen.getByText(/项目名已存在/)).toBeTruthy();
    expect(screen.getByLabelText('单章目标字数')).toHaveProperty('value', '3200');
    expect(currentSection(container)).toBe('创作参数');
  });

  it('项目建好之前，后两步点不动', () => {
    // 它们要 project_id。置灰而不是隐藏：用户要知道后面还有两步。
    renderWizard();
    expect(screen.getByRole('button', { name: /生成卷纲/ })).toHaveProperty('disabled', true);
    expect(screen.getByRole('button', { name: /初始设定/ })).toHaveProperty('disabled', true);
  });
});

describe('第 3 步：生成卷纲', () => {
  it('调冷启动卷纲接口，用刚建的项目 id', async () => {
    renderWizard();
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));
    const generate = await screen.findByRole('button', { name: '生成卷纲提案' });

    await userEvent.click(generate);
    await waitFor(() => expect(mockedOutline).toHaveBeenCalledWith('p-new'));
  });

  it('失败时说清项目没受影响，并给去配模型的入口', async () => {
    /*
     * 这一步失败最容易被读成「项目没建成」。项目已经落库了——
     * 把这件事写在原因前面。
     */
    mockedOutline.mockRejectedValue(new Error('planning_reasoning 槽位未绑定。'));
    const onOpenModels = vi.fn();
    renderWizard({ onOpenModels });
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));
    await userEvent.click(await screen.findByRole('button', { name: '生成卷纲提案' }));

    expect(await screen.findByText('生成卷纲失败')).toBeTruthy();
    expect(screen.getByText(/项目已经建好了/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '去配模型' }));
    expect(onOpenModels).toHaveBeenCalled();
  });

  it('可以跳过，不阻塞', async () => {
    // 没配模型的人也该能把项目建起来、自己手写卷纲。
    const { container } = renderWizard();
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));
    await screen.findByRole('button', { name: '生成卷纲提案' });

    await userEvent.click(screen.getByRole('button', { name: '跳过，之后手写卷纲' }));
    await waitFor(() => expect(currentSection(container)).toBe('初始设定'));
    expect(mockedOutline).not.toHaveBeenCalled();
  });

  it('初始设定一步给「导入旧稿」入口（规格 29.1 第 2 步 c）', async () => {
    const onOpenManuscriptImport = vi.fn();
    renderWizard({ onOpenManuscriptImport });
    await toParams();
    await userEvent.click(screen.getByRole('button', { name: '创建项目' }));
    await screen.findByRole('button', { name: '生成卷纲提案' });
    await userEvent.click(screen.getByRole('button', { name: '跳过，之后手写卷纲' }));

    await userEvent.click(await screen.findByRole('button', { name: '导入旧稿' }));
    expect(onOpenManuscriptImport).toHaveBeenCalledTimes(1);
  });
});

describe('设计稿的两栏结构', () => {
  it('左边是步骤栏，四步都在', () => {
    const { container } = renderWizard();
    expect(container.querySelector('.wiz')).toBeTruthy();
    expect(container.querySelector('.wiz-steps')).toBeTruthy();
    expect(container.querySelectorAll('.wiz-step')).toHaveLength(4);
    expect(container.querySelector('.wiz-main')).toBeTruthy();
  });

  it('当前步骤带 on，并标出 aria-current', () => {
    // `.wiz-step.on` 是稿里那条紫色左边线，读屏靠 aria-current。
    const { container } = renderWizard();
    const on = container.querySelectorAll('.wiz-step.on');
    expect(on).toHaveLength(1);
    expect(on[0]!.getAttribute('aria-current')).toBe('step');
  });
});
