import { beforeEach, describe, expect, it } from 'vitest';
import { BRANDING_OWNER_KEY, brandingCacheKey, prefKey, SIDEBAR_COLLAPSED_KEY, VOICE_CONSENT_KEY } from './keys';
import { luimKeyFor, migrateStorageKeys, planMigration } from './migrateKeys';

function keysOf(area: Storage): string[] {
  return Array.from({ length: area.length }, (_, i) => area.key(i) ?? '').sort();
}

interface FaultHooks {
  /** Runs before a real write. Throw to simulate a refused write (for example a full quota). */
  setItem?: (key: string, value: string) => void;
  /** Returns a forced read result, or undefined to read the real value. */
  getItem?: (key: string) => string | null | undefined;
}

/** Wraps a real storage area so that chosen calls fail or return forced values. Other calls use the real area. */
function withFaults(real: Storage, hooks: FaultHooks): Storage {
  return {
    get length() {
      return real.length;
    },
    key: (index: number) => real.key(index),
    getItem: (key: string) => {
      const forced = hooks.getItem?.(key);
      return forced !== undefined ? forced : real.getItem(key);
    },
    setItem: (key: string, value: string) => {
      hooks.setItem?.(key, value);
      real.setItem(key, value);
    },
    removeItem: (key: string) => real.removeItem(key),
    clear: () => real.clear(),
  };
}

describe('LUIM storage key builders', () => {
  it('scopes preference keys to the user id, or to anon without one', () => {
    expect(prefKey('default_voice', 'u1')).toBe('luim.pref.default_voice.u1');
    expect(prefKey('display_name', null)).toBe('luim.pref.display_name.anon');
    expect(prefKey('last_run', '')).toBe('luim.pref.last_run.anon');
  });

  it('uses fixed sidebar, consent and branding keys', () => {
    expect(SIDEBAR_COLLAPSED_KEY).toBe('luim.sidebar.collapsed');
    expect(VOICE_CONSENT_KEY).toBe('luim.voice.consent');
    expect(BRANDING_OWNER_KEY).toBe('luim.branding.owner');
    expect(brandingCacheKey('u1')).toBe('luim.branding.cache.u1');
  });
});

describe('luimKeyFor and planMigration', () => {
  it('replaces only the legacy prefix and keeps the rest of the key', () => {
    expect(luimKeyFor('ddi-ai.pref.display_name.u1')).toBe('luim.pref.display_name.u1');
    expect(luimKeyFor('ddi.sidebar.collapsed')).toBe('luim.sidebar.collapsed');
    expect(luimKeyFor('ddi.voice.consent')).toBe('luim.voice.consent');
  });

  it('ignores keys that do not start with a legacy prefix, matching case-sensitively', () => {
    expect(luimKeyFor('DDI' + '-AI.pref.x')).toBeNull();
    expect(luimKeyFor('ddi.voices.x')).toBeNull();
    expect(luimKeyFor('ddi-ai.prefx')).toBeNull();
    expect(luimKeyFor('luim.pref.x')).toBeNull();
  });

  it('plans a copy when the LUIM key is absent and a drop when it holds a value', () => {
    expect(planMigration([{ key: 'ddi.sidebar.collapsed', value: '1' }])).toEqual([
      { kind: 'copy', legacyKey: 'ddi.sidebar.collapsed', lumKey: 'luim.sidebar.collapsed', value: '1' },
    ]);
    expect(
      planMigration([
        { key: 'ddi.sidebar.collapsed', value: '1' },
        { key: 'luim.sidebar.collapsed', value: '0' },
      ]),
    ).toEqual([{ kind: 'drop', legacyKey: 'ddi.sidebar.collapsed' }]);
  });
});

