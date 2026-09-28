/**
 * 批量导入设定文档的面板测试。
 *
 * ## 这里守的五件事
 *
 * 1. **出计划与开跑是两个动作。** 一块一次模型调用，35 块就是 35 次。
 *    先只出计划（不调模型）、把数字摆出来，用户点了「开始」才真的花钱。
 *    合成一个按钮，用户第一次点下去才知道自己订了三十几次调用。
 *
 * 2. **按了停就不许再跑下一块。** 循环体读的是闭包里的值，用 state 存
 *    「停了没」会让已经在跑的那一轮看不到新值，于是又跑一块——那一块的钱
 *    已经花掉了。所以用 ref，并且这里有一条断言钉住它。
 *
 * 3. **单块失败不中断循环。** 后端把坏块记成 `failed` 并回 200，剩下的块
 *    照跑。前端要是把它当异常，就会停在第一个坏块上。
 *
 * 4. **`skipped` 不是失败。** 那一块是索引表或写作说明，重跑一百次也是同样
 *    结果。显示成失败会让用户去反复重跑。
 *
 * 5. **抽出的是提案，不是设定。** 文案必须说清「等你确认」，否则用户会按
 *    这些还没生效的东西去写后续章节（最高原则 17）。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { SettingImportPanel } from '@/features/browser/SettingImportPanel';
import {
  cancelSettingImport,
  fetchSettingImport,
  listSettingImports,
  planSettingImport,
  retrySettingImportFailures,
  runSettingImportChunk,
} from '@/services/settingImportClient';
import type { AssetView } from '@/types/inspector';
import type {
  SettingImportChunkResult,
  SettingImportChunkStatus,
  SettingImportChunkView,
  SettingImportSession,
} from '@/types/settingImport';

vi.mock('@/services/settingImportClient', () => ({
  planSettingImport: vi.fn(),
  runSettingImportChunk: vi.fn(),
  cancelSettingImport: vi.fn(),
  retrySettingImportFailures: vi.fn(),
  fetchSettingImportChunkSource: vi.fn(),
  fetchSettingImport: vi.fn(),
  listSettingImports: vi.fn(),
}));

const mockedPlan = vi.mocked(planSettingImport);
const mockedRun = vi.mocked(runSettingImportChunk);
const mockedCancel = vi.mocked(cancelSettingImport);
const mockedRetry = vi.mocked(retrySettingImportFailures);

beforeEach(() => {
  mockedPlan.mockReset();
  mockedRun.mockReset();
  mockedCancel.mockReset();
  mockedRetry.mockReset();
  vi.mocked(fetchSettingImport).mockReset();
  vi.mocked(listSettingImports).mockReset().mockResolvedValue([]);
});

function chunk(
  seq: number,
  overrides: Partial<SettingImportChunkView> = {},
): SettingImportChunkView {
  return {
    chunk_id: `ch-${seq}`,
    seq,
    heading_path: [`0${seq + 1} 第${seq + 1}节`],
    char_count: 1200,
    was_force_split: false,
    status: 'pending',
    created_count: 0,
    skipped_count: 0,
    error: null,
    open_questions: [],
    ...overrides,
  };
}

function session(overrides: Partial<SettingImportSession> = {}): SettingImportSession {
  const chunks = overrides.chunks ?? [chunk(0), chunk(1), chunk(2)];
  return {
    session_id: 's-1',
    project_id: 'proj-1',
    title: '文明档案',
    source_format: 'md',
    char_count: 3600,
    target_asset_type: null,
    status: 'planning',
    target_chars: 3000,
    hard_chars: 6000,
    chunks,
    created_total: 0,
    skipped_total: 0,
    pending_count: chunks.filter(item => item.status === 'pending').length,
    failed_count: chunks.filter(item => item.status === 'failed').length,
    created_at: '2026-08-31T00:00:00Z',
    updated_at: '2026-08-31T00:00:00Z',
    message: '已切成 3 块，一块一次模型调用，所以这次导入大约要 3 次调用。',
    ...overrides,
  };
}

function assetStub(name: string): AssetView {
  return {
    asset_id: `a-${name}`,
    project_id: 'proj-1',
    asset_type: 'character',
    name,
    status: 'candidate',
    summary: null,
    payload: {},
    lifecycle: 'active',
    proposed_by_agent: 'setting_structurer',
    proposed_in_run: null,
    canon_since_chapter: null,
    tags: [],
    created_at: null,
    updated_at: null,
    allowed_transitions: [],
    affects_generation: false,
  };
}

function chunkResult(
  seq: number,
  overrides: {
    status?: SettingImportChunkStatus;
    created?: AssetView[];
    pending?: number;
    message?: string;
    error?: string;
  } = {},
): SettingImportChunkResult {
  return {
    session_id: 's-1',
    chunk: chunk(seq, {
      status: overrides.status ?? 'done',
      created_count: overrides.created?.length ?? 0,
      ...(overrides.error !== undefined ? { error: overrides.error } : {}),
    }),
    created: overrides.created ?? [],
    skipped: [],
    session_status: 'running',
    pending_count: overrides.pending ?? 0,
    message: overrides.message ?? `第 ${seq + 1} 块跑完了。`,
  };
}

function renderPanel(overrides: {
  onExtracted?: (created: AssetView[]) => void;
  onClose?: () => void;
  onOpenProposals?: (sessionId: string) => void;
} = {}) {
  return render(<SettingImportPanel
    projectId="proj-1"
    label="角色"
    onExtracted={overrides.onExtracted ?? (() => {})}
    onClose={overrides.onClose ?? (() => {})}
    onOpenProposals={overrides.onOpenProposals}
  />);
}

/** 出计划那个按钮。这个项目没装 jest-dom，所以自己读 `disabled`。 */
function planButton(): HTMLButtonElement {
  return screen.getByRole('button', { name: /算一下要跑多少块/ }) as HTMLButtonElement;
}

