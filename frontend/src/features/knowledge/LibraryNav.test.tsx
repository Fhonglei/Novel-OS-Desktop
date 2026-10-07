/**
 * 命名知识库左栏的测试（后端迁移 021）。
 *
 * ## 这里守的四件事
 *
 * 1. **关掉检索的库要在行上被认出来**，而且不能只靠颜色。用户看到「命中 0 条」
 *    时，第一件要排除的就是「是不是我把这个库关了」——那个信息必须在他扫一眼
 *    左栏时就出现，不然他会去查资料和模型，两个错误方向。
 * 2. **删库的确认文案必须说清资料不会被删**。后端把资料迁到「外部资料」；
 *    不写出来的话用户不敢删，左栏就一直堆着他不想要的分组。
 * 3. **不用 `window.confirm`**：它在 Tauri 的 webview 里会阻塞整个窗口。
 * 4. **内置库不给删除钮**。给一个点了必然报 400 的钮，比不给更糟。
 *
 * 改名与新建都是「回车提交、Esc 放弃」，所以键盘路径本身就是主路径，
 * 不是可选的无障碍加分项。
 */

import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi, type Mock } from 'vitest';

import { LibraryNav } from '@/features/knowledge/LibraryNav';
import type { KnowledgeEmbeddingOption, KnowledgeLibrary } from '@/types/knowledge';

function libraryStub(overrides: Partial<KnowledgeLibrary> = {}): KnowledgeLibrary {
  return {
    library_id: 'novel',
    project_id: 'p1',
    name: '小说资料',
    description: '',
    retrieval_enabled: true,
    document_count: 2,
    chunk_count: 12,
    indexed_chunk_count: 12,
    sort_order: 0,
    is_builtin: true,
    embedding_model_config_id: null,
    embedding_wire_model_id: null,
    embedding_display_name: null,
    embedding_stale: false,
    created_at: '2026-08-21T10:00:00',
    updated_at: '2026-08-21T10:00:00',
    ...overrides,
  };
}

function optionStub(
  overrides: Partial<KnowledgeEmbeddingOption> = {},
): KnowledgeEmbeddingOption {
  return {
    model_config_id: 'cfg-small',
    wire_model_id: 'embed-small',
    display_name: '本机小模型',
    provider_name: '本机',
    usable: true,
    declares_embedding: true,
    dimensions: 768,
    ...overrides,
  };
}

/*
 * 每个 mock 都要显式写出签名。
 *
 * 裸 `vi.fn()` 的类型是 `Mock<Procedure | Constructable>`，它不提供任何可调用
 * 签名，直接当 props 传下去是 TS2322 —— 而报错信息指向 `render` 那一行，
 * 看起来像组件的 props 类型写错了。
 */
type Handlers = {
  onPick: Mock<(libraryId: string | null) => void>;
  onCreate: Mock<(name: string) => void>;
  onToggleRetrieval: Mock<(library: KnowledgeLibrary) => void>;
  onRename: Mock<(library: KnowledgeLibrary, name: string) => void>;
  onDelete: Mock<(library: KnowledgeLibrary) => void>;
  onSetEmbedding: Mock<
    (library: KnowledgeLibrary, modelConfigId: string | null) => void
  >;
};

function renderNav(options: {
  libraries?: KnowledgeLibrary[];
  documentCount?: number;
  activeLibraryId?: string | null;
  busy?: string;
  embeddingOptions?: KnowledgeEmbeddingOption[];
  openSettings?: boolean;
} = {}): Handlers {
  const handlers: Handlers = {
    onPick: vi.fn(),
    onCreate: vi.fn(),
    onToggleRetrieval: vi.fn(),
    onRename: vi.fn(),
    onDelete: vi.fn(),
    onSetEmbedding: vi.fn(),
  };
  render(<LibraryNav
    libraries={options.libraries ?? [libraryStub()]}
    documentCount={options.documentCount ?? 2}
    activeLibraryId={options.activeLibraryId ?? null}
    busy={options.busy ?? ''}
    // 默认不给候选：多数既有断言与模型选择无关，而给了候选就会多出一个
    // select，让那些按 role 找控件的断言多一个匹配项。
    embeddingOptions={options.embeddingOptions ?? []}
    {...handlers}
  />);
  // 既有用例验证设置里的动作；先按真实入口展开，再操作对应控件。
  if (options.openSettings !== false) {
    for (const summary of screen.getAllByLabelText(/库设置$/)) fireEvent.click(summary);
  }
  return handlers;
}

