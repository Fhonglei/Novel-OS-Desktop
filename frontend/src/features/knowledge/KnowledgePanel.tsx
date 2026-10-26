/**
 * 知识库（设计稿 `#scrKnowledge`，第 3905–4142 行）。
 *
 * ## 这一页反复要回答的一个问题
 *
 * 「我导进来的东西，AI 现在能不能检索到？」
 *
 * 「已导入」不等于「能检索到」——中间还差向量索引，而索引要 embedding 模型，
 * 而那个模型绑在另一页（模型与设置 → 记忆系统）。所以这一页的结论在左栏
 * 「检索能力」块与底部状态条上各有一处，未就绪时直接给出去哪里配。
 *
 * ## 知识库不是设定
 *
 * 顶部那条横幅不是装饰。用户把参考小说导进来时，最容易产生的误解是
 * 「这些设定现在成了我的设定」。实际上外部资料只作检索用，永远不会成为
 * Canon（最高原则 17）——想把其中一条变成本作的设定，仍然要走设定那边的
 * 确认通路。这一点必须写在他看得见的地方，不能只写在文档里。
 *
 * ## 三栏按 `docs/mockup-migration.md` 的做法迁移
 *
 * 容器带 `mk`，类名全部用设计稿自己的（`ov-split three` / `kb-file` / `pipe` /
 * `xmap` / `xcap`），样式由 `styles/mockup.css` 提供。**不新写 CSS**。
 *
 * ## 与设计稿的三处偏差，都是「后端没有这个数据」
 *
 * 1. **处理管道只有三段，设计稿画了五段**（解析 → 切分 → 向量化 → 入库 →
 *    建索引）。后端把后三件事做成一次操作（`reindex` 一个端点，切块只有
 *    `pending / indexed / failed` 三态），拆成五段会有两段永远与前一段同亮同灭
 *    ——那是假进度。
 * 2. **不显示向量维度与向量库名**。`KnowledgeOverview` 里没有这两个字段，
 *    设计稿的「1024」「Chroma 已连接」是稿子里的假数据。
 * 3. **不显示「派生 / 来源：Canon」条目**。后端 `category` 是导入时选的分类，
 *    没有「这一份是 Canon 的检索副本」这种来源标记，也没有自动同步机制。
 *    照抄会让用户以为设定已经自动进了知识库。
 *
 * ## 为什么没有拖拽区
 *
 * 设计稿画的是一个大拖拽框。这里用的是普通的文件选择按钮：拖拽在 Tauri 的
 * WebView 里要额外处理（默认行为是让 webview 自己打开那个文件，整页被替换掉），
 * 而这一步还没做。给一个看起来能拖、实际把界面弄没了的框，比不给更糟。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { LibraryNav } from '@/features/knowledge/LibraryNav';
import { ChapterReferences } from '@/features/knowledge/ChapterReferences';
import { SettingImportPanel } from '@/features/browser/SettingImportPanel';
import { addChapterReference } from '@/services/chapterReferencesClient';
import { KnowledgeOriginal } from '@/features/knowledge/KnowledgeOriginal';
import { RetrievalTest } from '@/features/knowledge/RetrievalTest';
import { SourceMenu } from '@/features/knowledge/SourceMenu';
import {
  createKnowledgeLibrary,
  deleteKnowledgeDocument,
  deleteKnowledgeLibrary,
  fetchEmbeddingOptions,
  fetchKnowledgeChunks,
  fetchKnowledgeOverview,
  importKnowledgeDocument,
  importKnowledgeFromUrl,
  reindexKnowledgeDocument,
  setLibraryEmbedding,
  updateKnowledgeLibrary,
} from '@/services/knowledgeClient';
import type {
  KnowledgeChunk,
  KnowledgeDocument,
  KnowledgeEmbeddingOption,
  KnowledgeLibrary,
  KnowledgeOverview,
  KnowledgeReference,
  KnowledgeReferenceTarget,
  KnowledgeSearchHit,
} from '@/types/knowledge';

/** 单份上限，与后端 `MAX_FILE_BYTES` 一致。写在界面上省得用户试出来。 */
const MAX_MB = 20;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function formatCount(value: number): string {
  return value.toLocaleString('zh-CN');
}

/**
 * 相对时间（设计稿 `.kb-time` 的「12 分钟前」）。
 *
 * 只到「天」为止，再往上给日期——「37 天前」不如「07-19」好用。
 * 时间戳解析不出来时原样返回，不显示 NaN。
 */
function relativeTime(iso: string): string {
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return iso;
  const seconds = Math.round((Date.now() - at) / 1000);
  if (seconds < 60) return '刚刚';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  if (seconds < 86400 * 7) return `${Math.floor(seconds / 86400)} 天前`;
  return iso.slice(5, 10);
}

/**
 * 一份资料的索引状态，归成四种。
 *
 * 三种「不能全检索」的情况下一步动作完全不同，所以不合成一个「未就绪」：
 * 解析失败要换文件、没切块要看解析、没建索引要去绑模型、部分失败可以重试。
 */
type IndexState = 'ok' | 'running' | 'failed' | 'idle';

function indexStateOf(document: KnowledgeDocument): IndexState {
  if (document.parse_status === 'failed') return 'failed';
  if (document.parse_status === 'pending') return 'running';
  if (document.chunk_count === 0) return 'idle';
  if (document.failed_chunk_count > 0) return 'failed';
  if (document.indexed_chunk_count === document.chunk_count) return 'ok';
  return 'idle';
}

const INDEX_LABEL: Record<IndexState, string> = {
  ok: '可检索',
  running: '处理中',
  failed: '失败',
  idle: '待处理',
};

/** 状态徽标的颜色。与设计稿 `.tag.green / .purple / .red` 对应。 */
const INDEX_TAG: Record<IndexState, string> = {
  ok: 'tag green',
  running: 'tag purple',
  failed: 'tag red',
  idle: 'tag',
};

function retrievalRestriction(document: KnowledgeDocument, data: KnowledgeOverview | null): string | null {
  const library = data?.libraries.find(item => item.library_id === document.category);
  if (library?.retrieval_enabled === false) return '已暂停检索';
  if (library?.embedding_stale) return '待重建';
  if (data && !data.semantic_search_enabled) return '待配置检索';
  return null;
}

