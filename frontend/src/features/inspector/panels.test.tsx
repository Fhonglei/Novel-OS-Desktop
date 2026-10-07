/**
 * 右栏七个面板的测试。
 *
 * ## 这里主要钉住「空态说的是不是实话」
 *
 * 七个面板的空列表都可能意味着两件相反的事。把「还没跑过」显示成
 * 「没问题」会让用户直接提交一章没审过的正文；把「槽位没绑模型」显示成
 * 「没有 AI 味问题」是在给出一个没有依据的结论。
 *
 * 所以每个面板都有一条断言对应它自己的那组混淆。
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  AiStylePanel,
  FindingsPanel,
  ReviewPanel,
} from '@/features/inspector/ReviewPanels';
import {
  ContextSourcePanel,
  ForeshadowPanel,
  HealthPanel,
  NarrativeLinePanel,
} from '@/features/inspector/StatusPanels';
import {
  fetchAiStyleFindings,
  fetchChapterFindings,
  fetchForeshadowReminders,
  fetchLatestContextSources,
  fetchNarrativeLineStatus,
  fetchStoryHealth,
  fetchThreePerspectiveReview,
} from '@/services/inspectorClient';
import type { Finding } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchChapterFindings: vi.fn(),
  fetchThreePerspectiveReview: vi.fn(),
  fetchAiStyleFindings: vi.fn(),
  fetchForeshadowReminders: vi.fn(),
  fetchNarrativeLineStatus: vi.fn(),
  fetchLatestContextSources: vi.fn(),
  fetchStoryHealth: vi.fn(),
}));

const mocks = {
  findings: vi.mocked(fetchChapterFindings),
  review: vi.mocked(fetchThreePerspectiveReview),
  aiStyle: vi.mocked(fetchAiStyleFindings),
  foreshadow: vi.mocked(fetchForeshadowReminders),
  lines: vi.mocked(fetchNarrativeLineStatus),
  context: vi.mocked(fetchLatestContextSources),
  health: vi.mocked(fetchStoryHealth),
};

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
});

function finding(overrides: Partial<Finding> = {}): Finding {
  return {
    finding_id: 'f1', job_id: 'j1', chapter_id: 'c1',
    source_agent: 'reviewer_reader', category: 'logic', severity: 'major',
    finding_kind: 'defect', span_start: null, span_end: null,
    description: '这里的动机没有交代', evidence: null, suggestion: null,
    auto_fixable: false, resolved: false, revision_round: 0,
    created_at: '2026-08-19T10:00:00+00:00',
    ...overrides,
  };
}

describe('Findings 面板', () => {
  it('阻塞优先，筛选后定位与修订仍传递对应意见', async () => {
    const minor = finding({ finding_id: 'minor', severity: 'minor', description: '次要措辞', revision_round: 2 });
    const blocker = finding({ finding_id: 'blocker', severity: 'blocker', source_agent: 'continuity_checker',
      description: '人物位置矛盾', revision_round: 1, evidence: '站在渡口' });
    mocks.findings.mockResolvedValue({ chapter_id: 'c1', items: [minor, blocker],
      by_severity: { blocker: 1, minor: 1 }, by_category: { logic: 2 }, has_any_run: true, message: '2 条待处理意见。' });
    const onLocate = vi.fn();
    const onRevise = vi.fn();
    const onSummary = vi.fn();
    render(<FindingsPanel chapterId="c1" onLocate={onLocate} onRevise={onRevise} onSummary={onSummary} />);
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(2));
    expect(screen.getAllByRole('listitem')[0]?.textContent).toContain('人物位置矛盾');
    // 计数通过 effect 回报，列表完成渲染不代表该回调已在同一时刻执行。
    await waitFor(() => expect(onSummary).toHaveBeenLastCalledWith({ total: 2, blockers: 1, checked: true }));
    fireEvent.change(screen.getByLabelText('筛选审阅来源'), { target: { value: 'continuity_checker' } });
    const row = screen.getByRole('listitem');
    fireEvent.click(within(row).getByRole('button', { name: '定位原文' }));
    fireEvent.click(within(row).getByRole('button', { name: '查看修订' }));
    expect(onLocate).toHaveBeenCalledWith(blocker);
    expect(onRevise).toHaveBeenCalledWith(blocker);
    fireEvent.change(screen.getByLabelText('筛选审阅轮次'), { target: { value: '2' } });
    expect(screen.queryByRole('listitem')).toBeNull();
    expect(screen.getByText('没有符合筛选条件的意见。')).toBeTruthy();
  });

  it('修订处理后重新读取待处理意见并更新计数', async () => {
    mocks.findings.mockResolvedValueOnce({ chapter_id: 'c1', items: [finding({ severity: 'blocker' })],
      by_severity: { blocker: 1 }, by_category: { logic: 1 }, has_any_run: true, message: '还有阻塞。' });
    const onSummary = vi.fn();
    const view = render(<FindingsPanel chapterId="c1" refreshKey={0} onSummary={onSummary} />);
    await waitFor(() => expect(onSummary).toHaveBeenLastCalledWith({ total: 1, blockers: 1, checked: true }));
    mocks.findings.mockResolvedValueOnce({ chapter_id: 'c1', items: [], by_severity: {}, by_category: {},
      has_any_run: true, message: '当前意见已处理。' });
    view.rerender(<FindingsPanel chapterId="c1" refreshKey={1} onSummary={onSummary} />);
    await waitFor(() => expect(onSummary).toHaveBeenLastCalledWith({ total: 0, blockers: 0, checked: true }));
    expect(screen.queryByText('这里的动机没有交代')).toBeNull();
  });

  it('历史与候选筛选不改变当前待办计数，失效意见只能定位和回看', async () => {
    const current = finding({ finding_id: 'current', description: '当前稿意见', source_candidate_id: '候选 B', source_draft_hash: 'b'.repeat(64) });
    const old = finding({ finding_id: 'old', description: '旧稿阻塞', severity: 'blocker', revision_round: 1,
      source_candidate_id: '候选 A', source_draft_hash: 'a'.repeat(64),
      superseded_at: '2026-09-11T00:00:00Z', evidence: '原文片段', auto_fixable: true });
    mocks.findings.mockImplementation(async (_chapterId, options) => ({
      chapter_id: 'c1', items: options?.includeResolved ? [old, current] : [current],
      by_severity: { blocker: options?.includeResolved ? 1 : 0, major: 1 },
      by_category: { logic: options?.includeResolved ? 2 : 1 }, has_any_run: true,
      message: options?.includeResolved ? '含历史的审校记录。' : '当前一条待办。',
    }));
    const onSummary = vi.fn();
    const onLocate = vi.fn();
    const onRevise = vi.fn();
    render(<FindingsPanel chapterId="c1" onSummary={onSummary} onLocate={onLocate} onRevise={onRevise} />);
    await waitFor(() => expect(screen.getByText('当前稿意见')).toBeTruthy());
    expect(screen.queryByText('旧稿阻塞')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '查看历史意见' }));
    await waitFor(() => expect(screen.getByText('旧稿阻塞')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('筛选候选版本'), {
      target: { value: JSON.stringify(['候选 A', 'a'.repeat(64)]) },
    });
    expect(screen.queryByText('当前稿意见')).toBeNull();
    expect(screen.getByText('已失效 · 历史')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '查看修订' })).toBeNull();
    expect(screen.queryByText('可自动修复')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '定位原文' }));
    expect(onLocate).toHaveBeenCalledWith(old);
    expect(onRevise).not.toHaveBeenCalled();
    expect(onSummary).toHaveBeenLastCalledWith({ total: 1, blockers: 0, checked: true });
    fireEvent.click(screen.getByRole('button', { name: '返回当前待办' }));
    await waitFor(() => expect(screen.getByText('当前稿意见')).toBeTruthy());
    expect(screen.queryByText('旧稿阻塞')).toBeNull();
    expect(screen.getByRole('button', { name: '查看修订' })).toBeTruthy();
  });

  it('历史读取失败后仍可返回当前待办', async () => {
    mocks.findings.mockImplementation(async (_chapterId, options) => {
      if (options?.includeResolved) throw new Error('历史读取失败');
      return { chapter_id: 'c1', items: [], by_severity: {}, by_category: {}, has_any_run: false, message: '尚未完成审校。' };
    });
    render(<FindingsPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText('尚未完成审校。')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '查看历史意见' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('历史读取失败'));
    fireEvent.click(screen.getByRole('button', { name: '返回当前待办' }));
    await waitFor(() => expect(screen.getByText('尚未完成审校。')).toBeTruthy());
  });

  it('未选章节时不发请求，并说明要先选章节', () => {
    render(<FindingsPanel chapterId="" />);
    expect(mocks.findings).not.toHaveBeenCalled();
    expect(screen.getByText(/请先在左栏或顶栏选择章节/)).toBeTruthy();
  });

  it('直接显示后端给的说明，不自己拼「暂无数据」', async () => {
    mocks.findings.mockResolvedValue({
      chapter_id: 'c1', items: [], by_severity: {}, by_category: {},
      has_any_run: false, message: '这一章还没有跑过审校，因此没有意见可显示。',
    });
    render(<FindingsPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText(/还没有跑过审校/)).toBeTruthy());
    expect(screen.queryByText('暂无数据')).toBeNull();
  });

  it('有阻塞项时在标题上标出数量', async () => {
    mocks.findings.mockResolvedValue({
      chapter_id: 'c1',
      items: [finding({ severity: 'blocker', description: '主角在两个地方同时出现' })],
      by_severity: { blocker: 1, major: 0, minor: 0 }, by_category: { logic: 1 },
      has_any_run: true, message: '共 1 条待处理意见，其中 1 条是必须处理的阻塞项。',
    });
    render(<FindingsPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText('1 阻塞')).toBeTruthy());
    expect(screen.getByText('主角在两个地方同时出现')).toBeTruthy();
  });

  it('依据与建议默认收起，展开后才显示', async () => {
    mocks.findings.mockResolvedValue({
      chapter_id: 'c1',
      items: [finding({ evidence: '第 3 段与第 12 段矛盾', suggestion: '删掉第 3 段的时间描写' })],
      by_severity: { blocker: 0, major: 1, minor: 0 }, by_category: { logic: 1 },
      has_any_run: true, message: '共 1 条待处理意见。',
    });
    render(<FindingsPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText('查看依据与建议')).toBeTruthy());
    expect(screen.queryByText(/第 3 段与第 12 段矛盾/)).toBeNull();

    fireEvent.click(screen.getByText('查看依据与建议'));
    expect(screen.getByText(/第 3 段与第 12 段矛盾/)).toBeTruthy();
    expect(screen.getByText(/删掉第 3 段的时间描写/)).toBeTruthy();
  });

  it('读取失败时给出重试按钮', async () => {
    mocks.findings.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    render(<FindingsPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 503'));
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

describe('三视角审校面板', () => {
  it('综合审稿记录展示综合结果，不显示未执行的旧视角', async () => {
    mocks.review.mockResolvedValue({
      chapter_id: 'c1',
      perspectives: [{ agent_id: 'comprehensive_review', label: '综合审稿', has_run: true,
        items: [finding({ source_agent: 'reviewer_editor' })] }],
      message: '综合审稿已完成，共 1 条待处理意见。',
    });
    render(<ReviewPanel chapterId="c1" />);
    expect(await screen.findByRole('heading', { name: '综合审稿' })).toBeTruthy();
    expect(screen.queryByText('编辑视角')).toBeNull();
    expect(screen.queryByText('读者视角')).toBeNull();
    expect(screen.getByRole('listitem').textContent).toContain('综合审稿');
  });

  it('已有来源无意见与未运行明确区分，不把来源记录称为通过', async () => {
    mocks.review.mockResolvedValue({
      chapter_id: 'c1',
      perspectives: [
        { agent_id: 'reviewer_reader', label: '读者视角', has_run: true, items: [] },
        { agent_id: 'reviewer_professional', label: '专业视角', has_run: false, items: [] },
        { agent_id: 'reviewer_editor', label: '编辑视角', has_run: false, items: [] },
      ],
      message: '已跑过 1 个视角，都没有提出待处理意见。',
    });
    render(<ReviewPanel chapterId="c1" />);

    await waitFor(() => expect(screen.getByText('该来源无待处理意见')).toBeTruthy());
    // 两件相反的事必须显示成不同的话。
    expect(screen.getAllByText('未运行')).toHaveLength(2);
  });
});

describe('AI 味整改面板', () => {
  it('规则不依赖模型绑定，并与手动模型报告区分', async () => {
    mocks.aiStyle.mockResolvedValue({
      chapter_id: 'c1', items: [], auto_fixable_count: 0, slot_bound: false,
      message: '文风规则与统计检查无需绑定模型。当前没有可展示的整改记录，不代表当前稿已检查或没有问题。',
    });
    render(<AiStylePanel chapterId="c1" />);

    await waitFor(() => expect(screen.getByText('本地规则')).toBeTruthy());
    expect(screen.getByText(/无需绑定模型/)).toBeTruthy();
    expect(screen.getByText(/模型建议在手稿区/)).toBeTruthy();
    expect(screen.queryByText(/没有发现 AI 味问题/)).toBeNull();
  });

  it('可自动修复的条目带标记', async () => {
    mocks.aiStyle.mockResolvedValue({
      chapter_id: 'c1',
      items: [finding({ category: 'ai_style', auto_fixable: true, description: '「不禁」出现了 7 次' })],
      auto_fixable_count: 1, slot_bound: true,
      message: '共 1 条 AI 味整改项，其中 1 条可自动修复。',
    });
    render(<AiStylePanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText('可自动修复')).toBeTruthy());
    expect(screen.getByText('AI 味')).toBeTruthy();
  });
});

describe('伏笔提醒面板', () => {
  it('已过期的标出过期章数', async () => {
    mocks.foreshadow.mockResolvedValue({
      project_id: 'p1', current_chapter: 8, lookahead: 10,
      items: [{
        asset_id: 'a1', name: '黑焰印记的来历', summary: null, state: 'planted',
        hint_description: '左眼印记在夜里发烫', payoff_description: null,
        planted_in_chapter: 2, expected_payoff_chapter: 5,
        is_visible_to_reader: true, status: 'canon',
        chapters_until_due: -3, is_overdue: true,
      }],
      overdue_count: 1,
      message: '共 1 条伏笔待回收，其中 1 条已经过了预期回收章节（当前进度第 8 章）。',
    });
    render(<ForeshadowPanel projectId="p1" />);

    await waitFor(() => expect(screen.getByText('1 已过期')).toBeTruthy());
    expect(screen.getByText('已过期 3 章')).toBeTruthy();
    // 没写回收方案的要提示，否则容易变成填不上的坑。
    expect(screen.getByText(/容易变成填不上的坑/)).toBeTruthy();
  });
});

describe('叙事线状态面板', () => {
  it('一切正常时也要说明，不留空白', async () => {
    mocks.lines.mockResolvedValue({
      lines: [],
      health: {
        project_id: 'p1', current_chapter: 3, alerts: [],
        message: '当前没有停滞的进行中叙事线。',
      },
    });
    render(<NarrativeLinePanel projectId="p1" />);
    await waitFor(() => expect(screen.getByText('当前没有停滞的进行中叙事线。')).toBeTruthy());
    expect(screen.getByText('本项目还没有进行中的叙事线。')).toBeTruthy();
  });

  it('停滞的线单独列出并给出建议动作', async () => {
    mocks.lines.mockResolvedValue({
      lines: [],
      health: {
        project_id: 'p1', current_chapter: 30,
        alerts: [{
          line_asset_id: 'l1', title: '青岚宗复仇线', last_active_chapter: 8,
          current_chapter: 30, stall_threshold: 10, inactive_chapters: 22,
          state: 'active',
          message: '叙事线《青岚宗复仇线》已连续 22 章未推进，超过停滞阈值 10 章。',
          suggested_action: '请在后续近纲中安排推进这条叙事线。',
        }],
        message: '发现 1 条停滞叙事线，请在近纲中安排推进。',
      },
    });
    render(<NarrativeLinePanel projectId="p1" />);
    await waitFor(() => expect(screen.getByText('1 停滞')).toBeTruthy());
    expect(screen.getByText(/已连续 22 章未推进/)).toBeTruthy();
    expect(screen.getByText(/请在后续近纲中安排推进/)).toBeTruthy();
  });
});

describe('上下文来源面板', () => {
  it('没组装过上下文与「组装过但为空」区分开', async () => {
    mocks.context.mockResolvedValue(null);
    render(<ContextSourcePanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText(/还没有组装过上下文/)).toBeTruthy());
  });

  it('十类来源全列，未注入的显示「未注入」', async () => {
    mocks.context.mockResolvedValue({
      packet: {
        packet_id: 'pk1', project_id: 'p1', chapter_id: 'c1', job_id: 'j1',
        total_tokens: 5200, budget_limit: 8000, section_count: 4,
        truncated_count: 1, content_hash: 'abc', builder_version: '1',
        built_at: '2026-08-19T10:00:00+00:00',
      },
      breakdown: [
        {
          source_type: 'canon_facts', label: '正式事实', order: 1,
          section_count: 3, token_count: 4200, truncated_count: 0, untrimmable: true,
        },
        {
          source_type: 'semantic_search', label: '语义检索', order: 2,
          section_count: 0, token_count: 0, truncated_count: 0, untrimmable: false,
        },
      ],
    });
    render(<ContextSourcePanel chapterId="c1" />);

    await waitFor(() => expect(screen.getByText('正式事实')).toBeTruthy());
    // 没命中的那类也要在列表里，否则用户看不出它没启用。
    expect(screen.getByText('语义检索')).toBeTruthy();
    expect(screen.getByText('未注入')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('截断');
  });
});

describe('故事健康面板', () => {
  const emptyHealth = {
    project_id: 'p1', is_model_generated: false, open_conflicts: 0,
    open_blocker_conflicts: 0, committed_chapters: 0, total_chapters: 0,
    committed_words: 0, active_assertions: 0, pending_proposals: 0,
    unresolved_findings: {}, stalled_line_count: 0, overdue_foreshadow_count: 0,
    recent_metrics: [], attention_items: [],
    message: '还没有已提交的章节，健康统计暂时只能反映设定与提案。',
  };

  it('明确说明这不是模型评价', async () => {
    mocks.health.mockResolvedValue(emptyHealth);
    render(<HealthPanel projectId="p1" />);
    // 确定性计数被当成模型诊断会让用户过度信任它。
    await waitFor(() => expect(screen.getByText(/不是模型给出的评价/)).toBeTruthy());
  });

  it('待处理事项按后端给的顺序显示', async () => {
    mocks.health.mockResolvedValue({
      ...emptyHealth,
      committed_chapters: 12, total_chapters: 15, open_conflicts: 3,
      open_blocker_conflicts: 1, pending_proposals: 2,
      attention_items: ['1 个阻塞级事实冲突需要先处理', '2 个待处理事实冲突', '2 条设定提案待你确认'],
      message: '已提交 12 章。有 3 类事项需要你处理。',
    });
    render(<HealthPanel projectId="p1" />);

    await waitFor(() => expect(screen.getByText('3 项待处理')).toBeTruthy());
    const items = screen.getAllByRole('listitem').map(node => node.textContent);
    expect(items[0]).toBe('1 个阻塞级事实冲突需要先处理');
  });
});
