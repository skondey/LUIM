/**
 * Text rules for Branding_Field values (Req 22.3). Port of `ddi_ai/branding/text.py`.
 *
 * Text is NFC-normalised before it is checked. Length counts code points of the normalised text.
 * Control characters are U+0000-U+001F and U+007F-U+009F. In a greeting `{name}` is the only
 * placeholder.
 */

export const NAME_PLACEHOLDER = '{name}';

const BRACED = /\{[^}]*\}/g;

export const RULE_CONTROL_CHARS = 'control_characters';
export const RULE_TOO_SHORT = 'too_short';
export const RULE_TOO_LONG = 'too_long';
export const RULE_PLACEHOLDER = 'placeholder';

export function normalise(text: string): string {
  return text.normalize('NFC');
}

/** Length in code points of the NFC-normalised text. */
export function codePoints(text: string): number {
  return Array.from(normalise(text)).length;
}

export function isControlChar(ch: string): boolean {
  const cp = ch.codePointAt(0) ?? 0;
  return cp <= 0x1f || (cp >= 0x7f && cp <= 0x9f);
}

export function hasControlChars(text: string): boolean {
  return Array.from(text).some(isControlChar);
}

export function greetingPlaceholdersOk(text: string): boolean {
  for (const match of text.matchAll(BRACED)) {
    if (match[0] !== NAME_PLACEHOLDER) return false;
  }
  return true;
}

/**
 * The first rule the text breaks, or `null`. Order: control characters, length, placeholders.
 * The text is normalised first.
 */
export function textProblem(text: string, minLen: number, maxLen: number, placeholders = false): string | null {
  const value = normalise(text);
  if (hasControlChars(value)) return RULE_CONTROL_CHARS;
  const length = codePoints(value);
  if (length < minLen) return RULE_TOO_SHORT;
  if (length > maxLen) return RULE_TOO_LONG;
  if (placeholders && !greetingPlaceholdersOk(value)) return RULE_PLACEHOLDER;
  return null;
}
