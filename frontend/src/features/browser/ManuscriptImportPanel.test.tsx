/**
 * 导入旧稿面板测试。
 *
 * 守的几件事：
 * 1. 选完文件只出预览，不写入；确认才写入，且带上预览的指纹。
 * 2. 前言与作者的话默认不勾，取消勾选的段号进 `excluded`。
 * 3. 不能追加的卷不可选；原文有卷标题时默认按卷标题新建。
 * 4. 导入失败原文照显示，且说明「一章都没有写入」。
 * 5. 完成页的状态说明与下一步取自后端，不在前端另编。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ManuscriptImportPanel } from '@/features/browser/ManuscriptImportPanel';
import {
  commitManuscriptImport,
  previewManuscriptImport,
} from '@/services/manuscriptImportClient';
import type {
  ManuscriptChapterPreview,
  ManuscriptImportPreview,
  ManuscriptImportResult,
} from '@/types/manuscriptImport';

vi.mock('@/services/manuscriptImportClient', () => ({
  previewManuscriptImport: vi.fn(),
  commitManuscriptImport: vi.fn(),
}));

const mockedPreview = vi.mocked(previewManuscriptImport);
const mockedCommit = vi.mocked(commitManuscriptImport);

beforeEach(() => {
  mockedPreview.mockReset();
  mockedCommit.mockReset();
});

function segment(index: number, overrides: Partial<ManuscriptChapterPreview> = {}): ManuscriptChapterPreview {
  return {
    index,
    kind: 'chapter',
    kind_label: '章',
    heading: `第${index}章 标题${index}`,
    title: `标题${index}`,
    detected_number: index,
    volume_index: 0,
    line: index * 10,
    word_count: 3000,
    excerpt: `第${index}段的开头`,
    default_included: true,
    issues: [],
    ...overrides,
  };
}

function preview(overrides: Partial<ManuscriptImportPreview> = {}): ManuscriptImportPreview {
  return {
    project_id: 'p1',
    filename: '旧稿.txt',
    encoding: 'GBK / GB18030',
    heading_style: 'numbered',
    fingerprint: 'fp-123',
    total_words: 9000,
    chapters: [
      segment(0, { kind: 'preface', kind_label: '前言', title: '前言（第一个标题之前的文字）',
        heading: null, detected_number: null, volume_index: null, default_included: false,
        issues: [{ code: 'preface', severity: 'info', message: '默认不导入。' }] }),
      segment(1),
      segment(2, { issues: [{ code: 'number_gap', severity: 'warning', message: '章号跳号：中间缺了 1 章。' }] }),
    ],
    volumes: [{ index: 0, heading: '第一卷 放逐', title: '放逐', detected_number: 1, line: 3 }],
    issues: [],
    notes: ['文件不是 UTF-8，已按 GBK / GB18030 读取。'],
    append_targets: [
      { volume_id: 'v1', volume_number: 1, title: '甲', chapter_count: 3, allowed: false, reason: '后面的第 2 卷已经有章节。' },
      { volume_id: 'v2', volume_number: 2, title: '乙', chapter_count: 2, allowed: true, reason: null },
    ],
    start_chapter_number: 6,
    message: '切出 3 段，这一步还没有写入任何东西。',
    ...overrides,
  };
}

const RESULT: ManuscriptImportResult = {
  project_id: 'p1',
  created_volume_ids: ['nv'],
  target_volume_id: null,
  chapter_ids: ['c1', 'c2'],
  chapter_count: 2,
  first_chapter_number: 6,
  last_chapter_number: 7,
  drafted_count: 2,
  empty_count: 0,
  chapter_status: 'drafting',
  message: '已导入 2 章（第 6–7 章）。这些章现在都是草稿，还不是正式正文（Canon）。',
  next_steps: ['逐章检查。', '到「设定」→「导入设定文档」抽设定。'],
};

const FILE = new File(['第一章 风起'], '旧稿.txt', { type: 'text/plain' });

async function pick(user: ReturnType<typeof userEvent.setup>) {
  await user.upload(screen.getByLabelText('选择旧稿文件'), FILE);
}

function renderPanel() {
  const props = {
    onImported: vi.fn(), onOpenBible: vi.fn(), onClose: vi.fn(),
  };
  render(<ManuscriptImportPanel projectId="p1" {...props} />);
  return props;
}

describe('ManuscriptImportPanel', () => {
  it('选完文件只出预览，不写入', async () => {
    mockedPreview.mockResolvedValue(preview());
    const user = userEvent.setup();
    renderPanel();
    await pick(user);

    expect(await screen.findByText('切出 3 段，这一步还没有写入任何东西。')).toBeTruthy();
    expect(mockedPreview).toHaveBeenCalledWith('p1', FILE);
    expect(mockedCommit).not.toHaveBeenCalled();
    // 编码按什么读的要说出来。
    expect(screen.getByText(/编码：GBK/)).toBeTruthy();
    expect(screen.getByText('章号跳号：中间缺了 1 章。')).toBeTruthy();
  });

  it('前言默认不勾，编号从 start_chapter_number 起只数勾选的', async () => {
    mockedPreview.mockResolvedValue(preview());
    const user = userEvent.setup();
    renderPanel();
    await pick(user);

    expect((await screen.findByLabelText<HTMLInputElement>('导入「前言（第一个标题之前的文字）」')).checked).toBe(false);
    expect(screen.getByText('第 6 章 标题1')).toBeTruthy();
    expect(screen.getByText('第 7 章 标题2')).toBeTruthy();
    expect((screen.getByRole('button', { name: '确认导入 2 章' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('可以看每章开头几行', async () => {
    mockedPreview.mockResolvedValue(preview());
    const user = userEvent.setup();
    renderPanel();
    await pick(user);
    const buttons = await screen.findAllByRole('button', { name: '看开头几行' });
    await user.click(buttons[1]!);
    expect(screen.getByText('第1段的开头')).toBeTruthy();
  });

  it('确认时带上指纹与排除的段号；有卷标题时默认新建卷', async () => {
    mockedPreview.mockResolvedValue(preview());
    mockedCommit.mockResolvedValue(RESULT);
    const user = userEvent.setup();
    const props = renderPanel();
    await pick(user);

    await user.click(await screen.findByLabelText('导入「标题2」'));
    await user.click(screen.getByRole('button', { name: '确认导入 1 章' }));

    await waitFor(() => expect(mockedCommit).toHaveBeenCalledTimes(1));
    expect(mockedCommit).toHaveBeenCalledWith('p1', FILE, {
      fingerprint: 'fp-123',
      volumeId: null,
      newVolumeTitle: '旧稿',
      excluded: [0, 2],
    });
    expect(props.onImported).toHaveBeenCalledWith(RESULT);
  });

  it('不能追加的卷不可选，可以追加到最后一卷', async () => {
    mockedPreview.mockResolvedValue(preview({ volumes: [] }));
    mockedCommit.mockResolvedValue(RESULT);
    const user = userEvent.setup();
    renderPanel();
    await pick(user);

    const select = await screen.findByLabelText<HTMLSelectElement>('目标卷');
    // 原文没有卷标题：默认追加到最后一个可追加的卷。
    expect(select.value).toBe('v2');
    const blocked = screen.getByRole('option', { name: /第 1 卷 甲/ }) as HTMLOptionElement;
    expect(blocked.disabled).toBe(true);

    await user.click(screen.getByRole('button', { name: '确认导入 2 章' }));
    await waitFor(() => expect(mockedCommit).toHaveBeenCalled());
    expect(mockedCommit.mock.calls[0]![2].volumeId).toBe('v2');
  });

  it('导入失败显示原因，并说明没有写入', async () => {
    mockedPreview.mockResolvedValue(preview());
    mockedCommit.mockRejectedValue(new Error('文件内容与预览时不一致。请重新预览后再确认。'));
    const user = userEvent.setup();
    const props = renderPanel();
    await pick(user);
    await user.click(await screen.findByRole('button', { name: '确认导入 2 章' }));

    expect(await screen.findByText(/文件内容与预览时不一致/)).toBeTruthy();
    expect(screen.getByText(/一章都没有写入/)).toBeTruthy();
    expect(props.onImported).not.toHaveBeenCalled();
  });

  it('预览失败（例如编码读不出）显示中文原因', async () => {
    mockedPreview.mockRejectedValue(new Error('这个文件既不是 UTF-8，也不是 GBK / GB18030 编码，无法读取。'));
    const user = userEvent.setup();
    renderPanel();
    await pick(user);
    expect(await screen.findByText(/既不是 UTF-8/)).toBeTruthy();
    expect(screen.getByText('预览失败')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /确认导入/ })).toBeNull();
  });

  it('完成页照抄后端的状态说明与下一步，并能去设定', async () => {
    mockedPreview.mockResolvedValue(preview());
    mockedCommit.mockResolvedValue(RESULT);
    const user = userEvent.setup();
    const props = renderPanel();
    await pick(user);
    await user.click(await screen.findByRole('button', { name: '确认导入 2 章' }));

    expect(await screen.findByText(RESULT.message)).toBeTruthy();
    for (const step of RESULT.next_steps) expect(screen.getByText(step)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '打开设定' }));
    expect(props.onOpenBible).toHaveBeenCalled();
  });

  it('取消不发任何写入请求', async () => {
    mockedPreview.mockResolvedValue(preview());
    const user = userEvent.setup();
    const props = renderPanel();
    await pick(user);
    await screen.findByText('切出 3 段，这一步还没有写入任何东西。');
    await user.click(screen.getByRole('button', { name: '取消' }));
    expect(props.onClose).toHaveBeenCalled();
    expect(mockedCommit).not.toHaveBeenCalled();
  });
});
