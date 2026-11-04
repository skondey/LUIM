import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

// Node >= 25 ships a built-in Web Storage global on globalThis. Without
// --localstorage-file its getter returns undefined, and because vitest does not
// overwrite existing globals it shadows jsdom's window.localStorage/sessionStorage.
// Restore a usable Storage here so tests behave the same on every Node version.
type StorageName = 'localStorage' | 'sessionStorage';

interface JsdomGlobal {
  jsdom?: { window?: Partial<Record<StorageName, Storage>> };
}

function readSafely(read: () => unknown): unknown {
  try {
    return read();
  } catch {
    return undefined;
  }
}

function isUsableStorage(value: unknown): value is Storage {
  if (typeof value !== 'object' || value === null) return false;
  const storage = value as Partial<Storage>;
  return (
    typeof storage.getItem === 'function' &&
    typeof storage.setItem === 'function' &&
    typeof storage.removeItem === 'function' &&
    typeof storage.clear === 'function'
  );
}

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.get(String(key)) ?? null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(String(key));
    },
    setItem(key: string, value: string) {
      store.set(String(key), String(value));
    },
  };
}

function resolveReplacement(name: StorageName): Storage {
  const fromJsdom = readSafely(() => (globalThis as unknown as JsdomGlobal).jsdom?.window?.[name]);
  return isUsableStorage(fromJsdom) ? fromJsdom : createMemoryStorage();
}

function ensureStorage(name: StorageName): void {
  const targets: object[] = [globalThis];
  if (typeof window !== 'undefined' && (window as unknown) !== globalThis) {
    targets.push(window);
  }
  let replacement: Storage | undefined;
  for (const target of targets) {
    if (isUsableStorage(readSafely(() => Reflect.get(target, name)))) continue;
    replacement ??= resolveReplacement(name);
    Object.defineProperty(target, name, { value: replacement, configurable: true, writable: true });
  }
}

ensureStorage('localStorage');
ensureStorage('sessionStorage');

afterEach(() => {
  cleanup();
});