/** 填进文本框并出计划。返回 userEvent 实例。 */
async function planWith(text = '# 文明档案\n\n## 01 甲文明\n\n甲文明的正文。') {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('文档内容'), text);
  await user.click(screen.getByRole('button', { name: /算一下要跑多少块/ }));
  return user;
}

describe('出计划与开跑是两个动作', () => {
  it('出计划这一步不调 run，并把调用次数摆出来', async () => {
    mockedPlan.mockResolvedValue(session());

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByText(/大约要 3 次调用/)).toBeTruthy();
    });
    // 关键：算「要花多少次调用」本身没有去花掉那些调用。
    expect(mockedRun).not.toHaveBeenCalled();
  });

  it('开始按钮上写着要花多少次调用', async () => {
    mockedPlan.mockResolvedValue(session());

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(
        screen.getByRole('button', { name: /开始导入（约 3 次模型调用）/ }),
      ).toBeTruthy();
    });
  });

  it('没有内容时不能出计划', () => {
    renderPanel();
    expect(planButton().disabled).toBe(true);
  });

  it('出计划失败时说明原因，不留在「正在切块」上', async () => {
    mockedPlan.mockRejectedValue(new Error('源文本 500,000 字符，超过上限。'));

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toContain('超过上限');
    });
    expect(planButton().disabled).toBe(false);
  });
});

