import { useEffect, useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { OutlineChapterNavigation } from '@/features/browser/outlineChapters';
import { ChapterContextProvider, useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { OverlayRouter } from '@/layouts/OverlayRouter';
import { getChapter } from '@/services/chapterClient';
import { chapterContextStub } from '@/test/chapterContextFixture';
import type { OverlayView, SettingsFocus } from '@/types/ui';
import type { AssetProposalTarget } from '@/types/assetProposal';

vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(async () => chapterContextStub()),
}));
vi.mock('@/services/chapterClient', () => ({ getChapter: vi.fn() }));
vi.mock('@/features/agents/AgentCenterOverlay', () => ({
  AgentCenterOverlay: ({ onOpenPrompts, initialAgentId, onOpenJob }: {
    onOpenPrompts: (agentId: string) => void; initialAgentId: string | null;
    onOpenJob?: (jobId: string, chapterId: string) => void;
  }) => <div><p>查看角色：{initialAgentId ?? '初始角色'}</p>
    <button onClick={() => onOpenPrompts('prose_writer')}>编辑正文写手 Prompt</button>
    <button onClick={() => onOpenJob?.('job-other-chapter', 'chapter-2')}>打开指定委派任务</button></div>,
}));
vi.mock('@/features/prompts/PromptsWorkspace', () => ({
  PromptsWorkspace: ({ initialAgentId }: { initialAgentId: string | null }) =>
    <p>编辑模板：{initialAgentId}</p>,
}));
vi.mock('@/features/stats/StatsPanel', () => ({
  StatsPanel: ({ onOpenUsage }: { onOpenUsage: () => void }) =>
    <button onClick={onOpenUsage}>去看 token 与费用</button>,
}));
vi.mock('@/features/knowledge/KnowledgePanel', () => ({
  KnowledgePanel: ({ onOpenModelSettings }: { onOpenModelSettings: () => void }) =>
    <button onClick={onOpenModelSettings}>配置嵌入模型</button>,
}));
vi.mock('@/features/settings/ModelSettingsPanel', () => ({
  ModelSettingsPanel: ({ focus }: { focus: SettingsFocus | null }) => <p>设置落点：{focus}</p>,
}));
vi.mock('@/features/wizard/ChapterWizard', () => ({
  ChapterWizard: ({ onOpenSettings, onOpenReview, chapterId, initialJobId }: {
    onOpenSettings: (focus: SettingsFocus) => void; onOpenReview: () => void;
    chapterId: string; initialJobId?: string;
  }) => {
    const [goal, setGoal] = useState('');
    return <div><p>向导章节：{chapterId}</p><p>向导任务：{initialJobId ?? '新任务'}</p>
      <label>测试章节目标<input value={goal} onChange={event => setGoal(event.target.value)} /></label>
      <button onClick={() => onOpenSettings('assignment')}>去配置模型</button>
      <button onClick={onOpenReview}>查看审阅修订</button></div>;
  },
}));
vi.mock('@/features/phase8/Phase8Workspace', () => ({
  Phase8Workspace: () => <p>修订差异列表</p>,
}));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({
  CanonConfirmPanel: ({ onOpenChapter }: { onOpenChapter: (id: string) => void }) =>
    <button onClick={() => onOpenChapter('chapter-2')}>处理另一章</button>,
}));
vi.mock('@/features/browser/BibleOverlay', () => ({
  BibleOverlay: ({ onOpenCanon, refreshSignal, onOpenChapter, projectId }: {
    onOpenCanon: (target: AssetProposalTarget) => void; refreshSignal: number;
    onOpenChapter: OutlineChapterNavigation; projectId: string;
  }) => {
    const [title, setTitle] = useState('');
    const [error, setError] = useState('');
    const navigate = (chapterId: string, destination: 'manuscript' | 'wizard') => {
      void onOpenChapter({ projectId, chapterId, destination }).catch((caught: unknown) => {
        setError(caught instanceof Error ? caught.message : '打开章节失败');
      });
    };
    return <div><label>测试导入标题<input value={title} onChange={event => setTitle(event.target.value)} /></label>
      <button onClick={() => onOpenCanon({ assetId: 'asset-7' })}>确认手工角色</button>
      <button onClick={() => onOpenCanon({ importSessionId: 'batch-9' })}>确认当前导入批次</button>
      <button onClick={() => navigate('chapter-2', 'manuscript')}>打开大纲对应章节</button>
      <button onClick={() => navigate('chapter-2', 'wizard')}>生成大纲对应章节</button>
      <button onClick={() => navigate('chapter-1', 'wizard')}>生成当前章大纲</button>
      {error && <p role="alert">{error}</p>}
      <p>列表刷新次数：{refreshSignal}</p></div>;
  },
}));
vi.mock('@/features/browser/AssetProposalsPanel', () => ({
  AssetProposalsPanel: ({ target, onChanged }: { target: AssetProposalTarget; onChanged: () => void }) =>
    <div><p>设定确认对象：{target?.assetId ?? target?.importSessionId}</p><button onClick={onChanged}>完成设定确认</button></div>,
}));

