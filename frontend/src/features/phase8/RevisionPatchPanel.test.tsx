/**
 * 修订记录测试（交接文档阶段 4a）。
 *
 * ## 这里守的四件事
 *
 * 1. **每条修订都要说得出自己的来路**。`target_finding_id` 是必填字段，
 *    助手里的 AI 回复不算修订、不产生版本（最高原则 17）。
 *
 *    但「必填」不等于「必定指向一条真意见」：正文里发起的润色/改写/扩写/续写
 *    也落成补丁，它们的 id 是后端合成的（`adapters.py:466`，形如
 *    `selection_selection_polish`），findings 表里没有那一行。所以要守的是
 *    「两种来路都说得出来」，而不是「一律显示 finding_id」——后者会让最常见的
 *    那类补丁显示成一串没有意义的字符。
 * 2. **应用到草稿 ≠ 写入 Canon**。补丁只改 `draft_content`
 *    （`revision_patch_service.py:3`）。用户若以为设定也跟着变了，
 *    会在后面几十章里按错误的设定继续写。
 * 3. **diff 三重编码**：颜色 + `−/+` 符号 + 「删除 / 新增」文字标签。
 *    只靠颜色在灰度打印与色觉障碍下完全读不出。
 * 4. **写操作不搬到这一屏**。版本对比与回退必须先把编辑器缓冲区落盘
 *    （`ManuscriptPane.tsx:554-558`），这一屏没有那个缓冲区，只给入口。
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { RevisionPatchPanel } from '@/features/phase8/RevisionPatchPanel';
import type { ChapterVersion } from '@/types/chapterVersion';
import type { Finding } from '@/types/inspector';
import type { RevisionPatch } from '@/types/phase8';

function patchStub(overrides: Partial<RevisionPatch> & { patch_id: string }): RevisionPatch {
  return {
    target_finding_id: 'fnd_3c91',
    original_text: '她的出现，绝非偶然。',
    replacement_text: '她的出现绝非偶然——那枚玉佩自他离开青云城起，就一直在等这一刻。',
    start_offset: 1842,
    end_offset: 1851,
    reason: '这一句信息量偏低，与上一段末句重复了「偶然」的语义。',
    status: 'pending',
    base_draft_hash: 'a'.repeat(64),
    created_at: '2026-08-24T14:12:38Z',
    reject_reason: null,
    unresolved_finding_ids: [],
    summary: '文风 · 第 9 段冗余',
    ...overrides,
  };
}

function findingStub(overrides: Partial<Finding> & { finding_id: string }): Finding {
  return {
    job_id: 'job_1',
    chapter_id: 'ch_1',
    source_agent: 'style_enforcer',
    category: 'style',
    severity: 'major',
    finding_kind: 'defect',
    span_start: 1842,
    span_end: 1851,
    description: '第 9 段信息量偏低，与上一段末句语义重复。',
    evidence: '「她的出现，绝非偶然。」',
    suggestion: null,
    auto_fixable: false,
    resolved: false,
    revision_round: 1,
    created_at: '2026-08-24T14:12:30Z',
    ...overrides,
  };
}

function versionStub(overrides: Partial<ChapterVersion> & { version_id: string }): ChapterVersion {
  return {
    version_number: 3,
    word_count: 2842,
    source: 'agent',
    source_detail: null,
    created_at: '2026-08-24T14:12:41Z',
    ...overrides,
  };
}

function renderPanel(props: Partial<Parameters<typeof RevisionPatchPanel>[0]> = {}) {
  return render(<RevisionPatchPanel
    initialFindingId={props.initialFindingId ?? null}
    patches={props.patches ?? [patchStub({ patch_id: 'p1' })]}
    findings={props.findings ?? []}
    versions={props.versions ?? []}
    loaded={props.loaded ?? true}
    loading={props.loading ?? false}
    error={props.error ?? null}
    onLoad={props.onLoad ?? vi.fn()}
    onConfirm={props.onConfirm ?? vi.fn()}
    onReject={props.onReject ?? vi.fn()}
    disabled={props.disabled ?? false}
    {...(props.onOpenManuscript ? { onOpenManuscript: props.onOpenManuscript } : {})}
  />);
}

describe('四种状态各自可辨', () => {
  it('换稿失效意见保留历史，不能冒充已解决或待应用修订', () => {
    renderPanel({
      findings: [findingStub({ finding_id: 'fnd_3c91', superseded_at: '2026-09-11T01:00:00Z',
        superseded_reason: '已切换候选稿', resolved: false })],
      patches: [patchStub({ patch_id: 'old', status: 'stale', stale_reason: '来源意见已因换稿失效。' })],
    });
    expect(screen.getByText('已失效，仅供追溯')).toBeTruthy();
    expect(screen.getByText('来源意见已因换稿失效。')).toBeTruthy();
    expect(screen.getByText('这条修订已不能应用，保留在这里供你追溯。')).toBeTruthy();
    expect(screen.queryByText(/这条已应用到草稿/)).toBeNull();
    expect(screen.getByText(/另有 1 条已失效，仅保留历史/)).toBeTruthy();
    expect((screen.getByRole('button', { name: '应用到草稿' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('从意见进入时定位对应修订，不默认选另一条待办', () => {
    renderPanel({ initialFindingId: 'target', patches: [
      patchStub({ patch_id: 'other', target_finding_id: 'other', replacement_text: '另一条修订' }),
      patchStub({ patch_id: 'target', target_finding_id: 'target', replacement_text: '对应这条意见的修改' }),
    ] });
    expect(screen.getByRole('button', { current: true }).textContent).toContain('来源意见暂未读到');
    expect(screen.getByText('对应这条意见的修改')).toBeTruthy();
    expect(screen.queryByText('另一条修订')).toBeNull();
  });

  it('没有对应修订时说明原因，允许用户自行选择其他记录', async () => {
    renderPanel({ initialFindingId: 'missing', patches: [patchStub({ patch_id: 'other' })] });
    expect(screen.getByText('这条意见还没有对应修订')).toBeTruthy();
    expect(screen.queryByRole('button', { current: true })).toBeNull();
    await userEvent.setup().click(screen.getByRole('button', { name: /AI 建议/ }));
    expect(screen.queryByText('这条意见还没有对应修订')).toBeNull();
    expect(screen.getByRole('button', { current: true })).toBeTruthy();
  });

  it('还没读与读过但没有补丁是两件事', () => {
    const { unmount } = renderPanel({ loaded: false, patches: [] });
    expect(screen.getByText('还没有读取修订记录')).toBeTruthy();
    unmount();

    renderPanel({ loaded: true, patches: [] });
    expect(screen.getByText('这一章还没有修订')).toBeTruthy();
    // 空修订列表不能被宣称为已经审校通过。
    expect(screen.getByText(/审校发现需要修改的内容/)).toBeTruthy();
    expect(screen.queryByText(/审校已通过/)).toBeNull();
  });

  it('读取失败时说清已应用的修订没有丢', () => {
    renderPanel({ error: 'HTTP 500', patches: [] });
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(alert.textContent).toContain('已应用的修订没有丢');
  });

  it('加载态说明在等什么', () => {
    renderPanel({ loading: true, loaded: false, patches: [] });
    expect(screen.getByRole('status').textContent).toContain('正在读取本章的修订记录');
  });
});

describe('修订说得出自己的来路（最高原则 17）', () => {
  it('联不上意见时说明来源缺失，并在详情保留编号', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', target_finding_id: 'fnd_abc' })] });
    // 左栏清单里一处，详情里一处——两处都要有，因为它是这条修订存在的理由。
    expect(screen.getByText('来源意见暂未读到')).toBeTruthy();
    expect(screen.getByText('fnd_abc').closest('details')?.open).toBe(false);
  });

  it('写明助手里的对话不产生修订也不产生版本', () => {
    renderPanel();
    expect(screen.getByText(/助手里的对话不产生修订，也不产生版本/)).toBeTruthy();
  });

  it('待你决定的排在最前——它们是待办，其余是记录', () => {
    renderPanel({
      patches: [
        patchStub({ patch_id: 'old', status: 'applied', created_at: '2026-08-24T14:00:00Z' }),
        patchStub({ patch_id: 'new', status: 'pending', created_at: '2026-08-24T13:00:00Z' }),
      ],
    });
    const items = screen.getAllByRole('button', { name: /AI 建议|已应用到草稿/ });
    expect(items[0]?.textContent).toContain('AI 建议 · 待你决定');
  });
});

describe('应用到草稿 ≠ 写入 Canon', () => {
  it('详情与右栏汇总都标明「未改正式正文与设定」', () => {
    renderPanel();
    /*
     * 这句话在两处各出现一次：中栏当前修订的徽标，与右栏「Canon 状态」组。
     * 两处都该有——中栏回答「这一条改了设定吗」，右栏回答「这一屏会改设定吗」。
     * 右栏那一处刻意不给计数：补丁从不写 Canon，给个数字反而会让人以为
     * 修订会带出 Canon 提案。
     */
    expect(screen.getAllByText('未改正式正文与设定').length).toBe(2);
    const side = screen.getByLabelText('修订汇总');
    expect(side.textContent).toContain('未改正式正文与设定');
  });

  it('说明两件事的区别，并点明冲突项默认不勾选', () => {
    renderPanel();
    expect(screen.getByText(/两件事要分开看/)).toBeTruthy();
    expect(screen.getByText(/必须单独走正文与设定确认，且冲突项默认不勾选/)).toBeTruthy();
  });

  it('应用按钮旁写明「只改草稿，不写正式正文与设定」', () => {
    renderPanel();
    expect(screen.getByText(/应用后只改草稿，不写正式正文与设定/)).toBeTruthy();
  });

  it('已应用的那条说明设定没有跟着变', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', status: 'applied' })] });
    expect(screen.getByText(/修订只改草稿正文/)).toBeTruthy();
    expect(screen.getByText(/必须单独走正文与设定确认，且冲突项默认不勾选/)).toBeTruthy();
  });
});

