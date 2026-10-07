/**
 * 选中正文后浮出的操作条。
 *
 * ## 本轮改了什么，以及为什么
 *
 * 改版前这里四个按钮（改写 / 续写 / 评审 / 问一句）全都走 `onAsk` —— 把一句
 * 起手话塞进 AI 坞的输入框，经**对话**通路。而 `/api/selection/rewrite` 这个
 * 真正的改写端点前端零调用。
 *
 * 后果是「改写」这个词在界面上出现两次而通路不同：这里点它得到一句对话回复，
 * 工具栏点它得到一份待确认的补丁。同一个词、同一个动作、两种结果。
 *
 * 现在三个改写类动作（改写 / 扩写 / 润色）与工具栏共用同一张命令表
 * （`aiCommands.ts`），走同一条通路。「问一句」保留在对话通路上——它本来就是
 * 对话，不是对选区的编辑操作。
 *
 * 「续写」从这里去掉了：它的操作对象是**光标位置**而不是选中的文字，
 * 放在选区操作条上是个类别错误（选中一段再点续写，用户以为是「接着这段写」，
 * 而实际语义要么是替换选区要么是从选区末尾续，两种都没说清）。它在工具栏里。
 */

import {
  SELECTION_COMMANDS, commandBlocker, type AiCommand,
} from '@/features/manuscript/aiCommands';

interface Props {
  /** 执行一个选区命令（改写 / 扩写 / 润色）。走 AI 命令层。 */
  onRunCommand: (command: AiCommand) => void;
  /** 「问一句」：把选区连同一句起手话交给 AI 坞。走对话通路。 */
  onAsk: (intent: string) => void;
  /** 已有任务在跑。 */
  running: boolean;
  /** 必需槽位未绑定的原因。null 表示已就绪。 */
  notReady: string | null;
  commandNotReady?: ((command: AiCommand) => string | null) | undefined;
}

export function SelectionBar({ onRunCommand, onAsk, running, notReady, commandNotReady }: Props) {
  // 这个条只在有选区且可编辑时才渲染（调用方保证），所以这两项恒为真。
  const state = {
    hasChapter: true, hasSelection: true, readOnly: false, running, notReady,
  };

  return <div
    className="selection-bar"
    role="group"
    aria-label="选区操作"
    style={{ bottom: 'var(--s4)', left: '50%', transform: 'translateX(-50%)' }}
  >
    {SELECTION_COMMANDS.map(command => {
      const blocker = commandBlocker(command, { ...state, notReady: commandNotReady?.(command) ?? notReady });
      return <button
        key={command.id}
        type="button"
        disabled={blocker !== null}
        title={blocker ?? command.hint}
        onClick={() => onRunCommand(command)}
      >
        {command.label}
      </button>;
    })}

    {/*
      「问一句」与上面三个通路不同，所以用分隔线隔开并保持安静的样式。
      它不产生补丁、不改正文，只是带着这段文字去问一个问题。
    */}
    <span className="selection-bar-sep" aria-hidden="true" />
    <button
      type="button"
      className="btn-quiet"
      title="带着这段文字去问 AI 助手，不改正文"
      onClick={() => onAsk('ask')}
    >问一句</button>
  </div>;
}
