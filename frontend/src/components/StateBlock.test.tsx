import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { StateBlock } from '@/components/StateBlock';

describe('StateBlock', () => {
  it('空态渲染「为什么为空 + 下一步 + 动作」三段', () => {
    render(
      <StateBlock
        type="empty"
        title="这个项目还没有章节"
        description="项目建好了，但还没有任何章节。"
        nextStep="第一章可以直接手写，也可以走生成向导。"
        action={<button type="button">新建章节</button>}
      />,
    );

    expect(screen.getByRole('heading', { level: 3, name: '这个项目还没有章节' })).toBeTruthy();
    expect(screen.getByText('项目建好了，但还没有任何章节。')).toBeTruthy();
    expect(screen.getByText('第一章可以直接手写，也可以走生成向导。')).toBeTruthy();
    expect(screen.getByRole('button', { name: '新建章节' })).toBeTruthy();
  });

  it('空态图标不带语义色修饰——空不是警告也不是错误', () => {
    const { container } = render(<StateBlock type="empty" title="还没有内容" />);
    const ico = container.querySelector('.state-ico');
    expect(ico).not.toBeNull();
    expect(ico!.classList.contains('is-err')).toBe(false);
    expect(ico!.classList.contains('is-warn')).toBe(false);
  });

  it('错误态是 alert，图标红色，技术详情用独立块承载', () => {
    const { container } = render(
      <StateBlock
        type="error"
        title="正文加载失败"
        description="正文没有丢——它在本地数据库里，这次只是请求失败。"
        action={<button type="button">重试</button>}
        detail="GET /api/chapters/c35/draft → 500"
      />,
    );

    const alert = screen.getByRole('alert');
    expect(alert.classList.contains('state-box')).toBe(true);
    expect(container.querySelector('.state-ico.is-err')).not.toBeNull();
    expect(screen.getByText('GET /api/chapters/c35/draft → 500').classList.contains('state-detail')).toBe(true);
  });

  it('首次启动态用警示黄而非错误红——未配置不是坏了', () => {
    const { container } = render(
      <StateBlock type="first" title="先配置模型，然后就能开始写" />,
    );
    expect(container.querySelector('.state-ico.is-warn')).not.toBeNull();
    expect(container.querySelector('.state-ico.is-err')).toBeNull();
    // 静态陈述不是 alert，不该被屏幕阅读器当错误播报。
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('加载态播报等待原因，骨架行只占位不进可访问树', () => {
    const { container } = render(<StateBlock type="loading" title="正在读取章节列表……" />);

    const status = screen.getByRole('status');
    expect(status.getAttribute('aria-busy')).toBe('true');
    expect(status.textContent).toContain('正在读取章节列表……');
    const skeleton = container.querySelector('.state-loading');
    expect(skeleton).not.toBeNull();
    expect(skeleton!.getAttribute('aria-hidden')).toBe('true');
    // 加载态没有图标底座与详情块。
    expect(container.querySelector('.state-ico')).toBeNull();
    expect(container.querySelector('.state-detail')).toBeNull();
  });

  it('mini 变体用 strong 而非 h3——坞内小空态不占文档标题层级', () => {
    const { container } = render(
      <StateBlock size="mini" type="empty" title="还没有对话" description="可以问这一章的人物动机。" />,
    );

    expect(container.querySelector('.state-mini')).not.toBeNull();
    expect(container.querySelector('.state-box')).toBeNull();
    expect(screen.queryByRole('heading')).toBeNull();
    const title = screen.getByText('还没有对话');
    expect(title.tagName).toBe('STRONG');
  });

  it('mini 加载态只有提示行，不渲染骨架组', () => {
    const { container } = render(<StateBlock size="mini" type="loading" title="读取会话历史……" />);
    expect(container.querySelector('.load-hint')).not.toBeNull();
    expect(container.querySelector('.state-loading')).toBeNull();
  });

  it('icon 属性覆盖默认图标', () => {
    const { container } = render(<StateBlock type="empty" title="空" icon="📖" />);
    expect(container.querySelector('.state-ico')!.textContent).toBe('📖');
  });
});
