import { useEffect, useState, type ReactNode } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError, apiFetch } from '../../api/client';
import LegalFooter from '../../components/LegalFooter';
import { PublicHeader } from '../../components/PublicHeader';
import SafeText from '../../components/SafeText';
import { isLegalType, legalTitle, parseLegalMarkdown, type LegalBlock, type LegalDocumentText } from './legal';

/** Page frame shared by the legal pages: public (no sidebar), with the legal footer. */
export function LegalShell({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col bg-panel">
      <main id="main" className="flex-1 px-4 py-8">
        <div className="mx-auto max-w-3xl rounded-2xl border border-line bg-panel p-6 text-fg shadow-card sm:p-8">
          <PublicHeader logoClassName="mb-6 block h-12 w-auto">{children}</PublicHeader>
        </div>
      </main>
      <footer className="px-4 pb-6 text-center text-sm text-fg">
        <LegalFooter tone="light" />
      </footer>
    </div>
  );
}

function Block({ block }: { block: LegalBlock }) {
  if (block.kind === 'paragraph') return <SafeText as="p" text={block.text} className="mb-4" />;
  const text = <SafeText text={block.text} />;
  if (block.level === 2) return <h2 className="mb-3 mt-6 font-heading text-xl font-semibold text-fg">{text}</h2>;
  if (block.level === 3) return <h3 className="mb-2 mt-5 font-heading text-lg font-semibold text-fg">{text}</h3>;
  return <h4 className="mb-2 mt-4 font-semibold text-fg">{text}</h4>;
}

type State =
  | { kind: 'loading' }
  | { kind: 'ready'; doc: LegalDocumentText }
  | { kind: 'missing' }
  | { kind: 'error' };

/** `/legal/:type`: the version in effect of one legal document (Req 22.10). */
export default function LegalDocumentPage() {
  const { type = '' } = useParams();
  const known = isLegalType(type);
  const [state, setState] = useState<State>({ kind: 'loading' });

  useEffect(() => {
    if (!known) {
      setState({ kind: 'missing' });
      return;
    }
    let cancelled = false;
    setState({ kind: 'loading' });
    apiFetch<LegalDocumentText>(`/api/legal/${encodeURIComponent(type)}`, { skipAuth: true })
      .then((doc) => {
        if (!cancelled) setState({ kind: 'ready', doc });
      })
      .catch((err) => {
        if (!cancelled) setState(err instanceof ApiError && err.status === 404 ? { kind: 'missing' } : { kind: 'error' });
      });
    return () => {
      cancelled = true;
    };
  }, [type, known]);

  const title = legalTitle(type);

  return (
    <LegalShell>
      <h1 className="font-heading text-2xl font-semibold text-fg">{title}</h1>
      {state.kind === 'loading' && (
        <p role="status" className="mt-4 text-muted">
          Loading…
        </p>
      )}
      {state.kind === 'missing' && (
        <p role="alert" className="mt-4">
          No such legal document is in effect.
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" className="mt-4">
          Could not load this document. Try again in a moment.
        </p>
      )}
      {state.kind === 'ready' && (
        <>
          <p className="mt-2 text-sm text-muted">
            Version <SafeText text={state.doc.version} /> · Effective{' '}
            <time dateTime={state.doc.effective_date}>{state.doc.effective_date}</time>
          </p>
          <div className="mt-6" data-testid="legal-document-content">
            {parseLegalMarkdown(typeof state.doc.content === 'string' ? state.doc.content : '').map((block, i) => (
              <Block key={i} block={block} />
            ))}
          </div>
        </>
      )}
      <p className="mt-8 text-sm">
        <Link to="/" className="font-medium text-fg underline hover:text-fg/80">
          Back to home
        </Link>
      </p>
    </LegalShell>
  );
}
