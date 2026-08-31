/**
 * 设定列表测试（自 layouts/LeftSidebar.test.tsx 迁入）。
 *
 * ## 为什么要迁出来
 *
 * 这些断言原先挂在 `LeftSidebar` 上，而那个组件已经没有任何地方渲染
 * （左栏改成了 `LeftRail`）。但被测的 `AssetList` 与 `OutlineList` **仍在用**：
 * 设定覆盖层 `BibleOverlay` 走的就是它们。删掉那个外壳组件时如果连测试一起删，
 * 丢掉的是活代码的覆盖——所以先搬到被测组件自己名下。
 *
 * ## 这里守的两件事
 *
 * 1. **分类名到 asset_type 的配对**。写错一个枚举值不会报错，只会让那个分类
 *    永远显示「还没有数据」——而用户明明录入过。所以逐项钉住实际请求的类型。
 *    改版后这张表在 `features/browser/bibleSections.ts`，测试从那里取，
 *    不再自己抄一份：抄一份的话两边同时改错会一起绿。
 * 2. **候选设定与正式设定必须看得出区别**。`candidate` 是「Agent 提的，
 *    等你确认」，混进已确认设定里会让用户把提案当成既有事实去写后续章节，
 *    几十章后才发现（最高原则 17）。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AssetList } from '@/features/browser/AssetList';
import { BIBLE_SECTIONS } from '@/features/browser/bibleSections';
import { fetchAssets, updateAssetPayload } from '@/services/inspectorClient';
import type { AssetStatus, AssetView } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: vi.fn(),
  updateAssetPayload: vi.fn(),
}));

const mockedFetchAssets = vi.mocked(fetchAssets);
const mockedUpdate = vi.mocked(updateAssetPayload);

// vi.mock 工厂里建的 vi.fn() 不受 setup.ts 的 restoreAllMocks 影响，
// 调用记录会跨用例累积——「未选项目时不发请求」那条会读到上一条留下的调用。
beforeEach(() => {
  mockedFetchAssets.mockReset();
  mockedUpdate.mockReset();
});

function assetStub(overrides: Partial<AssetView> & { name: string; status: AssetStatus }): AssetView {
  return {
    asset_id: `a-${overrides.name}`,
    project_id: 'proj-1',
    asset_type: 'character',
    summary: null,
    payload: {},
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

function renderList(options: { projectId?: string; assetType?: string; label?: string } = {}) {
  return render(<AssetList
    projectId={options.projectId ?? 'proj-1'}
    assetType={options.assetType ?? 'character'}
    label={options.label ?? '角色'}
  />);
}

describe('分类名到 asset_type 的配对', () => {
  /**
   * 逐项钉住，且清单从 `bibleSections.ts` 取。
   *
   * 大纲那一项 `assetType` 是 null（它走 `OutlineList` 与独立接口），
   * 所以过滤掉——不过滤会把 null 当成类型发出去。
   */
  const pairs = BIBLE_SECTIONS
    .filter(section => section.assetType !== null)
    .map(section => [section.label, section.assetType as string] as const);

  it('清单本身不为空，否则下面的逐项断言等于空转', () => {
    expect(pairs.length).toBeGreaterThan(0);
  });

  it.each(pairs)('「%s」按 %s 类型取数', async (label, assetType) => {
    mockedFetchAssets.mockResolvedValue([]);
    renderList({ assetType, label });
    await waitFor(() => expect(mockedFetchAssets).toHaveBeenCalledWith('proj-1', assetType));
  });
});

