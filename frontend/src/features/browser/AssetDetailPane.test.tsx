/**
 * 设定详情的「相关知识」一组。
 *
 * ## 为什么这一组值得单独钉
 *
 * 它有四种结果，而四种的**下一步动作完全不同**：检索没开要去绑槽位，
 * 检索开了但没命中说明知识库里确实没有，有命中要能读出相关度，请求失败
 * 要能看出是失败而不是「没有资料」。把任意两档合成一句话，用户就会去做
 * 一件不解决问题的事——最典型的是没绑 embedding 时跑去导入更多资料。
 *
 * 另外钉住两条不能退的线：
 * - 查询词用设定名，不用 payload。payload 里有字段标签（「修为」「位置」），
 *   拼进查询词会让检索去匹配标签本身，命中一堆同样带标签的资料。
 * - 「这些不是设定、检索到不改 Canon」那句话四档都要在。有命中时它最重要，
 *   因为一串 92% 最容易被读成「已经算进我的设定了」。
 */

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AssetDetailPane } from '@/features/browser/AssetDetailPane';
import { fetchAssetHistory, fetchAssets } from '@/services/inspectorClient';
import { searchKnowledge } from '@/services/knowledgeClient';
import type { AssetView } from '@/types/inspector';
import type { KnowledgeSearchHit, KnowledgeSearchResult } from '@/types/knowledge';

vi.mock('@/services/inspectorClient', () => ({
  fetchAssetHistory: vi.fn(),
  fetchAssets: vi.fn(),
}));

vi.mock('@/services/knowledgeClient', () => ({
  searchKnowledge: vi.fn(),
}));

const mockedSearch = vi.mocked(searchKnowledge);
const mockedHistory = vi.mocked(fetchAssetHistory);
const mockedAssets = vi.mocked(fetchAssets);

beforeEach(() => {
  mockedSearch.mockReset();
  mockedHistory.mockReset();
  mockedAssets.mockReset();
  /*
    出处与关系组也会发请求，两个都返回**数组**（inspectorClient.ts:206、:263）。
    给它们喂 `{items:[]}` 会让关系组抛 `loaded.filter is not a function`，
    而那条错误也是 role="alert"——本组的失败用例就会抓到别人的 alert。
  */
  mockedHistory.mockResolvedValue([]);
  mockedAssets.mockResolvedValue([]);
});

