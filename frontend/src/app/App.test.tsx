/**
 * provider_type 从 App 一路传到发送门禁的接线测试。
 *
 * ## 这个文件守的是什么
 *
 * 「本地模型不需要云端传输告知，云端模型必须先同意」这条判断本身有单元测试
 * （`requiresCloudConsent`）。这里守的是另一件事：那个判断结果有没有真的
 * 走完整条 props 链到达用户按得到的那个按钮。判断对了但线断了，
 * 用户看到的仍然是一个不该能点的发送按钮。
 *
 * ## 链路换了，意图没换
 *
 * 改版前：App → DesktopShell → CenterWorkspace → StudioWorkspace，
 * 要先点中栏「AI Studio」标签才能看到输入框。
 * 现在：App → DesktopShell → AiDock → Composer，AI 坞常驻右栏
 * （`dockMode: 'assistant'`），不必先切标签。
 *
 * 断言仍然落在「发送按钮能不能按」加「拦下时说不说得清原因」上，
 * 没有降级成「组件渲染成功」。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '@/app/App';
import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import { DEFAULT_LAYOUT, type LayoutController } from '@/hooks/usePersistentLayout';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ActiveModelController } from '@/hooks/useActiveModel';
import type { ThemeController } from '@/hooks/useTheme';
import { useActiveModel } from '@/hooks/useActiveModel';

vi.mock('@/features/phase8/Phase8Workspace', () => ({ Phase8Workspace: () => null }));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => null }));
vi.mock('@/features/settings/ModelSettingsPanel', () => ({ ModelSettingsPanel: () => null }));
vi.mock('@/hooks/useActiveModel', () => ({ useActiveModel: vi.fn() }));
vi.mock('@/hooks/useCloudTransmissionConsent', () => ({ useCloudTransmissionConsent: vi.fn() }));
vi.mock('@/hooks/useOperation', () => ({ useOperation: vi.fn() }));
vi.mock('@/hooks/usePersistentLayout', async importOriginal => ({
  ...(await importOriginal<typeof import('@/hooks/usePersistentLayout')>()),
  usePersistentLayout: vi.fn(),
}));
vi.mock('@/hooks/useReadiness', () => ({ useReadiness: vi.fn() }));
vi.mock('@/hooks/useTheme', () => ({ useTheme: vi.fn() }));
vi.mock('@/stores/sidecarStore', () => ({ useSidecarStore: () => ({ status: 'ready', health: { version: '1.0.0' }, errorMessage: null, checkHealth: vi.fn() }) }));
// 顶栏的项目选择器会真的请求 /api/projects。这个文件测的是 provider_type
// 的传递，所以只给一个固定项目，让选择器有得选。
vi.mock('@/services/novelClient', () => ({
  listProjects: vi.fn(async () => [{ project_id: 'p1', title: '项目一', volume_count: 0, chapter_count: 0 }]),
  createProject: vi.fn(),
  listVolumes: vi.fn(async () => []),
  createVolume: vi.fn(),
  listChapters: vi.fn(async () => []),
  createChapter: vi.fn(),
  loadVolumeTree: vi.fn(async () => []),
}));
vi.mock('@/services/chatClient', () => ({
  confirmAction: vi.fn(), createSession: vi.fn(), deleteSession: vi.fn(), executeAction: vi.fn(), listMessages: vi.fn(async () => []),
  listSessions: vi.fn(async () => []), rejectAction: vi.fn(), sendMessage: vi.fn(), streamMessages: vi.fn(),
}));
// 顶栏常驻模型名会拉一次 Agent 列表；这个文件不测它，给个空列表就够。
vi.mock('@/services/modelsClient', () => ({ listAgents: vi.fn(async () => []) }));

const layout: LayoutController = {
  layout: DEFAULT_LAYOUT,
  setWidth: vi.fn(),
  nudgeWidth: vi.fn(),
  toggleCollapsed: vi.fn(),
  setDockMode: vi.fn(),
  toggleFocusMode: vi.fn(),
};
const readiness: ReadinessController = { readiness: { ready: true, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] }, loading: false, error: null, refresh: vi.fn(async () => {}) };
const cloudTransmission: CloudTransmissionConsentController = { consented: false, grant: vi.fn(), revoke: vi.fn() };
const operation: OperationController = { busy: false, operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false }, entries: [], run: vi.fn(), cancel: vi.fn(), beginBusy: vi.fn(), endBusy: vi.fn(), reportNotice: vi.fn(), reportError: vi.fn(), clearConsole: vi.fn() };
const theme: ThemeController = {
  mode: 'dark', theme: 'dark', setTheme: vi.fn(), toggleTheme: vi.fn(),
};

const CONSENT_NOTICE = '请先在设置中同意云端传输告知。';

/**
 * 渲染 App，选中项目，在 AI 坞输入一句话，交出发送按钮。
 *
 * 打字这一步不能省：发送按钮在内容为空时本来就是禁用的，
 * 不打字的话「被门禁拦住」与「还没写东西」两种情况长得一模一样，
 * 断言就废了。
 */
