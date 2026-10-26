import { useEffect, useRef, useState } from 'react';
import { claimWorkspaceCommand, commandEndpoint, receiptWorkspaceCommand, type NavigateWorkspace, type WorkspaceNavigation } from '@/services/workspaceCommandClient';

export function WorkspaceNavigationCommand({ sessionId, taskId, stepId, commandHash, target, navigate }: {
  sessionId: string; taskId: string; stepId: string; commandHash: string; target: WorkspaceNavigation; navigate?: NavigateWorkspace | undefined;
}) {
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const handler = useRef(navigate);
  handler.current = navigate;
  const signature = JSON.stringify(target);
  useEffect(() => {
    let active = true;
    async function apply() {
      if (!handler.current) { setError('当前界面无法定位目标，请在创作工作台继续。'); return; }
      try {
        if (!navigator.locks) throw new Error('当前浏览器不支持导航互斥，请升级浏览器后继续。');
        await navigator.locks.request('novel-os:assistant-navigation', async () => {
          if (!active) return;
          const endpoint = commandEndpoint(sessionId, taskId, stepId);
          const claim = await claimWorkspaceCommand(endpoint, commandHash);
          if (!active || claim.completed) return;
          const marker = `novel-os.navigation.${stepId}`;
          if (localStorage.getItem(marker) !== commandHash) {
            if (!await handler.current!(JSON.parse(signature) as WorkspaceNavigation, () => active)) throw new Error('目标尚未打开，请先处理未保存编辑，再重试。');
            localStorage.setItem(marker, commandHash);
          }
          await receiptWorkspaceCommand(endpoint, commandHash, claim.claim_id, JSON.parse(signature));
          if (active) setError('');
        });
      } catch (e) { if (active) setError(e instanceof Error ? e.message : '打开目标失败，请重试。'); }
    }
    void apply();
    return () => { active = false; };
  }, [sessionId, taskId, stepId, commandHash, signature, retry]);
  return error ? <div><p role="alert">{error}</p><button className="btn small" type="button" onClick={() => setRetry(n => n + 1)}>重试打开目标</button></div> : <p className="hint">正在打开目标并核对结果…</p>;
}