/**
 * 拿到某个库的那一行。
 *
 * 用 `/^名字/` 锚定：同一行上「重命名「小说资料」」的可访问名里也带库名，
 * 不锚定就是 Found multiple elements。
 */
function rowOf(name: string): HTMLElement {
  const button = screen.getByRole('button', { name: new RegExp(`^${name}`) });
  const row = button.closest('.kb-lib-row');
  if (row === null) throw new Error(`找不到「${name}」所在的库行`);
  return row as HTMLElement;
}

describe('检索开关', () => {
  it('默认收起库设置，点入口后才显示开关与模型配置', async () => {
    const user = userEvent.setup();
    renderNav({ openSettings: false, embeddingOptions: [optionStub()] });
    const toggle = screen.getByLabelText('「小说资料」库设置');
    const details = toggle.closest('details') as HTMLDetailsElement;
    // jsdom 的可访问性查询不排除关闭的 details；以原生展开状态验证隐藏边界。
    expect(details.open).toBe(false);
    expect(screen.getByLabelText('「小说资料」参与检索').closest('details')).toBe(details);
    expect(screen.getByLabelText('「小说资料」用哪个 embedding 模型').closest('details')).toBe(details);
    await user.click(toggle);
    expect(details.open).toBe(true);
    expect(screen.getByRole('checkbox', { name: '「小说资料」参与检索' })).toBeTruthy();
    expect(screen.getByRole('combobox', { name: '「小说资料」用哪个 embedding 模型' })).toBeTruthy();
  });
  it('开关是 checkbox，读屏能读出当前是开还是关', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({ library_id: 'character', name: '人物资料', retrieval_enabled: false }),
      ],
    });

    // 用按钮做开关的话读屏只念得出名字，念不出状态——而状态正是这个控件
    // 唯一要传达的信息。
    const on = screen.getByRole('checkbox', { name: '「小说资料」参与检索' }) as HTMLInputElement;
    const off = screen.getByRole('checkbox', { name: '「人物资料」参与检索' }) as HTMLInputElement;
    expect(on.checked).toBe(true);
    expect(off.checked).toBe(false);
  });

  it('点开关把整个库对象交回去，不只是 id', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('checkbox', { name: '「小说资料」参与检索' }));

    // 面板要靠 retrieval_enabled 算出「翻到哪一边」，靠 name 写提示文案，
    // 所以整个对象都要带上。
    expect(handlers.onToggleRetrieval).toHaveBeenCalledWith(
      expect.objectContaining({ library_id: 'novel', retrieval_enabled: true }),
    );
  });

  it('关着的库在行上有文字标记，不是只有颜色变淡', () => {
    renderNav({ libraries: [libraryStub({ name: '别人的小说', retrieval_enabled: false })] });

    // 颜色是唯一通道的话，色觉障碍用户与只是扫得快的用户都看不见。
    expect(within(rowOf('别人的小说')).getByText('不检索')).toBeTruthy();
  });

  it('有库关着时清单末尾说出「有几个」', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({
          library_id: 'character', name: '人物资料',
          retrieval_enabled: false, document_count: 3,
        }),
      ],
    });

    // 逐行标记回答「哪一个」，这一句回答「有没有」。用户在别处看到
    // 「命中 0 条」时需要的是后者。
    expect(screen.getByText(/有 1 个库不参与检索/)).toBeTruthy();
  });

  it('空库被关掉时不计入那句提示', () => {
    renderNav({
      libraries: [libraryStub({ retrieval_enabled: false, document_count: 0 })],
    });

    // 里面一份资料都没有的库，开着关着都检索不到东西。把它算进去只会让
    // 用户去排查一个不存在的问题。
    expect(screen.queryByText(/个库不参与检索/)).toBeNull();
  });

  it('开关正在请求时被禁用，防止连点发出两次相反的 PATCH', () => {
    renderNav({ busy: 'toggle-novel' });

    const box = screen.getByRole('checkbox', { name: '「小说资料」参与检索' }) as HTMLInputElement;
    expect(box.disabled).toBe(true);
  });
});