async function renderDock(providerType: ActiveModelController['providerType']) {
  vi.mocked(useActiveModel).mockReturnValue({
    providerType,
    // 这一组用例只关心 provider_type 接到闸门上没有，模型名给个固定值。
    wireModelId: providerType ? 'wire-model-id' : null,
    loading: false, error: providerType ? null : '读取失败', refresh: vi.fn(async () => {}),
  });
  const user = userEvent.setup();
  render(<App initialPlace="workspace" />);

  // 项目与章节切换器收进了浮层，先点开。等项目列表落地后再选：
  // 选项是异步来的，直接 selectOptions 会选到一个还不存在的值。
  await user.click(screen.getByLabelText('切换项目与章节'));
  await screen.findByRole('option', { name: '项目一' });
  await user.selectOptions(screen.getByLabelText('选择项目'), 'p1');

  const composer = screen.getByLabelText('输入消息');
  await user.type(composer, '测试');
  await waitFor(() => expect((composer as HTMLTextAreaElement).value).toBe('测试'));
  return screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;
}

describe('App 的 AI 坞 provider_type 接线', () => {
  beforeEach(async () => {
    const [{ useCloudTransmissionConsent }, { useOperation }, { usePersistentLayout }, { useReadiness }, { useTheme }] = await Promise.all([
      import('@/hooks/useCloudTransmissionConsent'), import('@/hooks/useOperation'), import('@/hooks/usePersistentLayout'), import('@/hooks/useReadiness'), import('@/hooks/useTheme'),
    ]);
    vi.mocked(useCloudTransmissionConsent).mockReturnValue(cloudTransmission);
    vi.mocked(useOperation).mockReturnValue(operation);
    vi.mocked(usePersistentLayout).mockReturnValue(layout);
    vi.mocked(useReadiness).mockReturnValue(readiness);
    vi.mocked(useTheme).mockReturnValue(theme);
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  it('local 真实传入 App→DesktopShell→AiDock→Composer 后无需云端同意', async () => {
    const send = await renderDock('local');
    expect(send.disabled).toBe(false);
    // 本地模型不该被云端告知拦住，那句提示一次都不该出现。
    expect(screen.queryByText(CONSENT_NOTICE)).toBeNull();
  });

  it.each(['anthropic', 'openai', 'custom'] as const)('%s 真实传入后未同意时阻断发送', async providerType => {
    const send = await renderDock(providerType);
    expect(send.disabled).toBe(true);
    // 原因要能被看到，也要挂在按钮上——用户先摸到的是那个按不动的按钮。
    expect(send.title).toBe(CONSENT_NOTICE);
    // 同一句只渲染一次：起始区再复述一遍是缺陷 B3。
    expect(screen.getAllByText(CONSENT_NOTICE).length).toBe(1);
  });

  it('未知或读取失败时保持保守门禁', async () => {
    const send = await renderDock(null);
    expect(send.disabled).toBe(true);
    expect(send.title).toBe(CONSENT_NOTICE);
    expect(screen.getAllByText(CONSENT_NOTICE).length).toBe(1);
  });
});
