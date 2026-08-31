/**
 * 从正文提取设定。
 *
 * 走规格 5.2 那条结构化链路（后端复用 `SettingStructurerAgent`，`setting_structuring`
 * 槽位），只把源文本从「用户敲的自然语言」换成一章**已确认**的正文。和它并列的
 * 录入入口：5.1 手动表单（`AssetForm`）、5.2 对话（AI Studio）、5.3 导入。
 *
 * ## 为什么要先选章节，不是「一键抽全书」
 *
 * 抽一章是一次模型调用，抽三百章是三百次。更要紧的是结果的可核对性：一章抽出
 * 五条，用户能对着正文逐条判断对不对；全书抽出八百条，没人会逐条看，最后只会
 * 全选确认——那等于让 Agent 直接写 Canon，正是最高原则 12 要挡的事。
 *
 * ## 为什么只列有已确认正文的章节
 *
 * 后端只读 `chapters.content`，不读 `draft_content`（最高原则 13：草稿不是
 * 事实）。列出还没确认的章节再让用户点了收 409，是把可以事先说清的事拖到
 * 失败之后才说。所以那些章节仍然列出来但不可点，并写明原因——
 * 直接隐藏会让用户以为「我明明写了那一章，怎么不在列表里」。
 *
 * ## 结果分三段显示
 *
 * 存下的、没存下的、抽取时的疑问。三段都不能省：
 * 只显示成功的那几条，用户不知道正文里还有东西没进来；丢掉疑问，
 * 就等于替用户填了默认值（规格 4.5）。
 */

import { useEffect, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { extractAssetsFromChapter } from '@/services/inspectorClient';
import { loadVolumeTree } from '@/services/novelClient';
import type { ExtractionResult } from '@/types/inspector';
import type { VolumeWithChapters } from '@/types/novel';

interface Props {
  projectId: string;
  /**
   * 限定只抽这一类。传了就只抽当前分类，其余类型会出现在「没存下」里
   * 而不是被静默丢掉。
   */
  targetAssetType?: string | undefined;
  /** 当前分类的中文名，用在按钮与提示里。 */
  label: string;
  /** 提取完成且至少存下一条。调用方据此刷新列表与计数。 */
  onExtracted: (result: ExtractionResult) => void;
  onClose: () => void;
}

export function ExtractPanel({
  projectId, targetAssetType, label, onExtracted, onClose,
}: Props) {
  const [tree, setTree] = useState<VolumeWithChapters[] | null>(null);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [chapterId, setChapterId] = useState('');
  /** 只抽当前分类，还是抽全部类型。默认只抽当前分类——用户是从这一类进来的。 */
  const [onlyThisType, setOnlyThisType] = useState(true);
  const [running, setRunning] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [result, setResult] = useState<ExtractionResult | null>(null);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    loadVolumeTree(projectId)
      .then(loaded => {
        if (cancelled) return;
        setTree(loaded);
        setTreeError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setTreeError(caught instanceof Error ? caught.message : '读取卷章树失败。');
      });
    return () => { cancelled = true; };
  }, [projectId]);

  async function run() {
    if (chapterId === '' || running) return;
    setRunning(true);
    setFailure(null);
    setResult(null);
    try {
      const extracted = await extractAssetsFromChapter(projectId, chapterId, {
        ...(onlyThisType && targetAssetType !== undefined
          ? { targetAssetType }
          : {}),
      });
      setResult(extracted);
      // 一条都没存下时不用刷新列表，但仍要把结果显示出来——
      // 「什么都没抽到」也是需要告诉用户的信息。
      if (extracted.created.length > 0) onExtracted(extracted);
    } catch (caught: unknown) {
      setFailure(caught instanceof Error ? caught.message : '提取失败，原因未知。');
    } finally {
      setRunning(false);
    }
  }

  if (treeError !== null) {
    return <StateBlock
      size="mini"
      type="error"
      title="读不到章节列表"
      description={`${treeError} 章节数据没有丢——它在本地数据库里，这次只是没读出来。`}
      nextStep="关掉重开通常就能恢复。若一直失败，看一眼后端是否还在运行。"
      action={<button type="button" className="btn small" onClick={onClose}>关闭</button>}
    />;
  }

  if (tree === null) {
    return <StateBlock type="loading" title="正在读取章节……" skeleton="rows" />;
  }

  /* 全部章节按卷、按章号铺平。`loadVolumeTree` 已经排好序。 */
  const chapters = tree.flatMap(node => node.chapters.map(chapter => ({
    chapter,
    volumeTitle: node.volume.title,
  })));
  /* 有已确认正文的才能抽。`word_count` 由 `content` 算出，不含草稿。 */
  const ready = chapters.filter(entry => entry.chapter.word_count > 0);

  if (chapters.length === 0) {
    return <StateBlock
      size="mini"
      type="empty"
      title="还没有章节"
      description="提取是从已经写好的正文里回头抽设定，所以得先有正文。"
      nextStep="先写一章并确认它，再回来提取。"
      action={<button type="button" className="btn small" onClick={onClose}>关闭</button>}
    />;
  }

  return <div>
    <div className="sec-h">从正文提取{label}</div>

    <p className="hint">
      读这一章<b>已确认</b>的正文，抽出的每一条都存成待确认提案，等你逐条拍板。
      不会有任何一条直接进正式设定，也不会影响后续生成。
    </p>

    {ready.length === 0 && <p className="warning">
      这个项目还没有已确认正文的章节。提取只读已确认正文，不读草稿——
      草稿还可能被推翻，拿它反推设定会让设定库跟着一段已经改掉的文字走。
      先确认一章，再回来提取。
    </p>}

    <div className="field" style={{ marginTop: 10 }}>
      <label htmlFor="extract-chapter">从哪一章提取</label>
      <select
        id="extract-chapter"
        value={chapterId}
        onChange={event => { setChapterId(event.target.value); setResult(null); }}
        aria-describedby="extract-chapter-help"
        disabled={running || ready.length === 0}
      >
        <option value="">（选一章）</option>
        {chapters.map(entry => {
          const usable = entry.chapter.word_count > 0;
          return <option
            key={entry.chapter.chapter_id}
            value={entry.chapter.chapter_id}
            disabled={!usable}
          >
            第 {entry.chapter.chapter_number} 章 {entry.chapter.title}
            {usable
              ? ` · ${entry.chapter.word_count} 字`
              : entry.chapter.has_draft ? ' · 只有草稿，还不能提取' : ' · 还没有正文'}
          </option>;
        })}
      </select>
      <span className="helper" id="extract-chapter-help">
        只有已确认正文的章节能选。只写了草稿的那些列在里面但点不动，并注明原因。
      </span>
    </div>

    {targetAssetType !== undefined && <div className="field" style={{ marginTop: 8 }}>
      <label className="inline-field">
        <input
          type="checkbox"
          checked={onlyThisType}
          onChange={event => setOnlyThisType(event.target.checked)}
          disabled={running}
          aria-describedby="extract-scope-help"
        />
        <span>只抽{label}</span>
      </label>
      <span className="helper" id="extract-scope-help">
        取消勾选会把正文里的人物、地点、势力、世界规则等一并抽出来。
        限定类型时，抽到的其他类型会列在「没存下」里，不会被悄悄丢掉。
      </span>
    </div>}

    {failure !== null && <p className="error-note" role="alert">{failure}</p>}

    <div className="acts" style={{ marginTop: 14 }}>
      <button
        type="button"
        className="btn primary small"
        onClick={() => void run()}
        disabled={running || chapterId === ''}
      >
        {running ? '正在提取……' : '开始提取'}
      </button>
      <button type="button" className="btn small" onClick={onClose} disabled={running}>
        {result === null ? '取消' : '完成'}
      </button>
    </div>

    {result !== null && <ExtractionReport result={result} />}
  </div>;
}

