/**
 * 「添加数据源」四个入口的测试。
 *
 * ## 这里守的四件事
 *
 * 1. **「粘贴笔记」必须一直看得见**，不能收进下拉里。它是链接取不回正文时
 *    （需要登录、脚本渲染）唯一的出路，而那两句失败提示正是指向它的。
 * 2. **目录导入要先筛扩展名**。`webkitdirectory` 交回来的是目录下全部文件，
 *    不筛的话用户会收到一长串「暂不支持 .png 格式」——每条都对，
 *    合起来看像导入功能坏了。
 * 3. **链接那一项要明说会发生一次外连**。这是本程序唯一一处访问用户临时
 *    输入的地址的功能，而整个工具的前提是「数据不出本机」。
 * 4. **笔记面板里要重申「不会成为设定」**（最高原则 17）。四个入口里它最像
 *    「写进设定」——用户是在这一屏里打字，不是选一个外部文件。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi, type Mock } from 'vitest';

import { SourceMenu } from '@/features/knowledge/SourceMenu';

type Handlers = {
  onFiles: Mock<(files: File[]) => void>;
  onNote: Mock<(title: string, text: string) => Promise<boolean>>;
  onUrl: Mock<(url: string) => Promise<boolean>>;
};

function renderMenu(options: { busy?: string; disabled?: boolean } = {}): Handlers {
  const handlers: Handlers = { onFiles: vi.fn(), onNote: vi.fn(async () => true), onUrl: vi.fn(async () => true) };
  render(<SourceMenu
    busy={options.busy ?? ''}
    disabled={options.disabled ?? false}
    {...handlers}
  />);
  return handlers;
}

function txt(name: string, body = '正文'): File {
  return new File([body], name, { type: 'text/plain' });
}

describe('四个入口', () => {
  it('四条路都在屏幕上，没有一条藏在下拉里', () => {
    renderMenu();

    // 「粘贴笔记」藏起来的代价最大：链接失败的提示指向它，而用户看不到它。
    expect(screen.getByLabelText('选择要导入的文件')).toBeTruthy();
    expect(screen.getByLabelText('选择要导入的目录')).toBeTruthy();
    expect(screen.getByRole('button', { name: '粘贴笔记' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '添加链接' })).toBeTruthy();
  });

  it('忙的时候四个入口都不能用', () => {
    renderMenu({ busy: 'import' });

    expect((screen.getByLabelText('选择要导入的文件') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText('选择要导入的目录') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '粘贴笔记' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '添加链接' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('忙的时候按钮文字说明在忙', () => {
    renderMenu({ busy: 'import' });

    // label 不接受 disabled，所以拿不到 `.btn[disabled]` 的压暗。文字要顶上，
    // 否则那个钮看起来完全可点。
    expect(screen.getByText('正在解析并切分…')).toBeTruthy();
  });
});

describe('文件与目录', () => {
  it('文件入口支持多选', () => {
    renderMenu();

    // 单选的话「把一批设定文档导进来」要点十几次。
    expect((screen.getByLabelText('选择要导入的文件') as HTMLInputElement).multiple).toBe(true);
  });

  it('选中的文件原样交回去', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();

    await user.upload(screen.getByLabelText('选择要导入的文件'), [txt('a.txt'), txt('b.md')]);

    expect(handlers.onFiles).toHaveBeenCalledTimes(1);
    expect(handlers.onFiles.mock.calls[0]?.[0].map(file => file.name)).toEqual(['a.txt', 'b.md']);
  });

  it('目录里不支持的格式在前端就被筛掉', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();

    await user.upload(screen.getByLabelText('选择要导入的目录'), [
      txt('01_设定.md'),
      new File([new Uint8Array([0x89, 0x50])], '封面.png', { type: 'image/png' }),
      txt('02_年表.txt'),
      new File(['x'], '大纲.docx'),
    ]);

    // 逐个发上去的话，用户会收到两条「暂不支持」——而他选的是一整个目录，
    // 里面有图片是完全正常的。
    expect(handlers.onFiles.mock.calls[0]?.[0].map(file => file.name))
      .toEqual(['01_设定.md', '02_年表.txt']);
  });

  it('目录里一份可用的都没有时交回空数组，不假装导入', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();

    await user.upload(
      screen.getByLabelText('选择要导入的目录'),
      [new File(['x'], '封面.png', { type: 'image/png' })],
    );

    // 空数组由调用方处理（面板里直接 return）。这里不吞掉调用：
    // 吞掉的话「点了没反应」，用户不知道是筛空了还是按钮坏了。
    expect(handlers.onFiles).toHaveBeenCalledWith([]);
  });
});

describe('粘贴笔记', () => {
  it('展开后要有标题与正文两个框，标题可留空', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记正文'), '师父的三个版本设定。');
    await user.click(screen.getByRole('button', { name: '存为资料' }));

    // 标题留空是常见用法（随手记一段）。强制填标题会让人放弃记录。
    expect(handlers.onNote).toHaveBeenCalledWith('', '师父的三个版本设定。');
  });

  it('正文为空时存不下去', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记标题'), '只有标题');

    // 只有标题的笔记存下来是一份空资料，检索永远不会命中它。
    expect((screen.getByRole('button', { name: '存为资料' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('面板里重申「不会成为设定」（最高原则 17）', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));

    /*
     * 找的是整段而不是 `/不会/`：那个词在 `<b>` 里，`getByText` 会返回那个
     * `<b>` 本身（textContent 只有「不会」两个字）。用整段的匹配函数才拿得到
     * 承载它的段落。
     */
    expect(screen.getByText(
      (_, element) => element?.tagName === 'P'
        && (element.textContent ?? '').includes('不会')
        && (element.textContent ?? '').includes('成为本作的设定'),
    )).toBeTruthy();
  });

  it('存完之后面板收起，两个框清空', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记正文'), '一段话');
    await user.click(screen.getByRole('button', { name: '存为资料' }));

    // 不清空的话下一次展开时里面还是上一条的内容，很容易重复存一份。
    expect(screen.queryByLabelText('笔记正文')).toBeNull();
    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    expect((screen.getByLabelText('笔记正文') as HTMLTextAreaElement).value).toBe('');
  });

  it('后端保存失败时保留标题与正文，可以修正后重试', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();
    handlers.onNote.mockResolvedValue(false);
    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记标题'), '待核对资料');
    await user.type(screen.getByLabelText('笔记正文'), '保存失败也不能丢失的正文');
    await user.click(screen.getByRole('button', { name: '存为资料' }));
    await waitFor(() => expect((screen.getByLabelText('笔记正文') as HTMLTextAreaElement).disabled).toBe(false));
    expect((screen.getByLabelText('笔记标题') as HTMLInputElement).value).toBe('待核对资料');
    expect((screen.getByLabelText('笔记正文') as HTMLTextAreaElement).value).toBe('保存失败也不能丢失的正文');
    handlers.onNote.mockResolvedValue(true);
    await user.click(screen.getByRole('button', { name: '存为资料' }));
    expect(screen.queryByLabelText('笔记正文')).toBeNull();
  });
});

