import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch } from '../api/client';
import { LEGAL_LIST_PATH, LEGAL_TITLES, LEGAL_TYPES, type LegalDocumentView, type LegalType } from '../pages/legal/legal';

interface FooterLink {
  type: LegalType;
  href: string;
  version: string | null;
}

/** Static links used until (or instead of, on error) `GET /api/legal` answers. */
const STATIC_LINKS: FooterLink[] = LEGAL_TYPES.map((type) => ({ type, href: `/legal/${type}`, version: null }));

function toLinks(docs: LegalDocumentView[] | undefined): FooterLink[] {
  const versions = new Map<string, string>();
  for (const doc of docs ?? []) {
    if (doc && typeof doc.type === 'string' && typeof doc.version === 'string') versions.set(doc.type, doc.version);
  }
  return STATIC_LINKS.map((link) => ({ ...link, version: versions.get(link.type) ?? null }));
}

/**
 * Links to the terms of service, privacy policy and cookie policy with the version in effect
 * (Req 22.10). Always shows all three links; versions come from `GET /api/legal`.
 */
export default function LegalFooter({ tone = 'dark' }: { tone?: 'dark' | 'light' }) {
  const [links, setLinks] = useState<FooterLink[]>(STATIC_LINKS);

  useEffect(() => {
    let cancelled = false;
    apiFetch<{ documents?: LegalDocumentView[] }>(LEGAL_LIST_PATH, { skipAuth: true })
      .then((body) => {
        if (!cancelled) setLinks(toLinks(Array.isArray(body?.documents) ? body.documents : []));
      })
      .catch(() => {
        if (!cancelled) setLinks(STATIC_LINKS);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const linkClass =
    tone === 'dark'
      ? 'underline text-white/80 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold'
      : 'underline text-brand-navy hover:text-brand-navy/80 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold';

  return (
    <nav aria-label="Legal" className="mb-2">
      <ul className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1">
        {links.map((link) => (
          <li key={link.type}>
            <Link to={link.href} className={linkClass}>
              {LEGAL_TITLES[link.type]}
            </Link>
            {link.version && <span className="ml-1 text-xs opacity-80">(version {link.version})</span>}
          </li>
        ))}
      </ul>
    </nav>
  );
}