describe('diff 三重编码', () => {
  it('颜色之外还有符号与文字标签', () => {
    const { container } = renderPanel();

    // 文字标签
    expect(screen.getByText('删除')).toBeTruthy();
    expect(screen.getByText('新增')).toBeTruthy();
    // 符号
    // 设计稿的符号列是 `.dv-l .sign`（迁移前这里叫 `.dv-sign`）。
    const signs = [...container.querySelectorAll('.dv-l .sign')].map(node => node.textContent);
    expect(signs).toContain('−');
    expect(signs).toContain('+');
    // 语义标签：读屏软件靠它说出「删除」「插入」
    expect(container.querySelector('del')).not.toBeNull();
    expect(container.querySelector('ins')).not.toBeNull();
  });

  it('旧文与新文都完整显示，不截断', () => {
    renderPanel();
    expect(screen.getByText('她的出现，绝非偶然。')).toBeTruthy();
    expect(screen.getByText(/那枚玉佩自他离开青云城起/)).toBeTruthy();
  });

  it('显示偏移范围——用户要能定位到正文哪一处', () => {
    renderPanel();
    expect(screen.getByText(/偏移 1,842 – 1,851/)).toBeTruthy();
  });
});

describe('动作闸门', () => {
  it('只有待决定的补丁能应用或拒绝', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1', status: 'applied' })] });
    expect((screen.getByRole('button', { name: '应用到草稿' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '拒绝' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('点应用与拒绝各自回调一次', async () => {
    const onConfirm = vi.fn();
    const onReject = vi.fn();
    const user = userEvent.setup();
    renderPanel({ onConfirm, onReject });

    await user.click(screen.getByRole('button', { name: '应用到草稿' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: '拒绝' }));
    expect(onReject).toHaveBeenCalledTimes(1);
  });

  it('拒绝过的补丁显示拒绝原因，不静默丢掉', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', status: 'rejected', reject_reason: '改后语气不对' })],
    });
    expect(screen.getByText(/改后语气不对/)).toBeTruthy();
    expect(screen.getByText(/这条已拒绝，草稿没有被改动/)).toBeTruthy();
  });

  it('左栏切换选中项，中栏跟着换', async () => {
    const user = userEvent.setup();
    renderPanel({
      patches: [
        patchStub({ patch_id: 'p1', target_finding_id: 'fnd_一', original_text: '甲甲甲' }),
        patchStub({ patch_id: 'p2', target_finding_id: 'fnd_二', original_text: '乙乙乙' }),
      ],
    });

    expect(screen.getByText('甲甲甲')).toBeTruthy();
    const items = screen.getAllByRole('button', { name: /AI 建议/ });
    await user.click(items[1]!);
    expect(screen.getByText('乙乙乙')).toBeTruthy();
  });

  it('应用后仍未解决的意见数要说出来', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', unresolved_finding_ids: ['a', 'b'] })],
    });
    expect(screen.getByText('2 条意见')).toBeTruthy();
  });
});