describe('设定列表的四种空态', () => {
  it('未选项目时提示先选项目，且不发请求', async () => {
    renderList({ projectId: '' });
    expect(screen.getByText('请先在顶栏选择项目。')).toBeTruthy();
    expect(mockedFetchAssets).not.toHaveBeenCalled();
  });

  it('读取失败时说明失败，不显示成「还没有数据」', async () => {
    mockedFetchAssets.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    renderList({ assetType: 'location', label: '地点' });

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 503'));
    // 把读取失败显示成「本项目还没有地点」是在陈述一个错误的事实。
    expect(screen.queryByText('还没有地点')).toBeNull();
  });

  it('确实没有数据时给三段式空态，并指到两个真入口', async () => {
    mockedFetchAssets.mockResolvedValue([]);
    renderList();

    expect(await screen.findByText('还没有角色')).toBeTruthy();
    /*
     * 空态里不再画按钮：两个入口（新建 / 从正文提取）都在设定页的工具条上，
     * 空态只负责指路。此前这里有一个 disabled 的「从正文提取（暂不可用）」，
     * 那条链路已经接通，留着就是在说一个不再成立的事。
     */
    expect(screen.queryByRole('button', { name: /从正文提取/ })).toBeNull();
  });

  it('窄栏空态不指「上面那一排」——那一排只在设定页有', async () => {
    /*
     * 非受控模式（坞与左栏）没有工具条。在窄栏里指路一个不存在的按钮，
     * 用户会翻来翻去找它。
     */
    mockedFetchAssets.mockResolvedValue([]);
    renderList();

    const text = await screen.findByText(/AI 只输出提案/);
    expect(text.textContent).toContain('到设定页');
    expect(text.textContent).not.toContain('上面那一排');
  });
});

describe('三层分层必须看得出区别（最高原则 17）', () => {
  it('待确认排在正式设定之前，并各自带中文分层标签', async () => {
    mockedFetchAssets.mockResolvedValue([
      assetStub({ name: '已确认角色', status: 'canon' }),
      assetStub({
        name: '待确认角色', status: 'candidate',
        proposed_by_agent: 'setting_structurer', affects_generation: false,
      }),
    ]);
    renderList();

    await waitFor(() => expect(screen.getByText('1 条待确认')).toBeTruthy());

    // 只取资产条目的名字，不要把别处同名的节点也算进来。
    const names = screen
      .getAllByText((_, node) => node?.className === 'asset-name')
      .map(node => node.textContent);
    expect(names[0]).toBe('待确认角色');
    expect(screen.getByText('待确认')).toBeTruthy();
    expect(screen.getByText('正式')).toBeTruthy();
  });

  it('展开后说明这条设定会不会进生成上下文', async () => {
    const user = userEvent.setup();
    mockedFetchAssets.mockResolvedValue([
      assetStub({
        name: '待确认角色', status: 'candidate',
        proposed_by_agent: 'setting_structurer', affects_generation: false,
      }),
    ]);
    renderList();
    await user.click(await screen.findByRole('button', { name: /待确认角色/ }));

    /*
     * 「会不会进上下文」是用户最需要知道的一件事（规格 10.1 第 4 列）：
     * 它决定这条设定会不会影响后续生成。
     */
    expect(screen.getByText('不会进入生成上下文。')).toBeTruthy();
    expect(screen.getByText(/需要你确认后才会成为正式设定/)).toBeTruthy();
  });
});

