/**
 * 导入旧稿：选文件 → 预览分章 → 确认写入（规格 5.3、29.1 第 2 步 c）。
 *
 * ## 为什么一定要先预览
 *
 * 分章靠识别标题行，旧稿的格式五花八门：标题写两遍、章号跳号、作者的话
 * 夹在章节中间、某一章标题没认出来于是两章并成一章。直接写进去，用户要在
 * 卷章树里一章一章发现问题再一章一章删。预览把这些摆在确认之前，每一段
 * 能看开头几行、能勾掉不要的。
 *
 * ## 导入的章是什么状态，由后端说
 *
 * 一律是草稿，不是 Canon（最高原则 13）。完成页的说明与下一步取自后端
 * `message` / `next_steps`，不在这里另写一份——两份说法迟早会分叉。
 *
 * ## 不调用任何模型
 *
 * 预览与写入都是确定性计算。想从旧稿抽设定，完成页只**指路**到
 * 「导入设定文档」，不替用户触发（那一步按块计费）。
 */

import { useMemo, useRef, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import {
  commitManuscriptImport,
  previewManuscriptImport,
} from '@/services/manuscriptImportClient';
import type {
  ManuscriptChapterPreview,
  ManuscriptImportPreview,
  ManuscriptImportResult,
} from '@/types/manuscriptImport';
import '@/styles/manuscript-import.css';

/** 与后端 `SUPPORTED_EXTENSIONS` 同一组。`.docx` 是压缩包，读出来是二进制。 */
const ACCEPT = '.txt,.text,.md,.markdown';

/** 「新建卷」在下拉框里的值。卷 id 是 32 位十六进制，不会撞上。 */
const NEW_VOLUME = '__new__';

interface Props {
  projectId: string;
  /** 写入成功。调用方据此刷新卷章树。 */
  onImported: (result: ManuscriptImportResult) => void;
  /** 打开设定（完成页「下一步」的入口）。 */
  onOpenBible: () => void;
  onClose: () => void;
}

export function ManuscriptImportPanel({ projectId, onImported, onOpenBible, onClose }: Props) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ManuscriptImportPreview | null>(null);
  const [included, setIncluded] = useState<Set<number>>(new Set());
  const [target, setTarget] = useState(NEW_VOLUME);
  const [newVolumeTitle, setNewVolumeTitle] = useState('');
  const [expanded, setExpanded] = useState<number | null>(null);
  const [busy, setBusy] = useState<'' | 'preview' | 'commit'>('');
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ManuscriptImportResult | null>(null);

  async function choose(next: File | null) {
    setError(null);
    setPreview(null);
    setResult(null);
    setFile(next);
    if (next === null) return;
    setBusy('preview');
    try {
      const data = await previewManuscriptImport(projectId, next);
      setPreview(data);
      setIncluded(new Set(data.chapters.filter(c => c.default_included).map(c => c.index)));
      /*
        默认目标：原文有卷标题就按卷标题新建；没有卷标题且最后一卷可追加，
        就追加到最后一卷——这是「接着已有的往下搬」最常见的情形。
      */
      const lastAllowed = [...data.append_targets].reverse().find(item => item.allowed);
      setTarget(data.volumes.length === 0 && lastAllowed !== undefined
        ? lastAllowed.volume_id : NEW_VOLUME);
      setNewVolumeTitle(next.name.replace(/\.[^.]+$/, ''));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '预览失败。');
    } finally {
      setBusy('');
    }
  }

  async function confirm() {
    if (file === null || preview === null) return;
    setError(null);
    setBusy('commit');
    try {
      const excluded = preview.chapters.filter(c => !included.has(c.index)).map(c => c.index);
      const done = await commitManuscriptImport(projectId, file, {
        fingerprint: preview.fingerprint,
        volumeId: target === NEW_VOLUME ? null : target,
        newVolumeTitle: newVolumeTitle.trim(),
        excluded,
      });
      setResult(done);
      onImported(done);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '导入失败，没有写入任何章节。');
    } finally {
      setBusy('');
    }
  }

  function toggle(index: number) {
    setIncluded(current => {
      const next = new Set(current);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  const warningCount = useMemo(() => (preview === null ? 0 : preview.chapters.reduce(
    (sum, item) => sum + item.issues.filter(issue => issue.severity === 'warning').length, 0,
  ) + preview.issues.filter(issue => issue.severity === 'warning').length), [preview]);

  if (result !== null) {
    return <div className="mk mk-footed">
      <div className="ms-import" role="status">
        <div className="sec">
          <div className="sec-h">导入完成</div>
          <p className="sec-desc">{result.message}</p>
          <div className="sec-h">下一步</div>
          <ol className="ms-import-steps">
            {result.next_steps.map(step => <li key={step}>{step}</li>)}
          </ol>
        </div>
      </div>
      <div className="ov-f">
        <span className="grow" />
        <button className="btn" onClick={onOpenBible} type="button">打开设定</button>
        <button className="btn primary" onClick={onClose} type="button">回到卷章树</button>
      </div>
    </div>;
  }

  const selectedCount = included.size;
  const targetInfo = preview?.append_targets.find(item => item.volume_id === target) ?? null;

  return <div className="mk mk-footed">
    <div className="ms-import">
      <div className="sec">
        <div className="sec-h">选择旧稿文件</div>
        <p className="sec-desc">
          支持 .txt 与 .md，UTF-8 或 GBK 编码都能读。按「第十二章 标题」「第12章」「Chapter 3」
          「序章 / 楔子 / 番外」、卷标题「第一卷 标题」或 Markdown 的 # 标题自动分章。
          先出预览，确认之后才写入；导入的章是<b>草稿</b>，不会直接成为 Canon，也不会调用任何模型。
        </p>
        <div className="set-ctl">
          <input
            accept={ACCEPT}
            aria-label="选择旧稿文件"
            disabled={busy !== ''}
            hidden
            onChange={event => void choose(event.target.files?.[0] ?? null)}
            ref={inputRef}
            type="file"
          />
          <button
            className="btn primary small"
            disabled={busy !== ''}
            onClick={() => inputRef.current?.click()}
            type="button"
          >{file === null ? '选择文件' : '换一个文件'}</button>
          {file !== null && <span className="hint">{file.name}</span>}
        </div>
      </div>

      {busy === 'preview' && <StateBlock size="mini" type="loading" title="正在分章……" />}

      {error !== null && <div className="ms-import-gap">
        <StateBlock
          action={<>
            {/* 重新预览同一个文件：改过原文件后最常见的下一步，且会拿到新指纹。 */}
            {file !== null && <button
              className="btn small primary"
              disabled={busy !== ''}
              onClick={() => void choose(file)}
              type="button"
            >重新预览</button>}
            <button
              className="btn small"
              disabled={busy !== ''}
              onClick={() => inputRef.current?.click()}
              type="button"
            >换一个文件</button>
          </>}
          description={error}
          nextStep="改好原文件后重新选择即可。导入失败时一章都没有写入。"
          size="mini"
          title={preview === null ? '预览失败' : '导入失败'}
          type="error"
        />
      </div>}

      {preview !== null && <>
        <div className="sec">
          <div className="sec-h">预览</div>
          <p className="sec-desc">{preview.message}</p>
          <p className="hint">
            编码：{preview.encoding} · 共 {preview.total_words} 字
            {warningCount > 0 ? ` · ${warningCount} 处疑似问题` : ''}
          </p>
          {preview.notes.map(note => <p className="warning" key={note}>{note}</p>)}
          {preview.issues.map(issue => <p
            className={issue.severity === 'warning' ? 'warning' : 'hint'}
            key={issue.code}
          >{issue.message}</p>)}
        </div>

        <div className="sec">
          <div className="sec-h">写到哪里</div>
          <div className="set-row">
            <div>
              <div className="lbl">目标卷</div>
              <div className="desc">
                只追加到卷末，不覆盖已有章节。章节号从第 {preview.start_chapter_number} 章起顺排。
              </div>
            </div>
            <div className="set-ctl">
              <select
                aria-label="目标卷"
                className="set-sel"
                onChange={event => setTarget(event.target.value)}
                value={target}
              >
                <option value={NEW_VOLUME}>
                  {preview.volumes.length > 0
                    ? `按原文 ${preview.volumes.length} 个卷标题新建卷`
                    : '新建一卷'}
                </option>
                {preview.append_targets.map(item => <option
                  disabled={!item.allowed}
                  key={item.volume_id}
                  value={item.volume_id}
                >
                  追加到第 {item.volume_number} 卷 {item.title}（已有 {item.chapter_count} 章）
                  {item.allowed ? '' : '：不可追加'}
                </option>)}
              </select>
            </div>
          </div>
          {target === NEW_VOLUME && <div className="set-row">
            <div>
              <div className="lbl">{preview.volumes.length > 0 ? '卷标题之前的章归入' : '新卷标题'}</div>
              <div className="desc">
                {preview.volumes.length > 0
                  ? '原文第一个卷标题之前若还有章节，放进以此为名的卷'
                  : '所有导入的章都放进这一卷'}
              </div>
            </div>
            <div className="set-ctl">
              <input
                aria-label="新卷标题"
                className="set-sel"
                onChange={event => setNewVolumeTitle(event.target.value)}
                value={newVolumeTitle}
              />
            </div>
          </div>}
          {target !== NEW_VOLUME && preview.volumes.length > 0 && <p className="hint">
            追加到已有卷时，原文里的卷标题会被忽略，所有章都进这一卷。
          </p>}
          {targetInfo !== null && !targetInfo.allowed && <p className="warning">{targetInfo.reason}</p>}
        </div>

        <div className="sec">
          <div className="sec-h">章节（勾选要导入的，已选 {selectedCount} / {preview.chapters.length}）</div>
          <ul className="ms-import-list">
            {preview.chapters.map((item, position) => <PreviewRow
              expanded={expanded === item.index}
              included={included.has(item.index)}
              item={item}
              key={item.index}
              number={preview.start_chapter_number
                + preview.chapters.slice(0, position).filter(c => included.has(c.index)).length}
              onToggle={() => toggle(item.index)}
              onExpand={() => setExpanded(current => (current === item.index ? null : item.index))}
              volumeTitle={item.volume_index === null ? null
                : preview.volumes[item.volume_index]?.title ?? null}
            />)}
          </ul>
        </div>
      </>}
    </div>

    <div className="ov-f">
      <span className="grow">
        {preview === null ? '选好文件后先出预览，这一步不写入任何东西。' : '确认前随时可以取消，取消不会留下任何数据。'}
      </span>
      <button className="btn" disabled={busy === 'commit'} onClick={onClose} type="button">取消</button>
      {preview !== null && <button
        className="btn primary"
        disabled={busy !== '' || selectedCount === 0 || (targetInfo !== null && !targetInfo.allowed)}
        onClick={() => void confirm()}
        type="button"
      >{busy === 'commit' ? '导入中…' : `确认导入 ${selectedCount} 章`}</button>}
    </div>
  </div>;
}

interface RowProps {
  item: ManuscriptChapterPreview;
  included: boolean;
  /** 勾选时将编成的章号。 */
  number: number;
  volumeTitle: string | null;
  expanded: boolean;
  onToggle: () => void;
  onExpand: () => void;
}

function PreviewRow({ item, included, number, volumeTitle, expanded, onToggle, onExpand }: RowProps) {
  const warnings = item.issues.filter(issue => issue.severity === 'warning');
  return <li className={`ms-import-row${included ? '' : ' is-off'}`}>
    <label className="ms-import-main">
      <input
        aria-label={`导入「${item.title}」`}
        checked={included}
        onChange={onToggle}
        type="checkbox"
      />
      <span className="ms-import-name">
        {included ? `第 ${number} 章 ` : ''}{item.title}
      </span>
      <span className="ms-import-meta">
        {item.kind_label} · {item.word_count} 字 · 原文第 {item.line} 行
        {volumeTitle !== null ? ` · ${volumeTitle}` : ''}
        {warnings.length > 0 ? ` · ${warnings.length} 处疑似问题` : ''}
      </span>
    </label>
    {item.issues.map(issue => <p
      className={issue.severity === 'warning' ? 'warning' : 'hint'}
      key={issue.code}
    >{issue.message}</p>)}
    <button
      aria-expanded={expanded}
      className="btn small"
      onClick={onExpand}
      type="button"
    >{expanded ? '收起开头' : '看开头几行'}</button>
    {expanded && <pre className="ms-import-excerpt">{item.excerpt || '（没有正文）'}</pre>}
  </li>;
}
