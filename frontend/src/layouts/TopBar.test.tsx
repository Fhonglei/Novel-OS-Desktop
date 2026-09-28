/**
 * 顶栏模型状态与项目/章节切换测试。
 *
 * 存在原因：安装态实测发现后端不可达时，顶栏显示
 * 「模型未就绪 · 未绑定 0 个必需槽位」——readiness 为 null 被
 * `?? 0` 当成了「0 个未绑定」。文案自相矛盾，且把后端连接问题
 * 误导成模型配置问题。这里锁住三种情况各自的文案互不相同。
 *
 * ## 契约变了三处，意图一条没变
 *
 * 1. 新增必填 `activeModelName`：模型名常驻可见，取不到时显示「未绑定模型」。
 * 2. 四个状态灯压成一个 `.status-summary` 按钮（点 + 一句话），
 *    原来的 `.status-chip` 移进状态详情浮层，断言前要先点开。
 * 3. 项目与章节选择器移进「切换项目与章节」浮层，断言前要先点开。
 *
 * 「先点开浮层」不是把断言放宽：控件仍然存在、仍然可达、文案仍然逐字锁住，
 * 只是从常驻改成一次点击可达。反过来说，浮层里取不到这些控件同样会红。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useEffect } from 'react';
import { describe, expect, it, vi } from 'vitest';

import {
  ChapterContextProvider, useChapterContext,
} from '@/features/chapter/ChapterContextProvider';
import type { NovelTreeController } from '@/hooks/useNovelTree';
import type { TopBarStats } from '@/hooks/useTopBarStats';
import { TopBar } from '@/layouts/TopBar';
import { chapterStub, novelTreeStub, projectStub, volumeStub } from '@/test/novelTreeFixture';
import { topBarStatsStub } from '@/test/topBarStatsFixture';
import type { ReadinessReport } from '@/types/models';
import type { OperationState, Theme } from '@/types/ui';
import type { SidecarStatus } from '@/stores/sidecarStore';

/*
 * 只有「包 Provider」那几条用例会挂上 ChapterContextProvider，而它一挂载就会
 * 去拉一次章节上下文。不 mock 会走真实 callSidecar，测试环境里必失败，
 * 于是每条用例多一条未处理的拒绝——那种噪声会盖住真正的失败。
 * 上下文本身的行为由 ChapterContextProvider.test.tsx 覆盖。
 */
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(async () => { throw new Error('测试里不取上下文。'); }),
}));

const operation: OperationState = {
  status: 'idle',
  label: null,
  error: null,
  notice: null,
  cancellable: false,
};
const theme: Theme = 'dark';

function report(overrides: Partial<ReadinessReport> = {}): ReadinessReport {
  return {
    ready: false,
    unbound_required_slots: [],
    unbound_optional_slots: [],
    blocked_features: [],
    degraded_features: [],
    provider_issues: [],
    ...overrides,
  };
}

