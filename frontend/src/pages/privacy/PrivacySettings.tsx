import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiFetch } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import { COOKIE_CONSENT_PATH, analyticsEnabled, writeConsent } from '../../components/CookieBanner';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import ReauthDialog from './ReauthDialog';
import {
  downloadExport,
  getCategories,
  isReauthRequired,
  listDeletions,
  listExports,
  requestDeletion,
  requestExport,
  type DeletionRequest,
  type ExportRequest,
  type PrivacyCategory,
} from './privacyApi';

/**
 * Privacy settings (Req 21.1, 21.2, 21.6, 21.7, 21.9, 22.6): the PII categories held with
 * purpose and retention, data export, account deletion and, where analytics is enabled,
 * withdrawal of cookie consent. Export and deletion need a recent re-authentication; a
 * 403 `reauth_required` opens ReauthDialog and the same action is retried after it succeeds.
 */

type Action = 'export' | 'deletion';

type Load<T> = { kind: 'loading' } | { kind: 'error'; message: string } | { kind: 'ready'; data: T };

const STATUS_LABELS: Record<string, string> = {
  pending: 'Pending',
  in_progress: 'In progress',
  completed: 'Ready',
  failed: 'Failed',
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

function formatTime(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function errorText(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 429) {
      return err.retryAfter
        ? `Too many requests. Try again in ${err.retryAfter} second${err.retryAfter === 1 ? '' : 's'}.`
        : 'Too many requests. Try again later.';
    }
    return err.message || fallback;
  }
  return fallback;
}

