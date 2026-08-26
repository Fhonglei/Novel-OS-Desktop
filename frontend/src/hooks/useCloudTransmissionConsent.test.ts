import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY, useCloudTransmissionConsent } from '@/hooks/useCloudTransmissionConsent';

describe('useCloudTransmissionConsent', () => {
  it('同意与撤回只保存布尔状态', () => {
    const { result } = renderHook(() => useCloudTransmissionConsent());
    expect(result.current.consented).toBe(false);
    act(() => result.current.grant());
    expect(result.current.consented).toBe(true);
    expect(window.localStorage.getItem(CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY)).toBe('true');
    act(() => result.current.revoke());
    expect(result.current.consented).toBe(false);
    expect(window.localStorage.getItem(CLOUD_TRANSMISSION_CONSENT_STORAGE_KEY)).toBe('false');
  });
});
