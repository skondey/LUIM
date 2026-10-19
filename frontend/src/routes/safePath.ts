/**
 * Guard for redirect targets that come from user- or server-controlled input
 * (e.g. the `from` state handed to /login). Only same-app absolute paths pass:
 * the value must start with a single '/' and must not be protocol-relative
 * ('//host') or use a backslash ('/\host'), which browsers treat like '//'.
 * Backslashes and control characters (browsers strip tab/CR/LF, so '/\t/host'
 * becomes '//host') are rejected anywhere in the string.
 */
const UNSAFE_CHARS = /[\\\u0000-\u001f\u007f]/;

export function isSafeAppPath(value: unknown): value is string {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (value[0] !== '/') return false;
  if (value[1] === '/' || value[1] === '\\') return false;
  return !UNSAFE_CHARS.test(value);
}

/** Returns `value` when it is a safe in-app path, otherwise `fallback` (default '/'). */
export function safePath(value: unknown, fallback = '/'): string {
  return isSafeAppPath(value) ? value : fallback;
}