describe('migrateStorageKeys', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it('copies legacy values to LUIM keys in both areas and removes the legacy keys', () => {
    localStorage.setItem('ddi-ai.pref.default_voice.u1', 'voice-1');
    localStorage.setItem('ddi.sidebar.collapsed', '1');
    sessionStorage.setItem('ddi.voice.consent', '{"fullName":"A"}');

    migrateStorageKeys(localStorage, sessionStorage);

    expect(localStorage.getItem('luim.pref.default_voice.u1')).toBe('voice-1');
    expect(localStorage.getItem('luim.sidebar.collapsed')).toBe('1');
    expect(sessionStorage.getItem('luim.voice.consent')).toBe('{"fullName":"A"}');
    expect(keysOf(localStorage)).toEqual(['luim.pref.default_voice.u1', 'luim.sidebar.collapsed']);
    expect(keysOf(sessionStorage)).toEqual(['luim.voice.consent']);
  });

  it('keeps an existing LUIM value and removes the legacy key', () => {
    localStorage.setItem('ddi-ai.pref.last_run.u1', 'old-run');
    localStorage.setItem('luim.pref.last_run.u1', 'new-run');

    migrateStorageKeys(localStorage, sessionStorage);

    expect(localStorage.getItem('luim.pref.last_run.u1')).toBe('new-run');
    expect(localStorage.getItem('ddi-ai.pref.last_run.u1')).toBeNull();
  });

  it('treats an empty LUIM value as a value, so the legacy value is not copied over it', () => {
    localStorage.setItem('ddi.sidebar.collapsed', '1');
    localStorage.setItem('luim.sidebar.collapsed', '');

    migrateStorageKeys(localStorage, sessionStorage);

    expect(localStorage.getItem('luim.sidebar.collapsed')).toBe('');
    expect(localStorage.getItem('ddi.sidebar.collapsed')).toBeNull();
  });

  it('copies an empty legacy value when the LUIM key is absent', () => {
    localStorage.setItem('ddi-ai.pref.default_voice.u1', '');

    migrateStorageKeys(localStorage, sessionStorage);

    expect(localStorage.getItem('luim.pref.default_voice.u1')).toBe('');
    expect(localStorage.getItem('ddi-ai.pref.default_voice.u1')).toBeNull();
  });

  it('leaves unrelated keys and differently cased legacy-looking keys unchanged', () => {
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('DDI' + '-AI.pref.x', 'a');
    localStorage.setItem('ddi.voices.x', 'b');

    migrateStorageKeys(localStorage, sessionStorage);

    expect(keysOf(localStorage)).toEqual(['DDI' + '-AI.pref.x', 'ddi.voices.x', 'theme']);
  });

  it('gives the same contents when run a second time', () => {
    localStorage.setItem('ddi-ai.pref.default_voice.u1', 'v1');
    localStorage.setItem('ddi.sidebar.collapsed', '0');
    sessionStorage.setItem('ddi.voice.consent', 'c');

    migrateStorageKeys(localStorage, sessionStorage);
    const once = [localStorage.length, keysOf(localStorage), sessionStorage.length, keysOf(sessionStorage)];
    migrateStorageKeys(localStorage, sessionStorage);

    expect([localStorage.length, keysOf(localStorage), sessionStorage.length, keysOf(sessionStorage)]).toEqual(once);
  });

  it('keeps the legacy key when a write is refused and still migrates the other keys', () => {
    localStorage.setItem('ddi.sidebar.collapsed', '1');
    localStorage.setItem('ddi-ai.pref.last_run.u1', 'r1');
    const failingWrites = withFaults(localStorage, {
      setItem: (key) => {
        if (key === 'luim.sidebar.collapsed') throw new DOMException('quota', 'QuotaExceededError');
      },
    });

    migrateStorageKeys(failingWrites, sessionStorage);

    expect(localStorage.getItem('ddi.sidebar.collapsed')).toBe('1');
    expect(localStorage.getItem('luim.sidebar.collapsed')).toBeNull();
    expect(localStorage.getItem('luim.pref.last_run.u1')).toBe('r1');
    expect(localStorage.getItem('ddi-ai.pref.last_run.u1')).toBeNull();
  });

  it('keeps the legacy key and removes the copy when the copy does not read back identically', () => {
    localStorage.setItem('ddi.sidebar.collapsed', '1');
    const garbledReads = withFaults(localStorage, {
      getItem: (key) => (key === 'luim.sidebar.collapsed' ? 'garbled' : undefined),
    });

    migrateStorageKeys(garbledReads, sessionStorage);

    expect(localStorage.getItem('ddi.sidebar.collapsed')).toBe('1');
    expect(localStorage.getItem('luim.sidebar.collapsed')).toBeNull();
  });

  it('does nothing and does not throw when a storage area is missing', () => {
    expect(() => migrateStorageKeys(null, undefined)).not.toThrow();
  });
});
