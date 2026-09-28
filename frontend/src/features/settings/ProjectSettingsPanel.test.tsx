/** 局部更新不能覆盖旧参数；两个可选目标允许显式清空。 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ProjectSettingsPanel } from '@/features/settings/ProjectSettingsPanel';
import { fetchProjectSettings, updateProjectSettings, type ProjectSettingsView } from '@/services/projectSettingsClient';

vi.mock('@/services/projectSettingsClient', () => ({ fetchProjectSettings: vi.fn(), updateProjectSettings: vi.fn() }));

const PROJECT: ProjectSettingsView = {
  project_id: 'p1', title: '雪夜', genre: 'custom-genre', target_total_words: 300000,
  chapter_target_words: 3800, chapter_word_tolerance: 0.123456, candidate_count: 4,
  revision_max_rounds: 3, chapter_token_budget: 90000, pov_mode: 'third_omniscient',
  scenes_per_chapter_min: 2, scenes_per_chapter_max: 4, hook_required: true,
  chapter_count: 6, committed_word_count: 12000,
};
function props() { return { projectId: 'p1', onSaved: vi.fn(), onOpenWizard: vi.fn(), onOpenCraft: vi.fn(), onOpenStyle: vi.fn(), onOpenArchive: vi.fn() }; }
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchProjectSettings).mockResolvedValue(PROJECT);
  vi.mocked(updateProjectSettings).mockImplementation(async (id, changes) => ({ ...PROJECT, ...changes, project_id: id } as ProjectSettingsView));
});
async function ready() { await screen.findByLabelText('作品名'); }
function save() { fireEvent.click(screen.getByRole('button', { name: '保存作品设置' })); }

describe('作品设置的保存边界', () => {
  it('读取真实参数，未修改时不能提交，旧候选数与自定义题材完整保留', async () => {
    render(<ProjectSettingsPanel {...props()} />); await ready();
    expect(screen.getByLabelText<HTMLInputElement>('每次候选稿数').value).toBe('4');
    expect(screen.getByLabelText<HTMLSelectElement>('题材').value).toBe('custom-genre');
    expect(screen.getByLabelText<HTMLSelectElement>('叙述视角').value).toBe('third_omniscient');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '保存作品设置' }).disabled).toBe(true);
  });

  it('只改作品名时只发标题，不重写候选数量、旧容差或其他参数', async () => {
    const options = props(); render(<ProjectSettingsPanel {...options} />); await ready();
    fireEvent.change(screen.getByLabelText('作品名'), { target: { value: '雪夜 · 新题名' } }); save();
    await waitFor(() => expect(updateProjectSettings).toHaveBeenCalledWith('p1', { title: '雪夜 · 新题名' }));
    await waitFor(() => expect(options.onSaved).toHaveBeenCalledOnce());
  });

  it('清空全书目标与 token 预算时发送 null，其他字段缺席', async () => {
    render(<ProjectSettingsPanel {...props()} />); await ready();
    fireEvent.change(screen.getByLabelText('全书目标字数'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('单章 token 预算'), { target: { value: '' } }); save();
    await waitFor(() => expect(updateProjectSettings).toHaveBeenCalledWith('p1', { target_total_words: null, chapter_token_budget: null }));
  });

  it('第一人称使用后端真实枚举，百分数按比例提交', async () => {
    render(<ProjectSettingsPanel {...props()} />); await ready();
    fireEvent.change(screen.getByLabelText('叙述视角'), { target: { value: 'first' } });
    fireEvent.change(screen.getByLabelText('字数允许偏差（%）'), { target: { value: '15' } }); save();
    await waitFor(() => expect(updateProjectSettings).toHaveBeenCalledWith('p1', { pov_mode: 'first', chapter_word_tolerance: 0.15 }));
  });

  it('非法场景范围和零容差不能发送请求', async () => {
    render(<ProjectSettingsPanel {...props()} />); await ready();
    fireEvent.change(screen.getByLabelText('每章场景数下限'), { target: { value: '5' } }); save();
    expect(screen.getByRole('alert').textContent).toContain('下限不能大于上限');
    fireEvent.change(screen.getByLabelText('每章场景数下限'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('字数允许偏差（%）'), { target: { value: '0' } }); save();
    expect(screen.getByRole('alert').textContent).toContain('应大于 0%');
    expect(updateProjectSettings).not.toHaveBeenCalled();
  });

  it('保存失败保留输入，修复后可以重试', async () => {
    vi.mocked(updateProjectSettings).mockRejectedValueOnce(new Error('连接暂时不可用'));
    render(<ProjectSettingsPanel {...props()} />); await ready();
    fireEvent.change(screen.getByLabelText('作品名'), { target: { value: '保留我的修改' } }); save();
    await screen.findByText('连接暂时不可用');
    expect(screen.getByLabelText<HTMLInputElement>('作品名').value).toBe('保留我的修改');
    save(); await waitFor(() => expect(updateProjectSettings).toHaveBeenCalledTimes(2));
  });

  it('跨作品迟到的保存结果不能覆盖新作品，也不能发出保存成功回调', async () => {
    let resolveSave!: (value: ProjectSettingsView) => void;
    vi.mocked(updateProjectSettings).mockImplementationOnce(() => new Promise(resolve => { resolveSave = resolve; }));
    const options = props(); const view = render(<ProjectSettingsPanel {...options} />); await ready();
    fireEvent.change(screen.getByLabelText('作品名'), { target: { value: '旧作品修改' } }); save();
    vi.mocked(fetchProjectSettings).mockResolvedValueOnce({ ...PROJECT, project_id: 'p2', title: '另一部作品' });
    view.rerender(<ProjectSettingsPanel {...options} projectId="p2" />);
    await screen.findByDisplayValue('另一部作品');
    await act(async () => resolveSave({ ...PROJECT, title: '旧作品修改' }));
    expect(screen.getByLabelText<HTMLInputElement>('作品名').value).toBe('另一部作品');
    expect(options.onSaved).not.toHaveBeenCalled();
  });
});
