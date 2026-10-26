import type { ModelConnectionTest } from '@/features/settings/modelConnectionTests';

export function ModelConnectionResult({ test }: { test: ModelConnectionTest | undefined }) {
  if (!test) return <div className="mcard-test"><span className="hint">连接尚未测试</span></div>;
  const success = test.result?.success === true && test.error === null;
  return <div className={`mcard-test ${success ? 'is-ok' : 'is-bad'}`} role={success ? 'status' : 'alert'}>
    <span className="hint">最近连接测试 · {test.providerName}</span>
    <b>{success ? '连接通过' : '连接失败'}
      {test.result?.latency_ms != null && <span className="slug">{test.result.latency_ms}ms</span>}
    </b>
    {!success && <span className="why">{test.error ?? test.result?.message}</span>}
  </div>;
}
