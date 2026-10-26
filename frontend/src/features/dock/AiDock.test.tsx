/**
 * AI 坞测试。
 *
 * ## 本文件为什么必须存在（自 StudioWorkspace.test.tsx 迁入）
 *
 * 「未经用户确认不得执行操作」（最高原则 12、17：对话与头脑风暴不能自动污染
 * 小说记忆）此前只写在 `features/studio/StudioWorkspace.test.tsx`。那个组件
 * 已经不在生产 UI 里——它的位置由 AI 坞接替——于是这条最不能松的门禁变成了
 * 假绿灯：断言一直通过，但它守的路径没人走，而真正在跑的那条**一条断言都没有**
 * （删除前 `features/dock/` 下只有 EditorialDock 与 LogDock 两个测试文件）。
 *
 * 同批迁过来的还有：发送失败后不吞输入、读取历史失败要说中文原因、
 * 建会话与删会话失败各自的提示。
 *
 * ## 门禁的形态变了，被守的东西没变
 *
 * StudioWorkspace 是两个按钮：先点「确认」，再点「执行」（确认前执行禁用）。
 * AI 坞合成一个「批准并继续」——用户点一次，客户端顺序调 confirmAction 再
 * executeAction。所以不能照抄「执行按钮是禁用的」那条断言，要改成守住等价的
 * 三件事：
 *
 *   1. 有待确认操作卡时，**渲染本身不会执行任何东西**；
 *   2. 批准时 confirmAction 一定在 executeAction 之前发生；
 *   3. 拒绝走 rejectAction，且绝不触发 executeAction。
 *
 * 第 2 条用调用顺序断言而不是「两个都被调过」：顺序颠倒时后端会先执行再记录
 * 确认，那正是这条原则要挡住的东西，而「都调过」验不出来。
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AiDock } from '@/features/dock/AiDock';
import { ChapterContextProvider } from '@/features/chapter/ChapterContextProvider';
import {
  cancelAgenticMessage, confirmAction, createSession, deleteSession, editAction, executeAction,
  listMessages, listSessions, rejectAction, sendMessageAgentic, streamMessage,
  structureMessage,
} from '@/services/chatClient';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { createAssistantTask, listAssistantTaskHistory } from '@/services/workspaceAssistantClient';
import { WorkspaceSteps } from '@/features/dock/WorkspaceSteps';
import type { AgenticMessageResponse, ChatMessage, MessageSendResponse } from '@/types/chat';
import type { ProviderType, ReadinessReport } from '@/types/models';
import type { SettingsFocus } from '@/types/ui';

vi.mock('@/services/chatClient', () => ({
  cancelAgenticMessage: vi.fn(async () => ({ status: 'cancelling' })),
  confirmAction: vi.fn(async () => ({ ok: true })),
  createSession: vi.fn(),
  deleteSession: vi.fn(async () => ({ ok: true })),
  executeAction: vi.fn(async () => ({ status: 'completed', error: null })),
  editAction: vi.fn(async () => ({ ok: true, status: 'pending' })),
  listMessages: vi.fn(async () => []),
  listSessions: vi.fn(async () => [
    { session_id: 's1', project_id: 'p1', mode: 'chat', created_at: '2026-08-21T10:00:00' },
  ]),
  rejectAction: vi.fn(async () => ({ ok: true })),
  sendMessage: vi.fn(),
  sendMessageAgentic: vi.fn(),
  streamMessage: vi.fn(),
  structureMessage: vi.fn(async () => ({
    message_id: 'm-structured', content: '已整理为待确认的设定提案。', cards: [],
  })),
}));

vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(async () => chapterContextStub()),
}));

vi.mock('@/services/workspaceAssistantClient', () => ({
  listAssistantTasks: vi.fn(async () => []),
  listAssistantTaskHistory: vi.fn(async () => ({ items: [], next_cursor: null })),
  getAssistantTask: vi.fn(),
  createAssistantTask: vi.fn(async () => ({ task_id: 'task-one', session_id: 's1', status: 'running', revision: 1 })),
  controlAssistantTask: vi.fn(), reviseAssistantTask: vi.fn(),
}));

// 执行记录的轮询与审批由 WorkspaceSteps.test 独立覆盖。
vi.mock('@/features/dock/WorkspaceSteps', () => ({ WorkspaceSteps: vi.fn(() => null), WorkspaceAttachment: () => null }));

const READY: ReadinessReport = {
  ready: true, unbound_required_slots: [], unbound_optional_slots: [],
  blocked_features: [], degraded_features: [], provider_issues: [],
};

//: 标注类型而不是让它自行推断：不标的话 `clarifying_question: null` 会被
//: 推成 `null` 类型，测试里 `{ ...SENT, clarifying_question: '…' }` 就编译不过。
//: 标上还多一层好处 —— 这个字面量得对得上真实响应结构，字段改了这里会红。
const SENT: MessageSendResponse = {
  message_id: 'm1', intent: 'casual_chat', confidence: 1, content: '',
  cards: [], needs_clarification: false, clarifying_question: null,
};

/**
 * 助手模式的默认响应：正常收敛、没查任何东西。
 *
 * 标类型的理由与 `SENT` 相同：字段改了这里会红，而不是让测试用一份过期的
 * 形状继续通过。
 */
const AGENTIC_SENT: AgenticMessageResponse = {
  message_id: 'm1', content: '', cards: [], stop_reason: 'answered',
  pending_question: null, pending_options: [], rounds: 1, tools_used: [],
};

/**
 * 关掉助手模式，让这个用例走流式那条路。
 *
 * ## 为什么需要这个开关而不是把助手模式默认关掉
 *
 * 助手模式是默认路径（AI 自己查设定，那是这个功能存在的理由）。默认关掉
 * 会让绝大多数测试覆盖的是用户实际走不到的那条路 —— 而那正是本仓库
 * 「假绿灯」那类问题的形状（见本文件开头关于 StudioWorkspace 的说明）。
 *
 * 所以默认测助手模式，只有真正在测流式行为的用例显式切回去。
 */
async function disableAgenticMode(
  user: ReturnType<typeof userEvent.setup>,
): Promise<void> {
  await user.click(screen.getByRole('button', { name: '更多操作' }));
  await user.click(
    await screen.findByRole('button', { name: /关闭助手模式/ }),
  );
}

/** 一条带待确认操作卡的 assistant 消息。 */
const WITH_CARD: ChatMessage[] = [
  { message_id: 'u1', role: 'user', content: '把这条设定存下来', cards: [] },
  {
    message_id: 'm1', role: 'assistant', content: '好，我拟了一条。',
    cards: [{ card_type: 'save_as_plan', title: '保存方案', note: '写入计划层', request_id: 'request-1' }],
  },
];

/**
 * 门禁用例要改 readiness / consented / providerType，选区用例要改 selection，
 * 所以这四项可覆写。
 *
 * `selection` 默认 null，与 `hasSelection={false}` 保持一致：两者不一致
 * （说有选区却给不出偏移）在真实调用里造不出来，测试里也不该造得出来。
 */
it('助手模型入口直接打开模型路由页', async () => {
  const openSettings = vi.fn();
  renderDock({ onOpenSettings: openSettings });
  await userEvent.setup().click(screen.getByRole('button', { name: '更多操作' }));
  await userEvent.setup().click(screen.getByRole('button', { name: '配置助手模型' }));
  expect(openSettings).toHaveBeenCalledWith('assignment');
});

