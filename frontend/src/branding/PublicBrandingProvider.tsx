import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { READ_TIMEOUT_MS, withTimeout } from '../api/timeout';
import { apiUrl } from '../api/origin';
import { applyBranding } from './apply';
import { bundledDefault } from './bundled';
import { BrandingContext, contextFrom, useBranding, type BrandingStatus } from './brandingContext';
import { parsePublicFields, type BrandingSnapshot } from './snapshot';

export const PUBLIC_BRANDING_PATH = '/api/branding/public';

interface State {
  /** The 16 public values of the last valid response, or `null` before one arrives. */
  fields: Record<string, unknown> | null;
  status: BrandingStatus;
}

/** The bundled Default with the public values laid over it. Without public values, the Default. */
function publicSnapshot(fields: Record<string, unknown> | null): BrandingSnapshot | null {
  const base = bundledDefault();
  if (base === null || fields === null) return base;
  return { ...base, values: { ...base.values, ...fields } };
}

/**
 * Branding for the Public_Pages. The first frame shows the bundled Default_Branding. Then
 * `GET /api/branding/public` runs with a 5 s timeout and an `If-None-Match` from the last valid
 * response, so an unchanged Org branding answers 304. An error keeps the Default values.
 *
 * When the page unmounts, the branding of the enclosing provider is applied again, so the dashboard
 * does not keep the Org's public colours.
 */
export function PublicBrandingProvider({ children }: { children: ReactNode }) {
  const outer = useBranding();
  const outerRef = useRef(outer);
  useEffect(() => {
    outerRef.current = outer;
  }, [outer]);

  const [state, setState] = useState<State>({ fields: null, status: 'default' });
  const etagRef = useRef<string | null>(null);
  const fieldsRef = useRef<Record<string, unknown> | null>(null);
  const requestRef = useRef(0);

  const load = useCallback(async (): Promise<void> => {
    const request = ++requestRef.current;
    const current = (): boolean => request === requestRef.current;
    setState((previous) => ({ ...previous, status: 'loading' }));
    try {
      const headers: Record<string, string> = { Accept: 'application/json' };
      if (etagRef.current !== null && fieldsRef.current !== null) headers['If-None-Match'] = etagRef.current;
      const response = await withTimeout(READ_TIMEOUT_MS, (signal) =>
        fetch(apiUrl(PUBLIC_BRANDING_PATH), { headers, signal }),
      );
      if (!current()) return;
      if (response.status === 304 && fieldsRef.current !== null) {
        setState({ fields: fieldsRef.current, status: 'ready' });
        return;
      }
      if (!response.ok) throw new Error(`status ${response.status}`);
      const body: unknown = await withTimeout(READ_TIMEOUT_MS, () => response.json());
      if (!current()) return;
      const fields = parsePublicFields(body);
      if (fields === null) {
        setState((previous) => ({ ...previous, status: 'error' }));
        return;
      }
      fieldsRef.current = fields;
      etagRef.current = response.headers.get('ETag');
      setState({ fields, status: 'ready' });
    } catch {
      if (current()) setState((previous) => ({ ...previous, status: 'error' }));
    }
  }, []);

  useEffect(() => {
    void load();
    return () => {
      requestRef.current += 1;
    };
  }, [load]);

  const snapshot = useMemo(() => publicSnapshot(state.fields), [state.fields]);

  useEffect(() => {
    if (snapshot) applyBranding(snapshot.values);
  }, [snapshot]);

  useEffect(
    () => () => {
      applyBranding(outerRef.current.values);
    },
    [],
  );

  const applyEffective = useCallback(() => false, []);

  const value = useMemo(
    () => contextFrom(snapshot, state.status, { refresh: load, applyEffective }),
    [snapshot, state.status, load, applyEffective],
  );

  return <BrandingContext.Provider value={value}>{children}</BrandingContext.Provider>;
}
