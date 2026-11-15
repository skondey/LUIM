/**
 * Applies a branding value set to the page (design Part F, "BrandingProvider"; Req 31.3, 31.8).
 *
 * Every colour and font goes onto `document.documentElement` through `style.setProperty`. The
 * code never creates a `<style>` element, never assigns `cssText`, and never writes a `style`
 * attribute, so the Content Security Policy does not need `'unsafe-inline'` for branding.
 */
import { cssVariables, derivePalette, topicCssVariables, type DerivedPalette, type TopicInput } from './derive';
import { THEME_TOKENS } from './fields';
import { fontStack } from './fonts';

/** Font field to the CSS variable that carries its stack (Req 31.8). */
export const FONT_VARIABLES: ReadonlyArray<readonly [field: string, variable: string]> = [
  ['font_body', '--luim-font-body'],
  ['font_heading', '--luim-font-heading'],
  ['font_wordmark', '--luim-font-wordmark'],
];

/** Derived palette of a value set (the Theme_Tokens and the topic tints). Throws on a bad token. */
export function paletteFromValues(values: Readonly<Record<string, unknown>>): DerivedPalette {
  const tokens: Record<string, unknown> = {};
  for (const name of THEME_TOKENS) tokens[name] = values[name];
  const topics = Array.isArray(values.inspiration_topics) ? (values.inspiration_topics as TopicInput[]) : [];
  return derivePalette(tokens, topics);
}

/**
 * Every custom property a value set needs, as name to value: the `--luim-*` colours and their
 * `-rgb` triplets, the per-topic tints as `--luim-topic-<n>-*`, and the three font stacks.
 * Throws when a Theme_Token or font is missing or malformed.
 */
export function brandingVariables(values: Readonly<Record<string, unknown>>): Record<string, string> {
  const palette = paletteFromValues(values);
  const out: Record<string, string> = { ...cssVariables(palette) };
  topicCssVariables(palette).forEach((topic, index) => {
    for (const [name, value] of Object.entries(topic)) {
      out[name.replace(/^--/, `--luim-topic-${index}-`)] = value;
    }
  });
  for (const [field, variable] of FONT_VARIABLES) {
    const family = values[field];
    if (typeof family !== 'string') throw new Error(`missing font '${field}'`);
    out[variable] = fontStack(family);
  }
  return out;
}

/** Writes each variable onto `target` with `style.setProperty`, and nothing else. */
export function applyVariables(target: HTMLElement, variables: Readonly<Record<string, string>>): void {
  for (const [name, value] of Object.entries(variables)) {
    target.style.setProperty(name, value);
  }
}

/**
 * Applies a value set to the document root. Returns false, and leaves the page as it was, when the
 * set cannot be derived. Every variable is computed before the first one is written.
 */
export function applyBranding(
  values: Readonly<Record<string, unknown>>,
  root: HTMLElement = document.documentElement,
): boolean {
  let variables: Record<string, string>;
  try {
    variables = brandingVariables(values);
  } catch {
    return false;
  }
  applyVariables(root, variables);
  return true;
}
