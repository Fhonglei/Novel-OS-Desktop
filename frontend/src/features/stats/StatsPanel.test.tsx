/**
 * 数据统计测试（交接文档阶段 9）。
 *
 * ## 这里守的五件事
 *
 * 1. **「算不出来」不显示成 0**。null 比率要渲染成一句说明，不是 0%。
 *    这是全屏最容易骗人的一类错：用户会以为「我的接受率是 0」，
 *    而事实是还没处置过任何改写。
 * 2. **口径必须出现在界面上**。字数是「落到正文的」而不是「编辑器里敲的」，
 *    这句话由后端下发，界面要真的把它显示出来。
 * 3. **不编造指标**。算不出来的项带原因显示，不是悄悄消失也不是给个假数。
 * 4. **边界：这一屏不放 token 与费用**，但要说清它在哪。
 * 5. **空态说明为什么空并给下一步**（规格 23.1）。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { StatsPanel } from '@/features/stats/StatsPanel';
import { fetchProjectStats } from '@/services/statsClient';
import type { StatsResponse } from '@/types/stats';

vi.mock('@/services/statsClient', () => ({
  fetchProjectStats: vi.fn(),
}));

const mockedFetch = vi.mocked(fetchProjectStats);

function statsStub(overrides: Partial<StatsResponse> = {}): StatsResponse {
  return {
    project_id: 'p1',
    project_title: '黑焰纪',
    writing: {
      committed_words: 532284,
      committed_chapter_count: 35,
      chapter_count: 40,
      target_total_words: 1000000,
      progress_ratio: 0.532284,
      chapter_completion_ratio: 0.875,
      avg_chapter_words: 15208,
      daily_output: [
        { day: '2026-08-22', words: 3200 },
        { day: '2026-08-23', words: -150 },
        { day: '2026-08-24', words: 4100 },
      ],
      window_days: 30,
      /* 与 daily_output 的三天对得上：窗口是 30 天，落库只有其中 3 天。 */
      window_start: '2026-07-27',
      window_end: '2026-08-25',
      avg_daily_words: 2383,
      active_day_count: 3,
      streak_days: 3,
      streak_note: '连续天数按「当天有正文落库」计算，从今天往前数；今天还没写不算断，从昨天起算。',
      note: '字数一律指已经落到正文的字数：草稿不进版本记录。',
      ...overrides.writing,
    },
    review: {
      finding_total: 12,
      by_severity: { blocker: 1, major: 5, minor: 6 },
      by_category: { logic: 7, style: 5 },
      resolved_count: 9,
      unresolved_count: 3,
      resolved_ratio: 0.75,
      unresolved_blocker_count: 1,
      reviewed_chapter_count: 8,
      max_revision_round: 3,
      avg_revision_round: 1.4,
      note: '审校意见按章累计，含已解决的。',
      ...overrides.review,
    },
    revision: {
      patch_total: 10,
      accepted_count: 5,
      partial_count: 2,
      rejected_count: 2,
      pending_count: 1,
      acceptance_ratio: 7 / 9,
      decided_count: 9,
      note: '接受率 =（全部接受 + 部分接受）÷ 已处置的改写数。',
      ...overrides.revision,
    },
    unavailable: [
      {
        metric: 'AI 生成字数 / 人工修改字数',
        reason: '算不出来，而这是一个决定不是遗漏。AI 改写不在版本表留版本。',
      },
      { metric: 'token / 费用 / 调用次数', reason: '不在这一屏，在模型配置的「调用统计」里。' },
    ],
    message: '已写 532,284 字，连续 3 天有产出。',
    ...overrides,
  };
}

beforeEach(() => {
  mockedFetch.mockReset();
});

