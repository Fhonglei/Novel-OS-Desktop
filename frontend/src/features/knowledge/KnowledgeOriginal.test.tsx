import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { KnowledgeOriginal } from '@/features/knowledge/KnowledgeOriginal';
import { fetchKnowledgeDocumentContent } from '@/services/knowledgeClient';
import type { KnowledgeDocumentContent } from '@/types/knowledge';

vi.mock('@/services/knowledgeClient', () => ({ fetchKnowledgeDocumentContent: vi.fn() }));

const content: KnowledgeDocumentContent = {
  document_id: 'doc-1', project_id: 'p1', title: '渡口资料.md',
  text: '> 来源：https://example.com/ferry\n\n渡船只在雾散后出发。',
  source_url: 'https://example.com/ferry',
};

beforeEach(() => {
  vi.mocked(fetchKnowledgeDocumentContent).mockReset().mockResolvedValue(content);
});

describe('原文阅读与引用', () => {
  it('读取对应作品的单篇原文，显示真实出处，引用进入回调供发送前核对', async () => {
    const user = userEvent.setup();
    const onReference = vi.fn();
    render(<KnowledgeOriginal projectId="p1" documentId="doc-1" canReferenceChapter onReference={onReference} />);
    expect(await screen.findByText(/渡船只在雾散后出发/)).toBeTruthy();
    expect(fetchKnowledgeDocumentContent).toHaveBeenCalledWith('p1', 'doc-1');
    expect(screen.getByRole('link', { name: 'https://example.com/ferry' }).getAttribute('href')).toBe(content.source_url);
    await user.click(screen.getByRole('button', { name: '引用到本章对话' }));
    expect(onReference).toHaveBeenCalledWith({
      title: content.title, text: content.text, source_type: 'knowledge_document',
      source_id: 'doc-1', document_id: 'doc-1', source_url: content.source_url,
    }, 'chapter');
  });

  it('无本章时禁用本章引用，普通对话引用仍可用', async () => {
    render(<KnowledgeOriginal projectId="p1" documentId="doc-1" canReferenceChapter={false} onReference={vi.fn()} />);
    await screen.findByText(/渡船只在雾散后出发/);
    expect((screen.getByRole('button', { name: '引用到本章对话' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '引用到对话' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('读取失败时提供原地重试，不把失败说成没有原文', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchKnowledgeDocumentContent).mockRejectedValueOnce(new Error('读取暂时失败。'));
    render(<KnowledgeOriginal projectId="p1" documentId="doc-1" canReferenceChapter={false} />);
    expect((await screen.findByRole('alert')).textContent).toBe('读取暂时失败。');
    await user.click(screen.getByRole('button', { name: '重试原文' }));
    expect(await screen.findByText(/渡船只在雾散后出发/)).toBeTruthy();
  });

  it('切换资料后，较晚返回的旧原文不能覆盖当前选择', async () => {
    let finishOld: (value: KnowledgeDocumentContent) => void = () => {};
    vi.mocked(fetchKnowledgeDocumentContent).mockImplementation((_projectId, documentId) => documentId === 'doc-old'
      ? new Promise(resolve => { finishOld = resolve; })
      : Promise.resolve(content));
    const view = render(<KnowledgeOriginal projectId="p1" documentId="doc-old" canReferenceChapter={false} />);
    view.rerender(<KnowledgeOriginal projectId="p1" documentId="doc-1" canReferenceChapter={false} />);
    await screen.findByText(/渡船只在雾散后出发/);
    finishOld({ ...content, document_id: 'doc-old', text: '旧资料的原文' });
    await waitFor(() => expect(screen.queryByText('旧资料的原文')).toBeNull());
  });
});
