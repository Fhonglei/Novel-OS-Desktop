/**
 * 状态矩阵测试（J-a）。
 *
 * ## 头等要守的事：三种格子不能混
 *
 * 计数为 0 有两种含义——「查过、没问题」与「**根本没查**」。后者显示成前者是
 * 凭空捏造结论，而且不会报错：界面看起来一切正常，只是在说一件它不知道的事。
 *
 * 这不是边缘情况。`ai_style_detection` 是刻意的可选槽位（规格 3.1），用户没绑
 * 模型时它本来就不跑，未绑定必须在 UI 明示、不得静默跳过（AGENTS.md）。
 *
 * ## 第二件：不能出现分数
 *
 * 规格 17.2 禁止把百分制总分当唯一门禁，库层已强制（findings 表无 score 列）。
 * 界面层保持一致。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { FindingMatrixPanel } from '@/features/inspector/FindingMatrixPanel';
import { fetchChapterFindingMatrix, fetchChapterFindings } from '@/services/inspectorClient';
import type { ChapterFindingMatrix, Finding } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchChapterFindingMatrix: vi.fn(),
  fetchChapterFindings: vi.fn(),
}));

const matrixApi = vi.mocked(fetchChapterFindingMatrix);
const findingsApi = vi.mocked(fetchChapterFindings);

const CATEGORIES = [
  'logic', 'character', 'pacing', 'style', 'fact', 'redline', 'ai_style', 'naming',
];

function matrix(overrides: Partial<ChapterFindingMatrix> = {}): ChapterFindingMatrix {
  return {
    chapter_id: 'c1',
    cells: [],
    severities: ['blocker', 'major', 'minor'],
    categories: CATEGORIES,
    // 默认全部查过，各条用例只改自己关心的那一类。
    category_status: CATEGORIES.map(category => ({
      category, checked: true, reason: null,
    })),
    has_any_run: true,
    message: '共 0 条待处理意见。',
    ...overrides,
  };
}

function finding(overrides: Partial<Finding> = {}): Finding {
  return {
    finding_id: 'f1',
    job_id: 'j1',
    chapter_id: 'c1',
    source_agent: 'reviewer_editor',
    category: 'pacing',
    severity: 'blocker',
    finding_kind: 'defect',
    span_start: null,
    span_end: null,
    description: '这一段节奏塌了',
    evidence: null,
    suggestion: null,
    auto_fixable: false,
    resolved: false,
    revision_round: 0,
    created_at: '2026-08-22T00:00:00Z',
    ...overrides,
  } as Finding;
}

/** 取某一格的 <td>。表格是 3 行 × 8 列，按行列索引定位。 */
function cellAt(severity: string, category: string): HTMLElement {
  const rowIndex = ['blocker', 'major', 'minor'].indexOf(severity);
  const colIndex = CATEGORIES.indexOf(category);
  const rows = screen.getAllByRole('row');
  // 第 0 行是表头。每行第 0 个单元格是行名。
  const cells = rows[rowIndex + 1]!.querySelectorAll('td');
  return cells[colIndex] as HTMLElement;
}

beforeEach(() => {
  matrixApi.mockReset();
  matrixApi.mockResolvedValue(matrix());
  findingsApi.mockReset();
  findingsApi.mockResolvedValue({
    chapter_id: 'c1', items: [], by_severity: {}, by_category: {},
    has_any_run: true, message: '',
  });
});

async function renderPanel() {
  render(<FindingMatrixPanel chapterId="c1" />);
  await waitFor(() => expect(screen.getByText('状态矩阵')).toBeTruthy());
  await waitFor(() => expect(screen.getAllByRole('row').length).toBeGreaterThan(1));
}

