import { callSidecar } from '@/services/sidecarClient';
import type {
  KnowledgeChunk,
  KnowledgeDeleteResult,
  KnowledgeImportResult,
  KnowledgeOverview,
  KnowledgeReindexResult,
  KnowledgeSearchResult,
} from '@/types/knowledge';

/** 知识库一页的全部状态。空库返回空列表加一句说明，不是错误。 */
export const fetchKnowledgeOverview = (projectId: string) =>
  callSidecar<KnowledgeOverview>(`/api/knowledge/${encodeURIComponent(projectId)}`);

/**
 * 导入一份资料。
 *
 * 走 `FormData` 而不是 JSON：前端拿到的是 `File` 对象，走 JSON 得先 base64，
 * 请求体涨三分之一，而且大文件要先整份读进内存。
 *
 * **不要在这里设 Content-Type。** boundary 由浏览器生成，只有它知道；
 * 手写会让后端按错误的类型解析正文，报一个与真实原因无关的 422。
 * `callSidecar` 对 FormData 刻意跳过补头这一步。
 */
export function importKnowledgeDocument(
  projectId: string,
  file: File,
  category: string,
): Promise<KnowledgeImportResult> {
  const form = new FormData();
  form.append('file', file);
  form.append('category', category);
  return callSidecar<KnowledgeImportResult>(
    `/api/knowledge/${encodeURIComponent(projectId)}/documents`,
    { method: 'POST', body: form },
  );
}

/** 一份资料的切块状态。不返回正文（规格 19.3）。 */
export const fetchKnowledgeChunks = (documentId: string) =>
  callSidecar<KnowledgeChunk[]>(
    `/api/knowledge/documents/${encodeURIComponent(documentId)}/chunks`,
  );

/**
 * 重建这份资料还没索引的块。
 *
 * 只送 pending 与 failed 的块——已经 indexed 的不重复送，否则一次
 * 「重试两块」会变成几百次上游调用。
 */
export const reindexKnowledgeDocument = (documentId: string) =>
  callSidecar<KnowledgeReindexResult>(
    `/api/knowledge/documents/${encodeURIComponent(documentId)}/reindex`,
    { method: 'POST' },
  );

/** 删掉一份资料：向量、切块、库记录、原始文件。 */
export const deleteKnowledgeDocument = (documentId: string) =>
  callSidecar<KnowledgeDeleteResult>(
    `/api/knowledge/documents/${encodeURIComponent(documentId)}`,
    { method: 'DELETE' },
  );

/**
 * 检索测试：拿一句查询词真发一次语义检索。
 *
 * 用 POST 而不是 GET：查询词是用户输入的自由文本，属于创作内容，
 * 放进 URL 会被记进访问日志，长查询还会撞上 URL 长度限制。
 *
 * 未绑定 embedding 时后端返回 200 加 `available=false` 与原因，
 * 不是 5xx——所以这里不需要为「没绑模型」写 catch 分支。
 */
export const searchKnowledge = (
  projectId: string, query: string, limit = 5,
) => callSidecar<KnowledgeSearchResult>(
  `/api/knowledge/${encodeURIComponent(projectId)}/search`,
  { method: 'POST', body: JSON.stringify({ query, limit }) },
);
