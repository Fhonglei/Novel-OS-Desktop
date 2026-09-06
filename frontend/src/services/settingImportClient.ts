/**
 * 批量导入设定文档的接口调用。
 *
 * 全部经 `callSidecar`（规格 19.2：所有请求必须带启动令牌）。
 *
 * ## 为什么源文本是字符串而不是 FormData
 *
 * 这一层要的是**文本**，不是文件。用户也可能从别处粘贴一段设定过来
 * （根本没有文件），两种来源应当走同一条路。知识库那边导入是 multipart，
 * 因为它要把原始文件落盘留档（规格 25.2）——这条链路不留档。
 *
 * 代价是浏览器要先把文件读成文本，所以编码判断在前端做：`File.text()`
 * 按 UTF-8 解码，用户拿 GBK 存的 markdown 会读出乱码。调用方要在读文件
 * 那一步把这件事说清（见 `SettingImportPanel`）。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  SettingImportChunkResult,
  SettingImportSession,
  SettingImportSummary,
} from '@/types/settingImport';

const q = encodeURIComponent;

/**
 * 建一次导入会话并算好切块计划。**不调用任何模型。**
 *
 * 返回里的 `message` 会报出「这次大约要多少次模型调用」。那是用户在点
 * 「开始」之前唯一需要知道的数字，对按量计费的模型是真金白银——所以
 * 建会话与开跑是两个动作，不合成一个「导入」按钮。
 */
export function planSettingImport(
  projectId: string,
  input: {
    sourceText: string;
    title?: string;
    sourceFormat?: string;
    targetAssetType?: string | null;
    targetChars?: number | null;
  },
): Promise<SettingImportSession> {
  return callSidecar(`/api/projects/${q(projectId)}/setting-imports`, {
    method: 'POST',
    body: JSON.stringify({
      source_text: input.sourceText,
      title: input.title ?? '',
      source_format: input.sourceFormat ?? 'md',
      target_asset_type: input.targetAssetType ?? null,
      target_chars: input.targetChars ?? null,
    }),
  });
}

export function listSettingImports(projectId: string): Promise<SettingImportSummary[]> {
  return callSidecar(`/api/projects/${q(projectId)}/setting-imports`);
}

export function fetchSettingImport(sessionId: string): Promise<SettingImportSession> {
  return callSidecar(`/api/setting-imports/${q(sessionId)}`);
}

/**
 * 跑一块。不给 `chunkId` 时跑序号最小的待办块。
 *
 * 单块抽取失败**不会**走到这个 Promise 的 reject 分支：后端返回 200，
 * 块状态记成 `failed`。这是刻意的——调用方是个循环，reject 会让它停在
 * 第一个坏块上，而正确行为是继续跑下一块。真正的 reject 只有一种：
 * 「设定整理」槽位没绑模型（503），那时每一块都会失败，继续跑是白耗时间。
 */
export function runSettingImportChunk(
  sessionId: string,
  chunkId?: string,
): Promise<SettingImportChunkResult> {
  const query = chunkId !== undefined ? `?chunk_id=${q(chunkId)}` : '';
  return callSidecar(`/api/setting-imports/${q(sessionId)}/run${query}`, {
    method: 'POST',
  });
}

/** 看某一块的原文。给「这块抽错了，我看看它到底写了什么」用。 */
export function fetchSettingImportChunkSource(
  sessionId: string,
  chunkId: string,
): Promise<{ source_text: string }> {
  return callSidecar(
    `/api/setting-imports/${q(sessionId)}/chunks/${q(chunkId)}/source`,
  );
}

/** 停下这次导入。已抽出的提案不动，剩下的块留着可以继续。 */
export function cancelSettingImport(sessionId: string): Promise<SettingImportSession> {
  return callSidecar(`/api/setting-imports/${q(sessionId)}/cancel`, { method: 'POST' });
}

/** 把失败的块放回待办。`skipped` 的块不动——那些确实没有设定。 */
export function retrySettingImportFailures(
  sessionId: string,
): Promise<SettingImportSession> {
  return callSidecar(`/api/setting-imports/${q(sessionId)}/retry-failed`, {
    method: 'POST',
  });
}

/** 删导入记录。**已抽出的提案不删**——那些是用户的东西。 */
export function deleteSettingImport(sessionId: string): Promise<{ message: string }> {
  return callSidecar(`/api/setting-imports/${q(sessionId)}`, { method: 'DELETE' });
}