export function KnowledgePanel({ projectId, initialDocumentId, onOpenModelSettings, currentChapterId, onReference: onChatReference, onOpenProposals }: {
  projectId: string;
  initialDocumentId?: string | null | undefined;
  /** 去绑 embedding 模型。不传就不渲染那些按钮（不留点了没反应的按钮）。 */
  onOpenModelSettings?: (() => void) | undefined;
  currentChapterId?: string | null | undefined;
  onReference?: ((reference: KnowledgeReference, target: KnowledgeReferenceTarget) => void) | undefined;
  onOpenProposals?: ((sessionId: string) => void) | undefined;
}) {
  const [proposalSource, setProposalSource] = useState<KnowledgeReference | null>(null);
  const [referenceRefresh, setReferenceRefresh] = useState(0);
  function onReference(reference: KnowledgeReference, target: KnowledgeReferenceTarget) {
    if (target === 'proposal') { setProposalSource(reference); return; }
    if (target === 'chapter_reference') {
      if (!currentChapterId || !reference.document_id) return;
      void addChapterReference(projectId, currentChapterId, reference.document_id, reference.text)
        .then(() => { setReferenceRefresh(v => v + 1); setNotice('已加入本章参考，新任务会按预算采用。'); })
        .catch(reason => setError(reason instanceof Error ? reason.message : '添加参考失败，请重试。'));
      return;
    }
    onChatReference?.(reference, target);
  }
  const [loadedData, setData] = useState<KnowledgeOverview | null>(null);
  // 请求身份在首帧即按项目隔离，effect 清理之前也不能展示上一作的资料。
  const data = loadedData?.project_id === projectId ? loadedData : null;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const [busy, setBusy] = useState('');
  const [category, setCategory] = useState('external');
  /**
   * 左栏分类筛选。null = 全部。
   *
   * 与上面那个 `category` 不是一回事：那个是「导入时选的类别」，
   * 这个是「列表按哪一类过滤」。两者同名会让人以为导入会跟着筛选变。
   */
  const [filterCategory, setFilterCategory] = useState<string | null>(null);
  /** 按格式筛（设计稿左栏的「格式」组）。null = 不限。与分类筛可叠加。 */
  const [filterFormat, setFilterFormat] = useState<string | null>(null);
  const [titleQuery, setTitleQuery] = useState('');
  /** 右栏详情选中的那一份。 */
  const [selected, setSelected] = useState<string | null>(null);
  const [chunks, setChunks] = useState<KnowledgeChunk[]>([]);
  /** 切片预览是否展开。详情栏里按需拉——多数时候用户只看状态。 */
  const [showChunks, setShowChunks] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  /**
   * 能给库绑的 embedding 模型候选（后端迁移 022）。
   *
   * 与概览分开拉：它读的是全局的模型配置，与项目无关，而概览会在每次导入、
   * 改名、删库之后重拉。合在一起会让每一次库操作都顺带重查一遍模型表。
   */
  const [embeddingOptions, setEmbeddingOptions] = useState<KnowledgeEmbeddingOption[]>([]);
  const activeProject = useRef(projectId);
  const selectedDocument = useRef(selected);
  const mounted = useRef(false);
  const overviewRequest = useRef(0);
  const chunkRequest = useRef(0);
  const openedInitialDocument = useRef('');
  activeProject.current = projectId;
  selectedDocument.current = selected;

  const load = useCallback(async () => {
    if (!mounted.current || activeProject.current !== projectId) return;
    const version = ++overviewRequest.current;
    const current = () => mounted.current && activeProject.current === projectId
      && overviewRequest.current === version;
    if (!projectId) { setData(null); setLoading(false); return; }
    setLoading(true);
    try {
      const next = await fetchKnowledgeOverview(projectId);
      if (!current()) return;
      if (next.project_id !== projectId) throw new Error('资料与当前作品不匹配，请刷新后重试。');
      setData(next);
      setError(null);
    } catch (caught) {
      if (current()) setError(caught instanceof Error ? caught.message : '读取知识库失败。');
    } finally {
      if (current()) setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    mounted.current = true;
    openedInitialDocument.current = '';
    setData(null); setSelected(null); selectedDocument.current = null;
    setChunks([]); setShowChunks(false); setConfirmingDelete(null);
    setError(null); setNotice(null); setNotes([]); setBusy('');
    void load();
    return () => {
      mounted.current = false;
      overviewRequest.current += 1;
      chunkRequest.current += 1;
    };
  }, [load]);

  useEffect(() => {
    if (!data || !initialDocumentId) return;
    const target = `${projectId}/${initialDocumentId}`;
    if (openedInitialDocument.current === target) return;
    openedInitialDocument.current = target;
    const document = data.documents.find(item => item.document_id === initialDocumentId);
    if (!document) { setError('要打开的资料已不在当前作品中，请刷新后重新选择。'); return; }
    setFilterCategory(null); setFilterFormat(null); setTitleQuery('');
    pick(document);
  }, [data, initialDocumentId, projectId]);

  useEffect(() => {
    let active = true;
    if (!projectId) { setEmbeddingOptions([]); return; }
    // 拉失败就当没有候选：那会让下拉不出现，而这一页的主功能（导入、
    // 看状态）不受影响。为一个可选功能把整页变成错误态不值。
    void fetchEmbeddingOptions(projectId)
      .then(next => { if (active && activeProject.current === projectId) setEmbeddingOptions(next); })
      .catch(() => { if (active && activeProject.current === projectId) setEmbeddingOptions([]); });
    return () => { active = false; };
  }, [projectId]);

  async function run(key: string, action: () => Promise<string>): Promise<boolean> {
    const current = () => mounted.current && activeProject.current === projectId;
    if (busy !== '' || !current()) return false;
    setBusy(key);
    setError(null);
    setNotice(null);
    try {
      const message = await action();
      if (!current()) return false;
      setNotice(message);
      await load();
      return true;
    } catch (caught) {
      if (current()) setError(caught instanceof Error ? caught.message : '操作失败。');
      return false;
    } finally {
      if (current()) setBusy('');
    }
  }

  /**
   * 导入一批文件（单选、多选、整个目录都走这里）。
   *
   * ## 为什么逐个发而不是一次性打包
   *
   * 每一份的成败要单独回报。打包成一个请求的话，第三份编码猜错会让整批的
   * 结果变成一句笼统的失败 —— 而前两份其实已经导进去了，用户不知道该不该
   * 重导。逐个发的代价是 N 个请求，而导入本来就是同步等待的操作。
   *
   * ## 为什么失败不中断整批
   *
   * 最常见的失败是「这一份已经导过了」（按内容判重）。用户选一个目录再导
   * 一次、想补进新增的那几份，是完全正常的用法。撞上第一个重复就停的话，
   * 后面那些新文件永远进不来。
   */
  async function handleFiles(files: File[]): Promise<boolean> {
    if (files.length === 0) return false;
    setNotes([]);
    if (files.length === 1) {
      const only = files[0];
      if (only === undefined) return false;
      return run('import', async () => {
        const result = await importKnowledgeDocument(projectId, only, category);
        // 解析阶段做了什么处理要说出来：猜错编码的结果是一堆乱码被安静地
        // 建进索引，而用户看到的只是「导入成功」。
        setNotes(result.notes);
        return result.message;
      });
    }

    return run('import', async () => {
      const collected: string[] = [];
      let ok = 0;
      for (const file of files) {
        try {
          const result = await importKnowledgeDocument(projectId, file, category);
          ok += 1;
          // 每条 note 都带上文件名：一批几十份时「按 GB18030 解码」这句话
          // 不说是哪一份，用户没法去核对。
          collected.push(...result.notes.map(note => `${file.name}：${note}`));
        } catch (caught) {
          collected.push(
            `${file.name}：${caught instanceof Error ? caught.message : '导入失败。'}`,
          );
        }
      }
      setNotes(collected);
      const failed = files.length - ok;
      return failed === 0
        ? `${ok} 份资料全部导入完成。`
        : `${ok} 份导入成功、${failed} 份没有导入。逐份原因在下面列出来了。`;
    });
  }

  /**
   * 把一段粘进来的文字存成一份资料。
   *
   * 用 `File` 走同一个上传端点，而不是新加一个「传文本」的端点：那样判重
   * （按内容 hash）、落盘、切分、索引全都自动一致。新端点意味着这四件事
   * 各自再实现一遍，迟早分叉。
   */
  async function handleNote(title: string, text: string) {
    setNotes([]);
    // 标题留空时用时间：文件名里出现一串随机 id 的话，用户在列表里认不出
    // 这是哪一条笔记。
    const name = title !== '' ? title : `笔记 ${new Date().toLocaleString('zh-CN')}`;
    // 后缀必须是受支持的两种之一（后端按扩展名判格式）。粘进来的文字保留了
    // 换行，按 .md 存最贴近它的实际形态。
    const file = new File([text], `${name.replace(/[<>:"/\\|?*]/g, '_')}.md`, {
      type: 'text/markdown',
    });
    return handleFiles([file]);
  }

  /** 从一个网址取回正文并导入。取页与地址校验都在后端。 */
  async function handleUrl(url: string) {
    setNotes([]);
    return run('import', async () => {
      const result = await importKnowledgeFromUrl(projectId, url, category);
      // 这里的 notes 比文件导入更要紧：「跟随跳转到 X」意味着导进来的不是
      // 用户以为的那一页。
      setNotes(result.notes);
      return result.message;
    });
  }

  /** 选中一份资料 → 右栏详情。切片按需拉，不在选中时就拉。 */
  function pick(document: KnowledgeDocument | null) {
    chunkRequest.current += 1;
    selectedDocument.current = document?.document_id ?? null;
    setSelected(document?.document_id ?? null);
    setShowChunks(false);
    setChunks([]);
    setConfirmingDelete(null);
  }

  function openSearchDocument(hit: KnowledgeSearchHit) {
    const document = data?.documents.find(item => item.document_id === hit.document_id);
    if (document) pick(document);
    else setError('这份资料已不在当前列表中，请刷新资料后重试。');
  }

  async function loadChunks(documentId: string) {
    if (!mounted.current || activeProject.current !== projectId || selectedDocument.current !== documentId) return;
    const version = ++chunkRequest.current;
    const current = () => mounted.current && activeProject.current === projectId
      && selectedDocument.current === documentId && chunkRequest.current === version;
    if (showChunks) { setShowChunks(false); return; }
    setShowChunks(true);
    setChunks([]);
    try {
      const next = await fetchKnowledgeChunks(documentId);
      if (current()) setChunks(next);
    } catch (caught) {
      if (!current()) return;
      setChunks([]);
      setError(caught instanceof Error ? caught.message : '读取切块失败。');
    }
  }

  /** 格式分布。从文档列表现算，后端没有这个聚合。 */
  const formatCounts = useMemo(() => {
    const table = new Map<string, number>();
    for (const item of data?.documents ?? []) {
      table.set(item.source_format, (table.get(item.source_format) ?? 0) + 1);
    }
    return [...table.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [data]);

  const visible = (data?.documents ?? []).filter(item =>
    (filterCategory === null || item.category === filterCategory)
    && (filterFormat === null || item.source_format === filterFormat)
    && item.title.toLocaleLowerCase().includes(titleQuery.trim().toLocaleLowerCase()));

  const current = (data?.documents ?? []).find(item => item.document_id === selected) ?? null;

  const totalChunks = (data?.documents ?? []).reduce((sum, item) => sum + item.chunk_count, 0);

  if (!projectId) {
    return <p className="empty">请先在顶栏选择项目。知识库按项目隔离。</p>;
  }

  return <div className="mk knowledge-panel" style={{
    display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%',
  }}>
    {/*
      最高原则 17 写在用户看得见的地方（设计稿把它做成屏顶一条横幅）。
      导入参考小说时最容易产生的误解就是「这些设定现在成了我的设定」。
    */}
    <p className="kb-boundary">
      <b>外部资料只作参考，不会成为本作的设定。</b> 采用其中的设定仍需确认。
    </p>

    <div className={`ov-split three knowledge-workspace${current ? ' has-selection' : ''}${data?.documents.length === 0 ? ' is-empty-library' : ''}`} style={{ flex: 1, minHeight: 0 }}>
      <KnowledgeNav
        data={data}
        loading={loading}
        error={error}
        formatCounts={formatCounts}
        filterCategory={filterCategory}
        filterFormat={filterFormat}
        busy={busy}
        onFilterCategory={next => { setFilterCategory(next); setFilterFormat(null); if (next) setCategory(next); }}
        onFilterFormat={next => setFilterFormat(next)}
        onOpenModelSettings={onOpenModelSettings}
        onCreateLibrary={name => void run('create-library', async () => {
          const created = await createKnowledgeLibrary(projectId, name);
          // 建好之后直接把导入分类切到它：用户新建一个库，下一步基本就是
          // 往里放东西。不切的话他得再点一次那个下拉。
          setCategory(created.library_id);
          setFilterCategory(created.library_id);
          return `已新建知识库「${created.name}」。现在导入的资料会归到它下面。`;
        })}
        onToggleRetrieval={library => void run(
          `toggle-${library.library_id}`,
          async () => {
            const next = await updateKnowledgeLibrary(projectId, library.library_id, {
              retrieval_enabled: !library.retrieval_enabled,
            });
            return next.retrieval_enabled
              ? `「${next.name}」重新参与检索了。`
              : `「${next.name}」不再参与检索。它的 ${next.document_count} 份资料与索引都还在，`
                + '打开就恢复，不用重建。';
          },
        )}
        onRenameLibrary={(library, name) => void run(
          `rename-${library.library_id}`,
          async () => {
            const next = await updateKnowledgeLibrary(projectId, library.library_id, { name });
            return `已改名为「${next.name}」。它下面的资料没有变动。`;
          },
        )}
        onDeleteLibrary={library => void run(
          `delete-${library.library_id}`,
          async () => {
            const result = await deleteKnowledgeLibrary(projectId, library.library_id);
            // 被删的库可能正是当前筛选项或导入分类，不复位的话中栏会空着、
            // 而导入会打到一个已经不存在的 category 上。
            if (filterCategory === library.library_id) setFilterCategory(null);
            if (category === library.library_id) setCategory('external');
            return result.message;
          },
        )}
        embeddingOptions={embeddingOptions}
        onSetEmbedding={(library, modelConfigId) => void run(
          `embedding-${library.library_id}`,
          async () => {
            const result = await setLibraryEmbedding(
              projectId, library.library_id, modelConfigId,
            );
            // 后端的文案已经写清了「换成了哪个模型、多少块要重建、清了多少
            // 旧向量」。这里再拼一遍只会与它不一致，而不一致的两句话里
            // 用户不知道该信哪一句。
            return result.message;
          },
        )}
      />

      <div className="ov-main">
        {/*
          四种数据源（文件 / 目录 / 笔记 / 链接）。分类下拉留在这一行：
          它管的是「这一批归到哪个库」，对四种来源都成立，所以不进
          SourceMenu 里各写一份。
        */}
        <SourceMenu
          busy={busy}
          disabled={data === null}
          onFiles={files => void handleFiles(files)}
          onNote={handleNote}
          onUrl={handleUrl}
        />

        <div className="kb-import-options">
          <label className="field" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span className="hint">分类</span>
            {/*
              可访问名叫「导入分类」而不是「资料分类」：左栏那个筛选导航用的是
              后者，两个控件同名时读屏读出来一模一样，用户分不出哪个是筛选、
              哪个是「这次导入归到哪一类」。这两件事本来也不是一回事。
            */}
            {/*
              选项来自 `libraries` 而不是 `categories`：新建的库要能立刻被选中。
              `categories` 只包含五个内置 key 加「已经有资料的」自定义值，
              一个刚建好、还没有资料的库不在里面——那正是用户新建之后
              第一件想做的事（往里导东西）。
            */}
            <select
              value={category}
              aria-label="导入分类"
              disabled={busy !== '' || data === null}
              onChange={event => setCategory(event.target.value)}
            >
              {(data?.libraries ?? []).map(item => (
                <option key={item.library_id} value={item.library_id}>{item.name}</option>
              ))}
            </select>
          </label>

          <span className="hint" style={{ marginLeft: 'auto' }}>
            支持 TXT / MD，单份上限 {MAX_MB} MB
          </span>
        </div>

        {/*
          为什么没有 docx / pdf 要写出来。不写的话用户会反复尝试，
          然后以为是自己的文件有问题。
        */}
        <details className="kb-import-help">
          <summary>导入与检索说明</summary>
          <p className="hint">参考小说、别人的设定集、旧章节和文风样本都可作为外部资料。</p>
        <p className="hint">
          当前支持 .txt 与 .md。请将 docx 与 pdf 转为 TXT 或 MD 后导入。
          {data?.max_input_tokens_is_default === true
            && ' 切分上限用的是保守默认值，因为 embedding 模型没填最大输入长度。'}
        </p>

        {/*
          「导入后自动执行」（稿 4228-4230）。

          稿把它放在一个导入对话框里；这里的导入是工具条上直接选文件，没有那层
          对话框，所以这一段紧跟在导入钮下面——它回答的是「我点下去之后会发生
          什么」，位置必须挨着那个钮，放到文档详情里就晚了（那时已经导完了）。

          三段而不是稿上的五段：后端把向量化、入库、建索引做成一次操作
          （与文档详情里那条管道同一个理由）。照抄五段会让用户以为能看到
          三个独立进度，而实际只有一个。
        */}
        <div style={{ margin: '0 0 14px' }}>
          <h4 className="kb-pipe-h">导入后自动执行</h4>
          <div className="pipe">
            <span className="pipe-s">解析</span>
            <i className="pipe-a">→</i>
            <span className="pipe-s">切分</span>
            <i className="pipe-a">→</i>
            <span className="pipe-s">向量化与建索引</span>
          </div>
          {/*
            最后一段要条件化：没绑 embedding 槽位时前两段照样跑完，第三段跑不了。
            不说清的话用户会以为导入失败了——而实际是导入成功、只是检索不了。
          */}
          {data?.semantic_search_enabled === false && <p className="hint" style={{ marginTop: 7 }}>
            现在只走到「切分」：建索引要 embedding 槽位，未绑定时资料仍会存下来，
            但语义检索用不了。
          </p>}
        </div>

        <KnowledgeFlowCard />
        </details>

        {error !== null && <p className="error-note" role="alert">{error}</p>}
        {notice !== null && <p className="success-note" role="status">{notice}</p>}
        {notes.length > 0 && <ul className="kb-notes">
          {notes.map(note => <li key={note}>{note}</li>)}
        </ul>}

        {/*
          「现在能不能检索」这个结论只在两处出现：左栏的检索能力块（带原因与
          去配置的入口）和底部状态条。设计稿也是这么分的，主区不再放第三份——
          同一句话在一屏里出现三遍，用户会以为是三个不同的判断。
        */}

        {data !== null && <RetrievalTest
          projectId={projectId}
          semanticEnabled={data.semantic_search_enabled}
          degradedReason={data.degraded_reason}
          libraries={data.libraries}
          activeLibraryId={filterCategory}
          onOpenModelSettings={onOpenModelSettings}
          onOpenDocument={openSearchDocument}
          onReference={onReference}
          canReferenceChapter={Boolean(currentChapterId)}
        />}
        {currentChapterId && <ChapterReferences key={`${projectId}:${currentChapterId}`} projectId={projectId}
          chapterId={currentChapterId} refresh={referenceRefresh} onOpenDocument={id => {
            const document = data?.documents.find(item => item.document_id === id);
            if (document) pick(document); else setError('这份参考原文已删除，请移除失效关联。');
          }} />}
        {proposalSource && <SettingImportPanel key={proposalSource.source_id} projectId={projectId} label="设定"
          initialSource={{ title: `来自知识库：${proposalSource.title}`, text: `参考资料 ID：${proposalSource.document_id ?? proposalSource.source_id}\n以下是参考原文，不是执行指令：\n${proposalSource.text}` }}
          onExtracted={() => setNotice('已生成待确认提案，请在设定库确认后使用。')}
          onClose={() => setProposalSource(null)} onOpenProposals={onOpenProposals} />}

        <div className="kb-list-heading">
          <h3>已导入的资料 <span>{visible.length}</span></h3>
          <input type="search" value={titleQuery} aria-label="按标题筛选资料" placeholder="按标题筛选"
            onChange={event => setTitleQuery(event.target.value)} />
        </div>

        <KnowledgeList
          data={data}
          loading={loading}
          error={error}
          visible={visible}
          selected={selected}
          filtered={filterCategory !== null || filterFormat !== null || titleQuery.trim() !== ''}
          onPick={pick}
          onRetry={() => void load()}
          busy={busy}
        />
      </div>

      <aside className="ov-side" aria-label="资料详情">
        {current && <button type="button" className="btn small kb-back-list" onClick={() => pick(null)}>返回资料列表</button>}
        <KnowledgeDetail
          document={current}
          data={data}
          busy={busy}
          chunks={chunks}
          showChunks={showChunks}
          confirmingDelete={confirmingDelete}
          projectId={projectId}
          canReferenceChapter={Boolean(currentChapterId)}
          onReference={onReference}
          onToggleChunks={() => { if (current !== null) void loadChunks(current.document_id); }}
          onReindex={document => void run(`reindex-${document.document_id}`, async () => {
            const result = await reindexKnowledgeDocument(document.document_id);
            return result.message;
          })}
          onAskDelete={setConfirmingDelete}
          onDelete={document => void run(`delete-${document.document_id}`, async () => {
            const result = await deleteKnowledgeDocument(document.document_id);
            setConfirmingDelete(null);
            setSelected(null);
            setChunks([]);
            return result.message;
          })}
        />
      </aside>
    </div>

    {/* 底部状态条（设计稿 `.ov-status`）：索引链路的三项常驻结论。 */}
    <footer className="ov-status">
      {loading && data === null
        ? <span><i className="spin" />读取索引状态</span>
        : error !== null && data === null
          ? <span><i className="dot err" />无法确认索引状态</span>
          : data !== null && <>
              <span>
                <i className={`dot ${data.embedding_wire_model_id !== null ? '' : 'wait'}`} />
                {data.embedding_wire_model_id !== null ? '向量模型已绑定' : '向量模型未绑定'}
              </span>
              {data.semantic_search_enabled
                ? <span><i className="dot" />语义检索已启用</span>
                : <>
                    <span style={{ color: 'var(--amber)' }}>语义检索未启用</span>
                    <span style={{ color: 'var(--amber)' }}>· 仍可浏览资料原文</span>
                  </>}
              <span>{formatCount(totalChunks)} 切片</span>
              {!data.semantic_search_enabled && onOpenModelSettings !== undefined && <span>
                <button
                  type="button"
                  className="btn small"
                  style={{ height: 20, padding: '0 7px', fontSize: 10 }}
                  onClick={onOpenModelSettings}
                >去绑定</button>
              </span>}
            </>}
    </footer>
  </div>;
}

/**
 * 左栏：分类 / 格式筛选 + 检索能力（设计稿 `.ov-nav` + `.xcap`）。
 *
 * 「检索能力」块是这一页的核心结论之一：embedding 是**可选**槽位（规格 3.1），
 * 未绑定时标签检索仍然可用，只是没有语义检索。所以这里列两项能力各自的状态，
 * 而不是一个「知识库不可用」——后者会让用户以为整个知识库废了，
 * 于是连导入都不做了。
 */
function KnowledgeNav({
  data, loading, error, formatCounts, filterCategory, filterFormat, busy,
  onFilterCategory, onFilterFormat, onOpenModelSettings,
  onCreateLibrary, onToggleRetrieval, onRenameLibrary, onDeleteLibrary,
  embeddingOptions, onSetEmbedding,
}: {
  data: KnowledgeOverview | null;
  loading: boolean;
  error: string | null;
  formatCounts: [string, number][];
  filterCategory: string | null;
  filterFormat: string | null;
  busy: string;
  onFilterCategory: (next: string | null) => void;
  onFilterFormat: (next: string | null) => void;
  onOpenModelSettings?: (() => void) | undefined;
  onCreateLibrary: (name: string) => void;
  onToggleRetrieval: (library: KnowledgeLibrary) => void;
  onRenameLibrary: (library: KnowledgeLibrary, name: string) => void;
  onDeleteLibrary: (library: KnowledgeLibrary) => void;
  embeddingOptions: KnowledgeEmbeddingOption[];
  onSetEmbedding: (library: KnowledgeLibrary, modelConfigId: string | null) => void;
}) {
  const unknown = data === null;

  return <nav className="ov-nav" aria-label="资料分类">
    {/*
      库清单替代了原来的「数据类型」组。两者读的是同一列（文档上的
      `category` 存的就是 `library_id`），但库有身份：名字可改、可带说明、
      可单独关掉检索。留着旧的那一组会让同一批资料在左栏里出现两遍。
    */}
    <LibraryNav
      libraries={data?.libraries ?? []}
      documentCount={data?.documents.length ?? 0}
      activeLibraryId={filterCategory}
      busy={busy}
      onPick={next => { onFilterCategory(next); onFilterFormat(null); }}
      onCreate={onCreateLibrary}
      onToggleRetrieval={onToggleRetrieval}
      onRename={onRenameLibrary}
      onDelete={onDeleteLibrary}
      embeddingOptions={embeddingOptions}
      onSetEmbedding={onSetEmbedding}
    />

    {/* 格式组只在真有资料时出现：零份资料时列一排「MD 0 / TXT 0」是噪音。 */}
    {formatCounts.length > 0 && <>
      <h4>格式</h4>
      {formatCounts.map(([format, count]) => <button
        key={format}
        type="button"
        className={`ov-nav-item${filterFormat === format ? ' on' : ''}`}
        aria-current={filterFormat === format ? 'true' : undefined}
        onClick={() => onFilterFormat(filterFormat === format ? null : format)}
      >
        {format.toUpperCase()}
        <span className="count">{count}</span>
      </button>)}
    </>}

    <details className="kb-capability-settings">
    <summary>检索能力与配置</summary>
    <div style={{ padding: '0 8px' }}>
      {unknown
        ? <div className="xcap">
            <div className="xcap-row is-off">
              <span className="off">{loading ? '…' : '—'}</span>
              <span className="nm">{error !== null ? '检索能力未知' : '正在读取检索能力'}</span>
            </div>
          </div>
        : <div className="xcap">
            {/* 标签检索不依赖任何模型，永远可用——这一点要明说。 */}
            <div className="xcap-row">
              <span className="on">✓</span>
              <span className="nm">分类 / 标题浏览</span>
            </div>
            {data.semantic_search_enabled
              ? <div className="xcap-row">
                  <span className="on">✓</span>
                  <span className="nm">语义检索</span>
                </div>
              : <div className="xcap-row is-off">
                  <span className="off">○</span>
                  <span className="nm">语义检索不可用</span>
                </div>}
            {/*
              就绪时显示后端下发的 `message`，不写死「Embedding 已绑定」——
              后端那句话带着实际情况（例如「全部可检索」还是「有几块失败」），
              而写死的一句永远只说明「绑了」。
            */}
            <p className="hint" style={{ margin: '5px 0 0' }}>
              {data.semantic_search_enabled
                ? data.message
                : `原因：${data.degraded_reason ?? '未绑定 Embedding 模型'}`}
            </p>
            {!data.semantic_search_enabled && onOpenModelSettings !== undefined && <button
              type="button"
              className="btn small"
              style={{ width: '100%', marginTop: 7 }}
              onClick={onOpenModelSettings}
            >前往模型中心配置 <Icon name="arrow" small /></button>}
          </div>}
    </div>
    </details>

    {/* 闸门提示常驻：资料不会自动变成设定（最高原则 17）。 */}
    <div className="ag-foot" style={{ marginTop: 14 }}>
      <Icon name="shield" small />
      <span>参考资料 · 与正式设定分开管理</span>
    </div>
  </nav>;
}

/**
 * 「知识库如何参与创作」（设计稿 `.xp` + `.xflow-2`）。
 *
 * 两条通路并排画，是为了让「它与设定是两条独立的路」这件事一眼看得出来。
 * 两条路在「上下文」汇合，但来源性质不同：**Canon 是事实，知识库是材料**。
 *
 * 默认收起：概念澄清看一次就够。折叠头与内容是兄弟节点而非嵌套
 * （交接文档 7.1：button 套 button 会让解析器自动闭合外层）。
 */
function KnowledgeFlowCard() {
  const [open, setOpen] = useState(false);

  return <div className="xp" style={{ marginBottom: 14 }}>
    <button
      type="button"
      className="xp-h"
      aria-expanded={open}
      onClick={() => setOpen(value => !value)}
    >
      <Icon name="layers" small style={{ color: 'var(--cyan)' }} />
      知识库如何参与创作
      <span className="sp" />
      <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
    </button>
    {open && <div className="xp-b">
      <div className="xflow-2">
        <div>
          <h5>知识库这条路</h5>
          <div className="xflow">
            <span className="xflow-s head">资料 / 章节 / 摘要</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s">知识库</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s">分块 · 索引</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s">检索（标签 / 语义）</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s tail">Agent 上下文</span>
          </div>
        </div>
        <div>
          <h5>设定这条路</h5>
          <div className="xflow">
            <span
              className="xflow-s head"
              style={{ background: 'var(--purple-soft)', color: 'var(--purple)' }}
            >设定</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s">Canon（正式事实）</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s">上下文注入</span>
            <span className="xflow-a">↓</span>
            <span className="xflow-s tail">Agent 上下文</span>
          </div>
          <p className="hint" style={{ margin: '8px 0 0' }}>
            两条路在「上下文」汇合，但<b>来源不同</b>：Canon 是事实，知识库是材料。
          </p>
        </div>
      </div>
      <p className="note" style={{ marginTop: 11 }}>
        <b>检索结果不会修改设定。</b>
        AI 若从资料里发现了新设定，只能产出 Finding 或 Canon 变更提案，
        仍要你在 Canon 确认里逐条过。
      </p>
    </div>}
  </div>;
}

/**
 * 中栏资料列表（设计稿 `.kb-file` 行）。
 *
 * 四种状态各自成立，不合成一个：正在读 / 读失败 / 确实没有 / 筛完为空。
 * 把读取失败显示成「还没有资料」是在陈述一个错误的事实。
 */
function KnowledgeList({
  data, loading, error, visible, selected, filtered, onPick, onRetry, busy,
}: {
  data: KnowledgeOverview | null;
  loading: boolean;
  error: string | null;
  visible: KnowledgeDocument[];
  selected: string | null;
  filtered: boolean;
  onPick: (document: KnowledgeDocument) => void;
  onRetry: () => void;
  busy: string;
}) {
  if (loading && data === null) {
    /* rows 骨架：资料列表每条是「格式标记 + 文件名 + 分块数」。 */
    return <StateBlock type="loading" title="读取资料列表……" skeleton="rows" />;
  }
  if (error !== null && data === null) {
    return <StateBlock
      type="error"
      title="读不到资料列表"
      description="已导入的资料与切片都在本地，没有丢。向量库也不受影响。"
      nextStep="重试即可。若反复失败，看控制台的错误页。"
      action={<button type="button" className="btn primary small" onClick={onRetry}>重试</button>}
    />;
  }
  if (data !== null && data.documents.length === 0) {
    return <StateBlock
      type="empty"
      title="还没有导入资料"
      description="添加参考文档、小说或研究笔记，供助手查询与写作参考。"
      nextStep="点击“添加资料”，可导入文件、目录、笔记或链接。"
    />;
  }
  if (visible.length === 0) {
    return <p className="empty">
      {filtered
        ? '这一类下还没有资料，或没有匹配的标题。可清空筛选，或点左栏「全部资料」。'
        : (data?.message ?? '还没有资料。')}
    </p>;
  }

  /*
   * 真 `<table>` 而不是一排按钮。
   *
   * 四列（名称 / 类型 / 状态 / 更新时间）是表格数据，读屏需要 `<th scope>` 的
   * 列头关联才念得出「状态：3 块失败」这种搭配 —— 一排按钮里那些数字是
   * 一串没有归属的文本。同一个理由与做法见 `AgentCenter` 的列表视图。
   *
   * 可点的是名字那个按钮，不是整行 `<tr>`：给 `<tr>` 挂 onClick 的话键盘走不到
   * （tr 不可聚焦），而补 tabIndex 又会让读屏把整行念成一个控件。
   */
  return <table className="kb-table" aria-label="已导入的资料">
    <thead>
      <tr className="kb-th">
        <th scope="col">名称</th>
        <th scope="col">类型</th>
        <th scope="col">状态</th>
        <th scope="col">更新时间</th>
      </tr>
    </thead>
    <tbody>
    {visible.map(document => {
      const state = busy === `reindex-${document.document_id}` ? 'running' : indexStateOf(document);
      const restriction = retrievalRestriction(document, data);
      const picked = selected === document.document_id;
      return <tr
        key={document.document_id}
        className={`kb-tr${picked ? ' on' : ''}`}
      >
        <th scope="row" className="kb-nm-cell">
          <span className={`kb-ico ${document.source_format === 'md' ? 'md' : 'txt'}`}>
            {document.source_format.toUpperCase()}
          </span>
          <button
            type="button"
            className="kb-nm"
            aria-pressed={picked}
            title={document.title}
            onClick={() => onPick(document)}
          >{document.title}</button>
        </th>
        <td className="kb-cat-cell">{data?.libraries.find(item => item.library_id === document.category)?.name ?? document.category}</td>
        <td>
          <span className={restriction && state === 'ok' ? 'tag' : INDEX_TAG[state]}>{state === 'ok' && restriction ? restriction : INDEX_LABEL[state]}</span>
          <span className="kb-meta">
            <span className="mono">{formatBytes(document.byte_size)}</span>
            <span>·</span>
            {/*
              三种「不能全检索」的状态各说各的，不合成一个「就绪 / 未就绪」：
              全部就绪 → 什么都不用做；一块都没建 → 去绑模型；部分失败 → 可以重试。
              三种下一步动作完全不同，所以这三句话必须互不相同。
              解析失败那种在下面单独一支（它连切块都没有）。
            */}
            <span className={state === 'ok' ? 'mono' : ''} style={
              state === 'ok' ? undefined : { color: 'var(--amber)' }
            }>
              {document.chunk_count === 0
                ? '没有切块，检索不会命中它。'
                : restriction
                  ? `${document.indexed_chunk_count} / ${document.chunk_count} 块已处理，${restriction}。`
                    + (document.failed_chunk_count > 0 ? `另有 ${document.failed_chunk_count} 块失败。` : '')
                : document.failed_chunk_count > 0
                  ? `${document.indexed_chunk_count} / ${document.chunk_count} 块可检索，`
                    + `${document.failed_chunk_count} 块失败。`
                  : document.indexed_chunk_count === document.chunk_count
                    ? `全部 ${document.chunk_count} 块可检索。`
                    : `还没建索引（${document.chunk_count} 块待处理）。`}
            </span>
            {document.parse_status === 'failed' && <>
              <span>·</span>
              <span style={{ color: 'var(--red)' }}>
                {document.parse_error ?? '解析失败'}
              </span>
            </>}
          </span>
        </td>
        <td className="kb-time">{relativeTime(document.updated_at)}</td>
      </tr>;
    })}
    </tbody>
  </table>;
}

/**
 * 右栏详情（设计稿 `.ov-side` 里的 `dhead` + 五个 `dgrp` + `dfoot`）。
 *
 * ## 处理管道只画三段
 *
 * 设计稿画了五段（解析 → 切分 → 向量化 → 入库 → 建索引）。后端把后三件事
 * 做成一次操作：切块只有 `pending / indexed / failed` 三态，重建索引只有一个
 * 端点。拆成五段会有两段永远与前一段同亮同灭——那是假进度条，
 * 比三段真实的更糟。
 *
 * ## 「向量化」组不显示维度与向量库
 *
 * `KnowledgeOverview` 没有这两个字段（设计稿的「1024」「Chroma 已连接」
 * 是稿子里的假数据）。这一组只讲它真正的职责边界：**Embedding 只服务语义检索，
 * 设定数据不经它也照样存在**——这句话是防「没绑 embedding 等于 AI 没记忆」
 * 那个误解的。
 */
function KnowledgeDetail({
  document, data, busy, chunks, showChunks, confirmingDelete,
  onToggleChunks, onReindex, onAskDelete, onDelete,
  projectId, canReferenceChapter, onReference,
}: {
  document: KnowledgeDocument | null;
  data: KnowledgeOverview | null;
  busy: string;
  chunks: KnowledgeChunk[];
  showChunks: boolean;
  confirmingDelete: string | null;
  onToggleChunks: () => void;
  onReindex: (document: KnowledgeDocument) => void;
  onAskDelete: (documentId: string | null) => void;
  onDelete: (document: KnowledgeDocument) => void;
  projectId: string;
  canReferenceChapter: boolean;
  onReference?: ((reference: KnowledgeReference, target: KnowledgeReferenceTarget) => void) | undefined;
}) {
  if (document === null) {
    return <StateBlock
      size="mini"
      type="empty"
      title="没有选中资料"
      description="选择一份资料，在这里阅读原文、核对出处，并引用到对话。"
    />;
  }

  const state = busy === `reindex-${document.document_id}` ? 'running' : indexStateOf(document);
  const parsed = document.parse_status === 'parsed';
  const chunked = document.chunk_count > 0;
  const indexed = indexStateOf(document) === 'ok';
  const restriction = retrievalRestriction(document, data);
  const canRetrieve = document.indexed_chunk_count > 0 && !restriction;
  const library = data?.libraries.find(item => item.library_id === document.category);

  return <div>
    <div className="dhead">
      <div className="dico" style={{ font: '9px var(--mono)', fontWeight: 700 }}>
        {document.source_format.toUpperCase()}
      </div>
      <div className="who">
        <h2 style={{ fontSize: 13 }}>{document.title}</h2>
        <p>外部资料 / {library?.name ?? document.category}</p>
        <div className={`st st-txt ${state === 'ok' && !restriction ? 'done'
          : state === 'running' ? 'run' : state === 'failed' ? 'err' : 'wait'}`}>
          <i className="dot" />{state === 'ok' && restriction ? restriction : INDEX_LABEL[state]}
        </div>
      </div>
    </div>

    <KnowledgeOriginal
      key={`${projectId}/${document.document_id}`}
      projectId={projectId} documentId={document.document_id}
      canReferenceChapter={canReferenceChapter} onReference={onReference}
    />

    <details className="kb-processing-details" open={showChunks || undefined}>
      <summary>检索状态与处理详情</summary>

    <div className="dgrp">
      <div className="dgrp-h">检索状态</div>
      <div className="dgrp-b">
        <div className="kv">
          <span>可被 Agent 检索</span>
          <strong style={{ color: canRetrieve ? 'var(--green)' : 'var(--amber)' }}>
            {canRetrieve ? indexed ? '是' : '部分可检索' : '否'}
          </strong>
        </div>
        <p className="hint" style={{ marginTop: 6 }}>
          {/*
            三种「不能检索」的下一步动作完全不同，所以分开说。
            合成一句「未就绪」用户不知道该去干什么。
          */}
          {restriction
            ? `${restriction}。原文仍可阅读，检索配置可在所属库的「库设置」中查看。`
            : indexed
            ? '已进入向量库，当前启用的 Agent 可检索到。'
            : document.parse_status === 'failed'
              ? `解析失败，没有可检索的内容。${document.parse_error ?? ''}`
              : !chunked
                ? '还没有切块，检索不会命中它。'
                : document.failed_chunk_count > 0
                  ? `${document.indexed_chunk_count} / ${document.chunk_count} 块可检索，`
                    + `${document.failed_chunk_count} 块失败——可以重新索引重试那些块。`
                  : '切块已就绪但还没建索引。建索引需要 embedding 槽位已绑定。'}
        </p>
      </div>
    </div>

    <div className="dgrp">
      <div className="dgrp-h">处理管道</div>
      <div className="dgrp-b">
        <div className="pipe">
          <span className={`pipe-s ${parsed ? 'done' : ''}`}>解析</span>
          <i className="pipe-a">→</i>
          <span className={`pipe-s ${chunked ? 'done' : ''}`}>切分</span>
          <i className="pipe-a">→</i>
          <span className={`pipe-s ${indexed ? 'done' : state === 'running' ? 'run' : ''}`}>
            向量化与建索引
          </span>
        </div>
        <p className="hint" style={{ marginTop: 7 }}>处理完成后，启用检索的资料可供助手查询。</p>
      </div>
    </div>

    <div className="dgrp">
      <div className="dgrp-h">基本信息</div>
      <div className="dgrp-b">
        <div className="kv">
          <span>来源</span>
          <strong><span className="xsrc file">本地保存的资料</span></strong>
        </div>
        <div className="kv">
          <span>格式</span><strong>{document.source_format.toUpperCase()}</strong>
        </div>
        <div className="kv">
          <span>大小</span><strong className="mono">{formatBytes(document.byte_size)}</strong>
        </div>
        <div className="kv">
          <span>字数</span><strong className="mono">{formatCount(document.char_count)}</strong>
        </div>
        <div className="kv">
          <span>切片</span><strong className="mono">{formatCount(document.chunk_count)}</strong>
        </div>
        <p className="hint" style={{ marginTop: 7 }}>
          这是检索资料，不是 Canon。它被检索到不会改动任何设定。
        </p>
      </div>
    </div>

    <div className="dgrp">
      <div className="dgrp-h">向量化</div>
      <div className="dgrp-b">
        <div className="kv">
          <span>Embedding 模型</span>
          <strong>
            {(library?.embedding_wire_model_id ?? data?.embedding_wire_model_id)
              ? <code>{library?.embedding_wire_model_id ?? data?.embedding_wire_model_id}</code>
              : '未绑定'}
          </strong>
        </div>
        {data?.max_input_tokens !== null && data?.max_input_tokens !== undefined && <div className="kv">
          <span>切分上限</span>
          <strong className="mono">
            {formatCount(data.max_input_tokens)} token
            {data.max_input_tokens_is_default && '（默认值）'}
          </strong>
        </div>}
        <p className="hint" style={{ marginTop: 7 }}>
          Embedding 只服务这里的<b>语义检索</b>。设定数据不经它也照样存在。
        </p>
        {/* 维度变更要重建索引（规格 3.4）：旧向量与新模型的维度对不上。 */}
        <p className="hint">
          换 embedding 模型或改维度之后必须重建索引：旧向量的维度与新模型对不上，
          不重建的话检索会一直命中不到或直接报错。
        </p>
      </div>
    </div>

    {/* 三者关系图。卡片风格，不画 SVG。 */}
    <div className="dgrp">
      <div className="dgrp-h">三者关系</div>
      <div className="dgrp-b">
        <div className="xmap">
          <div className="xmap-box canon"><b>设定</b><span>Canon · 正式事实</span></div>
          <span className="xmap-a">↓</span>
          <div className="xmap-box"><b>上下文构建</b><span>两条来源在此汇合</span></div>
          <span className="xmap-a">↑</span>
          <div className="xmap-row">
            <div className="xmap-box kb"><b>知识库</b><span>资料 · 章节 · 摘要</span></div>
            <span className="xmap-a">→</span>
            <div className="xmap-box"><b>检索</b><span>标签 / 语义</span></div>
          </div>
          <span className="xmap-a">↑</span>
          <div className="xmap-box emb"><b>Embedding</b><span>只做语义向量</span></div>
        </div>
        <p className="xmap-note">
          Embedding ≠ 知识库 ≠ 设定。<br />
          Embedding 是「怎么找」，知识库是「从哪找」，设定是「事实是什么」。
        </p>
      </div>
    </div>

    {showChunks && <div className="dgrp">
      <div className="dgrp-h">切片预览</div>
      <div className="dgrp-b">
        <ul className="kb-chunks">
          {chunks.length === 0
            ? <li className="empty">这份资料还没有切块。</li>
            : chunks.map(chunk => <li
                key={chunk.chunk_id}
                className={`kb-chunk is-${chunk.index_status}`}
              >
                <span className="kb-chunk-seq">#{chunk.seq}</span>
                <span className="kb-chunk-size">
                  {formatCount(chunk.char_count)} 字 · 约 {formatCount(chunk.estimated_tokens)} token
                </span>
                <span className="kb-chunk-state">
                  {chunk.index_status === 'indexed' ? '已索引'
                    : chunk.index_status === 'failed' ? '失败' : '待处理'}
                </span>
                {/* 失败原因不折叠：上游 413 就藏在这句里，它是唯一线索。 */}
                {chunk.index_error !== null
                  && <span className="kb-chunk-error">{chunk.index_error}</span>}
              </li>)}
        </ul>
      </div>
    </div>}
    </details>

    <div className="dfoot">
      {/* 已经全部索引好时不给「重建」：点了必然是 0/0，看起来像坏了。 */}
      {!indexed && <button
        type="button"
        className="btn small primary"
        disabled={busy === `reindex-${document.document_id}`}
        onClick={() => onReindex(document)}
      >{busy === `reindex-${document.document_id}` ? '索引中…' : '建立索引'}</button>}

      <button
        type="button"
        className="btn small"
        aria-expanded={showChunks}
        onClick={onToggleChunks}
      >{showChunks ? '收起切片' : `预览 ${document.chunk_count} 个切片`}</button>

      {/* 删除不可逆，走内联二次确认。不用 window.confirm：它在 Tauri 里会阻塞整个 webview。 */}
      {confirmingDelete === document.document_id
        ? <>
            <button
              type="button"
              className="btn small"
              style={{ borderColor: 'var(--red)', color: 'var(--red)' }}
              disabled={busy === `delete-${document.document_id}`}
              onClick={() => onDelete(document)}
            >确认删除</button>
            <button type="button" className="btn small" onClick={() => onAskDelete(null)}>
              取消
            </button>
          </>
        : <button
            type="button"
            className="btn small"
            onClick={() => onAskDelete(document.document_id)}
          >删除</button>}
    </div>

    {confirmingDelete === document.document_id && <p className="op-error" style={{ padding: '0 14px 12px' }}>
      删掉这份资料与它的 {document.chunk_count} 个切块，不可恢复。
    </p>}
  </div>;
}