describe('三种格子互不混淆', () => {
  it('查过没问题给「·」，没查过给「—」，两者外观不同', async () => {
    matrixApi.mockResolvedValue(matrix({
      category_status: CATEGORIES.map(category => ({
        category,
        checked: category !== 'ai_style',
        reason: category === 'ai_style' ? 'AI 味检测的能力槽位还没绑定模型。' : null,
      })),
    }));
    await renderPanel();

    const clean = cellAt('major', 'pacing');
    const unchecked = cellAt('major', 'ai_style');

    expect(clean.textContent).toContain('·');
    expect(unchecked.textContent).toContain('—');
    // 两重编码：字符之外还有类名差异，否则色觉障碍用户分不出来。
    expect(clean.className).toContain('is-clean');
    expect(unchecked.className).toContain('is-unchecked');
    expect(clean.className).not.toContain('is-unchecked');
  });

  it('没查过的格子把原因带在 title 上，读屏软件也读得到', async () => {
    matrixApi.mockResolvedValue(matrix({
      category_status: CATEGORIES.map(category => ({
        category,
        checked: category !== 'ai_style',
        reason: category === 'ai_style' ? 'AI 味检测的能力槽位还没绑定模型。' : null,
      })),
    }));
    await renderPanel();

    const cell = cellAt('blocker', 'ai_style');
    expect(cell.getAttribute('title')).toContain('槽位');
    // 只挂 title 不够：读屏用户不会去 hover。所以另有 sr-only 文本。
    expect(cell.textContent).toContain('没查过');
  });

  it('没查过压过「没问题」：这一类没查时即使没意见也不显示成没问题', async () => {
    /*
     * 优先级搞反的后果最隐蔽：一个没跑过审校的类别，因为「没有 finding」
     * 而被显示成「查过、没问题」。
     */
    matrixApi.mockResolvedValue(matrix({
      cells: [],
      category_status: CATEGORIES.map(category => ({
        category, checked: false, reason: '负责这一类的审校这一章还没跑过。',
      })),
    }));
    await renderPanel();

    for (const category of CATEGORIES) {
      const cell = cellAt('major', category);
      expect(cell.className, `${category} 应为没查过`).toContain('is-unchecked');
      expect(cell.textContent).not.toContain('·');
    }
  });

  it('整列没查过时列名也压暗', async () => {
    matrixApi.mockResolvedValue(matrix({
      category_status: CATEGORIES.map(category => ({
        category, checked: category !== 'naming',
        reason: category === 'naming' ? '还没有命名归一化这一步。' : null,
      })),
    }));
    await renderPanel();

    const header = screen.getByRole('columnheader', { name: '命名' });
    expect(header.className).toContain('is-unchecked');
    expect(screen.getByRole('columnheader', { name: '节奏' }).className)
      .not.toContain('is-unchecked');
  });

  it('图例把三种格子解释清楚', async () => {
    /*
     * 三者看起来只差一个字符，不解释用户分不出来。
     *
     * 查询限定在 `.matrix-legend` 里：「没查过」这几个字同时出现在图例和每个
     * 未查格子的读屏文本里，不限定会命中一堆节点——而那个失败信息指向的是
     * 查询写法，不是被测行为。
     */
    const { container } = render(<FindingMatrixPanel chapterId="c1" />);
    await waitFor(() => expect(container.querySelector('.matrix-legend')).not.toBeNull());
    const legend = container.querySelector('.matrix-legend') as HTMLElement;
    expect(legend.textContent).toContain('查过，没问题');
    expect(legend.textContent).toContain('没查过');
    // 「平」也要解释：它是限定语，不解释会被当成又一个类别。
    expect(legend.textContent).toContain('平庸项');
  });
});