function renderTopBar(options: {
  readiness?: ReadinessReport | null;
  readinessLoading?: boolean;
  readinessError?: string | null;
  sidecarStatus?: SidecarStatus;
  projectId?: string;
  chapterId?: string;
  activeModelName?: string | null;
  onProjectIdChange?: (value: string) => void;
  onChapterIdChange?: (value: string) => void;
  novelTree?: Partial<NovelTreeController>;
  /* 要能单独给操作态：验「别的地方出错别染红后端胶囊」必须让两者不一致。 */
  operation?: OperationState;
  /*
   * 顶栏统计现在是入参（原先组件自己调 hook）。默认全空对应「还没取到」。
   * 之所以要能覆写：那几个胶囊此前没有任何断言——hook 在组件里时，测试环境
   * 没有 sidecar 连接信息，请求必失败，三个值永远是 null，写不出有内容的断言。
   */
  stats?: Partial<TopBarStats>;
  /**
   * 包一层 ChapterContextProvider，并注册这个 flush 回调。
   *
   * 工作区那份顶栏挂在 Provider 内，切章要经它 flush 掉手稿区待保存的字；
   * 首页那份挂在外面。两种接法的行为都要有用例，所以这里是可选的。
   */
  flush?: () => Promise<boolean>;
} = {}) {
  const {
    readiness = null,
    readinessLoading = false,
    readinessError = null,
    sidecarStatus = 'ready',
    projectId = '',
    chapterId = '',
    activeModelName = null,
    onProjectIdChange = vi.fn(),
    onChapterIdChange = vi.fn(),
    operation: operationState = operation,
  } = options;
  const onNavigate = vi.fn();
  const onGoHome = vi.fn();
  // 齿轮进的是「设置」而不是「模型与设置」，所以这两个入口要能分开断言。
  const onOpenPrefs = vi.fn();
  const novelTree = novelTreeStub(options.novelTree);
  const bar = <TopBar
    projectId={projectId}
    chapterId={chapterId}
    onProjectIdChange={onProjectIdChange}
    onChapterIdChange={onChapterIdChange}
    sidecarStatus={sidecarStatus}
    sidecarVersion="0.1.0"
    sidecarError={null}
    onRecheck={vi.fn()}
    readiness={readiness}
    readinessLoading={readinessLoading}
    readinessError={readinessError}
    onOpenSettings={vi.fn()}
    onOpenPrefs={onOpenPrefs}
    operation={operationState}
    theme={theme}
    onToggleTheme={vi.fn()}
    activeModelName={activeModelName}
    stats={topBarStatsStub(options.stats)}
    novelTree={novelTree}
    onGoHome={onGoHome}
    navCurrent="write"
    onNavigate={onNavigate}
    onOpenPalette={vi.fn()}
    onOpenCanon={vi.fn()}
  />;
  const rendered = render(options.flush !== undefined
    ? <ChapterContextProvider chapterId={chapterId} onChapterIdChange={onChapterIdChange}>
        <FlushRegistrar flush={options.flush} />
        {bar}
      </ChapterContextProvider>
    : bar);
  return {
    ...rendered, novelTree, onProjectIdChange, onChapterIdChange, onNavigate, onGoHome, onOpenPrefs,
  };
}

/** 手稿区注册 flush 的那一步，测试里由它代劳。 */
function FlushRegistrar({ flush }: { flush: () => Promise<boolean> }) {
  const chapter = useChapterContext();
  useEffect(() => chapter.registerFlush(flush), [chapter, flush]);
  return null;
}

describe('离开工作区前保存正文', () => {
  it.each(['回首页', '首页'])('保存失败时阻止从 %s 离开', async label => {
    const flush = vi.fn(async () => false);
    const { onGoHome, onNavigate, onChapterIdChange } = renderTopBar({ chapterId: 'c1', flush });
    await userEvent.setup().click(screen.getByRole('button', { name: label }));
    await waitFor(() => expect(flush).toHaveBeenCalledTimes(1));
    expect(onGoHome).not.toHaveBeenCalled();
    expect(onNavigate).not.toHaveBeenCalled();
    expect(onChapterIdChange).not.toHaveBeenCalled();
  });

  it('保存成功后允许回首页，保留当前章节供继续写作', async () => {
    const flush = vi.fn(async () => true);
    const { onGoHome, onChapterIdChange } = renderTopBar({ chapterId: 'c1', flush });
    await userEvent.setup().click(screen.getByRole('button', { name: '回首页' }));
    await waitFor(() => expect(onGoHome).toHaveBeenCalledTimes(1));
    expect(flush).toHaveBeenCalledTimes(1);
    expect(onChapterIdChange).not.toHaveBeenCalled();
  });
});

/**
 * 后端状态胶囊的文本。它常驻可见，是用户不点任何东西就能看到的那一句。
 *
 * 选择器从 `.status-summary` 换成第一枚 `.status-pill`：顶栏改成设计稿的
 * 胶囊组之后，后端状态是这一组里的第一枚，原来那个类名已经不存在。
 */
function summaryText(container: HTMLElement): string {
  const node = container.querySelector('.status-pill');
  if (!node) {
    throw new Error('未找到后端状态胶囊。');
  }
  return node.textContent ?? '';
}

/**
 * 点开状态详情浮层。
 *
 * 按 class 选而不是按可访问名：摘要按钮的文本本身就是被测对象
 * （随后端与模型状态变化），拿它当选择器会让每条用例的选择器都不同。
 */
async function openStatusDetail(
  user: ReturnType<typeof userEvent.setup>,
  container: HTMLElement,
): Promise<void> {
  // 后端状态是胶囊组里的第一枚，点它展开详情浮层。
  const trigger = container.querySelector('.status-pill');
  if (!trigger) {
    throw new Error('未找到后端状态胶囊。');
  }
  await user.click(trigger);
}

