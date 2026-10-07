/**
 * Canon 确认（交接文档阶段 3，mockup `#ovCanon`）。
 *
 * ## 这一屏守的是全项目最重要的一道闸门
 *
 * ```
 * Agent 提案 → 用户确认 → State Manager → Canon
 * ```
 *
 * 最高原则 11：State Manager 是唯一 Canon 写入口。
 * 最高原则 12：Agent 只能输出提案，不能直接改 Canon。
 * 最高原则 13：草稿不是事实——正文写好了不等于设定变了。
 *
 * **前端绕过这条不会被任何测试自动拦住**（架构守卫测的是 `backend/agents/`
 * 不许碰数据库，管不到前端），所以这个文件配了一组专门的守卫测试，
 * 钉住「冲突项默认不勾选」「blocker 未处理不能提交」。
 *
 * ## Canon 状态只用四种措辞
 *
 * 待确认 / 已确认 / 已拒绝 / 无 Canon 变更。
 *
 * 禁用「已保存」「已同步」「已生效」——它们绕开了 Canon 这个概念，会让用户
 * 以为「点了保存就写进去了」。唯一例外是草稿的自动保存（「已保存到 v3」），
 * 那与 Canon 无关。
 *
 * ## 为什么冲突项是禁用而不是隐藏
 *
 * 隐藏会让「有一条冲突需要你处理」这个信息消失，用户提交完以为全写进去了。
 * 所以冲突项照常显示、默认不勾、复选框禁用，并把处理它的三个出口摆在卡片上
 * （规格 18.4：冲突项默认不勾选，必须显式处理）。
 */