describe('新建知识库', () => {
  it('回车提交，名字裁掉首尾空白', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.type(screen.getByLabelText('新知识库的名字'), '  别人的小说  {Enter}');

    expect(handlers.onCreate).toHaveBeenCalledWith('别人的小说');
  });

  it('Esc 放弃，不发请求也不留输入框', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.type(screen.getByLabelText('新知识库的名字'), '写错了{Escape}');

    expect(handlers.onCreate).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('新知识库的名字')).toBeNull();
  });

  it('只打了空白就提交时当作放弃，不建一个空名字的库', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.type(screen.getByLabelText('新知识库的名字'), '   {Enter}');

    // 后端会用 422 拒掉空名字，但那是一次没必要的往返，而且错误提示
    // 出现在一个用户本来就没想建库的时刻。
    expect(handlers.onCreate).not.toHaveBeenCalled();
  });
});

describe('改名', () => {
  it('改完回车才提交，输入框预填当前名字', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: '重命名「小说资料」' }));
    const input = screen.getByLabelText('把「小说资料」改名为') as HTMLInputElement;
    // 预填是为了「改两个字」这种最常见的改名不用重打一遍。
    expect(input.value).toBe('小说资料');

    await user.clear(input);
    await user.type(input, '参考小说{Enter}');

    expect(handlers.onRename).toHaveBeenCalledWith(
      expect.objectContaining({ library_id: 'novel' }), '参考小说',
    );
  });

  it('没改动就提交不发请求', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: '重命名「小说资料」' }));
    await user.type(screen.getByLabelText('把「小说资料」改名为'), '{Enter}');

    // 一次无意义的 PATCH 会把 updated_at 推到现在，让「最近改过哪个库」失真。
    expect(handlers.onRename).not.toHaveBeenCalled();
  });

  it('内置库也能改名', () => {
    renderNav({ libraries: [libraryStub({ is_builtin: true })] });

    // 内置库不能删，但改名要允许：用户把「外部资料」叫成「别人的小说」是
    // 完全正常的整理方式，后端也允许（只有删除拦内置库）。
    expect(screen.getByRole('button', { name: '重命名「小说资料」' })).toBeTruthy();
  });
});

describe('删除', () => {
  it('内置库不给删除钮', () => {
    renderNav({ libraries: [libraryStub({ is_builtin: true })] });

    // 后端会用 400 拦下来。前端摆一个点了必然失败的钮，等于让用户去撞墙。
    expect(within(rowOf('小说资料')).queryByRole('button', { name: /删除/ })).toBeNull();
  });

  it('自建库走内联二次确认，且不碰 window.confirm', async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, 'confirm');
    const handlers = renderNav({
      libraries: [libraryStub({
        library_id: 'lib-x', name: '别人的小说', is_builtin: false, document_count: 3,
      })],
    });

    await user.click(screen.getByRole('button', { name: '删除「别人的小说」' }));
    // 第一次点只是进确认态，不能直接删。
    expect(handlers.onDelete).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '确认' }));

    expect(handlers.onDelete).toHaveBeenCalledWith(
      expect.objectContaining({ library_id: 'lib-x' }),
    );
    // window.confirm 在 Tauri 的 webview 里会阻塞整个窗口。
    expect(confirmSpy).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it('确认文案写出「资料会移到外部资料、不会被删」', async () => {
    const user = userEvent.setup();
    renderNav({
      libraries: [libraryStub({
        library_id: 'lib-x', name: '别人的小说', is_builtin: false, document_count: 3,
      })],
    });

    await user.click(screen.getByRole('button', { name: '删除「别人的小说」' }));

    // 重新找回、重新导入、重新建索引一份 20 万字的参考小说，代价远大于
    // 左栏多一个分组。所以这句话决定了用户敢不敢点。
    const row = rowOf('别人的小说');
    expect(row.textContent).toContain('外部资料');
    expect(row.textContent).toContain('不会被删掉');
    expect(row.textContent).toContain('3 份资料');
  });
});