/** 点开项目与章节切换浮层。 */
async function openPicker(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(screen.getByLabelText('切换项目与章节'));
}

/** 取模型状态灯的文本，避免与后端连接状态灯混淆。 */
function readinessChipText(container: HTMLElement): string {
  const chips = Array.from(container.querySelectorAll('.status-chip'));
  const chip = chips.find(node => (node.textContent ?? '').includes('模型'));
  if (!chip) {
    throw new Error('未找到模型状态灯。');
  }
  return chip.textContent ?? '';
}

function readinessChipClasses(container: HTMLElement): string {
  const chips = Array.from(container.querySelectorAll('.status-chip'));
  const chip = chips.find(node => (node.textContent ?? '').includes('模型'));
  if (!chip) {
    throw new Error('未找到模型状态灯。');
  }
  return chip.className;
}

describe('TopBar 模型状态文案', () => {
  it('readiness 请求失败时说明无法获取模型状态，不谎报未绑定数量', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({
      readiness: null,
      readinessError: '调用后端接口 /api/readiness 失败：HTTP 401',
      sidecarStatus: 'error',
    });
    await openStatusDetail(user, container);
    const text = readinessChipText(container);
    expect(text).toContain('无法获取模型状态');
    // 回归锁：绝不能再出现「未绑定 0 个」。
    expect(text).not.toContain('未绑定 0 个');
    expect(text).not.toContain('模型未就绪');
    expect(readinessChipClasses(container)).toContain('status-error');
  });

  it('readiness 请求失败时把后端原始错误挂在 title 上供排查', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({
      readiness: null,
      readinessError: '调用后端接口 /api/readiness 失败：HTTP 401',
    });
    await openStatusDetail(user, container);
    const chips = Array.from(container.querySelectorAll('.status-chip'));
    const chip = chips.find(node => (node.textContent ?? '').includes('模型'));
    expect(chip?.getAttribute('title')).toBe('调用后端接口 /api/readiness 失败：HTTP 401');
  });

  it('readiness 为空且无错误时显示状态未知，与「已就绪」「未绑定」都不同', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({ readiness: null, readinessError: null });
    await openStatusDetail(user, container);
    const text = readinessChipText(container);
    expect(text).toContain('模型状态未知');
    expect(text).not.toContain('未绑定 0 个');
    expect(text).not.toContain('模型已就绪');
    expect(readinessChipClasses(container)).toContain('status-error');
  });

  it('readiness 返回 N 个未绑定槽位时报出真实数量', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({
      readiness: report({
        unbound_required_slots: [
          'continuity_check',
          'conversation_reasoning',
          'creative_longform',
          'extraction_structured',
          'planning_reasoning',
          'review_reasoning',
          'setting_structuring',
        ],
        blocked_features: ['章节正文生成、润色、重写、修订'],
      }),
    });
    await openStatusDetail(user, container);
    expect(readinessChipText(container)).toContain('模型未就绪 · 未绑定 7 个必需槽位');
    expect(readinessChipClasses(container)).toContain('status-connecting');
  });

  it('readiness 就绪时显示已就绪', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({ readiness: report({ ready: true }) });
    await openStatusDetail(user, container);
    expect(readinessChipText(container)).toContain('模型已就绪');
    expect(readinessChipClasses(container)).toContain('status-ready');
  });

  it('加载中优先于其他状态', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({ readiness: null, readinessLoading: true });
    await openStatusDetail(user, container);
    expect(readinessChipText(container)).toContain('模型状态检查中…');
  });

  it('后端连接失败时顶栏同时给出后端与模型两条互不矛盾的状态', async () => {
    const user = userEvent.setup();
    const { container } = renderTopBar({
      readiness: null,
      readinessError: '调用后端接口 /api/readiness 失败：HTTP 401',
      sidecarStatus: 'error',
    });
    /*
     * 胶囊上是设计稿的短标签「后端未连接」，浮层里才是长的「后端连接失败」。
     * 两处不同不是分叉：胶囊常驻、旁边还有五枚同宽胶囊，写长了会把用量挤掉；
     * 浮层是专门点开的排障面，那里必须把「失败」说完整。
     */
    expect(summaryText(container)).toContain('后端未连接');

    await openStatusDetail(user, container);
    const chips = Array.from(container.querySelectorAll('.status-chip')).map(
      node => node.textContent ?? '',
    );
    expect(chips.some(text => text.includes('后端连接失败'))).toBe(true);
    expect(readinessChipText(container)).toContain('无法获取模型状态');
    // 两条状态不矛盾的具体含义：模型那条不能报出一个编造的数量。
    expect(chips.every(text => !text.includes('未绑定 0 个'))).toBe(true);
  });

  it('状态详情未点开时不常驻四个状态灯，但摘要一句话恒可见', () => {
    const { container } = renderTopBar({ readiness: report({ ready: true }) });
    expect(container.querySelectorAll('.status-chip').length).toBe(0);
    expect(summaryText(container).trim()).not.toBe('');
  });

  it('后端好着的时候，别的地方出错不把后端胶囊点成红的', () => {
    /*
     * 真实缺陷的守卫：这枚胶囊的点原先取自一份「把后端、模型、正在跑的操作
     * 压成一句话」的摘要，于是任务失败时点是红的而文字是「已连接」——
     * 文不对图，用户会以为后端断了，去重连一个根本没断的东西。
     * 点只反映后端连通性；任务失败由底部状态线和运行日志说。
     */
    const { container } = renderTopBar({
      readiness: report({ ready: true }),
      sidecarStatus: 'ready',
      operation: {
        status: 'error', label: '生成正文', error: '模型调用失败：HTTP 500',
        notice: null, cancellable: false,
      },
    });
    const pill = container.querySelector('.status-pill');
    expect(pill?.textContent).toContain('已连接');
    expect(pill?.querySelector('.dot')?.className).toContain('dot-ready');
    expect(pill?.querySelector('.dot')?.className).not.toContain('dot-error');
  });

  it('后端胶囊用设计稿的短标签，不写成一句话', () => {
    /*
     * 设计稿这一枚写的是「已连接」两三个字。写成「后端已连接」「正在连接后端
     * 服务…」会比设计稿宽出一截，把后面的 Token 与费用胶囊挤出可视区。
     * 主语「后端」由那枚点和 title 承担，长句留给点开的浮层。
     */
    const { container } = renderTopBar({ sidecarStatus: 'ready' });
    expect(summaryText(container)).toContain('已连接');
    expect(summaryText(container)).not.toContain('后端已连接');
  });
});

