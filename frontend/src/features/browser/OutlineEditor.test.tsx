import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { OutlineEditor } from './OutlineEditor';
import { fetchAsset, fetchOutline } from '@/services/inspectorClient';
import { confirmAction, rejectAction } from '@/services/chatClient';
import { applyOutlineEdit, proposeOutlineEdit, type OutlineDraft } from '@/services/outlineClient';
import type { AssetView, OutlineProjection } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({ fetchAsset: vi.fn(), fetchOutline: vi.fn() }));
vi.mock('@/services/chatClient', () => ({ confirmAction: vi.fn(), rejectAction: vi.fn() }));
vi.mock('@/services/outlineClient', async importOriginal => ({ ...await importOriginal<typeof import('@/services/outlineClient')>(), proposeOutlineEdit: vi.fn(), applyOutlineEdit: vi.fn() }));
const draft: OutlineDraft = { level: 'near_term', name: '渡口近纲', content: '原来的计划', covers_from: 1, covers_to: 2,
  volume_id: 'v1', volume_number: 1, beats: ['保留这个节拍'], narrative_lines: [{ line_asset_id: 'line1', role: 'setup' }] };
const item: OutlineProjection = { asset_id: 'outline1', outline_id: 'projection1', revision: 1, status: 'plan',
  level: 'near_term', covers_from: 1, covers_to: 2, content: draft.content, payload: { ...draft, revision: 1 } };
const asset: AssetView = { asset_id: 'outline1', project_id: 'p1', asset_type: 'outline', name: draft.name, summary: null,
  payload: { ...draft, revision: 1 }, status: 'plan', lifecycle: 'active', proposed_by_agent: null, proposed_in_run: null,
  canon_since_chapter: null, tags: [], created_at: null, updated_at: null, allowed_transitions: [], affects_generation: true };
beforeEach(() => {
  vi.resetAllMocks(); sessionStorage.clear();
  vi.mocked(fetchAsset).mockResolvedValue(asset);
  vi.mocked(fetchOutline).mockResolvedValue({ project_id: 'p1', outlines: [item], by_level: {}, message: '' });
  vi.mocked(confirmAction).mockResolvedValue({ ok: true, status: 'confirmed' });
  vi.mocked(rejectAction).mockResolvedValue({ ok: true, status: 'rejected' });
  vi.mocked(proposeOutlineEdit).mockImplementation(async (_assetId, next, revision) => ({
    request_id: 'request1', status: 'pending', summary: '更新渡口近纲', patch: { request_id: 'request1', project_id: 'p1',
      items: [{ asset_id: 'outline1', expected_revision: revision, operation: 'update', draft: next }] },
  }));
  vi.mocked(applyOutlineEdit).mockResolvedValue({ request_id: 'request1', asset_ids: ['outline1'], message: '已应用' });
});
async function prepare() {
  const user = userEvent.setup();
  await user.clear(screen.getByRole('textbox', { name: '大纲正文' }));
  await user.type(screen.getByRole('textbox', { name: '大纲正文' }), '修改后的计划');
  await user.type(screen.getByRole('textbox', { name: '修改原因' }), '补齐人物动机');
  await user.click(screen.getByRole('button', { name: '保存为待确认变更' }));
  await screen.findByRole('button', { name: '确认并应用大纲变更' });return user;
}
it('保存只生成待确认提案，并完整保留范围、节拍和叙事线关联', async () => {
  render(<OutlineEditor projectId="p1" item={item} onApplied={vi.fn()} onClose={vi.fn()} />);
  await prepare();
  expect(proposeOutlineEdit).toHaveBeenCalledWith('outline1', { ...draft, content: '修改后的计划' }, 1, '补齐人物动机');
  expect(confirmAction).not.toHaveBeenCalled();expect(applyOutlineEdit).not.toHaveBeenCalled();
});
it('明确确认后按顺序应用，应用失败重试不重复批准', async () => {
  const order: string[] = [];
  vi.mocked(confirmAction).mockImplementation(async () => { order.push('confirm');return { ok: true, status: 'confirmed' }; });
  vi.mocked(applyOutlineEdit).mockImplementationOnce(async () => { order.push('apply');throw new Error('暂时无法写入'); })
    .mockImplementationOnce(async () => { order.push('retry');return { request_id: 'request1', asset_ids: ['outline1'], message: '已应用' }; });
  const done = vi.fn();render(<OutlineEditor projectId="p1" item={item} onApplied={done} onClose={vi.fn()} />);
  const user = await prepare();await user.click(screen.getByRole('button', { name: '确认并应用大纲变更' }));
  expect((await screen.findByRole('alert')).textContent).toContain('暂时无法写入');expect(done).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '确认并应用大纲变更' }));await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(order).toEqual(['confirm', 'apply', 'retry']);expect(sessionStorage.getItem('novel-os.outline-edit:p1:outline1')).toBeNull();
});
it('关闭重开会恢复待确认的编辑草稿与原版本', async () => {
  const view = render(<OutlineEditor projectId="p1" item={item} onApplied={vi.fn()} onClose={vi.fn()} />);
  await prepare();view.unmount();render(<OutlineEditor projectId="p1" item={item} onApplied={vi.fn()} onClose={vi.fn()} />);
  expect((screen.getByRole('textbox', { name: '大纲正文' }) as HTMLTextAreaElement).value).toBe('修改后的计划');
  expect(screen.getByRole('button', { name: '确认并应用大纲变更' })).toBeTruthy();expect(proposeOutlineEdit).toHaveBeenCalledTimes(1);
});
it('跨项目大纲不允许保存或确认', async () => {
  vi.mocked(fetchAsset).mockResolvedValue({ ...asset, project_id: 'p2' });
  render(<OutlineEditor projectId="p1" item={item} onApplied={vi.fn()} onClose={vi.fn()} />);
  expect((await screen.findByRole('alert')).textContent).toContain('不属于当前作品');
  expect((screen.getByRole('button', { name: '保存为待确认变更' }) as HTMLButtonElement).disabled).toBe(true);
  expect(proposeOutlineEdit).not.toHaveBeenCalled();expect(confirmAction).not.toHaveBeenCalled();
});
it('过期缓存不自动套用新版号，损坏的单据不会导致页面崩溃', async () => {
  sessionStorage.setItem('novel-os.outline-edit:p1:outline1', JSON.stringify({ name: draft.name, content: '旧草稿', reason: '旧原因', revision: 0, proposal: { broken: true } }));
  render(<OutlineEditor projectId="p1" item={item} onApplied={vi.fn()} onClose={vi.fn()} />);
  await screen.findByText(/服务端已更新到第 1 版/);
  expect((screen.getByRole('textbox', { name: '大纲正文' }) as HTMLTextAreaElement).value).toBe('旧草稿');
  expect((screen.getByRole('button', { name: '保存为待确认变更' }) as HTMLButtonElement).disabled).toBe(true);
});
it('应用回执丢失，仅同一请求的新版投影可证明已经写入', async () => {
  vi.mocked(applyOutlineEdit).mockRejectedValue(new Error('回执丢失'));
  vi.mocked(fetchOutline).mockResolvedValue({ project_id: 'p1', outlines: [{ ...item, revision: 2, confirmed_request_id: 'request1' }], by_level: {}, message: '' });
  const done=vi.fn();render(<OutlineEditor projectId="p1" item={item} onApplied={done} onClose={vi.fn()} />);
  const user=await prepare();await user.click(screen.getByRole('button', { name: '确认并应用大纲变更' }));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
});