import { useEffect, useMemo, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import {
  applyMemoryUpdates,
  commitChapter,
  fetchPostcommitTasks,
  fetchUnappliedMemoryUpdates,
  markConflictIntentional,
  prepareCommit,
  retryPostcommitTask,
  runPostcommitTasks,
} from '@/services/phase9Client';
import type {
  CanonChangeProposal,
  CommitChapterResponse,
  ConflictView,
  PostcommitTaskView,
  PrepareCommitResponse,
  UnappliedEntityUpdates,
} from '@/types/phase9';

/**
 * 四种 `kind` 的中文名。
 *
 * 用户看到的不能是 `truth_event`——那是库里的表名。但也不能笼统写成「变更」：
 * 「人物状态」和「事实断言」在回溯时的含义不同，混成一个词就没法按类型排查。
 */
const KIND_LABEL: Record<CanonChangeProposal['kind'], string> = {
  asset: '设定',
  truth_event: '事实事件',
  fact_assertion: '事实断言',
  memory_patch: '记忆补丁',
};

/**
 * 五种 `status` 的中文名。
 *
 * 只用交接文档定的四种措辞：`candidate` / `proposed` 都是「待确认」——
 * 它们的区别是内部流程阶段，对用户是同一件事：还没写进 Canon。
 */
const STATUS_LABEL: Record<CanonChangeProposal['status'], string> = {
  candidate: '待确认',
  proposed: '待确认',
  confirmed: '已确认',
  rejected: '已拒绝',
  applied: '已确认',
};

/** 三种严重度的中文名。blocker 是硬闸门，必须与另两种区分。 */
const SEVERITY_LABEL: Record<ConflictView['severity'], string> = {
  blocker: '阻断',
  major: '重要',
  minor: '次要',
};

/**
 * 十项提交后闭环任务的中文名（规格第 16 章的十项，顺序与后端 `_handlers` 一致）。
 *
 * 原先这里直接显示后端的 `task_type`，也就是 `near_term_outline` 这类库里的
 * 键名。用户看到一行「near_term_outline failed」既不知道失败的是什么，也不知道
 * 该不该管——而这十项里有四项要模型槽位，失败是常态入口，不是异常边角。
 *
 * 用 `Record<string, string>` 而不是联合类型：`task_type` 在 `PostcommitTaskView`
 * 里就是 `string`，后端新增第十一项时应该原样显示键名（能查），而不是编译不过。
 */
const TASK_LABEL: Record<string, string> = {
  summary: '章节摘要',
  memory_patch: '记忆补丁提取',
  foreshadow_status: '伏笔状态',
  narrative_line_status: '叙事线状态',
  truth_events: '事实事件',
  pacing_data: '节奏指标',
  vector_outbox: '向量索引',
  health_report: '健康快照',
  near_term_outline: '近纲滚动更新',
  author_preference: '作者偏好',
};

/**
 * 四种任务状态的中文名。
 *
 * 与 Canon 的四种措辞刻意不同词：这里的「已完成」说的是后处理任务跑完了，
 * 不是「写进 Canon 了」。近纲更新那一项跑完只产出待确认提案，用 Canon 的
 * 「已确认」会直接说反（最高原则 12）。
 */
const TASK_STATUS_LABEL: Record<PostcommitTaskView['status'], string> = {
  pending: '待执行',
  running: '执行中',
  completed: '已完成',
  failed: '失败',
};

/** 冲突处理结果的中文名。 */
const RESOLUTION_LABEL: Record<ConflictView['resolution'], string> = {
  open: '未处理',
  intentional: '有意为之',
  fixed: '已修正',
  ignored: '已忽略',
};

/**
 * 提交成功后的提示文案。
 *
 * 提交现在会顺带跑完提交后闭环（后端 `auto_run_postcommit` 默认开启），
 * 所以文案必须说清闭环的结果——尤其是有失败项时。
 *
 * 原先这里只说「已排入 N 项后处理任务」，那是自动闭环之前的事实：任务确实只是
 * 排进队列等人点按钮。现在照样那么说会让用户以为还得自己去点，而实际上已经跑完了；
 * 反过来，有失败项时只说「已完成」会把摘要缺失这种记忆链缺口藏起来。
 *
 * 导出是为了让测试直接断言文案，不必渲染整个面板。
 */
export function commitNotice(result: CommitChapterResponse): string {
  const base = result.message ?? '已确认写入 Canon。';
  const batch = result.postcommit;
  // 关掉了自动闭环，或幂等重提。此时任务确实停在队列里等人触发。
  if (batch === null) {
    return `${base} 已排入 ${result.postcommit_tasks_scheduled} 项后处理任务，需手动执行。`;
  }
  if (batch.failed > 0) {
    return `${base} 后处理已自动执行：${batch.completed} 项成功、${batch.failed} 项失败。`
      + '可在下方查看失败原因并逐项重试。';
  }
  return `${base} ${batch.completed} 项后处理已自动执行完成。`;
}

interface CanonConfirmPanelProps {
  chapterId: string;
  disabled: boolean;
  onBusyChange: (busy: boolean) => void;
  onNotice: (message: string | null) => void;
  onError: (message: string | null) => void;
  /**
   * 「修改本章正文」的出口：关掉覆盖层回到手稿。
   *
   * 不传就不渲染那个按钮——画一个点了没反应的按钮比不画更糟（规格 18.5）。
   */
  onEditDraft?: (() => void) | undefined;
  /**
   * 项目 id。给的话就多显示一节「历史遗留的记忆更新」。
   *
   * 可选是因为 ChapterWizard 里也用这个组件，那里只关心当前章。
   */
  projectId?: string | undefined;
  /** 跳到某一章去处理它的补丁。不传就只显示章号，不给跳转按钮。 */
  onOpenChapter?: ((chapterId: string) => void) | undefined;
  onCommitted?: (() => void) | undefined;
  /**
   * 「审校本章」：对已有正文发起审校，由调用方打开向导去做人审。
   *
   * 手写或导入的章节从没跑过生成任务，提交闸门永远是关的——这是它们唯一能
   * 走到提交的路。不传就不渲染那个按钮（ChapterWizard 里本来就在流程中）。
   */
  onReviewChapter?: ((checks: import('@/services/wizardClient').SpecialistCheck[]) => Promise<void>) | undefined;
}

export function CanonConfirmPanel({
  chapterId, disabled, onBusyChange, onNotice, onError, onEditDraft,
  projectId, onOpenChapter, onCommitted, onReviewChapter,
}: CanonConfirmPanelProps) {
  const [specialistChecks, setSpecialistChecks] = useState<import('@/services/wizardClient').SpecialistCheck[]>([]);
  const [prepared, setPrepared] = useState<PrepareCommitResponse | null>(null);
  const [tasks, setTasks] = useState<PostcommitTaskView[]>([]);
  // 未完成计数由后端给出，不从 tasks 推断：列表可能被过滤，
  // 自己数会把「看不到 pending」误显示成「闭环已完成」。
  const [pendingCount, setPendingCount] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loadedChapterId, setLoadedChapterId] = useState('');
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  /**
   * 历史遗留的未应用更新。
   *
   * 与 `prepared` 分开加载、也分开失败：它是**跨章**的积压，
   * 不该因为当前章的清单没读取就看不见——那正是这块要解决的问题。
   */
  const [backlog, setBacklog] = useState<UnappliedEntityUpdates[]>([]);
  const [backlogTotal, setBacklogTotal] = useState(0);
  const [backlogError, setBacklogError] = useState<string | null>(null);

  /** 可勾选的提案，判据见 `isSelectable`。 */
  const selectable = useMemo(
    () => (prepared?.proposals ?? []).filter(item => isSelectable(item, prepared)),
    [prepared],
  );

  /**
   * 本章已提交：这一屏从「提交本章」变成「补应用记忆更新」。
   *
   * 记忆补丁由提交后闭环产出，挂在已提交的章上。此时再走章提交只会返回
   * 幂等结果、什么都不写——曾经勾了也白勾，界面还报成功。
   */
  const committed = prepared?.chapter_status === 'committed';
  const [reviewing, setReviewing] = useState(false);

  /** blocker 级冲突是硬闸门：后端 `commit_service` 直接拒绝提交。 */
  const blockerCount = prepared?.blocker_count ?? 0;
  const openConflicts = (prepared?.conflicts ?? []).filter(item => item.resolution === 'open');

  /**
   * 积压清单自己加载，不走 `run()`。
   *
   * 走了会把它的失败报成整屏错误，而它只是一节附加信息——拉不到不该妨碍
   * 用户提交当前章。失败就在那一节里说明，其余部分照常可用。
   */
  const loadBacklog = useMemo(() => async (project: string) => {
    try {
      const response = await fetchUnappliedMemoryUpdates(project);
      setBacklog(response.items);
      setBacklogTotal(response.total_updates);
      setBacklogError(null);
    } catch (error) {
      setBacklogError(messageOf(error));
    }
  }, []);

  useEffect(() => {
    if (!projectId?.trim()) return;
    void loadBacklog(projectId);
  }, [projectId, loadBacklog]);

  async function run(action: () => Promise<void>) {
    onBusyChange(true);
    onError(null);
    setFailed(null);
    try {
      await action();
    } catch (error) {
      const message = messageOf(error);
      onError(message);
      setFailed(message);
    } finally {
      onBusyChange(false);
    }
  }

  async function load() {
    if (!chapterId.trim()) { onError('请先在左栏选中一章，再读取确认清单。'); return; }
    setLoading(true);
    await run(async () => {
      const [next, taskResponse] = await Promise.all([
        prepareCommit(chapterId), fetchPostcommitTasks(chapterId),
      ]);
      setPrepared(next);
      setTasks(taskResponse.items);
      setPendingCount(taskResponse.pending_count);
      setLoadedChapterId(chapterId);
      setSelected(new Set(next.proposals
        .filter(item => item.selected_by_default && isSelectable(item, next))
        .map(item => item.proposal_id)));
      onNotice(next.message ?? 'Canon 变更清单已加载。');
    });
    setLoading(false);
  }

  function toggle(proposal: CanonChangeProposal) {
    if (!isSelectable(proposal, prepared)) return;
    setSelected(current => {
      const next = new Set(current);
      if (next.has(proposal.proposal_id)) next.delete(proposal.proposal_id);
      else next.add(proposal.proposal_id);
      return next;
    });
  }

  function selectAll() { setSelected(new Set(selectable.map(item => item.proposal_id))); }
  function clearSelection() { setSelected(new Set()); }

  async function startReview() {
    if (!onReviewChapter) return;
    setReviewing(true);
    onError(null);
    try {
      await onReviewChapter(specialistChecks);
    } catch (error) {
      onError(messageOf(error));
    } finally {
      setReviewing(false);
    }
  }

  async function submit() {
    if (!prepared || loadedChapterId !== chapterId) {
      onError('请先重新读取当前章节的确认清单。');
      return;
    }
    if (!window.confirm(
      selected.size === 0
        ? '确认当前版本正文？本次不接受任何设定变化，已有设定保持不变。'
        : `确认当前版本正文，并接受勾选的 ${selected.size} 项设定变化？冲突项不会被提交。`,
    )) return;
    await run(async () => {
      const result = await commitChapter(chapterId, prepared.draft_hash, [...selected]);
      onCommitted?.();
      await load();
      // 刚应用的补丁要从积压清单里消失，否则用户会以为没生效又点一次。
      if (projectId?.trim()) await loadBacklog(projectId);
      onNotice(commitNotice(result));
    });
  }

  async function applyMemory() {
    if (!prepared || loadedChapterId !== chapterId) {
      onError('请先重新读取当前章节的确认清单。');
      return;
    }
    if (!window.confirm(
      `把勾选的 ${selected.size} 笔记忆更新写入已确认设定？后续章节会按新值组装设定。`,
    )) return;
    await run(async () => {
      const result = await applyMemoryUpdates(chapterId, [...selected]);
      await load();
      if (projectId?.trim()) await loadBacklog(projectId);
      onNotice(result.message);
    });
  }

  async function intentional(conflict: ConflictView) {
    const reason = window.prompt(
      '为什么这处矛盾是有意安排的？这句话会记进变更历史，几十章后要靠它回溯。',
    );
    if (!reason?.trim()) return;
    await run(async () => {
      await markConflictIntentional(conflict.conflict_id, reason);
      onNotice('冲突已标记为有意为之，正在重新读取确认清单。');
      await load();
    });
  }

  async function runPending() {
    await run(async () => {
      const result = await runPostcommitTasks(chapterId, 10);
      const response = await fetchPostcommitTasks(chapterId);
      setTasks(response.items);
      setPendingCount(response.pending_count);
      onNotice(result.message);
    });
  }

  async function retry(task: PostcommitTaskView) {
    await run(async () => {
      await retryPostcommitTask(task.task_id);
      const response = await fetchPostcommitTasks(chapterId);
      setTasks(response.items);
      setPendingCount(response.pending_count);
      onNotice(`任务「${TASK_LABEL[task.task_type] ?? task.task_type}」已重新排队。`);
    });
  }

  /** 提交被挡住的原因。返回 null 表示可以提交。 */
  const blockedReason = ((): string | null => {
    if (prepared === null) return '还没有读取确认清单。';
    if (loadedChapterId !== chapterId) return '清单是别的章节的，请重新读取。';
    if (prepared.chapter_status === 'committed') {
      return selected.size === 0 ? '本章已提交。勾选要应用的记忆更新后才能写入。' : null;
    }
    if (!prepared.awaiting_explicit_commit) {
      return onReviewChapter
        ? '本章还没通过人审，不能提交 Canon。手写或导入的章节先点「审校本章」，审完在人审里批准。'
        : '本章还没通过人审闸门，不能提交 Canon。请先在生成流程里完成人审。';
    }
    if (blockerCount > 0) {
      return `有 ${blockerCount} 条阻断级冲突未处理。必须先逐条处理（改正文或标记为有意为之）才能提交。`;
    }
    return null;
  })();

  return <div className="canon-panel">
    {/* 闸门说明常驻顶部：这是「草稿不是事实」这条原则唯一出现在界面上的地方。 */}
    <p className="canon-gate-note">
      <b>草稿不是事实。</b>
      正文与设定分别确认。只有你在这里接受的变化才会成为已确认设定。
      冲突项默认不勾选。
    </p>

    <MemoryBacklog
      items={backlog}
      total={backlogTotal}
      error={backlogError}
      currentChapterId={chapterId}
      onOpenChapter={onOpenChapter}
      disabled={disabled}
    />

    <div className="actions">
      <button type="button" onClick={() => void load()} disabled={disabled}>
        {prepared === null ? '读取确认清单' : '重新读取'}
      </button>
      <button type="button" onClick={selectAll} disabled={disabled || selectable.length === 0}>
        全选无冲突项
      </button>
      <button type="button" onClick={clearSelection} disabled={disabled || selected.size === 0}>
        取消全选
      </button>
    </div>

    {loading && prepared === null
      ? <StateBlock type="loading" title="正在读取本章的 Canon 变更清单……" />
      : failed !== null && prepared === null
        ? <StateBlock
            type="error"
            title="读取确认清单失败"
            description={`${failed} Canon 没有被改动——读取失败不会写入任何东西。`}
            nextStep="重试通常就能恢复。若一直失败，看一眼后端是否还在运行。"
            action={<button type="button" className="btn primary small" onClick={() => void load()}>重试</button>}
          />
        : prepared === null
          ? <StateBlock
              type="empty"
              title="还没有读取确认清单"
              description="Canon 变更是按章节准备的，所以要先读取当前章节的清单。"
              nextStep="点上面的「读取确认清单」，这里会列出本章待写入的事实变更与冲突。"
            />
          : <>
            <div className="canon-bulk">
              <span>Agent 提议 {prepared.proposals.length} 项</span>
              <span>已选 {selected.size} 项</span>
              {openConflicts.length > 0 && <span className="canon-bulk-warn">
                {openConflicts.length} 项冲突未处理
              </span>}
              <span className="canon-bulk-hash" title="草稿指纹，提交时用它确认正文没变">
                草稿 {prepared.draft_hash.slice(0, 12)}
              </span>
            </div>

            {prepared.proposals.length === 0
              ? <StateBlock
                  type="empty"
                  title="无 Canon 变更"
                  description={prepared.message
                    ?? '本章没有待确认的事实变更。事实提案由审校与提交后闭环流程产出。'}
                  nextStep="可以只提交正文——那不会改动任何设定。"
                />
              : <div className="canon-list">
                  {prepared.proposals.map(proposal => <CanonChangeCard
                    key={proposal.proposal_id}
                    proposal={proposal}
                    conflict={prepared.conflicts.find(
                      item => item.conflict_id === proposal.conflict_id) ?? null}
                    checked={selected.has(proposal.proposal_id)}
                    selectable={isSelectable(proposal, prepared)}
                    onToggle={() => toggle(proposal)}
                    onIntentional={conflict => void intentional(conflict)}
                    onEditDraft={onEditDraft}
                    disabled={disabled}
                  />)}
                </div>}

            {/*
              没有对应提案的冲突也要列出来：它同样是「等你处理」的事，
              而且 blocker 级的会挡住整章提交。
            */}
            {(() => {
              const orphan = prepared.conflicts.filter(
                conflict => !prepared.proposals.some(p => p.conflict_id === conflict.conflict_id));
              if (orphan.length === 0) return null;
              return <section className="canon-conflicts">
                <h3>其余待处理冲突</h3>
                {orphan.map(conflict => <ConflictCard
                  key={conflict.conflict_id}
                  conflict={conflict}
                  onIntentional={() => void intentional(conflict)}
                  onEditDraft={onEditDraft}
                  disabled={disabled}
                />)}
              </section>;
            })()}

            {/* 写入路径与提交按钮。路径写在按钮旁边，点之前就能看到会发生什么。 */}
            {onReviewChapter && !committed && <fieldset disabled={disabled || reviewing}>
              <legend>已有正文专项复核（按需选择）</legend>
              <p className="hint">综合审稿已覆盖质量、连续性与红线；人物关系密集、跨章事实多或涉及敏感边界时可追加专项。</p>
              {(['continuity', 'redline'] as const).map(check => <label key={check}>
                <input type="checkbox" checked={specialistChecks.includes(check)} onChange={event => setSpecialistChecks(current => event.target.checked ? [...current, check] : current.filter(item => item !== check))} />
                {check === 'continuity' ? '连续性专项' : '红线专项'}
              </label>)}
            </fieldset>}
            <div className="canon-foot">
              <span className="canon-foot-path">
                设定变化：Agent 提案 → 你确认 → 已确认设定
              </span>
              {blockedReason !== null && <span className="canon-foot-blocked">{blockedReason}</span>}
              {onReviewChapter && !committed && !prepared.awaiting_explicit_commit && <button
                  type="button"
                  className="btn"
                  disabled={disabled || reviewing}
                  title="只审校现有正文，不重写；审完进人审，批准后回到这里提交"
                  onClick={() => void startReview()}
                >{reviewing ? '正在发起审校……' : '审校本章'}</button>}
              {/* `.btn primary` 34px：稿 2065 的这个底栏就是这一档
                  （稿那行写的也是「确认写入 Canon（3 项）」，结构一一对应）。 */}
              {committed
                ? <button
                    type="button"
                    className="btn primary"
                    onClick={() => void applyMemory()}
                    disabled={disabled || blockedReason !== null}
                    title={blockedReason ?? undefined}
                  >
                    {`应用 ${selected.size} 笔记忆更新`}
                  </button>
                : <button
                    type="button"
                    className="btn primary"
                    onClick={() => void submit()}
                    disabled={disabled || blockedReason !== null}
                    title={blockedReason ?? undefined}
                  >
                    {selected.size === 0 ? '只确认正文' : `确认正文与 ${selected.size} 项设定变化`}
                  </button>}
            </div>

            <section className="canon-tasks">
              <h3>提交后闭环任务</h3>
              {tasks.length === 0
                ? <p className="empty">尚无任务记录。闭环任务在提交 Canon 之后才会产生。</p>
                : <>
                  <p className="hint">
                    尚有 {pendingCount} 项未完成（待执行或失败）。
                    闭环不会在后台自动运行，请显式触发执行或逐项重试。
                  </p>
                  <button
                    type="button"
                    onClick={() => void runPending()}
                    disabled={disabled || pendingCount === 0}
                  >执行一批后处理（最多 10 项）</button>
                  {tasks.map(task => <div className="task-row" key={task.task_id}>
                    <span>{TASK_LABEL[task.task_type] ?? task.task_type}</span>
                    <span className={`task-status task-${task.status}`}>
                      {TASK_STATUS_LABEL[task.status] ?? task.status}
                    </span>
                    <span>尝试 {task.attempt_count}</span>
                    {task.last_error && <span className="task-error">{task.last_error}</span>}
                    {task.status === 'failed' && <button
                      type="button"
                      onClick={() => void retry(task)}
                      disabled={disabled}
                    >重试</button>}
                  </div>)}
                </>}
            </section>
          </>}
  </div>;
}