describe('数据统计', () => {
  it('显示总字数、完成率与连续天数', async () => {
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('532,284')).toBeTruthy();
    expect(screen.getByText('87.5%')).toBeTruthy();
    expect(screen.getByText('3 天')).toBeTruthy();
    // 完成率的分子分母要写出来，否则一个百分比无从核对。
    expect(screen.getByText(/35 \/ 40 章入库/)).toBeTruthy();
  });

  it('字数口径显示在界面上', async () => {
    /*
     * 这条是整屏的地基：不写清「落到正文的字数」，用户会拿它跟别的写作
     * 软件的「今日字数」比，然后觉得数字不对。口径由后端下发，这里验它
     * 真的被渲染，而不是只存在于 JSON 里。
     */
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText(/已经落到正文的字数/)).toBeTruthy();
    expect(screen.getByText(/草稿不进版本记录/)).toBeTruthy();
  });

  it('日均产出把除数写在界面上', async () => {
    // 「近 30 天日均」与「有产出的 3 天日均」差别很大，不写清会被误读。
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText(/近 30 天里有产出的 3 天平均/)).toBeTruthy();
  });

  it('算不出来的比率显示成说明而不是 0%', async () => {
    mockedFetch.mockResolvedValue(statsStub({
      review: {
        ...statsStub().review,
        finding_total: 0,
        by_severity: { blocker: 0, major: 0, minor: 0 },
        by_category: {},
        resolved_count: 0,
        unresolved_count: 0,
        resolved_ratio: null,
        unresolved_blocker_count: 0,
        reviewed_chapter_count: 0,
        max_revision_round: 0,
        avg_revision_round: null,
      },
      revision: {
        ...statsStub().revision,
        patch_total: 0,
        accepted_count: 0,
        partial_count: 0,
        rejected_count: 0,
        pending_count: 0,
        acceptance_ratio: null,
        decided_count: 0,
      },
    }));
    render(<StatsPanel projectId="p1" />);

    // 「还没审校过」≠「一条都没解决」，所以不能出现 0.0%。
    expect(await screen.findByText(/还没有审校记录/)).toBeTruthy();
    expect(screen.getByText(/还没有 AI 改写记录/)).toBeTruthy();
    expect(screen.queryByText('0.0%')).toBeNull();
  });

  it('没填目标总字数时不画进度条，并说明为什么', async () => {
    mockedFetch.mockResolvedValue(statsStub({
      writing: { ...statsStub().writing, target_total_words: null, progress_ratio: null },
    }));
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText(/没填目标总字数/)).toBeTruthy();
    expect(screen.queryByRole('img', { name: /已完成目标总字数/ })).toBeNull();
  });

  it('净删字的那天显示为减少，不被当成没写', async () => {
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByRole('img', { name: /2026-08-23 净减少 150 字/ })).toBeTruthy();
    expect(screen.getByRole('img', { name: /2026-08-24 新增 4100 字/ })).toBeTruthy();
  });

  it('未解决的阻断项标为需要处理', async () => {
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('到审阅面板核对当前稿意见')).toBeTruthy();
  });

  it('没有阻断项时只说明历史记录，不代替当前稿门禁', async () => {
    // 0 不能只显示一个 0——那读起来像「这项没数据」。
    mockedFetch.mockResolvedValue(statsStub({
      review: { ...statsStub().review, unresolved_blocker_count: 0 },
    }));
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('历史记录中没有未解决阻断项')).toBeTruthy();
  });

  it('部分接受单独成一档显示', async () => {
    /* 部分接受被算进接受率，但界面要能看出它是「只留了一部分」。 */
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('部分接受')).toBeTruthy();
    expect(screen.getByText('只留下了其中一些编辑')).toBeTruthy();
  });

  it('待处置的改写数会提示', async () => {
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText(/另有 1 次等你处置/)).toBeTruthy();
  });

  it('算不出来的指标带原因显示', async () => {
    /*
     * 不编造指标，但也不留一个没有解释的空白（规格 23.1）。
     * 「这是一个决定不是遗漏」必须能读到，否则看起来像没做完。
     */
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('AI 生成字数 / 人工修改字数')).toBeTruthy();
    expect(screen.getByText(/决定不是遗漏/)).toBeTruthy();
  });

  it('说清 token 与费用在哪，并能跳过去', async () => {
    const onOpenUsage = vi.fn();
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" onOpenUsage={onOpenUsage} />);

    expect(await screen.findByText(/在模型配置的「调用统计」里/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: '去看 token 与费用' }));
    expect(onOpenUsage).toHaveBeenCalledOnce();
  });

  it('一章都没有时说明为什么没数并给下一步', async () => {
    const onOpenWizard = vi.fn();
    mockedFetch.mockResolvedValue(statsStub({
      writing: {
        ...statsStub().writing,
        chapter_count: 0,
        committed_chapter_count: 0,
        committed_words: 0,
        chapter_completion_ratio: null,
        avg_chapter_words: null,
        avg_daily_words: null,
        daily_output: [],
        active_day_count: 0,
        streak_days: 0,
      },
      message: '这个项目还没有章节，所以字数、完成率、产出趋势都无从计算。',
    }));
    render(<StatsPanel projectId="p1" onOpenWizard={onOpenWizard} />);

    expect(await screen.findByText('还没有可统计的数据')).toBeTruthy();
    expect(screen.getByText(/还没有章节/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: '写第一章' }));
    expect(onOpenWizard).toHaveBeenCalledOnce();
  });

  it('读取失败时说明数据没丢并给重试', async () => {
    // 错误态必须回答「我的字丢了吗」。统计是算出来的，所以答案是「没丢」。
    mockedFetch.mockRejectedValue(new Error('500 Internal Server Error'));
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('读不到统计')).toBeTruthy();
    expect(screen.getByText(/不单独存储/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });

  it('窗口内没有落库时不显示空图表', async () => {
    mockedFetch.mockResolvedValue(statsStub({
      writing: { ...statsStub().writing, daily_output: [], active_day_count: 0 },
    }));
    render(<StatsPanel projectId="p1" />);

    expect(await screen.findByText('这个窗口内还没有正文落库')).toBeTruthy();
  });

  it('柱图按整个窗口排格子，只有一天有产出也不会撑满整幅', async () => {
    /*
     * 真实缺陷的守卫：后端只下发有产出的天，早先的图直接 map 这个数组，
     * 于是「一天有产出」= 一个格子 =`flex:1 0 8px` 撑满 1576px，屏幕上是
     * 一整条通幅紫色实心块。jsdom 量不到宽度，但格子数就是根因——
     * 30 天窗口必须有 30 个格子。
     */
    mockedFetch.mockResolvedValue(statsStub({
      writing: {
        ...statsStub().writing,
        daily_output: [{ day: '2026-08-25', words: 3200 }],
        active_day_count: 1,
        streak_days: 1,
      },
    }));
    render(<StatsPanel projectId="p1" />);

    await screen.findByText('近 30 天产出');
    expect(document.querySelectorAll('.output-col')).toHaveLength(30);
    /* 有产出的那天才画柱子，其余是空格子——缺口本身是信息。 */
    expect(document.querySelectorAll('.output-bar')).toHaveLength(1);
  });

  it('轴标写窗口两端，不是数据两端', async () => {
    // 数据只到 08-24，但轴必须显示窗口的 07-27 ~ 08-25，否则 30 天的图看着像 3 天。
    mockedFetch.mockResolvedValue(statsStub());
    render(<StatsPanel projectId="p1" />);

    const axis = await screen.findByText('2026-07-27');
    expect(axis).toBeTruthy();
    expect(screen.getByText('2026-08-25')).toBeTruthy();
  });
});


it('完整审稿零意见显示历史口径，不宣称当前稿已审', async () => {
  const value = statsStub();
  value.review = { ...value.review, finding_total: 0, review_run_count: 1, reviewed_chapter_count: 1 };
  mockedFetch.mockResolvedValue(value);
  render(<StatsPanel projectId="p1" />);
  expect(await screen.findByText('有历史审校记录，暂无可统计意见')).toBeTruthy();
  expect(screen.getByText(/改稿后需在审阅面板确认当前稿是否已审/)).toBeTruthy();
  expect(screen.queryByText('已审校，当前无意见')).toBeNull();
  expect(screen.queryByText('还没有审校记录')).toBeNull();
});
