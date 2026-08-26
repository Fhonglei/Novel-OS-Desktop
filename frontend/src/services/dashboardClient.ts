import { callSidecar } from '@/services/sidecarClient';
import type { DashboardResponse } from '@/types/dashboard';

/** 首页驾驶舱数据（规格 18.1）。 */
export const fetchDashboard = () => callSidecar<DashboardResponse>('/api/dashboard');
