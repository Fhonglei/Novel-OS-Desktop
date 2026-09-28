/** 本地草稿只保护尚未创建版本的编辑，不改变服务端生效版本。 */
export interface PromptDraft {
  content: string;
  newVersion: string;
}

export interface PromptDrafts {
  lastVersion: string;
  versions: Record<string, PromptDraft>;
}

export const PROMPT_DRAFT_STORAGE_PREFIX = 'novel-os.promptDraft.v1:';

// 存储不可用时仍保留当前会话的草稿，页面会提醒刷新前先保存。
const memoryDrafts = new Map<string, PromptDrafts>();
const memoryOnly = new Set<string>();

function keyOf(agentId: string) {
  return PROMPT_DRAFT_STORAGE_PREFIX + encodeURIComponent(agentId);
}

export function promptDraftIsMemoryOnly(agentId: string): boolean {
  return memoryOnly.has(agentId);
}

export function readPromptDrafts(agentId: string): PromptDrafts {
  if (memoryOnly.has(agentId)) return memoryDrafts.get(agentId) ?? { lastVersion: '', versions: {} };
  try {
    const raw = window.localStorage.getItem(keyOf(agentId));
    if (raw === null) return { lastVersion: '', versions: {} };
    const value: unknown = JSON.parse(raw);
    if (value === null || typeof value !== 'object') return { lastVersion: '', versions: {} };
    const source = value as Record<string, unknown>;
    const versions: Record<string, PromptDraft> = {};
    if (source.versions !== null && typeof source.versions === 'object') {
      for (const [version, draft] of Object.entries(source.versions)) {
        if (draft === null || typeof draft !== 'object') continue;
        const record = draft as Record<string, unknown>;
        if (/^v\d+$/.test(version) && typeof record.content === 'string'
          && typeof record.newVersion === 'string') {
          versions[version] = { content: record.content, newVersion: record.newVersion };
        }
      }
    }
    return {
      lastVersion: typeof source.lastVersion === 'string' ? source.lastVersion : '',
      versions,
    };
  } catch {
    return memoryDrafts.get(agentId) ?? { lastVersion: '', versions: {} };
  }
}

export function writePromptDraft(
  agentId: string, version: string, draft: PromptDraft | null,
): boolean {
  const current = readPromptDrafts(agentId);
  const versions = { ...current.versions };
  if (draft === null) delete versions[version];
  else versions[version] = draft;
  const next = {
    versions,
    lastVersion: draft === null
      ? (current.lastVersion === version ? Object.keys(versions).at(-1) ?? '' : current.lastVersion)
      : version,
  };
  memoryDrafts.set(agentId, next);
  try {
    if (Object.keys(versions).length === 0) window.localStorage.removeItem(keyOf(agentId));
    else window.localStorage.setItem(keyOf(agentId), JSON.stringify(next));
    memoryOnly.delete(agentId);
    return true;
  } catch {
    memoryOnly.add(agentId);
    return false;
  }
}