describe('计数与点开', () => {
  it('矩阵请求同时携带来源、轮次和真实候选稿件，切换范围收起旧格子', async () => {
    const item = finding({ source_candidate_id: '候选 A', source_draft_hash: 'a'.repeat(64), revision_round: 2 });
    findingsApi.mockResolvedValue({ chapter_id: 'c1', items: [item], by_severity: {}, by_category: {}, has_any_run: true, message: '' });
    matrixApi.mockResolvedValue(matrix({
      cells: [{ severity: 'blocker', category: 'pacing', count: 1, defect_count: 1, flat_count: 0, finding_ids: ['f1'] }],
    }));
    await renderPanel();
    await userEvent.click(screen.getByRole('button', { name: /^1$/ }));
    expect(screen.getByText('这一段节奏塌了')).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText('筛选审阅来源'), 'reviewer_editor');
    await waitFor(() => expect(matrixApi).toHaveBeenLastCalledWith('c1', { sourceAgent: 'reviewer_editor' }));
    expect(screen.queryByText('这一段节奏塌了')).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText('筛选审阅轮次'), '2');
    await userEvent.selectOptions(screen.getByLabelText('筛选候选版本'), JSON.stringify(['候选 A', 'a'.repeat(64)]));
    await waitFor(() => expect(matrixApi).toHaveBeenLastCalledWith('c1', {
      sourceAgent: 'reviewer_editor', revisionRound: 2, sourceCandidateId: '候选 A', sourceDraftHash: 'a'.repeat(64),
    }));
    await userEvent.click(screen.getByRole('button', { name: '清除筛选' }));
    await waitFor(() => expect(matrixApi).toHaveBeenLastCalledWith('c1', {}));
  });

  it('空意见轮仍可筛选候选和来源，历史矩阵里的旧意见不可修订', async () => {
    const old = finding({ superseded_at: '2026-09-11T00:00:00Z', evidence: '原稿片段',
      source_candidate_id: '候选 A', source_draft_hash: 'a'.repeat(64) });
    findingsApi.mockImplementation(async (_chapterId, options) => ({
      chapter_id: 'c1', items: options?.includeResolved ? [old] : [], by_severity: {}, by_category: {}, has_any_run: true, message: '',
      review_rounds: [{ review_id: 'empty-review', job_id: 'j1', completed_at: '2026-09-11', review_batch_id: 'batch',
        source_candidate_id: '候选 B', source_draft_hash: 'b'.repeat(64), revision_round: 1,
        checked_sources: ['redline_checker'], superseded_at: null }],
    }));
    matrixApi.mockImplementation(async (_chapterId, options) => matrix({ cells: options?.includeResolved
      ? [{ severity: 'blocker', category: 'pacing', count: 1, defect_count: 1, flat_count: 0, finding_ids: ['f1'] }] : [],
    }));
    const onRevise = vi.fn();
    const onLocate = vi.fn();
    render(<FindingMatrixPanel chapterId="c1" onRevise={onRevise} onLocate={onLocate} />);
    await waitFor(() => expect(screen.getByRole('option', { name: '红线检查' })).toBeTruthy());
    expect(screen.getByRole('option', { name: /候选 B/ })).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: '查看历史意见' }));
    await waitFor(() => expect(matrixApi).toHaveBeenLastCalledWith('c1', { includeResolved: true }));
    await userEvent.click(await screen.findByRole('button', { name: /^1$/ }));
    expect(screen.getByText('已失效 · 历史')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '查看修订' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '定位原文' }));
    expect(onLocate).toHaveBeenCalledWith(old);
    expect(onRevise).not.toHaveBeenCalled();
  });

  it('旧记录覆盖未知时仍能点开已有意见，不把它们藏进未查状态', async () => {
    findingsApi.mockResolvedValue({ chapter_id: 'c1', items: [finding()], by_severity: {}, by_category: {}, has_any_run: true, message: '' });
    matrixApi.mockResolvedValue(matrix({
      category_status: CATEGORIES.map(category => ({ category, checked: false, reason: '版本来源未记录' })),
      cells: [{ severity: 'blocker', category: 'pacing', count: 1, defect_count: 1, flat_count: 0, finding_ids: ['f1'] }],
    }));
    await renderPanel();
    await userEvent.click(screen.getByRole('button', { name: /^1$/ }));
    expect(screen.getByText('这一段节奏塌了')).toBeTruthy();
    expect(cellAt('minor', 'pacing').textContent).toContain('没查过');
  });

  it('有意见的格子显示数量，点开只列这一格的意见', async () => {
    matrixApi.mockResolvedValue(matrix({
      cells: [
        { severity: 'blocker', category: 'pacing', count: 2,
          defect_count: 2, flat_count: 0, finding_ids: ['f1', 'f2'] },
        { severity: 'minor', category: 'logic', count: 1,
          defect_count: 1, flat_count: 0, finding_ids: ['f3'] },
      ],
      message: '共 3 条待处理意见。',
    }));
    findingsApi.mockResolvedValue({
      chapter_id: 'c1',
      items: [
        finding({ finding_id: 'f1', description: '节奏问题甲' }),
        finding({ finding_id: 'f2', description: '节奏问题乙' }),
        finding({ finding_id: 'f3', category: 'logic', severity: 'minor',
                  description: '逻辑问题丙' }),
      ],
      by_severity: {}, by_category: {}, has_any_run: true, message: '',
    });
    await renderPanel();

    await userEvent.click(screen.getByRole('button', { name: /^2/ }));

    expect(screen.getByText('节奏问题甲')).toBeTruthy();
    expect(screen.getByText('节奏问题乙')).toBeTruthy();
    // 关键：不是把全部意见都列出来。
    expect(screen.queryByText('逻辑问题丙')).toBeNull();
  });

  it('再点一次收起', async () => {
    matrixApi.mockResolvedValue(matrix({
      cells: [{ severity: 'blocker', category: 'pacing', count: 1,
                defect_count: 1, flat_count: 0, finding_ids: ['f1'] }],
    }));
    findingsApi.mockResolvedValue({
      chapter_id: 'c1', items: [finding()], by_severity: {}, by_category: {},
      has_any_run: true, message: '',
    });
    await renderPanel();

    const button = screen.getByRole('button', { name: /^1/ });
    await userEvent.click(button);
    expect(screen.getByText('这一段节奏塌了')).toBeTruthy();
    await userEvent.click(button);
    expect(screen.queryByText('这一段节奏塌了')).toBeNull();
  });

  it('平庸项与缺陷项分开标注', async () => {
    /*
     * `finding_kind` 与 severity 完全正交（规格增补文档 4.3）。
     * `blocker/flat`（没错但完不成叙事功能）与 `blocker/defect`（有错）
     * 要用户做的事不一样，合成一个数字会把规格刻意分开的两件事并回去。
     */
    matrixApi.mockResolvedValue(matrix({
      cells: [{ severity: 'blocker', category: 'pacing', count: 3,
                defect_count: 1, flat_count: 2, finding_ids: ['f1', 'f2', 'f3'] }],
    }));
    await renderPanel();
    expect(screen.getByText('1错2平')).toBeTruthy();
  });

  it('阻塞项在标题上给出计数', async () => {
    matrixApi.mockResolvedValue(matrix({
      cells: [{ severity: 'blocker', category: 'redline', count: 2,
                defect_count: 2, flat_count: 0, finding_ids: ['f1', 'f2'] }],
    }));
    await renderPanel();
    expect(screen.getByText('2 阻塞')).toBeTruthy();
  });
});

