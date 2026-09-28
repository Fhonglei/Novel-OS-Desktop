import type { ModelConnectionTest } from '@/features/settings/modelConnectionTests';

export function ModelConnectionResult({ test }: { test: ModelConnectionTest | undefined }) {
  if (!test) return null;
  const success = test.result?.success === true && test.error === null;
  return <div className={`mcard-test ${success ? 'is-ok' : 'is-bad'}`} role={success ? 'status' : 'alert'}>
    <span className="hint">最近连接测试 · {test.providerName}</span>
    <b>{success ? '可用' : '不可用'}
      {test.result?.latency_ms != null && <span className="slug">{test.result.latency_ms}ms</span>}
    </b>
    {!success && <span className="why">{test.error ?? test.result?.message}</span>}
  </div>;
}