/**
 * 常驻模型名。
 *
 * 改版前用户完全不知道在跟哪个模型说话。模型名决定输出质量与花费，
 * 是这一屏最该常驻的一条元信息。
 */
describe('顶栏常驻模型胶囊', () => {
  /** 取模型胶囊。它是胶囊组里含「主创模型」的那一枚。 */
  function modelPill(container: HTMLElement): Element {
    const found = Array.from(container.querySelectorAll('.status-pill')).find(
      node => (node.textContent ?? '').includes('主创模型'),
    );
    if (!found) throw new Error('未找到模型胶囊。');
    return found;
  }

  it('有模型时标为已绑定，wire ID 原文挂在 title 上', () => {
    /*
     * 设计稿的模型胶囊是「角色 + 状态」两行（`<b>主创模型</b><small>已绑定</small>`），
     * 不把 wire model id 当主文案——那是一串给机器看的字符串，而用户在顶栏
     * 想知道的是「主创这个位置有没有模型」。
     *
     * 但 id 本身不能丢：它决定输出质量与花费，排查时要用。所以放 title，
     * 悬停即见。这是在遵守设计稿的前提下保住那条信息，不是把它删掉。
     */
    const { container } = renderTopBar({ activeModelName: 'some-wire-model-id' });
    const pill = modelPill(container);
    expect(pill.textContent).toContain('已绑定');
    expect(pill.getAttribute('title')).toBe('some-wire-model-id');
  });

  it('取不到模型时标为未绑定，不编一个模型名出来', () => {
    const { container } = renderTopBar({ activeModelName: null });
    const pill = modelPill(container);
    expect(pill.textContent).toContain('未绑定');
    // 编一个名字出来会让用户照着它去排查，那是把人引向错误的方向。
    expect(pill.getAttribute('title')).toBe('尚未绑定模型，或模型状态未取到');
  });
});