function renderDock(overrides: {
  readiness?: ReadinessReport | null;
  consented?: boolean;
  providerType?: ProviderType | null;
  selection?: { start: number; end: number; text?: string; chapterId?: string } | null;
  onOpenWizard?: (chapterId: string) => void;
  onOpenCharacters?: (assetId: string | null) => void;
  /*
    与生产签名一致地收落点。写成 `() => void` 也能编译（少参数可赋值给
    多参数），但那样这个 helper 就在对契约撒谎：`toHaveBeenCalledWith('consent')`
    要断言的正是这个参数，类型上却看不出它存在。
  */
  onOpenSettings?: (focus: SettingsFocus | null) => void;
} = {}) {
  const selection = overrides.selection ?? null;
  const onOpenSettings = overrides.onOpenSettings ?? vi.fn();
  return render(
    <ChapterContextProvider chapterId="chapter-1" onChapterIdChange={vi.fn()}>
      <AiDock
        projectId="p1"
        readiness={overrides.readiness === undefined ? READY : overrides.readiness}
        consented={overrides.consented ?? true}
        providerType={overrides.providerType === undefined ? 'local' : overrides.providerType}
        hasSelection={selection !== null}
        selection={selection}
        seed={null}
        onSeedConsumed={vi.fn()}
        onPendingCountChange={vi.fn()}
        onOpenSettings={onOpenSettings}
        onOpenContext={vi.fn()}
        onOpenWizard={overrides.onOpenWizard ?? vi.fn()}
        onOpenCharacters={overrides.onOpenCharacters ?? vi.fn()}
      />
    </ChapterContextProvider>,
  );
}

/**
 * 选中会话列表里那一条。会话是异步来的，要等它出现。
 *
 * 按时间戳匹配而不是按「会话」二字：坞头部那个「新建会话」按钮也含这两个字，
 * 用 /会话/ 会点到它，于是走进 createSession 那条分支，测的就不是这里要测的
 * 东西了（实测症状是 sessions 里混进一个 undefined 然后整棵树崩）。
 */
async function openSession(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '历史会话' }));
  await user.click(await screen.findByRole('button', { name: /08\/21 10:00/ }));
  await waitFor(() => expect(screen.queryByText('正在读取会话…')).toBeNull());
}

async function send(user: ReturnType<typeof userEvent.setup>, content: string) {
  await user.type(screen.getByLabelText('输入消息'), content);
  await user.click(screen.getByRole('button', { name: '发送' }));
}

/**
 * 让 `streamMessage` 按真实顺序回调：先若干 `delta`，最后一个 `done`。
 *
 * 真实实现是「一次请求里边生成边推」，`done` 的载荷与旧 `sendMessage` 的
 * 响应同构。所以这些用例的期望值没变，只是抵达方式变了。
 */
function mockStream(
  result: typeof SENT = SENT,
  deltas: string[] = [],
): void {
  vi.mocked(streamMessage).mockImplementation(
    async (_sessionId, _content, _tags, onEvent) => {
      for (const text of deltas) onEvent({ type: 'delta', text });
      onEvent({ type: 'done', result });
    },
  );
}

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  // 保持既有讨论模式用例的范围；新的默认执行模式单独验收。
  sessionStorage.setItem('novel-os:chat-draft:p1', JSON.stringify({ content: '', tags: [], intent: 'answer' }));
  vi.clearAllMocks();
  vi.mocked(listMessages).mockResolvedValue([]);
  vi.mocked(listAssistantTaskHistory).mockResolvedValue({ items: [], next_cursor: null });
  mockStream();
  /*
   * 助手模式是默认路径，所以它的桩必须在这里给。
   *
   * 不给的话每个不显式关掉助手模式的用例都会拿到 undefined 然后在
   * `result.tools_used.length` 那一行崩 —— 报错指向 AiDock 内部，
   * 而真正的原因在 mock 清单上。与上面 createSession 那段同一理由。
   */
  vi.mocked(sendMessageAgentic).mockResolvedValue(AGENTIC_SENT as never);
  /*
   * createSession 也给一个完整对象，即使这几条用例都不该走到它。
   *
   * 让它返回 undefined 的代价是：真走到了那条分支时，症状是 sessions 里混进
   * 一个 undefined 然后整棵树在渲染期崩掉——报错指向 AiDock 内部某一行，
   * 而真正的原因在测试的选择器上。给个真值，走错分支时失败信息会指向
   * 「断言不成立」而不是「组件炸了」。
   */
  vi.mocked(createSession).mockResolvedValue({
    session_id: 's-new', project_id: 'p1', mode: 'chat', created_at: '2026-08-21T11:00:00',
  } as never);
  vi.mocked(confirmAction).mockResolvedValue({ ok: true } as never);
  vi.mocked(executeAction).mockResolvedValue(
    { status: 'completed', error: null } as never,
  );
  vi.mocked(rejectAction).mockResolvedValue({ ok: true } as never);
  vi.mocked(deleteSession).mockResolvedValue({ ok: true } as never);
  vi.mocked(listSessions).mockResolvedValue([
    { session_id: 's1', project_id: 'p1', mode: 'chat', created_at: '2026-08-21T10:00:00' },
  ] as never);
});

it('新输入默认执行任务，并携带执行权限', async () => {
  sessionStorage.clear();
  const user = userEvent.setup();
  renderDock();
  await openSession(user);
  await send(user, '创建下一章并打开');
  expect(createAssistantTask).toHaveBeenCalledWith('s1', expect.any(String), '创建下一章并打开', expect.any(Array), expect.any(Object));
  expect(sendMessageAgentic).not.toHaveBeenCalled();
});

it('等待候选审批时继续跟进后台步骤，输入框仍可使用', async () => {
  vi.mocked(listAssistantTaskHistory).mockResolvedValue({ items: [{
    task_id: 'waiting-candidates', session_id: 's1', status: 'awaiting_user', revision: 1,
    original_request: '从附件整理候选，批准后打开设定库', message: '等待候选批准',
    final_message_id: null, usage: { calls: 2 }, budget: { max_calls: 20 }, waiting_kind: 'proposal',
  }], next_cursor: null });
  renderDock();
  await openSession(userEvent.setup());
  await screen.findByText('等待候选批准');
  const props = vi.mocked(WorkspaceSteps).mock.calls.at(-1)?.[0];
  expect(props).toMatchObject({ taskId: 'waiting-candidates', running: false, followTask: true });
  expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).disabled).toBe(false);
});

describe('带卡片的回复，正文不能被藏起来', () => {
  it('回复正文与操作卡同时渲染', async () => {
    /*
     * 原先的渲染条件是 `cards.length === 0`——有卡片就不画正文。
     *
     * 那在「讨论剧情」还只回一句「要围绕这个话题生成几个剧情方向吗？」的时候
     * 说得通：那句话跟卡片标题重复。但后端迁移 019 起讨论会回实质意见
     * （讨论是只读的，不该被确认闸门挡住，规格 4.2），继续藏就等于
     * 用户问「这一章的冲突怎么写」、界面上只给他一个按钮。
     */
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);

    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());
    expect(screen.getByText('好，我拟了一条。')).toBeTruthy();
  });

  it('卡片没有 note 时不重复回复正文', async () => {
    /*
     * 卡片 body 原先在缺 note 时回落到 `message.content`。正文一旦改成
     * 始终渲染，那个回落就变成同一段话在气泡里出现两次。
     */
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u1', role: 'user', content: '这一章冲突怎么写', cards: [] },
      {
        message_id: 'm1', role: 'assistant', content: '有三个方向可以走。',
        cards: [{
          card_type: 'generate_plot_options', title: '生成剧情方案',
          note: null, request_id: 'request-9',
        }],
      },
    ] as never);
    renderDock();
    await openSession(user);

    await waitFor(() => expect(screen.getByText('生成剧情方案')).toBeTruthy());
    expect(screen.getAllByText('有三个方向可以走。')).toHaveLength(1);
  });
});