function asset(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'a1',
    project_id: 'p1',
    asset_type: 'character',
    name: '苏尘',
    summary: null,
    payload: { cultivation: '炼气三层', location: '青云宗' },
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

function hit(overrides: Partial<KnowledgeSearchHit> = {}): KnowledgeSearchHit {
  return {
    source_type: 'knowledge_chunk',
    source_id: 'k1',
    snippet: '魔域设定补充',
    distance: 0.12,
    relevance: 0.92,
    ...overrides,
  };
}

function result(overrides: Partial<KnowledgeSearchResult> = {}): KnowledgeSearchResult {
  return {
    project_id: 'p1',
    query: '苏尘',
    available: true,
    unavailable_reason: null,
    hits: [],
    searched_library_ids: ['external'],
    excluded_library_names: [],
    message: '',
    ...overrides,
  };
}

/** 展开「相关知识」。收起状态下不发请求，所以每个用例都要先点开。 */
async function expandKnowledge() {
  const head = await screen.findByRole('button', { name: /相关知识/ });
  head.click();
  return head;
}

describe('相关知识', () => {
  it('收起时不发检索请求', async () => {
    render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await screen.findByRole('button', { name: /相关知识/ });
    expect(mockedSearch).not.toHaveBeenCalled();
  });

  it('查询词是设定名，项目 id 取自资产自身', async () => {
    mockedSearch.mockResolvedValue(result());
    render(<AssetDetailPane asset={asset({ name: '苏尘', project_id: 'p9' })} sectionLabel="角色" />);
    await expandKnowledge();

    await waitFor(() => { expect(mockedSearch).toHaveBeenCalled(); });
    const [projectId, query] = mockedSearch.mock.calls[0]!;
    expect(projectId).toBe('p9');
    expect(query).toBe('苏尘');
    // payload 里的字段值不许进查询词，否则检索去匹配「炼气三层」这种字面。
    expect(query).not.toContain('炼气三层');
  });

  it('检索没开时说清缺的是 embedding，不说成「没有资料」', async () => {
    mockedSearch.mockResolvedValue(result({
      available: false,
      unavailable_reason: '未绑定 embedding 槽位',
    }));
    render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await expandKnowledge();

    const note = await screen.findByText(/语义检索没开/);
    expect(note.textContent).toContain('未绑定 embedding 槽位');
    /*
      这一档最怕被读成「知识库是空的」——那会让用户去导入资料，
      而导入完仍然检索不到。
    */
    expect(screen.queryByText(/没有与「苏尘」相关的资料/)).toBeNull();
  });

  it('检索开了但没命中，明说是「跑了但没有」', async () => {
    mockedSearch.mockResolvedValue(result({ available: true, hits: [] }));
    render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await expandKnowledge();

    expect(await screen.findByText(/检索跑了，但知识库里没有与「苏尘」相关的资料/)).toBeTruthy();
    expect(screen.queryByText(/语义检索没开/)).toBeNull();
  });

  it('有命中时列出相关度，百分比直接来自后端 relevance', async () => {
    mockedSearch.mockResolvedValue(result({
      hits: [hit({ relevance: 0.92 }), hit({ source_id: 'c35', source_type: 'chapter', snippet: '第 35 章', relevance: 0.71 })],
    }));
    const { container } = render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await expandKnowledge();

    await waitFor(() => { expect(container.querySelectorAll('.xrel')).toHaveLength(2); });
    expect(screen.getByText('92%')).toBeTruthy();
    expect(screen.getByText('71%')).toBeTruthy();
    // 两种来源用不同缩写：知识库资料是外部参考，章节是本书已写的内容。
    expect(screen.getByText('MD')).toBeTruthy();
    expect(screen.getByText('CH')).toBeTruthy();
  });

  it('请求失败走 alert，不伪装成「没有相关资料」', async () => {
    mockedSearch.mockRejectedValue(new Error('连接被拒绝'));
    render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await expandKnowledge();

    const alert = await screen.findByText(/连接被拒绝/);
    expect(alert.getAttribute('role')).toBe('alert');
    expect(screen.queryByText(/知识库里没有与/)).toBeNull();
  });

  it('「不改 Canon」那句话在有命中时也要在', async () => {
    mockedSearch.mockResolvedValue(result({ hits: [hit()] }));
    render(<AssetDetailPane asset={asset()} sectionLabel="角色" />);
    await expandKnowledge();

    const bold = await screen.findByText('知识库资料');
    expect(bold.closest('p')!.textContent).toContain('不会');
    expect(bold.closest('p')!.textContent).toContain('Canon');
  });
});

/**
 * 稿在正式设定下面画了一条「有 1 项待确认变更：修为 炼气三层 → 炼气五层」
 * （3631）。后端表达不了这层关系（见组件文件头列的三条），所以这里钉的是
 * **不许凭空出现**：编一条出来，用户会去 Canon 确认里找那几项，而那里没有。
 */
describe('待确认变更提示', () => {
  beforeEach(() => {
    mockedSearch.mockResolvedValue(result());
  });

  it('正式设定不显示「有 N 项待确认变更」', () => {
    render(<AssetDetailPane asset={asset({ status: 'canon' })} sectionLabel="角色" />);
    expect(screen.queryByText(/项待确认变更/)).toBeNull();
    expect(screen.queryByText(/还不是正式设定/)).toBeNull();
  });

  it('候选自身给出「这条还不是正式设定」与去确认的入口', () => {
    render(
      <AssetDetailPane
        asset={asset({ status: 'candidate', proposed_by_agent: 'fact_extractor' })}
        onOpenCanon={vi.fn()}
        sectionLabel="角色"
      />,
    );

    const note = screen.getByRole('note');
    expect(note.textContent).toContain('fact_extractor');
    expect(note.textContent).toContain('还不是正式设定');
    // 详情里不许有「直接接受」——那会绕开 Canon 确认那道闸门。
    expect(screen.getByRole('button', { name: '去 Canon 确认' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /接受|写入/ })).toBeNull();
  });
});
