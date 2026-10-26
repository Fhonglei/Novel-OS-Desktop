/**
 * 设定页三栏测试（交接文档阶段 2）。
 *
 * ## 这里守的四件事
 *
 * 1. **八类都能打开**。分类名到 `asset_type` 的配对写错不会报错，只会让那个
 *    分类永远显示「还没有数据」——而用户明明录入过。
 * 2. **待确认件数与正式条数分开显示**。合成一个总数之后用户看不出
 *    「有东西等我确认」，而候选设定被当成既有事实去写后续章节，正是
 *    最高原则 17 专门要防的缺陷。
 * 3. **切分类必须清掉右栏选中项**。不清的话右栏显示的是上一类里那条设定，
 *    而中栏列表已经换了——用户看到的是两个分类拼起来的画面。
 * 4. **相关知识必须写明「是资料不是设定」**，且不许出现编造的相关度。
 *    没有检索端点还画一个「92%」，是交接文档 3.3 明令禁止的那类假承诺。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { BibleOverlay } from '@/features/browser/BibleOverlay';
import { BIBLE_SECTIONS } from '@/features/browser/bibleSections';
import { searchBibleAssets } from '@/services/bibleClient';
import { fetchAsset, fetchAssetHistory, fetchAssets, fetchBibleSummary, fetchOutline } from '@/services/inspectorClient';
import { loadVolumeTree } from '@/services/novelClient';
import type { AssetTypeSummary, AssetView } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchAsset: vi.fn(),
  fetchAssets: vi.fn(),
  fetchBibleSummary: vi.fn(),
  fetchAssetHistory: vi.fn(),
  fetchOutline: vi.fn(),
  updateAssetPayload: vi.fn(),
  // AssetList 在伏笔与叙事线两类上会额外取逾期／停滞判定（规格 7.1、12.3）。
  // 工厂里漏声明会让这两类的用例抛「No export is defined」，而报错指向 AssetList
  // 的 effect，看着像分组逻辑坏了。
  fetchForeshadowReminders: vi.fn(async () => ({
    project_id: 'p1', current_chapter: 1, lookahead: 10,
    items: [], overdue_count: 0, message: '',
  })),
  fetchNarrativeLineStatus: vi.fn(async () => ({
    lines: [],
    health: { project_id: 'p1', current_chapter: 1, alerts: [], message: '' },
  })),
}));
vi.mock('@/services/bibleClient', () => ({ searchBibleAssets: vi.fn() }));
vi.mock('@/services/novelClient', async importOriginal => ({
  ...await importOriginal<typeof import('@/services/novelClient')>(), loadVolumeTree: vi.fn(),
}));

const mockedAsset = vi.mocked(fetchAsset);
const mockedAssets = vi.mocked(fetchAssets);
const mockedSummary = vi.mocked(fetchBibleSummary);
const mockedHistory = vi.mocked(fetchAssetHistory);
const mockedOutline = vi.mocked(fetchOutline);

beforeEach(() => {
  mockedAsset.mockReset();
  mockedAssets.mockReset();
  mockedSummary.mockReset();
  mockedHistory.mockReset();
  mockedOutline.mockReset();
  vi.mocked(loadVolumeTree).mockReset().mockResolvedValue([]);
  vi.mocked(searchBibleAssets).mockReset().mockResolvedValue([]);
  mockedAssets.mockResolvedValue([]);
  mockedSummary.mockResolvedValue([]);
  mockedHistory.mockResolvedValue([]);
  mockedOutline.mockResolvedValue({
    project_id: 'proj-1', outlines: [], by_level: {}, message: '本项目还没有已确认的大纲。',
  });
});

function summaryStub(overrides: Partial<AssetTypeSummary> & { asset_type: string }): AssetTypeSummary {
  return {
    label: overrides.asset_type,
    canon_count: 0,
    plan_count: 0,
    candidate_count: 0,
    ...overrides,
  };
}

function assetStub(overrides: Partial<AssetView> & { name: string }): AssetView {
  return {
    asset_id: `a-${overrides.name}`,
    project_id: 'proj-1',
    asset_type: 'character',
    summary: null,
    payload: {},
    status: 'canon',
    lifecycle: 'active',
    proposed_by_agent: null,
    proposed_in_run: null,
    canon_since_chapter: null,
    tags: [],
    created_at: null,
    updated_at: null,
    allowed_transitions: [],
    affects_generation: true,
    ...overrides,
  };
}

function renderOverlay(section = 'characters') {
  return render(<BibleOverlay projectId="proj-1" initialSectionId={section} />);
}

describe('八类导航', () => {
  it('没有独立分类的成果从全部设定定位，仍按真实类型和 ID 读取', async () => {
    mockedAsset.mockResolvedValue(assetStub({ name: '船舶吨位', asset_id: 'term-1', asset_type: 'term', payload: { definition: '核定载重能力。' } }));
    render(<BibleOverlay projectId="proj-1" initialSectionId="all" initialAssetType="term" initialAssetId="term-1" />);
    await screen.findByRole('heading', { name: '船舶吨位' });
    expect(mockedAsset).toHaveBeenCalledWith('term', 'term-1');
    expect((screen.getByLabelText('搜索范围') as HTMLSelectElement).value).toBe('all');
  });

  it('已打开设定时，新的大纲定位同时切换分类和选中目标', async () => {
    mockedAsset.mockResolvedValue(assetStub({ name: '航海卷纲', asset_id: 'outline-asset', asset_type: 'outline', status: 'plan' }));
    const outline = { outline_id: 'outline-1', asset_id: 'outline-asset', level: 'volume', status: 'plan',
      title: '航海卷纲', summary: '卷级摘要', content: '林舟在北港追查航线。' };
    mockedOutline.mockResolvedValue({ project_id: 'proj-1', outlines: [outline], by_level: { volume: [outline] }, message: '' });
    const view = render(<BibleOverlay projectId="proj-1" initialSectionId="characters" />);
    await waitFor(() => expect(mockedAssets).toHaveBeenCalledWith('proj-1', 'character'));
    view.rerender(<BibleOverlay projectId="proj-1" initialSectionId="outline" initialAssetId="outline-asset" />);
    await screen.findByText('林舟在北港追查航线。');
    expect(view.container.querySelector('.outline-item')?.getAttribute('aria-current')).toBe('true');
    expect(view.container.querySelector<HTMLDetailsElement>('.outline-content')?.open).toBe(true);
    expect(screen.getByRole('button', { name: '大纲' }).getAttribute('aria-current')).toBe('true');
  });

  it('大纲分类透传准确章节和生成落点，保留搜索入口', async () => {
    mockedOutline.mockResolvedValue({ project_id: 'proj-1', outlines: [], message: '', by_level: {
      chapter: [{ outline_id: 'o-3', level: 'chapter', status: 'plan', covers_from: 3, covers_to: 3,
        content: '追查旧城', payload: JSON.stringify({ name: '故地重逢' }) }],
    } });
    vi.mocked(loadVolumeTree).mockResolvedValue([{
      volume: { project_id: 'proj-1', volume_id: 'volume-1', volume_number: 1, title: '重逢', chapter_count: 1 },
      chapters: [{ chapter_id: 'chapter-3', volume_id: 'volume-1', chapter_number: 3, title: '旧城',
        status: 'draft', word_count: 0, has_draft: false }],
    }]);
    const onOpenChapter = vi.fn(async () => {});
    render(<BibleOverlay projectId="proj-1" initialSectionId="outline" onOpenChapter={onOpenChapter} />);
    await userEvent.type(screen.getByRole('textbox', { name: '在当前分类里搜索' }), '旧城');
    await userEvent.click(await screen.findByRole('button', { name: '生成本章' }));
    expect(onOpenChapter).toHaveBeenCalledWith({ projectId: 'proj-1', chapterId: 'chapter-3', destination: 'wizard' });
  });

  it('八个分类都在，点任一类都发对应 asset_type 的请求', async () => {
    const user = userEvent.setup();
    renderOverlay();

    for (const item of BIBLE_SECTIONS) {
      const button = screen.getByRole('button', { name: new RegExp(`^${item.label}`) });
      await user.click(button);

      if (item.assetType === null) {
        // 大纲走独立组件，请求的是 outline 而不是 bible/{type}。
        await waitFor(() => expect(mockedOutline).toHaveBeenCalled());
      } else {
        await waitFor(() => expect(mockedAssets).toHaveBeenCalledWith('proj-1', item.assetType));
      }
    }
  });

  it('未选项目时不发任何请求，并说明要先选项目', () => {
    render(<BibleOverlay projectId="" initialSectionId="characters" />);
    expect(screen.getByText(/先选一个项目|在顶栏选一个项目/)).toBeTruthy();
    expect(mockedSummary).not.toHaveBeenCalled();
    expect(mockedAssets).not.toHaveBeenCalled();
  });

  it('初始分类无效时落到第一类，不白屏', async () => {
    renderOverlay('不存在的分类');
    await waitFor(() => expect(mockedAssets).toHaveBeenCalledWith('proj-1', 'character'));
  });
});

describe('计数徽标（最高原则 17：待确认不能混进正式数）', () => {
  it('正式数与待确认数分开显示，不合成一个总数', async () => {
    mockedSummary.mockResolvedValue([
      summaryStub({ asset_type: 'character', canon_count: 40, plan_count: 2, candidate_count: 3 }),
    ]);
    renderOverlay();

    // 正式 40 + 计划 2 = 42 是「已有多少条设定」；3 是「等你确认的件数」。
    await waitFor(() => expect(screen.getByText('42')).toBeTruthy());
    const pending = screen.getByTitle('3 条待确认提案');
    expect(pending.textContent).toBe('3');
    // 45（把待确认加进总数）不该出现在任何地方。
    expect(screen.queryByText('45')).toBeNull();
  });

  it('没有待确认时不显示那个徽标——零件数的徽标是噪音', async () => {
    mockedSummary.mockResolvedValue([
      summaryStub({ asset_type: 'character', canon_count: 5, candidate_count: 0 }),
    ]);
    renderOverlay();

    await waitFor(() => expect(screen.getByText('5')).toBeTruthy());
    expect(screen.queryByTitle(/条待确认提案/)).toBeNull();
  });

  it('计数读取失败时说明失败，不显示成 0 条', async () => {
    mockedSummary.mockRejectedValue(new Error('HTTP 503'));
    renderOverlay();

    // 显示成「共 0 条设定」是在陈述一个错误的事实。
    await waitFor(() => expect(screen.getByText('计数读取失败')).toBeTruthy());
    expect(screen.queryByText(/共 0 条设定/)).toBeNull();
  });
});

describe('三栏联动', () => {
  it('点列表里的一条，右栏显示它的详情', async () => {
    mockedAssets.mockResolvedValue([assetStub({ name: '苏尘', payload: { power_level: '炼气五层' } })]);
    const user = userEvent.setup();
    renderOverlay();

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));

    const side = screen.getByLabelText('设定详情');
    await waitFor(() => expect(side.textContent).toContain('炼气五层'));
    expect(side.textContent).toContain('苏尘');
  });

  it('切换分类清掉选中项，右栏不留上一类的详情', async () => {
    mockedAssets.mockImplementation((_projectId, assetType) =>
      Promise.resolve(assetType === 'character' ? [assetStub({ name: '苏尘' })] : []));
    const user = userEvent.setup();
    renderOverlay();

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));
    const side = screen.getByLabelText('设定详情');
    await waitFor(() => expect(side.textContent).toContain('苏尘'));

    await user.click(screen.getByRole('button', { name: /^地点/ }));
    await waitFor(() => expect(side.textContent).not.toContain('苏尘'));
    expect(side.textContent).toContain('还没有选中设定');
  });

  it('待确认的设定在详情里给出 Canon 确认入口，且不给「直接接受」', async () => {
    mockedAssets.mockResolvedValue([
      assetStub({ name: '苏尘', status: 'candidate', proposed_by_agent: 'continuity_checker' }),
    ]);
    const onOpenCanon = vi.fn();
    const user = userEvent.setup();
    render(<BibleOverlay projectId="proj-1" initialSectionId="characters" onOpenCanon={onOpenCanon} />);

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));
    const side = screen.getByLabelText('设定详情');
    await waitFor(() => expect(side.textContent).toContain('continuity_checker'));

    // 写入 Canon 必须经确认闸门（最高原则 11、12），详情里不许有绕过它的按钮。
    expect(screen.queryByRole('button', { name: /^接受|直接确认|写入 Canon$/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: '确认这条设定' }));
    expect(onOpenCanon).toHaveBeenCalledWith({ assetId: 'a-苏尘' });
  });
});

describe('设定 ≠ 知识库', () => {
  it('对照帮助默认收起，保留一句说明，展开后可查看完整职责', async () => {
    renderOverlay();
    const help = screen.getByRole('button', { name: /设定与参考资料/ });
    expect(help.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByText(/知识库提供参考资料/)).toBeTruthy();
    await userEvent.click(help);
    expect(screen.getByText(/它就是 Canon/)).toBeTruthy();
    expect(screen.getByText(/可被检索、供 Agent 引用的资料/)).toBeTruthy();
  });

  it('相关知识写明「是资料不是设定」，且不出现编造的相关度', async () => {
    mockedAssets.mockResolvedValue([assetStub({ name: '苏尘' })]);
    const user = userEvent.setup();
    renderOverlay();

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));
    await user.click(await screen.findByRole('button', { name: /相关知识/ }));

    const side = screen.getByLabelText('设定详情');
    expect(side.textContent).toContain('不会');
    expect(side.textContent).toMatch(/资料/);
    /*
     * 没有检索端点就不许出现百分比。这一条钉的是「不编造」本身：
     * mockup 画了「92%」，照抄过来就是一个看起来可信的假数字。
     */
    expect(side.textContent).not.toMatch(/\d+%/);
  });
});

