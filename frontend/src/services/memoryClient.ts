import { callSidecar } from '@/services/sidecarClient';
import type {
  EmbeddingTestResult, IndexRebuildResult, MemorySystemStatus,
} from '@/types/memory';

/** 记忆系统状态（规格 3.1、11.2）。 */
export const fetchMemoryStatus = (projectId?: string) =>
  callSidecar<MemorySystemStatus>(`/api/memory/status${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`);

/**
 * 绑定 / 解绑 embedding 槽位。传 null 解绑。
 *
 * 走这条而不是通用的 `PUT /api/capability-bindings/embedding`，是因为这条
 * 还管向量索引那一侧的事（维度指纹、换模型要重建）。
 *
 * 「只有这条会校验是不是 embedding 模型」的说法**已经过时**：那个校验原先
 * 只在这条路上，于是通用接口能把聊天模型绑进 embedding 槽位（实测一个返回
 * 409、另一个返回 200）。校验已经下沉到 `ModelConfigStore.bind_capability_slot`
 * 这个咽喉点，两条路现在过同一道闸、给同一句文案。
 */
export const bindEmbeddingModel = (modelConfigId: string | null) =>
  callSidecar<MemorySystemStatus>('/api/memory/embedding', {
    method: 'PUT',
    body: JSON.stringify({ model_config_id: modelConfigId }),
  });

/** 实测一次 embedding 调用，返回实际向量维度（规格 25.1.1 第 4 条）。 */
export const testEmbeddingModel = () =>
  callSidecar<EmbeddingTestResult>('/api/memory/embedding/test', { method: 'POST' });

/**
 * 重建这个项目的向量索引。
 *
 * 后端同步执行并返回实际索引条数，不是「已开始」：只入队的接口会让用户
 * 看到成功提示而检索照样命不中。换 embedding 模型（维度变了）之后必须重建，
 * 状态里的 `rebuild_required` 就是这个信号。
 */
export const rebuildProjectIndex = (projectId: string) =>
  callSidecar<IndexRebuildResult>(
    `/api/memory/projects/${encodeURIComponent(projectId)}/rebuild`,
    { method: 'POST' },
  );
