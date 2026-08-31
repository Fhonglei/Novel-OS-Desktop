/**
 * 从正文提取设定的面板测试。
 *
 * ## 这里守的四件事
 *
 * 1. **只有已确认正文的章节能选。** 后端只读 `chapters.content`，草稿章节点了
 *    会收 409。列出来但不可点、并写明原因，比让用户点了才知道好；直接隐藏
 *    又会让他以为「我明明写了那一章」。
 * 2. **结果三段都要显示。** 只显示存下的那几条，用户不知道正文里还有东西
 *    没进来；丢掉疑问，等于替他填了默认值（规格 4.5）。
 * 3. **抽出的是提案，不是设定。** 文案必须说清「等你确认」，否则用户会按
 *    这些还没生效的东西去写后续章节（最高原则 17）。
 * 4. **一条都没存下时不刷列表，但要照实说。** 「什么都没抽到」也是信息。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ExtractPanel } from '@/features/browser/ExtractPanel';
import { extractAssetsFromChapter } from '@/services/inspectorClient';
import { loadVolumeTree } from '@/services/novelClient';
import type { AssetView, ExtractionResult } from '@/types/inspector';
import type { ChapterSummary, VolumeWithChapters } from '@/types/novel';

vi.mock('@/services/inspectorClient', () => ({
  extractAssetsFromChapter: vi.fn(),
}));
vi.mock('@/services/novelClient', () => ({
  loadVolumeTree: vi.fn(),
}));

const mockedExtract = vi.mocked(extractAssetsFromChapter);
const mockedTree = vi.mocked(loadVolumeTree);

beforeEach(() => {
  mockedExtract.mockReset();
  mockedTree.mockReset();
});

function chapter(overrides: Partial<ChapterSummary> & { chapter_number: number }): ChapterSummary {
  return {
    chapter_id: `c-${overrides.chapter_number}`,
    volume_id: 'v-1',
    title: `第${overrides.chapter_number}章`,
    status: 'committed',
    word_count: 2000,
    has_draft: false,
    ...overrides,
  };
}

function tree(chapters: ChapterSummary[]): VolumeWithChapters[] {
  return [{
    volume: {
      volume_id: 'v-1', project_id: 'proj-1', volume_number: 1,
      title: '第一卷', chapter_count: chapters.length,
    },
    chapters,
  }];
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

function resultStub(overrides: Partial<ExtractionResult> = {}): ExtractionResult {
  return {
    chapter_id: 'c-1',
    chapter_number: 1,
    created: [],
    skipped: [],
    open_questions: [],
    message: '第 1 章：抽出 1 条设定提案，都存成了待确认，等你逐条拍板。',
    ...overrides,
  };
}

function renderPanel(options: {
  targetAssetType?: string | undefined;
  onExtracted?: (result: ExtractionResult) => void;
  onClose?: () => void;
} = {}) {
  return render(<ExtractPanel
    projectId="proj-1"
    targetAssetType={'targetAssetType' in options ? options.targetAssetType : 'character'}
    label="角色"
    onExtracted={options.onExtracted ?? (() => { /* 不关心 */ })}
    onClose={options.onClose ?? (() => { /* 不关心 */ })}
  />);
}

describe('章节选择（最高原则 13：草稿不是事实）', () => {
  it('草稿章节列出来但点不动，并写明原因', async () => {
    mockedTree.mockResolvedValue(tree([
      chapter({ chapter_number: 1 }),
      chapter({ chapter_number: 2, word_count: 0, has_draft: true }),
    ]));
    renderPanel();

    const select = await screen.findByRole('combobox', { name: '从哪一章提取' });
    const options = [...select.querySelectorAll('option')];

    const draft = options.find(node => node.textContent?.includes('第2章'));
    expect(draft?.disabled).toBe(true);
    // 置灰必须给原因（规格 18.5）。
    expect(draft?.textContent).toContain('只有草稿');

    const ready = options.find(node => node.textContent?.includes('第1章'));
    expect(ready?.disabled).toBe(false);
  });

  it('一章已确认正文都没有时整块提示，且选择框不可用', async () => {
    mockedTree.mockResolvedValue(tree([
      chapter({ chapter_number: 1, word_count: 0, has_draft: true }),
    ]));
    renderPanel();

    const warning = await screen.findByText(/提取只读已确认正文/);
    expect(warning.textContent).toContain('草稿');
    const select = screen.getByRole('combobox', { name: '从哪一章提取' }) as HTMLSelectElement;
    expect(select.disabled).toBe(true);
  });

  it('没选章节时不能提交', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    renderPanel();

    const button = await screen.findByRole('button', { name: '开始提取' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await userEvent.click(button);
    expect(mockedExtract).not.toHaveBeenCalled();
  });

  it('完全没有章节时给空态而不是空的选择框', async () => {
    mockedTree.mockResolvedValue([]);
    renderPanel();

    expect(await screen.findByText('还没有章节')).toBeTruthy();
    expect(screen.queryByRole('combobox')).toBeNull();
  });
});

describe('提取请求', () => {
  it('默认只抽当前分类，取消勾选后抽全部类型', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub());
    renderPanel();

    const select = await screen.findByRole('combobox', { name: '从哪一章提取' });
    await userEvent.selectOptions(select, 'c-1');
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    expect(mockedExtract).toHaveBeenCalledWith('proj-1', 'c-1', {
      targetAssetType: 'character',
    });

    await userEvent.click(screen.getByRole('checkbox', { name: /只抽角色/ }));
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    // 不限定类型时不传 targetAssetType，后端就抽全部。
    expect(mockedExtract).toHaveBeenLastCalledWith('proj-1', 'c-1', {});
  });

  it('未选中章节前拿不到结果，失败时原样显示后端说的话', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockRejectedValue(new Error(
      '「设定整理」尚未绑定模型。请先到「设置 → 模型设置」中为该槽位选择一个模型。',
    ));
    renderPanel();

    await userEvent.selectOptions(
      await screen.findByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    /*
     * 后端的原话要原样显示，不能替换成「提取失败」。未绑定槽位与模型输出
     * 不合格是两件完全不同的事，用户的下一步动作也不同（规格 18.5、23.1）。
     */
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('模型设置');
  });
});

