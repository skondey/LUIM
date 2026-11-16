// Feature: luim-rebrand-and-custom-branding, Property 15: Storage_Key_Migrator postcondition
// **Validates: Requirements 6.1, 6.2, 6.3, 6.5, 6.8**
// Feature: luim-rebrand-and-custom-branding, Property 16: Storage_Key_Migrator idempotence
// **Validates: Requirements 6.4**
import fc from 'fast-check';
import { beforeEach, describe, expect, it } from 'vitest';
import { migrateStorageKeys } from './migrateKeys';

/**
 * Legacy and LUIM prefix pairs, written out from the spec rather than imported from the
 * implementation, so the postcondition checks are independent of migrateKeys.ts.
 */
const PREFIX_PAIRS: ReadonlyArray<readonly [legacy: string, luim: string]> = [
  ['ddi-ai.pref.', 'luim.pref.'],
  ['ddi.sidebar.', 'luim.sidebar.'],
  ['ddi.voice.', 'luim.voice.'],
];

type Entries = ReadonlyArray<readonly [key: string, value: string]>;

/**
 * Key prefixes that include the legacy prefixes, the LUIM prefixes, near misses and unrelated
 * keys. Suffixes are drawn from a short list that also contains prefixes, so a legacy key and
 * its LUIM key collide often and nested legacy prefixes appear.
 */
const KEY_PREFIXES = [
  'ddi-ai.pref.',
  'ddi.sidebar.',
  'ddi.voice.',
  'luim.pref.',
  'luim.sidebar.',
  'luim.voice.',
  'DDI' + '-AI.pref.',
  'ddi.voices.',
  'ddi.sidebar',
  'ddi-ai.pref',
  'theme',
  '',
];
const KEY_SUFFIX_PIECES = ['ddi-ai.pref.', 'ddi.sidebar.', 'luim.pref.', '.', 'a', 'u1', 'collapsed', 'é', ' ', ''];

const keyArb: fc.Arbitrary<string> = fc
  .tuple(fc.constantFrom(...KEY_PREFIXES), fc.array(fc.constantFrom(...KEY_SUFFIX_PIECES), { maxLength: 3 }))
  .map(([prefix, pieces]) => prefix + pieces.join(''));

/** Empty strings are included because an empty value is still a value for the migrator. */
const valueArb: fc.Arbitrary<string> = fc.oneof(fc.constant(''), fc.string({ maxLength: 16 }));

const areaArb: fc.Arbitrary<Entries> = fc.array(fc.tuple(keyArb, valueArb), { maxLength: 12 });

/** Writes entries in order, so a repeated key keeps its last value, as it would in a real area. */
function seed(area: Storage, entries: Entries): void {
  area.clear();
  for (const [key, value] of entries) area.setItem(key, value);
}

/** Reads every key and value of a storage area into a map. */
function snapshot(area: Storage): Map<string, string> {
  const contents = new Map<string, string>();
  for (let index = 0; index < area.length; index += 1) {
    const key = area.key(index);
    if (key === null) throw new Error(`storage index ${index} returned no key`);
    const value = area.getItem(key);
    if (value === null) throw new Error(`storage key ${JSON.stringify(key)} returned no value`);
    contents.set(key, value);
  }
  return contents;
}

/** Entries of a snapshot sorted by key, so two snapshots compare by value. */
function sortedEntries(contents: ReadonlyMap<string, string>): Array<[string, string]> {
  return [...contents.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
}

function legacyPairFor(key: string): readonly [string, string] | undefined {
  return PREFIX_PAIRS.find(([legacy]) => key.startsWith(legacy));
}

/**
 * Checks the Property 15 postcondition for one storage area: each legacy key is removed, its
 * value moves to the LUIM key when that key was empty, the existing LUIM value wins otherwise,
 * every other key is unchanged, and no other key exists.
 */
function assertPostcondition(before: ReadonlyMap<string, string>, after: ReadonlyMap<string, string>): void {
  const expectedKeys = new Set<string>();

  for (const [key, value] of before) {
    const pair = legacyPairFor(key);
    if (pair === undefined) {
      expect(after.get(key)).toBe(value);
      expectedKeys.add(key);
      continue;
    }
    const [legacy, luim] = pair;
    const lumKey = luim + key.slice(legacy.length);
    expect(after.has(key)).toBe(false);
    if (before.has(lumKey)) {
      expect(after.get(lumKey)).toBe(before.get(lumKey));
    } else {
      expect(after.get(lumKey)).toBe(value);
    }
    expectedKeys.add(lumKey);
  }

  const remainingLegacy = [...after.keys()].filter((key) => legacyPairFor(key) !== undefined);
  expect(remainingLegacy).toEqual([]);
  expect([...after.keys()].sort()).toEqual([...expectedKeys].sort());
}

describe('Storage_Key_Migrator postcondition (Property 15)', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it('leaves both storage areas in the postcondition state for any initial contents', () => {
    fc.assert(
      fc.property(areaArb, areaArb, (localEntries, sessionEntries) => {
        seed(localStorage, localEntries);
        seed(sessionStorage, sessionEntries);
        const localBefore = snapshot(localStorage);
        const sessionBefore = snapshot(sessionStorage);

        migrateStorageKeys(localStorage, sessionStorage);

        assertPostcondition(localBefore, snapshot(localStorage));
        assertPostcondition(sessionBefore, snapshot(sessionStorage));
      }),
      { numRuns: 100 },
    );
  });
});

describe('Storage_Key_Migrator idempotence (Property 16)', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it('gives the same contents after running twice as after running once', () => {
    fc.assert(
      fc.property(areaArb, areaArb, (localEntries, sessionEntries) => {
        seed(localStorage, localEntries);
        seed(sessionStorage, sessionEntries);

        migrateStorageKeys(localStorage, sessionStorage);
        const onceLocal = sortedEntries(snapshot(localStorage));
        const onceSession = sortedEntries(snapshot(sessionStorage));

        migrateStorageKeys(localStorage, sessionStorage);

        expect(sortedEntries(snapshot(localStorage))).toEqual(onceLocal);
        expect(sortedEntries(snapshot(sessionStorage))).toEqual(onceSession);
      }),
      { numRuns: 100 },
    );
  });
});