describe('选中与计数', () => {
  it('「全部资料」的计数用传进来的文档总数，不是各库之和', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', document_count: 1 }),
        libraryStub({ library_id: 'character', name: '人物资料', document_count: 1 }),
      ],
      // 某份资料的 category 在库清单里没有对应行时，两个数会不一致。
      // 这时候界面上要显示文档列表的真实长度——那是中栏实际列出的份数。
      documentCount: 3,
    });

    expect(screen.getByRole('button', { name: /^全部资料/ }).textContent).toContain('3');
  });

  it('选中项用 aria-current 标出，不只靠颜色', () => {
    renderNav({ activeLibraryId: 'novel' });

    expect(screen.getByRole('button', { name: /^小说资料/ })
      .getAttribute('aria-current')).toBe('true');
    expect(screen.getByRole('button', { name: /^全部资料/ })
      .getAttribute('aria-current')).toBeNull();
  });

  it('点库行把 library_id 交回去，点「全部资料」交 null', async () => {
    const user = userEvent.setup();
    const handlers = renderNav();

    await user.click(screen.getByRole('button', { name: /^小说资料/ }));
    expect(handlers.onPick).toHaveBeenCalledWith('novel');

    await user.click(screen.getByRole('button', { name: /^全部资料/ }));
    expect(handlers.onPick).toHaveBeenCalledWith(null);
  });
});

/**
 * 每个库绑哪个 embedding 模型（后端迁移 022）。
 *
 * 这一组守的是「选错模型的代价是整个库重建索引」这件事：所以候选文字必须
 * 足以分辨两份配置，停用的配置必须仍然列出，而不是悄悄消失。
 */
