import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { apiFetch } from '../api/client';
import { READ_TIMEOUT_MS, withTimeout } from '../api/timeout';
import { onSignOut, useAuth } from '../auth/AuthContext';
import { applyBranding } from './apply';
import { bundledDefault } from './bundled';
import { clearBrandingCache, storedBrandingOwner, writeBrandingCache } from './cache';
import { BrandingContext, contextFrom, type BrandingStatus } from './brandingContext';
import { firstPaintSnapshot } from './firstPaint';
import { parseEffective, snapshotSignature, type BrandingSnapshot } from './snapshot';

export const EFFECTIVE_PATH = '/api/branding/effective';

interface State {
  snapshot: BrandingSnapshot | null;
  status: BrandingStatus;
}

/**
 * Keeps the signed-in user's Effective_Branding in context and on the page.
 *
 * - The first frame already shows the first-paint branding (`main.tsx`).
 * - After sign-in, `GET /api/branding/effective` runs with a 5 s timeout. A valid body that differs
 *   from the current values is applied and cached. An error, an invalid body or a timeout keeps the
 *   current values and only sets `status` to `error`.
 * - A cache that belongs to another user is removed before anything is applied.
 * - Sign-out resets the page to the bundled Default and removes the cache.
 */
export function BrandingProvider({ children }: { children: ReactNode }) {
  const { user, isAuthenticated, initializing } = useAuth();
  const userId = isAuthenticated && user ? user.id : null;

  const [state, setState] = useState<State>(() => ({ snapshot: firstPaintSnapshot(), status: 'default' }));
  const stateRef = useRef(state);
  const userRef = useRef<string | null>(null);
  const requestRef = useRef(0);

  const commit = useCallback((next: State) => {
    stateRef.current = next;
    setState(next);
  }, []);

  // Apply every snapshot that reaches the state, including the first-paint one.
  useEffect(() => {
    if (state.snapshot) applyBranding(state.snapshot.values);
  }, [state.snapshot]);

  // Accepts an Effective_Branding body for `uid`. Returns false when the body is not valid.
  const accept = useCallback(
    (body: unknown, uid: string): boolean => {
      const next = parseEffective(body);
      if (next === null) return false;
      const current = stateRef.current.snapshot;
      const unchanged = current !== null && snapshotSignature(current) === snapshotSignature(next);
      commit({ snapshot: unchanged ? current : next, status: 'ready' });
      writeBrandingCache(uid, next);
      return true;
    },
    [commit],
  );

  const load = useCallback(
    async (uid: string): Promise<void> => {
      const request = ++requestRef.current;
      commit({ snapshot: stateRef.current.snapshot, status: 'loading' });
      const current = (): boolean => request === requestRef.current && userRef.current === uid;
      try {
        const body = await withTimeout(READ_TIMEOUT_MS, (signal) =>
          apiFetch<unknown>(EFFECTIVE_PATH, { signal }),
        );
        if (!current()) return;
        if (!accept(body, uid)) commit({ snapshot: stateRef.current.snapshot, status: 'error' });
      } catch {
        if (current()) commit({ snapshot: stateRef.current.snapshot, status: 'error' });
      }
    },
    [accept, commit],
  );

  // A signed-in user: drop another user's cache, then fetch this user's branding.
  useEffect(() => {
    if (initializing || userId === null) return;
    userRef.current = userId;
    const owner = storedBrandingOwner();
    if (owner !== null && owner !== userId) {
      clearBrandingCache();
      commit({ snapshot: bundledDefault(), status: 'default' });
    }
    void load(userId);
  }, [userId, initializing, load, commit]);

  // Sign-out and session expiry: forget the user's branding before the sign-in page renders.
  useEffect(
    () =>
      onSignOut(() => {
        userRef.current = null;
        requestRef.current += 1;
        clearBrandingCache();
        commit({ snapshot: bundledDefault(), status: 'default' });
      }),
    [commit],
  );

  const refresh = useCallback(async (): Promise<void> => {
    const uid = userRef.current;
    if (uid !== null) await load(uid);
  }, [load]);

  // The Branding_Editor hands over the body of a confirmed save. A response that started before
  // the save is no longer current, so it is ignored.
  const applyEffective = useCallback(
    (body: unknown): boolean => {
      const uid = userRef.current;
      if (uid === null) return false;
      requestRef.current += 1;
      return accept(body, uid);
    },
    [accept],
  );

  const value = useMemo(
    () => contextFrom(state.snapshot, state.status, { refresh, applyEffective }),
    [state.snapshot, state.status, refresh, applyEffective],
  );

  return <BrandingContext.Provider value={value}>{children}</BrandingContext.Provider>;
}
