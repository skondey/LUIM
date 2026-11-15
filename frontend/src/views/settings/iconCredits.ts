/**
 * Icon credits for the Settings view (Req 28.6, 28.8, 20.1). The bundled `CREDITS.json` lists one
 * entry per Menu_Icon glyph. The owner is shown from the branding, never from this file.
 */
import credits from '../../components/layout/menuIcons/CREDITS.json';

export interface CreditEntry {
  icon: string;
  source: string;
  licence: string;
  licence_url?: unknown;
}

export interface CreditLink {
  icon: string;
  url: string;
}

export const BUNDLED_CREDITS: readonly CreditEntry[] = credits;

/** The trimmed URL when `value` is a non-empty http or https URL, else `null`. */
export function httpLicenceUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (trimmed === '') return null;
  try {
    const { protocol } = new URL(trimmed);
    return protocol === 'http:' || protocol === 'https:' ? trimmed : null;
  } catch {
    return null;
  }
}

/** Entries whose licence URL can be shown as a link. Project-authored glyphs have none, so they show no link. */
export function creditLinks(entries: readonly CreditEntry[]): CreditLink[] {
  const links: CreditLink[] = [];
  for (const entry of entries) {
    const url = httpLicenceUrl(entry.licence_url);
    if (url !== null) links.push({ icon: entry.icon, url });
  }
  return links;
}