/**
 * 项目选择器与卷/章切换器。
 *
 * 存在原因：这两处原先是裸 input，placeholder 直接写 `project_id` / `chapter_id`，
 * 要求用户手输内部 UUID。那不是简化，是把本该由选择器提供的 ID 甩给用户猜。
 */
describe('顶栏项目选择器', () => {
  it('不再有要求手输 UUID 的裸输入框', async () => {
    const user = userEvent.setup();
    renderTopBar();
    // 回归锁：placeholder 写内部字段名的输入框必须消失。收起时与展开时都不能有。
    expect(screen.queryByPlaceholderText('project_id')).toBeNull();
    expect(screen.queryByPlaceholderText('chapter_id')).toBeNull();

    await openPicker(user);
    expect(screen.queryByPlaceholderText('project_id')).toBeNull();
    expect(screen.queryByPlaceholderText('chapter_id')).toBeNull();
    expect(screen.getByLabelText('选择项目').tagName).toBe('SELECT');
    expect(screen.getByLabelText('选择章节').tagName).toBe('SELECT');
  });

  it('列出项目标题而不是 UUID', async () => {
    const user = userEvent.setup();
    renderTopBar({
      novelTree: {
        projects: [
          projectStub({ project_id: 'aaaaaaaa-1111-2222-3333-444444444444', title: '长夜将至' }),
          projectStub({ project_id: 'bbbbbbbb-1111-2222-3333-444444444444', title: '第二部' }),
        ],
      },
    });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '长夜将至' })).toBeTruthy();
    expect(screen.getByRole('option', { name: '第二部' })).toBeTruthy();
    expect(screen.queryByText(/aaaaaaaa-1111/)).toBeNull();
  });

  it('加载中、失败、无项目三种状态文案互不相同', async () => {
    const user = userEvent.setup();

    const { unmount: unmountLoading } = renderTopBar({ novelTree: { projectsLoading: true } });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '正在读取项目…' })).toBeTruthy();
    unmountLoading();

    const { unmount: unmountError } = renderTopBar({
      novelTree: { projectsError: '调用后端接口 /api/projects 失败：HTTP 401' },
    });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '项目列表读取失败' })).toBeTruthy();
    // 失败必须可见，不能只挂在 title 上等用户 hover。
    expect(screen.getByRole('alert').textContent).toContain('HTTP 401');
    unmountError();

    renderTopBar({ novelTree: { projects: [] } });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '还没有项目，请新建' })).toBeTruthy();
  });

  it('选择项目时把 project_id 交出去，并清空上一个项目的章节选择', async () => {
    const user = userEvent.setup();
    const { onProjectIdChange, onChapterIdChange } = renderTopBar({
      chapterId: 'chapter-of-old-project',
      novelTree: { projects: [projectStub({ project_id: 'p9', title: '新项目' })] },
    });

    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择项目'), 'p9');

    expect(onProjectIdChange).toHaveBeenCalledWith('p9');
    // 不清空的话手稿会继续读上一个项目的章节正文，比置灰更糟。
    expect(onChapterIdChange).toHaveBeenCalledWith('');
  });


  it('新建项目：输入标题后提交，成功则收起输入框', async () => {
    const user = userEvent.setup();
    const { novelTree } = renderTopBar({ novelTree: { projects: [] } });

    await openPicker(user);
    await user.click(screen.getByRole('button', { name: '新建项目' }));
    await user.type(screen.getByLabelText('新项目标题'), '长夜将至');
    await user.click(screen.getByRole('button', { name: '创建' }));

    expect(novelTree.addProject).toHaveBeenCalledWith('长夜将至');
    expect(screen.queryByLabelText('新项目标题')).toBeNull();
  });

  it('新建项目失败时保留用户已输入的标题，不让他重打一遍', async () => {
    const user = userEvent.setup();
    renderTopBar({
      novelTree: { projects: [], addProject: vi.fn(async () => false) },
    });

    await openPicker(user);
    await user.click(screen.getByRole('button', { name: '新建项目' }));
    await user.type(screen.getByLabelText('新项目标题'), '长夜将至');
    await user.click(screen.getByRole('button', { name: '创建' }));

    expect((screen.getByLabelText('新项目标题') as HTMLInputElement).value).toBe('长夜将至');
  });

  it('标题为空时创建按钮禁用', async () => {
    const user = userEvent.setup();
    renderTopBar({ novelTree: { projects: [] } });
    await openPicker(user);
    await user.click(screen.getByRole('button', { name: '新建项目' }));
    expect((screen.getByRole('button', { name: '创建' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('创建失败的中文错误显示在顶栏', async () => {
    const user = userEvent.setup();
    renderTopBar({
      novelTree: { createError: '调用后端接口 /api/projects 失败：HTTP 400' },
    });
    await openPicker(user);
    expect(screen.getByRole('alert').textContent).toContain('HTTP 400');
  });
});

describe('顶栏卷/章切换器', () => {
  const tree = [
    volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }, [
      chapterStub({ chapter_id: 'c1', chapter_number: 1, title: '起风了' }),
    ]),
    volumeStub({ volume_id: 'v2', volume_number: 2, title: '风暴' }, [
      chapterStub({ chapter_id: 'c3', chapter_number: 3, title: '暗流' }),
    ]),
  ];

  it('未选项目时章节切换器禁用并提示先选项目', async () => {
    const user = userEvent.setup();
    renderTopBar({ projectId: '' });
    await openPicker(user);
    const select = screen.getByLabelText('选择章节') as HTMLSelectElement;
    expect(select.disabled).toBe(true);
    expect(screen.getByRole('option', { name: '请先选择项目' })).toBeTruthy();
  });

  it('按卷分组列出章节', async () => {
    const user = userEvent.setup();
    renderTopBar({ projectId: 'p1', novelTree: { tree } });
    await openPicker(user);
    expect(screen.getByRole('option', { name: /第 1 章 起风了/ })).toBeTruthy();
    expect(screen.getByRole('option', { name: /第 3 章 暗流/ })).toBeTruthy();
    const groups = Array.from(
      (screen.getByLabelText('选择章节') as HTMLSelectElement).querySelectorAll('optgroup'),
    );
    expect(groups.map(node => node.label)).toEqual(['第 1 卷 开篇', '第 2 卷 风暴']);
  });

  it('切换章节时把 chapter_id 交出去', async () => {
    const user = userEvent.setup();
    const { onChapterIdChange } = renderTopBar({ projectId: 'p1', novelTree: { tree } });
    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择章节'), 'c3');
    expect(onChapterIdChange).toHaveBeenCalledWith('c3');
  });

  it('显示当前所在的卷与章，而不是 UUID', () => {
    // 这一条不需要点开浮层：身份区常驻，用户随时看得到自己在哪一章。
    renderTopBar({ projectId: 'p1', chapterId: 'c3', novelTree: { tree } });
    expect(screen.getByText('第 2 卷 · 第 3 章 暗流')).toBeTruthy();
  });

  it('卷章读取失败时说明失败，不显示成「没有卷」', async () => {
    const user = userEvent.setup();
    renderTopBar({
      projectId: 'p1',
      novelTree: { treeError: '调用后端接口失败：HTTP 500' },
    });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '卷章读取失败' })).toBeTruthy();
    expect(screen.queryByRole('option', { name: '本项目还没有卷' })).toBeNull();
  });

  it('项目确实没有卷时才提示没有卷', async () => {
    const user = userEvent.setup();
    renderTopBar({ projectId: 'p1', novelTree: { tree: [] } });
    await openPicker(user);
    expect(screen.getByRole('option', { name: '本项目还没有卷' })).toBeTruthy();
  });

  /*
   * 这两个选择器曾经直接改选中态，绕过手稿区的 flush。于是「敲几个字、
   * 从顶栏换一章」会丢掉那几个字：自动保存要空闲 1.2 秒才动，而换章会让
   * 手稿区的读章 effect 清掉缓冲与定时器。与单击预览那个缺陷是同一条缝，
   * 只是入口不同。
   */
  it('换章要先让手稿区落盘，不能绕过 flush', async () => {
    const user = userEvent.setup();
    const flush = vi.fn(async () => true);
    const { onChapterIdChange } = renderTopBar({
      projectId: 'p1', chapterId: 'c1', novelTree: { tree }, flush,
    });

    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择章节'), 'c3');

    await waitFor(() => expect(onChapterIdChange).toHaveBeenCalledWith('c3'));
    expect(flush).toHaveBeenCalled();
  });

  it('落盘失败时换项目与清章节都不发生，不把人留在半切换状态', async () => {
    /*
     * 项目换过去而章节留在旧项目，正是「手稿拿别的项目的正文当这一章」那个
     * 状态。所以失败时两件事都不做——而不是只拦住其中一件。
     */
    const user = userEvent.setup();
    const flush = vi.fn(async () => false);
    const { onProjectIdChange, onChapterIdChange } = renderTopBar({
      projectId: 'p1',
      chapterId: 'c1',
      novelTree: { tree, projects: [projectStub({ project_id: 'p9', title: '新项目' })] },
      flush,
    });

    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择项目'), 'p9');

    await waitFor(() => expect(flush).toHaveBeenCalled());
    expect(onChapterIdChange).not.toHaveBeenCalled();
    expect(onProjectIdChange).not.toHaveBeenCalled();
  });
});

