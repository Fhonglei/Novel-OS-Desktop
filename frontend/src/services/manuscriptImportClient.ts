import { callSidecar } from '@/services/sidecarClient';
import type {
  ManuscriptImportChoice,
  ManuscriptImportPreview,
  ManuscriptImportResult,
} from '@/types/manuscriptImport';

/*
 * 两个请求都走 FormData 传文件本体，不在前端 `file.text()`：
 * 那只会按 UTF-8 读，而旧稿 txt 大量是 GBK，解码要在后端拿着原始字节做。
 *
 * 不要在这里设 Content-Type——boundary 只有浏览器知道（见 knowledgeClient）。
 */

const base = (projectId: string) =>
  `/api/projects/${encodeURIComponent(projectId)}/manuscript-imports`;

/** 预览分章结果。不写库、不调模型。 */
export function previewManuscriptImport(
  projectId: string,
  file: File,
): Promise<ManuscriptImportPreview> {
  const form = new FormData();
  form.append('file', file);
  return callSidecar<ManuscriptImportPreview>(`${base(projectId)}/preview`, {
    method: 'POST',
    body: form,
  });
}

/**
 * 确认导入。要再传一次同一个文件：预览不落库，后端重切一遍并用
 * `fingerprint` 核对，对不上就 409，一章都不写。
 */
export function commitManuscriptImport(
  projectId: string,
  file: File,
  choice: ManuscriptImportChoice,
): Promise<ManuscriptImportResult> {
  const form = new FormData();
  form.append('file', file);
  form.append('fingerprint', choice.fingerprint);
  form.append('volume_id', choice.volumeId ?? '');
  form.append('new_volume_title', choice.newVolumeTitle);
  form.append('excluded', choice.excluded.join(','));
  return callSidecar<ManuscriptImportResult>(base(projectId), { method: 'POST', body: form });
}