export default function PrivacySettings() {
  const { signOut } = useAuth();

  const [categories, setCategories] = useState<Load<PrivacyCategory[]>>({ kind: 'loading' });
  const [exports, setExports] = useState<Load<{ exports: ExportRequest[]; allowed: boolean }>>({ kind: 'loading' });
  const [deletions, setDeletions] = useState<DeletionRequest[]>([]);

  const [busy, setBusy] = useState<Action | null>(null);
  const [reauthFor, setReauthFor] = useState<Action | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportNotice, setExportNotice] = useState('');
  const [downloading, setDownloading] = useState<string | null>(null);

  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleted, setDeleted] = useState(false);

  const [consentNotice, setConsentNotice] = useState('');
  const [consentError, setConsentError] = useState<string | null>(null);
  const showConsent = analyticsEnabled();

  const loadCategories = useCallback(async (signal?: { cancelled: boolean }) => {
    setCategories({ kind: 'loading' });
    try {
      const data = await getCategories();
      if (!signal?.cancelled) setCategories({ kind: 'ready', data });
    } catch (err) {
      if (!signal?.cancelled) setCategories({ kind: 'error', message: errorText(err, 'Could not load your data categories.') });
    }
  }, []);

  const loadExports = useCallback(async (signal?: { cancelled: boolean }) => {
    try {
      const res = await listExports();
      if (!signal?.cancelled) setExports({ kind: 'ready', data: { exports: res.exports, allowed: res.export_allowed } });
    } catch (err) {
      if (!signal?.cancelled) setExports({ kind: 'error', message: errorText(err, 'Could not load your exports.') });
    }
  }, []);

  const loadDeletions = useCallback(async (signal?: { cancelled: boolean }) => {
    try {
      const res = await listDeletions();
      if (!signal?.cancelled) setDeletions(res);
    } catch {
      // The deletion form still works without the history.
    }
  }, []);

  useEffect(() => {
    const signal = { cancelled: false };
    void loadCategories(signal);
    void loadExports(signal);
    void loadDeletions(signal);
    return () => {
      signal.cancelled = true;
    };
  }, [loadCategories, loadExports, loadDeletions]);

  async function runExport() {
    setBusy('export');
    setExportError(null);
    setExportNotice('');
    try {
      await requestExport();
      setExportNotice('Your export has been requested. It will appear below when it is ready.');
      await loadExports();
    } catch (err) {
      if (isReauthRequired(err)) setReauthFor('export');
      else setExportError(errorText(err, 'Could not request an export.'));
    } finally {
      setBusy(null);
    }
  }

  async function runDeletion() {
    setBusy('deletion');
    setDeleteError(null);
    try {
      await requestDeletion();
      setDeleted(true);
      await signOut();
    } catch (err) {
      if (isReauthRequired(err)) setReauthFor('deletion');
      else setDeleteError(errorText(err, 'Could not request account deletion.'));
    } finally {
      setBusy(null);
    }
  }

  function onReauthSuccess() {
    const action = reauthFor;
    setReauthFor(null);
    if (action === 'export') void runExport();
    else if (action === 'deletion') void runDeletion();
  }

  async function onDownload(id: string) {
    setDownloading(id);
    setExportError(null);
    try {
      await downloadExport(id);
    } catch (err) {
      setExportError(errorText(err, 'Could not download the export.'));
    } finally {
      setDownloading(null);
    }
  }

  async function onWithdrawConsent() {
    setConsentError(null);
    setConsentNotice('');
    writeConsent('reject');
    try {
      await apiFetch(COOKIE_CONSENT_PATH, { method: 'POST', body: JSON.stringify({ choice: 'reject' }) });
      setConsentNotice('Analytics cookies are turned off.');
    } catch (err) {
      setConsentError(errorText(err, 'Analytics cookies are turned off on this device, but the change could not be recorded.'));
    }
  }

  if (deleted) {
    return (
      <section aria-labelledby="privacy-heading">
        <PageHero headingId="privacy-heading" eyebrow="Privacy" title="Account deletion requested" />
        <div className="card">
          <p role="status" className="text-sm font-medium text-brand-navy">
            Your account deletion has been requested
          </p>
        </div>
      </section>
    );
  }

  const deletionInProgress = deletions.some((d) => d.status === 'pending' || d.status === 'in_progress');

  return (
    <section aria-labelledby="privacy-heading" className="space-y-6">
      <PageHero
        headingId="privacy-heading"
        eyebrow="Privacy"
        title="Your data"
        lead="See what we hold about you, download a copy, or delete your account."
      />

      {/* (a) PII categories */}
      <section aria-labelledby="privacy-categories" className="card space-y-4">
        <h2 id="privacy-categories" className="section-title">
          What we hold
        </h2>
        {categories.kind === 'loading' && <p className="text-slate-600">Loading…</p>}
        {categories.kind === 'error' && (
          <div className="space-y-3">
            <p role="alert" className="text-sm text-red-800">
              {categories.message}
            </p>
            <button type="button" onClick={() => void loadCategories()} className="btn-secondary">
              Try again
            </button>
          </div>
        )}
        {categories.kind === 'ready' && categories.data.length === 0 && (
          <p className="text-slate-600">No personal data categories are listed.</p>
        )}
        {categories.kind === 'ready' && categories.data.length > 0 && (
          <ul aria-label="Data categories" className="space-y-3">
            {categories.data.map((c) => (
              <li key={c.id} className="rounded-lg border border-brand-navy/20 p-3">
                <p className="font-semibold text-brand-ink">
                  <SafeText text={c.label} />
                </p>
                <p className="text-sm text-slate-700">
                  Purpose: <SafeText text={c.purpose || 'Not stated'} />
                </p>
                <p className="text-sm text-slate-700">
                  Kept for: <SafeText text={c.retention || 'Not stated'} />
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* (b) Data export */}
      <section aria-labelledby="privacy-export" className="card space-y-4">
        <h2 id="privacy-export" className="section-title">
          Download your data
        </h2>
        <p className="text-sm text-slate-700">
          We prepare an archive of your data. You can download it once it is ready, until it expires.
        </p>
        <button
          type="button"
          onClick={() => void runExport()}
          disabled={busy !== null || exports.kind !== 'ready' || !exports.data.allowed}
          className="btn-primary"
        >
          {busy === 'export' ? 'Requesting…' : 'Request export'}
        </button>
        {exports.kind === 'ready' && !exports.data.allowed && (
          <p className="field-hint">An export is already being prepared. You can request another once it finishes.</p>
        )}
        {exportError && (
          <p role="alert" className="text-sm text-red-800">
            <SafeText text={exportError} />
          </p>
        )}
        <p role="status" className="text-sm font-medium text-brand-navy">
          {exportNotice}
        </p>
        {exports.kind === 'error' && (
          <div className="space-y-3">
            <p role="alert" className="text-sm text-red-800">
              {exports.message}
            </p>
            <button type="button" onClick={() => void loadExports()} className="btn-secondary">
              Try again
            </button>
          </div>
        )}
        {exports.kind === 'ready' && exports.data.exports.length > 0 && (
          <ul aria-label="Exports" className="space-y-3">
            {exports.data.exports.map((e) => (
              <li key={e.id} className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-brand-navy/20 p-3">
                <div className="space-y-1 text-sm text-slate-700">
                  <p className="font-semibold text-brand-ink">
                    <SafeText text={statusLabel(e.status)} />
                  </p>
                  <p>
                    Requested <time dateTime={e.requested_at}>{formatTime(e.requested_at)}</time>
                  </p>
                  {e.expires_at && (
                    <p>
                      Expires <time dateTime={e.expires_at}>{formatTime(e.expires_at)}</time>
                    </p>
                  )}
                </div>
                {e.downloadable && (
                  <button
                    type="button"
                    onClick={() => void onDownload(e.id)}
                    disabled={downloading === e.id}
                    className="btn-secondary"
                  >
                    {downloading === e.id ? 'Downloading…' : 'Download'}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* (c) Account deletion */}
      <section aria-labelledby="privacy-delete" className="card space-y-4">
        <h2 id="privacy-delete" className="section-title">
          Delete your account
        </h2>
        <p className="text-sm text-slate-700">
          Your account and personal data are deleted and you are signed out on every device.
        </p>
        {deletionInProgress ? (
          <p role="status" className="text-sm font-medium text-brand-navy">
            Your account deletion has been requested
          </p>
        ) : (
          <>
            <label className="flex items-center gap-2 text-sm font-medium text-brand-ink">
              <input type="checkbox" checked={confirmDelete} onChange={(e) => setConfirmDelete(e.target.checked)} />
              I understand this cannot be undone
            </label>
            <button
              type="button"
              onClick={() => void runDeletion()}
              disabled={!confirmDelete || busy !== null}
              className="btn-danger"
            >
              {busy === 'deletion' ? 'Deleting…' : 'Delete my account'}
            </button>
          </>
        )}
        {deleteError && (
          <p role="alert" className="text-sm text-red-800">
            <SafeText text={deleteError} />
          </p>
        )}
      </section>

      {/* (d) Cookie consent withdrawal */}
      {showConsent && (
        <section aria-labelledby="privacy-cookies" className="card space-y-4">
          <h2 id="privacy-cookies" className="section-title">
            Analytics cookies
          </h2>
          <p className="text-sm text-slate-700">Withdraw your consent to analytics cookies at any time.</p>
          <button type="button" onClick={() => void onWithdrawConsent()} className="btn-secondary">
            Withdraw consent
          </button>
          {consentError && (
            <p role="alert" className="text-sm text-red-800">
              <SafeText text={consentError} />
            </p>
          )}
          <p role="status" className="text-sm font-medium text-brand-navy">
            {consentNotice}
          </p>
        </section>
      )}

      <ReauthDialog open={reauthFor !== null} onClose={() => setReauthFor(null)} onSuccess={onReauthSuccess} />
    </section>
  );
}