describe('顶栏齿轮的去处', () => {
  /*
   * 设计稿在 top-actions 那颗齿轮旁写着「设置是第七个平行屏，导航栏保持六项，
   * 设置从这里进」。此前这里指向「模型与设置」，而模型配置本来就是顶栏六项之一，
   * 于是齿轮是个重复入口，真正的偏好设置（主题、排版）只剩 Ctrl+K 能找到。
   *
   * 这条守的是那个去处，不是那个图标：图标改成什么都行，跳错屏不行。
   */
  it('齿轮进「设置」，不进「模型与设置」', async () => {
    const user = userEvent.setup();
    const { onOpenPrefs } = renderTopBar({ projectId: 'p1' });
    await user.click(screen.getByRole('button', { name: '设置' }));
    expect(onOpenPrefs).toHaveBeenCalledTimes(1);
  });
});

/*
 * 右侧三个状态胶囊。
 *
 * 这一组是把统计 hook 从组件里提到入参之后才写得出来的：hook 在组件内部时，
 * 测试环境没有 sidecar 连接信息，两个请求必然失败落进 catch，三个值恒为 null。
 * 也就是说这几个胶囊此前只被验过「不崩」，没被验过显示的是什么。
 */
describe('顶栏状态胶囊', () => {
  /*
   * 取不到显示「—」而不是 0：0 是「确实花了 0 元」，— 是「还不知道」。
   * 顶栏是常驻元信息，把「不知道」显示成 0 会让用户以为统计是通的。
   */
  it('还没取到时显示破折号而不是 0', () => {
    renderTopBar({ projectId: 'p1' });
    // Token 与费用在空态共用同一句 title，所以两个一起取、一起断言。
    const pills = screen.getAllByTitle('还没有模型调用记录');
    expect(pills).toHaveLength(2);
    for (const pill of pills) {
      expect(pill.textContent).toContain('—');
      expect(pill.textContent).not.toContain('0');
    }
  });

  it('有数字时按缩写显示', () => {
    renderTopBar({ projectId: 'p1', stats: { totalTokens: 356_071, cost: 0.1234 } });
    // 12_800_000 → 12.8M 这类缩写：顶栏空间小，长数字会把别的胶囊挤掉。
    expect(screen.getByText('356.1K')).not.toBeNull();
    // 小于 1 元多给两位，否则一堆 $0.00 分不出大小。
    expect(screen.getByText('$0.1234')).not.toBeNull();
  });

  /* 金额被低估时要说明，否则用户会把它当账单。 */
  it('有模型没配价格时标注金额被低估', () => {
    renderTopBar({ projectId: 'p1', stats: { cost: 2.5, costIsPartial: true } });
    expect(screen.getByTitle('有模型没填价格，实际花费高于这个数')).not.toBeNull();
  });

  /* Canon 胶囊是唯一需要用户拍板的一项，为 0 时不该占位。 */
  it('没有待确认设定时不显示 Canon 胶囊', () => {
    renderTopBar({ projectId: 'p1', stats: { pendingCanon: 0 } });
    expect(screen.queryByRole('button', { name: /^Canon/ })).toBeNull();
  });

  it('有待确认设定时显示条数并可点开', async () => {
    const user = userEvent.setup();
    renderTopBar({ projectId: 'p1', stats: { pendingCanon: 3 } });
    const pill = screen.getByTitle('3 条设定变更等你确认');
    await user.click(pill);
    expect(pill.textContent).toContain('3');
  });
});
