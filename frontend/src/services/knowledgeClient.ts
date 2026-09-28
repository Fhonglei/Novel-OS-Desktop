import { callSidecar } from '@/services/sidecarClient';
import type {
  KnowledgeChunk,
  KnowledgeDeleteResult,
  KnowledgeDocumentContent,
  KnowledgeEmbeddingOption,
  KnowledgeImportResult,
  KnowledgeLibrary,
  KnowledgeLibraryDeleteResult,
  KnowledgeLibraryEmbeddingResult,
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

/**
 * 从一个网址导入资料。
 *
 * 取页在后端做，不在这里：webview 里取任意站点会撞上 CSP 与 CORS，而放宽
 * 那两者是明令禁止的。后端那一侧对地址做了完整校验（协议、回环、内网、
 * 重定向每一跳），理由记在 `backend/services/web_fetcher.py` 的头部。
 *
 * 这是本程序唯一一处会去访问用户临时输入的地址的功能。
 */
export const importKnowledgeFromUrl = (
  projectId: string,
  url: string,
  category: string,
) => callSidecar<KnowledgeImportResult>(
  `/api/knowledge/${encodeURIComponent(projectId)}/documents/from-url`,
  { method: 'POST', body: JSON.stringify({ url, category }) },
);

/** 一份资料的切块状态。不返回正文（规格 19.3）。 */
export const fetchKnowledgeChunks = (documentId: string) =>
  callSidecar<KnowledgeChunk[]>(
    `/api/knowledge/documents/${encodeURIComponent(documentId)}/chunks`,
  );

/** 打开原文时才读取，作品归属由服务端校验。 */
export const fetchKnowledgeDocumentContent = (projectId: string, documentId: string) =>
  callSidecar<KnowledgeDocumentContent>(
    `/api/knowledge/${encodeURIComponent(projectId)}/documents/${encodeURIComponent(documentId)}/content`,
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
  projectId: string,
  query: string,
  limit = 5,
  /**
   * 只在这几个库里检索。省略 = 用各库自己的检索开关（默认范围）。
   *
   * 显式传值时后端**不看开关**：那是用户这一次明确要的范围，
   * 否则界面上的「只在这个库里搜」会在库的开关关着时静默返回空。
   */
  libraryIds?: string[],
) => callSidecar<KnowledgeSearchResult>(
  `/api/knowledge/${encodeURIComponent(projectId)}/search`,
  {
    method: 'POST',
    body: JSON.stringify(
      libraryIds === undefined
        ? { query, limit }
        : { query, limit, library_ids: libraryIds },
    ),
  },
);

/** 这个项目的知识库清单。内置库由后端懒补，首次调用会写库。 */
export const fetchKnowledgeLibraries = (projectId: string) =>
  callSidecar<KnowledgeLibrary[]>(
    `/api/knowledge/${encodeURIComponent(projectId)}/libraries`,
  );

/** 新建一个知识库。重名时后端返回 400 加中文说明。 */
export const createKnowledgeLibrary = (
  projectId: string,
  name: string,
  description = '',
) => callSidecar<KnowledgeLibrary>(
  `/api/knowledge/${encodeURIComponent(projectId)}/libraries`,
  { method: 'POST', body: JSON.stringify({ name, description }) },
);

/**
 * 改一个知识库。只改传进来的字段。
 *
 * 用 PATCH 而不是 PUT：左栏点一下开关就是只改 `retrieval_enabled`，
 * 而 PUT 要求回传全部字段——手上那份可能已经过期，于是一次开关会顺带把
 * 别处刚改的名字覆盖回去。
 */
export const updateKnowledgeLibrary = (
  projectId: string,
  libraryId: string,
  patch: { name?: string; description?: string; retrieval_enabled?: boolean },
) => callSidecar<KnowledgeLibrary>(
  `/api/knowledge/${encodeURIComponent(projectId)}`
  + `/libraries/${encodeURIComponent(libraryId)}`,
  { method: 'PATCH', body: JSON.stringify(patch) },
);

/** 能给知识库绑的 embedding 模型候选（迁移 022）。 */
export const fetchEmbeddingOptions = (projectId: string) =>
  callSidecar<KnowledgeEmbeddingOption[]>(
    `/api/knowledge/${encodeURIComponent(projectId)}/embedding-options`,
  );

/**
 * 给一个库指定 embedding 模型。`null` = 改回跟随全局槽位。
 *
 * 用 PUT 而不是 PATCH：这里只有一个字段，且 `null` 是有含义的值
 * （「跟随全局」）而不是「不改」。PATCH 的语义下没法表达改成 null，
 * 而那正是用户要做的一件事。
 *
 * 改绑会把这个库的切块标成待索引并清掉旧向量——结果里带着数量，要显示出来。
 */
export const setLibraryEmbedding = (
  projectId: string,
  libraryId: string,
  modelConfigId: string | null,
) => callSidecar<KnowledgeLibraryEmbeddingResult>(
  `/api/knowledge/${encodeURIComponent(projectId)}`
  + `/libraries/${encodeURIComponent(libraryId)}/embedding`,
  { method: 'PUT', body: JSON.stringify({ model_config_id: modelConfigId }) },
);

/** 删掉一个知识库。里面的资料迁到「外部资料」，**不删**。 */
export const deleteKnowledgeLibrary = (projectId: string, libraryId: string) =>
  callSidecar<KnowledgeLibraryDeleteResult>(
    `/api/knowledge/${encodeURIComponent(projectId)}`
    + `/libraries/${encodeURIComponent(libraryId)}`,
    { method: 'DELETE' },
  );