describe('关系读独立的关系资产，不读角色 payload', () => {
  it('按两端 asset_id 过滤关系，只显示与这个角色相关的', async () => {
    mockedAssets.mockImplementation((_projectId, assetType) => {
      if (assetType === 'character') return Promise.resolve([assetStub({ name: '苏尘' })]);
      if (assetType === 'character_relation') {
        return Promise.resolve([
          assetStub({
            name: '苏尘与姬夜璃',
            asset_type: 'character_relation',
            payload: { from_asset_id: 'a-苏尘', to_asset_id: 'a-姬夜璃', relation_type: 'ally' },
          }),
          assetStub({
            name: '别人与别人',
            asset_type: 'character_relation',
            payload: { from_asset_id: 'a-其他', to_asset_id: 'a-另一个', relation_type: 'enemy' },
          }),
        ]);
      }
      return Promise.resolve([]);
    });
    const user = userEvent.setup();
    renderOverlay();

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));
    const side = screen.getByLabelText('设定详情');

    await waitFor(() => expect(side.textContent).toContain('苏尘与姬夜璃'));
    // 英文枚举值要翻成中文（规格 30.5）。
    expect(side.textContent).toContain('结盟');
    expect(side.textContent).not.toContain('别人与别人');
  });
});

describe('中栏搜索（客户端过滤已载入的这一类）', () => {
  it('按名字过滤，不匹配的不显示', async () => {
    mockedAssets.mockResolvedValue([
      assetStub({ name: '苏尘' }),
      assetStub({ name: '姬夜璃' }),
    ]);
    const user = userEvent.setup();
    renderOverlay();

    expect(await screen.findByRole('button', { name: /姬夜璃/ })).toBeTruthy();
    await user.type(screen.getByLabelText('在当前分类里搜索'), '苏');

    await waitFor(() => expect(screen.queryByRole('button', { name: /姬夜璃/ })).toBeNull());
    expect(screen.getByRole('button', { name: /苏尘/ })).toBeTruthy();
  });

  it('也搜摘要——用户常记得特征而不记得名字', async () => {
    mockedAssets.mockResolvedValue([
      assetStub({ name: '苏尘', summary: '手持断剑的少年剑修' }),
      assetStub({ name: '姬夜璃', summary: '魔域掌权者' }),
    ]);
    const user = userEvent.setup();
    renderOverlay();

    await screen.findByRole('button', { name: /苏尘/ });
    await user.type(screen.getByLabelText('在当前分类里搜索'), '断剑');

    await waitFor(() => expect(screen.queryByRole('button', { name: /姬夜璃/ })).toBeNull());
    expect(screen.getByRole('button', { name: /苏尘/ })).toBeTruthy();
  });

  it('搜不到时说明「这一类有几条但没匹配」，不说成这一类是空的', async () => {
    mockedAssets.mockResolvedValue([assetStub({ name: '苏尘' })]);
    const user = userEvent.setup();
    renderOverlay();

    await screen.findByRole('button', { name: /苏尘/ });
    await user.type(screen.getByLabelText('在当前分类里搜索'), '不存在的名字');

    /*
     * 这两句是同一条断言的两半：搜索把结果过滤空了 ≠ 这一类没有数据。
     * 显示成「还没有角色」会让用户以为设定丢了。
     */
    expect(await screen.findByText(/没有匹配/)).toBeTruthy();
    expect(screen.getByText(/这一类共有 1 条/)).toBeTruthy();
    expect(screen.queryByText('还没有角色')).toBeNull();
  });

  it('切分类清掉搜索词——同一个词在别的分类里通常一条都不匹配', async () => {
    mockedAssets.mockImplementation((_projectId, assetType) =>
      Promise.resolve(assetType === 'character'
        ? [assetStub({ name: '苏尘' })]
        : [assetStub({ name: '青云宗', asset_type: 'location' })]));
    const user = userEvent.setup();
    renderOverlay();

    await screen.findByRole('button', { name: /苏尘/ });
    await user.type(screen.getByLabelText('在当前分类里搜索'), '苏');
    await user.click(screen.getByRole('button', { name: /^地点/ }));

    // 不清的话地点分类会显示「没有匹配『苏』的地点」，看起来像地点是空的。
    await waitFor(() => expect(screen.getByRole('button', { name: /青云宗/ })).toBeTruthy());
    expect((screen.getByLabelText('在当前分类里搜索') as HTMLInputElement).value).toBe('');
  });
});

