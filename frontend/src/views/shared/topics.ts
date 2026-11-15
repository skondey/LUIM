/**
 * Reads the Effective_Branding Inspiration_Topics and the text lists of the branding values (Req
 * 9.4, 16.1). Entries that do not have the expected shape are left out.
 */
import { isColour } from '../../branding/fields';
import { isRecord } from '../../branding/util';

export interface InspirationTopic {
  label: string;
  glyph: string;
  /** The tint colour, or `null` when the topic has none or the value is not a colour. */
  tint: string | null;
}

export function topicsOf(values: Readonly<Record<string, unknown>>): InspirationTopic[] {
  const raw = values.inspiration_topics;
  if (!Array.isArray(raw)) return [];
  const topics: InspirationTopic[] = [];
  for (const item of raw) {
    if (!isRecord(item) || typeof item.label !== 'string' || item.label === '') continue;
    topics.push({
      label: item.label,
      glyph: typeof item.glyph === 'string' ? item.glyph : '',
      tint: isColour(item.tint) ? item.tint : null,
    });
  }
  return topics;
}

/** The string items of a branding list value, in order. */
export function stringListOf(values: Readonly<Record<string, unknown>>, name: string): string[] {
  const raw = values[name];
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === 'string' && item !== '');
}
