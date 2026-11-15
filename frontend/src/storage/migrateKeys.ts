/**
 * Storage_Key_Migrator (Req 6). Copies values from the legacy key prefixes to the LUIM keys
 * before any dashboard component reads a preference. `planMigration` is pure. The
 * `migrateStorageKeys` function applies the plan to real storage areas.
 */
import { LUIM_PREF_PREFIX, LUIM_SIDEBAR_PREFIX, LUIM_VOICE_PREFIX } from './keys';

/** Legacy prefix and the LUIM prefix that replaces it. Matching is case-sensitive from the first character. */
const LEGACY_PREFIXES: ReadonlyArray<readonly [legacy: string, luim: string]> = [
  ['ddi-ai.pref.', LUIM_PREF_PREFIX],
  ['ddi.sidebar.', LUIM_SIDEBAR_PREFIX],
  ['ddi.voice.', LUIM_VOICE_PREFIX],
];

export interface StorageEntry {
  readonly key: string;
  readonly value: string;
}

export type MigrationStep =
  | {
      /** The LUIM key holds no value: write it, read it back, then remove the legacy key. */
      readonly kind: 'copy';
      readonly legacyKey: string;
      readonly lumKey: string;
      readonly value: string;
    }
  | {
      /** The LUIM key already holds a value (an empty string counts): keep it and remove the legacy key. */
      readonly kind: 'drop';
      readonly legacyKey: string;
    };

/** The LUIM key for a legacy key, or null when the key has no legacy prefix. */
export function luimKeyFor(legacyKey: string): string | null {
  for (const [legacy, luim] of LEGACY_PREFIXES) {
    if (legacyKey.startsWith(legacy)) return luim + legacyKey.slice(legacy.length);
  }
  return null;
}

/** Plans the migration of one storage area from a snapshot of all of its entries. */
export function planMigration(entries: readonly StorageEntry[]): MigrationStep[] {
  const present = new Set(entries.map((entry) => entry.key));
  const steps: MigrationStep[] = [];
  for (const { key, value } of entries) {
    const lumKey = luimKeyFor(key);
    if (lumKey === null) continue;
    steps.push(
      present.has(lumKey)
        ? { kind: 'drop', legacyKey: key }
        : { kind: 'copy', legacyKey: key, lumKey, value },
    );
  }
  return steps;
}

/** Returns the named browser storage area, or null when the browser blocks access to it. */
export function browserStorage(name: 'localStorage' | 'sessionStorage'): Storage | null {
  try {
    return typeof window !== 'undefined' ? window[name] : null;
  } catch {
    return null;
  }
}

/**
 * Migrates both storage areas. It never throws. A failing area is skipped, and a failing step
 * keeps its legacy key, so the next dashboard start retries it. Running it again changes nothing
 * once every legacy key has been migrated.
 */
export function migrateStorageKeys(local: Storage | null | undefined, session: Storage | null | undefined): void {
  migrateArea(local);
  migrateArea(session);
}

function migrateArea(area: Storage | null | undefined): void {
  if (!area) return;
  let entries: StorageEntry[];
  try {
    entries = snapshot(area);
  } catch {
    return;
  }
  for (const step of planMigration(entries)) {
    try {
      applyStep(area, step);
    } catch {
      // Keep the legacy key. The next dashboard start retries this step.
    }
  }
}

/** Reads every key first, because storage indices shift when keys are written or removed. */
function snapshot(area: Storage): StorageEntry[] {
  const keys: string[] = [];
  for (let index = 0; index < area.length; index += 1) {
    const key = area.key(index);
    if (key !== null) keys.push(key);
  }
  const entries: StorageEntry[] = [];
  for (const key of keys) {
    const value = area.getItem(key);
    if (value !== null) entries.push({ key, value });
  }
  return entries;
}

function applyStep(area: Storage, step: MigrationStep): void {
  if (step.kind === 'copy') {
    area.setItem(step.lumKey, step.value);
    if (area.getItem(step.lumKey) !== step.value) {
      // The copy did not read back identically. Remove it so the legacy key stays the only copy.
      area.removeItem(step.lumKey);
      return;
    }
  }
  area.removeItem(step.legacyKey);
}
