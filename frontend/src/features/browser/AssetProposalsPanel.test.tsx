import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AssetProposalsPanel } from '@/features/browser/AssetProposalsPanel';
import { acceptAssetProposal, fetchPendingAssetProposals, rejectAssetProposal } from '@/services/bibleClient';
import { fetchSettingImport } from '@/services/settingImportClient';
import type { AssetView } from '@/types/inspector';
import type { SettingImportSession } from '@/types/settingImport';

vi.mock('@/services/bibleClient', () => ({
  acceptAssetProposal: vi.fn(), fetchPendingAssetProposals: vi.fn(), rejectAssetProposal: vi.fn(),
}));
vi.mock('@/services/settingImportClient', () => ({ fetchSettingImport: vi.fn() }));
vi.mock('@/features/browser/AssetDetailPane', () => ({
  AssetDetailPane: ({ asset }: { asset: AssetView }) => <p>设定详情：{asset.name}</p>,
}));
vi.mock('@/features/browser/AssetForm', () => ({
  AssetForm: ({ editing, onSaved }: { editing: AssetView; onSaved: (asset: AssetView) => void }) =>
    <button onClick={() => onSaved({ ...editing, name: '修正后的角色' })}>保存候选修改</button>,
}));

function asset(id: string, overrides: Partial<AssetView> = {}): AssetView {
  return { asset_id: id, project_id: 'p1', asset_type: 'character', name: `人物${id}`, summary: '人物背景',
    payload: {}, status: 'candidate', lifecycle: 'active', proposed_by_agent: null, proposed_in_run: null,
    canon_since_chapter: null, tags: [], created_at: null, updated_at: null,
    allowed_transitions: ['canon', 'plan'], affects_generation: false, ...overrides };
}

function batch(projectId = 'p1'): SettingImportSession {
  return { session_id: 'batch-1', project_id: projectId, title: '人物档案', source_format: 'md', char_count: 100,
    target_asset_type: null, status: 'done', target_chars: 3000, hard_chars: 6000,
    chunks: [{ chunk_id: 'ch1', seq: 0, heading_path: [], char_count: 100, was_force_split: false,
      status: 'done', created_count: 1, created_asset_ids: ['batch-asset'], skipped_count: 0, error: null, open_questions: [] }],
    created_total: 1, skipped_total: 0, pending_count: 0, failed_count: 0, created_at: '', updated_at: '', message: '完成' };
}

beforeEach(() => {
  vi.mocked(fetchPendingAssetProposals).mockReset().mockResolvedValue([asset('manual'), asset('batch-asset')]);
  vi.mocked(acceptAssetProposal).mockReset().mockResolvedValue(asset('manual', { status: 'canon' }));
  vi.mocked(rejectAssetProposal).mockReset().mockResolvedValue(asset('manual', { lifecycle: 'rejected' }));
  vi.mocked(fetchSettingImport).mockReset().mockResolvedValue(batch());
});

describe('项目级设定候选确认', () => {
  it('手工候选按 asset_id 定位，不依赖当前章节，确认后清单进入完成态', async () => {
    const changed = vi.fn();
    render(<AssetProposalsPanel projectId="p1" target={{ assetId: 'manual' }} onChanged={changed} />);
    await screen.findByText('设定详情：人物manual');
    expect(screen.queryByText('人物batch-asset')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '确认正式设定' }));
    expect(acceptAssetProposal).toHaveBeenCalledWith('manual', { targetStatus: 'canon' });
    expect(await screen.findByText('当前范围没有待确认设定')).toBeTruthy();
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it('导入批次只展示持久化的产出编号，不能混入其他手工候选', async () => {
    render(<AssetProposalsPanel projectId="p1" target={{ importSessionId: 'batch-1' }} onChanged={vi.fn()} />);
    await screen.findByText('设定详情：人物batch-asset');
    expect(screen.queryByText('人物manual')).toBeNull();
    expect(fetchSettingImport).toHaveBeenCalledWith('batch-1');
  });

  it('跨作品批次拒绝展示，不降级为当前作品全部候选', async () => {
    vi.mocked(fetchSettingImport).mockResolvedValue(batch('other'));
    render(<AssetProposalsPanel projectId="p1" target={{ importSessionId: 'batch-1' }} onChanged={vi.fn()} />);
    await screen.findByText(/这次导入属于另一部作品/);
    expect(screen.queryByRole('button', { name: '确认正式设定' })).toBeNull();
  });

  it('拒绝需填写原因，失败时保留对象和输入以便重试', async () => {
    vi.mocked(rejectAssetProposal).mockRejectedValueOnce(new Error('暂时无法保存'));
    render(<AssetProposalsPanel projectId="p1" target={{ assetId: 'manual' }} onChanged={vi.fn()} />);
    await userEvent.click(await screen.findByRole('button', { name: '拒绝这条设定' }));
    expect(rejectAssetProposal).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('请写明拒绝原因');
    await userEvent.type(screen.getByLabelText('处理原因（拒绝时必填）'), '与已确认设定冲突');
    await userEvent.click(screen.getByRole('button', { name: '拒绝这条设定' }));
    expect((await screen.findByRole('alert')).textContent).toContain('暂时无法保存');
    expect((screen.getByLabelText('处理原因（拒绝时必填）') as HTMLTextAreaElement).value).toBe('与已确认设定冲突');
    expect(screen.getByText('设定详情：人物manual')).toBeTruthy();
  });

  it('修改候选不隐式确认，仍须明确选择正式或计划', async () => {
    render(<AssetProposalsPanel projectId="p1" target={{ assetId: 'manual' }} onChanged={vi.fn()} />);
    await userEvent.click(await screen.findByRole('button', { name: '修改后确认' }));
    await userEvent.click(screen.getByRole('button', { name: '保存候选修改' }));
    await screen.findByText('设定详情：修正后的角色');
    expect(acceptAssetProposal).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '接受为计划' }));
    expect(acceptAssetProposal).toHaveBeenCalledWith('manual', { targetStatus: 'plan' });
  });

  it('参考素材不能被确认为作品事实', async () => {
    vi.mocked(fetchPendingAssetProposals).mockResolvedValue([asset('ref', { asset_type: 'reference' })]);
    render(<AssetProposalsPanel projectId="p1" onChanged={vi.fn()} />);
    await screen.findByText('设定详情：人物ref');
    expect(screen.queryByRole('button', { name: '确认正式设定' })).toBeNull();
    expect(screen.getByRole('button', { name: '接受为计划' })).toBeTruthy();
  });

  it('请求完成前重复点击只处理一次', async () => {
    let resolve!: (asset: AssetView) => void;
    vi.mocked(acceptAssetProposal).mockImplementation(() => new Promise(done => { resolve = done; }));
    render(<AssetProposalsPanel projectId="p1" target={{ assetId: 'manual' }} onChanged={vi.fn()} />);
    const button = await screen.findByRole('button', { name: '确认正式设定' });
    fireEvent.click(button); fireEvent.click(button);
    expect(acceptAssetProposal).toHaveBeenCalledTimes(1);
    await act(async () => { resolve(asset('manual', { status: 'canon' })); });
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认正式设定' })).toBeNull());
  });
});