describe('出处按需拉取', () => {
  it('收起时不请求历史，展开后才请求', async () => {
    mockedAssets.mockResolvedValue([assetStub({ name: '苏尘' })]);
    mockedHistory.mockResolvedValue([{
      history_id: 'h1',
      change_type: 'update',
      old_status: 'candidate',
      new_status: 'canon',
      changed_by: 'user',
      reason: '修为由炼气三层改为炼气五层',
      chapter_id: 'c35',
      changed_at: '2026-08-20T00:00:00Z',
      payload_changed: true,
    }]);
    const user = userEvent.setup();
    renderOverlay();

    await user.click(await screen.findByRole('button', { name: /苏尘/ }));
    // 右栏每换一条设定都拉一次历史，而多数时候用户不看——所以收起时不请求。
    expect(mockedHistory).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: /出处与变更历史/ }));
    await waitFor(() => expect(mockedHistory).toHaveBeenCalledWith('character', 'a-苏尘'));
    // reason 是后端强制字段，这里是它唯一的出口。
    expect(await screen.findByText(/修为由炼气三层改为炼气五层/)).toBeTruthy();
  });
});

describe('按 asset_id 预选中', () => {
  it('带 initialAssetId 时右栏直接显示那一条', async () => {
    /*
      对话里「查看角色」卡的落点。按 id 单取而不是在列表里找：
      中栏是分页拉的，目标未必在已加载的那一页。
    */
    mockedAsset.mockResolvedValue(assetStub({ name: '苏尘', asset_id: 'char-1' }));
    render(<BibleOverlay projectId="proj-1" initialSectionId="characters" initialAssetId="char-1" />);
    await waitFor(() => expect(mockedAsset).toHaveBeenCalledWith('character', 'char-1'));
    expect(await screen.findByRole('heading', { name: /苏尘/ })).toBeTruthy();
  });

  it('目标设定已被删时说明该对象不可用，分类照常可用', async () => {
    /*
      那条设定可能已经删了，而覆盖层本身是好的。弹一条错误只会让用户
      以为设定库坏了。
    */
    mockedAsset.mockRejectedValue(new Error('设定不存在'));
    mockedAssets.mockResolvedValue([assetStub({ name: '别人' })]);
    render(<BibleOverlay projectId="proj-1" initialSectionId="characters" initialAssetId="gone" />);
    await waitFor(() => expect(mockedAsset).toHaveBeenCalled());
    expect(await screen.findByRole('button', { name: /别人/ })).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('这条设定已不可用');
  });

  it('不传 initialAssetId 时不发单条请求', async () => {
    renderOverlay();
    await waitFor(() => expect(mockedAssets).toHaveBeenCalled());
    expect(mockedAsset).not.toHaveBeenCalled();
  });
});

