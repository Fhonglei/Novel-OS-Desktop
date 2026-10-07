/** 作品归档与整个工作台的还原点，分别说明对象、范围和完成后的去向。 */
import { useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { RecycleBin } from '@/features/browser/RecycleBin';
import { usePanelData } from '@/hooks/usePanelData';
import {
  createRestorePoint,
  createWorkspaceRestorePoint,
  downloadExport,
  exportProject,
  importArchive,
  importUploadedArchive,
  inspectArchive,
  listRestorePoints,
  restoreBackup,
  uploadArchive,
  verifyRestorePoint,
} from '@/services/inspectorClient';
import type { ArchiveManifest, ProjectExportResult, ProjectImportResult, RestorePoint } from '@/types/inspector';

import '@/styles/archive.css';

interface ArchivePanelProps {
  projectId: string;
  onProjectsChanged: () => void;
  onBeforeRestore?: () => Promise<boolean>;
  onRestored?: (() => Promise<void>) | undefined;
  onRestoreFinished?: () => void;
  onOpenProject?: (projectId: string) => void;
  onOpenChapter?: (chapterId: string) => void;
}

type PreparedArchive = {
  manifest: ArchiveManifest;
  source: { type: 'file'; uploadId: string } | { type: 'path'; path: string };
};

const MAX_ARCHIVE_BYTES = 512 * 1024 * 1024;

function messageOf(caught: unknown, fallback: string): string {
  return caught instanceof Error ? caught.message : fallback;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).format(date);
}

function ArchiveCounts({ counts }: { counts: Record<string, number> }) {
  return <>
    章节 {counts.chapters ?? 0} 条 · 设定 {counts.bible_assets ?? 0} 条
    {' · '}参考资料 {counts.knowledge_documents ?? 0} 份
  </>;
}