describe('把 AI 回复整理成设定', () => {
  /*
   * 这个入口不是「直接保存」。点击后只生成待确认的整理卡；用户仍需批准
   * 卡片，再在设定库批准 candidate。这里要守的是「入口确实调用了新 API 并
   * 以历史回读替换界面」，否则容易出现 UI 看似成功、刷新就丢产物的假象。
   */
  const DISCUSSION: ChatMessage[] = [
    { message_id: 'u-ask', role: 'user', content: '给我想一个反派', cards: [] },
    { message_id: 'a-reply', role: 'assistant', content: '他出身于没落的旧贵族。', cards: [] },
  ];

  it('只给有正文的 AI 回复显示整理入口', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(DISCUSSION as never);
    renderDock();
    await openSession(user);

    await waitFor(() => expect(screen.getByText('他出身于没落的旧贵族。')).toBeTruthy());
    expect(screen.getAllByRole('button', { name: '整理为设定' })).toHaveLength(1);
  });

  it('点击后请求整理，并重新读取持久化历史', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(DISCUSSION as never);
    renderDock();
    await openSession(user);

    const button = await screen.findByRole('button', { name: '整理为设定' });
    vi.mocked(listMessages).mockClear();
    await user.click(button);

    await waitFor(() => {
      expect(structureMessage).toHaveBeenCalledWith('a-reply');
      expect(listMessages).toHaveBeenCalledWith('s1');
    });
    expect(screen.getByText('已整理为待确认的设定提案。')).toBeTruthy();
  });
});

describe('跳向导的卡按 card_type 分派', () => {
  /*
   * 这一组补的是一处「测试全绿而功能不存在」的缺口。
   *
   * 后端一直在下发 `open_chapter_wizard`，前端 `card_type` 却只出现在类型
   * 声明里、没有一处分派。那张卡混在提案里渲染，两个钮都是灰的（它没有
   * request_id，`CARD_TO_ACTION` 里映射 `None`），于是用户在对话里说
   * 「生成第 5 章」之后哪儿也去不了。
   *
   * 后端契约测试是绿的（断言这张卡不需确认，确实不需要），前端组件测试也是
   * 绿的（没人渲染过这张卡）。两边都对，中间没接上。
   */
  const WIZARD_CARD = [
    { message_id: 'u2', role: 'user', content: '生成第 5 章', cards: [] },
    {
      message_id: 'm2', role: 'assistant', content: '准备创作第 5 章《雨夜》。',
      cards: [{
        card_type: 'open_chapter_wizard', title: '进入章节生成向导',
        chapter_id: 'chapter-5',
      }],
    },
  ];

  it('点了就带着章号打开向导', async () => {
    const user = userEvent.setup();
    const onOpenWizard = vi.fn();
    vi.mocked(listMessages).mockResolvedValue(WIZARD_CARD as never);
    renderDock({ onOpenWizard });
    await openSession(user);

    const jump = await waitFor(() => screen.getByRole('button', { name: '进入章节生成向导' }));
    expect((jump as HTMLButtonElement).disabled).toBe(false);
    await user.click(jump);

    // 章号解析出来的那一章，而不是当前打开的 chapter-1。
    expect(onOpenWizard).toHaveBeenCalledWith('chapter-5');
  });

  it('不渲染接受/拒绝——跳转没有可拒绝的一半', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(WIZARD_CARD as never);
    renderDock();
    await openSession(user);

    await waitFor(() => expect(screen.getByRole('button', { name: '进入章节生成向导' })).toBeTruthy());
    expect(screen.queryByRole('button', { name: '接受' })).toBeNull();
    expect(screen.queryByRole('button', { name: '拒绝' })).toBeNull();
  });

  it('查看人物的卡把 target_id 一起交出去', async () => {
    /*
     * 这张卡一直有生产者（查人物时下发前 5 张），也一直没有分派——
     * 与向导卡是同一个洞。
     *
     * 卡片里的 target_id 必须传下去：只跳分类的话用户还得自己在几十条里
     * 找那个角色，而卡片明明已经知道是哪一条。
     */
    const user = userEvent.setup();
    const onOpenCharacters = vi.fn();
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u4', role: 'user', content: '角色A 现在怎么样', cards: [] },
      {
        message_id: 'm4', role: 'assistant', content: '她还在城外。',
        cards: [{
          card_type: 'view_character', title: '查看 角色A',
          target_id: 'char-1',
        }],
      },
    ] as never);
    renderDock({ onOpenCharacters });
    await openSession(user);

    const jump = await waitFor(() => screen.getByRole('button', { name: '查看 角色A' }));
    // 缺 target_id 也能用（落到分类），所以这个钮永远可点。
    expect((jump as HTMLButtonElement).disabled).toBe(false);
    await user.click(jump);
    expect(onOpenCharacters).toHaveBeenCalledWith('char-1');
  });

  it('旧消息缺 target_id 时仍可点，只是落到角色分类', async () => {
    /*
      卡片契约要求 target_id 非空（min_length=1），所以这只会出现在极旧的
      历史消息上。那种情况下跳到角色列表仍然有用——不像向导卡，没有章号
      就真的无事可做。
    */
    const user = userEvent.setup();
    const onOpenCharacters = vi.fn();
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u5', role: 'user', content: '角色A 呢', cards: [] },
      {
        message_id: 'm5', role: 'assistant', content: '在城外。',
        cards: [{ card_type: 'view_character', title: '查看 角色A' }],
      },
    ] as never);
    renderDock({ onOpenCharacters });
    await openSession(user);

    const jump = await waitFor(() => screen.getByRole('button', { name: '查看 角色A' }));
    expect((jump as HTMLButtonElement).disabled).toBe(false);
    await user.click(jump);
    expect(onOpenCharacters).toHaveBeenCalledWith(null);
  });

  it('旧消息缺 chapter_id 时置灰并说明原因', async () => {
    /*
     * 改动之前落库的卡 payload 是 `{}`。对它们置灰，而不是渲染一个
     * 点了没反应的钮——后者正是这次要修掉的那种现象。
     */
    const user = userEvent.setup();
    const onOpenWizard = vi.fn();
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u3', role: 'user', content: '开始写', cards: [] },
      {
        message_id: 'm3', role: 'assistant', content: '准备进入章节生成流程。',
        cards: [{ card_type: 'open_chapter_wizard', title: '进入章节生成向导' }],
      },
    ] as never);
    renderDock({ onOpenWizard });
    await openSession(user);

    const jump = await waitFor(() => screen.getByRole('button', { name: '进入章节生成向导' }));
    expect((jump as HTMLButtonElement).disabled).toBe(true);
    expect(jump.getAttribute('title')).toContain('第几章');
    await user.click(jump);
    expect(onOpenWizard).not.toHaveBeenCalled();
  });
});

