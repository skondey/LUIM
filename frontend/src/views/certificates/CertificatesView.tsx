import { useId } from 'react';
import { useNavigate } from 'react-router-dom';
import { WordmarkText } from '../../branding/Wordmark';
import { getCertificates, type CertificateItem, type CertificatesResponse } from '../../learning/api';
import ErrorPanel from '../shared/ErrorPanel';
import { MY_LEARNING_PATH } from '../shared/paths';
import { useAsync } from '../shared/useAsync';
import { formatCertificateDate, sortCertificates } from './certificates';

type CertificatesData = CertificatesResponse;

/**
 * Certificates at `/certificates` (Req 17). One certificate per course at 100 % Course_Progress. The
 * branding and the Display_Name are the Org-resolved values the server sends, never a User_Branding_Override.
 */
export default function CertificatesView() {
  const baseId = useId();
  const certificates = useAsync('certificates', () => getCertificates());

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="space-y-2">
        <p className="eyebrow">Milestones</p>
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          Your certificates
        </h1>
      </header>

      {certificates.status === 'loading' && (
        <p role="status" className="text-muted">
          Loading your certificates…
        </p>
      )}
      {certificates.status === 'error' && (
        <ErrorPanel message="Your certificates could not be loaded." onRetry={certificates.retry} />
      )}
      {certificates.status === 'ready' && <CertificateList data={certificates.value} />}
    </section>
  );
}

function CertificateList({ data }: { data: CertificatesData }) {
  if (data.certificates.length === 0) return <EmptyCertificates />;
  return (
    <ul className="grid gap-6 tablet:grid-cols-2">
      {sortCertificates(data.certificates).map((certificate) => (
        <li key={certificate.course_slug}>
          <CertificateCard certificate={certificate} data={data} />
        </li>
      ))}
    </ul>
  );
}

function CertificateCard({ certificate, data }: { certificate: CertificateItem; data: CertificatesData }) {
  const titleId = useId();
  const { branding } = data;
  return (
    <article aria-labelledby={titleId} className="card flex h-full flex-col gap-4">
      <p className="font-heading text-lg font-semibold text-fg">
        <WordmarkText name={branding.product_name} dot={branding.wordmark_dot} />
      </p>
      <p className="eyebrow">Course completion</p>
      <h2 id={titleId} className="break-words font-heading text-2xl font-semibold text-fg">
        {certificate.title}
      </h2>
      <p className="break-words text-lg text-fg">{data.display_name}</p>
      <p className="text-muted">
        Completed <time dateTime={certificate.completed_on}>{formatCertificateDate(certificate.completed_on)}</time>
      </p>
      {branding.tagline !== '' && <p className="text-sm text-muted">{branding.tagline}</p>}
      <p className="mt-auto text-xs text-muted">Not an accredited qualification</p>
    </article>
  );
}

function EmptyCertificates() {
  const navigate = useNavigate();
  return (
    <div className="card space-y-4">
      <h2 className="font-heading text-xl font-semibold text-fg">Your first milestone is ahead.</h2>
      <p className="text-muted">Finish a course to see your completion here.</p>
      <button type="button" onClick={() => navigate(MY_LEARNING_PATH)} className="btn-accent">
        Continue learning <span aria-hidden="true">→</span>
      </button>
    </div>
  );
}
