/** Shared types and helpers for the legal pages (backend: ddi_ai/api/routers/legal.py). */

export const LEGAL_LIST_PATH = '/api/legal';
export const LEGAL_PENDING_PATH = '/api/legal/pending';
export const LEGAL_ACCEPT_PATH = '/api/legal/accept';

export type LegalType = 'terms' | 'privacy' | 'cookies';

export interface LegalDocumentView {
  type: string;
  version: string;
  effective_date: string;
  url: string;
  requires_reacceptance?: boolean;
}

export interface LegalDocumentText extends LegalDocumentView {
  content: string;
}

export const LEGAL_TITLES: Readonly<Record<LegalType, string>> = {
  terms: 'Terms of Service',
  privacy: 'Privacy Policy',
  cookies: 'Cookie Policy',
};

export const LEGAL_TYPES: readonly LegalType[] = ['terms', 'privacy', 'cookies'];

export function isLegalType(value: unknown): value is LegalType {
  return typeof value === 'string' && (LEGAL_TYPES as readonly string[]).includes(value);
}

export function legalTitle(type: string): string {
  return isLegalType(type) ? LEGAL_TITLES[type] : 'Legal document';
}

/** In-app link for a document; ignores a server `url` that is not `/legal/<known type>`. */
export function legalHref(doc: Pick<LegalDocumentView, 'type' | 'url'>): string {
  const fallback = `/legal/${isLegalType(doc.type) ? doc.type : 'terms'}`;
  return doc.url === fallback ? doc.url : fallback;
}

export type LegalBlock = { kind: 'heading'; level: 2 | 3 | 4; text: string } | { kind: 'paragraph'; text: string };

/**
 * Splits markdown into headings and paragraphs as plain text. Blocks are separated by
 * blank lines; a line starting with `#` becomes a heading (`#` → h2, `##` → h3, deeper → h4).
 * Nothing is interpreted as HTML: every block is rendered as a React text node.
 */
export function parseLegalMarkdown(markdown: string): LegalBlock[] {
  const blocks: LegalBlock[] = [];
  for (const chunk of markdown.replace(/\r\n?/g, '\n').split(/\n[ \t]*\n/)) {
    let paragraph: string[] = [];
    const flush = () => {
      const text = paragraph.join('\n').trim();
      if (text) blocks.push({ kind: 'paragraph', text });
      paragraph = [];
    };
    for (const line of chunk.split('\n')) {
      const heading = /^\s*(#+)\s*(.*)$/.exec(line);
      if (heading) {
        flush();
        const text = heading[2].replace(/\s+#+\s*$/, '').trim();
        if (text) {
          const level = heading[1].length <= 1 ? 2 : heading[1].length === 2 ? 3 : 4;
          blocks.push({ kind: 'heading', level, text });
        }
      } else {
        paragraph.push(line);
      }
    }
    flush();
  }
  return blocks;
}
