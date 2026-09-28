/**
 * `streamMessage` 的 SSE 解析。
 *
 * ## 为什么单独测这一层
 *
 * `AiDock.test.tsx` 把 `streamMessage` 整个 mock 掉了 —— 它测的是「拿到
 * delta / done / error 之后界面怎么办」。而「字节流怎么变成这三种事件」
 * 完全没有覆盖，那一层的失败方式又相当具体：
 *
 * - 一帧被 TCP 切成两段（真实网络下常态），拼不回来就丢字。
 * - data 里的 JSON 自带冒号，按第一个冒号切之后还得把右边整段留住。
 * - 中文经 UTF-8 编码后可能被切在一个字的中间，解码器不带 `stream: true`
 *   就会吐出替换字符 `�`。
 *
 * 这几种都不会让请求失败，只会让回复少几个字或多几个乱码 —— 没有测试的话
 * 只能靠人眼在真实对话里偶然发现。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn(async () => ({
    host: '127.0.0.1', port: 1234, token: 'launch-token-for-test',
    pid: 1, version: '0.1.0',
  })),
}));

import { streamMessage, type ChatStreamEvent } from '@/services/chatClient';
import { resetConnection } from '@/services/sidecarClient';

/**
 * 造一个把给定字节块依次吐出的 SSE 响应。
 *
 * 按**字节**而不是字符串切：中文一个字占三字节，真实网络可以把它切在
 * 中间，而那正是这一层最容易出错的地方。
 */
function sseResponse(chunks: Uint8Array[]): Response {
  let index = 0;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () =>
          index < chunks.length
            ? { done: false, value: chunks[index++] }
            : { done: true, value: undefined },
      }),
    },
  } as unknown as Response;
}

