import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ApiError } from '../api/client';
import { formatQuality, listVoices, type DeleteVoiceResult, type VoiceProfileSummary } from '../api/voice';
import DeleteVoiceButton from '../components/DeleteVoiceButton';

type LoadState =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; voices: VoiceProfileSummary[] };

/** Shown after a profile was deleted (also passed as router state from the detail page). */
export interface ProfilesNotice {
  deletedName: string;
  warnings: string[];
}

function readNotice(state: unknown): ProfilesNotice | null {
  if (!state || typeof state !== 'object' || !('notice' in state)) return null;
  const n = (state as { notice: unknown }).notice;
  if (!n || typeof n !== 'object') return null;
  const { deletedName, warnings } = n as Partial<ProfilesNotice>;
  if (typeof deletedName !== 'string') return null;
  return { deletedName, warnings: Array.isArray(warnings) ? warnings.filter((w) => typeof w === 'string') : [] };
}

// Profile list; each entry links to /profiles/:id (details, consent history, manage actions).
export default function ProfilesPage() {
  const location = useLocation();
  const [data, setData] = useState<LoadState>({ state: 'loading' });
  const [notice, setNotice] = useState<ProfilesNotice | null>(() => readNotice(location.state));

  useEffect(() => {
    const controller = new AbortController();
    listVoices(controller.signal)
      .then((voices) => setData({ state: 'ready', voices }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setData({
          state: 'error',
          message: err instanceof ApiError ? err.message : 'Voice profiles could not be loaded.',
        });
      });
    return () => controller.abort();
  }, []);

  function onDeleted(voice: VoiceProfileSummary, result: DeleteVoiceResult) {
    setData((prev) =>
      prev.state === 'ready' ? { state: 'ready', voices: prev.voices.filter((v) => v.id !== voice.id) } : prev,
    );
    setNotice({ deletedName: voice.name, warnings: result.warnings });
  }

  return (
    <div className="space-y-4">
      <h1 className="text-3xl">Voice profiles</h1>
      {notice && (
        <div role="status" className="card space-y-1 text-sm">
          <p>Deleted voice profile &lsquo;{notice.deletedName}&rsquo;.</p>
          {notice.warnings.length > 0 && (
            <ul className="list-disc pl-5 text-amber-900" aria-label="Deletion warnings">
              {notice.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      <div className="card" aria-live="polite" aria-busy={data.state === 'loading'}>
        {data.state === 'loading' && <p className="text-sm">Loading voice profiles…</p>}
        {data.state === 'error' && (
          <p role="alert" className="text-sm text-red-800">
            {data.message}
          </p>
        )}
        {data.state === 'ready' && data.voices.length === 0 && (
          <p className="text-sm">No voice profiles yet. Record your voice to create one.</p>
        )}
        {data.state === 'ready' && data.voices.length > 0 && (
          <ul className="divide-y divide-slate-200">
            {data.voices.map((v) => (
              <li key={v.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <Link to={`/profiles/${encodeURIComponent(v.id)}`} className="font-medium text-brand-navy hover:underline">
                  {v.name}
                  {v.version ? <span className="text-slate-600"> (v{v.version})</span> : null}
                </Link>
                {v.status === 'pending_verification' && (
                  <Link
                    to={`/profiles/${encodeURIComponent(v.id)}/verify`}
                    className="rounded-full bg-amber-100 px-3 py-1 text-xs font-semibold text-amber-900 hover:underline"
                  >
                    Pending verification · Verify now<span className="sr-only"> ({v.name})</span>
                  </Link>
                )}
                <span className="text-sm text-slate-600">
                  {v.status ?? 'unknown status'}
                  {` · quality ${formatQuality(v.quality_score)}`}
                  {v.created_at ? ` · created ${new Date(v.created_at).toLocaleDateString()}` : ''}
                </span>
                <DeleteVoiceButton
                  id={v.id}
                  name={v.name}
                  label="Delete"
                  className="btn-danger px-3 py-1 text-xs"
                  onDeleted={(result) => onDeleted(v, result)}
                />
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