/**
 * 补丁与它对应的那条意见要联起来显示。
 *
 * 光显示 `target_finding_id` 答不了用户此刻最想问的：这条改动为了解决什么、
 * 有多严重、谁检出的。而联不上时必须**退回显示 id**——编一句说明比显示 id 更坏。
 */
describe('补丁与审校意见联表', () => {
  it('取到意见时显示严重度、类别、检出 Agent 与意见本文', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', target_finding_id: 'fnd_3c91' })],
      findings: [findingStub({ finding_id: 'fnd_3c91' })],
    });

    // 严重度与类别用的是后端权威文案（major=较重、style=文风），不是自造的一套。
    expect(screen.getAllByText('较重').length).toBeGreaterThan(0);
    expect(screen.getAllByText('文风').length).toBeGreaterThan(0);
    expect(screen.getByText('style_enforcer')).toBeTruthy();
    expect(screen.getByText('第 9 段信息量偏低，与上一段末句语义重复。')).toBeTruthy();
  });

  it('意见本文与补丁理由两句都在——只给后者等于只听辩解不看问题', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', reason: '把伏笔指向写实。' })],
      findings: [findingStub({ finding_id: 'fnd_3c91' })],
    });
    expect(screen.getByText('第 9 段信息量偏低，与上一段末句语义重复。')).toBeTruthy();
    expect(screen.getByText(/把伏笔指向写实。/)).toBeTruthy();
  });

  it('联不上意见时退回显示 finding_id，不编造严重度', () => {
    const { container } = renderPanel({
      patches: [patchStub({ patch_id: 'p1', target_finding_id: 'fnd_未知' })],
      findings: [findingStub({ finding_id: 'fnd_别的' })],
    });
    expect(screen.getByText('fnd_未知')).toBeTruthy();
    /*
     * 只看中栏详情。右栏那一组是**本章全部意见**的分布，与这条补丁能不能
     * 联上无关——它照样该显示「较重 1」，那是真的。守的是「这条补丁的严重度
     * 标签不能凭空出现」。
     */
    const mid = container.querySelector('.rv-mid');
    expect(mid).toBeTruthy();
    for (const label of ['阻塞', '较重', '轻微']) {
      expect(within(mid as HTMLElement).queryByText(label)).toBeNull();
    }
  });

  it('意见自己的解决状态与补丁状态分开显示', () => {
    /*
     * 这两件事不是一回事：一条意见可能被别的补丁解决了，也可能应用了这条
     * 补丁仍未解决（所以才有 unresolved_finding_ids）。混成一个会让用户
     * 以为「应用了就等于解决了」。
     */
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', status: 'applied' })],
      findings: [findingStub({ finding_id: 'fnd_3c91', resolved: false })],
    });
    expect(screen.getAllByText('已应用到草稿').length).toBeGreaterThan(0);
    expect(screen.getByText('未解决')).toBeTruthy();
  });

  it('右栏三档计数写明是全部意见的分布，不是「还剩多少」', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1' })],
      findings: [
        findingStub({ finding_id: 'f1', severity: 'blocker', resolved: true }),
        findingStub({ finding_id: 'f2', severity: 'major' }),
        findingStub({ finding_id: 'f3', severity: 'minor', resolved: true }),
      ],
    });
    const hint = screen.getByText(/本章全部 3 条意见里已解决 2 条/);
    expect(hint.textContent).toContain('不是「还剩多少」');
    // 轮次取意见里的最大值，不用补丁数反推。
    expect(hint.textContent).toContain('审校到第 1 轮');
  });

  it('取不到任何意见时整组不画——一排 0 与「还没审校过」是两件事', () => {
    renderPanel({ patches: [patchStub({ patch_id: 'p1' })], findings: [] });
    expect(screen.queryByText('审校意见')).toBeNull();
    expect(screen.queryByText(/本章全部/)).toBeNull();
  });

  it('「有补丁的意见」与「本章共有意见」两个数并列', () => {
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', target_finding_id: 'f1' })],
      findings: [findingStub({ finding_id: 'f1' }), findingStub({ finding_id: 'f2' })],
    });
    expect(screen.getByText('有补丁的意见')).toBeTruthy();
    expect(screen.getByText('本章共有意见')).toBeTruthy();
    // 反过来不成立这句必须在：否则用户会以为剩下那条意见丢了。
    expect(screen.getByText(/没有补丁的意见要自己改/)).toBeTruthy();
  });
});