describe('添加链接', () => {
  it('回车与按钮都能提交，地址裁掉首尾空白', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();

    await user.click(screen.getByRole('button', { name: '添加链接' }));
    await user.type(screen.getByLabelText('要导入的网址'), '  https://example.com/a  {Enter}');

    expect(handlers.onUrl).toHaveBeenCalledWith('https://example.com/a');
  });

  it('明说会从本机发出一次访问', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '添加链接' }));

    // 一个以「数据不出本机」为前提的工具，不该悄悄发出一次外连。
    expect(screen.getByText(/会从/).textContent).toContain('访问这个地址');
  });

  it('说清取不到正文时怎么办，并指向粘贴笔记', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '添加链接' }));

    // 需要登录的页面与脚本渲染的页面是两类必然失败的情况。事先说明比
    // 事后报错更省时间——用户不会反复重试。
    const hint = screen.getByText(/会从/).textContent ?? '';
    expect(hint).toContain('粘贴笔记');
  });

  it('空地址提交不了', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '添加链接' }));

    expect((screen.getByRole('button', { name: '取回并导入' }) as HTMLButtonElement).disabled)
      .toBe(true);
  });

  it('两个面板互斥，不会同时展开', async () => {
    const user = userEvent.setup();
    renderMenu();

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.click(screen.getByRole('button', { name: '添加链接' }));

    // 同时展开会把中栏推得很长，而两者是二选一的操作。
    expect(screen.queryByLabelText('笔记正文')).toBeNull();
    expect(screen.getByLabelText('要导入的网址')).toBeTruthy();
  });

  it('链接取回失败后保留地址并显示错误', async () => {
    const user = userEvent.setup();
    const handlers = renderMenu();
    handlers.onUrl.mockRejectedValue(new Error('网页需要登录，请改用粘贴笔记。'));
    await user.click(screen.getByRole('button', { name: '添加链接' }));
    await user.type(screen.getByLabelText('要导入的网址'), 'https://example.com/reference{Enter}');
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect((screen.getByLabelText('要导入的网址') as HTMLInputElement).value).toBe('https://example.com/reference');
    expect((screen.getByRole('button', { name: '取回并导入' }) as HTMLButtonElement).disabled).toBe(false);
  });
});