/**
 * 历史遗留的未应用记忆更新，按实体聚合。
 *
 * ## 为什么需要这一节
 *
 * 补丁的确认入口只有一个：提交某一章时的这份清单，而它只列**该章**的提案。
 * 提交第 5 章时没勾的更新，此后再没有任何界面提到它——补丁在库里静静累积，
 * 而角色的修为、存活状态停在旧值，正文继续往前写。写到几十章后才会表现为
 * 「这个角色的状态怎么一直没变」，届时极难追查是哪一章漏勾的。
 *
 * ## 为什么这里没有「全部应用」
 *
 * 一个跨章批量写入按钮等于跳过逐章确认，与最高原则 12、13 直接冲突。
 * 所以这一节只**呈现并导航**：告诉你有哪些笔、涉及谁、在哪一章，
 * 点过去在那一章的清单里勾选并「应用记忆更新」（已提交章节走
 * `applyMemoryUpdates`，不是章提交）。
 *
 * 全为零时整节不渲染：没有积压时它只是噪音。
 */
function MemoryBacklog({
  items, total, error, currentChapterId, onOpenChapter, disabled,
}: {
  items: UnappliedEntityUpdates[];
  total: number;
  error: string | null;
  currentChapterId: string;
  onOpenChapter?: ((chapterId: string) => void) | undefined;
  disabled: boolean;
}) {
  if (error !== null) {
    return <p className="canon-backlog-error">
      没能读取历史未应用的记忆更新：{error}
      当前章的确认清单不受影响，可以照常提交。
    </p>;
  }
  if (items.length === 0) return null;

  return <section className="canon-backlog">
    <h3>历史遗留的记忆更新（{total} 笔 · {items.length} 个实体）</h3>
    <p className="hint">
      这些是提交后闭环从已提交章节里提取、还没确认的更新。没应用就等于那个
      属性还停在旧值，后面的章节会照旧值继续写。到对应章节的确认清单里勾选，
      再点「应用记忆更新」。
    </p>
    {items.map(entity => <article className="canon-backlog-row" key={entity.entity_id}>
      <div className="canon-backlog-h">
        <b>{entity.entity_label}</b>
        <span className="canon-backlog-since">最早第 {entity.earliest_chapter} 章</span>
      </div>
      <ul className="canon-backlog-list">
        {entity.updates.map(update => <li key={`${update.patch_id}-${update.field}`}>
          <span className="canon-backlog-ch">第 {update.chapter_number} 章</span>
          <span className="canon-backlog-field">{update.field}</span>
          <span className="canon-backlog-val">
            {update.old_value ?? '（原本没有值）'} → {update.new_value ?? '（清空）'}
          </span>
          {/* 已经在这一章了就不给跳转按钮：点了没反应比不画更糟（规格 18.5）。 */}
          {onOpenChapter !== undefined && update.chapter_id !== currentChapterId && <button
            type="button"
            className="btn small"
            onClick={() => onOpenChapter(update.chapter_id)}
            disabled={disabled}
          >去这一章</button>}
        </li>)}
      </ul>
    </article>)}
  </section>;
}