describe('同轮次的其它修订', () => {
  const round1 = [
    patchStub({ patch_id: 'p1', target_finding_id: 'f1' }),
    patchStub({ patch_id: 'p2', target_finding_id: 'f2', status: 'applied' }),
  ];

  it('按 revision_round 相等分组，不按时间分桶', () => {
    renderPanel({
      patches: [
        ...round1,
        patchStub({ patch_id: 'p3', target_finding_id: 'f3', status: 'rejected' }),
      ],
      findings: [
        findingStub({ finding_id: 'f1', revision_round: 1 }),
        findingStub({
          finding_id: 'f2', revision_round: 1, description: '第 6 段人物行为与设定冲突',
        }),
        // 第 2 轮的那条不该出现在第 1 轮的表里。
        findingStub({ finding_id: 'f3', revision_round: 2, description: '第 7 段可加感官细节' }),
      ],
    });

    expect(screen.getByText('第 6 段人物行为与设定冲突')).toBeTruthy();
    expect(screen.queryByText('第 7 段可加感官细节')).toBeNull();
  });

  it('点表里一行切到那条修订', async () => {
    const user = userEvent.setup();
    const { container } = renderPanel({
      patches: [
        patchStub({ patch_id: 'p1', target_finding_id: 'f1', original_text: '甲甲甲' }),
        patchStub({ patch_id: 'p2', target_finding_id: 'f2', original_text: '乙乙乙' }),
      ],
      findings: [
        findingStub({ finding_id: 'f1' }),
        findingStub({ finding_id: 'f2', description: '第 6 段人物行为' }),
      ],
    });

    expect(screen.getByText('甲甲甲')).toBeTruthy();
    /*
     * 限定在表格里点。左栏时间线也显示同一句意见本文（稿上两处都显示
     * 「为什么改」），不限定容器会命中两个同名按钮。
     */
    const table = container.querySelector('.cx-tbl') as HTMLElement;
    await user.click(within(table).getByRole('button', { name: /第 6 段人物行为/ }));
    expect(screen.getByText('乙乙乙')).toBeTruthy();
  });

  it('当前这条不出现在「其它修订」里', () => {
    const { container } = renderPanel({
      patches: round1,
      findings: [
        findingStub({ finding_id: 'f1', description: '当前这条' }),
        findingStub({ finding_id: 'f2', description: '另一条' }),
      ],
    });
    // 表里只有另一条；当前这条出现在左栏与上方详情里，不在表格行上。
    const table = container.querySelector('.cx-tbl') as HTMLElement;
    expect(within(table).getAllByRole('button', { name: /另一条/ }).length).toBe(1);
    expect(within(table).queryByRole('button', { name: /当前这条/ })).toBeNull();
  });

  it('联不上意见时整张表不画——「同轮次」这个前提本身不成立', () => {
    renderPanel({ patches: round1, findings: [] });
    expect(screen.queryByText('同轮次的其它修订')).toBeNull();
  });
});