describe('每个库的 embedding 模型', () => {
  function selectOf(libraryName: string): HTMLSelectElement {
    return screen.getByRole('combobox', {
      name: `「${libraryName}」用哪个 embedding 模型`,
    }) as HTMLSelectElement;
  }

  it('一个模型都没配时不画下拉', () => {
    renderNav({ embeddingOptions: [] });

    // 只有「跟随全局」一项的下拉点开是空的，看起来像界面坏了。
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  it('没绑模型的库停在「跟随全局」', () => {
    renderNav({ embeddingOptions: [optionStub()] });

    // 空字符串是「跟随全局」那一项的 value：null 不能当 option 的 value。
    expect(selectOf('小说资料').value).toBe('');
  });

  it('绑了模型的库把当前配置显示为选中项', () => {
    renderNav({
      libraries: [libraryStub({ embedding_model_config_id: 'cfg-small' })],
      embeddingOptions: [optionStub()],
    });

    // 不回显的话用户没法确认自己上次绑的是哪个，而这正是他打开下拉的目的。
    expect(selectOf('小说资料').value).toBe('cfg-small');
  });

  it('选一个模型时把库对象和 config id 一起交回去', async () => {
    const user = userEvent.setup();
    const handlers = renderNav({ embeddingOptions: [optionStub()] });

    await user.selectOptions(selectOf('小说资料'), 'cfg-small');

    // 面板要靠库名写提示文案、靠 library_id 发请求，所以整个对象都要带上。
    expect(handlers.onSetEmbedding).toHaveBeenCalledWith(
      expect.objectContaining({ library_id: 'novel' }), 'cfg-small',
    );
  });

  it('选「跟随全局」交 null，不是空字符串', async () => {
    const user = userEvent.setup();
    const handlers = renderNav({
      libraries: [libraryStub({ embedding_model_config_id: 'cfg-small' })],
      embeddingOptions: [optionStub()],
    });

    await user.selectOptions(selectOf('小说资料'), '');

    // 后端把 null 与「不改」分得很清（PUT 的 model_config_id 为 null 才是
    // 「改回跟随全局」）。这里交空字符串会被当成一个不存在的 config id。
    expect(handlers.onSetEmbedding).toHaveBeenCalledWith(
      expect.objectContaining({ library_id: 'novel' }), null,
    );
  });

  it('选项文字里带 wire ID，不只有显示名', () => {
    renderNav({
      embeddingOptions: [optionStub({
        wire_model_id: 'qwen3-embedding:0.6b', display_name: '本机小模型',
      })],
    });

    // 显示名不保证唯一：两个 Provider 可以用同一个显示名指向不同的 wire ID。
    // 只显示显示名的话，用户在两份配置之间分不出自己选的是哪个。
    const text = selectOf('小说资料').textContent ?? '';
    expect(text).toContain('qwen3-embedding:0.6b');
    expect(text).toContain('本机小模型');
  });

  it('停用的配置仍然列出，但标明已停用', () => {
    renderNav({
      embeddingOptions: [optionStub({ usable: false })],
    });

    // 藏起来的话，一个绑了它的库会显示成「跟随全局」——那是假信息。
    // 列出来并标注，用户才知道要去把 Provider 或模型重新启用。
    expect(selectOf('小说资料').textContent).toContain('［已停用］');
  });

  it('绑的配置被改成另一个模型时点名旧的 wire ID', () => {
    renderNav({
      libraries: [libraryStub({
        embedding_model_config_id: 'cfg-small',
        embedding_wire_model_id: 'qwen3-embedding:0.6b',
        embedding_stale: true,
      })],
      embeddingOptions: [optionStub()],
    });

    // 只说「配置变了」的话，用户不知道这跟检索结果有什么关系。要说清
    // 现有向量是旧模型算的，才解释得通为什么必须重建。
    const row = rowOf('小说资料');
    expect(row.textContent).toContain('qwen3-embedding:0.6b');
    expect(row.textContent).toContain('重建');
  });

  it('没过期时不出那句警告', () => {
    renderNav({
      libraries: [libraryStub({
        embedding_model_config_id: 'cfg-small', embedding_stale: false,
      })],
      embeddingOptions: [optionStub()],
    });

    expect(rowOf('小说资料').textContent).not.toContain('重建');
  });

  it('正在换模型时下拉禁用', () => {
    renderNav({ busy: 'embedding-novel', embeddingOptions: [optionStub()] });

    // 换模型会作废整库向量。连点两次等于连发两次作废，第二次的结果取决于
    // 哪个请求先到 —— 而两次的目标模型不同。
    expect(selectOf('小说资料').disabled).toBe(true);
  });

  it('参与检索的库之间模型不同时提示相关度不可比', () => {
    renderNav({
      libraries: [
        libraryStub({
          library_id: 'novel', name: '小说资料',
          embedding_model_config_id: 'cfg-small',
        }),
        libraryStub({ library_id: 'character', name: '人物资料' }),
      ],
      embeddingOptions: [optionStub()],
    });

    // 跟随全局也算一种模型：它与任何显式绑定都不是同一个向量空间。
    expect(screen.getByText(/跨模型的数值不能直接比大小/)).toBeTruthy();
  });

  it('只有一种模型时不提示', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({ library_id: 'character', name: '人物资料' }),
      ],
      embeddingOptions: [optionStub()],
    });

    // 无条件提示等于永远在提示，用户会学会忽略它。
    expect(screen.queryByText(/跨模型的数值不能直接比大小/)).toBeNull();
  });

  it('关掉检索的库用什么模型不算进那句提示', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({
          library_id: 'character', name: '人物资料',
          retrieval_enabled: false, embedding_model_config_id: 'cfg-small',
        }),
      ],
      embeddingOptions: [optionStub()],
    });

    // 用户已经把那个库关了，这次检索根本不碰它的向量。还提示一句
    // 「结果不可比」会被当成误报，连带下次真的不可比时也被忽略。
    expect(screen.queryByText(/跨模型的数值不能直接比大小/)).toBeNull();
  });

  it('空库用什么模型也不算进那句提示', () => {
    renderNav({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({
          library_id: 'character', name: '人物资料',
          document_count: 0, embedding_model_config_id: 'cfg-small',
        }),
      ],
      embeddingOptions: [optionStub()],
    });

    // 一条向量都没有的库，绑什么模型都不会有结果进到这次检索里。
    expect(screen.queryByText(/跨模型的数值不能直接比大小/)).toBeNull();
  });
});