describe('逐块推进', () => {
  it('一直跑到没有待办块', async () => {
    mockedPlan.mockResolvedValue(session());
    mockedRun
      .mockResolvedValueOnce(chunkResult(0, { created: [assetStub('甲')], pending: 2 }))
      .mockResolvedValueOnce(chunkResult(1, { created: [assetStub('乙')], pending: 1 }))
      .mockResolvedValueOnce(chunkResult(2, { created: [assetStub('丙')], pending: 0 }));

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    await waitFor(() => expect(mockedRun).toHaveBeenCalledTimes(3));
  });

  it('每跑完一块就往上报，不等全部跑完', async () => {
    const onExtracted = vi.fn();
    mockedPlan.mockResolvedValue(session({ chunks: [chunk(0), chunk(1)] }));
    mockedRun
      .mockResolvedValueOnce(chunkResult(0, { created: [assetStub('甲')], pending: 1 }))
      .mockResolvedValueOnce(chunkResult(1, { created: [assetStub('乙')], pending: 0 }));

    renderPanel({ onExtracted });
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    // 中途逐块报 + 收尾一次。等 35 块跑完再报，用户没法判断是从哪一块开始抽错的。
    await waitFor(() => expect(onExtracted.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(onExtracted.mock.calls[0]?.[0]).toEqual([assetStub('甲')]);
  });

  it('抽出提案后说清「等你确认」', async () => {
    mockedPlan.mockResolvedValue(session({ chunks: [chunk(0)] }));
    mockedRun.mockResolvedValue(
      chunkResult(0, { created: [assetStub('甲')], pending: 0 }),
    );

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    // 少了这半句，用户会以为设定库已经更新，接着按它写后续章节。
    await waitFor(() => {
      expect(screen.getByText(/尚未确认的提案不参与生成/)).toBeTruthy();
    });
  });
});

describe('按了停就不许再跑下一块', () => {
  it('停止之后不再发起新的 run', async () => {
    mockedPlan.mockResolvedValue(session());
    mockedCancel.mockResolvedValue(
      session({ status: 'cancelled', chunks: [chunk(0, { status: 'done' }), chunk(1), chunk(2)] }),
    );

    /*
     * 第一块的 Promise 由测试控制何时 resolve：只有在「一块正在跑」的那个
     * 瞬间点停止，才能验到「循环看见了停止标记」。等它自己跑完再点，
     * 循环已经结束了，那样测的是别的东西。
     */
    let releaseFirst: (value: SettingImportChunkResult) => void = () => {};
    mockedRun.mockImplementationOnce(() => new Promise(resolve => { releaseFirst = resolve; }));
    mockedRun.mockResolvedValue(chunkResult(1, { pending: 1 }));

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    await waitFor(() => expect(mockedRun).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('button', { name: '停止' }));
    releaseFirst(chunkResult(0, { pending: 2 }));

    await waitFor(() => expect(mockedCancel).toHaveBeenCalledWith('s-1'));
    // 这条是核心：用 state 存「停了没」的话，已经在跑的那一轮读不到新值，
    // 会再跑一块——那一块的钱已经花掉了。
    expect(mockedRun).toHaveBeenCalledTimes(1);
  });

  it('停下之后仍然能继续，按钮写明还剩几块', async () => {
    mockedPlan.mockResolvedValue(session({
      status: 'cancelled',
      chunks: [chunk(0, { status: 'done', created_count: 2 }), chunk(1), chunk(2)],
      created_total: 2,
    }));

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /继续（还剩 2 块）/ })).toBeTruthy();
    });
  });
});

describe('部分失败', () => {
  it('单块失败不中断，剩下的块照跑', async () => {
    mockedPlan.mockResolvedValue(session({ chunks: [chunk(0), chunk(1)] }));
    mockedRun
      .mockResolvedValueOnce(chunkResult(0, {
        status: 'failed', pending: 1, error: '模型没有给出可用的结构化输出。',
        message: '第 1 块抽取失败，其余块不受影响。',
      }))
      .mockResolvedValueOnce(chunkResult(1, { created: [assetStub('乙')], pending: 0 }));

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    // 把 200 + failed 当异常处理，就会停在第一个坏块上——而 75 块里有几块
    // 输出不合结构是模型的常态。
    await waitFor(() => expect(mockedRun).toHaveBeenCalledTimes(2));
    expect(screen.getByText(/模型没有给出可用的结构化输出/)).toBeTruthy();
  });

  it('槽位没绑模型时停下循环并说明原因', async () => {
    mockedPlan.mockResolvedValue(session({ chunks: [chunk(0), chunk(1), chunk(2)] }));
    mockedRun.mockRejectedValue(
      new Error('setting_structuring 槽位还没有绑定模型，请到模型设置里配置。'),
    );

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /开始导入/ }));

    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toContain('模型设置');
    });
    // 每一块都会失败，继续跑只是白耗时间——所以这一种必须停。
    expect(mockedRun).toHaveBeenCalledTimes(1);
  });

  it('重跑只针对失败的块', async () => {
    mockedPlan.mockResolvedValue(session({
      status: 'running',
      chunks: [chunk(0, { status: 'failed' }), chunk(1, { status: 'skipped' })],
    }));
    mockedRetry.mockResolvedValue(session({
      status: 'running',
      chunks: [chunk(0), chunk(1, { status: 'skipped' })],
    }));
    mockedRun.mockResolvedValue(chunkResult(0, { created: [assetStub('甲')], pending: 0 }));

    renderPanel();
    const user = await planWith();
    await user.click(await screen.findByRole('button', { name: /重跑失败的 1 块/ }));

    await waitFor(() => expect(mockedRetry).toHaveBeenCalledWith('s-1'));
    // skipped 那一块不该被重跑：它确实没有设定，重跑只是再花一次调用
    // 换同一个结论。
    await waitFor(() => expect(mockedRun).toHaveBeenCalledTimes(1));
  });
});