describe('草稿版本时间线', () => {
  it('倒序第一条标成当前草稿，来源说成人话', () => {
    renderPanel({
      versions: [
        versionStub({ version_id: 'v3', version_number: 3, source: 'agent' }),
        versionStub({ version_id: 'v1', version_number: 1, source: 'user', word_count: 2600 }),
      ],
    });
    expect(screen.getByText('v3 · 当前草稿')).toBeTruthy();
    expect(screen.getByText('v1')).toBeTruthy();
    // 四种来源说成四句不同的话，不都写「已保存」。
    expect(screen.getByText(/AI 生成 · 2,842 字/)).toBeTruthy();
    expect(screen.getByText(/手动保存 · 2,600 字/)).toBeTruthy();
  });

  it('版本条目不是按钮——点了没反应比不做成按钮更糟', () => {
    renderPanel({ versions: [versionStub({ version_id: 'v3' })] });
    expect(screen.queryByRole('button', { name: /当前草稿/ })).toBeNull();
    expect(screen.getByRole('list')).toBeTruthy();
  });

  it('一条版本都没有时整组不画', () => {
    renderPanel({ versions: [] });
    expect(screen.queryByText('草稿版本')).toBeNull();
  });

  it('基线哈希标明是「这条补丁的」，不是当前草稿的', () => {
    /*
     * base_draft_hash 是补丁的字段，记的是生成它时草稿长什么样。
     * 写成「基线哈希」会被读作当前草稿的哈希，而两者不一致恰恰是这条补丁
     * 失效的原因——混成一个，stale 就永远解释不清。
     */
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', base_draft_hash: `abcd1234${'e'.repeat(52)}f9c2` })],
      versions: [versionStub({ version_id: 'v3', version_number: 3 })],
    });
    expect(screen.getByText('这条补丁的基线')).toBeTruthy();
    expect(screen.getByText('abcd1234…f9c2')).toBeTruthy();
    expect(screen.getByText(/旧补丁不会被误应用/)).toBeTruthy();
  });
});

