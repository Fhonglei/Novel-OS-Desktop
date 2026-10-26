/**
 * 大纲列表测试（自 layouts/LeftSidebar.test.tsx 迁入）。
 *
 * 迁出理由同 `AssetList.test.tsx`：断言原先挂在已无处渲染的 `LeftSidebar` 上，
 * 而被测组件仍在用（设定覆盖层的「大纲」一项）。
 *
 * ## 这里守的是「大纲不走资产列表」
 *
 * 另外七类都是 `bible_assets` 的一种 `asset_type`，形态一致，共用 `AssetList`。
 * 大纲有自己的三级层次（卷纲 / 近纲 / 单章纲）与投影表，后端返回的是按层级
 * 分好的 `by_level`。硬套资产列表会把层次拍平，而层次正是大纲最主要的信息——
 * 「这是卷级目标」和「这是第 12 章要写什么」完全不是一回事。
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { OutlineList } from '@/features/browser/OutlineList';
import { fetchAssets, fetchOutline } from '@/services/inspectorClient';
import { loadVolumeTree } from '@/services/novelClient';
import type { OutlineProjection, OutlineQueryResponse } from '@/types/inspector';
import type { ChapterSummary, VolumeWithChapters } from '@/types/novel';

vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: vi.fn(),
  fetchOutline: vi.fn(),
}));
vi.mock('@/services/novelClient', () => ({ loadVolumeTree: vi.fn() }));

const mockedFetchOutline = vi.mocked(fetchOutline);
const mockedFetchAssets = vi.mocked(fetchAssets);

beforeEach(() => {
  mockedFetchOutline.mockReset();
  mockedFetchAssets.mockReset();
  vi.mocked(loadVolumeTree).mockReset().mockResolvedValue([]);
});

function chapterStub(number: number, volumeId = 'vol-1'): ChapterSummary {
  return {
    chapter_id: `chapter-${number}`, volume_id: volumeId, chapter_number: number,
    title: `情节 ${number}`, status: 'draft', word_count: 0, has_draft: false,
  };
}

function volumeTree(): VolumeWithChapters[] {
  return [
    { volume: { project_id: 'proj-1', volume_id: 'vol-1', volume_number: 1, title: '启程', chapter_count: 2 },
      chapters: [chapterStub(1), chapterStub(2)] },
    { volume: { project_id: 'proj-1', volume_id: 'vol-2', volume_number: 2, title: '归途', chapter_count: 1 },
      chapters: [chapterStub(3, 'vol-2')] },
  ];
}

function outlineResponse(item: Partial<OutlineProjection> = {}): OutlineQueryResponse {
  const outline = {
    outline_id: 'outline-1', level: 'chapter', status: 'plan', covers_from: 2, covers_to: 2,
    content: '主角沿河寻找失落的城门。', payload: JSON.stringify({ name: '沿河寻城' }), ...item,
  };
  return { project_id: 'proj-1', outlines: [outline], by_level: { [outline.level]: [outline] }, message: '' };
}

describe('大纲搜索与失败重试', () => {
  it('按实际资产 ID 定位同名大纲，并展开对应正文', async () => {
    const first = { outline_id: 'outline-a', asset_id: 'asset-a', level: 'volume', status: 'plan',
      title: '航海卷纲', summary: '卷级摘要', content: '第一卷的实际内容。' };
    const second = { ...first, outline_id: 'outline-b', asset_id: 'asset-b', content: '第二卷的实际内容。' };
    mockedFetchOutline.mockResolvedValue({ project_id: 'proj-1', outlines: [first, second], by_level: { volume: [first, second] }, message: '' });
    const view = render(<OutlineList projectId="proj-1" initialAssetId="asset-b" />);
    await screen.findByText('第二卷的实际内容。');
    const target = view.container.querySelector('[data-asset-id="asset-b"]');
    expect(target?.getAttribute('aria-current')).toBe('true');
    expect(target?.querySelector<HTMLDetailsElement>('.outline-content')?.open).toBe(true);
    expect(view.container.querySelector('[data-asset-id="asset-a"]')?.querySelector<HTMLDetailsElement>('.outline-content')?.open).toBe(false);
    view.rerender(<OutlineList projectId="proj-1" initialAssetId="asset-a" />);
    expect(view.container.querySelector('[data-asset-id="asset-a"]')?.getAttribute('aria-current')).toBe('true');
    expect(view.container.querySelector('[data-asset-id="asset-a"]')?.querySelector<HTMLDetailsElement>('.outline-content')?.open).toBe(true);
  });

  it('按摘要和章节范围匹配，保留原有层级', async () => {
    mockedFetchOutline.mockResolvedValue({ project_id: 'proj-1', outlines: [], message: '', by_level: {
      volume: [{ outline_id: 'v1', level: 'volume', status: 'plan', title: '卷一', summary: '寻找旧城', chapter_from: 1, chapter_to: 10 }],
      chapter: [{ outline_id: 'c1', level: 'chapter', status: 'canon', title: '湖畔相遇', summary: '相认', chapter_from: 12, chapter_to: 12 }],
    } });
    const view = render(<OutlineList projectId="proj-1" query="旧城" />);
    await screen.findByText('卷一');
    expect(screen.queryByText('湖畔相遇')).toBeNull();
    expect(screen.getByText('卷纲（1）')).toBeTruthy();
    view.rerender(<OutlineList projectId="proj-1" query="12" />);
    expect(screen.getByText('湖畔相遇')).toBeTruthy();
    expect(screen.queryByText('卷一')).toBeNull();
    expect(mockedFetchOutline).toHaveBeenCalledTimes(1);
  });

  it('读取失败可以重试，恢复后显示真实内容', async () => {
    mockedFetchOutline.mockRejectedValueOnce(new Error('暂时无法读取'))
      .mockResolvedValueOnce({ project_id: 'proj-1', outlines: [], by_level: {}, message: '确实没有大纲' });
    render(<OutlineList projectId="proj-1" />);
    await userEvent.click(await screen.findByRole('button', { name: '重试' }));
    expect(await screen.findByText('确实没有大纲')).toBeTruthy();
  });
});

describe('大纲走独立接口与三级层次', () => {
  it('按项目取大纲，不按资产类型取数', async () => {
    mockedFetchOutline.mockResolvedValue({
      project_id: 'proj-1', outlines: [], by_level: {},
      message: '还没有已确认的大纲。',
    });
    render(<OutlineList projectId="proj-1" />);

    await waitFor(() => expect(mockedFetchOutline).toHaveBeenCalledWith('proj-1'));
    // 关键的反向断言：不能悄悄退化成 fetchAssets(projectId, 'outline')。
    expect(mockedFetchAssets).not.toHaveBeenCalled();
  });

  it('三级各自成组显示，层次不被拍平', async () => {
    mockedFetchOutline.mockResolvedValue({
      project_id: 'proj-1',
      outlines: [],
      by_level: {
        volume: [{
          outline_id: 'o1', level: 'volume', status: 'canon',
          title: '第一卷：出山', summary: '主角离开宗门',
          chapter_from: 1, chapter_to: 40,
        }],
        // 标题刻意不写成「第 12 章」：那会和区间文案撞成两个同名节点，
        // 于是断言到底命中的是标题还是区间就说不清了。
        chapter: [{
          outline_id: 'o3', level: 'chapter', status: 'canon',
          title: '初见', summary: '遇见女主',
          chapter_from: 12, chapter_to: 12,
        }],
      },
      message: '共 2 条已确认大纲。',
    });
    render(<OutlineList projectId="proj-1" />);

    // 三级的组标题都要在，含条数为 0 的那一级——用户要看出「近纲还没写」。
    expect(await screen.findByText('卷纲（1）')).toBeTruthy();
    expect(screen.getByText('近纲（0）')).toBeTruthy();
    expect(screen.getByText('单章纲（1）')).toBeTruthy();

    // 章节区间要区分「一章」与「一段」：单章纲写「第 12 章」，卷纲写区间。
    expect(screen.getByText('第 1-40 章')).toBeTruthy();
    expect(screen.getByText('初见')).toBeTruthy();
    expect(screen.getByText('第 12 章')).toBeTruthy();
  });

  it('空大纲直接用后端那句话，不自己拼「暂无数据」', async () => {
    // 后端的 message 已经说清了「没有符合条件的大纲，可以先生成并确认」，
    // 自己拼一句会把原因丢掉，而原因决定用户下一步做什么。
    mockedFetchOutline.mockResolvedValue({
      project_id: 'proj-1', outlines: [], by_level: {},
      message: '没有符合当前筛选条件的已确认大纲。',
    });
    render(<OutlineList projectId="proj-1" />);

    expect(await screen.findByText('没有符合当前筛选条件的已确认大纲。')).toBeTruthy();
  });

  it('未选项目时提示先选项目，且不发请求', () => {
    render(<OutlineList projectId="" />);
    expect(screen.getByText('请先在顶栏选择项目。')).toBeTruthy();
    expect(mockedFetchOutline).not.toHaveBeenCalled();
  });

  it('读取失败时说明失败，不显示成「还没有大纲」', async () => {
    mockedFetchOutline.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<OutlineList projectId="proj-1" />);

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    expect(screen.queryByText(/还没有已确认的大纲/)).toBeNull();
  });
});

describe('大纲到对应章节', () => {
  beforeEach(() => {
    mockedFetchOutline.mockResolvedValue(outlineResponse());
    vi.mocked(loadVolumeTree).mockResolvedValue(volumeTree());
  });

  it('按真实投影字段展示标题、正文与范围，正文参与搜索', async () => {
    render(<OutlineList projectId="proj-1" query="城门" />);
    expect(await screen.findByText('沿河寻城')).toBeTruthy();
    expect(screen.getByText('第 2 章')).toBeTruthy();
    await userEvent.click(screen.getByText('查看大纲正文'));
    expect(screen.getByText('主角沿河寻找失落的城门。')).toBeTruthy();
  });

  it('单章纲通过真实章节 ID 打开章节和生成入口', async () => {
    const onOpenChapter = vi.fn(async () => {});
    render(<OutlineList projectId="proj-1" onOpenChapter={onOpenChapter} />);
    await userEvent.click(await screen.findByRole('button', { name: '打开章节' }));
    expect(onOpenChapter).toHaveBeenLastCalledWith({ projectId: 'proj-1', chapterId: 'chapter-2', destination: 'manuscript' });
    await userEvent.click(screen.getByRole('button', { name: '生成本章' }));
    expect(onOpenChapter).toHaveBeenLastCalledWith({ projectId: 'proj-1', chapterId: 'chapter-2', destination: 'wizard' });
  });

  it('近纲跨卷覆盖多章，选择前不默认跳第一章，选择后准确携带目标', async () => {
    mockedFetchOutline.mockResolvedValue(outlineResponse({ level: 'near_term', covers_from: 2, covers_to: 3 }));
    const onOpenChapter = vi.fn(async () => {});
    render(<OutlineList projectId="proj-1" onOpenChapter={onOpenChapter} />);
    const select = await screen.findByRole('combobox', { name: '沿河寻城的对应章节' });
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '打开章节' }).disabled).toBe(true);
    expect(screen.queryByRole('option', { name: /第 1 章/ })).toBeNull();
    await userEvent.selectOptions(select, 'chapter-3');
    await userEvent.click(screen.getByRole('button', { name: '生成本章' }));
    expect(onOpenChapter).toHaveBeenCalledWith({ projectId: 'proj-1', chapterId: 'chapter-3', destination: 'wizard' });
  });

  it('卷纲按 payload 中的卷号限定范围，只有一章也要求明确选择', async () => {
    mockedFetchOutline.mockResolvedValue(outlineResponse({
      level: 'volume', covers_from: null, covers_to: null,
      payload: JSON.stringify({ name: '归途计划', volume_number: 2 }),
    }));
    render(<OutlineList projectId="proj-1" onOpenChapter={vi.fn(async () => {})} />);
    await screen.findByRole('combobox', { name: '归途计划的对应章节' });
    expect(screen.queryByRole('option', { name: /第 1 卷/ })).toBeNull();
    expect(screen.getByRole('option', { name: /第 2 卷 · 第 3 章/ })).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '生成本章' }).disabled).toBe(true);
  });

  it('显式关联章节不可用时不改按同名或同号猜测其他章节', async () => {
    mockedFetchOutline.mockResolvedValue(outlineResponse({ chapter_id: 'removed-chapter' }));
    const onOpenChapter = vi.fn(async () => {});
    render(<OutlineList projectId="proj-1" onOpenChapter={onOpenChapter} />);
    expect(await screen.findByText(/对应章节暂不可用/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '生成本章' })).toBeNull();
    expect(onOpenChapter).not.toHaveBeenCalled();
  });

  it('不完整范围不会映射到全项目；没有已建章节时给出可恢复的说明', async () => {
    mockedFetchOutline.mockResolvedValue(outlineResponse({ covers_to: null }));
    const view = render(<OutlineList projectId="proj-1" onOpenChapter={vi.fn(async () => {})} />);
    expect(await screen.findByText('这条大纲尚未关联明确的章节范围。')).toBeTruthy();
    mockedFetchOutline.mockResolvedValue(outlineResponse({ covers_from: 12, covers_to: 12 }));
    view.rerender(<OutlineList projectId="proj-1" reloadToken={1} onOpenChapter={vi.fn(async () => {})} />);
    expect(await screen.findByText(/对应章节暂不可用/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '打开章节' })).toBeNull();
  });

  it('章节目录失败保留大纲，允许重试，并拒绝其他项目的卷', async () => {
    vi.mocked(loadVolumeTree).mockRejectedValueOnce(new Error('目录暂时不可用'))
      .mockResolvedValueOnce(volumeTree().map(node => ({ ...node, volume: { ...node.volume, project_id: 'other-project' } })))
      .mockResolvedValueOnce(volumeTree());
    render(<OutlineList projectId="proj-1" onOpenChapter={vi.fn(async () => {})} />);
    await screen.findByText('沿河寻城');
    await userEvent.click(await screen.findByRole('button', { name: '重试章节目录' }));
    expect(await screen.findByText(/章节目录的项目归属不一致/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '打开章节' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '重试章节目录' }));
    expect(await screen.findByRole('button', { name: '打开章节' })).toBeTruthy();
  });

  it('保存失败显示在原条目，等待期间不重复发起跳转，失败后可重试', async () => {
    let reject!: (reason: Error) => void;
    const pending = new Promise<void>((_, rejectPromise) => { reject = rejectPromise; });
    const onOpenChapter = vi.fn().mockReturnValueOnce(pending).mockResolvedValue(undefined);
    render(<OutlineList projectId="proj-1" onOpenChapter={onOpenChapter} />);
    await userEvent.click(await screen.findByRole('button', { name: '生成本章' }));
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '打开章节' }).disabled).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: '正在打开……' }));
    expect(onOpenChapter).toHaveBeenCalledTimes(1);
    await act(async () => { reject(new Error('草稿未保存成功')); });
    expect((await screen.findByRole('alert')).textContent).toContain('草稿未保存成功');
    await userEvent.click(screen.getByRole('button', { name: '生成本章' }));
    expect(onOpenChapter).toHaveBeenCalledTimes(2);
  });

  it('切项目后旧响应不能重新显示旧条目或建立导航', async () => {
    let finish!: (value: OutlineQueryResponse) => void;
    mockedFetchOutline.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce({ project_id: 'proj-2', outlines: [], by_level: {}, message: '新项目还没有大纲' });
    const onOpenChapter = vi.fn(async () => {});
    const view = render(<OutlineList projectId="proj-1" onOpenChapter={onOpenChapter} />);
    view.rerender(<OutlineList projectId="proj-2" onOpenChapter={onOpenChapter} />);
    await screen.findByText('新项目还没有大纲');
    await act(async () => { finish(outlineResponse()); });
    expect(screen.queryByText('沿河寻城')).toBeNull();
    expect(screen.queryByRole('button', { name: '打开章节' })).toBeNull();
  });
});