describe('结果三段都要显示', () => {
  it('存下的、没存下的、疑问各成一段，且没存下的带上已抽到的字段', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub({
      created: [assetStub('林烬')],
      skipped: [{
        asset_type: 'world_rule',
        name: '黑焰不可外传',
        reason: '世界规则必须写清 description。',
        payload: { rule_type: 'magic' },
      }],
      open_questions: ['没说清林烬是第几代少主'],
      message: '第 1 章：抽出 1 条设定提案，都存成了待确认，等你逐条拍板；另有 1 条没能存下。',
    }));
    renderPanel();

    await userEvent.selectOptions(
      await screen.findByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    expect(await screen.findByText('林烬')).toBeTruthy();
    // 待确认必须常驻可见，不能只放 title（最高原则 17）。
    expect(screen.getByText('待确认')).toBeTruthy();

    expect(screen.getByText('黑焰不可外传')).toBeTruthy();
    expect(screen.getByText('世界规则必须写清 description。')).toBeTruthy();
    /*
     * 已抽到的字段要带回来：丢掉它们，用户就得自己重读一遍正文才能补录。
     * 这正是「部分成功」相对「整体失败」的实际价值。
     */
    expect(screen.getByText(/rule_type = magic/)).toBeTruthy();

    // 疑问要摆出来问，不替用户填默认值（规格 4.5）。
    expect(screen.getByText('没说清林烬是第几代少主')).toBeTruthy();
  });

  it('存下至少一条时通知上层刷新列表', async () => {
    const onExtracted = vi.fn();
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub({ created: [assetStub('林烬')] }));
    renderPanel({ onExtracted });

    await userEvent.selectOptions(
      await screen.findByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    await waitFor(() => expect(onExtracted).toHaveBeenCalledTimes(1));
  });

  it('一条都没抽到时不刷列表，但照实说明', async () => {
    const onExtracted = vi.fn();
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub({
      message: '第 1 章正文里没有抽出可结构化的设定。这不代表正文有问题——'
        + '叙事段落本来就可能不含新的人物、地点或规则。',
    }));
    renderPanel({ onExtracted });

    await userEvent.selectOptions(
      await screen.findByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    expect(await screen.findByText(/没有抽出可结构化的设定/)).toBeTruthy();
    /*
     * 一条都没存下时不该触发刷新：列表没有任何变化，刷一次只是白闪。
     * 但结果必须显示——「什么都没抽到」也是用户需要知道的信息。
     */
    expect(onExtracted).not.toHaveBeenCalled();
  });

  it('抽出的东西要说明还没生效', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub({ created: [assetStub('林烬')] }));
    renderPanel();

    /*
     * 少了「等你确认」这半句，用户会以为设定库已经更新，
     * 接着按这些还没生效的东西去写后续章节（最高原则 17）。
     */
    expect(await screen.findByText(/不会有任何一条直接进正式设定/)).toBeTruthy();

    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));

    expect(await screen.findByText(/它们现在不参与生成/)).toBeTruthy();
  });
});

describe('限定类型的勾选框只在给了 targetAssetType 时出现', () => {
  it('没给类型时不画那个勾选框', async () => {
    mockedTree.mockResolvedValue(tree([chapter({ chapter_number: 1 })]));
    mockedExtract.mockResolvedValue(resultStub());
    renderPanel({ targetAssetType: undefined });

    await screen.findByRole('combobox', { name: '从哪一章提取' });
    expect(screen.queryByRole('checkbox')).toBeNull();

    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: '从哪一章提取' }), 'c-1',
    );
    await userEvent.click(screen.getByRole('button', { name: '开始提取' }));
    expect(mockedExtract).toHaveBeenCalledWith('proj-1', 'c-1', {});
  });
});

describe('读不到章节时不能假装没有章节', () => {
  it('卷章树读失败给错误态，并说明数据没丢', async () => {
    mockedTree.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    renderPanel();

    expect(await screen.findByText('读不到章节列表')).toBeTruthy();
    // 把读取失败显示成「还没有章节」是在陈述一个错误的事实。
    expect(screen.queryByText('还没有章节')).toBeNull();
    expect(screen.getByText(/章节数据没有丢/)).toBeTruthy();
  });
});
