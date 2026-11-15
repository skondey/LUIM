/**
 * The cached Effective_Branding of the signed-in user (Req 26.4, 26.6).
 *
 * Two keys in localStorage: `luim.branding.owner` holds the user id the cache belongs to, and
 * `luim.branding.cache.<userId>` holds `{v: 1, user_id, saved_at, effective}`. A record is used
 * only when its version is 1, its user id matches the key, and its `effective` body passes
 * `parseEffective`. Every function here returns a safe value instead of throwing.
 */
import { BRANDING_OWNER_KEY, brandingCacheKey } from '../storage/keys';
import { browserStorage } from '../storage/migrateKeys';
import { parseEffective, snapshotToBody, type BrandingSnapshot } from './snapshot';
import { isRecord } from './util';

export const BRANDING_CACHE_VERSION = 1;

/** Owner ids are the API's user ids: letters, digits, hyphens and underscores. */
const USER_ID = /^[A-Za-z0-9_-]{1,128}$/;

/** Prefix shared by every per-user cache key, derived from the key builder so the two cannot drift. */
const CACHE_PREFIX = brandingCacheKey('');

function storage(): Storage | null {
  return browserStorage('localStorage');
}

function isUserId(value: unknown): value is string {
  return typeof value === 'string' && USER_ID.test(value);
}

/** The user id the cache belongs to, or `null` when no valid owner pointer is stored. */
export function storedBrandingOwner(): string | null {
  try {
    const value = storage()?.getItem(BRANDING_OWNER_KEY) ?? null;
    return isUserId(value) ? value : null;
  } catch {
    return null;
  }
}

/** The snapshot cached for `userId`, or `null` when there is none, it is unreadable, or it fails a check. */
export function readBrandingCache(userId: string): BrandingSnapshot | null {
  try {
    if (!isUserId(userId)) return null;
    const raw = storage()?.getItem(brandingCacheKey(userId)) ?? null;
    if (raw === null) return null;
    const record: unknown = JSON.parse(raw);
    if (!isRecord(record)) return null;
    if (record.v !== BRANDING_CACHE_VERSION || record.user_id !== userId) return null;
    if (typeof record.saved_at !== 'string') return null;
    return parseEffective(record.effective);
  } catch {
    return null;
  }
}

/**
 * Stores `snapshot` for `userId` and points the owner key at that user. A cache entry left by a
 * different user is removed first. Returns false when storage refuses the write.
 */
export function writeBrandingCache(userId: string, snapshot: BrandingSnapshot, now: Date = new Date()): boolean {
  try {
    const area = storage();
    if (!area || !isUserId(userId)) return false;
    const owner = storedBrandingOwner();
    if (owner !== null && owner !== userId) area.removeItem(brandingCacheKey(owner));
    const record = {
      v: BRANDING_CACHE_VERSION,
      user_id: userId,
      saved_at: now.toISOString(),
      effective: snapshotToBody(snapshot),
    };
    area.setItem(brandingCacheKey(userId), JSON.stringify(record));
    area.setItem(BRANDING_OWNER_KEY, userId);
    return true;
  } catch {
    return false;
  }
}

/**
 * Removes the owner pointer and every cached Effective_Branding. Called on sign-out and session
 * expiry, before the sign-in page renders (Req 26.4).
 */
export function clearBrandingCache(): void {
  try {
    const area = storage();
    if (!area) return;
    const keys: string[] = [];
    for (let index = 0; index < area.length; index += 1) {
      const key = area.key(index);
      if (key !== null && key.startsWith(CACHE_PREFIX)) keys.push(key);
    }
    for (const key of keys) area.removeItem(key);
    area.removeItem(BRANDING_OWNER_KEY);
  } catch {
    // Storage refused the removal. The cache is still validated on read, so it cannot be used for another user.
  }
}