describe('人物按角色定位分组（K-1）', () => {
  /** 带 role_type 的人物。K-1 复用 payload 里已有的字段，不另造。 */
  function character(name: string, role?: string): AssetView {
    return assetStub({
      name,
      status: 'canon',
      payload: role === undefined ? {} : { role_type: role },
    });
  }

  it('按角色定位分组，戏份重的在前', async () => {
    mockedFetchAssets.mockResolvedValue([
      character('龙套甲', 'minor'),
      character('姬夜璃', 'protagonist'),
      character('宿敌', 'antagonist'),
    ]);
    const { container } = renderList();
    await waitFor(() => expect(container.querySelectorAll('.asset-group').length).toBe(3));

    const heads = [...container.querySelectorAll('.asset-group-head')]
      .map(node => node.textContent ?? '');
    // 主角 → 反派 → 龙套：扫列表的心理顺序，不是字母序。
    expect(heads[0]).toContain('主角');
    expect(heads[1]).toContain('反派');
    expect(heads[2]).toContain('龙套');
  });

  it('空组不显示——一部小说通常没有全部五类', async () => {
    mockedFetchAssets.mockResolvedValue([character('姬夜璃', 'protagonist')]);
    const { container } = renderList();
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());
    expect(container.querySelectorAll('.asset-group-head')).toHaveLength(1);
  });

  it('没写 role_type 的按「配角」算，与后端默认一致', async () => {
    /*
     * `CharacterPayload.role_type` 的默认值是 supporting。前端另取一个默认
     * 会让同一条数据在两处显示成不同的定位。
     */
    mockedFetchAssets.mockResolvedValue([character('无定位角色')]);
    renderList();
    await waitFor(() => expect(screen.getByText('无定位角色')).toBeTruthy());
    expect(screen.getByText(/配角/)).toBeTruthy();
  });

  it('不认识的取值也落到「配角」，不让它自成一组', async () => {
    // 库里出现枚举外的值时（手改过 JSON、旧数据），不能凭它多造一个分组。
    mockedFetchAssets.mockResolvedValue([character('怪值角色', '女三')]);
    const { container } = renderList();
    await waitFor(() => expect(screen.getByText('怪值角色')).toBeTruthy());
    const heads = [...container.querySelectorAll('.asset-group-head')]
      .map(node => node.textContent ?? '');
    expect(heads).toHaveLength(1);
    expect(heads[0]).toContain('配角');
  });

  it('其余七类不分组', async () => {
    // 只有人物有 role_type，给地点、势力分组会凭空造出一个「配角」标题。
    mockedFetchAssets.mockResolvedValue([
      assetStub({ name: '北境', status: 'canon', asset_type: 'location' }),
    ]);
    const { container } = renderList({ assetType: 'location', label: '地点' });
    await waitFor(() => expect(screen.getByText('北境')).toBeTruthy());
    expect(container.querySelectorAll('.asset-group-head')).toHaveLength(0);
  });

  it('组内保持「待确认在前」', async () => {
    /*
     * 分组不能盖掉原有排序：candidate 是待办（最高原则 17），
     * 它在每一组里都该最先看到。
     */
    mockedFetchAssets.mockResolvedValue([
      assetStub({ name: '已确认主角', status: 'canon',
                  payload: { role_type: 'protagonist' } }),
      assetStub({ name: '待确认主角', status: 'candidate',
                  payload: { role_type: 'protagonist' } }),
    ]);
    const { container } = renderList();
    await waitFor(() => expect(screen.getByText('待确认主角')).toBeTruthy());
    const names = [...container.querySelectorAll('.asset-name')]
      .map(node => node.textContent);
    expect(names).toEqual(['待确认主角', '已确认主角']);
  });
});

/**
 * 筛选胶囊（设计稿 `.bb-filters`）。
 *
 * 设计稿那一排是「全部 42 / 主角 3 / 重要 11 / 配角 28 / 本章出场 4 /
 * 有待确认变更 1」。这里只做**有真数据**的档：角色定位（`payload.role_type`，
 * 项目自己的五档）与待确认（`status === 'candidate'`）。
 *
 * 「本章出场」故意没做：`AssetView` 里没有按章出场的数据，设计稿那个 4 是
 * 静态演示值。这一条守的就是「别照抄出一个永远算不出来的筛选」。
 */
