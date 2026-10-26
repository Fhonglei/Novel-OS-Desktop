import { callSidecar } from './sidecarClient';

export interface WorkspaceNavigation {
  view: string;
  chapter_id: string | null;
  asset_id?: string;
  asset_type?: string;
  document_id?: string;
  job_id?: string;
}
export type NavigateWorkspace = (target: WorkspaceNavigation, active: () => boolean) => Promise<boolean>;

export function commandEndpoint(session: string, task: string, step: string) {
  return `/api/chat/sessions/${encodeURIComponent(session)}/tasks/${encodeURIComponent(task)}/commands/${encodeURIComponent(step)}`;
}

export async function claimWorkspaceCommand(endpoint: string, commandHash: string) {
  const key = 'novel-os.command-device';
  let device = localStorage.getItem(key);
  if (!device) { device = crypto.randomUUID(); localStorage.setItem(key, device); }
  return callSidecar<{ claim_id: string; completed: boolean }>(`${endpoint}/claim`, {
    method: 'POST', body: JSON.stringify({ command_hash: commandHash, device_id: device }),
  });
}

export function receiptWorkspaceCommand(endpoint: string, hash: string, claim: string, observed: unknown) {
  return callSidecar(`${endpoint}/receipt`, {
    method: 'POST', body: JSON.stringify({ command_hash: hash, claim_id: claim, observed }),
  });
}