describe('未经确认不得执行操作（原则 12、17）', () => {
  it('渲染出待确认操作卡本身不执行任何东西', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);

    // 先确认卡真的画出来了，否则下面那条「没有执行」等于空转。
    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());
    /*
     * 「等你拍板」当前渲染两次：RunStep 的步骤头一次，ProposalCard 的卡头
     * 一次。用 getAllByText 是为了让这条断言只回答「待确认标记在不在」，
     * 不去锁重复次数——那是布局问题，值不值得留两个标记应该由看到界面的人
     * 决定，不该由这里一个 getByText 顺手判死。
     */
    expect(screen.getAllByText('等你拍板').length).toBeGreaterThan(0);

    expect(executeAction).not.toHaveBeenCalled();
    expect(confirmAction).not.toHaveBeenCalled();
  });

  it('批准时 confirmAction 一定发生在 executeAction 之前', async () => {
    const user = userEvent.setup();
    const order: string[] = [];
    vi.mocked(confirmAction).mockImplementation(async () => {
      order.push('confirm');
      return { ok: true } as never;
    });
    vi.mocked(executeAction).mockImplementation(async () => {
      order.push('execute');
      return { status: 'completed', error: null } as never;
    });
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);
    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());

    await user.click(screen.getByRole('button', { name: '批准并继续' }));

    /*
     * 顺序断言，不是「两个都调过」。
     *
     * 颠倒过来的话后端会先执行再记录确认——写入已经发生了，确认只是事后
     * 补一笔。那正是这条原则要挡住的东西，而「都调过」验不出来。
     */
    await waitFor(() => expect(order).toEqual(['confirm', 'execute']));
    expect(confirmAction).toHaveBeenCalledWith('request-1');
    expect(executeAction).toHaveBeenCalledWith('request-1');
  });

  it('拒绝走 rejectAction，绝不触发 executeAction', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);
    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());

    await user.click(screen.getByRole('button', { name: '拒绝' }));

    await waitFor(() => expect(rejectAction).toHaveBeenCalledWith('request-1'));
    expect(executeAction).not.toHaveBeenCalled();
    expect(confirmAction).not.toHaveBeenCalled();
    expect(screen.getByText('已拒绝该操作。')).toBeTruthy();
  });

  it('执行失败时说出后端给的原因，不显示成已执行', async () => {
    const user = userEvent.setup();
    vi.mocked(executeAction).mockResolvedValue(
      { status: 'failed', error: '写入被红线规则拦下。' } as never,
    );
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);
    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());

    await user.click(screen.getByRole('button', { name: '批准并继续' }));

    expect(await screen.findByText('写入被红线规则拦下。')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toBe('写入被红线规则拦下。');
    expect(screen.getByRole('button', { name: '重试执行' })).toBeTruthy();
    expect(screen.queryByText('操作已执行。')).toBeNull();
  });
});

/**
 * 失败路径的四条。同样自 StudioWorkspace.test.tsx 迁入。
 *
 * 第一条在迁移时**红了**，查出的是生产路径上的真实缺陷：`Composer.submit()`
 * 调完 `onSend` 立刻清空输入框，而 `onSend` 当时的签名是 `=> void`，
 * 同步返回——清空发生在网络请求有结果之前。于是发送失败时用户看到一句红字
 * 加一个空的输入框，刚打的话没了。已把 `onSend` 改成返回
 * `Promise<boolean>`，清空由「已送达」触发。
 */
describe('失败路径不吞信息', () => {
  it('发送失败后输入内容留在框里，并显示中文原因', async () => {
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockRejectedValue(
      new Error('调用后端接口失败：HTTP 503'),
    );
    renderDock();
    await openSession(user);

    await send(user, '这句话不能丢');

    expect(await screen.findByText('调用后端接口失败：HTTP 503')).toBeTruthy();
    // 断言落在输入框的值上，不是「有没有报错」——报错时把字弄丢了也会通过。
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value)
      .toBe('这句话不能丢');
  });

  it('助手模式关掉后，流式路径的失败同样不吞输入', async () => {
    /*
      两条路各测一次，而不是只测默认那条。

      判据是「这两条路都在生产里可达」：助手模式有开关，关掉之后走的是
      流式。只测一条会让另一条的失败处理无人验证 —— 而它们的实现是分开的
      （`submitAgentic` 与 `submit` 各有自己的 catch）。
    */
    const user = userEvent.setup();
    vi.mocked(streamMessage).mockRejectedValue(new Error('流式也炸了'));
    renderDock();
    await openSession(user);
    await disableAgenticMode(user);

    await send(user, '这句话也不能丢');

    expect(await screen.findByText('流式也炸了')).toBeTruthy();
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value)
      .toBe('这句话也不能丢');
  });

  it('发送成功后才清空输入框', async () => {
    const user = userEvent.setup();
    renderDock();
    await openSession(user);

    await send(user, '正常发送');

    await waitFor(() => expect(
      (screen.getByLabelText('输入消息') as HTMLTextAreaElement).value,
    ).toBe(''));
    expect(sendMessageAgentic).toHaveBeenCalled();
  });

  it('后端反问时仍清空输入框：那条消息已经送达', async () => {
    const user = userEvent.setup();
    mockStream({
      ...SENT, needs_clarification: true, clarifying_question: '你指的是哪一章？',
    });
    renderDock();
    await openSession(user);
    // 反问是意图分发那条路的行为（`needs_clarification`），助手模式下
    // 对应的是 `ask_user` 工具，形状不同。所以这一条要显式走流式。
    await disableAgenticMode(user);

    await send(user, '改一下那段');

    expect(await screen.findByText('你指的是哪一章？')).toBeTruthy();
    /*
     * 这一条守的是「清空」的判据不能退化成「有没有出错」。
     *
     * 反问不是失败：消息已经进了后端，它要的是下一句回答。此时把原文留在
     * 框里，用户要么重发一遍同样的话，要么得先手动清掉才能回答——两种都比
     * 清空更糟。反过来，若有人把这里改成「凡是没走到 succeeded 就保留」，
     * 这条会红。
     */
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('');
    expect(screen.getByText(/不会自动执行任何操作卡/)).toBeTruthy();
  });

  it('读取历史失败时说中文原因，不伪造成空会话', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockRejectedValue(new Error('读取会话消息失败。'));
    renderDock();
    await openSession(user);

    expect(await screen.findByText('读取会话消息失败。')).toBeTruthy();
  });

  it('建会话失败时显示中文原因', async () => {
    const user = userEvent.setup();
    vi.mocked(createSession).mockRejectedValue(new Error('创建会话失败：后端不可用'));
    renderDock();

    await user.click(screen.getByRole('button', { name: '新建会话' }));

    expect(await screen.findByText('创建会话失败：后端不可用')).toBeTruthy();
  });

  it('删会话失败时保留会话并显示中文原因', async () => {
    const user = userEvent.setup();
    // 删除是破坏性动作，走 window.confirm。这里直接放行，测的是失败之后。
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.mocked(deleteSession).mockRejectedValue(new Error('删除会话失败：后端不可用'));
    renderDock();
    await openSession(user);

    await user.click(screen.getByLabelText('更多操作'));
    await user.click(screen.getByRole('button', { name: '删除这个会话' }));

    expect(await screen.findByText('删除会话失败：后端不可用')).toBeTruthy();
    // 会话没被删掉，列表里那一条还在。
    await user.click(screen.getByRole('button', { name: '历史会话' }));
    expect(screen.getByRole('button', { name: /08\/21 10:00/ })).toBeTruthy();
    confirmSpy.mockRestore();
  });
});

/**
 * 回复不得重复渲染。
 *
 * ## 这条守的是一个真发生过的缺陷
 *
 * `docs/history/final-product-audit.md` 的 P0-1：AI Studio 每条回复与每张操作卡在界面上
 * 各显示两次，操作卡出现两个相同 `request_id` 的按钮。根因是后端
 * `GET /api/chat/sessions/{id}/stream` 是对**已持久化**的最后一条 assistant 消息
 * 的重放，而前端先 `listMessages()` 取到了它，又追加一个流式气泡把同样内容累加一遍。
 *
 * 修复口径是「以服务端持久化历史为唯一来源」：`submit()` 拿到结果后必须
 * `setMessages(await listMessages(...))` **整体替换**，不能 append。
 *
 * ## 为什么要单独一条断言
 *
 * 那次修复的守卫断言写在 `features/studio/StudioWorkspace.test.tsx` 里，而那个
 * 组件已被 AI 坞取代、文件随之删除——修复思路在重构中保住了，**守卫却没跟过来**。
 * 于是这个缺陷现在没有任何测试拦着：谁在 `submit()` 里把 setMessages 改成
 * `current => [...current, ...]`，界面立刻回到「每条回复显示两遍」，而全套测试照绿。
 *
 * ## 为什么显式数 1，不用 getByText
 *
 * `getByText` 在命中多个时抛的是「找到多个元素」，读起来像选择器写错了；
 * 而这里多出来的那一个正是产品缺陷本身。显式断言 `length === 1` 能让失败信息
 * 直接指向真因。
 */
