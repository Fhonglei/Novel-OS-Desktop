/**
 * 插入设定 / 插入伏笔选择器测试。
 *
 * ## 要守的头一件事：candidate 不可插入（最高原则 17）
 *
 * `candidate` 是「Agent 提的，等你确认」。把它插进正文等于让一条未确认的提案
 * 直接进入本作的文本，而后续生成会把正文当既有事实读——对话、头脑风暴、
 * 自然语言设定输入都不能自动污染小说记忆，这是同一条原则。
 *
 * 这条违规不会报错：插进去只是多了几个字，几十章之后表现为「设定莫名其妙
 * 变了」，届时极难追查。所以用测试守住。
 *
 * ## 第二件：插入的是记号，不是整段原文
 *
 * 插一大段设定原文进正文会污染稿子——用户要的是在这里提到它，不是把资料抄进
 * 小说。所以插入 `【设定：某某】` 这种短记号。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { InsertPicker } from '@/features/manuscript/InsertPicker';
import type { AssetStatus, AssetView } from '@/types/inspector';

const fetchAssets = vi.fn();
vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: (...args: unknown[]) => fetchAssets(...args),
}));

function asset(
  name: string, status: AssetStatus, overrides: Partial<AssetView> = {},
): AssetView {
  return {
    asset_id: `a-${name}`,
    project_id: 'p1',
    asset_type: 'character',
    name,
    summary: null,
    payload: {},
    status,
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

beforeEach(() => {
  fetchAssets.mockReset();
  fetchAssets.mockResolvedValue([]);
});

function setup(commandId = 'insert-asset') {
  const onInsert = vi.fn();
  const onClose = vi.fn();
  const view = render(<InsertPicker
    commandId={commandId}
    projectId="p1"
    onClose={onClose}
    onInsert={onInsert}
  />);
  return { ...view, onInsert, onClose };
}

describe('candidate 不可插入（最高原则 17）', () => {
  it('待确认的设定不出现在列表里', async () => {
    fetchAssets.mockResolvedValue([
      asset('已确认人物', 'canon'),
      asset('计划中人物', 'plan'),
      asset('待确认人物', 'candidate'),
    ]);
    setup();

    await waitFor(() => expect(screen.getByText('已确认人物')).toBeTruthy());
    // canon 与 plan 都能插：前者是既有事实，后者是作者自己定的计划。
    expect(screen.getByText('计划中人物')).toBeTruthy();
    /*
     * candidate 不能插。要用它，先去设定里确认它——那条通路会走 Canon 写入口
     * （State Manager，原则 11），而这里绕过了它。
     */
    expect(screen.queryByText('待确认人物')).toBeNull();
  });

  it('全是 candidate 时列表为空，且不说成「还没有这一类设定」', async () => {
    /*
     * 「还没有」是假话——有三条，只是都不能插。说错了用户会去新建一条重复的。
     */
    fetchAssets.mockResolvedValue([
      asset('甲', 'candidate'), asset('乙', 'candidate'),
    ]);
    setup();

    await waitFor(() => expect(screen.getByText('没有匹配的条目。')).toBeTruthy());
    expect(screen.queryByText(/还没有/)).toBeNull();
  });

  it('真的一条都没有时才说「还没有这一类设定」', async () => {
    setup();
    await waitFor(() => expect(screen.getByText('还没有这一类设定。')).toBeTruthy());
  });
});

describe('插入的是短记号', () => {
  it('插入设定给「【设定：名字】」，不是整段原文', async () => {
    fetchAssets.mockResolvedValue([
      asset('姬夜璃', 'canon', { summary: '主角，剑修，性格孤僻。她的师门在北境。' }),
    ]);
    const { onInsert } = setup();

    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());
    await userEvent.click(screen.getByText('姬夜璃'));

    expect(onInsert).toHaveBeenCalledWith('【设定：姬夜璃】');
    // 摘要只帮用户认出是哪一条，不该被抄进正文。
    expect(onInsert.mock.calls[0]?.[0]).not.toContain('剑修');
  });

  it('插入伏笔给「【伏笔：名字】」', async () => {
    fetchAssets.mockResolvedValue([asset('北境的信', 'canon')]);
    const { onInsert } = setup('insert-foreshadow');

    await waitFor(() => expect(screen.getByText('北境的信')).toBeTruthy());
    await userEvent.click(screen.getByText('北境的信'));
    expect(onInsert).toHaveBeenCalledWith('【伏笔：北境的信】');
  });
});

describe('伏笔与设定是两种取数', () => {
  it('插入伏笔只取 foreshadow，且不给四个类别按钮', async () => {
    setup('insert-foreshadow');
    await waitFor(() => expect(fetchAssets).toHaveBeenCalledWith('p1', 'foreshadow'));
    // 伏笔只有一类，给一排只有一个选项的类别按钮是多余的控件。
    expect(screen.queryByRole('group', { name: '设定类别' })).toBeNull();
    expect(screen.getByRole('dialog', { name: '插入伏笔' })).toBeTruthy();
  });

  it('插入设定默认取人物，切类别时重新取一次', async () => {
    setup();
    await waitFor(() => expect(fetchAssets).toHaveBeenCalledWith('p1', 'character'));

    await userEvent.click(screen.getByRole('button', { name: '势力' }));
    await waitFor(() => expect(fetchAssets).toHaveBeenCalledWith('p1', 'faction'));
    // 当前类别要标出来，否则用户看不出列表是哪一类的。
    expect(screen.getByRole('button', { name: '势力' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('四个类别与规格第 10 章的 asset_type 对上', async () => {
    setup();
    for (const label of ['人物', '地点', '势力', '世界规则']) {
      expect(screen.getByRole('button', { name: label })).toBeTruthy();
    }
  });
});

describe('搜索与失败', () => {
  it('按名字过滤，且不影响 candidate 那一层过滤', async () => {
    fetchAssets.mockResolvedValue([
      asset('姬夜璃', 'canon'), asset('姬无咎', 'canon'), asset('姬夜白', 'candidate'),
    ]);
    setup();
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());

    await userEvent.type(screen.getByLabelText('搜索'), '姬夜');
    expect(screen.getByText('姬夜璃')).toBeTruthy();
    expect(screen.queryByText('姬无咎')).toBeNull();
    // 名字匹配上了也不能把 candidate 放出来。
    expect(screen.queryByText('姬夜白')).toBeNull();
  });

  it('读取失败时说出原因，不是空列表', async () => {
    // 空列表会被当成「这一类没有设定」，于是用户去新建一条已经存在的。
    fetchAssets.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    setup();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
  });

  it('切类别失败后不留着上一类的条目', async () => {
    /*
     * 留着的话，用户看到的是「势力」标题下面列着人物——而他会照着点一条插进去。
     */
    fetchAssets.mockResolvedValueOnce([asset('姬夜璃', 'canon')]);
    setup();
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());

    fetchAssets.mockRejectedValueOnce(new Error('读取失败'));
    await userEvent.click(screen.getByRole('button', { name: '势力' }));
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.queryByText('姬夜璃')).toBeNull();
  });

  it('没有项目时不发请求', async () => {
    render(<InsertPicker commandId="insert-asset" projectId="" onClose={vi.fn()} onInsert={vi.fn()} />);
    await waitFor(() => expect(screen.getByText(/还没有/)).toBeTruthy());
    expect(fetchAssets).not.toHaveBeenCalled();
  });

  it('关闭按钮走 onClose', async () => {
    const { onClose } = setup();
    await userEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
