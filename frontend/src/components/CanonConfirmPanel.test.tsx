/**
 * Canon 确认的守卫测试（交接文档阶段 3 要求新增）。
 *
 * ## 为什么这一屏需要专门的守卫
 *
 * 后端有架构守卫（`test_architecture_guards.py`）钉住「`backend/agents/`
 * 不许碰数据库」，但那管不到前端。前端绕过 Canon 闸门不会被任何测试自动拦住，
 * 而这一屏是本产品唯一的 Canon 写入口（最高原则 11）。
 *
 * 所以这里逐条钉住闸门本身：
 *
 * 1. 冲突项默认不勾选，且勾不上（规格 18.4）
 * 2. 「全选」绝不把冲突项选进去
 * 3. blocker 级冲突未处理时**不能提交**，且说明为什么
 * 4. 人审闸门未通过时不能提交
 * 5. 详情里没有任何绕过确认的「直接写入」按钮
 * 6. Canon 状态只用四种措辞，不出现「已保存 / 已同步 / 已生效」
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CanonConfirmPanel } from '@/components/CanonConfirmPanel';
import type { CanonChangeProposal, ConflictView, PrepareCommitResponse } from '@/types/phase9';

const prepareCommit = vi.fn();
const fetchPostcommitTasks = vi.fn();
const commitChapter = vi.fn();
const markConflictIntentional = vi.fn();
const fetchUnappliedMemoryUpdates = vi.fn();
const applyMemoryUpdates = vi.fn();

vi.mock('@/services/phase9Client', () => ({
  prepareCommit: (...args: unknown[]) => prepareCommit(...args),
  fetchPostcommitTasks: (...args: unknown[]) => fetchPostcommitTasks(...args),
  commitChapter: (...args: unknown[]) => commitChapter(...args),
  applyMemoryUpdates: (...args: unknown[]) => applyMemoryUpdates(...args),
  markConflictIntentional: (...args: unknown[]) => markConflictIntentional(...args),
  fetchUnappliedMemoryUpdates: (...args: unknown[]) => fetchUnappliedMemoryUpdates(...args),
  retryPostcommitTask: vi.fn(),
  runPostcommitTasks: vi.fn(),
}));

beforeEach(() => {
  prepareCommit.mockReset();
  fetchPostcommitTasks.mockReset();
  commitChapter.mockReset();
  markConflictIntentional.mockReset();
  fetchUnappliedMemoryUpdates.mockReset();
  applyMemoryUpdates.mockReset();
  fetchPostcommitTasks.mockResolvedValue({ items: [], pending_count: 0, message: null });
  fetchUnappliedMemoryUpdates.mockResolvedValue({
    items: [], total_updates: 0, message: '没有未应用的记忆更新。',
  });
});

function proposalStub(
  overrides: Partial<CanonChangeProposal> & { proposal_id: string },
): CanonChangeProposal {
  return {
    kind: 'asset',
    project_id: 'project-1',
    chapter_id: 'chapter-1',
    source_id: `src-${overrides.proposal_id}`,
    entity_label: '林烬',
    attribute: '位置',
    old_value: '青岚城',
    new_value: '黑风谷',
    source: '第 12 章',
    conflict_id: null,
    conflict_status: 'none',
    status: 'candidate',
    created_at: '2026-08-17T00:00:00Z',
    selected_by_default: true,
    ...overrides,
  };
}

function conflictStub(overrides: Partial<ConflictView> & { conflict_id: string }): ConflictView {
  return {
    project_id: 'project-1',
    chapter_id: 'chapter-1',
    conflict_type: 'continuity',
    severity: 'major',
    description: '苏挽在第 9 章已离开黑风谷。',
    resolution: 'open',
    resolution_reason: null,
    created_at: '2026-08-17T00:00:00Z',
    ...overrides,
  };
}

function response(overrides: Partial<PrepareCommitResponse> = {}): PrepareCommitResponse {
  return {
    chapter_id: 'chapter-1',
    project_id: 'project-1',
    job_id: null,
    draft_hash: 'a'.repeat(64),
    chapter_status: 'draft',
    awaiting_explicit_commit: true,
    blocker_count: 0,
    message: null,
    proposals: [
      proposalStub({ proposal_id: 'normal-default' }),
      proposalStub({
        proposal_id: 'conflict-default',
        entity_label: '苏挽',
        conflict_id: 'conflict-1',
        conflict_status: 'open',
        // 后端把冲突项标成默认选中时，前端必须以自己为准，不跟着错。
        selected_by_default: true,
      }),
    ],
    conflicts: [conflictStub({ conflict_id: 'conflict-1' })],
    ...overrides,
  };
}

function renderPanel(props: {
  onEditDraft?: () => void;
  projectId?: string;
  onOpenChapter?: (chapterId: string) => void;
  onReviewChapter?: () => Promise<void>;
  onError?: (message: string | null) => void;
} = {}) {
  return render(<CanonConfirmPanel
    chapterId="chapter-1"
    disabled={false}
    onBusyChange={vi.fn()}
    onNotice={vi.fn()}
    onError={props.onError ?? vi.fn()}
    onEditDraft={props.onEditDraft}
    onReviewChapter={props.onReviewChapter}
    projectId={props.projectId}
    onOpenChapter={props.onOpenChapter}
  />);
}

/** 读一遍清单，返回 user 句柄。 */
async function load(
  prepared: PrepareCommitResponse = response(),
  props: Parameters<typeof renderPanel>[0] = {},
) {
  prepareCommit.mockResolvedValue(prepared);
  const user = userEvent.setup();
  renderPanel(props);
  await user.click(screen.getByRole('button', { name: '读取确认清单' }));
  await waitFor(() => expect(screen.getByRole('checkbox', { name: /林烬/ })).toBeTruthy());
  return user;
}