describe('回复不重复渲染（审计 P0-1 回归守卫）', () => {
  it('带操作卡的回复：卡与「批准并继续」各只出现一次', async () => {
    const user = userEvent.setup();
    /*
     * 关键设定：流走完（done）之后，listMessages 返回的历史里**已经含**那条
     * assistant 回复（真实后端就是这样——回复先落库，再被读回来）。
     * 所以正确实现是整体替换；一旦改成 append，同一条就会渲染两次。
     */
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD as never);
    renderDock();
    await openSession(user);
    await waitFor(() => expect(screen.getByText('保存方案')).toBeTruthy());

    await send(user, '把这条设定存下来');

    /*
     * 卡标题与卡体各一次。注意带卡的消息**不渲染** message.content——
     * 卡体取自 `card.note ?? message.content`（AiDock.tsx:359），
     * 所以这里断言的是 note 而不是那句「好，我拟了一条。」。
     */
    await waitFor(() => expect(screen.getAllByText('保存方案')).toHaveLength(1));
    expect(screen.getAllByText('写入计划层')).toHaveLength(1);
    /*
     * 「批准并继续」只出现一次。这一条比卡体那条更要紧：重复的卡意味着两个
     * 携带相同 request_id 的按钮，用户点第二个会对同一个提案再执行一次。
     */
    expect(screen.getAllByRole('button', { name: '批准并继续' })).toHaveLength(1);
    // 用户那条也不该被复制。
    expect(screen.getAllByText('把这条设定存下来')).toHaveLength(1);
  });

  it('无卡的纯文本回复：正文只出现一次', async () => {
    const user = userEvent.setup();
    /* 没有卡时走 AiDock.tsx:377 那条分支，正文才会被渲染出来。 */
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u9', role: 'user', content: '这一章节奏如何', cards: [] },
      { message_id: 'm9', role: 'assistant', content: '前半段偏慢，建议把冲突提前。', cards: [] },
    ] as never);
    renderDock();
    await openSession(user);

    await send(user, '这一章节奏如何');

    await waitFor(() => {
      expect(screen.getAllByText('前半段偏慢，建议把冲突提前。')).toHaveLength(1);
    });
    expect(screen.getAllByText('这一章节奏如何')).toHaveLength(1);
  });

  it('流式增量不得残留：done 之后正文仍只出现一次', async () => {
    const user = userEvent.setup();
    /*
     * 这一条是 P0-1 在流式下的形状，也是它最容易复发的地方。
     *
     * 流式必然要有一个「正在生成」的临时气泡，而落库后同一段文字又会从
     * `listMessages()` 回来。把攒下来的增量写进 `messages`（或者忘了清空
     * 那个临时状态），屏幕上立刻是同一段话两遍 —— 与当初 SSE 重播导致的
     * 缺陷一模一样。
     */
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u8', role: 'user', content: '写一句开头', cards: [] },
      { message_id: 'm8', role: 'assistant', content: '春风又绿江南岸。', cards: [] },
    ] as never);
    //: 增量拼起来正好等于最终落库的那段话，也就是最容易重复的情形。
    mockStream(SENT, ['春风', '又绿', '江南岸。']);
    renderDock();
    await openSession(user);

    await send(user, '写一句开头');

    await waitFor(() => {
      expect(screen.getAllByText('春风又绿江南岸。')).toHaveLength(1);
    });
  });

  it('生成中断时不留下半截回复', async () => {
    const user = userEvent.setup();
    /*
     * 后端在 error 时不落 assistant 消息，所以历史里只有用户那条。前端
     * 必须把临时气泡也丢掉 —— 留着它等于在界面上凭空造出一条后端没有的
     * 回复，用户刷新一下它就消失了。
     */
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u7', role: 'user', content: '接着写', cards: [] },
    ] as never);
    vi.mocked(streamMessage).mockImplementation(
      async (_sessionId, _content, _tags, onEvent) => {
        onEvent({ type: 'delta', text: '刚说到一半' });
        onEvent({ type: 'error', error: '生成中断，这一轮没有存入历史。' });
      },
    );
    renderDock();
    await openSession(user);
    // 这条测的是流式临时气泡的清理，必须走流式那条路。
    await disableAgenticMode(user);

    await send(user, '接着写');

    expect(await screen.findByText(/没有存入历史/)).toBeTruthy();
    expect(screen.queryByText('刚说到一半')).toBeNull();
    //: 失败时输入内容要留在框里，用户不必重打一遍。
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value)
      .toBe('接着写');
  });
});

/**
 * 未就绪门禁（规格 18.5、3.2；交付纪律「不得静默失败或回退到任何内置模型」）。
 *
 * ## 为什么补这一组
 *
 * AI 坞是**主要**的 AI 入口——它的门禁是全项目最常被触发的那一道。而在这组
 * 之前，本文件所有用例都用 `READY`：门禁代码一行都没被执行过。向导、手稿
 * 工具栏、Phase8、首页各自都有门禁断言，唯独走量最大的这条没有。
 *
 * ## 断言落在「有没有产生调用」上，不落在「按钮禁没禁用」上
 *
 * 禁用态只是三层里最外面一层（另两层是 `Composer.submit()` 的早退与
 * `AiDock.submit()` 的最后一道判断）。只断言 `disabled` 的话，谁把禁用条件
 * 写错、但另两层还在，测试会红——而产品没坏；反过来，谁把 CSS 层的禁用留着
 * 却拆掉逻辑层，测试照绿——而产品坏了。所以每条都补一句
 * `expect(streamMessage).not.toHaveBeenCalled()`。
 *
 * `createSession` 那句断言钉的是 `AiDock.submit()` 里的**顺序**：门禁判断
 * 必须在建会话之前。原先反了，被拦下时不发请求但会话已经建出来了，
 * 用户在未绑定槽位状态下每按一次发送，库里多一条空会话。
 */
