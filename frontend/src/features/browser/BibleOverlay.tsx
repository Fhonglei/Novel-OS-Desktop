/** 设定浏览器：分类、列表、详情；录入流程在宽主区完成。 */
import { useEffect, useMemo, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { AssetDetailPane } from '@/features/browser/AssetDetailPane';
import { AssetForm } from '@/features/browser/AssetForm';
import { AssetList } from '@/features/browser/AssetList';
import { BibleSearchResults } from '@/features/browser/BibleSearchResults';
import { ExtractPanel } from '@/features/browser/ExtractPanel';
import { OutlineList } from '@/features/browser/OutlineList';
import type { OutlineChapterNavigation } from '@/features/browser/outlineChapters';
import { SettingImportPanel } from '@/features/browser/SettingImportPanel';
import { isFormSupported } from '@/features/browser/assetFormFields';
import { BIBLE_SECTIONS, assetTypeLabel, findBibleSection } from '@/features/browser/bibleSections';
import { fetchAsset, fetchBibleSummary } from '@/services/inspectorClient';
import type { AssetProposalTarget } from '@/types/assetProposal';
import type { AssetTypeSummary, AssetView } from '@/types/inspector';

interface Props {
  onOutlineChanged?: (() => void) | undefined;
  projectId: string;
  initialSectionId: string;
  onAskAssistant?: ((asset: AssetView) => void) | undefined;
  initialAssetId?: string | undefined;
  initialAssetType?: string | undefined;
  onOpenKnowledge?: (() => void) | undefined;
  /** 项目级候选确认，携带具体设定或导入批次。 */
  onOpenCanon?: ((target?: AssetProposalTarget) => void) | undefined;
  onOpenChapter?: OutlineChapterNavigation | undefined;
  chapterNavigationDisabled?: boolean | undefined;
  /** 从确认页返回时重读列表、详情和数量。 */
  refreshSignal?: number;
}

type MainMode = 'detail' | 'form' | 'extract' | 'import';
const MODE_LABEL: Record<MainMode, string> = {
  detail: '设定列表', form: '设定录入', extract: '从正文提取', import: '批量导入设定文档',
};

export function BibleOverlay({
  projectId, initialSectionId, initialAssetId, initialAssetType, onOpenKnowledge, onOpenCanon, onAskAssistant,
  onOpenChapter, chapterNavigationDisabled, refreshSignal = 0, onOutlineChanged,
}: Props) {
  const [sectionId, setSectionId] = useState(
    findBibleSection(initialSectionId) ? initialSectionId : BIBLE_SECTIONS[0]!.id,
  );
  const section = findBibleSection(sectionId) ?? BIBLE_SECTIONS[0]!;
  const [selected, setSelected] = useState<AssetView | null>(null);
  const [query, setQuery] = useState('');
  const [searchScope, setSearchScope] = useState<'category' | 'all'>('category');
  const [statusFilter, setStatusFilter] = useState<AssetView['status'] | 'all'>('all');
  const [summary, setSummary] = useState<AssetTypeSummary[] | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const [sidePane, setSidePane] = useState<MainMode>('detail');
  const [editing, setEditing] = useState<AssetView | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const selectionIntent = useRef(0);
  const formType = editing?.asset_type ?? section.assetType;
  const formLabel = editing === null ? section.label : assetTypeLabel(editing.asset_type);
  const editingMain = sidePane !== 'detail';

  useEffect(() => {
    if (!projectId) { setSummary(null); setSummaryError(null); return; }
    let cancelled = false;
    fetchBibleSummary(projectId).then(loaded => {
      if (!cancelled) { setSummary(loaded); setSummaryError(null); }
    }).catch((caught: unknown) => {
      if (!cancelled) setSummaryError(caught instanceof Error ? caught.message : '读取设定计数失败。');
    });
    return () => { cancelled = true; };
  }, [projectId, refreshToken, refreshSignal]);

  useEffect(() => {
    const initialType = initialAssetType ?? (initialSectionId === 'outline' ? 'outline' : findBibleSection(initialSectionId)?.assetType);
    if (!initialAssetId || !initialType) return;
    setSectionId(findBibleSection(initialSectionId)?.id ?? BIBLE_SECTIONS[0]!.id);
    setSearchScope(initialSectionId === 'all' ? 'all' : 'category');
    setQuery(''); setStatusFilter('all'); setSelected(null); setSelectionError(null);
    let cancelled = false;
    const intent = ++selectionIntent.current;
    fetchAsset(initialType, initialAssetId).then(asset => {
      if (!cancelled && intent === selectionIntent.current && asset.project_id === projectId) setSelected(asset);
    }).catch(() => {
      if (!cancelled && intent === selectionIntent.current) setSelectionError('这条设定已不可用，可从列表重新选择，或到回收站查看。');
    });
    return () => { cancelled = true; };
  }, [projectId, initialAssetId, initialAssetType, initialSectionId]);

  const selectedId = selected?.asset_id;
  const selectedType = selected?.asset_type;
  useEffect(() => {
    if (!selectedId || !selectedType || refreshSignal === 0) return;
    let cancelled = false;
    fetchAsset(selectedType, selectedId).then(asset => {
      if (!cancelled && asset.project_id === projectId) setSelected(asset);
    }).catch(() => { if (!cancelled) setSelected(null); });
    return () => { cancelled = true; };
  }, [projectId, refreshSignal, selectedId, selectedType]);

  const counts = useMemo(() => new Map((summary ?? []).map(item => [item.asset_type, item])), [summary]);
  const totalCanon = (summary ?? []).reduce((sum, item) => sum + item.canon_count + item.plan_count, 0);
  const totalPending = (summary ?? []).reduce((sum, item) => sum + item.candidate_count, 0);
  const refreshed = refreshToken + refreshSignal;

  function refreshAfterExtraction() { setRefreshToken(token => token + 1); }
  function finishForm(saved: AssetView) {
    selectionIntent.current += 1;
    setSidePane('detail');
    setEditing(null);
    setSelected(saved);
    setQuery('');
    refreshAfterExtraction();
  }
  function chooseAsset(asset: AssetView) { selectionIntent.current += 1; setSelected(asset); setSelectionError(null); }

  if (!projectId) return <StateBlock type="empty" title="还没有选择项目"
    description="设定属于某一部小说，所以要先选项目。" nextStep="在顶栏选一个项目，这里会显示它的设定。" />;

  const emptyLibrary = summary !== null && totalCanon + totalPending === 0 && !selected;
  return <MkScope><div className={`ov-split three bible-workspace${editingMain ? ' is-editing' : ''}${emptyLibrary ? ' is-empty-library' : ''}${section.assetType === null && searchScope === 'category' ? ' is-outline' : ''}`}>
    <nav className="ov-nav" aria-label="设定分类">
      <p className="bible-nav-total">
        {summaryError !== null ? <span className="error-note">计数读取失败</span>
          : summary === null ? '正在统计……'
          : <>共 {totalCanon} 条设定{totalPending > 0 && <span className="cn cn-pending">待确认 {totalPending}</span>}</>}
      </p>
      {BIBLE_SECTIONS.map(item => {
        const stat = item.assetType === null ? undefined : counts.get(item.assetType);
        const active = item.id === sectionId;
        return <button key={item.id} type="button" className={`ov-nav-item${active ? ' on' : ''}`}
          aria-current={active ? 'true' : undefined} disabled={editingMain}
          onClick={() => {
            selectionIntent.current += 1;
            setSectionId(item.id); setSelected(null); setQuery(''); setSearchScope('category');
            setSelectionError(null);
          }}>
          {item.label}
          {stat !== undefined && <><span className="count">{stat.canon_count + stat.plan_count}</span>
            {stat.candidate_count > 0 && <span className="count amber" title={`${stat.candidate_count} 条待确认提案`}>{stat.candidate_count}</span>}</>}
        </button>;
      })}
      {onOpenCanon !== undefined && <button type="button" className="btn small bible-pending-entry" disabled={editingMain}
        onClick={() => onOpenCanon({})}><Icon name="shield" small />待确认设定{totalPending > 0 ? `（${totalPending}）` : ''}</button>}
      {editingMain && <p className="hint">完成或取消当前录入后，可切换分类。</p>}
    </nav>

    <section className="bible-main" aria-label={MODE_LABEL[sidePane]}>
      {editingMain ? <div className="bible-main-editor">
        {sidePane === 'import' && section.assetType !== null && <SettingImportPanel
          projectId={projectId} targetAssetType={section.assetType} label={section.label}
          onExtracted={refreshAfterExtraction} onClose={() => setSidePane('detail')}
          onOpenProposals={onOpenCanon === undefined ? undefined : sessionId => onOpenCanon({ importSessionId: sessionId })} />}
        {sidePane === 'extract' && section.assetType !== null && <ExtractPanel
          projectId={projectId} targetAssetType={section.assetType} label={section.label}
          onExtracted={refreshAfterExtraction} onClose={() => setSidePane('detail')} />}
        {sidePane === 'form' && formType !== null && <AssetForm
          key={editing?.asset_id ?? `new:${formType}`} projectId={projectId} assetType={formType} label={formLabel}
          editing={editing} onSaved={finishForm} onCancel={() => { setSidePane('detail'); setEditing(null); }} />}
      </div> : <>
        <div className="bb-bar bible-toolbar">
          <div className="bible-search-controls">
            <select aria-label="搜索范围" value={searchScope} onChange={event => setSearchScope(event.target.value as 'category' | 'all')}>
              <option value="category">当前分类</option><option value="all">全部设定</option>
            </select>
            {(section.assetType !== null || searchScope === 'all') && <select aria-label="设定状态" value={statusFilter}
              onChange={event => { setStatusFilter(event.target.value as typeof statusFilter); setSelected(null); }}>
              <option value="all">全部状态</option><option value="canon">正式设定</option>
              <option value="plan">剧情计划</option><option value="candidate">待确认</option>
            </select>}
            <div className="bb-search">
              <Icon name="search" small />
              <input value={query} maxLength={200} onChange={event => setQuery(event.target.value)}
                placeholder={searchScope === 'all' ? '搜索名称、摘要、标签……' : `在「${section.label}」里搜索……`}
                aria-label={searchScope === 'all' ? '搜索全部设定' : '在当前分类里搜索'} />
              {query !== '' && <button type="button" className="btn small" aria-label="清空设定搜索" onClick={() => setQuery('')}>清空</button>}
            </div>
          </div>
          {section.assetType !== null && isFormSupported(section.assetType) && <div className="acts">
            <button type="button" className="btn primary small" onClick={() => { setEditing(null); setSidePane('form'); }}><Icon name="plus" small />新建{section.label}</button>
            <button type="button" className="btn small" onClick={() => setSidePane('extract')}>从正文提取</button>
            <button type="button" className="btn small" onClick={() => setSidePane('import')}>导入设定文档</button>
          </div>}
        </div>
        <div className="bible-help"><BibleVsKnowledgeCard onOpenKnowledge={onOpenKnowledge} /></div>
        {selectionError && <p className="error-note" role="alert">{selectionError}</p>}
        <div className="bible-list-scroll">
          {searchScope === 'all' ? <BibleSearchResults projectId={projectId} query={query} reloadToken={refreshed}
            statusFilter={statusFilter}
            selectedId={selected?.asset_id ?? null} onSelect={chooseAsset} />
            : section.assetType === null ? <OutlineList projectId={projectId} query={query} reloadToken={refreshed}
                initialAssetId={initialSectionId === 'outline' ? initialAssetId : undefined}
                onChanged={() => { refreshAfterExtraction(); onOutlineChanged?.(); }}
                onOpenChapter={onOpenChapter} navigationDisabled={chapterNavigationDisabled} />
            : <AssetList projectId={projectId} assetType={section.assetType} label={section.label}
                statusFilter={statusFilter}
                emptyHint={section.emptyHint} selectedId={selected?.asset_id ?? null}
                onSelect={chooseAsset} query={query} reloadToken={refreshed} />}
        </div>
      </>}
    </section>

    {!editingMain && !(section.assetType === null && searchScope === 'category') && <aside className="ov-side" aria-label="设定详情">
      <AssetDetailPane asset={selected} sectionLabel={section.label} onOpenKnowledge={onOpenKnowledge}
        onAskAssistant={onAskAssistant}
        onEditRelation={asset => { setEditing(asset); setSidePane('form'); }}
        onOpenChapter={onOpenChapter}
        onOpenCanon={onOpenCanon === undefined || selected === null ? undefined : () => onOpenCanon({ assetId: selected.asset_id })}
        onEdit={selected !== null && isFormSupported(selected.asset_type) ? () => { setEditing(selected); setSidePane('form'); } : undefined} />
    </aside>}
  </div></MkScope>;
}

/** 长说明只在需要时展开，主列表保留一句边界说明。 */
function BibleVsKnowledgeCard({ onOpenKnowledge }: { onOpenKnowledge?: (() => void) | undefined }) {
  const [open, setOpen] = useState(false);
  return <div className="xp">
    <button type="button" className="xp-h" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <Icon name="globe" small />设定与参考资料<span className="sp" />
      <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
    </button>
    <p className="bible-help-summary">正式设定经确认后参与写作；知识库提供参考资料。</p>
    {open && <div className="xp-b">
      <div className="xp-pair">
        <div className="xp-col canon"><h5>设定（这一页）</h5><p>小说正式的结构化事实：人物、地点、势力、世界规则、伏笔、叙事线。它就是 Canon。</p>
          <div className="eg">待确认提案与正式、计划设定分别标记。</div></div>
        <div className="xp-col kb"><h5>知识库</h5><p>可被检索、供 Agent 引用的资料：参考文档、旧章节、章节摘要、外部资料。</p>
          <div className="eg">被检索到不会自动成为正式设定。</div></div>
      </div>
      {onOpenKnowledge !== undefined && <button type="button" className="btn small" onClick={onOpenKnowledge}>查看知识库 <Icon name="arrow" small /></button>}
    </div>}
  </div>;
}