describe('筛选胶囊', () => {
  function character(name: string, role: string, status: AssetStatus = 'canon'): AssetView {
    return assetStub({ name, status, payload: { role_type: role } });
  }

  /** 受控模式（设定页三栏）才有这一排；坞与左栏是窄栏，走原来的形态。 */
  function renderControlled(items: AssetView[]) {
    mockedFetchAssets.mockResolvedValue(items);
    return render(<AssetList
      assetType="character"
      label="角色"
      onSelect={() => { /* 只为切到受控模式 */ }}
      projectId="proj-1"
      selectedId={null}
    />);
  }

  it('按角色定位列胶囊，数字是当场算的', async () => {
    const { container } = renderControlled([
      character('姬夜璃', 'protagonist'),
      character('宿敌', 'antagonist'),
      character('侍从甲', 'supporting'),
      character('侍从乙', 'supporting'),
    ]);
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());

    const chips = [...container.querySelectorAll('.chipf')].map(node => node.textContent);
    // 顺序沿用 ROLE_ORDER：戏份重的在前，与分组标题同一个心理顺序。
    expect(chips).toEqual(['全部 4', '主角 1', '反派 1', '配角 2']);
  });

  it('点一档只留那一档，并且不再显示分组标题', async () => {
    const { container } = renderControlled([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());

    await userEvent.click(screen.getByRole('button', { name: '主角 1' }));
    expect(screen.getByText('姬夜璃')).toBeTruthy();
    expect(screen.queryByText('侍从甲')).toBeNull();
    /*
     * 只剩「主角」这一档时，一个写着「主角」的组标题在说选中的胶囊已经说过的话。
     * 列表头那一行（分类名 + 条数）不算分组标题，所以按 `.n` 之外的组标题数。
     */
    const heads = [...container.querySelectorAll('.bb-listhead')]
      .map(node => node.textContent ?? '');
    expect(heads.filter(text => text.includes('主角'))).toHaveLength(0);
  });

  it('再点一次同一档回到全部', async () => {
    // 胶囊是开关。没有「取消筛选」按钮时，再点一次是唯一的退路。
    renderControlled([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());

    await userEvent.click(screen.getByRole('button', { name: '主角 1' }));
    expect(screen.queryByText('侍从甲')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '主角 1' }));
    expect(screen.getByText('侍从甲')).toBeTruthy();
  });

  it('待确认单独一档，可以只看待办', async () => {
    // 最高原则 17：候选设定是待办。能一键筛出来，比混在列表里更难漏。
    renderControlled([
      character('姬夜璃', 'protagonist'),
      character('待确认配角', 'supporting', 'candidate'),
    ]);
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());

    await userEvent.click(screen.getByRole('button', { name: '待确认 1' }));
    expect(screen.getByText('待确认配角')).toBeTruthy();
    expect(screen.queryByText('姬夜璃')).toBeNull();
  });

  it('数字从搜索之后的结果算，不是从全类算', async () => {
    /*
     * 「搜『侍从』→ 主角 1」，点下去一条都没有，那个 1 就是在骗人。
     * 胶囊数与点下去看到的条数必须是同一个数。
     */
    mockedFetchAssets.mockResolvedValue([
      character('姬夜璃', 'protagonist'),
      character('侍卫长', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    const { container } = render(<AssetList
      assetType="character"
      label="角色"
      onSelect={() => { /* 受控模式 */ }}
      projectId="proj-1"
      query="侍"
      selectedId={null}
    />);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());

    const chips = [...container.querySelectorAll('.chipf')].map(node => node.textContent);
    // 主角是 1（侍卫长）不是 2：姬夜璃被搜索排除了，就不该算进这个数。
    expect(chips).toEqual(['全部 2', '主角 1', '配角 1']);
  });

  it('搜索把结果收窄到只剩一档时，整排跟着收起', async () => {
    /*
     * 与上一条同一套数据、不同搜索词。搜「侍从」只剩配角一档，
     * 此时那一排唯一的胶囊等于「全部」——留着是装饰，不如收起。
     */
    mockedFetchAssets.mockResolvedValue([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
      character('侍从乙', 'supporting'),
    ]);
    const { container } = render(<AssetList
      assetType="character"
      label="角色"
      onSelect={() => { /* 受控模式 */ }}
      projectId="proj-1"
      query="侍从"
      selectedId={null}
    />);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());
    expect(container.querySelectorAll('.chipf')).toHaveLength(0);
  });

  it('只剩一档时整排不显示', async () => {
    // 唯一的胶囊等于「全部」，点了也筛不掉任何东西，那一排是纯装饰。
    const { container } = renderControlled([
      character('侍从甲', 'supporting'),
      character('侍从乙', 'supporting'),
    ]);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());
    expect(container.querySelectorAll('.chipf')).toHaveLength(0);
  });

  it('没有「本章出场」这一档', async () => {
    /*
     * 设计稿有，数据没有。`AssetView` 里没有按章出场的字段，
     * 照抄会做出一个永远算不出来的筛选——宁可缺一档，不要一档假的。
     */
    renderControlled([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());
    expect(screen.queryByText(/本章出场/)).toBeNull();
  });

  it('换分类时清掉筛选', async () => {
    /*
     * 在「角色」筛了主角，切到「地点」——role_type 在那一类里不存在，
     * 筛选留着就是一个空列表，而用户明明录入过地点。
     */
    mockedFetchAssets.mockResolvedValue([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    const view = render(<AssetList
      assetType="character"
      label="角色"
      onSelect={() => { /* 受控模式 */ }}
      projectId="proj-1"
      selectedId={null}
    />);
    await waitFor(() => expect(screen.getByText('侍从甲')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '主角 1' }));
    expect(screen.queryByText('侍从甲')).toBeNull();

    mockedFetchAssets.mockResolvedValue([
      assetStub({ name: '北境', status: 'canon', asset_type: 'location' }),
    ]);
    view.rerender(<AssetList
      assetType="location"
      label="地点"
      onSelect={() => { /* 受控模式 */ }}
      projectId="proj-1"
      selectedId={null}
    />);
    await waitFor(() => expect(screen.getByText('北境')).toBeTruthy());
  });

  it('非受控模式没有这一排——窄栏放不下', async () => {
    mockedFetchAssets.mockResolvedValue([
      character('姬夜璃', 'protagonist'),
      character('侍从甲', 'supporting'),
    ]);
    const { container } = renderList();
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());
    expect(container.querySelectorAll('.chipf')).toHaveLength(0);
  });
});

