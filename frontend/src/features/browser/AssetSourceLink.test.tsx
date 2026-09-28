import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AssetSourceLink } from './AssetSourceLink';
import { loadVolumeTree } from '@/services/novelClient';
import type { AssetView } from '@/types/inspector';
import type { VolumeWithChapters } from '@/types/novel';

vi.mock('@/services/novelClient', () => ({ loadVolumeTree: vi.fn() }));
const asset: AssetView = { asset_id: 'a1', project_id: 'p1', asset_type: 'foreshadow', name: '铜印', summary: null,
  payload: { planted_in_chapter: 2, hint_description: '铜印有一道裂纹。' }, status: 'canon', lifecycle: 'active',
  proposed_by_agent: null, proposed_in_run: null, canon_since_chapter: 1, tags: [], created_at: null, updated_at: null,
  allowed_transitions: [], affects_generation: true };
const tree = [{ volume: { project_id: 'p1', volume_id: 'v1' }, chapters: [{ chapter_id: 'c2', chapter_number: 2, volume_id: 'v1' }] }] as VolumeWithChapters[];
beforeEach(() => { vi.mocked(loadVolumeTree).mockReset(); });
describe('设定来源跳转', () => {
  it('携带真实章节与原文片段，不把章节号当作 ID', async () => {
    vi.mocked(loadVolumeTree).mockResolvedValue(tree); const open = vi.fn().mockResolvedValue(undefined);
    render(<AssetSourceLink asset={asset} onOpenChapter={open} />);
    await userEvent.setup().click(screen.getByRole('button', { name: '跳到埋设原文' }));
    await waitFor(() => expect(open).toHaveBeenCalledWith({ projectId: 'p1', chapterId: 'c2', destination: 'manuscript', excerpt: '铜印有一道裂纹。' }));
  });
  it('跨项目目录不会被借来定位', async () => {
    vi.mocked(loadVolumeTree).mockResolvedValue([{ ...tree[0]!, volume: { ...tree[0]!.volume, project_id: 'p2' } }]);
    const open = vi.fn(); render(<AssetSourceLink asset={asset} onOpenChapter={open} />);
    await userEvent.setup().click(screen.getByRole('button', { name: '跳到埋设原文' }));
    expect((await screen.findByRole('alert')).textContent).toContain('找不到唯一的来源章节'); expect(open).not.toHaveBeenCalled();
  });
  it('重复章号不猜目标，读取失败后可以原地重试', async () => {
    const duplicated = [{ ...tree[0]!, chapters: [...tree[0]!.chapters, { ...tree[0]!.chapters[0]!, chapter_id: 'ambiguous' }] }];
    vi.mocked(loadVolumeTree).mockResolvedValueOnce(duplicated).mockResolvedValueOnce(tree);
    const open = vi.fn().mockResolvedValue(undefined); render(<AssetSourceLink asset={asset} onOpenChapter={open} />);
    const user = userEvent.setup(); await user.click(screen.getByRole('button', { name: '跳到埋设原文' }));
    expect((await screen.findByRole('alert')).textContent).toContain('唯一'); expect(open).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '跳到埋设原文' })); await waitFor(() => expect(open).toHaveBeenCalledTimes(1));
  });
  it('切换设定后丢弃上一条迟到的目录响应', async () => {
    let resolve!: (value: VolumeWithChapters[]) => void;
    vi.mocked(loadVolumeTree).mockReturnValue(new Promise(done => { resolve = done; }));
    const open = vi.fn(); const view = render(<AssetSourceLink asset={asset} onOpenChapter={open} />);
    await userEvent.setup().click(screen.getByRole('button', { name: '跳到埋设原文' }));
    view.rerender(<AssetSourceLink asset={{ ...asset, asset_id: 'a2' }} onOpenChapter={open} />);
    resolve(tree); await waitFor(() => expect((screen.getByRole('button', { name: '跳到埋设原文' }) as HTMLButtonElement).disabled).toBe(false)); expect(open).not.toHaveBeenCalled();
  });
});