function encode(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

/**
 * 造一个**带签名**的 fetch 替身。
 *
 * 签名要写出来：`vi.fn(async () => …)` 推出来的参数元组是空的，于是
 * `mock.calls[0]` 是 `[] | undefined`，想读 url 与 init 就只能硬转，
 * 而 `[]` 转成 `[string, RequestInit]` 会被 TS 判为不重叠而报错。
 * 标上参数类型之后取用处一个断言都不需要。
 */
function stubFetch(body: string) {
  const mock = vi.fn(async (_url: string, _init?: RequestInit) =>
    sseResponse([encode(body)]));
  vi.stubGlobal('fetch', mock);
  return mock;
}

/** 取第 n 次调用的请求体，已解析。 */
function sentBody(
  mock: ReturnType<typeof stubFetch>, index = 0,
): Record<string, unknown> {
  const call = mock.mock.calls[index];
  if (call === undefined) throw new Error(`fetch 没有第 ${index + 1} 次调用`);
  return JSON.parse(String(call[1]?.body)) as Record<string, unknown>;
}

/** 把整段 SSE 文本按字节长度切块。 */
function chunked(text: string, size: number): Uint8Array[] {
  const bytes = encode(text);
  const out: Uint8Array[] = [];
  for (let start = 0; start < bytes.length; start += size) {
    out.push(bytes.slice(start, start + size));
  }
  return out;
}

async function collect(chunks: Uint8Array[]): Promise<ChatStreamEvent[]> {
  vi.stubGlobal('fetch', vi.fn(async () => sseResponse(chunks)));
  const events: ChatStreamEvent[] = [];
  await streamMessage('s1', '你好', [], event => events.push(event));
  return events;
}

const DONE_PAYLOAD = {
  message_id: 'm1', intent: 'casual_chat', confidence: 0.9,
  content: '春风又绿江南岸。', cards: [],
  needs_clarification: false, clarifying_question: null,
};

const STREAM_TEXT = [
  'event: delta\ndata: {"text": "春风"}\n\n',
  'event: delta\ndata: {"text": "又绿江南岸。"}\n\n',
  `event: done\ndata: ${JSON.stringify(DONE_PAYLOAD)}\n\n`,
].join('');

beforeEach(() => {
  resetConnection();
  (window as unknown as Record<string, unknown>).__NOVEL_OS_CONN__ = {
    host: '127.0.0.1', port: 1234, token: 'launch-token-for-test',
    pid: 1, version: '0.1.0',
  };
});

describe('streamMessage 事件解析', () => {
  it('增量与终止事件按顺序抵达', async () => {
    const events = await collect([encode(STREAM_TEXT)]);

    expect(events.map(e => e.type)).toEqual(['delta', 'delta', 'done']);
    expect(events.filter(e => e.type === 'delta').map(
      e => (e as { text: string }).text,
    )).toEqual(['春风', '又绿江南岸。']);
  });

  it('done 的载荷与 sendMessage 的响应同构', async () => {
    const events = await collect([encode(STREAM_TEXT)]);

    const done = events.at(-1) as { type: 'done'; result: typeof DONE_PAYLOAD };
    expect(done.result.message_id).toBe('m1');
    expect(done.result.content).toBe('春风又绿江南岸。');
    expect(done.result.needs_clarification).toBe(false);
  });

  it.each([1, 2, 3, 5, 7, 13, 64])(
    '按 %i 字节切块也能完整还原（含把中文切在字中间）',
    async size => {
      const events = await collect(chunked(STREAM_TEXT, size));

      const text = events
        .filter(e => e.type === 'delta')
        .map(e => (e as { text: string }).text)
        .join('');
      expect(text).toBe('春风又绿江南岸。');
      //: 没有替换字符 —— 出现它说明解码器没按流式解。
      expect(text).not.toContain('�');
      expect(events.at(-1)?.type).toBe('done');
    },
  );

  it('error 事件带出中文原因', async () => {
    const events = await collect([
      encode('event: error\ndata: {"error": "生成回复时出错，这一轮没有存入历史。"}\n\n'),
    ]);

    expect(events).toHaveLength(1);
    expect(events[0]).toEqual({
      type: 'error', error: '生成回复时出错，这一轮没有存入历史。',
    });
  });

  it('data 里的冒号不会截断 JSON', async () => {
    /*
     * 这条钉的是解析实现不能写成 `line.split(':')[1]`。回复正文里出现
     * 冒号是很常见的（对白、时间、比例），截断之后 JSON 解析失败，
     * 表现是「有些回复整段丢失」而不是报错。
     */
    const events = await collect([
      encode('event: delta\ndata: {"text": "他说：走吧"}\n\n'),
    ]);

    expect(events[0]).toEqual({ type: 'delta', text: '他说：走吧' });
  });

  it('单帧 JSON 损坏时跳过它，不放弃后面的事件', async () => {
    /*
     * 一段坏帧不该让整轮作废：`done` 可能还在后面，而丢掉 done 会让调用方
     * 以为这一轮失败了，于是把已经落库的回复当成没发生。
     */
    const events = await collect([
      encode('event: delta\ndata: {坏掉的 JSON\n\n'),
      encode('event: delta\ndata: {"text": "后面这段是好的"}\n\n'),
      encode(`event: done\ndata: ${JSON.stringify(DONE_PAYLOAD)}\n\n`),
    ]);

    expect(events.map(e => e.type)).toEqual(['delta', 'done']);
    expect((events[0] as { text: string }).text).toBe('后面这段是好的');
  });

  it('用 POST 发出，并带上档位与章节', async () => {
    const fetchMock = stubFetch(STREAM_TEXT);

    await streamMessage(
      's1', '接着写', ['势力甲'], () => {},
      { chapter_id: 'chapter-3' }, 'prose',
    );

    const call = fetchMock.mock.calls[0];
    if (call === undefined) throw new Error('fetch 没有被调用');
    expect(call[0]).toContain('/api/chat/sessions/s1/stream');
    /*
     * 必须是 POST：流的产物只在这次请求期间存在，先 POST 再 GET 订阅的话
     * 中间那段增量文本没有任何地方存着。
     */
    expect(call[1]?.method).toBe('POST');
    expect(sentBody(fetchMock)).toEqual({
      content: '接着写', tags: ['势力甲'],
      requested_action: 'prose', chapter_id: 'chapter-3',
    });
  });

  it('档位不进 tags', async () => {
    /*
     * 档位原先是作为 `intent:prose` 塞在 tags 里发的，而 tags 的去向是
     * Lorebook 按标签检索 —— 它到不了意图分发那一层，于是那个下拉决定不了
     * 任何事，同时还在污染检索。
     */
    const fetchMock = stubFetch(STREAM_TEXT);

    await streamMessage('s1', '接着写', ['势力甲'], () => {}, undefined, 'prose');

    const tags = sentBody(fetchMock).tags as string[];
    expect(tags).toEqual(['势力甲']);
    expect(tags.some(tag => tag.startsWith('intent:'))).toBe(false);
  });
});

describe('sendMessageAgentic', () => {
  /**
   * 这条路的失败方式特别安静：路径写错得到 404，前端只显示「发送失败」，
   * 排查要从网络面板开始。所以钉死路径与请求体。
   */
  it('兼容未附上下文的旧调用', async () => {
    const { sendMessageAgentic } = await import('@/services/chatClient');
    const mock = vi.fn(async (_url: string, _init?: RequestInit) =>
      new Response(JSON.stringify({
        message_id: 'm-a', content: '好。', cards: [],
        stop_reason: 'answered', pending_question: null, pending_options: [],
        rounds: 1, tools_used: [],
      }), { status: 200, headers: { 'content-type': 'application/json' } }),
    );
    vi.stubGlobal('fetch', mock);

    const result = await sendMessageAgentic('s-agentic', '帮我开一本新书');

    expect(mock).toHaveBeenCalledTimes(1);
    const url = mock.mock.calls[0]?.[0] ?? '';
    expect(url).toContain('/api/chat/sessions/s-agentic/agentic');
    expect(url).not.toContain('/messages');
    const body = JSON.parse(String(mock.mock.calls[0]?.[1]?.body ?? '{}')) as Record<string, unknown>;
    expect(body).toEqual({ content: '帮我开一本新书' });
    expect(body).not.toHaveProperty('tags');
    expect(result.stop_reason).toBe('answered');
  });

  it('传递结构化引用和行为约束，AbortSignal 留在请求选项', async () => {
    const { sendMessageAgentic } = await import('@/services/chatClient');
    const mock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({
      message_id: 'm', content: '回答', cards: [], stop_reason: 'answered', rounds: 1, tools_used: [], pending_options: [],
    }), { status: 200 }));
    vi.stubGlobal('fetch', mock);
    const controller = new AbortController();
    await sendMessageAgentic('s', '检查选区', {
      requested_action: 'answer', tags: ['asset_id:hero'], chapter_id: 'chapter',
      span_start: 0, span_end: 5, selection_text: '作者选中的文字', turn_id: 'turn', signal: controller.signal,
    });
    const init = mock.mock.calls[0]?.[1];
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(String(init?.body))).toEqual({
      content: '检查选区', requested_action: 'answer', tags: ['asset_id:hero'], chapter_id: 'chapter',
      span_start: 0, span_end: 5, selection_text: '作者选中的文字', turn_id: 'turn',
    });
  });
});
