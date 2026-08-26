import { callSidecar } from '@/services/sidecarClient';
import type { StatsResponse } from '@/types/stats';

/**
 * 一个项目的作者视角统计（规格 18.1）。
 *
 * 与模型中心的 `/api/usage/summary` 分工：那边是 token 与费用，这边是
 * 「我写了多少」（navDestinations 边界 3）。
 */
export const fetchProjectStats = (projectId: string) =>
  callSidecar<StatsResponse>(`/api/projects/${encodeURIComponent(projectId)}/stats`);