type RouterProps = Parameters<typeof OverlayRouter>[0];
const common = {
  bibleSection: 'characters', bibleAssetId: null,
  operation: { busy: false, operation: { status: 'idle' }, entries: [] },
  readiness: { readiness: { ready: true, unbound_required_slots: [], unbound_optional_slots: [] }, loading: false, error: null },
  cloudTransmission: { consented: true },
  onRefreshStudioProvider: vi.fn(), onProjectsChanged: vi.fn(), onProjectCreated: vi.fn(),
  onPatchesChanged: vi.fn(), theme: { theme: 'dark' }, prose: {},
  onProseChange: vi.fn(), onResetProse: vi.fn(), display: {}, onDisplayChange: vi.fn(),
  onOpenBibleSection: vi.fn(), onChaptersImported: vi.fn(), project: null,
  onOpenWizard: vi.fn(),
} as unknown as Omit<RouterProps, 'view' | 'onClose' | 'projectId' | 'onOpenView' | 'onOpenSettings' | 'settingsFocus'>;

function BlockSave() {
  const { registerFlush, switchBlockedReason } = useChapterContext();
  useEffect(() => registerFlush(async () => false), [registerFlush]);
  return switchBlockedReason === null ? null : <p>{switchBlockedReason}</p>;
}

function RegisterSave({ flush }: { flush: () => Promise<boolean> }) {
  const { registerFlush } = useChapterContext();
  useEffect(() => registerFlush(flush), [registerFlush, flush]);
  return null;
}

function Harness({ start, projectId = 'project-1', blockSave = false, onClose = vi.fn(), flush, initialWizardJobId = null, onOpenWizardJob }: {
  start: OverlayView; projectId?: string; blockSave?: boolean; onClose?: () => void;
  flush?: () => Promise<boolean>; initialWizardJobId?: string | null;
  onOpenWizardJob?: (jobId: string, chapterId?: string) => void;
}) {
  const [view, setView] = useState<OverlayView | null>(start);
  const [focus, setFocus] = useState<SettingsFocus | null>(null);
  const [chapterId, setChapterId] = useState('chapter-1');
  return <ChapterContextProvider chapterId={chapterId} onChapterIdChange={setChapterId}>
    <p>当前编辑章节：{chapterId}</p>
    <button type="button" onClick={() => setView('stats')}>重新打开统计</button>
    {blockSave && <BlockSave />}
    {flush && <RegisterSave flush={flush} />}
    <OverlayRouter {...common} view={view} projectId={projectId} settingsFocus={focus}
      initialWizardJobId={initialWizardJobId}
      onOpenWizardJob={onOpenWizardJob}
      onClose={() => { onClose(); setView(null); }} onOpenView={setView}
      onOpenWizard={() => setView('wizard')}
      onOpenSettings={nextFocus => { setFocus(nextFocus); setView('settings'); }} />
  </ChapterContextProvider>;
}

beforeEach(() => {
  vi.mocked(getChapter).mockReset().mockImplementation(async chapterId => ({
    chapter_id: chapterId, project_id: 'project-1', title: '对应章节', content: '',
    draft_content: null, status: 'draft', word_count: 0, updated_at: '2026-09-11T00:00:00Z',
  }));
});