export function ArchivePanel({
  projectId, onProjectsChanged, onOpenProject, onOpenChapter, onBeforeRestore, onRestored, onRestoreFinished,
}: ArchivePanelProps) {
  const [busy, setBusy] = useState('');
  const busyRef = useRef(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const sourceVersion = useRef(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [exported, setExported] = useState<ProjectExportResult | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [showPathImport, setShowPathImport] = useState(false);
  const [importPath, setImportPath] = useState('');
  const [importTitle, setImportTitle] = useState('');
  const [prepared, setPrepared] = useState<PreparedArchive | null>(null);
  const [imported, setImported] = useState<ProjectImportResult | null>(null);
  const [label, setLabel] = useState('手动还原点');
  const [confirmingRestore, setConfirmingRestore] = useState<string | null>(null);
  const [safetyBackup, setSafetyBackup] = useState<RestorePoint | null>(null);
  const [verified, setVerified] = useState<Record<string, boolean>>({});
  const backups = usePanelData(() => listRestorePoints(), [], '读取还原点列表失败。');

  function report(message: string, isError = false) {
    setNotice(message);
    setFailed(isError);
  }

  async function run(key: string, action: () => Promise<void>) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(key);
    setNotice(null);
    setFailed(false);
    try {
      await action();
    } catch (caught) {
      report(messageOf(caught, '操作失败，请重试。'), true);
    } finally {
      busyRef.current = false;
      setBusy('');
    }
  }

  function invalidatePreview() {
    sourceVersion.current += 1;
    setPrepared(null);
    setImported(null);
    setNotice(null);
  }

  function chooseImportPath(path: string) {
    invalidatePreview();
    setImportPath(path);
    setSelectedFile(null);
    setShowPathImport(true);
    if (fileInput.current) fileInput.current.value = '';
  }

  function createBackup(backupLabel: string) {
    return projectId
      ? createRestorePoint(projectId, backupLabel)
      : createWorkspaceRestorePoint(backupLabel);
  }

  const hasValidFile = selectedFile !== null && selectedFile.size > 0 && selectedFile.size <= MAX_ARCHIVE_BYTES;
  const canInspect = selectedFile !== null ? hasValidFile : importPath.trim() !== '';

  return <section className="mk archive-panel">
    {notice !== null && <p className={failed ? 'op-error' : 'hint'} role={failed ? 'alert' : 'status'}>
      {notice}
    </p>}

    <section className="sec" aria-labelledby="archive-export-heading">
      <h2 className="sec-h" id="archive-export-heading">当前作品 · 导出</h2>
      <div className="set-row">
        <div>
          <div className="lbl">保存一份可导入的作品归档</div>
          <div className="desc">
            包含章节正文与历史、设定和参考资料的已提取文本。<b>不含 API Key 与全局模型设置。</b>
            参考资料的原始文件、切片和检索索引不随归档迁移。
          </div>
        </div>
        <div className="set-ctl">
          <button type="button" className="btn primary" disabled={!projectId || busy !== ''}
            title={projectId ? undefined : '请先在顶栏选择项目'}
            onClick={() => void run('export', async () => {
              setExported(await exportProject(projectId));
              report('作品归档已生成，可以下载保存。');
            })}
          >{busy === 'export' ? '导出中…' : '导出'}</button>
        </div>
      </div>
      {exported !== null && <div className="ctx-grp archive-result">
        <h3>已导出</h3>
        <div className="kv"><span>内容</span><strong><ArchiveCounts counts={exported.table_counts} /></strong></div>
        <div className="kv"><span>大小</span><strong>{formatBytes(exported.bytes)}</strong></div>
        <details className="archive-details">
          <summary>本机保存位置</summary>
          <p className="archive-path">{exported.path}</p>
        </details>
        <div className="archive-actions">
          <button type="button" className="btn primary" disabled={busy !== ''}
            onClick={() => void run('download', async () => {
              const name = await downloadExport(exported.archive_id);
              report(`已开始下载 ${name}。浏览器会把它存到你的下载目录。`);
            })}
          >{busy === 'download' ? '下载中…' : '下载'}</button>
          <button type="button" className="btn" disabled={busy !== ''}
            onClick={() => { chooseImportPath(exported.path); report('已把导出路径填入下方导入框。'); }}
          >填入导入框</button>
        </div>
      </div>}
    </section>

    <section className="sec" aria-labelledby="archive-import-heading">
      <h2 className="sec-h" id="archive-import-heading">导入为新作品</h2>
      <p className="sec-desc">选择 Novel OS 导出的 ZIP 文件，校验并预览后创建新作品。现有作品保持不变。</p>
      <div className="archive-import-fields">
        <label className="field">
          <span>选择归档文件</span>
          <input ref={fileInput} type="file" accept=".zip,application/zip" disabled={busy !== ''}
            onChange={event => {
              const file = event.target.files?.[0] ?? null;
              invalidatePreview();
              setSelectedFile(file);
              setImportPath('');
              if (file !== null && (file.size === 0 || file.size > MAX_ARCHIVE_BYTES)) {
                report(file.size === 0 ? '所选文件为空，请选择有效归档。' : '归档文件不能超过 512 MB。', true);
              }
            }}
          />
        </label>
        <p className="hint">
          {selectedFile ? `${selectedFile.name} · ${formatBytes(selectedFile.size)}` : '支持 ZIP，最大 512 MB。文件只上传到当前连接的工作台服务。'}
        </p>
        <button type="button" className="btn small" aria-expanded={showPathImport}
          aria-controls="archive-path-fields" disabled={busy !== ''}
          onClick={() => setShowPathImport(value => !value)}
        >使用本机导出路径</button>
        {showPathImport && <label className="field archive-local-path" id="archive-path-fields">
          <span>归档文件路径</span>
          <input value={importPath} placeholder="导出目录内的归档文件路径" disabled={busy !== ''}
            onChange={event => chooseImportPath(event.target.value)} />
          <span className="hint">适用于已经保存在当前工作台导出目录中的归档。</span>
        </label>}
        <label className="field">
          <span>新作品标题（可留空）</span>
          <input value={importTitle} placeholder="留空则用包里的原标题" maxLength={200} disabled={busy !== ''}
            onChange={event => setImportTitle(event.target.value)} />
        </label>
      </div>
      <div className="archive-actions">
        <button type="button" className="btn" disabled={!canInspect || busy !== ''}
          onClick={() => void run('inspect', async () => {
            setPrepared(null);
            const version = sourceVersion.current;
            if (selectedFile !== null) {
              const result = await uploadArchive(selectedFile);
              if (version !== sourceVersion.current) return;
              setPrepared({ manifest: result.manifest, source: { type: 'file', uploadId: result.upload_id } });
              report(result.message);
            } else {
              const path = importPath.trim();
              const result = await inspectArchive(path);
              if (version !== sourceVersion.current) return;
              setPrepared({ manifest: result.manifest, source: { type: 'path', path } });
              report(result.message);
            }
          })}
        >{busy === 'inspect' ? (selectedFile ? '上传并校验中…' : '校验中…') : '先校验'}</button>
        <button type="button" className="btn primary" disabled={prepared === null || busy !== ''}
          title={prepared === null ? '请先校验导入包' : undefined}
          onClick={() => void run('import', async () => {
            if (prepared === null) return;
            const title = importTitle.trim() || undefined;
            const result = prepared.source.type === 'file'
              ? await importUploadedArchive(prepared.source.uploadId, title, prepared.manifest.content_digest)
              : await importArchive(prepared.source.path, title, prepared.manifest.content_digest);
            setImported(result);
            setPrepared(null);
            setSelectedFile(null);
            setImportPath('');
            setImportTitle('');
            if (fileInput.current) fileInput.current.value = '';
            report(`已导入《${result.title}》。`);
            onProjectsChanged();
          })}
        >{busy === 'import' ? '导入中…' : '导入'}</button>
      </div>
      {prepared !== null && <div className="ctx-grp archive-result" aria-label="归档预览">
        <h3>归档预览</h3>
        <div className="kv"><span>作品</span><strong>《{prepared.manifest.project_title}》</strong></div>
        <div className="kv"><span>内容</span><strong><ArchiveCounts counts={prepared.manifest.table_counts} /></strong></div>
        <div className="kv"><span>导出时间</span><strong title={prepared.manifest.created_at}>{formatDate(prepared.manifest.created_at)}</strong></div>
        <div className="kv"><span>应用版本</span><strong>{prepared.manifest.app_version}</strong></div>
        <p className="hint">导入时会保留章节与设定的回收站状态。正在执行的生成任务不会迁移。</p>
        <p className="hint">API Key 与全局模型设置需在目标工作台配置；参考资料需要重新建立检索索引。</p>
      </div>}
      {imported !== null && onOpenProject && <div className="archive-actions archive-imported">
        <button type="button" className="btn primary" onClick={() => onOpenProject(imported.project_id)}>
          打开《{imported.title}》
        </button>
      </div>}
    </section>

    <section className="sec" aria-labelledby="archive-backups-heading">
      <h2 className="sec-h" id="archive-backups-heading">整个工作台 · 还原点</h2>
      <p className="sec-desc">
        还原点保存所有作品和数据库内的设置，包括模型与路由配置。恢复会让整个工作台回到所选时点。
        大改设定或批量修订前，可以先保留一个还原点。
      </p>
      <div className="archive-backup-form">
        <label className="field">
          <span>还原点标签</span>
          <input value={label} aria-label="还原点标签" placeholder="例如：调整大纲之前" maxLength={100}
            disabled={busy !== ''} onChange={event => setLabel(event.target.value)} />
        </label>
        <button type="button" className="btn" disabled={label.trim() === '' || busy !== ''}
          onClick={() => void run('backup', async () => {
            const created = await createBackup(label.trim());
            report(`已创建还原点「${created.label}」。`);
            await backups.reload();
          })}
        >{busy === 'backup' ? '创建中…' : '新建还原点'}</button>
      </div>
      {backups.loading && backups.data === null && <p className="hint">正在读取还原点……</p>}
      {backups.error !== null && <div className="error-note" role="alert">
        <p>{backups.error}</p>
        <p className="hint">暂时无法确认还原点列表，恢复操作已停用。请重新读取列表后再继续。</p>
        <button type="button" className="btn" disabled={busy !== ''} onClick={() => void backups.reload()}>重试</button>
      </div>}
      {safetyBackup !== null && <p className="hint" role="status">
        已保留「{safetyBackup.label}」，建立于 {formatDate(safetyBackup.created_at)}。
      </p>}
      {backups.data !== null && (backups.data.length === 0
        ? <StateBlock description="还没有保存过整个工作台的快照。" icon={<Icon name="restore" small />}
            nextStep="可在上方新建一个还原点。" size="mini" title="还没有还原点" type="empty" />
        : <div className="cx-tbl archive-backup-table" role="table" aria-label="工作台还原点">
          <div className="cx-r head" role="row">
            <span role="columnheader">还原点</span><span role="columnheader">建立时间</span>
            <span role="columnheader">大小</span><span role="columnheader">校验</span><span role="columnheader">操作</span>
          </div>
          {backups.data.map(point => {
            const valid = verified[point.backup_id] ?? point.integrity_check === 'ok';
            return <div key={point.backup_id} role="rowgroup">
              <div className="cx-r" role="row">
                <span className="nm backup-name" role="cell">{point.label}</span>
                <span className="backup-time" role="cell" title={point.created_at}>{formatDate(point.created_at)}</span>
                <span className="backup-size" role="cell">{formatBytes(point.bytes)}</span>
                <span className="backup-validation" role="cell"><span className={valid ? 'tag' : 'tag amber'}>{valid ? '已校验' : '需重新校验'}</span></span>
                <span className="archive-actions backup-actions" role="cell">
                  <button className="btn small" type="button" disabled={busy !== ''}
                    onClick={() => void run(`verify-${point.backup_id}`, async () => {
                      try {
                        const result = await verifyRestorePoint(point.backup_id);
                        setVerified(current => ({ ...current, [point.backup_id]: result.integrity_check === 'ok' }));
                        report(result.integrity_check === 'ok' ? '还原点校验通过。' : '还原点未通过校验。', result.integrity_check !== 'ok');
                      } catch (caught) {
                        setVerified(current => ({ ...current, [point.backup_id]: false }));
                        throw caught;
                      }
                    })}
                  >校验</button>
                  {confirmingRestore !== point.backup_id && <button className="btn small danger" type="button"
                    disabled={busy !== '' || backups.error !== null || !valid}
                    title={valid ? undefined : '请先重新校验此还原点'}
                    onClick={() => setConfirmingRestore(point.backup_id)}>恢复</button>}
                </span>
              </div>
              {confirmingRestore === point.backup_id && <div className="restore-confirm">
                <p>确认恢复到「{point.label}」（{formatDate(point.created_at)}）</p>
                <p className="op-error">
                  所有作品的正文、已确认设定（Canon）以及数据库内的模型与路由等配置都会回到该时点。
                  此后的改动会从当前工作台移除。
                </p>
                <p className="hint">恢复前会先创建「恢复前自动备份」。备份成功后才执行恢复，需要时可从该备份回退。</p>
                <div className="archive-actions">
                  <button className="btn danger" type="button" disabled={busy !== '' || backups.error !== null || !valid}
                    onClick={() => void run(`restore-${point.backup_id}`, async () => {
                      if (onBeforeRestore && !await onBeforeRestore()) throw new Error('当前草稿尚未保存，未执行还原。');
                      try {
                      setSafetyBackup(null);
                      const safety = await createBackup('恢复前自动备份');
                      setSafetyBackup(safety);
                      try {
                        const result = await restoreBackup(point.backup_id);
                        report(`${result.message ?? '还原点已恢复。'} 恢复前状态已保留，需要时可从还原点列表回退。`);
                        setConfirmingRestore(null);
                        if (onRestored) await onRestored();
                        else onProjectsChanged();
                      } finally {
                        await backups.reload();
                      }
                      } finally { onRestoreFinished?.(); }
                    })}
                  >{busy === `restore-${point.backup_id}` ? '备份并恢复中…' : '确认恢复'}</button>
                  <button className="btn" type="button" disabled={busy !== ''} onClick={() => setConfirmingRestore(null)}>取消</button>
                </div>
              </div>}
            </div>;
          })}
        </div>)}
    </section>

    <section className="sec" aria-labelledby="archive-recycle-heading">
      <h2 className="sec-h" id="archive-recycle-heading">当前作品 · 章节回收站</h2>
      <p className="sec-desc">这里保存已移入回收站的章节，正文与历史版本仍然保留。</p>
      <RecycleBin projectId={projectId} onRestored={onProjectsChanged}
        {...(onOpenChapter ? { onOpenChapter } : {})} />
    </section>
  </section>;
}