/**
 * 一条提案卡。
 *
 * 修改前 / 修改后并排是这一屏的核心：用户要判断的就是「这个变更对不对」，
 * 而那个判断需要同时看到两个值。此前它们挤在一行里用箭头连接，长值一换行
 * 就分不清哪个是旧的。
 */
function CanonChangeCard({
  proposal, conflict, checked, selectable, onToggle, onIntentional, onEditDraft, disabled,
}: {
  proposal: CanonChangeProposal;
  conflict: ConflictView | null;
  checked: boolean;
  selectable: boolean;
  onToggle: () => void;
  onIntentional: (conflict: ConflictView) => void;
  onEditDraft?: (() => void) | undefined;
  disabled: boolean;
}) {
  const conflicted = Boolean(proposal.conflict_id);
  const label = `${proposal.entity_label ?? KIND_LABEL[proposal.kind]} · ${proposal.attribute ?? '变更'}`;

  return <article className={`canon-card${conflicted ? ' is-conflict' : ''}`}>
    <div className="canon-card-h">
      <label className="canon-check">
        <input
          type="checkbox"
          checked={checked}
          /* 冲突项与已决项都不可勾。禁用而非隐藏——见文件头说明。 */
          disabled={disabled || !selectable}
          onChange={onToggle}
        />
        <span className="canon-who">{label}</span>
      </label>
      <span className="canon-kind">{KIND_LABEL[proposal.kind]}</span>
      <span className={`canon-status is-${proposal.status}`}>
        {STATUS_LABEL[proposal.status]}
      </span>
      {conflicted && <span className="canon-conflict-tag">
        冲突{conflict !== null ? ` · ${SEVERITY_LABEL[conflict.severity]}` : ''}
      </span>}
    </div>

    <div className="canon-card-b">
      <div className="canon-pair">
        <div className="canon-col">
          {/* 冲突项的「修改前」其实是 Canon 现值，措辞要区分开。 */}
          <span className="canon-col-label">{conflicted ? 'Canon 现值' : '修改前'}</span>
          <div className="canon-val is-before">{proposal.old_value ?? '（原本没有值）'}</div>
        </div>
        <div className="canon-col">
          <span className="canon-col-label">{conflicted ? '本章要写入' : '修改后'}</span>
          <div className="canon-val is-after">{proposal.new_value ?? '（清空）'}</div>
        </div>
      </div>

      {conflict !== null && <div className="canon-why">
        <span className="canon-col-label">冲突说明</span>
        {conflict.description}
        {conflict.resolution !== 'open' && <span className="canon-resolved">
          （已处理：{RESOLUTION_LABEL[conflict.resolution]}
          {conflict.resolution_reason !== null ? ` · ${conflict.resolution_reason}` : ''}）
        </span>}
      </div>}

      <p className="canon-src">
        来源：{proposal.source ?? '未提供'}
      </p>
    </div>

    {/*
      冲突项的三个出口（规格 18.4）。「查看」需要跳章节，暂无入口就不画；
      剩下两个是真能做的：标记为有意为之走后端，改正文回手稿。
    */}
    {conflict !== null && conflict.resolution === 'open' && <div className="canon-acts">
      <button type="button" onClick={() => onIntentional(conflict)} disabled={disabled}>
        标记为有意为之
      </button>
      {onEditDraft !== undefined && <button type="button" onClick={onEditDraft} disabled={disabled}>
        修改本章正文
      </button>}
    </div>}
  </article>;
}

