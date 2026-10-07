import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ReviewDock } from './ReviewDock';
import { callSidecar } from '@/services/sidecarClient';

// 保留真实的四个面板、加载钩子与 inspectorClient，仅在 HTTP 传输边界提供隔离数据。
vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn(), downloadFile: vi.fn() }));
vi.mock('@/features/chapter/ChapterContextProvider', () => ({ useChapterContext: () => ({
  displayChapterId: 'c1', activeChapterId: 'c1', context: null,
  prepareToLeave: async () => true, open: async () => true,
}) }));

let version = 1;
const paths = ['findings', 'review', 'ai-style', 'finding-matrix'];
function response(path: string, current = version): unknown {
  const tag = `版本${current}`;
  const reviewed = current !== 3;
  const items = current === 1 ? [{ finding_id: 'old', job_id: 'job', chapter_id: 'c1', source_agent: 'reviewer_editor',
    category: 'style', severity: 'major', finding_kind: 'defect', span_start: null, span_end: null,
    description: '旧稿重复表达', evidence: null, suggestion: null, auto_fixable: true, resolved: false,
    revision_round: 0, created_at: '2026-10-07', source_draft_hash: 'a'.repeat(64) }] : [];
  const base = { chapter_id: 'c1', current_draft_reviewed: reviewed };
  switch (path.split('?')[0]?.split('/').at(-1)) {
    case 'findings': return { ...base, items, by_severity: { major: items.length }, by_category: { style: items.length }, has_any_run: true, message: `意见-${tag}` };
    case 'review': return { ...base, perspectives: [{ agent_id: 'comprehensive_review', label: '综合审稿', has_run: true, items }], message: `审稿-${tag}` };
    case 'ai-style': return { ...base, items, auto_fixable_count: items.length, slot_bound: false, message: `规则-${tag}` };
    case 'finding-matrix': return { ...base, cells: [], severities: ['blocker', 'major', 'minor'], categories: ['style'],
      category_status: [{ category: 'style', checked: reviewed, reason: reviewed ? null : '当前稿待审' }], has_any_run: true, message: `矩阵-${tag}` };
    default: throw new Error(`未预期的接口：${path}`);
  }
}
function dock(tick: number) { return <ReviewDock projectId="p1" onOpenCanon={() => {}} refreshKey={tick} />; }
function openAll() {
  for (const name of ['审稿来源与历史视角', '文风规则与统计', '状态矩阵']) {
    fireEvent.click(screen.getByRole('button', { name }));
  }
}
async function expectVersion(value: number) {
  for (const label of ['意见', '审稿', '规则', '矩阵']) await screen.findByText(`${label}-版本${value}`);
}
beforeEach(() => {
  vi.clearAllMocks(); version = 1;
  vi.mocked(callSidecar).mockImplementation(async path => response(path) as never);
});

describe('同章展开的审阅面板同步刷新', () => {
  it('重审零意见和接受补丁后的稿件变化都刷新四面板，历史成功不盖当前稿已审章', async () => {
    const view = render(dock(0)); openAll(); await expectVersion(1);
    version = 2; view.rerender(dock(1)); await expectVersion(2);
    expect(screen.queryByText('旧稿重复表达')).toBeNull();
    expect(screen.queryByText('通过', { exact: true })).toBeNull();
    version = 3; view.rerender(dock(2)); await expectVersion(3);
    expect(screen.getByText('尚未审校，不代表已经通过。')).toBeTruthy();
    expect(screen.getAllByText(/当前保存稿尚未完成审稿/)).toHaveLength(3);
    for (const path of paths) expect(vi.mocked(callSidecar).mock.calls.filter(([url]) => url.endsWith(`/${path}`)).length).toBeGreaterThanOrEqual(3);
    expect(vi.mocked(callSidecar).mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true);
  });

  it('意见抽屉折叠时仍更新摘要，刷新失败不会继续展示旧计数', async () => {
    const view = render(dock(0)); await screen.findByText('意见-版本1');
    fireEvent.click(screen.getByRole('button', { name: /本章审校意见/ }));
    version = 2; view.rerender(dock(1));
    await screen.findByText('0 条待处理意见 · 0 条阻塞');
    vi.mocked(callSidecar).mockRejectedValue(new Error('隔离网络故障'));
    view.rerender(dock(2));
    await waitFor(() => expect(screen.queryByText('0 条待处理意见 · 0 条阻塞')).toBeNull());
    await screen.findByText('本章审阅状态读取失败，请展开本章审校意见重试。');
    fireEvent.click(screen.getByRole('button', { name: /本章审校意见/ }));
    await screen.findByText('隔离网络故障');
    expect(screen.queryByText('意见-版本2')).toBeNull();
  });

  it('旧一轮响应迟到不会覆盖新一轮的四个面板', async () => {
    const pending: Array<() => void> = [];
    vi.mocked(callSidecar).mockImplementation(path => new Promise(resolve => { pending.push(() => resolve(response(path, 1) as never)); }));
    const view = render(dock(0)); openAll();
    await waitFor(() => expect(pending.length).toBeGreaterThanOrEqual(5));
    version = 2;
    vi.mocked(callSidecar).mockImplementation(async path => response(path) as never);
    view.rerender(dock(1)); await expectVersion(2);
    await act(async () => { pending.forEach(resolve => resolve()); });
    expect(screen.queryByText(/版本1/)).toBeNull();
    await expectVersion(2);
  });
});