describe('未就绪不得发起 AI 工作（规格 18.5）', () => {
  const NOT_READY: ReadinessReport = {
    ready: false,
    unbound_required_slots: ['creative_longform', 'review_reasoning'],
    unbound_optional_slots: [],
    blocked_features: [], degraded_features: [], provider_issues: [],
  };

  /** 用户能碰到的三个发起点全试一遍：起手示例、发送按钮、Ctrl+Enter。 */
  async function tryEveryEntry(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: '帮我想这一章的冲突' }));
    await user.type(screen.getByLabelText('输入消息'), '硬发一句');
    await user.click(screen.getByRole('button', { name: '发送' }));
    await user.keyboard('{Control>}{Enter}{/Control}');
  }

  it('正文与审稿槽位未配置不阻断独立对话', async () => {
    const user = userEvent.setup();
    renderDock({ readiness: NOT_READY });
    const action = screen.getByRole('button', { name: '帮我想这一章的冲突' });
    expect(action.hasAttribute('disabled')).toBe(false);
    expect(screen.queryByText(/需要先绑定必需槽位/)).toBeNull();
    await user.click(action);
    await waitFor(() => expect(createSession).toHaveBeenCalled());
  });

  it('全局就绪状态未返回时也由后端检查对话实际需要的模型', () => {
    renderDock({ readiness: null });
    expect(screen.getByRole('button', { name: '帮我想这一章的冲突' }).hasAttribute('disabled')).toBe(false);
    expect(screen.queryByText(/需要先绑定必需槽位/)).toBeNull();
  });

  it('云端模型未同意传输告知：拦下并说明是同意问题，不谎报成未绑定', async () => {
    const user = userEvent.setup();
    renderDock({ providerType: 'anthropic', consented: false });

    // 两种拦截原因的文案必须可区分：一个去绑槽位，一个去点同意，动作不同。
    // 同一句只渲染一次：起始区再复述一遍是缺陷 B3。
    expect(screen.getAllByText('请先在设置中同意云端传输告知。').length).toBe(1);
    expect(screen.queryByText(/需要先绑定必需槽位/)).toBeNull();

    await tryEveryEntry(user);

    expect(streamMessage).not.toHaveBeenCalled();
    expect(createSession).not.toHaveBeenCalled();
  });

  /*
    拦截提示必须给得出去处。

    原先这里只有一行红字说「请先在设置中同意云端传输告知」——原因说对了，
    但四个建议钮加发送钮全是灰的，用户看着一句正确的话不知道往哪走。
    「去设置」当时只存在于 ⋯ 菜单里的一行 hint，得先想到去开那个菜单。
  */
  it('被拦下时提示旁边有「去设置」，点了真的打开设置', async () => {
    const user = userEvent.setup();
    const onOpenSettings = vi.fn();
    renderDock({ providerType: 'anthropic', consented: false, onOpenSettings });

    /*
      输入区那一条是拦截提示；⋯ 菜单里还有一条「去设置」但菜单默认关着，
      所以打开坞时只能看见这一枚。起始区再复述一遍是缺陷 B3。
    */
    const buttons = screen.getAllByRole('button', { name: '去设置' });
    expect(buttons).toHaveLength(1);

    await user.click(buttons[0]!);

    // 落点必须是同意区段：设置面板默认停在模型管理，同意钮在整屏最底部。
    expect(onOpenSettings).toHaveBeenCalledWith('consent');
  });

  it('无关槽位未绑定时不显示误导性的全局配置拦截', () => {
    renderDock({ readiness: NOT_READY });
    expect(screen.queryByRole('button', { name: '去设置' })).toBeNull();
  });

  it('本地模型不要求同意云端告知：未同意也照常发送', async () => {
    const user = userEvent.setup();
    renderDock({ providerType: 'local', consented: false });
    await openSession(user);

    /*
     * 这条是反向守卫，防的是「把门禁写宽一点更安全」。
     *
     * 本地模型不出网，要求用户为它同意「云端传输告知」是无意义的阻拦——
     * 而这种阻拦一旦上线，表现是本地部署的用户完全用不了 AI 功能，
     * 且提示文案还在说一件与他无关的事。
     */
    await send(user, '本地模型应当能发');

    // 断言默认路径（助手模式）真的发出去了。门禁是两条路共用的一层，
    // 所以验哪条都成立；选默认那条是因为它是用户实际会走的。
    await waitFor(() => expect(sendMessageAgentic).toHaveBeenCalled());
    expect(screen.queryByText('请先在设置中同意云端传输告知。')).toBeNull();
  });
});

describe('会话列表可辨认', () => {
  it.each(['resolve', 'reject'])('迟到的旧会话 %s 不覆盖当前会话', async outcome => {
    const user = userEvent.setup();
    vi.mocked(listSessions).mockResolvedValue([
      { session_id: 's1', project_id: 'p1', mode: 'chat', title: '会话甲', created_at: '2026-08-21T10:00:00' },
      { session_id: 's2', project_id: 'p1', mode: 'chat', title: '会话乙', created_at: '2026-08-20T09:00:00' },
    ] as never);
    let resolveOld!: (value: never[]) => void;
    let rejectOld!: (reason: Error) => void;
    vi.mocked(listMessages).mockImplementationOnce(() => new Promise((resolve, reject) => { resolveOld = resolve; rejectOld = reject; }));
    renderDock();
    await user.click(screen.getByRole('button', { name: '历史会话' }));
    await user.click(await screen.findByRole('button', { name: /会话甲/ }));
    expect(screen.getByText('正在读取会话…')).toBeTruthy();
    vi.mocked(listMessages).mockResolvedValueOnce([{ message_id: 'b', role: 'assistant', content: '乙的正文', cards: [] }] as never);
    await user.click(screen.getByRole('button', { name: '历史会话' }));
    await user.click(screen.getByRole('button', { name: /会话乙/ }));
    await screen.findByText('乙的正文');
    await act(async () => { if (outcome === 'reject') rejectOld(new Error('甲读取失败')); else resolveOld([]); });
    expect(screen.getByText('乙的正文')).toBeTruthy();
    expect(screen.queryByText('甲读取失败')).toBeNull();
  });
  it('显示会话标题而不是每行都写「会话」', async () => {
    /*
      原先这一行是字面量 `<span>会话</span>`，于是几段对话在列表里长得
      一模一样、只有时间戳不同。`chat_sessions.title` 那一列从迁移 006
      就在，一直没人写也没人显示。
    */
    vi.mocked(listSessions).mockResolvedValue([
      {
        session_id: 's1', project_id: 'p1', mode: 'chat',
        created_at: '2026-08-21T10:00:00', title: '第三章的冲突怎么写',
      },
      {
        session_id: 's2', project_id: 'p1', mode: 'chat',
        created_at: '2026-08-20T09:00:00', title: '主角的动机',
      },
    ] as never);
    renderDock();

    await userEvent.click(screen.getByRole('button', { name: '历史会话' }));
    expect(await screen.findByText('第三章的冲突怎么写')).toBeTruthy();
    expect(screen.getByText('主角的动机')).toBeTruthy();
  });

  it('老会话没有标题时说「未命名会话」，不是「会话」', async () => {
    /*
      自动起名之前建的会话 title 是 NULL。回落文案要说明「它就是没名字」，
      而不是让所有会话看起来都叫同一个名。
    */
    vi.mocked(listSessions).mockResolvedValue([
      {
        session_id: 's1', project_id: 'p1', mode: 'chat',
        created_at: '2026-08-21T10:00:00', title: null,
      },
    ] as never);
    renderDock();

    await userEvent.click(screen.getByRole('button', { name: '历史会话' }));
    expect(await screen.findByText('未命名会话')).toBeTruthy();
  });
});

describe('⋯ 菜单不挡住会话列表', () => {
  it('点菜单外面就关闭', async () => {
    /*
      原先只能靠再点一次 ⋯ 关闭，而菜单浮在会话列表上方——
      想选另一段会话得先想起来去关菜单。菜单盖住的正好是用户下一步
      要点的东西，这是最糟的一种。
    */
    const user = userEvent.setup();
    renderDock();
    await user.click(screen.getByLabelText('更多操作'));
    expect(screen.getByRole('button', { name: '导出这个会话' })).toBeTruthy();

    // 点标题栏之外的任意处。
    await user.click(screen.getByLabelText('输入消息'));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '导出这个会话' })).toBeNull(),
    );
  });

  it('按 Esc 就关闭', async () => {
    const user = userEvent.setup();
    renderDock();
    await user.click(screen.getByLabelText('更多操作'));
    expect(screen.getByRole('button', { name: '导出这个会话' })).toBeTruthy();

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '导出这个会话' })).toBeNull(),
    );
  });

  it('点菜单里面不会把菜单关掉', async () => {
    /*
      「点外面关闭」最容易写错的方向：判定范围写窄了，点菜单自己也会关，
      于是里面的按钮永远点不到（mousedown 先于 click）。
    */
    const user = userEvent.setup();
    renderDock();
    await user.click(screen.getByLabelText('更多操作'));
    await user.click(screen.getByText(/^对话模型：/));

    expect(screen.getByRole('button', { name: '导出这个会话' })).toBeTruthy();
  });
});

