import { useCallback, useEffect, useState } from 'react';

export const CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY = 'novel-os.cloud-transmission-consent.v1';

function loadConsent(): boolean {
  try {
    return window.localStorage.getItem(CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export interface CloudTransmissionConsentController {
  consented: boolean;
  grant: () => void;
  revoke: () => void;
}

export function useCloudTransmissionConsent(): CloudTransmissionConsentController {
  const [consented, setConsented] = useState(loadConsent);

  useEffect(() => {
    try {
      window.localStorage.setItem(CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY, String(consented));
    } catch {
      // 本地偏好无法写入时，当前会话状态仍保持；不将任何内容转存到其他介质。
    }
  }, [consented]);

  return {
    consented,
    grant: useCallback(() => setConsented(true), []),
    revoke: useCallback(() => setConsented(false), []),
  };
}
