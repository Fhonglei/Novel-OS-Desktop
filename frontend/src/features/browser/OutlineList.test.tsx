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

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { OutlineList } from '@/features/browser/OutlineList';
import { fetchAssets, fetchOutline } from '@/services/inspectorClient';

vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: vi.fn(),
  fetchOutline: vi.fn(),
}));

const mockedFetchOutline = vi.mocked(fetchOutline);
const mockedFetchAssets = vi.mocked(fetchAssets);

beforeEach(() => {
  mockedFetchOutline.mockReset();
  mockedFetchAssets.mockReset();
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