describe('主区录入与统一搜索', () => {
  it('只有一个搜索输入，长表单进入主区并提供可见保存操作', async () => {
    renderOverlay();
    expect(screen.getAllByRole('textbox')).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: '新建角色' }));
    const form = screen.getByRole('form', { name: '新建角色' });
    expect(form.closest('section')?.getAttribute('aria-label')).toBe('设定录入');
    expect(form.closest('aside')).toBeNull();
    expect(screen.getByRole('button', { name: '新建角色' })).toBeTruthy();
  });

  it('全部范围通过项目检索接口返回其他分类，并保留详情的对象', async () => {
    vi.mocked(searchBibleAssets).mockResolvedValue([assetStub({ name: '藏书楼', asset_type: 'location' })]);
    const user = userEvent.setup();
    renderOverlay();
    await user.selectOptions(screen.getByLabelText('搜索范围'), 'all');
    await user.type(screen.getByLabelText('搜索全部设定'), '藏书');
    await user.click(await screen.findByRole('button', { name: /藏书楼/ }));
    expect(vi.mocked(searchBibleAssets)).toHaveBeenLastCalledWith('proj-1', '藏书');
    expect(screen.getByLabelText('设定详情').textContent).toContain('藏书楼');
  });

  it('大纲接收同一个搜索词，搜索没有匹配时不伪装为没有大纲', async () => {
    mockedOutline.mockResolvedValue({ project_id: 'proj-1', outlines: [], message: '', by_level: {
      volume: [{ outline_id: 'o1', title: '寻找旧城', summary: '河谷中的追踪', level: 'volume', status: 'plan' }],
    } });
    renderOverlay('outline');
    await screen.findByText('寻找旧城');
    await userEvent.type(screen.getByLabelText('在当前分类里搜索'), '无关内容');
    expect(screen.queryByText('寻找旧城')).toBeNull();
    expect(screen.getByText(/没有匹配.*大纲/)).toBeTruthy();
  });
});