describe('跨页带对象与返回位置', () => {
  it('Agent 中心跨章节跳转显式传递章节与任务，避免异步闭包保留旧章节', async () => {
    const open = vi.fn();
    render(<Harness start="agents" onOpenWizardJob={open} />);
    fireEvent.click(await screen.findByRole('button', { name: '打开指定委派任务' }));
    await waitFor(() => expect(open).toHaveBeenCalledWith('job-other-chapter', 'chapter-2'));
    expect(screen.getByText('当前编辑章节：chapter-2')).toBeTruthy();
  });
  it('章节保存失败时不打开另一项委派任务', async () => {
    const open = vi.fn();
    render(<Harness start="agents" onOpenWizardJob={open} blockSave />);
    fireEvent.click(await screen.findByRole('button', { name: '打开指定委派任务' }));
    await act(async () => {});
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByText('当前编辑章节：chapter-1')).toBeTruthy();
  });
  it('设定确认携带具体对象，完成后返回并刷新原列表', async () => {
    render(<Harness start="bible" />);
    fireEvent.click(await screen.findByRole('button', { name: '确认手工角色' }));
    await screen.findByText('设定确认对象：asset-7');
    fireEvent.click(screen.getByRole('button', { name: '完成设定确认' }));
    fireEvent.click(screen.getByRole('button', { name: '← 返回设定' }));
    await screen.findByText('列表刷新次数：1');
  });

  it('导入批次确认携带会话，返回时保留导入页的输入状态', async () => {
    render(<Harness start="bible" />);
    fireEvent.change(await screen.findByLabelText('测试导入标题'), { target: { value: '文明档案' } });
    fireEvent.click(screen.getByRole('button', { name: '确认当前导入批次' }));
    await screen.findByText('设定确认对象：batch-9');
    fireEvent.click(screen.getByRole('button', { name: '← 返回设定' }));
    expect((await screen.findByLabelText('测试导入标题') as HTMLInputElement).value).toBe('文明档案');
  });
  it('Agent → Prompt 携带角色，返回后仍是原角色', async () => {
    render(<Harness start="agents" />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑正文写手 Prompt' }));
    await screen.findByText('编辑模板：prose_writer');
    fireEvent.click(screen.getByRole('button', { name: /返回Agent 中心/ }));
    await screen.findByText('查看角色：prose_writer');
  });

  it('token 与费用直接打开 usage 子页，并可返回作者统计', async () => {
    render(<Harness start="stats" />);
    fireEvent.click(await screen.findByRole('button', { name: '去看 token 与费用' }));
    await screen.findByText('设置落点：usage');
    fireEvent.click(screen.getByRole('button', { name: /返回数据统计/ }));
    await screen.findByRole('button', { name: '去看 token 与费用' });
  });

  it('知识库的嵌入模型入口打开记忆系统', async () => {
    render(<Harness start="knowledge" />);
    fireEvent.click(await screen.findByRole('button', { name: '配置嵌入模型' }));
    await screen.findByText('设置落点：memory');
    expect(screen.getByRole('button', { name: /返回知识库/ })).toBeTruthy();
  });

  it.each(['去配置模型', '查看审阅修订'])('向导临时%s后原目标与组件实例保持', async buttonName => {
    render(<Harness start="wizard" />);
    const area = await screen.findByRole('textbox', { name: '测试章节目标' });
    fireEvent.change(area, { target: { value: '这个章节目标尚未提交' } });
    fireEvent.click(screen.getByRole('button', { name: buttonName }));
    const back = await screen.findByRole('button', { name: /返回章节生成向导/ });
    expect(screen.queryByRole('textbox', { name: '测试章节目标' })).toBeNull();
    fireEvent.click(back);
    const restored = await screen.findByRole('textbox', { name: '测试章节目标' });
    expect(restored).toBe(area);
    expect((restored as HTMLInputElement).value).toBe('这个章节目标尚未提交');
  });

  it('切换作品后不提供回到旧作品的返回入口', async () => {
    const { rerender } = render(<Harness start="stats" />);
    fireEvent.click(await screen.findByRole('button', { name: '去看 token 与费用' }));
    await screen.findByRole('button', { name: /返回数据统计/ });
    rerender(<Harness start="stats" projectId="project-2" />);
    await waitFor(() => expect(screen.queryByRole('button', { name: /返回数据统计/ })).toBeNull());
  });

  it('关闭覆盖层后重新独立打开页面，不残留上一轮返回入口', async () => {
    render(<Harness start="stats" />);
    fireEvent.click(await screen.findByRole('button', { name: '去看 token 与费用' }));
    await screen.findByRole('button', { name: /返回数据统计/ });

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    fireEvent.click(screen.getByRole('button', { name: '重新打开统计' }));

    await screen.findByRole('button', { name: '去看 token 与费用' });
    expect(screen.queryByRole('button', { name: /返回数据统计/ })).toBeNull();
  });

  it('Canon 跳另一章保存失败时保持确认页，不假装已经切换', async () => {
    const onClose = vi.fn();
    render(<Harness start="canon" blockSave onClose={onClose} />);
    fireEvent.click(await screen.findByRole('button', { name: '处理另一章' }));
    await screen.findByText(/当前章节的草稿没保存成功/);
    expect(screen.getByRole('button', { name: '处理另一章' })).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('大纲导航保存门禁与项目隔离', () => {
  it('先保存当前正文，再打开目标章并返回手稿', async () => {
    const onClose = vi.fn();
    const flush = vi.fn(async () => true);
    render(<Harness start="bible" onClose={onClose} flush={flush} />);
    fireEvent.click(await screen.findByRole('button', { name: '打开大纲对应章节' }));
    await screen.findByText('当前编辑章节：chapter-2');
    expect(getChapter).toHaveBeenCalledWith('chapter-2');
    expect(flush).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('进入目标章向导，返回大纲后仍保留原来输入', async () => {
    render(<Harness start="bible" />);
    const input = await screen.findByLabelText('测试导入标题');
    fireEvent.change(input, { target: { value: '待完善的计划' } });
    fireEvent.click(screen.getByRole('button', { name: '生成大纲对应章节' }));
    await screen.findByText('向导章节：chapter-2');
    fireEvent.click(screen.getByRole('button', { name: '← 返回设定' }));
    expect(await screen.findByLabelText('测试导入标题')).toBe(input);
    expect((input as HTMLInputElement).value).toBe('待完善的计划');
  });

  it('从大纲进入当前章生成不会恢复之前的任务，配置返回仍是本次向导', async () => {
    render(<Harness start="bible" initialWizardJobId="old-job" />);
    fireEvent.click(await screen.findByRole('button', { name: '生成当前章大纲' }));
    await screen.findByText('向导任务：新任务');
    fireEvent.click(screen.getByRole('button', { name: '去配置模型' }));
    fireEvent.click(await screen.findByRole('button', { name: /返回章节生成向导/ }));
    expect(await screen.findByText('向导任务：新任务')).toBeTruthy();
    expect(screen.getByText('向导章节：chapter-1')).toBeTruthy();
  });

  it.each(['生成大纲对应章节', '生成当前章大纲'])('%s时正文保存失败，保持大纲和当前章', async name => {
    const onClose = vi.fn();
    render(<Harness start="bible" blockSave onClose={onClose} />);
    fireEvent.click(await screen.findByRole('button', { name }));
    expect((await screen.findByRole('alert')).textContent).toContain('当前章节的草稿没保存成功');
    expect(screen.getByRole('button', { name })).toBeTruthy();
    expect(screen.getByText('当前编辑章节：chapter-1')).toBeTruthy();
    expect(screen.queryByLabelText('测试章节目标')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('目标章节返回其他项目时拒绝导航，也不触发正文保存', async () => {
    vi.mocked(getChapter).mockResolvedValueOnce({
      chapter_id: 'chapter-2', project_id: 'other-project', title: '其他作品', content: '',
      draft_content: null, status: 'draft', word_count: 0, updated_at: '',
    });
    const flush = vi.fn(async () => true);
    render(<Harness start="bible" flush={flush} />);
    fireEvent.click(await screen.findByRole('button', { name: '生成大纲对应章节' }));
    expect((await screen.findByRole('alert')).textContent).toContain('对应章节不属于当前项目');
    expect(screen.getByText('当前编辑章节：chapter-1')).toBeTruthy();
    expect(flush).not.toHaveBeenCalled();
  });

  it('等待保存期间换项目，迟到的保存结果不能切到旧项目章节', async () => {
    let finishSave!: (value: boolean) => void;
    const flush = vi.fn(() => new Promise<boolean>(resolve => { finishSave = resolve; }));
    const onClose = vi.fn();
    const view = render(<Harness start="bible" flush={flush} onClose={onClose} />);
    fireEvent.click(await screen.findByRole('button', { name: '打开大纲对应章节' }));
    await waitFor(() => expect(flush).toHaveBeenCalledTimes(1));
    view.rerender(<Harness start="bible" projectId="project-2" flush={flush} onClose={onClose} />);
    await act(async () => { finishSave(true); });
    expect(screen.getByText('当前编辑章节：chapter-1')).toBeTruthy();
    expect(screen.getByRole('button', { name: '打开大纲对应章节' })).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();
  });
});