/**
 * 提取结果。三段：存下的、没存下的、疑问。
 *
 * 「没存下」那一段带上已抽到的字段：丢掉它们，用户就得自己重读一遍正文；
 * 带回来，他可以照着手动表单补完缺的那一格——这正是「部分成功」相对
 * 「整体失败」的实际价值。
 */
function ExtractionReport({ result }: { result: ExtractionResult }) {
  const nothing = result.created.length === 0 && result.skipped.length === 0;

  return <div style={{ marginTop: 16 }} aria-live="polite">
    <div className="sec-h">提取结果</div>

    <p className={nothing ? 'notice' : result.created.length > 0 ? 'success-note' : 'warning'}>
      {result.message}
    </p>

    {result.created.length > 0 && <>
      <p className="hint" style={{ marginTop: 10 }}>
        存下 {result.created.length} 条，都在「待确认」里。它们现在不参与生成，
        确认之后才会。
      </p>
      <ul className="asset-items">
        {result.created.map(asset => <li key={asset.asset_id}>
          {/* `.asset-item` 是那一行的三列布局，`.asset-name` 靠它才撑得开。 */}
          <div className="asset-item">
            <span className="asset-name">{asset.name}</span>
            <span className="asset-status asset-status-candidate">待确认</span>
          </div>
          {asset.summary !== null && asset.summary !== ''
            && <p className="hint">{asset.summary}</p>}
        </li>)}
      </ul>
    </>}

    {result.skipped.length > 0 && <>
      <p className="hint" style={{ marginTop: 12 }}>
        另有 {result.skipped.length} 条没能存下。下面列了原因与已经抽到的字段，
        可以照着手动新建补完。
      </p>
      <ul className="asset-items">
        {result.skipped.map((skip, index) => <li key={`${skip.asset_type}-${skip.name}-${index}`}>
          <div className="asset-item">
            <span className="asset-name">{skip.name}</span>
          </div>
          <p className="hint">{skip.reason}</p>
          {Object.keys(skip.payload).length > 0 && <p className="hint">
            已抽到：{Object.entries(skip.payload)
              .map(([key, value]) => `${key} = ${String(value)}`)
              .join('；')}
          </p>}
        </li>)}
      </ul>
    </>}

    {result.open_questions.length > 0 && <>
      {/* 疑问要摆出来问，不替用户填默认值（规格 4.5）。 */}
      <p className="hint" style={{ marginTop: 12 }}>正文里没说清的地方：</p>
      <ul className="asset-items">
        {result.open_questions.map(question => <li key={question}>
          <p className="hint">{question}</p>
        </li>)}
      </ul>
    </>}
  </div>;
}