describe('改角色定位', () => {
  const user = userEvent.setup();

  function protagonist(): AssetView {
    return assetStub({
      name: '姬夜璃',
      status: 'canon',
      payload: { role_type: 'supporting', identity: '前任少主', motivation: '复仇' },
    });
  }

  it('整份 payload 回传，不清掉其余字段', async () => {
    /*
     * 端点按整份替换处理 payload。只传 `{role_type}` 会把 identity、motivation
     * 全部清掉——而那不会报错，用户要到下次打开才发现设定没了。
     */
    mockedFetchAssets.mockResolvedValue([protagonist()]);
    mockedUpdate.mockResolvedValue(protagonist());
    renderList();
    await user.click(await screen.findByRole('button', { name: /姬夜璃/ }));
    await user.click(screen.getByRole('button', { name: '主角' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalled());
    const body = mockedUpdate.mock.calls[0]?.[2] as { payload: Record<string, unknown> };
    expect(body.payload['role_type']).toBe('protagonist');
    expect(body.payload['identity']).toBe('前任少主');
    expect(body.payload['motivation']).toBe('复仇');
  });

  it('带上具体的变更原因，不是「用户修改」', async () => {
    /*
     * 改 Canon 资产时后端强制要 reason：没有原因的 Canon 变更在几十章之后无法
     * 回溯。一句「用户修改」在变更历史里等于没写。
     */
    mockedFetchAssets.mockResolvedValue([protagonist()]);
    mockedUpdate.mockResolvedValue(protagonist());
    renderList();
    await user.click(await screen.findByRole('button', { name: /姬夜璃/ }));
    await user.click(screen.getByRole('button', { name: '反派' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalled());
    const body = mockedUpdate.mock.calls[0]?.[2] as { reason: string };
    expect(body.reason).toContain('配角');
    expect(body.reason).toContain('反派');
  });

  it('当前定位标出来，点它不发请求', async () => {
    mockedFetchAssets.mockResolvedValue([protagonist()]);
    renderList();
    await user.click(await screen.findByRole('button', { name: /姬夜璃/ }));

    const current = screen.getByRole('button', { name: '配角' });
    expect(current.getAttribute('aria-pressed')).toBe('true');
    await user.click(current);
    expect(mockedUpdate).not.toHaveBeenCalled();
  });

  it('保存成功后重取列表，分组跟着变', async () => {
    // 不重取的话用户改了定位，但那一条还留在原来的组里。
    mockedFetchAssets.mockResolvedValue([protagonist()]);
    mockedUpdate.mockResolvedValue(protagonist());
    renderList();
    await user.click(await screen.findByRole('button', { name: /姬夜璃/ }));
    expect(mockedFetchAssets).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: '主角' }));
    await waitFor(() => expect(mockedFetchAssets).toHaveBeenCalledTimes(2));
  });

  it('保存失败说出原因，不假装成功', async () => {
    mockedFetchAssets.mockResolvedValue([protagonist()]);
    mockedUpdate.mockRejectedValue(new Error('调用后端接口失败：HTTP 409'));
    renderList();
    await user.click(await screen.findByRole('button', { name: /姬夜璃/ }));
    await user.click(screen.getByRole('button', { name: '主角' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent)
      .toContain('HTTP 409'));
    // 失败时不该重取——列表里那一条没变，重取会让人以为改成功了。
    expect(mockedFetchAssets).toHaveBeenCalledTimes(1);
  });
});
