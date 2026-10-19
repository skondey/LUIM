import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import { formatQuality, listVoices, type VoiceProfileSummary } from '../api/voice';

type LoadState =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; voices: VoiceProfileSummary[] };

// Profile list; each entry links to /profiles/:id (details, consent history, manage actions).
export default function ProfilesPage() {
  const [data, setData] = useState<LoadState>({ state: 'loading' });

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

  return (
    <div className="space-y-4">
      <h1 className="text-3xl">Voice profiles</h1>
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
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