/** 没有对应提案的孤立冲突。结构与提案卡一致，少了前后值那一对。 */
function ConflictCard({
  conflict, onIntentional, onEditDraft, disabled,
}: {
  conflict: ConflictView;
  onIntentional: () => void;
  onEditDraft?: (() => void) | undefined;
  disabled: boolean;
}) {
  return <article className="canon-card is-conflict">
    <div className="canon-card-h">
      <span className="canon-who">{conflict.conflict_type}</span>
      <span className="canon-conflict-tag">冲突 · {SEVERITY_LABEL[conflict.severity]}</span>
      <span className="canon-status">{RESOLUTION_LABEL[conflict.resolution]}</span>
    </div>
    <div className="canon-card-b">
      <div className="canon-why">
        <span className="canon-col-label">冲突说明</span>
        {conflict.description}
      </div>
      {conflict.resolution_reason !== null && <p className="canon-src">
        处理原因：{conflict.resolution_reason}
      </p>}
    </div>
    {conflict.resolution === 'open' && <div className="canon-acts">
      <button type="button" onClick={onIntentional} disabled={disabled}>标记为有意为之</button>
      {onEditDraft !== undefined && <button type="button" onClick={onEditDraft} disabled={disabled}>
        修改本章正文
      </button>}
    </div>}
  </article>;
}

/**
 * 这一条现在能不能勾。
 *
 * `status === 'candidate'` 排掉已决项，`!conflict_id` 排掉冲突项（后端**也可能**把
 * 冲突项标成 `selected_by_default: true`——以这里为准，不跟着错）。
 * 本章已提交时只剩记忆更新可勾：资产与事实事件只能随章提交写入。
 */
function isSelectable(item: CanonChangeProposal, prepared: PrepareCommitResponse | null): boolean {
  if (item.status !== 'candidate' || item.conflict_id) return false;
  if (prepared?.chapter_status === 'committed') return item.kind === 'memory_patch';
  return true;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败，请查看后端日志。';
}