describe('skipped 不是失败', () => {
  it('无设定的块标成「无设定」并写明不用重跑', async () => {
    mockedPlan.mockResolvedValue(session({
      status: 'done',
      chunks: [chunk(0, { status: 'skipped' })],
    }));

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByText('无设定')).toBeTruthy();
    });
    expect(screen.getByText(/不算失败，不用重跑/)).toBeTruthy();
    // 没有失败块时不该出现重跑入口——出现了用户就会去点。
    expect(screen.queryByRole('button', { name: /重跑失败/ })).toBeNull();
  });
});

describe('切块明细', () => {
  it('列出每一块的面包屑，用户靠它判断切点对不对', async () => {
    mockedPlan.mockResolvedValue(session());

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /01 第1节/ })).toBeTruthy();
    });
    expect(screen.getByRole('button', { name: /03 第3节/ })).toBeTruthy();
  });

  it('硬切块要标出来', async () => {
    mockedPlan.mockResolvedValue(session({
      chunks: [chunk(0, { was_force_split: true }), chunk(1)],
    }));

    renderPanel();
    await planWith();

    // 硬切可能把一条设定切成两半，抽出来的结果要优先复核。
    await waitFor(() => {
      expect(screen.getByText(/有 1 块是因为那一节太长/)).toBeTruthy();
    });
  });

  it('疑问要摆出来，不替用户填默认值', async () => {
    mockedPlan.mockResolvedValue(session({
      chunks: [chunk(0, {
        status: 'done',
        open_questions: ['没说清这条红线到第几章解除。'],
      })],
    }));

    renderPanel();
    await planWith();

    await waitFor(() => {
      expect(screen.getByText('没说清这条红线到第几章解除。')).toBeTruthy();
    });
  });
});

describe('入口处的提醒', () => {
  it('写明哪些文件不该导', async () => {
    renderPanel();
    // 用户的设定文件夹里通常混着修改记录、灵感库。导进来会变成几十条
    // 无意义的提案，之后还得他一条条拒绝。
    expect(screen.getByText(/修改记录、灵感库/)).toBeTruthy();
  });

  it('说明出计划这一步不花钱', () => {
    renderPanel();
    expect(screen.getByText(/这一步不调模型、不花钱/)).toBeTruthy();
  });
});

describe('导入历史与批次确认', () => {
  it('从历史读取原会话，恢复时不会启动模型调用', async () => {
    const restored = session({ status: 'cancelled', chunks: [chunk(0, { status: 'done', created_count: 2 }), chunk(1)], created_total: 2 });
    vi.mocked(listSettingImports).mockResolvedValue([{
      session_id: 's-1', title: '文明档案', source_format: 'md', char_count: 3600,
      status: 'cancelled', chunk_count: 2, pending_count: 1, created_total: 2,
      created_at: restored.created_at, updated_at: restored.updated_at,
    }]);
    vi.mocked(fetchSettingImport).mockResolvedValue(restored);
    const onOpenProposals = vi.fn();
    renderPanel({ onOpenProposals });
    await userEvent.click(await screen.findByRole('button', { name: '查看 / 继续' }));
    expect(await screen.findByRole('button', { name: '继续（还剩 1 块）' })).toBeTruthy();
    expect(mockedPlan).not.toHaveBeenCalled();
    expect(mockedRun).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '查看本批候选并确认' }));
    expect(onOpenProposals).toHaveBeenCalledWith('s-1');
  });

  it('历史会话与当前作品不符时不接入该批次', async () => {
    vi.mocked(listSettingImports).mockResolvedValue([{
      session_id: 's-2', title: '另一部作品', source_format: 'md', char_count: 20,
      status: 'planning', chunk_count: 1, pending_count: 1, created_total: 0,
      created_at: '', updated_at: '',
    }]);
    vi.mocked(fetchSettingImport).mockResolvedValue(session({ project_id: 'another-project' }));
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: '查看 / 继续' }));
    expect((await screen.findByRole('alert')).textContent).toContain('不属于当前作品');
    expect(mockedRun).not.toHaveBeenCalled();
  });
});