describe('不做评分（规格 17.2）', () => {
  it('界面上没有任何 0-100 分数或星级', async () => {
    /*
     * 同一章跑两次得 84 和 91，那 7 分之差是采样噪声；而看到「节奏 84」的用户
     * 不会再去读那三条可动手改的意见——分数会把 findings 挤掉。
     */
    matrixApi.mockResolvedValue(matrix({
      cells: [{ severity: 'major', category: 'pacing', count: 4,
                defect_count: 4, flat_count: 0, finding_ids: ['f1'] }],
    }));
    const { container } = render(<FindingMatrixPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByText('状态矩阵')).toBeTruthy());

    const text = container.textContent ?? '';
    expect(text).not.toMatch(/\b\d{2,3}\s*分\b/);
    expect(text).not.toMatch(/评分|总分|★|☆/);
  });
});

describe('空态与失败', () => {
  it('全新章节说清「还没跑过」，不显示成一片没问题', async () => {
    matrixApi.mockResolvedValue(matrix({
      has_any_run: false,
      cells: [],
      category_status: CATEGORIES.map(category => ({
        category, checked: false, reason: '负责这一类的审校这一章还没跑过。',
      })),
      message: '这一章还没跑过任何审校，所以每一格都是「没查过」。',
    }));
    await renderPanel();
    expect(screen.getByText(/还没跑过任何审校/)).toBeTruthy();
  });

  it('没有章节时不发请求', async () => {
    render(<FindingMatrixPanel chapterId="" />);
    await waitFor(() => expect(screen.getByText(/选一章之后/)).toBeTruthy());
    expect(matrixApi).not.toHaveBeenCalled();
  });

  it('读取失败给原因与重试', async () => {
    matrixApi.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<FindingMatrixPanel chapterId="c1" />);
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});
