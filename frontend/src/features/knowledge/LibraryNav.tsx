/**
 * 左栏的命名知识库清单（后端迁移 021）。
 *
 * ## 为什么开关就画在库行上
 *
 * 「这个库现在参不参与检索」是**每一行各自的状态**，不是一个全局设置。画在
 * 行上，一眼能看出「五个库里有一个是关着的」；收进设置面板里，用户只有在
 * 检索结果不对劲、并且想起来去翻设置时才会发现。
 *
 * 而检索结果不对劲的第一反应通常是「资料没导进去」或者「模型坏了」——
 * 两个错误方向，都会花掉很多时间。
 *
 * ## 开关关掉不等于资料不安全
 *
 * 这一点在开关的 title 里说清了：关掉只是不检索，资料与索引都留着。
 * 没有这句话的话，用户会把它当成「隔离外部资料、防止污染设定」的闸门——
 * 而那道闸门在后端是两张独立的表，与这个开关无关（最高原则 17）。
 * 误以为它是安全闸门的人，会为了「安全」把该用的资料也关掉。
 *
 * ## 删库不删资料，所以确认文案要说清
 *
 * 后端把资料迁到「外部资料」。确认时必须写出来——不写的话用户会以为
 * 「删掉这个库」等于「删掉里面那份 20 万字的参考小说」，于是不敢删，
 * 左栏就一直堆着他不想要的分组。
 *
 * ## 每个库用哪个 embedding 模型也画在行上（后端迁移 022）
 *
 * 理由与开关同一条：那是每一行各自的状态。而且它比开关更需要看得见——
 * 换 embedding 模型会让这个库的旧向量作废，用户必须能看出「我给这个库选的是
 * 哪个模型」，否则「检索结果不对」这件事根本无从下手。
 *
 * 下拉里**不做「哪个像是 embedding 模型」的筛选**：那要靠模型名判断，
 * 而代码里不出现真实模型名（最高原则 15、16）。用户配了什么就列什么，
 * 自己勾了「支持 embedding」的排在前面。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';
import type { KnowledgeEmbeddingOption, KnowledgeLibrary } from '@/types/knowledge';

/** 库名长度上限，与后端 `KnowledgeLibraryCreateRequest.name` 一致。 */
const MAX_NAME = 60;

