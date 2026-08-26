/**
 * 导出 / 导入 / 还原点（规格第 25 章数据安全、Phase 11 归档）。
 *
 * ## 恢复还原点是这个界面里唯一不可逆的操作
 *
 * 它会用备份整体替换当前数据库——**当前所有未备份的改动都会丢**。
 * 所以它是这一屏唯一需要二次确认的操作：先点「恢复」，再在展开的
 * 确认区里点一次实心按钮。不用 window.confirm：那个弹窗会把它依据的
 * 信息（这个还原点是什么时候的、多大、校验过没有）挡在后面。
 *
 * 导出与导入都是安全的：导出只写新文件，导入总是新建项目、不覆盖既有项目
 * （后端 inspect 的返回文案里也这么写）。所以它们不需要二次确认。
 *
 * ## 为什么导入要先校验再导入
 *
 * 后端提供了 inspect 与 import 两个接口。直接 import 也能跑，但用户在
 * 点下去之前看不到「这个包里是什么、有多少章」。先 inspect 显示清单、
 * 再让用户决定，比导入完再看结果好——导入后要撤销就只能删项目了。
 *
 * 路径必须落在导出目录内（后端 `_archive_path` 强制）。这里如实说明这条
 * 限制，而不是让用户试出来。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { RecycleBin } from '@/features/browser/RecycleBin';
import { usePanelData } from '@/hooks/usePanelData';
import {
  createRestorePoint,
  exportProject,
  importArchive,
  inspectArchive,
  listRestorePoints,
  restoreBackup,
  verifyRestorePoint,
} from '@/services/inspectorClient';
import type { ArchiveManifest, ProjectExportResult } from '@/types/inspector';

interface ArchivePanelProps {
  projectId: string;
  /** 导入成功后刷新项目列表，让新项目立刻出现在顶栏。 */
  onProjectsChanged: () => void;
}

