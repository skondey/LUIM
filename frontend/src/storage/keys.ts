/**
 * LUIM browser storage keys (Req 6.8, 6.9). The prefixes are fixed and do not depend on
 * any Branding_Field. The legacy prefixes are known only to migrateKeys.ts.
 */

/** Prefix of the per-user preferences kept in localStorage. */
export const LUIM_PREF_PREFIX = 'luim.pref.';
/** Prefix of the sidebar collapsed preference kept in localStorage. */
export const LUIM_SIDEBAR_PREFIX = 'luim.sidebar.';
/** Prefix of the voice consent draft kept in sessionStorage. */
export const LUIM_VOICE_PREFIX = 'luim.voice.';

/** Preference key scoped to one user: `luim.pref.<name>.<uid>`, or `.anon` without a user id. */
export function prefKey(name: string, userId?: string | null): string {
  return `${LUIM_PREF_PREFIX}${name}.${userId || 'anon'}`;
}

/** Sidebar collapsed state, stored as `"1"` or `"0"`. */
export const SIDEBAR_COLLAPSED_KEY = `${LUIM_SIDEBAR_PREFIX}collapsed`;

/** Voice consent draft (JSON), kept for the browser session. */
export const VOICE_CONSENT_KEY = `${LUIM_VOICE_PREFIX}consent`;

/** User id of the cached Effective_Branding in localStorage. */
export const BRANDING_OWNER_KEY = 'luim.branding.owner';

/** Cached Effective_Branding of one user in localStorage. */
export function brandingCacheKey(userId: string): string {
  return `luim.branding.cache.${userId}`;
}