/**
 * 助手模式（AI 自己查设定、提问、提交提案）。
 *
 * ## 这一组守什么
 *
 * 后端把五种停止原因分开了，界面必须按它们分派。漏一种的表现不是报错，
 * 而是「界面停在思考中」，或者更糟——把基于不完整信息的答复当成完整答案
 * 显示出来，用户没有任何线索知道这件事。
 */
describe('助手模式', () => {
  /** 造一份助手模式响应。只写要覆盖的字段，其余取默认。 */
  function agentic(over: Partial<AgenticMessageResponse> = {}): AgenticMessageResponse {
    return { ...AGENTIC_SENT, ...over };
  }

  it('AI 反问时把选项渲染成可点的按钮', async () => {
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_answer',
      content: '这本书还没有任何设定。',
      pending_question: '题材定哪个？',
      pending_options: [
        { label: '东方玄幻', fills: '我想写东方玄幻，宗门与灵气那一套。', description: '宗门、灵气' },
        { label: '都市悬疑', fills: '我想写都市悬疑，现代背景加暗线阴谋。', description: null },
      ],
      tools_used: ['read_settings'],
      rounds: 2,
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '帮我开一本新书');

    expect(await screen.findByRole('button', { name: '东方玄幻' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '都市悬疑' })).toBeTruthy();
    // 问题本身也要显示：一组没有问题的按钮，用户不知道自己在回答什么。
    expect(screen.getByText('题材定哪个？')).toBeTruthy();
  });

  it('点选项发出去的是回填话术，不是按钮文字', async () => {
    /*
      这一条是整条链的关键。发按钮文字（「东方玄幻」四个字）回去，
      意图分发照样判不出来，用户点一次转一圈回到同一个问题——
      一个看起来能推进对话的按钮其实推进不了任何事。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_answer',
      pending_question: '题材定哪个？',
      pending_options: [
        { label: '东方玄幻', fills: '我想写东方玄幻，宗门与灵气那一套。' },
        { label: '都市悬疑', fills: '我想写都市悬疑，现代背景加暗线阴谋。' },
      ],
    }) as never);
    renderDock();
    await openSession(user);
    await send(user, '帮我开一本新书');

    vi.mocked(sendMessageAgentic).mockClear();
    await user.click(await screen.findByRole('button', { name: '东方玄幻' }));

    await waitFor(() => expect(sendMessageAgentic).toHaveBeenCalled());
    // 取 [1] 而不是解构：`mock.calls[0]` 的类型含 undefined，
    // 解构会在 tsc 下报「没有 Symbol.iterator」。
    const sent = vi.mocked(sendMessageAgentic).mock.calls[0]?.[1];
    expect(sent).toBe('我想写东方玄幻，宗门与灵气那一套。');
    expect(sent).not.toBe('东方玄幻');
  });

  it('点过选项之后那组按钮就消失', async () => {
    /*
      不消失的后果：用户没点选项、自己打字回答了，而按钮还留着。他之后再点
      一下，就会把一句已经过时的回填话术发出去——而界面上没有任何迹象表明
      那组按钮属于上一轮。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_answer',
      pending_question: '题材定哪个？',
      pending_options: [
        { label: '东方玄幻', fills: '我想写东方玄幻，宗门那一套。' },
        { label: '都市悬疑', fills: '我想写都市悬疑，现代背景。' },
      ],
    }) as never);
    renderDock();
    await openSession(user);
    await send(user, '帮我开一本新书');
    await screen.findByRole('button', { name: '东方玄幻' });

    // 第二次回答改成正常收敛，好让按钮有理由消失。
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      content: '好，我按这个方向来。',
    }) as never);
    await user.click(screen.getByRole('button', { name: '东方玄幻' }));

    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '东方玄幻' })).toBeNull(),
    );
  });

  it('开放问题（没有选项）也要显示问题并提示自己输入', async () => {
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_answer',
      pending_question: '这本书你想写多长？',
      pending_options: [],
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '开本新书');

    expect(await screen.findByText('这本书你想写多长？')).toBeTruthy();
    // 没有按钮时不该看起来像「按钮没加载出来」。
    expect(screen.getByText('直接在下面输入你的想法。')).toBeTruthy();
  });

  it('提交设定时不显示「等你回答」的按钮区', async () => {
    /*
      两种暂停的界面反应不同：等确认要显示卡片，等回答要显示选项。
      混了的表现是「AI 提了建议，但用户找不到批准它的地方」。
    */
    const user = userEvent.setup();
    const batchCard = {
      card_type: 'save_as_candidate' as const, title: '确认导入 2 条设定',
      note: '林越、觉醒纪元', request_id: 'req-batch',
    };
    vi.mocked(listMessages).mockResolvedValue([
      { message_id: 'u1', role: 'user', content: '把设定定下来', cards: [] },
      {
        message_id: 'm1', role: 'assistant', content: '我整理了 2 条设定。',
        cards: [batchCard],
      },
    ] as never);
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_confirmation',
      content: '我整理了 2 条设定。',
      cards: [batchCard],
      tools_used: ['read_settings', 'propose_settings'],
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '把设定定下来');

    // 卡片与审批钮在。
    expect(await screen.findByText('确认导入 2 条设定')).toBeTruthy();
    expect(screen.getByRole('button', { name: '批准并继续' })).toBeTruthy();
    // 不该有选项区。
    expect(screen.queryByText('直接在下面输入你的想法。')).toBeNull();
  });

  it('撞轮数上限时明示答复可能不完整', async () => {
    /*
      这一条不能省。正文本身读起来是完整的，用户没有别的线索知道这个答复
      基于不完整的信息——而他可能据此做决定。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'max_rounds',
      content: '按我查到的部分，主角还没定。',
      rounds: 7,
      tools_used: ['read_settings', 'read_outline'],
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '讲讲这本书');

    const warning = await screen.findByRole('alert');
    expect(warning.textContent).toMatch(/可能不完整/);
  });

  it('撞成本上限时提示去改配置，与撞轮数区分开', async () => {
    /*
      两者用户要做的事不同：撞轮数是拆开问，撞成本是去改配置。
      给同一句提示会让他在错误的方向上试。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'cost_limit',
      content: '按我查到的部分说一下。',
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '讲讲这本书');

    const warning = await screen.findByRole('alert');
    expect(warning.textContent).toMatch(/成本上限/);
    expect(warning.textContent).toMatch(/模型设置/);
  });

  it('用了哪些工具要说成人话，不是内部标识', async () => {
    /*
      这行提示的用处是让作者判断「AI 有没有真的去查」。显示 `read_settings`
      等于把内部标识摆给他看，那个用处就没了。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      content: '主角还没定。',
      tools_used: ['read_settings', 'read_settings', 'read_outline'],
      rounds: 3,
    }) as never);
    renderDock();
    await openSession(user);

    await send(user, '主角是谁');

    const status = await screen.findByRole('status');
    expect(status.textContent).toMatch(/查了现有设定/);
    expect(status.textContent).toMatch(/看了大纲/);
    expect(status.textContent).not.toMatch(/read_settings/);
    // 重复的工具只说一次：「查了现有设定、查了现有设定」读起来像出了 bug。
    expect(status.textContent?.match(/查了现有设定/g)).toHaveLength(1);
  });

  it('关掉助手模式后走流式，不再调 agentic', async () => {
    const user = userEvent.setup();
    renderDock();
    await openSession(user);
    await disableAgenticMode(user);

    await send(user, '这句走流式');

    await waitFor(() => expect(streamMessage).toHaveBeenCalled());
    expect(sendMessageAgentic).not.toHaveBeenCalled();
  });

  it('切换助手模式会清掉待回答的问题', async () => {
    /*
      不清的话，那组按钮在切换之后还留着，而它们的回填话术会走另一条路发出去。
    */
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue(agentic({
      stop_reason: 'awaiting_answer',
      pending_question: '题材定哪个？',
      pending_options: [
        { label: '东方玄幻', fills: '我想写东方玄幻，宗门那一套。' },
        { label: '都市悬疑', fills: '我想写都市悬疑，现代背景。' },
      ],
    }) as never);
    renderDock();
    await openSession(user);
    await send(user, '开本新书');
    await screen.findByRole('button', { name: '东方玄幻' });

    await disableAgenticMode(user);

    expect(screen.queryByRole('button', { name: '东方玄幻' })).toBeNull();
  });
});

