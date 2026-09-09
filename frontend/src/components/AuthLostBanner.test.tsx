/**
 * 令牌失效横幅。
 *
 * 测试走真实链路（callSidecar 收到 401/403 → 广播 → 横幅出现），
 * 不 mock onAuthLost：这条链的价值恰恰在「任何一次请求失败都能点亮横幅」，
 * mock 掉中间层就只剩「setState 能让组件渲染」这种废话断言。
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));

import { AuthLostBanner } from '@/components/AuthLostBanner';
import { callSidecar, resetConnection } from '@/services/sidecarClient';

const INJECTED_KEY = '__NOVEL_OS_CONN__';

function jsonResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

describe('AuthLostBanner', () => {
  beforeEach(() => {
    resetConnection();
    (window as unknown as Record<string, unknown>)[INJECTED_KEY] = {
      host: '127.0.0.1', port: 8760, token: 'stale-token', pid: 1, version: '0.1.0',
    };
    vi.stubGlobal('fetch', vi.fn());
  });

  it('默认什么都不渲染', () => {
    const { container } = render(<AuthLostBanner />);
    expect(container.childElementCount).toBe(0);
  });

  it('服务重启（403 invalid_launch_token）后浮现，说明成因并给刷新动作', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse(403, {
      error: 'invalid_launch_token',
      message: '启动令牌无效。',
    }));
    render(<AuthLostBanner />);

    await expect(callSidecar('/api/projects')).rejects.toThrow();

    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain('后端服务重启过');
    // 令牌失效后自动保存也全在失败，不提醒复制就刷新等于替用户丢字。
    expect(banner.textContent).toContain('先复制一份再刷新');
    // getByRole 找不到会直接抛错，取到即证明按钮存在。
    expect(screen.getByRole('button', { name: '刷新页面' })).not.toBeNull();
  });

  it('令牌没注入（401 missing_launch_token）时指向构建产物，不指向刷新', async () => {
    // 这种成因刷新救不回来（页面里根本没有令牌），指错方向会让用户反复白刷新。
    vi.mocked(fetch).mockResolvedValue(jsonResponse(401, {
      error: 'missing_launch_token',
      message: '请求缺少启动令牌请求头。',
    }));
    render(<AuthLostBanner />);

    await expect(callSidecar('/api/projects')).rejects.toThrow();

    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain('构建产物');
    expect(banner.textContent).toContain('serve-web.ps1');
  });

  it('业务层的 403 不触发横幅（错误码对不上）', async () => {
    /*
     * 已提交章节删除被拒之类的业务 403 与令牌无关。把它们也点亮成
     * 「服务重启过」会让用户去做一次毫无意义的刷新，还把真实的中文原因盖掉。
     */
    vi.mocked(fetch).mockResolvedValue(jsonResponse(403, {
      detail: { error: 'chapter_committed', message: '已提交章节不允许这样删除。' },
    }));
    const { container } = render(<AuthLostBanner />);

    await expect(callSidecar('/api/chapters/c1')).rejects.toThrow(/不允许/);

    expect(container.childElementCount).toBe(0);
  });
});