describe('冲突项必须显式处理（规格 18.4）', () => {
  it('冲突项即使后端标为默认选中，也默认未勾选且不可勾', async () => {
    await load();

    const normal = screen.getByRole('checkbox', { name: /林烬/ }) as HTMLInputElement;
    const conflict = screen.getByRole('checkbox', { name: /苏挽/ }) as HTMLInputElement;
    expect(normal.checked).toBe(true);
    expect(conflict.checked).toBe(false);
    expect(conflict.disabled).toBe(true);
  });

  it('全选无冲突项绝不把冲突项选进去', async () => {
    const user = await load();
    await user.click(screen.getByRole('button', { name: '取消全选' }));
    await user.click(screen.getByRole('button', { name: '全选无冲突项' }));

    expect((screen.getByRole('checkbox', { name: /林烬/ }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole('checkbox', { name: /苏挽/ }) as HTMLInputElement).checked).toBe(false);
  });

  it('冲突项照常显示而不是被隐藏——隐藏会让「有冲突」这个信息消失', async () => {
    await load();
    expect(screen.getByText(/苏挽在第 9 章已离开黑风谷/)).toBeTruthy();
    expect(screen.getByText(/1 项冲突未处理/)).toBeTruthy();
  });

  it('冲突项给出处理出口，且「标记为有意为之」要填原因', async () => {
    const promptSpy = vi.spyOn(window, 'prompt').mockReturnValue('姬夜璃是秘密返回，后文交代');
    markConflictIntentional.mockResolvedValue(conflictStub({
      conflict_id: 'conflict-1', resolution: 'intentional',
    }));
    const user = await load();

    await user.click(screen.getByRole('button', { name: '标记为有意为之' }));
    expect(promptSpy).toHaveBeenCalled();
    await waitFor(() => expect(markConflictIntentional)
      .toHaveBeenCalledWith('conflict-1', '姬夜璃是秘密返回，后文交代'));
    promptSpy.mockRestore();
  });

  it('原因留空则不提交标记——没有原因的 Canon 变更等于没留痕', async () => {
    const promptSpy = vi.spyOn(window, 'prompt').mockReturnValue('   ');
    const user = await load();

    await user.click(screen.getByRole('button', { name: '标记为有意为之' }));
    expect(markConflictIntentional).not.toHaveBeenCalled();
    promptSpy.mockRestore();
  });

  it('已处理的冲突不再显示处理按钮，但仍写明处理方式', async () => {
    await load(response({
      conflicts: [conflictStub({
        conflict_id: 'conflict-1', resolution: 'intentional', resolution_reason: '秘密返回',
      })],
    }));

    expect(screen.queryByRole('button', { name: '标记为有意为之' })).toBeNull();
    expect(screen.getByText(/有意为之/)).toBeTruthy();
    expect(screen.getByText(/秘密返回/)).toBeTruthy();
  });
});

describe('未处理不能提交', () => {
  it('blocker 级冲突未处理时提交按钮禁用，并说明原因', async () => {
    await load(response({
      blocker_count: 1,
      conflicts: [conflictStub({ conflict_id: 'conflict-1', severity: 'blocker' })],
    }));

    const submit = screen.getByRole('button', { name: /确认正文与|只确认正文/ }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    // 置灰但不说为什么，等于让用户去猜（规格 18.5）。
    expect(screen.getByText(/有 1 条阻断级冲突未处理/)).toBeTruthy();
  });

  it('人审闸门未通过时不能提交', async () => {
    await load(response({ awaiting_explicit_commit: false }));

    const submit = screen.getByRole('button', { name: /确认正文与|只确认正文/ }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(screen.getByText(/还没通过人审闸门/)).toBeTruthy();
  });

  it('闸门未通过时给出「审校本章」：手写或导入的章节只有这条路能走到提交', async () => {
    const onReviewChapter = vi.fn().mockResolvedValue(undefined);
    const user = await load(response({ awaiting_explicit_commit: false }), { onReviewChapter });

    expect(screen.getByText(/先点「审校本章」/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '审校本章' }));
    expect(onReviewChapter).toHaveBeenCalledTimes(1);
  });

  it('发起审校失败时如实报错，按钮恢复可点', async () => {
    const onError = vi.fn();
    const onReviewChapter = vi.fn().mockRejectedValue(new Error('这一章还没有正文，没有可审校的内容。'));
    const user = await load(response({ awaiting_explicit_commit: false }), { onReviewChapter, onError });

    await user.click(screen.getByRole('button', { name: '审校本章' }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith('这一章还没有正文，没有可审校的内容。'));
    expect((screen.getByRole('button', { name: '审校本章' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('已通过人审或没接出口时不显示「审校本章」', async () => {
    await load(response({ awaiting_explicit_commit: true }), { onReviewChapter: vi.fn() });
    expect(screen.queryByRole('button', { name: '审校本章' })).toBeNull();
  });

  it('没接审校出口时不画一个点了没反应的按钮', async () => {
    await load(response({ awaiting_explicit_commit: false }));
    expect(screen.queryByRole('button', { name: '审校本章' })).toBeNull();
  });

  it('通过人审后取消全部设定变化仍可只确认正文', async () => {
    const user = await load();
    await user.click(screen.getByRole('button', { name: '取消全选' }));

    const submit = screen.getByRole('button', { name: /确认正文与|只确认正文/ }) as HTMLButtonElement;
    expect(submit.disabled).toBe(false);
    expect(submit.textContent).toBe('只确认正文');
  });

  it('没有设定提案时允许显式确认正文，并发送空提案列表', async () => {
    prepareCommit.mockResolvedValue(response({ proposals: [], conflicts: [], blocker_count: 0, awaiting_explicit_commit: true }));
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    commitChapter.mockResolvedValue({ message: '正文已确认', postcommit: null, postcommit_tasks_scheduled: 0 });
    renderPanel();
    await userEvent.click(screen.getByRole('button', { name: '读取确认清单' }));
    const submit = await screen.findByRole('button', { name: '只确认正文' });
    expect((submit as HTMLButtonElement).disabled).toBe(false);
    await userEvent.click(submit);
    await waitFor(() => expect(commitChapter).toHaveBeenCalledWith('chapter-1', expect.any(String), []));
  });

  it('提交前必须二次确认，取消则不发请求', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const user = await load();

    await user.click(screen.getByRole('button', { name: /确认正文与|只确认正文/ }));
    expect(confirmSpy).toHaveBeenCalled();
    expect(commitChapter).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it('确认后只提交勾选的那些，冲突项的 id 不在请求里', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    commitChapter.mockResolvedValue({
      chapter_id: 'chapter-1', word_count: 100, version_number: 2, assets_updated: 1,
      truth_events_written: 0, fact_assertions_written: 0, assertions_closed: 0,
      postcommit_tasks_scheduled: 2, idempotent: false, message: null,
    });
    const user = await load();

    await user.click(screen.getByRole('button', { name: /确认正文与|只确认正文/ }));
    await waitFor(() => expect(commitChapter).toHaveBeenCalled());

    const [, , ids] = commitChapter.mock.calls[0] as [string, string, string[]];
    expect(ids).toEqual(['normal-default']);
    expect(ids).not.toContain('conflict-default');
    confirmSpy.mockRestore();
  });
});

/**
 * 已提交章节的记忆更新。
 *
 * 补丁由提交后闭环产出、挂在已提交的章上。此前这一屏对已提交章节仍只给
 * 「确认正文」——走章提交，而后端对已提交章节只返回幂等结果，勾了也白勾。
 */
describe('已提交章节补应用记忆更新', () => {
  function committedResponse(): PrepareCommitResponse {
    return response({
      chapter_status: 'committed',
      awaiting_explicit_commit: false,
      message: '本章已提交。还有 1 笔记忆更新（提交后闭环提取）待你确认。',
      proposals: [
        proposalStub({ proposal_id: 'mem-1', kind: 'memory_patch', attribute: '修为' }),
        proposalStub({
          proposal_id: 'mem-conflict', kind: 'memory_patch', entity_label: '苏挽',
          conflict_id: 'conflict-1', conflict_status: 'open',
        }),
        // 资产提案在已提交章节上不能单独写：它只能随章提交。
        proposalStub({ proposal_id: 'asset-late', kind: 'asset', entity_label: '青岚城' }),
      ],
    });
  }

  it('按钮变成「应用记忆更新」，不再出现走章提交的「确认正文」', async () => {
    await load(committedResponse());
    expect(screen.getByRole('button', { name: /应用 1 笔记忆更新/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /确认正文/ })).toBeNull();
  });

  it('只有无冲突的记忆更新可勾，资产与冲突项都勾不上', async () => {
    await load(committedResponse());
    expect((screen.getByRole('checkbox', { name: /林烬/ }) as HTMLInputElement).disabled).toBe(false);
    expect((screen.getByRole('checkbox', { name: /青岚城/ }) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('checkbox', { name: /苏挽/ }) as HTMLInputElement).disabled).toBe(true);
  });

  it('确认后走 applyMemoryUpdates 且只带勾选的记忆更新，不调用章提交', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    applyMemoryUpdates.mockResolvedValue({
      chapter_id: 'chapter-1', fact_assertions_written: 1, assertions_closed: 0,
      message: '已写入 1 笔记忆更新。',
    });
    const user = await load(committedResponse());

    await user.click(screen.getByRole('button', { name: /应用 1 笔记忆更新/ }));

    await waitFor(() => expect(applyMemoryUpdates).toHaveBeenCalledWith('chapter-1', ['mem-1']));
    expect(commitChapter).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it('一笔都不勾时不能应用，并说明原因', async () => {
    const user = await load(committedResponse());
    await user.click(screen.getByRole('button', { name: '取消全选' }));
    const apply = screen.getByRole('button', { name: /应用 0 笔记忆更新/ }) as HTMLButtonElement;
    expect(apply.disabled).toBe(true);
    expect(apply.title).toContain('勾选要应用的记忆更新');
  });
});

describe('闸门措辞', () => {
  it('顶部常驻「草稿不是事实」，并说明设定变化需要作者确认', async () => {
    await load();
    expect(screen.getByText(/草稿不是事实/)).toBeTruthy();
    expect(screen.getByText(/只有你在这里接受的变化才会成为已确认设定/)).toBeTruthy();
    expect(screen.getByText(/Agent 提案 → 你确认 → 已确认设定/)).toBeTruthy();
  });

  it('Canon 状态只用四种措辞，不出现绕开 Canon 概念的说法', async () => {
    const { container } = render(<CanonConfirmPanel
      chapterId="chapter-1" disabled={false}
      onBusyChange={vi.fn()} onNotice={vi.fn()} onError={vi.fn()}
    />);
    prepareCommit.mockResolvedValue(response({
      proposals: [
        proposalStub({ proposal_id: 'p1', status: 'candidate' }),
        proposalStub({ proposal_id: 'p2', status: 'confirmed', entity_label: '甲' }),
        proposalStub({ proposal_id: 'p3', status: 'rejected', entity_label: '乙' }),
        proposalStub({ proposal_id: 'p4', status: 'applied', entity_label: '丙' }),
        proposalStub({ proposal_id: 'p5', status: 'proposed', entity_label: '丁' }),
      ],
      conflicts: [],
    }));
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: '读取确认清单' }));
    await waitFor(() => expect(screen.getAllByText('待确认').length).toBeGreaterThan(0));

    const text = container.textContent ?? '';
    // 这三种说法会让用户以为「点了保存就写进去了」，绕开 Canon 这个概念。
    expect(text).not.toContain('已同步');
    expect(text).not.toContain('已生效');
    expect(text).not.toMatch(/已保存(?!到 v)/);
    // 四种允许的措辞。
    expect(screen.getAllByText('待确认').length).toBe(2);   // candidate + proposed
    expect(screen.getAllByText('已确认').length).toBe(2);   // confirmed + applied
    expect(screen.getAllByText('已拒绝').length).toBe(1);
  });

  it('没有提案时说「无 Canon 变更」，不说「暂无数据」', async () => {
    prepareCommit.mockResolvedValue(response({ proposals: [], conflicts: [] }));
    const user = userEvent.setup();
    renderPanel();

    await user.click(screen.getByRole('button', { name: '读取确认清单' }));
    expect(await screen.findByText('无 Canon 变更')).toBeTruthy();
  });

  it('已确认与已拒绝的提案不可再勾选', async () => {
    prepareCommit.mockResolvedValue(response({
      proposals: [
        proposalStub({ proposal_id: 'p2', status: 'confirmed', entity_label: '甲' }),
        proposalStub({ proposal_id: 'p3', status: 'rejected', entity_label: '乙' }),
      ],
      conflicts: [],
    }));
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: '读取确认清单' }));

    await waitFor(() => expect(screen.getByRole('checkbox', { name: /甲/ })).toBeTruthy());
    expect((screen.getByRole('checkbox', { name: /甲/ }) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('checkbox', { name: /乙/ }) as HTMLInputElement).disabled).toBe(true);
  });
});

describe('没有绕过闸门的入口', () => {
  it('界面里不存在「直接写入」这类跳过确认的按钮', async () => {
    await load();
    for (const name of [/^直接写入/, /^跳过确认/, /^全部接受$/, /^自动确认/]) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });

  it('「修改本章正文」不传回调时不渲染，避免点了没反应', async () => {
    await load();
    expect(screen.queryByRole('button', { name: '修改本章正文' })).toBeNull();
  });

  it('传了回调则「修改本章正文」可用，点它回到手稿', async () => {
    const onEditDraft = vi.fn();
    prepareCommit.mockResolvedValue(response());
    const user = userEvent.setup();
    renderPanel({ onEditDraft });
    await user.click(screen.getByRole('button', { name: '读取确认清单' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '修改本章正文' })).toBeTruthy());

    await user.click(screen.getByRole('button', { name: '修改本章正文' }));
    expect(onEditDraft).toHaveBeenCalled();
  });
});

describe('后处理任务清单说的是中文', () => {
  /** 一条任务行。默认是四项要模型槽位之一，失败是它的常态入口。 */
  function taskStub(overrides: Record<string, unknown> = {}) {
    return {
      task_id: 'task-1',
      chapter_id: 'chapter-1',
      project_id: 'project-1',
      task_type: 'near_term_outline',
      status: 'failed',
      attempt_count: 1,
      last_error: '近纲滚动更新需要大纲导演 Agent，planning_reasoning 槽位未绑定模型。',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      ...overrides,
    };
  }

  it('任务名与状态都是中文，不把库里的键名摆给用户', async () => {
    fetchPostcommitTasks.mockResolvedValue({
      items: [taskStub(), taskStub({ task_id: 'task-2', task_type: 'summary', status: 'pending', last_error: null })],
      pending_count: 2,
      message: null,
    });
    await load();

    const text = document.body.textContent ?? '';
    expect(text).toContain('近纲滚动更新');
    expect(text).toContain('章节摘要');
    expect(text).toContain('失败');
    expect(text).toContain('待执行');
    // 键名不该出现在正文里。`task-failed` 这类 className 不算——查的是文本。
    expect(text).not.toContain('near_term_outline');
    expect(text).not.toContain('pending');
  });

  it('未知任务类型原样显示键名，而不是显示空白', async () => {
    // 后端将来加第十一项时，前端应该还能查得出是哪一项。
    fetchPostcommitTasks.mockResolvedValue({
      items: [taskStub({ task_type: 'brand_new_task' })],
      pending_count: 1,
      message: null,
    });
    await load();

    expect(document.body.textContent).toContain('brand_new_task');
  });

  it('失败原因照原样显示，用户才知道去绑哪个槽位', async () => {
    fetchPostcommitTasks.mockResolvedValue({
      items: [taskStub()],
      pending_count: 1,
      message: null,
    });
    await load();

    expect(document.body.textContent).toContain('planning_reasoning');
  });
});

describe('读取失败要说清数据有没有丢', () => {
  it('读取失败时明确 Canon 没被改动，并给重试', async () => {
    prepareCommit.mockRejectedValue(new Error('HTTP 503'));
    const user = userEvent.setup();
    renderPanel();

    await user.click(screen.getByRole('button', { name: '读取确认清单' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 503');
    expect(alert.textContent).toContain('Canon 没有被改动');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

/**
 * 历史遗留的未应用记忆更新。
 *
 * 它要解决的是「看不见」：补丁的确认入口只有章提交这一份清单，且只列该章，
 * 所以早先没勾的更新此后不再出现在任何界面上。这一节是它唯一的出口。
 */
describe('历史遗留的记忆更新', () => {
  const BACKLOG = {
    items: [{
      entity_id: 'asset-1',
      entity_label: '林烬',
      earliest_chapter: 12,
      updates: [
        {
          patch_id: 'p-1', chapter_id: 'chapter-12', chapter_number: 12,
          field: '修为', old_value: '炼气三层', new_value: '炼气五层',
          source: '本章事实提取', created_at: '2026-01-01T00:00:00Z',
        },
        {
          patch_id: 'p-2', chapter_id: 'chapter-1', chapter_number: 40,
          field: '所在位置', old_value: '青岚城', new_value: '黑风谷',
          source: '本章事实提取', created_at: '2026-02-01T00:00:00Z',
        },
      ],
    }],
    total_updates: 2,
    message: '有 2 笔记忆更新尚未应用，涉及 1 个实体。',
  };

  it('不用先读取当前章的清单就能看到积压', async () => {
    // 分开加载正是重点：跨章积压不该因为当前章没读取而看不见。
    fetchUnappliedMemoryUpdates.mockResolvedValue(BACKLOG);
    renderPanel({ projectId: 'project-1' });

    expect(await screen.findByText(/历史遗留的记忆更新（2 笔 · 1 个实体）/)).toBeTruthy();
    expect(screen.getByText('林烬')).toBeTruthy();
    expect(screen.getByText('最早第 12 章')).toBeTruthy();
    expect(screen.getByText(/炼气三层 → 炼气五层/)).toBeTruthy();
  });

  it('不给项目 id 就整节不渲染', async () => {
    renderPanel();
    await waitFor(() => expect(fetchUnappliedMemoryUpdates).not.toHaveBeenCalled());
    expect(screen.queryByText(/历史遗留的记忆更新/)).toBeNull();
  });

  it('没有积压时整节不渲染，不留一句「暂无」占位', async () => {
    renderPanel({ projectId: 'project-1' });
    await waitFor(() => expect(fetchUnappliedMemoryUpdates).toHaveBeenCalledWith('project-1'));
    expect(screen.queryByText(/历史遗留的记忆更新/)).toBeNull();
  });

  it('跳转按钮只给别的章，当前章不给', async () => {
    // chapter-1 是当前章：那一笔在下面的清单里就能勾，跳转按钮点了没反应。
    fetchUnappliedMemoryUpdates.mockResolvedValue(BACKLOG);
    const onOpenChapter = vi.fn();
    renderPanel({ projectId: 'project-1', onOpenChapter });

    await screen.findByText('林烬');
    const buttons = screen.getAllByRole('button', { name: '去这一章' });
    expect(buttons).toHaveLength(1);
    await userEvent.setup().click(buttons[0] as HTMLButtonElement);
    expect(onOpenChapter).toHaveBeenCalledWith('chapter-12');
  });

  it('不提供任何跨章批量应用的入口（最高原则 12、13）', async () => {
    fetchUnappliedMemoryUpdates.mockResolvedValue(BACKLOG);
    renderPanel({ projectId: 'project-1', onOpenChapter: vi.fn() });

    await screen.findByText('林烬');
    const labels = screen.getAllByRole('button').map(node => node.textContent ?? '');
    expect(labels.some(text => /全部应用|批量应用|一键应用/.test(text))).toBe(false);
    // 措辞要说清写入是逐章的：到那一章勾选并应用，而不是在这里一次写完。
    expect(screen.getByText(/到对应章节的确认清单里勾选/)).toBeTruthy();
  });

  it('积压拉不到只在那一节里说，不挡住当前章的提交', async () => {
    fetchUnappliedMemoryUpdates.mockRejectedValue(new Error('HTTP 503'));
    prepareCommit.mockResolvedValue(response());
    const user = userEvent.setup();
    renderPanel({ projectId: 'project-1' });

    expect(await screen.findByText(/没能读取历史未应用的记忆更新/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '读取确认清单' }));
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /林烬/ })).toBeTruthy());
    expect(screen.getByRole('button', { name: /确认正文与|只确认正文/ })).toBeTruthy();
  });
});


it('手写正文可选择专项复核，未选的专项不发送', async () => {
  const onReviewChapter = vi.fn().mockResolvedValue(undefined);
  const user = await load(response({ awaiting_explicit_commit: false }), { onReviewChapter });
  await user.click(screen.getByRole('checkbox', { name: '连续性专项' }));
  await user.click(screen.getByRole('button', { name: '审校本章' }));
  expect(onReviewChapter).toHaveBeenCalledWith(['continuity']);
});
