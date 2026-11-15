// Feature: luim-rebrand-and-custom-branding, Property 32: First-paint branding choice
// **Validates: Requirements 26.2, 26.3, 26.6**
import fc from 'fast-check';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { bundledDefault } from './bundled';
import { BRANDING_CACHE_VERSION, writeBrandingCache } from './cache';
import { firstPaintSnapshot } from './firstPaint';
import { VALUE_FIELDS } from './fields';
import { snapshotToBody, type BrandingSnapshot } from './snapshot';
import { BRANDING_OWNER_KEY, brandingCacheKey } from '../storage/keys';

// The bundled Default has an empty icon_owner until the operator supplies one (design Open Question 1),
// so this test uses the real file with a test-owned owner value (see src/test/defaultFixture.ts).
vi.mock('./bundled', async () => {
  const { testDefaultSnapshot } = await import('../test/defaultFixture');
  const snapshot = testDefaultSnapshot();
  return { bundledDefault: () => snapshot };
});

const NUM_RUNS = 100;

/** Signed-in user ids: the characters the API allows (letters, digits, hyphen, underscore). */
const userIdArb: fc.Arbitrary<string> = fc.stringOf(fc.constantFrom(...'abcxyzABCXYZ0123456789_-'.split('')), {
  minLength: 1,
  maxLength: 32,
});

/** Two different user ids: the signed-in user and another user. */
const userPairArb = fc.tuple(userIdArb, userIdArb).filter(([a, b]) => a !== b);

/** Dashboard paths use the cache. Public_Pages paths never do (Req 26.2). */
const pathArb = fc.oneof(
  fc.constantFrom('/', '/home', '/create', '/my-learning', '/courses/intro-to-ai', '/settings').map((path) => ({
    path,
    isPublic: false,
  })),
  fc
    .constantFrom('/sign-in', '/sign-up', '/verify', '/reset-password', '/pricing', '/legal/terms', '/login?next=x')
    .map((path) => ({ path, isPublic: true })),
);

/** Mutations that each break exactly one rule of a stored record (Req 21.1, 26.4). */
const CORRUPTIONS: ReadonlyArray<(record: Record<string, any>) => void> = [
  (r) => {
    r.effective.fields.background.value = 'not-a-colour';
  },
  (r) => {
    r.v = BRANDING_CACHE_VERSION + 1;
  },
  (r) => {
    delete r.effective.fields;
  },
  (r) => {
    r.saved_at = 42;
  },
  (r) => {
    r.effective.version = -1;
  },
  (r) => {
    r.effective.fields.accent.source = 'bogus';
  },
  (r) => {
    r.effective.locked_fields = 'not-a-list';
  },
];

/** A valid snapshot, distinguishable from the bundled Default by its version and default_version. */
const cachedSnapshotArb = (base: BrandingSnapshot): fc.Arbitrary<BrandingSnapshot> =>
  fc.record({
    version: fc.integer({ min: 1, max: 1_000_000 }),
    default_version: fc.hexaString({ minLength: 1, maxLength: 16 }),
  }).map((extra) => ({ ...base, ...extra }));

type Scenario = 'missing' | 'unparsable' | 'invalid' | 'owner-is-another-user' | 'owner-pointer-points-elsewhere' | 'valid';

const scenarioArb: fc.Arbitrary<Scenario> = fc.constantFrom(
  'missing',
  'unparsable',
  'invalid',
  'owner-is-another-user',
  'owner-pointer-points-elsewhere',
  'valid',
);

function clearStorage(): void {
  window.localStorage.clear();
}

/** A stored record for `userId` as the browser writes it (`{v, user_id, saved_at, effective}`). */
function recordFor(userId: string, snapshot: BrandingSnapshot): Record<string, any> {
  return {
    v: BRANDING_CACHE_VERSION,
    user_id: userId,
    saved_at: new Date().toISOString(),
    effective: snapshotToBody(snapshot),
  };
}

/**
 * Writes the storage state for one scenario. `signedIn` is the user whose id the owner pointer holds
 * when the scenario says so, and `other` is a second user.
 */
