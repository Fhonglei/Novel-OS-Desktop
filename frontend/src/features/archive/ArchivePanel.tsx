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
import { StateBlock } from '@/components/StateBlock';
import { RecycleBin } from '@/features/browser/RecycleBin';
import { usePanelData } from '@/hooks/usePanelData';
import {
  createRestorePoint,
  downloadExport,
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

/**
 * 还原点表的列宽。
 *
 * `.cx-r` 自带一套六列模板（那是上下文明细屏用的），这一屏是五列，
 * 所以按设计稿的做法用行内 `grid-template-columns` 覆盖——稿里每一行
 * 都是这么写的（`#scrArchive` 那几行写的是 `minmax(0,1.4fr) 110px …`）。
 * 列头与数据行必须用同一个值，写成常量而不是抄两遍：抄两遍会错开一列，
 * 而错开一列的表格看起来只是「有点歪」，不容易发现。
 */
const BACKUP_COLS = 'minmax(0,1.4fr) 150px 90px 88px 116px';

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
        {/*
          用 `.archive-actions` 而不是稿的 `.acts`：`.acts` 在稿里只有带父级的三条
          规则（`.ov-hd .acts` / `.errow .acts` / `.state-box .acts`），裸用匹配不上
          任何规则，两个 inline-flex 按钮会直接贴在一起——JSX 又不会在元素间留空白
          文本节点。样式守卫看不出这种情况：它只问「`.acts` 这个词在 CSS 里出现过没」。
        */}
        <div className="archive-actions" style={{ marginTop: 8 }}>
          {/*
            「下载」而不是只给路径：浏览器模式下上面那个 `D:\...` 点不开，
            用户得自己去开资源管理器找。桌面模式下这个按钮同样有用
            （省一次翻目录），所以不按运行模式区分显示——两边都留着。
          */}
          <button
            type="button"
            className="btn small"
            disabled={busy === 'download'}
            onClick={() => void run('download', async () => {
              const name = await downloadExport(exported.archive_id);
              report(`已开始下载 ${name}。浏览器会把它存到你的下载目录。`);
            })}
          >{busy === 'download' ? '下载中…' : '下载'}</button>
          {/* 导入时要原样回传这个路径，所以给一个可复制的按钮。 */}
          <button
            type="button"
            className="btn small"
            onClick={() => { setImportPath(exported.path); report('已把导出路径填入下方导入框。'); }}
          >填入导入框</button>
        </div>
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

      {/*
        用 StateBlock 而不是手搓 `.state-mini`。此前这里是手写的一份，外面还叠了
        四条内联样式（边框、圆角、底色）并把 `.state-ico` 从 44px 压到 32px——
        那等于在设计稿之外另立一套尺寸，而全项目其余 22 屏的空态都走这个组件。
        自己搓的那份不会跟着设计稿的改动走，两套并存时先漂移的总是它。
      */}
      {backups.data !== null && (backups.data.length === 0
        ? <StateBlock
            description="项目刚建好，还没有可回退的时点。"
            icon={<Icon name="restore" small />}
            nextStep="第一次章节生成前会自动建一个。"
            size="mini"
            title="还没有还原点"
            type="empty"
          />
        : <div className="cx-tbl">
            {/*
              设计稿 `#scrArchive` 的还原点列表是 `.cx-tbl` 栅格表，不是堆叠列表。
              列头照稿：还原点 / 建立时间 / 大小 / 校验 / 操作。

              稿里那一行是 `<button>` 加一个 `›`（点开详情）。这里用 `<div>`：
              这一行里已经有「校验」「恢复」两个按钮，button 里再放 button 会被
              HTML 解析器自动闭合外层，整行结构被拆散——稿自己的回收站那几行
              就是这么处理的（`.cx-r` 是 div，按钮放在最后一格）。

              二次确认块留在行内、跨整行显示：恢复是这一屏唯一不可逆的操作，
              把后果折到 `›` 详情页后面，等于让用户在看不到后果的地方点下去。
            */}
            <div className="cx-r head" style={{ gridTemplateColumns: BACKUP_COLS }}>
              <span>还原点</span>
              <span>建立时间</span>
              <span>大小</span>
              <span>校验</span>
              <span />
            </div>
            {backups.data.map(point => <div key={point.backup_id}>
              <div className="cx-r" style={{ gridTemplateColumns: BACKUP_COLS }}>
                <span className="nm">{point.label}</span>
                <span className="mono">{point.created_at}</span>
                <span className="mono">{formatBytes(point.bytes)}</span>
                <span>
                  {point.integrity_check === 'ok'
                    ? <span className="tag">已校验</span>
                    : <span className="tag amber">校验异常</span>}
                </span>
                <span className="archive-actions">
                  <button
                    className="btn small"
                    disabled={busy === `verify-${point.backup_id}`}
                    onClick={() => void run(`verify-${point.backup_id}`, async () => {
                      const result = await verifyRestorePoint(point.backup_id);
                      report(`校验完成：${result.integrity_check ?? '已通过'}`);
                    })}
                    type="button"
                  >校验</button>
                  {confirmingRestore !== point.backup_id && <button
                    className="btn small danger"
                    onClick={() => setConfirmingRestore(point.backup_id)}
                    type="button"
                  >恢复</button>}
                </span>
              </div>

              {/*
                二次确认跨整行，不塞进最后那一格：后果有三句话，挤进 84px 宽的
                单元格里会被压成一条竖线。恢复不可逆，这几句必须能读完。
              */}
              {confirmingRestore === point.backup_id && <div className="restore-confirm">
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
                {/*
                  按钮直接放在 `.restore-confirm` 下，不套 `.acts`：
                  设计稿的 `.acts` 只在 `.ov-hd` / `.errow` / `.state-box` 三个父级下
                  有定义，套在这里一条规则都匹配不上，而这一块本身就是 flex + gap。
                */}
                <button
                  className="btn danger"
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
                  type="button"
                >{busy === `restore-${point.backup_id}` ? '恢复中…' : '确认恢复'}</button>
                <button
                  className="btn small"
                  onClick={() => setConfirmingRestore(null)}
                  type="button"
                >取消</button>
              </div>}
            </div>)}
          </div>)}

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