export function LibraryNav({
  libraries, documentCount, activeLibraryId, busy, embeddingOptions,
  onPick, onCreate, onToggleRetrieval, onRename, onDelete, onSetEmbedding,
}: {
  libraries: KnowledgeLibrary[];
  /**
   * 「全部资料」那一行的数字。
   *
   * 不由各库之和现算：那两个数在「某份资料的 category 在库清单里没有对应行」
   * 时会不一致，而界面上「全部 3」下面只列出 2 份，看起来像丢了一份。
   * 直接用文档列表的长度，那是同一个事实的唯一来源。
   */
  documentCount: number;
  /** null = 全部资料。 */
  activeLibraryId: string | null;
  /** 正在进行的操作 key，用来禁用对应的按钮。 */
  busy: string;
  /**
   * 能绑的 embedding 模型候选。空数组 = 用户还没配任何模型，
   * 此时不画下拉，改画一句「先去配一个模型」——给一个只有「跟随全局」
   * 一项的下拉，用户点开会以为是界面坏了。
   */
  embeddingOptions: KnowledgeEmbeddingOption[];
  onPick: (libraryId: string | null) => void;
  onCreate: (name: string) => void;
  onToggleRetrieval: (library: KnowledgeLibrary) => void;
  onRename: (library: KnowledgeLibrary, name: string) => void;
  onDelete: (library: KnowledgeLibrary) => void;
  /** null = 改回跟随全局槽位。 */
  onSetEmbedding: (library: KnowledgeLibrary, modelConfigId: string | null) => void;
}) {
  /** 正在新建。null = 没在建。 */
  const [creating, setCreating] = useState<string | null>(null);
  /** 正在改名的库 id 与草稿名。 */
  const [renaming, setRenaming] = useState<{ id: string; draft: string } | null>(null);
  /** 正在确认删除的库 id。内联确认，不用 window.confirm（它在 Tauri 里会阻塞 webview）。 */
  const [confirming, setConfirming] = useState<string | null>(null);

  const disabledCount = libraries.filter(
    item => !item.retrieval_enabled && item.document_count > 0,
  ).length;

  /**
   * 参与检索的库里出现了不止一种 embedding 模型。
   *
   * 只看参与检索的：关掉的库用什么模型不影响这次检索的可比性，
   * 把它算进去会在「我已经把那个库关了」的情况下还提示一句，看起来像误报。
   * null（跟随全局）也算一种，它与任何显式绑定都不是同一个模型。
   */
  const mixedModels = new Set(
    libraries
      .filter(item => item.retrieval_enabled && item.document_count > 0)
      .map(item => item.embedding_model_config_id),
  ).size > 1;

  function submitCreate() {
    const name = (creating ?? '').trim();
    if (name === '') { setCreating(null); return; }
    onCreate(name);
    setCreating(null);
  }

  function submitRename() {
    if (renaming === null) return;
    const target = libraries.find(item => item.library_id === renaming.id);
    const name = renaming.draft.trim();
    // 没改动就不发请求：一次无意义的 PATCH 会把 updated_at 推到现在，
    // 让「最近改过哪个库」这个信息失真。
    if (target !== undefined && name !== '' && name !== target.name) {
      onRename(target, name);
    }
    setRenaming(null);
  }

  return <>
    <button
      type="button"
      className={`ov-nav-item${activeLibraryId === null ? ' on' : ''}`}
      aria-current={activeLibraryId === null ? 'true' : undefined}
      onClick={() => onPick(null)}
    >
      全部资料
      <span className="count">{documentCount}</span>
    </button>

    <h4 style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
      知识库
      <button
        type="button"
        className="btn small"
        style={{ height: 20, padding: '0 6px', fontSize: 10, marginLeft: 'auto' }}
        disabled={busy !== ''}
        onClick={() => setCreating('')}
      >新建</button>
    </h4>

    {creating !== null && <div style={{ padding: '0 8px 8px' }}>
      <input
        type="text"
        autoFocus
        value={creating}
        maxLength={MAX_NAME}
        aria-label="新知识库的名字"
        placeholder="例如：别人的小说"
        onChange={event => setCreating(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter') submitCreate();
          if (event.key === 'Escape') setCreating(null);
        }}
        onBlur={submitCreate}
        style={{ width: '100%' }}
      />
      <p className="hint" style={{ margin: '5px 0 0' }}>
        回车建好，Esc 放弃。建好之后在导入时的「分类」里选它。
      </p>
    </div>}

    {libraries.map(library => {
      const picked = activeLibraryId === library.library_id;
      const isRenaming = renaming?.id === library.library_id;

      if (isRenaming) {
        return <div key={library.library_id} style={{ padding: '0 8px 8px' }}>
          <input
            type="text"
            autoFocus
            value={renaming.draft}
            maxLength={MAX_NAME}
            aria-label={`把「${library.name}」改名为`}
            onChange={event => setRenaming({ id: library.library_id, draft: event.target.value })}
            onKeyDown={event => {
              if (event.key === 'Enter') submitRename();
              if (event.key === 'Escape') setRenaming(null);
            }}
            onBlur={submitRename}
            style={{ width: '100%' }}
          />
        </div>;
      }

      return <div key={library.library_id} className="kb-lib-row">
        <button
          type="button"
          className={`ov-nav-item${picked ? ' on' : ''}${
            library.retrieval_enabled ? '' : ' is-muted'}`}
          aria-current={picked ? 'true' : undefined}
          onClick={() => onPick(library.library_id)}
          title={library.description !== '' ? library.description : undefined}
        >
          {library.name}
          {/*
            关着的库要在行上直接看得见。只靠一个开关的视觉状态不够：
            左栏可以滚动，而「为什么这个库的资料检索不到」是用户扫一眼
            就该有答案的问题。
          */}
          {!library.retrieval_enabled && <span
            className="tag"
            style={{ marginLeft: 5, fontSize: 9 }}
          >不检索</span>}
          {library.embedding_stale && <span className="tag">待重建</span>}
          <span className="count">{library.document_count}</span>
        </button>

        <details className="kb-lib-settings">
          <summary aria-label={`「${library.name}」库设置`} title={`设置「${library.name}」`}>···</summary>
        <div className="kb-lib-ops">
          {/*
            开关用 checkbox 而不是按钮：读屏会读出「已选中 / 未选中」，
            那正是这个控件的语义。按钮只会读出名字，用户听不出当前状态。
          */}
          <label className="kb-lib-toggle" title={
            library.retrieval_enabled
              ? '正在参与检索。关掉后这个库的资料不出现在检索结果里，但资料与索引都留着，随时可以打开。'
              : '不参与检索。资料与索引都还在，打开就恢复，不用重建索引。'
          }>
            <input
              type="checkbox"
              checked={library.retrieval_enabled}
              disabled={busy !== ''}
              aria-label={`「${library.name}」参与检索`}
              onChange={() => onToggleRetrieval(library)}
            />
            <span className="hint">检索</span>
          </label>

          {/* 图标集里没有「编辑」这个符号，用文字。硬凑一个近似的图标
              （比如 diff）会让人猜不出它是干什么的。 */}
          <button
            type="button"
            className="kb-lib-op"
            aria-label={`重命名「${library.name}」`}
            title="重命名"
            disabled={busy !== ''}
            onClick={() => setRenaming({ id: library.library_id, draft: library.name })}
          >改名</button>

          {/* 内置库不给删除钮：给一个点了必然报错的钮，比不给更糟。 */}
          {!library.is_builtin && (confirming === library.library_id
            ? <button
                type="button"
                className="kb-lib-op is-danger"
                disabled={busy !== ''}
                onClick={() => { onDelete(library); setConfirming(null); }}
              >确认</button>
            : <button
                type="button"
                className="kb-lib-op"
                aria-label={`删除「${library.name}」`}
                title="删除这个库（里面的资料会移到「外部资料」，不会被删）"
                disabled={busy !== ''}
                onClick={() => setConfirming(library.library_id)}
              ><Icon name="trash" small /></button>)}
        </div>

        {confirming === library.library_id && <p className="hint" style={{
          padding: '0 8px 6px', color: 'var(--amber)',
        }}>
          删掉这个分组。里面的 {library.document_count} 份资料会移到「外部资料」，
          <b>不会被删掉</b>。
        </p>}

        <LibraryEmbeddingPicker
          library={library}
          options={embeddingOptions}
          busy={busy !== ''}
          onPick={onSetEmbedding}
        />
        </details>
      </div>;
    })}

    {/*
      有库被关着时在清单末尾提一句。逐行的「不检索」标记回答的是「哪一个」，
      这一句回答的是「有没有」——用户在别处看到「命中 0 条」时，需要的是后者。
    */}
    {disabledCount > 0 && <p className="hint" style={{ padding: '4px 8px 0' }}>
      有 {disabledCount} 个库不参与检索。它们的资料还在，只是检索时会跳过。
    </p>}

    {/*
      范围里混了不同模型时提一句。逐行的模型名回答「这个库用哪个」，
      这一句回答「这些库之间能不能比」——而后者在换库对比检索结果时
      会真的影响判断：两个模型的距离分布不同，相关度数值不可比。
    */}
    {mixedModels && <p className="hint" style={{ padding: '4px 8px 0' }}>
      这些库用了不止一个 embedding 模型。检索时相关度只在同一个模型的结果之间
      可比，跨模型的数值不能直接比大小。
    </p>}
  </>;
}

