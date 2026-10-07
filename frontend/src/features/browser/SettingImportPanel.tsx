/**
 * 批量导入设定文档。
 *
 * 补的缺口：在此之前把一份写好的设定文档变成结构化设定，只有「一条一条敲进
 * 表单」这一条路。用户手上有八份、十万字的设定文档时，那条路等于没有路。
 *
 * ## 为什么是「先出计划、再逐块跑」两个动作，不是一个「导入」按钮
 *
 * 一块一次模型调用。十万字的文明档案切出 35 块就是 35 次调用，对按量计费
 * 的模型是真金白银。所以选完文件先只出计划（不调模型），把「大约要 35 次
 * 调用」摆在用户眼前，他点了「开始」才真的花钱。
 *
 * ## 为什么前端循环调用，不是后端一次跑完
 *
 * 三件事都要求这个形状：进度要可见（三十几次调用要跑十几分钟，没有反馈
 * 用户会以为卡死了）；用户要能中途停（看到前几块抽得不对，应该马上停下来
 * 调整，而不是等它把剩下 30 块也抽错）；单块失败不能让整次白费。
 *
 * ## 这里抽出的一条都不会直接生效
 *
 * 全部落待确认提案，由用户在设定库逐条拍板（最高原则 12、13、17）。
 * 面板上这句话不能省：少了它，用户会以为设定库已经更新，接着按它写后续章节。
 *
 * ## 「哪些文件不该导」要写在用户正要选文件的地方
 *
 * 用户的设定文件夹里通常混着修改记录、灵感库、待办清单。那些不是设定，
 * 导进来会让设定库里多出几十条「2 月 3 日把第 7 章的结尾改了」这种提案。
 * 提示写在选文件按钮旁边，而不是文档里——文档他不会在这一刻去翻。
 */

