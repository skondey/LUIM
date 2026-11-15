/** Small helpers shared by the branding modules. No colour or copy lives here. */

export type Dict = Record<string, unknown>;

export function isRecord(value: unknown): value is Dict {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function hasOwn(obj: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

/** Deep copy of a JSON-compatible value, so a result never shares state with its input. */
export function cloneValue<T>(value: T): T {
  return structuredClone(value);
}