/**
 * 一个库的 embedding 模型选择（后端迁移 022）。
 *
 * ## 为什么是 select 而不是自定义下拉
 *
 * 原生 select 在键盘与读屏下都直接可用，且能读出「N 个选项中的第 M 个」。
 * 自造的下拉要自己接 aria-activedescendant 与方向键，而这里没有任何需要
 * 自定义渲染的理由——每一项就是一行文字。
 *
 * ## 为什么把 wire ID 也写进选项文字
 *
 * 显示名不保证唯一：同一个显示名可以在两个 Provider 下对应不同的 wire ID
 * （CLAUDE.md 记的那条）。只显示显示名的话，用户在两份配置之间分不出选的是哪个，
 * 而选错的后果是整个库要重建索引。
 */
function LibraryEmbeddingPicker({
  library, options, busy, onPick,
}: {
  library: KnowledgeLibrary;
  options: KnowledgeEmbeddingOption[];
  busy: boolean;
  onPick: (library: KnowledgeLibrary, modelConfigId: string | null) => void;
}) {
  if (options.length === 0) {
    return null;
  }

  const current = library.embedding_model_config_id;
  return <div className="kb-lib-embed">
    <label className="hint" htmlFor={`embed-${library.library_id}`}>模型</label>
    <select
      id={`embed-${library.library_id}`}
      className="kb-lib-embed-select"
      value={current ?? ''}
      disabled={busy}
      aria-label={`「${library.name}」用哪个 embedding 模型`}
      onChange={event => onPick(
        library,
        event.target.value === '' ? null : event.target.value,
      )}
    >
      <option value="">跟随全局</option>
      {options.map(option => <option
        key={option.model_config_id}
        value={option.model_config_id}
      >
        {option.wire_model_id}
        {option.display_name !== '' && option.display_name !== option.wire_model_id
          ? `（${option.display_name}）` : ''}
        {option.usable ? '' : '［已停用］'}
      </option>)}
    </select>

    {/*
      绑的配置被原地改成了另一个模型。必须说，而且要说清「向量是旧模型算的」——
      只说「配置变了」的话，用户不知道这与检索结果有什么关系。
    */}
    {library.embedding_stale && <p
      className="hint"
      style={{ margin: '3px 0 0', color: 'var(--amber)' }}
    >
      这个库的向量是用 {library.embedding_wire_model_id} 算的，而它绑的配置
      现在指向另一个模型。重建一次这个库的索引，否则检索结果不可信。
    </p>}
  </div>;
}
