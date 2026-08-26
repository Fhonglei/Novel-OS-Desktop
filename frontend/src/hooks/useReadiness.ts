import { useCallback, useEffect, useState } from 'react';

import { getReadiness } from '@/services/modelsClient';
import type { ReadinessReport } from '@/types/models';

export interface ReadinessController {
  readiness: ReadinessReport | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
}

export function useReadiness(): ReadinessController {
  const [readiness, setReadiness] = useState<ReadinessReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setReadiness(await getReadiness());
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取模型就绪状态失败。');
      setReadiness(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  return { readiness, loading, error, refresh };
}
