import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import { VOICE_CONSENT_KEY as STORAGE_KEY } from '../storage/keys';
import { isConsentActive, type StoredConsent } from './validation';

interface ConsentContextValue {
  consent: StoredConsent | null;
  /** True when a non-expired consent exists; enrollment is blocked otherwise. */
  hasActiveConsent: boolean;
  setConsent: (c: StoredConsent) => void;
  clearConsent: () => void;
}

const ConsentContext = createContext<ConsentContextValue | null>(null);

function load(): StoredConsent | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw) as StoredConsent) : null;
  } catch {
    return null;
  }
}

// TODO(28.2 / 11.x): once auth exists, load the lecturer's consent from the backend
// instead of relying on the session-scoped copy saved after signing.
export function ConsentProvider({ children }: { children: ReactNode }) {
  const [consent, setState] = useState<StoredConsent | null>(load);

  const setConsent = useCallback((c: StoredConsent) => {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(c));
    setState(c);
  }, []);

  const clearConsent = useCallback(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    setState(null);
  }, []);

  const value = useMemo(
    () => ({ consent, hasActiveConsent: isConsentActive(consent), setConsent, clearConsent }),
    [consent, setConsent, clearConsent],
  );

  return <ConsentContext.Provider value={value}>{children}</ConsentContext.Provider>;
}

export function useConsent(): ConsentContextValue {
  const ctx = useContext(ConsentContext);
  if (!ctx) throw new Error('useConsent must be used inside <ConsentProvider>');
  return ctx;
}