describe('助手审查修复：真实范围、停止与提案终态', () => {
  it('默认工具路径携带当前章、选区原文与只回答约束', async () => {
    const user = userEvent.setup();
    renderDock({ selection: { start: 2, end: 8, text: '尚未保存的选区', chapterId: 'chapter-1' } });
    await openSession(user);
    await send(user, '检查这段');
    expect(sendMessageAgentic).toHaveBeenCalledWith('s1', '检查这段', expect.objectContaining({
      requested_action: 'answer', tags: [], chapter_id: 'chapter-1',
      span_start: 2, span_end: 8, selection_text: '尚未保存的选区',
      turn_id: expect.any(String), signal: expect.any(AbortSignal),
    }));
  });

  it('别章的选区不会误套到当前锁定章节', async () => {
    const user = userEvent.setup();
    renderDock({ selection: { start: 2, end: 8, text: '另一章选区', chapterId: 'chapter-other' } });
    await openSession(user);
    await send(user, '检查当前章');
    const options = vi.mocked(sendMessageAgentic).mock.calls[0]?.[2];
    expect(options?.chapter_id).toBe('chapter-1');
    expect(options).not.toHaveProperty('span_start');
    expect(options).not.toHaveProperty('selection_text');
  });

  it('停止先请求服务端，确认结束前不会显示已取消', async () => {
    const user = userEvent.setup();
    let finish!: (result: AgenticMessageResponse) => void;
    vi.mocked(sendMessageAgentic).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    renderDock();
    await openSession(user);
    await send(user, '这次可能需要多步查询');
    await user.click(await screen.findByRole('button', { name: '停止生成' }));
    expect(cancelAgenticMessage).toHaveBeenCalledWith('s1', expect.any(String));
    expect(screen.getByRole('button', { name: '正在停止…' }).hasAttribute('disabled')).toBe(true);
    expect(screen.queryByText(/服务端已停止本轮/)).toBeNull();
    await act(async () => { finish({ ...AGENTIC_SENT, stop_reason: 'cancelled' }); });
    expect(await screen.findByText(/服务端已停止本轮/)).toBeTruthy();
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('这次可能需要多步查询');
  });

  it('协作提案的追问选项保留原授权档位', async () => {
    const user = userEvent.setup();
    vi.mocked(sendMessageAgentic).mockResolvedValue({
      ...AGENTIC_SENT, stop_reason: 'awaiting_answer', pending_question: '主角做什么工作？',
      pending_options: [{ label: '守灯人', fills: '主角是一名守灯人。' }],
    });
    renderDock();
    await openSession(user);
    await user.selectOptions(screen.getByLabelText('这条消息想要什么'), 'prose');
    await send(user, '一起完善主角设定');
    await user.click(await screen.findByRole('button', { name: '守灯人' }));
    expect(vi.mocked(sendMessageAgentic).mock.calls.at(-1)?.[2]?.requested_action).toBe('prose');
    expect(streamMessage).not.toHaveBeenCalled();
  });

  it('写作操作起手入口能走完整向导卡路径', async () => {
    const user = userEvent.setup();
    renderDock();
    await openSession(user);
    await user.click(await screen.findByRole('button', { name: '开始写这一章' }));
    await waitFor(() => expect(streamMessage).toHaveBeenCalled());
    expect(sendMessageAgentic).not.toHaveBeenCalled();
    expect(vi.mocked(streamMessage).mock.calls[0]?.[5]).toBe('prose');
  });

  it('拒绝后更新计数与终态，不能重复批准', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue(WITH_CARD);
    renderDock();
    await openSession(user);
    expect(await screen.findByText('本会话待确认 1')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '拒绝' }));
    expect(await screen.findByText('已拒绝')).toBeTruthy();
    expect(screen.queryByText('本会话待确认 1')).toBeNull();
    expect(screen.queryByRole('button', { name: '批准并继续' })).toBeNull();
  });

  it('重新读取历史时采用服务端的已处理状态', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue([{
      message_id: 'history', role: 'assistant', content: '设定已创建为候选。',
      cards: [{ card_type: 'save_as_candidate', title: '主角设定', request_id: 'done', request_status: 'executed', result_note: '候选已创建，待正式确认。' }],
    }]);
    renderDock();
    await openSession(user);
    expect(await screen.findByText('已处理')).toBeTruthy();
    expect(screen.queryByText('本会话待确认 1')).toBeNull();
    expect(screen.queryByRole('button', { name: '批准并继续' })).toBeNull();
    expect(screen.getByText('候选已创建，待正式确认。')).toBeTruthy();
  });

  it('修改批次内容保存真实载荷，不触发批准或执行', async () => {
    const user = userEvent.setup();
    const item = { asset_type: 'character', name: '林舟', content: '守灯人林舟一直守着港口旧灯塔。', rationale: '来自作者设定' };
    vi.mocked(listMessages).mockResolvedValue([{
      message_id: 'proposal', role: 'assistant', content: '请核对人物设定。',
      cards: [{ card_type: 'save_as_candidate', title: '主角设定', request_id: 'editable', items: [item], source_text: '作者原话' }],
    }]);
    renderDock();
    await openSession(user);
    await user.click(await screen.findByRole('button', { name: '改一改' }));
    const field = screen.getByLabelText('第 1 项内容');
    await user.clear(field);
    await user.type(field, '守灯人林舟正在追查妹妹失踪的线索。');
    await user.click(screen.getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(editAction).toHaveBeenCalledWith('editable', {
      items: [{ ...item, content: '守灯人林舟正在追查妹妹失踪的线索。' }],
    }));
    expect(confirmAction).not.toHaveBeenCalled();
    expect(executeAction).not.toHaveBeenCalled();
  });

  it('纯准备状态不再出现整理为设定', async () => {
    const user = userEvent.setup();
    vi.mocked(listMessages).mockResolvedValue([{
      message_id: 'state-only', role: 'assistant', content: '准备创作第 3 章《渡口》。',
      cards: [{ card_type: 'open_chapter_wizard', title: '进入章节生成向导', chapter_id: 'chapter-1' }],
    }]);
    renderDock();
    await openSession(user);
    expect(screen.queryByRole('button', { name: '整理为设定' })).toBeNull();
  });

  it('离开后重新挂载同一作品会恢复未发送草稿', async () => {
    const user = userEvent.setup();
    const first = renderDock();
    await user.type(screen.getByLabelText('输入消息'), '这个想法还没想完');
    first.unmount();
    renderDock();
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('这个想法还没想完');
  });
});