function messageOf(caught: unknown, fallback: string): string {
  return caught instanceof Error ? caught.message : fallback;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function countOf(counts: Record<string, number>, key: string): number {
  return counts[key] ?? 0;
}

export function ArchivePanel({ projectId, onProjectsChanged }: ArchivePanelProps) {
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  const [exported, setExported] = useState<ProjectExportResult | null>(null);
  const [importPath, setImportPath] = useState('');
  const [importTitle, setImportTitle] = useState('');
  const [inspected, setInspected] = useState<ArchiveManifest | null>(null);
  const [label, setLabel] = useState('手动还原点');
  const [confirmingRestore, setConfirmingRestore] = useState<string | null>(null);

  const backups = usePanelData(() => listRestorePoints(), [], '读取还原点列表失败。');

  function report(message: string, isError = false) {
    setNotice(message);
    setFailed(isError);
  }

  async function run(key: string, action: () => Promise<void>) {
    setBusy(key);
    setNotice(null);
    try {
      await action();
    } catch (caught) {
      report(messageOf(caught, '操作失败。'), true);
    } finally {
      setBusy('');
    }
  }

  return <section className="mk" style={{ overflow: 'auto', padding: 20 }}>
    {notice !== null && <p className={failed ? 'op-error' : 'hint'} role={failed ? 'alert' : 'status'}>
      {notice}
    </p>}

    {/* ---------------- 导出 ---------------- */}
    <div className="sec">
      <div className="sec-h">导出</div>
      <div className="set-row">
        <div>
          <div className="lbl">导出当前项目</div>
          <div className="desc">
            含章节正文、八类设定、知识库资料与切片。
            {/*
              「不含 API Key」必须写出来。Key 经 DPAPI 加密落盘且绑当前 Windows
              用户，换机器解不开——用户以为导出能连配置一起搬走，到了新机器
              发现模型全部未绑定，而那时他已经把旧机器清了。
            */}
            <b>不含 API Key</b>：Key 经 DPAPI 加密且绑当前 Windows 用户，
            换机器解不开，需要重新填。
          </div>
        </div>
        <div className="set-ctl">
          <button
            type="button"
            className="btn small primary"
            disabled={!projectId || busy === 'export'}
            title={projectId ? undefined : '请先在顶栏选择项目'}
            onClick={() => void run('export', async () => {
              const result = await exportProject(projectId);
              setExported(result);
              report(`已导出到 ${result.path}`);
            })}
          >{busy === 'export' ? '导出中…' : '导出'}</button>
        </div>
      </div>

      {exported !== null && <div className="ctx-grp" style={{
        border: '1px solid var(--ac-line)',
        borderRadius: 8,
        background: 'var(--ac-card)',
        marginTop: 10,
      }}>
        <h4>已导出</h4>
        <div className="kv">
          <span>文件</span>
          <strong className="mono" style={{ fontSize: 10, wordBreak: 'break-all' }}>
            {exported.path}
          </strong>
        </div>
        <div className="kv"><span>大小</span><strong className="mono">{formatBytes(exported.bytes)}</strong></div>
        <div className="kv">
          <span>内容</span>
          <strong>
            章节 {countOf(exported.table_counts, 'chapters')} 条
            · 设定 {countOf(exported.table_counts, 'bible_assets')} 条
          </strong>
        </div>
        {/* 导入时要原样回传这个路径，所以给一个可复制的按钮。 */}
        <button
          type="button"
          className="btn small"
          style={{ marginTop: 8 }}
          onClick={() => { setImportPath(exported.path); report('已把导出路径填入下方导入框。'); }}
        >填入导入框</button>
      </div>}
    </div>

    {/* ---------------- 导入 ---------------- */}
    <div className="sec">
      <div className="sec-h">从归档文件恢复</div>
      <p className="sec-desc">
        恢复成一个<b>新项目</b>，不覆盖现有项目。文件必须放在本地导出目录内
        （后端 `_archive_path` 强制这条限制）。
      </p>
      <label className="field">
        <span>归档文件路径</span>
        <input
          value={importPath}
          placeholder="导出目录内的归档文件路径"
          onChange={event => { setImportPath(event.target.value); setInspected(null); }}
        />
      </label>
      <label className="field">
        <span>新项目标题（可留空）</span>
        <input
          value={importTitle}
          placeholder="留空则用包里的原标题"
          onChange={event => setImportTitle(event.target.value)}
        />
      </label>

      <div className="archive-actions" style={{ display: 'flex', gap: 7, marginTop: 10 }}>
        <button
          type="button"
          className="btn small"
          disabled={importPath.trim() === '' || busy === 'inspect'}
          onClick={() => void run('inspect', async () => {
            const result = await inspectArchive(importPath.trim());
            setInspected(result.manifest);
            report(result.message);
          })}
        >{busy === 'inspect' ? '校验中…' : '先校验'}</button>

        {/* 必须先校验：让用户在导入前看到包里是什么。 */}
        <button
          type="button"
          className="btn small primary"
          disabled={inspected === null || busy === 'import'}
          title={inspected === null ? '请先校验导入包' : undefined}
          onClick={() => void run('import', async () => {
            const result = await importArchive(
              importPath.trim(), importTitle.trim() || undefined,
            );
            report(`已导入《${result.title}》。`);
            setInspected(null);
            setImportPath('');
            setImportTitle('');
            onProjectsChanged();
          })}
        >{busy === 'import' ? '导入中…' : '导入'}</button>
      </div>

      {inspected !== null && <div className="ctx-grp" style={{
        border: '1px solid var(--ac-line)',
        borderRadius: 8,
        background: 'var(--ac-card)',
        marginTop: 10,
      }}>
        <h4>包里是什么</h4>
        <div className="kv"><span>项目</span><strong>《{inspected.project_title}》</strong></div>
        <div className="kv">
          <span>导出于</span>
          <strong className="mono" style={{ fontSize: 10 }}>{inspected.created_at}</strong>
        </div>
        <div className="kv">
          <span>应用版本</span>
          <strong className="mono" style={{ fontSize: 10 }}>{inspected.app_version}</strong>
        </div>
        <div className="kv">
          <span>内容</span>
          <strong>
            章节 {countOf(inspected.table_counts, 'chapters')} 条
            · 设定 {countOf(inspected.table_counts, 'bible_assets')} 条
          </strong>
        </div>
        {Object.keys(inspected.excluded_entities).length > 0 && <p className="hint">
          这个包里有未包含的内容：{Object.entries(inspected.excluded_entities)
            .map(([name, reason]) => `${name}（${reason}）`).join('、')}
        </p>}
      </div>}
    </div>

    {/* ---------------- 还原点 ---------------- */}
    <div className="sec">
      <div className="sec-h">还原点</div>
      <p className="sec-desc">
        还原点是本地快照，比导出轻，覆盖整个数据库（不只当前项目）。
        建议在大改设定或批量修订之前手动建一个。
      </p>

      <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
        <input
          value={label}
          aria-label="还原点标签"
          placeholder="还原点标签"
          onChange={event => setLabel(event.target.value)}
        />
        <button
          type="button"
          className="btn small primary"
          disabled={!projectId || label.trim() === '' || busy === 'backup'}
          title={projectId ? undefined : '请先在顶栏选择项目'}
          onClick={() => void run('backup', async () => {
            const created = await createRestorePoint(projectId, label.trim());
            report(`已创建还原点「${created.label}」。`);
            await backups.reload();
          })}
        >{busy === 'backup' ? '创建中…' : '新建还原点'}</button>
      </div>

      {backups.loading && backups.data === null && <p className="hint">正在读取还原点……</p>}
      {/*
        读不到时**明确劝阻**在这个状态下执行还原：无法确认要还原到哪一个，
        而还原是这一屏唯一不可逆的操作。
      */}
      {backups.error !== null && <div className="error-note" role="alert">
        <p>{backups.error}</p>
        <p className="hint">
          还原点文件在磁盘上，没有丢。<b>不要在这个状态下执行还原</b>——
          读不到列表就无法确认要还原到哪一个。
        </p>
        <button type="button" className="btn small" onClick={() => void backups.reload()}>重试</button>
      </div>}

      {backups.data !== null && (backups.data.length === 0
        ? <div className="state-mini" style={{
            padding: '26px 16px',
            border: '1px solid var(--ac-line)',
            borderRadius: 8,
            background: 'var(--ac-card)',
          }}>
            <div className="state-ico" style={{ width: 32, height: 32 }}>
              <Icon name="restore" small />
            </div>
            <strong>还没有还原点</strong>
            <span>项目刚建好，还没有可回退的时点。第一次章节生成前会自动建一个。</span>
          </div>
        : <ul className="backup-list">
            {backups.data.map(point => <li key={point.backup_id}>
              <p className="backup-head">
                <span className="asset-name">{point.label}</span>
                <span className="chapter-meta">
                  {point.created_at} · {formatBytes(point.bytes)}
                </span>
                {point.integrity_check === 'ok'
                  ? <span className="status-chip status-idle">已校验</span>
                  : <span className="status-chip status-error">校验异常</span>}
              </p>

              <span className="archive-actions">
                <button
                  type="button"
                  className="btn-sm"
                  disabled={busy === `verify-${point.backup_id}`}
                  onClick={() => void run(`verify-${point.backup_id}`, async () => {
                    const result = await verifyRestorePoint(point.backup_id);
                    report(`校验完成：${result.integrity_check ?? '已通过'}`);
                  })}
                >校验</button>

                {/* 恢复不可逆，走二次确认。 */}
                {confirmingRestore === point.backup_id
                  ? <span className="restore-confirm">
                      <span className="op-error">
                        恢复会把项目整体退回那个时点，<b>包括 Canon</b>：
                        设定、伏笔状态、已提交章节全部回到那时的样子，此后的改动都会丢失。
                      </span>
                      {/*
                        恢复前先自动建一个当前状态的还原点。
                        这是这个界面唯一的不可逆操作，而「恢复错了想回来」是很常见的
                        第二个动作——没有这一步的话回不来。
                      */}
                      <span className="hint">
                        恢复前会自动建一个「恢复前自动备份」还原点，
                        所以恢复错了还能回到现在这个状态。
                      </span>
                      <button
                        type="button"
                        className="btn-danger"
                        disabled={busy === `restore-${point.backup_id}`}
                        onClick={() => void run(`restore-${point.backup_id}`, async () => {
                          /*
                            顺序不能反：先建当前状态的还原点，再恢复。
                            反过来的话恢复已经发生，当前状态已经没了。
                          */
                          const safety = await createRestorePoint(
                            projectId, '恢复前自动备份',
                          );
                          const result = await restoreBackup(point.backup_id);
                          report(
                            `${result.message ?? '还原点已恢复。'}`
                            + ` 恢复前的状态已存为「${safety.label}」，需要时可以从它回来。`,
                          );
                          setConfirmingRestore(null);
                          onProjectsChanged();
                        })}
                      >{busy === `restore-${point.backup_id}` ? '恢复中…' : '确认恢复'}</button>
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => setConfirmingRestore(null)}
                      >取消</button>
                    </span>
                  : <button
                      type="button"
                      className="btn-sm btn-danger"
                      onClick={() => setConfirmingRestore(point.backup_id)}
                    >恢复</button>}
              </span>
            </li>)}
          </ul>)}

      {/*
        还原的后果写在列表下面而不是只写在确认区里：用户在决定「要不要建
        还原点」时就该知道还原会连 Canon 一起退回。
      */}
      {backups.data !== null && backups.data.length > 0 && <p className="note warn" style={{ marginTop: 12 }}>
        <b>还原会把项目整体退回那个时点</b>，包括 Canon。之后确认过的设定变更会一并撤销。
        还原前会先自动建一个当前状态的还原点，所以这一步本身可逆。
      </p>}
    </div>

    {/*
      ---------------- 回收站 ----------------

      设计稿把回收站放在这一屏（`#scrArchive` 第三节）。React 侧它此前只挂在
      左栏（`LeftRail`），而左栏那个位置是「浏览当前项目」的语境——
      「找回删掉的东西」与导出、还原点是同一类事（都是数据可恢复性），
      放在一起用户才找得到。左栏那份保留，两处指向同一个组件。
    */}
    <div className="sec">
      <div className="sec-h">回收站</div>
      <p className="sec-desc">
        删除是可还原的，不是即刻销毁。删掉的章节与设定会先进这里。
      </p>
      <RecycleBin projectId={projectId} onRestored={onProjectsChanged} />
    </div>
  </section>;
}