function arrange(
  scenario: Scenario,
  signedIn: string,
  other: string,
  snapshot: BrandingSnapshot,
  garbage: string,
  corruption: number,
): void {
  clearStorage();
  const area = window.localStorage;
  switch (scenario) {
    case 'missing':
      return;
    case 'unparsable':
      area.setItem(BRANDING_OWNER_KEY, signedIn);
      area.setItem(brandingCacheKey(signedIn), garbage);
      return;
    case 'invalid': {
      const record = recordFor(signedIn, snapshot);
      CORRUPTIONS[corruption % CORRUPTIONS.length](record);
      area.setItem(BRANDING_OWNER_KEY, signedIn);
      area.setItem(brandingCacheKey(signedIn), JSON.stringify(record));
      return;
    }
    case 'owner-is-another-user':
      // The owner pointer names the signed-in user, but the record under that key belongs to someone else.
      // A valid record for the other user also sits under its own key, and must not be used either.
      area.setItem(BRANDING_OWNER_KEY, signedIn);
      area.setItem(brandingCacheKey(signedIn), JSON.stringify(recordFor(other, snapshot)));
      area.setItem(brandingCacheKey(other), JSON.stringify(recordFor(other, snapshot)));
      return;
    case 'owner-pointer-points-elsewhere':
      // The owner pointer names another user whose record belongs to the signed-in user. Neither key
      // matches the record's owner, so nothing is used.
      area.setItem(BRANDING_OWNER_KEY, other);
      area.setItem(brandingCacheKey(other), JSON.stringify(recordFor(signedIn, snapshot)));
      area.setItem(brandingCacheKey(signedIn), JSON.stringify(recordFor(signedIn, snapshot)));
      return;
    case 'valid':
      area.setItem(BRANDING_OWNER_KEY, signedIn);
      area.setItem(brandingCacheKey(signedIn), JSON.stringify(recordFor(signedIn, snapshot)));
      return;
  }
}

describe('Property 32: first-paint branding choice', () => {
  beforeAll(() => {
    // The property needs the bundled Default_Branding to pass its own checks.
    expect(bundledDefault()).not.toBeNull();
  });

  beforeEach(() => {
    clearStorage();
  });

  it('uses a valid cache for the stored owner on dashboard paths, and the bundled Default otherwise', () => {
    const base = bundledDefault() as BrandingSnapshot;
    fc.assert(
      fc.property(
        userPairArb,
        scenarioArb,
        pathArb,
        cachedSnapshotArb(base),
        fc.string(),
        fc.nat(),
        (ids, scenario, { path, isPublic }, snapshot, garbage, corruption) => {
          const [signedIn, other] = ids;
          arrange(scenario, signedIn, other, snapshot, garbage, corruption);
          const result = firstPaintSnapshot(path);
          if (!isPublic && scenario === 'valid') {
            // The cached snapshot, recognised by its version and default_version, was chosen.
            expect(result).not.toBeNull();
            expect(result?.version).toBe(snapshot.version);
            expect(result?.default_version).toBe(snapshot.default_version);
            expect(result?.values.accent).toBe(snapshot.values.accent);
          } else {
            // Otherwise the bundled Default is used: the same object every time.
            expect(result).toBe(base);
          }
        },
      ),
      { numRuns: NUM_RUNS },
    );
  });

  it('never returns an empty branding: every Branding_Field has a value in every scenario', () => {
    const base = bundledDefault() as BrandingSnapshot;
    fc.assert(
      fc.property(
        userPairArb,
        scenarioArb,
        pathArb,
        cachedSnapshotArb(base),
        fc.string(),
        fc.nat(),
        (ids, scenario, { path }, snapshot, garbage, corruption) => {
          const [signedIn, other] = ids;
          arrange(scenario, signedIn, other, snapshot, garbage, corruption);
          const result = firstPaintSnapshot(path);
          expect(result).not.toBeNull();
          for (const name of VALUE_FIELDS) {
            expect(result?.values[name]).not.toBeUndefined();
          }
        },
      ),
      { numRuns: NUM_RUNS },
    );
  });

  it('ignores a cache record whose user_id is another owner, even when its key matches the owner pointer', () => {
    const base = bundledDefault() as BrandingSnapshot;
    fc.assert(
      fc.property(userPairArb, cachedSnapshotArb(base), (ids, snapshot) => {
        const [signedIn, other] = ids;
        arrange('owner-is-another-user', signedIn, other, snapshot, '', 0);
        expect(firstPaintSnapshot('/home')).toBe(base);
      }),
      { numRuns: NUM_RUNS },
    );
  });

  it('uses a record written by the cache module for the signed-in user', () => {
    const base = bundledDefault() as BrandingSnapshot;
    fc.assert(
      fc.property(userIdArb, cachedSnapshotArb(base), (userId, snapshot) => {
        clearStorage();
        expect(writeBrandingCache(userId, snapshot)).toBe(true);
        expect(firstPaintSnapshot('/home')?.version).toBe(snapshot.version);
      }),
      { numRuns: NUM_RUNS },
    );
  });
});
