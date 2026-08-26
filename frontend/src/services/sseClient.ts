export interface ServerSentEvent {
  event: string;
  data: string;
}

export async function consumeSse(
  response: Response,
  onEvent: (event: ServerSentEvent) => void,
): Promise<void> {
  if (!response.ok) {
    throw new Error(`流式请求失败：HTTP ${response.status}`);
  }
  if (!response.body) {
    throw new Error('后端未返回流式响应体。');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let eventName = 'message';
  let dataLines: string[] = [];

  const dispatch = () => {
    if (dataLines.length > 0) {
      onEvent({ event: eventName, data: dataLines.join('\n') });
    }
    eventName = 'message';
    dataLines = [];
  };

  const consumeLine = (line: string) => {
    if (line === '') {
      dispatch();
    } else if (line.startsWith(':')) {
      // SSE heartbeat/comment，按协议忽略。
    } else if (line.startsWith('event:')) {
      eventName = line.slice(6).trimStart() || 'message';
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    let newline = buffer.indexOf('\n');
    while (newline >= 0) {
      const line = buffer.slice(0, newline).replace(/\r$/, '');
      buffer = buffer.slice(newline + 1);
      consumeLine(line);
      newline = buffer.indexOf('\n');
    }
    if (done) {
      if (buffer) consumeLine(buffer.replace(/\r$/, ''));
      dispatch();
      return;
    }
  }
}
