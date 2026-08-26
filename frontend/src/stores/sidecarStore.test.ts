/**
 * Sidecar 连接状态的重试纪律。
 *
 * ## 为什么补这个文件
 *
 * `checkHealth()` 原先只试一次：失败即进 `error` 态，界面显示「连接后端服务
 * 失败」。而后端的握手行曾经**早于** uvicorn 绑定端口就发出（那段窗口里还夹着
 * 数据库迁移，首次启动最长），于是「刚装完第一次打开」正是最容易撞上的场景。
 *
 * 这个竞态一直被 `backend/tests/test_pyinstaller_sidecar_isolated.py` 里
 * `_wait_for_health` 的 30 秒重试循环兜着，所以后端测试是绿的——测试因为重试
 * 而通过，产品不重试所以会失败。根因已在 `backend/main.py` 修掉（先 listen、
 * 迁移跑完再发握手），这里守住前端这一层的防御。
 *
 * ## 两条方向相反的断言都要有
 *
 * 只测「会重试」的话，把重试次数改成 20 次、间隔改成 5 秒也能通过，而那会让
 * 一个明确的令牌错误拖成一分钟的转圈。所以同时钉住「HTTP 类错误不重试」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchHealth } from '@/services/sidecarClient';
import { useSidecarStore } from '@/stores/sidecarStore';

vi.mock('@/services/sidecarClient', () => ({ fetchHealth: vi.fn() }));

const HEALTH = {
  status: 'ok', version: '0.1.0-phase0', data_dir: 'D:/Novel-OS-Desktop-Data',
} as never;

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  useSidecarStore.setState({ status: 'idle', health: null, errorMessage: null });
});

/**
 * 跑完 checkHealth 并把重试之间的等待推进掉。
 *
 * 用假时钟：真等 150+400+900ms 会让这个文件变成最慢的测试之一，而它测的是
 * 逻辑不是时长。`advanceTimersByTimeAsync` 会在推进时钟的同时让已就绪的
 * microtask 跑完，所以 await 链能推进——`advanceTimersByTime`（同步版）不行。
 */
async function runCheck() {
  const done = useSidecarStore.getState().checkHealth();
  await vi.advanceTimersByTimeAsync(5000);
  await done;
}

describe('冷启动重试（连接类失败）', () => {
  it('第一次连不上、第二次成功：最终是 ready，不闪错误态', async () => {
    vi.mocked(fetchHealth)
      .mockRejectedValueOnce(new Error('调用后端接口 /health 失败：连接被拒'))
      .mockResolvedValueOnce(HEALTH);

    await runCheck();

    expect(useSidecarStore.getState().status).toBe('ready');
    expect(useSidecarStore.getState().errorMessage).toBeNull();
    expect(fetchHealth).toHaveBeenCalledTimes(2);
  });

  it('一直连不上：最终进 error，且把最后一次的中文原因带出来', async () => {
    vi.mocked(fetchHealth).mockRejectedValue(
      new Error('调用后端接口 /health 失败：连接被拒'),
    );

    await runCheck();

    expect(useSidecarStore.getState().status).toBe('error');
    expect(useSidecarStore.getState().errorMessage).toMatch(/连接被拒/);
    /*
     * 次数要有上界。断言「大于 1」证明重试在工作，「不超过 4」证明它不会
     * 无限试下去——后者才是用户真正会感受到的：一个永远转圈、不给结论的界面
     * 比一句「连接失败，点重新检查」更糟。
     */
    expect(vi.mocked(fetchHealth).mock.calls.length).toBeGreaterThan(1);
    expect(vi.mocked(fetchHealth).mock.calls.length).toBeLessThanOrEqual(4);
  });
});

describe('已收到 HTTP 应答的失败不重试', () => {
  it('403（令牌不对）只试一次：多试两次不会变对', async () => {
    vi.mocked(fetchHealth).mockRejectedValue(
      new Error('调用后端接口 /health 失败：HTTP 403'),
    );

    await runCheck();

    expect(useSidecarStore.getState().status).toBe('error');
    expect(fetchHealth).toHaveBeenCalledTimes(1);
    // 原因要原样透出，不能被「连接后端服务失败」这种泛化文案盖掉。
    expect(useSidecarStore.getState().errorMessage).toMatch(/HTTP 403/);
  });

  it('500 同样只试一次：后端在应答，问题不是「还没起来」', async () => {
    vi.mocked(fetchHealth).mockRejectedValue(
      new Error('调用后端接口 /health 失败：HTTP 500'),
    );

    await runCheck();

    expect(fetchHealth).toHaveBeenCalledTimes(1);
    expect(useSidecarStore.getState().status).toBe('error');
  });
});

describe('状态迁移', () => {
  it('开始检查时先进 connecting，并清掉上一次的错误', async () => {
    useSidecarStore.setState({ status: 'error', errorMessage: '上一次的失败' });
    vi.mocked(fetchHealth).mockResolvedValue(HEALTH);

    const done = useSidecarStore.getState().checkHealth();
    // 还没 await 完：此刻应该已经是 connecting 且旧错误已清。
    expect(useSidecarStore.getState().status).toBe('connecting');
    expect(useSidecarStore.getState().errorMessage).toBeNull();

    await vi.advanceTimersByTimeAsync(5000);
    await done;
    expect(useSidecarStore.getState().status).toBe('ready');
  });

  it('成功后 health 落进 store，供状态线显示版本与数据目录', async () => {
    vi.mocked(fetchHealth).mockResolvedValue(HEALTH);
    await runCheck();
    expect(useSidecarStore.getState().health).toEqual(HEALTH);
  });
});
