/**
 * 纸顶的 AI 工具栏。
 *
 * ## 三类命令视觉上分开
 *
 * 分组不是装饰。三类的形态完全不同（见 `aiCommands.ts` 那张表）：`job` 类要
 * 等几十秒并产出待确认的补丁，`insert` 类是本地即时插入，`panel` 类只是打开
 * 一个面板。混在一排等权按钮里，用户会以为点「插入设定」也要等模型。
 *
 * ## 受阻与禁用是两种东西
 *
 * - **禁用**：当前状态不满足（没选区、没进编辑态、已有任务在跑）。
 *   用户自己能解决，所以说清缺什么。
 * - **受阻**：功能还没通（续写、总结卡在 `jobs.job_type` 的 CHECK 约束上）。
 *   用户解决不了，所以要说清为什么还没有，并且**仍然可点**——点开是一段说明。
 *   一个点不动又不说原因的灰字，用户会当成功能坏了。
 *
 * 两者的文案与颜色都不一样。
 */

import { useState } from 'react';

import { MkScope } from '@/components/MkScope';

import {
  CURSOR_COMMANDS, LOCAL_COMMANDS, SELECTION_COMMANDS,
  commandBlocker, type AiCommand,
} from '@/features/manuscript/aiCommands';

interface Props {
  hasChapter: boolean;
  hasSelection: boolean;
  readOnly: boolean;
  running: boolean;
  /** 必需槽位未绑定的原因。null 表示已就绪。 */
  notReady: string | null;
  commandNotReady?: ((command: AiCommand) => string | null) | undefined;
  /** 执行一个 job 类命令。 */
  onRunJob: (command: AiCommand) => void;
  /** 插入类命令：打开选择器。 */
  onInsert: (command: AiCommand) => void;
  /** 面板类命令：打开对应面板。 */
  onOpenPanel: (command: AiCommand) => void;
  onGenerate?: (() => void) | undefined;
}

export function AiToolbar({
  hasChapter, hasSelection, readOnly, running, notReady, commandNotReady,
  onRunJob, onInsert, onOpenPanel, onGenerate,
}: Props) {
  /** 展开说明的那个受阻命令。一次只展开一个。 */
  const [explaining, setExplaining] = useState<string | null>(null);

  const state = { hasChapter, hasSelection, readOnly, running, notReady };

  /**
   * 一个命令按钮（设计稿 `.tool`）。
   *
   * 设计稿把整条工具栏平铺成一行，靠 `.toolbar-sep` 竖线分组，而不是
   * 三个带文字标签的组。原因看得出来：那三个标签（按光标 / 按选区 /
   * 不调模型）占的横向空间比按钮本身还多，而它们表达的信息已经由
   * 「按钮能不能点」传达了——没选区时选区类自然是灰的。
   */
  function renderTool(command: AiCommand) {
    const blocker = commandBlocker(command, { ...state, notReady: commandNotReady?.(command) ?? notReady });
    // 受阻仍可点（点开是说明）；仅状态不满足时才真禁用。
    const isBlocked = command.blocked !== undefined;
    return <button
      key={command.id}
      type="button"
      className={`tool ${isBlocked ? 'is-blocked' : ''}`}
      disabled={!isBlocked && blocker !== null}
      title={blocker ?? command.hint}
      aria-expanded={isBlocked ? explaining === command.id : undefined}
      onClick={() => {
        if (isBlocked) {
          setExplaining(current => (current === command.id ? null : command.id));
          return;
        }
        if (command.kind === 'insert') { onInsert(command); return; }
        if (command.kind === 'panel') { onOpenPanel(command); return; }
        onRunJob(command);
      }}
    >
      {command.label}
      {isBlocked && <span className="ai-tool-tag">未通</span>}
    </button>;
  }

  const explained = [...CURSOR_COMMANDS, ...SELECTION_COMMANDS, ...LOCAL_COMMANDS]
    .find(command => command.id === explaining);
  const readinessReasons = [...new Set([...CURSOR_COMMANDS, ...(hasSelection ? SELECTION_COMMANDS : [])]
    .map(command => commandNotReady?.(command)).filter((reason): reason is string => Boolean(reason)))];

  return <MkScope><div className="ed-toolbar" role="toolbar" aria-label="AI 工具栏">
    {onGenerate && <button type="button" className="tool" disabled={!hasChapter || readOnly || running}
      onClick={onGenerate}>生成本章</button>}
    {/* 光标类在前：续写是这一栏最常用的动作。 */}
    {CURSOR_COMMANDS.map(renderTool)}
    {hasSelection && SELECTION_COMMANDS.map(renderTool)}
    <span className="toolbar-sep" aria-hidden="true" />
    {LOCAL_COMMANDS.map(renderTool)}
    {readinessReasons.map(reason => <span key={reason} className="hint">{reason}</span>)}

    {/*
      未就绪时把「去哪配」放在工具栏最右（设计稿的 first 态就是这么画的）：
      一排灰按钮不说明原因，用户只会以为功能坏了。
    */}
    {notReady !== null && <>
      <span style={{ marginLeft: 'auto' }} />
      <span className="tag red">AI 功能不可用</span>
    </>}

    {/*
      受阻说明就地展开，不弹窗。
      弹窗会把它解释的那个按钮挡在后面，而用户需要同时看到两者。
    */}
    {explained?.blocked !== undefined && <p className="warning ai-tool-why">
      <strong>{explained.label}</strong>：{explained.blocked}
    </p>}
  </div></MkScope>;
}