import { useEffect, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { SettingImportProgress } from '@/features/browser/SettingImportProgress';
import { SettingImportHistory } from '@/features/browser/SettingImportHistory';
import {
  cancelSettingImport,
  planSettingImport,
  retrySettingImportFailures,
  runSettingImportChunk,
} from '@/services/settingImportClient';
import type { AssetView } from '@/types/inspector';
import type { SettingImportSession } from '@/types/settingImport';

/** 只收纯文本格式。`.docx` 是压缩包，前端读出来是二进制垃圾。 */
const ACCEPT = '.md,.markdown,.txt,.text';

/** 与后端 `MAX_SOURCE_CHARS` 同一个数，用来在读完文件后先本地拦一次。 */
const MAX_SOURCE_CHARS = 400_000;

interface Props {
  initialSource?: { text: string; title: string } | undefined;
  projectId: string;
  /** 限定只抽这一类；`undefined` = 不限定。 */
  targetAssetType?: string | undefined;
  /** 当前分类的中文名。 */
  label: string;
  /** 有新提案落库。调用方据此刷新中栏列表与左栏计数。 */
  onExtracted: (created: AssetView[]) => void;
  onClose: () => void;
  onOpenProposals?: ((sessionId: string) => void) | undefined;
}

export function SettingImportPanel({
  projectId, targetAssetType, label, onExtracted, onClose, onOpenProposals, initialSource,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);

  const [sourceText, setSourceText] = useState(initialSource?.text ?? '');
  const [title, setTitle] = useState(initialSource?.title ?? '');
  const [sourceFormat, setSourceFormat] = useState('md');
  /** 只抽当前分类，还是抽全部类型。默认不限定——一份文档里通常各类都有。 */
  const [onlyThisType, setOnlyThisType] = useState(false);

  const [session, setSession] = useState<SettingImportSession | null>(null);
  const [planning, setPlanning] = useState(false);
  const [historyRestoring, setHistoryRestoring] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const runLockRef = useRef(false);
  const [failure, setFailure] = useState<string | null>(null);

  /**
   * 正在推进第几块（0 起）。null = 没在跑。
   *
   * 与 `session.pending_count` 分开存：那个是后端算的「还剩几块」，
   * 这个是「此刻正在等哪一块的模型响应」。合成一个的话，
   * 循环停下的瞬间界面会闪回「未开始」的样子。
   */
  const [runningSeq, setRunningSeq] = useState<number | null>(null);

  /**
   * 用户按了停。用 ref 而不是 state：循环体读的是闭包里的值，
   * state 更新不会让已经在跑的那一轮看到新值，用户点了「停止」
   * 还会再跑一块——那一块的钱已经花了。
   */
  const stopRef = useRef(false);

  /** 组件卸载后不再 setState，也不再继续循环。 */
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; stopRef.current = true; };
  }, []);

  async function readFile(file: File) {
    setFailure(null);
    setSession(null);
    try {
      const text = await file.text();
      if (text.trim() === '') {
        setFailure('这个文件是空的，没有可导入的内容。');
        return;
      }
      if (text.length > MAX_SOURCE_CHARS) {
        setFailure(
          `这个文件 ${text.length.toLocaleString()} 字符，超过单次 `
          + `${MAX_SOURCE_CHARS.toLocaleString()} 字符的上限。这个上限不是磁盘限制，`
          + '而是模型调用次数——请按类别拆成几份分别导入。',
        );
        return;
      }
      setSourceText(text);
      // 文件名去掉扩展名当默认标题：它会写进每条设定的变更历史，
      // 几十章后回看要能分出「这条出自哪一份文件」。
      const dot = file.name.lastIndexOf('.');
      setTitle(dot > 0 ? file.name.slice(0, dot) : file.name);
      setSourceFormat(dot > 0 ? file.name.slice(dot + 1).toLowerCase() : 'txt');
    } catch (caught: unknown) {
      setFailure(caught instanceof Error ? caught.message : '读取文件失败。');
    } finally {
      // 清掉 input 的值，否则同一个文件第二次选不触发 change。
      if (fileRef.current) fileRef.current.value = '';
    }
  }

  async function plan() {
    if (sourceText.trim() === '' || planning || historyRestoring) return;
    setPlanning(true);
    setFailure(null);
    try {
      const created = await planSettingImport(projectId, {
        sourceText,
        title,
        sourceFormat,
        ...(onlyThisType && targetAssetType !== undefined
          ? { targetAssetType }
          : {}),
      });
      if (!aliveRef.current) return;
      setSession(created);
    } catch (caught: unknown) {
      if (!aliveRef.current) return;
      setFailure(caught instanceof Error ? caught.message : '出计划失败。');
    } finally {
      if (aliveRef.current) setPlanning(false);
    }
  }

  /**
   * 逐块推进直到没有待办块、用户按停、或者出现整体性错误。
   *
   * 单块抽取失败不会中断循环：后端把那一块记成 `failed` 并回 200，
   * 剩下的块照跑。真正中断的只有槽位没绑模型（503）那一种——
   * 那时每一块都会失败，继续跑只是白耗时间和钱。
   */
  async function runAll(current: SettingImportSession) {
    if (runLockRef.current) return;
    runLockRef.current = true;
    stopRef.current = false;
    let state = current;
    const collected: AssetView[] = [];

    try {
      while (!stopRef.current && aliveRef.current) {
        const next = state.chunks.find(chunk => chunk.status === 'pending');
        if (next === undefined) break;
        setRunningSeq(next.seq);

        const result = await runSettingImportChunk(state.session_id);
        if (!aliveRef.current) return;
        // seq === -1 是后端的「没有待办块了」占位。
        if (result.chunk.seq < 0) break;

        collected.push(...result.created);
        // 本地更新那一块的状态，不再拉一次整个会话：三十几块每块都重拉
        // 一遍是多出三十几个请求，而这里已经拿到了权威的块状态。
        state = {
          ...state,
          chunks: state.chunks.map(chunk =>
            chunk.chunk_id === result.chunk.chunk_id ? result.chunk : chunk),
          status: result.session_status,
          pending_count: result.pending_count,
          created_total: state.created_total + result.created.length,
          skipped_total: state.skipped_total + result.skipped.length,
          failed_count: state.chunks.filter(
            chunk => chunk.chunk_id !== result.chunk.chunk_id
              && chunk.status === 'failed',
          ).length + (result.chunk.status === 'failed' ? 1 : 0),
          message: result.message,
        };
        setSession(state);
        // 每块都往上报，而不是等全部跑完：用户要能在推进过程中就看到
        // 抽出了什么，等 35 块跑完再看已经太晚——那时他没法判断是从
        // 哪一块开始抽错的。
        if (result.created.length > 0) onExtracted(result.created);
      }
    } catch (caught: unknown) {
      if (!aliveRef.current) return;
      setFailure(caught instanceof Error ? caught.message : '导入中断，原因未知。');
    } finally {
      runLockRef.current = false;
      if (aliveRef.current) setRunningSeq(null);
    }

    if (collected.length > 0 && aliveRef.current) {
      // 收尾再报一次：中途每块报的是增量，调用方可能只刷新了列表。
      onExtracted(collected);
    }
  }

  async function stop() {
    stopRef.current = true;
    if (session === null) return;
    try {
      const stopped = await cancelSettingImport(session.session_id);
      if (aliveRef.current) setSession(stopped);
    } catch {
      /* 停止失败不影响已抽出的提案；循环已经由 stopRef 停下了。 */
    }
  }

  async function retryFailed() {
    if (session === null || retrying || runLockRef.current) return;
    setRetrying(true);
    stopRef.current = false;
    try {
      const reset = await retrySettingImportFailures(session.session_id);
      if (!aliveRef.current || stopRef.current) return;
      setSession(reset);
      await runAll(reset);
    } catch (caught: unknown) {
      if (aliveRef.current) {
        setFailure(caught instanceof Error ? caught.message : '重跑失败。');
      }
    } finally {
      if (aliveRef.current) setRetrying(false);
    }
  }

  const running = runningSeq !== null || retrying;
  const preparing = planning || historyRestoring;

  if (!projectId) {
    return <StateBlock
      size="mini"
      type="empty"
      title="还没有选择项目"
      description="设定属于某一部小说，导入前要先选项目。"
    />;
  }

  return <div>
    <div className="sec-h">批量导入设定文档</div>

    <p className="hint">
      读一份 markdown 或纯文本的设定文档，按标题层级切块，逐块抽成结构化设定。
      抽出的每一条都存成<b>待确认提案</b>，等你逐条拍板——不会有任何一条直接
      进正式设定，也不会影响后续生成。
    </p>

    {session === null ? <>
      <SettingImportHistory projectId={projectId} disabled={planning} onBusyChange={setHistoryRestoring} onResume={restored => {
        setSession(restored); setFailure(null);
      }} />
      <div className="acts" style={{ marginTop: 12 }}>
        <label className="btn small" style={{ cursor: 'pointer' }}>
          <Icon name="plus" small />选择文件
          <input
            ref={fileRef}
            type="file"
            accept={ACCEPT}
            aria-label="选择要导入的设定文档"
            disabled={preparing}
            style={{ display: 'none' }}
            onChange={event => {
              const file = event.target.files?.[0];
              if (file) void readFile(file);
            }}
          />
        </label>
        <span className="hint">也可以直接把文本粘到下面的框里。</span>
      </div>

      {/*
        「哪些文件不该导」写在选文件按钮旁边。用户的设定文件夹里通常混着
        修改记录、灵感库、待办清单——那些不是设定，导进来会让设定库里
        多出几十条「2 月 3 日把第 7 章结尾改了」这种提案。
      */}
      <p className="warning" style={{ marginTop: 10 }}>
        只导真正的设定文档。修改记录、灵感库、待办清单、目录索引这类过程文件
        不要导——它们会变成几十条无意义的提案，之后还得你一条条拒绝。
      </p>

      <div className="field" style={{ marginTop: 10 }}>
        <label htmlFor="setting-import-title">这份文档叫什么</label>
        <input
          id="setting-import-title"
          value={title}
          onChange={event => setTitle(event.target.value)}
          placeholder="例如：文明档案"
          disabled={preparing}
          aria-describedby="setting-import-title-help"
        />
        <span className="helper" id="setting-import-title-help">
          会写进每条设定的变更历史。几十章后回看，靠它分辨这条出自哪一份文件。
        </span>
      </div>

      <div className="field" style={{ marginTop: 8 }}>
        <label htmlFor="setting-import-text">文档内容</label>
        <textarea
          id="setting-import-text"
          value={sourceText}
          onChange={event => setSourceText(event.target.value)}
          rows={8}
          placeholder="选文件后这里会填上文件内容，也可以直接粘贴。"
          disabled={preparing}
          aria-describedby="setting-import-text-help"
        />
        <span className="helper" id="setting-import-text-help">
          {sourceText === ''
            ? '文件按 UTF-8 读取。如果内容显示成乱码，那份文件是 GBK 存的，先另存为 UTF-8。'
            : `${sourceText.length.toLocaleString()} 字符。`}
        </span>
      </div>

      {targetAssetType !== undefined && <div className="field" style={{ marginTop: 8 }}>
        <label className="inline-field">
          <input
            type="checkbox"
            checked={onlyThisType}
            onChange={event => setOnlyThisType(event.target.checked)}
            disabled={preparing}
            aria-describedby="setting-import-scope-help"
          />
          <span>只抽{label}</span>
        </label>
        <span className="helper" id="setting-import-scope-help">
          默认不限定：一份设定文档里通常人物、地点、势力、世界规则都有。
          只有「这份文件全是角色」时才勾上。
        </span>
      </div>}

      {failure !== null && <p className="error-note" role="alert">{failure}</p>}

      <div className="acts" style={{ marginTop: 14 }}>
        <button
          type="button"
          className="btn primary small"
          onClick={() => void plan()}
          disabled={preparing || sourceText.trim() === ''}
        >
          {planning ? '正在切块……' : '算一下要跑多少块'}
        </button>
        <button type="button" className="btn small" onClick={onClose} disabled={preparing}>
          取消
        </button>
      </div>

      <p className="hint" style={{ marginTop: 8 }}>
        这一步不调模型、不花钱，只把文档按标题切开，告诉你这次导入大约要
        多少次模型调用。看到数字之后再决定要不要开始。
      </p>
    </> : <SettingImportProgress
      session={session}
      runningSeq={runningSeq}
      failure={failure}
      onStart={() => void runAll(session)}
      onStop={() => void stop()}
      onRetryFailed={() => void retryFailed()}
      onBack={() => {
        // 回到选文件那一步。已抽出的提案不受影响，它们在设定库里。
        stopRef.current = true;
        setSession(null);
        setFailure(null);
      }}
      onClose={onClose}
      onOpenProposals={onOpenProposals === undefined ? undefined : () => onOpenProposals(session.session_id)}
      busy={running}
    />}
  </div>;
}
