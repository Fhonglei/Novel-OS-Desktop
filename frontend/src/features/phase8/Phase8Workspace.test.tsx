/** 文风统计在本机完成；预览与保存分开，来源与旧版本都必须保留。 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { Phase8Workspace } from '@/features/phase8/Phase8Workspace';
import { useOperation } from '@/hooks/useOperation';
import { getChapter } from '@/services/chapterClient';
import { loadVolumeTree } from '@/services/novelClient';
import { distillStyleProfile, fetchRevisionPatches, fetchStyleProfile, fetchStyleProfileVersions, previewStyleProfile } from '@/services/phase8Client';
import type { StyleProfile, StyleProfileResponse } from '@/types/phase8';

vi.mock('@/services/phase8Client', () => ({
  confirmRevisionPatch: vi.fn(), distillStyleProfile: vi.fn(), fetchCraftReference: vi.fn(async () => null),
  fetchRevisionPatches: vi.fn(async () => ({ items: [], message: null })), fetchStyleProfile: vi.fn(),
  fetchStyleProfileVersions: vi.fn(), previewStyleProfile: vi.fn(), rejectRevisionPatch: vi.fn(), saveCraftReference: vi.fn(),
}));
vi.mock('@/services/chapterClient', () => ({ getChapter: vi.fn() }));
vi.mock('@/services/novelClient', () => ({ loadVolumeTree: vi.fn() }));
vi.mock('@/services/inspectorClient', () => ({ fetchChapterFindings: vi.fn(async () => ({ items: [] })) }));
vi.mock('@/services/chapterVersionClient', () => ({ fetchChapterVersions: vi.fn(async () => []) }));
vi.mock('@/features/phase8/RevisionPatchPanel', () => ({ RevisionPatchPanel: (props: { initialFindingId?: string | null }) => <div data-testid="finding-target">{props.initialFindingId}</div> }));

const SAMPLE = '沈砚走进庭院，雪光落在青石台阶上。他看见门边的旧铜印，伸手拾起，听见院外有人唤他的名字。';
const PROFILE: StyleProfile = {
  source_type: 'self_written', sample_word_count: 43,
  sentence_length: { mean: 21.5, variance: 2.25, p10: 20, p50: 20, p90: 23 },
  paragraph_length: { mean: 43, variance: 0 }, vocabulary: { richness: 0.72, idiom_density: 0.3, modifier_density: 0.01 },
  syntax: { dialogue_ratio: 0.2, parallel_freq: 0.2, summary_sentence_freq: 0, rhetorical_freq: 0 },
  emotion: { direct_naming_ratio: 0.01, show_vs_tell: 0.3 }, tolerance: { 'sentence_length.mean': 0.35 },
  distilled_at: '2026-09-10T08:00:00Z', version: 1, algorithm_version: 'w28-v1', source_note: '本人旧作样本',
};

function Workspace({ projectId = 'p1', consented = false, view = 'style', chapterId = 'c1', initialFindingId = null }: {
  projectId?: string; consented?: boolean; view?: 'style' | 'patches'; chapterId?: string; initialFindingId?: string | null;
}) {
  return <Phase8Workspace view={view} projectId={projectId} chapterId={chapterId} initialFindingId={initialFindingId}
    operation={useOperation()} readiness={{ ready: false, unbound_required_slots: ['setting_structuring'], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] }}
    consentedToCloudTransmission={consented} onOpenSettings={vi.fn()} />;
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchStyleProfile).mockResolvedValue({ profile: null, message: null });
  vi.mocked(fetchStyleProfileVersions).mockResolvedValue({ items: [], current_asset_id: null });
  vi.mocked(previewStyleProfile).mockResolvedValue({ profile: PROFILE, message: null });
  vi.mocked(distillStyleProfile).mockResolvedValue({ profile: PROFILE, message: null });
});
async function enterSample() {
  fireEvent.change(await screen.findByLabelText('本人样章'), { target: { value: SAMPLE } });
  fireEvent.click(screen.getByLabelText('我确认这段样本由本人创作'));
}
async function makePreview() {
  fireEvent.click(screen.getByRole('button', { name: '预览本地统计' }));
  await screen.findByRole('region', { name: '尚未保存的文风预览' });
}

describe('文风预览与保存闭环', () => {
  it('未配置模型、未同意云端也能预览本地统计，预览不会保存', async () => {
    render(<Workspace />); await enterSample(); await makePreview();
    expect(previewStyleProfile).toHaveBeenCalledWith('p1', SAMPLE, '手动提供的本人样章', expect.anything());
    expect(distillStyleProfile).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '打开模型设置' })).toBeNull();
  });

  it('空样章、样本过短或未确认本人来源时不能预览', async () => {
    render(<Workspace />); const input = await screen.findByLabelText('本人样章');
    const button = screen.getByRole<HTMLButtonElement>('button', { name: '预览本地统计' });
    expect(button.disabled).toBe(true);
    fireEvent.change(input, { target: { value: SAMPLE } }); expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('我确认这段样本由本人创作')); expect(button.disabled).toBe(false);
    fireEvent.change(input, { target: { value: '字数不足' } }); expect(button.disabled).toBe(true);
    fireEvent.click(button); expect(previewStyleProfile).not.toHaveBeenCalled();
  });

  it('明确保存后才写新版本，并保留来源说明', async () => {
    render(<Workspace />); await enterSample();
    fireEvent.change(screen.getByLabelText('来源补充（选填）'), { target: { value: '旧作第三章' } });
    await makePreview();
    fireEvent.click(screen.getByRole('button', { name: '保存为新版本' }));
    await waitFor(() => expect(distillStyleProfile).toHaveBeenCalledWith('p1', SAMPLE, expect.anything(), '手动提供的本人样章；旧作第三章'));
    await screen.findByText(/v1 已保存为当前文风档案/);
    expect(screen.queryByRole('region', { name: '尚未保存的文风预览' })).toBeNull();
  });

  it('修改样本或来源后旧预览立即失效，不能保存不对应的统计', async () => {
    render(<Workspace />); await enterSample(); await makePreview();
    fireEvent.change(screen.getByLabelText('本人样章'), { target: { value: SAMPLE + '院中寂静。' } });
    expect(screen.queryByRole('button', { name: '保存为新版本' })).toBeNull();
    expect(distillStyleProfile).not.toHaveBeenCalled();
  });

  it('统计失败保留样本，重试仍可得到预览', async () => {
    vi.mocked(previewStyleProfile).mockRejectedValueOnce(new Error('统计服务暂不可用'));
    render(<Workspace />); await enterSample();
    fireEvent.click(screen.getByRole('button', { name: '预览本地统计' }));
    await screen.findByText('统计服务暂不可用');
    expect(screen.getByLabelText<HTMLTextAreaElement>('本人样章').value).toBe(SAMPLE);
    await makePreview(); expect(previewStyleProfile).toHaveBeenCalledTimes(2);
  });

  it('从章节读取后仍需确认本人来源，并记录章节与稿件来源', async () => {
    vi.mocked(loadVolumeTree).mockResolvedValue([{ volume: { volume_id: 'v1', project_id: 'p1', title: '雪夜', volume_number: 1, chapter_count: 1 }, chapters: [
      { chapter_id: 'c1', volume_id: 'v1', chapter_number: 3, title: '铜印', status: 'drafting', word_count: 43, has_draft: true },
    ] }]);
    vi.mocked(getChapter).mockResolvedValue({ chapter_id: 'c1', project_id: 'p1', title: '铜印', content: '旧稿', draft_content: SAMPLE, status: 'drafting', word_count: 43, updated_at: '2026-09-10T08:00:00Z' });
    render(<Workspace />); await screen.findByLabelText('本人样章');
    fireEvent.click(screen.getByText('从本书章节读取样本'));
    await screen.findByRole('option', { name: '第3章 铜印' });
    fireEvent.change(screen.getByLabelText('样本章节'), { target: { value: 'c1' } });
    fireEvent.click(screen.getByRole('button', { name: '读取所选章节' }));
    await screen.findByDisplayValue(SAMPLE);
    expect(screen.getByLabelText<HTMLInputElement>('我确认这段样本由本人创作').checked).toBe(false);
    fireEvent.click(screen.getByLabelText('我确认这段样本由本人创作'));
    await makePreview();
    expect(previewStyleProfile).toHaveBeenCalledWith('p1', SAMPLE, expect.stringContaining('章节 c1'), expect.anything());
    expect(previewStyleProfile).toHaveBeenCalledWith('p1', SAMPLE, expect.stringContaining('已保存草稿'), expect.anything());
  });

  it('浏览历史版本只读，不改变当前档案', async () => {
    vi.mocked(fetchStyleProfile).mockResolvedValue({ profile: { ...PROFILE, version: 2 }, message: null });
    vi.mocked(fetchStyleProfileVersions).mockResolvedValue({ current_asset_id: 'a2', items: [
      { asset_id: 'a2', profile: { ...PROFILE, version: 2 } }, { asset_id: 'a1', profile: PROFILE },
    ] });
    render(<Workspace />);
    fireEvent.click(await screen.findByRole('button', { name: /v1 · 43 字/ }));
    expect(screen.getByText('历史版本')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '当前档案 v2' }));
    expect(screen.getByText('当前版本')).toBeTruthy();
    expect(distillStyleProfile).not.toHaveBeenCalled();
  });

  it('作品切换后迟到的旧预览不能显示到新作品', async () => {
    let resolve!: (value: StyleProfileResponse) => void;
    vi.mocked(previewStyleProfile).mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    const view = render(<Workspace />); await enterSample();
    fireEvent.click(screen.getByRole('button', { name: '预览本地统计' }));
    view.rerender(<Workspace projectId="p2" />);
    await screen.findByLabelText('本人样章');
    await act(async () => resolve({ profile: PROFILE, message: null }));
    expect(screen.getByLabelText<HTMLTextAreaElement>('本人样章').value).toBe('');
    expect(screen.queryByRole('region', { name: '尚未保存的文风预览' })).toBeNull();
  });
});

describe('工作区自动读取与修订定位', () => {
  it('文风进屏读取，切换云端同意不重复读取', async () => {
    const view = render(<Workspace />); await screen.findByLabelText('本人样章');
    expect(fetchStyleProfile).toHaveBeenCalledWith('p1', expect.anything());
    view.rerender(<Workspace consented />);
    expect(fetchStyleProfile).toHaveBeenCalledOnce();
  });

  it('修订记录按章节读取，并转交对应意见标识', async () => {
    render(<Workspace view="patches" initialFindingId="f2" />);
    await waitFor(() => expect(fetchRevisionPatches).toHaveBeenCalledWith('c1', expect.anything()));
    expect(screen.getByTestId('finding-target').textContent).toBe('f2');
  });

  it('缺少章节时不读取修订', () => {
    render(<Workspace view="patches" chapterId="" />);
    expect(fetchRevisionPatches).not.toHaveBeenCalled();
  });
});
