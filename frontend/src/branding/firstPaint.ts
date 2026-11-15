/**
 * Which branding the first frame uses (design "Dashboard start and first paint"; Req 26.2, 26.3).
 *
 * A valid cache for the stored owner is used on dashboard paths. Public pages, and every case where
 * the cache is missing, owned by someone else, or invalid, use the bundled Default_Branding. The
 * choice is made before `createRoot().render()`, so the first frame already has the right colours.
 */
import { bundledDefault } from './bundled';
import { readBrandingCache, storedBrandingOwner } from './cache';
import { type BrandingSnapshot } from './snapshot';

/** Path prefixes of Public_Pages. A signed-in user's cache is not applied on these. */
const PUBLIC_PREFIXES: readonly string[] = [
  '/sign-in',
  '/sign-up',
  '/verify',
  '/reset',
  '/legal',
  '/pricing',
  '/login',
  '/reset-password',
];

/** True when `pathname` is one of the Public_Pages. */
export function isPublicPath(pathname: string): boolean {
  return PUBLIC_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`) || pathname.startsWith(`${prefix}?`),
  );
}

/** The snapshot for the first frame, or `null` when neither the cache nor the bundled Default is usable. */
export function firstPaintSnapshot(pathname: string = window.location.pathname): BrandingSnapshot | null {
  try {
    if (!isPublicPath(pathname)) {
      const owner = storedBrandingOwner();
      const cached = owner === null ? null : readBrandingCache(owner);
      if (cached !== null) return cached;
    }
  } catch {
    // Fall through to the bundled Default.
  }
  return bundledDefault();
}