/**
 * 正文里发起的润色 / 改写 / 扩写 / 续写也落成补丁，但它们的
 * `target_finding_id` 是后端合成的（`adapters.py:466`，形如
 * `selection_selection_polish` 的双前缀），findings 表里没有那一行。
 *
 * 这是用户最常产生的一类补丁。不认它就会在界面上显示一串没有意义的 id，
 * 同时旁边的提示还断言「一条修订必定对应一条审校意见」——用户对着反例读断言。
 */
describe('正文里发起的修订（合成 finding_id）', () => {
  const inEditor = patchStub({
    patch_id: 'p1',
    target_finding_id: 'selection_selection_polish',
    reason: '润色（由你在正文里发起）',
  });

  it('说出是哪种操作，不显示裸 id', () => {
    const { container } = renderPanel({ patches: [inEditor] });
    // 左栏那一行
    expect(screen.getByText(/重点打磨 · 你在正文里发起/)).toBeTruthy();
    // 中栏说明
    expect(within(container.querySelector('.rv-mid') as HTMLElement).getByText(/^重点打磨，由你在正文里发起/)).toBeTruthy();
    expect(screen.queryByText('意见 selection_selection_polish')).toBeNull();
  });

  it('原始来源与修订编号保留在默认折叠的技术详情', () => {
    /*
     * 排查时要能拿它去数据库里搜，所以不能藏。但管它叫 finding_id 会让人
     * 去 findings 表里找一个不存在的行——我自己就是这样被误导过一次。
     */
    renderPanel({ patches: [inEditor] });
    const details = screen.getByText('selection_selection_polish').closest('details');
    expect(details?.open).toBe(false);
    expect(details?.textContent).toContain('p1');
    expect(screen.getByText('技术详情')).toBeTruthy();
    expect(screen.getByText('原始来源标记')).toBeTruthy();
    expect(screen.queryByText('意见编号')).toBeNull();
  });

  it('后端加一种新操作时仍然认得出来路，只是说得笼统一点', () => {
    // 只认 `selection_` 前缀，不枚举取值——枚举会在加操作时静默退回显示裸 id。
    renderPanel({
      patches: [patchStub({ patch_id: 'p1', target_finding_id: 'selection_未来的新操作' })],
    });
    expect(screen.getByText(/正文里的改写 · 你在正文里发起/)).toBeTruthy();
  });

  it('不计进「有补丁的意见」——那个数会指向不存在的东西', () => {
    renderPanel({ patches: [inEditor], findings: [] });
    expect(screen.getByText('正文里发起的修订')).toBeTruthy();
    // 一条意见都没有的章节里，「有补丁的意见」必须是 0 而不是 1。
    const row = screen.getByText('有补丁的意见').closest('.kv');
    expect(row?.textContent).toContain('0');
  });

  it('左栏提示照实说两种来路，不再断言「必定对应一条审校意见」', () => {
    renderPanel({ patches: [inEditor] });
    expect(screen.getByText(/修订只有两种来路/)).toBeTruthy();
    expect(screen.queryByText(/一条修订必定对应一条审校意见/)).toBeNull();
    // 真正要守的那条不能丢（最高原则 17）。
    expect(screen.getByText(/助手里的对话不产生修订，也不产生版本/)).toBeTruthy();
  });

  it('真意见能联上时不走这条退路', () => {
    const { container } = renderPanel({
      patches: [patchStub({ patch_id: 'p1', target_finding_id: 'fnd_3c91' })],
      findings: [findingStub({ finding_id: 'fnd_3c91' })],
    });
    expect(screen.getByText('意见编号')).toBeTruthy();
    expect(screen.queryByText('原始来源标记')).toBeNull();
    /*
     * 只看时间线那一条。左栏底部那句常驻提示本来就提到「你在正文里发起」——
     * 它说的是两种来路都存在，与这条补丁走哪条无关。
     */
    const item = container.querySelector('.rv-left .rv-item') as HTMLElement;
    expect(within(item).queryByText(/你在正文里发起/)).toBeNull();
    expect(within(item).getByText(/文风 · 第 9 段信息量偏低/)).toBeTruthy();
  });
});

describe('对比与回退指回手稿区', () => {
  it('给出去手稿区的入口，并说明为什么不在这一屏做', async () => {
    const user = userEvent.setup();
    const onOpenManuscript = vi.fn();
    renderPanel({ onOpenManuscript });

    await user.click(screen.getByRole('button', { name: '去手稿区对比 / 回退版本' }));
    expect(onOpenManuscript).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/在这一屏做会丢掉它们/)).toBeTruthy();
  });

  it('不说「在归档那一屏」——归档屏没有章节版本，照它去找会找不到', () => {
    renderPanel({});
    expect(screen.queryByText(/版本对比与回退在归档/)).toBeNull();
    expect(screen.getByText(/在手稿区的版本菜单里/)).toBeTruthy();
  });
});
