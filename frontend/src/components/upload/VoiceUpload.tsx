import { useEffect, useId, useRef, useState, type DragEvent, type FormEvent, type KeyboardEvent } from 'react';
import { Link } from 'react-router-dom';
import { ATTESTATION_TEXT, formatQuality } from '../../api/voice';
import {
  ACCEPT_ATTR,
  ACCEPTED_FORMATS_TEXT,
  approveClips,
  fetchClipAudioUrl,
  hasAcceptedExtension,
  isConsentNotFoundError,
  uploadRecording,
  type ApproveResult,
  type UploadClip,
  type UploadResult,
} from './uploadApi';

function ClipAudio({ url, label }: { url: string; label: string }) {
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    let objectUrl: string | null = null;
    fetchClipAudioUrl(url, ctrl.signal)
      .then((u) => {
        objectUrl = u;
        setSrc(u);
      })
      .catch((e: unknown) => {
        if (!ctrl.signal.aborted) setError(e instanceof Error ? e.message : 'Could not load audio');
      });
    return () => {
      ctrl.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [url]);
  if (error) return <span className="text-sm text-red-700">{error}</span>;
  if (!src) return <span className="text-sm">Loading audio…</span>;
  return <audio controls preload="none" src={src} aria-label={label} />;
}

export interface VoiceUploadProps {
  consentId: string;
  profileName: string;
  onApproved?: (result: ApproveResult) => void;
}

/** Recommended amount of approved speech for cloning: 3–5 minutes. */
const RECOMMENDED_MIN_SECONDS = 3 * 60;

const CONSENT_NOT_FOUND = "This consent ID wasn't found for your account. Pick one from the list or sign a new consent.";

/** Drop zone + keyboard file input, upload progress, clip review and approval (task 31.2). */
export default function VoiceUpload({ consentId, profileName, onApproved }: VoiceUploadProps) {
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [result, setResult] = useState<UploadResult | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [includeFlagged, setIncludeFlagged] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [consentNotFound, setConsentNotFound] = useState(false);
  const [busy, setBusy] = useState(false);
  const [approved, setApproved] = useState<ApproveResult | null>(null);
  // Unticked by default: the speaker must tick it themself (never pre-checked).
  const [attestOwnVoice, setAttestOwnVoice] = useState(false);

  // A different consent was chosen: the previous "not found" no longer applies.
  useEffect(() => {
    setConsentNotFound(false);
  }, [consentId]);

  function fail(err: unknown, fallback: string) {
    if (isConsentNotFoundError(err)) {
      setConsentNotFound(true);
      setError(null);
      return;
    }
    setError(err instanceof Error ? err.message : fallback);
  }

  function choose(f: File | undefined | null) {
    setError(null);
    if (!f) return;
    if (!hasAcceptedExtension(f.name)) {
      setError('Choose an MP4, M4A, MP3, WAV, FLAC or OGG file.');
      return;
    }
    setFile(f);
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    choose(e.dataTransfer.files?.[0]);
  }

  function onZoneKey(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      inputRef.current?.click();
    }
  }

  async function onUpload(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    if (!consentId || !profileName.trim()) {
      setError('Choose a signed consent and enter a profile name first.');
      return;
    }
    setBusy(true);
    setError(null);
    setConsentNotFound(false);
    setProgress(0);
    try {
      const r = await uploadRecording(file, consentId, profileName, setProgress);
      setResult(r);
      setSelected(new Set(r.clips.filter((c) => c.recommended).map((c) => c.id)));
    } catch (err) {
      fail(err, 'Upload failed');
    } finally {
      setBusy(false);
      setProgress(null);
    }
  }

  function toggle(clip: UploadClip) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(clip.id)) next.delete(clip.id);
      else next.add(clip.id);
      return next;
    });
  }

  const flaggedSelected = result?.clips.some((c) => c.flagged && selected.has(c.id)) ?? false;
  const selectedClips = result?.clips.filter((c) => selected.has(c.id)) ?? [];
  const selectedSeconds = selectedClips.reduce((s, c) => s + c.duration_s, 0);
  // Overall score of the selection: the mean the backend stores on the profile (bugfix 2.8).
  const selectedQuality = selectedClips.length
    ? selectedClips.reduce((s, c) => s + c.quality_score, 0) / selectedClips.length
    : null;

  async function onApprove() {
    if (!result) return;
    setBusy(true);
    setError(null);
    try {
      const r = await approveClips(result.upload_id, [...selected], includeFlagged, attestOwnVoice);
      setApproved(r);
      onApproved?.(r);
    } catch (err) {
      fail(err, 'Approval failed');
    } finally {
      setBusy(false);
    }
  }

  if (approved) {
    return (
      <div className="card" role="status">
        <p>
          Voice profile created ({approved.status}).{' '}
          {approved.cloned ? (
            approved.status === 'active' ? (
              'Your voice was cloned and is active.'
            ) : (
              'Your voice was cloned.'
            )
          ) : (
            <>
              The voice is not cloned yet.{' '}
              <Link to={`/profiles/${encodeURIComponent(approved.profile_id)}/verify`} className="font-semibold underline">
                Activate your voice now
              </Link>
            </>
          )}
        </p>
        {approved.quality_score !== null && (
          <p className="text-sm">Overall quality of the approved clips: {formatQuality(approved.quality_score)}</p>
        )}
        {approved.warnings.length > 0 && (
          <ul className="list-disc pl-5 text-sm">
            {approved.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {!result && (
        <form onSubmit={onUpload} className="space-y-3">
          <div
            role="button"
            tabIndex={0}
            aria-describedby={`${inputId}-help`}
            aria-label="Drop an audio or video file here, or press Enter to choose a file"
            onKeyDown={onZoneKey}
            onClick={() => inputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={`card cursor-pointer border-2 border-dashed text-center ${dragging ? 'border-blue-600' : ''}`}
          >
            <p>{file ? `Selected: ${file.name}` : 'Drop a recording here or choose a file'}</p>
            <p id={`${inputId}-help`} className="text-sm">
              {ACCEPTED_FORMATS_TEXT}. Other speakers are flagged for review.
            </p>
          </div>
          <label htmlFor={inputId} className="block text-sm">
            Or choose a file
            <input
              id={inputId}
              ref={inputRef}
              type="file"
              accept={ACCEPT_ATTR}
              className="block"
              onChange={(e) => choose(e.target.files?.[0])}
            />
          </label>
          {progress !== null && (
            <div>
              <label htmlFor={`${inputId}-progress`} className="text-sm">
                {progress < 1 ? 'Uploading…' : 'Processing: cleaning audio and cutting clips…'}
              </label>
              <progress id={`${inputId}-progress`} max={1} value={progress} className="w-full" />
            </div>
          )}
          <button type="submit" className="btn" disabled={!file || busy}>
            Upload and analyse
          </button>
        </form>
      )}

      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}

      {consentNotFound && (
        <p role="alert" className="text-sm text-red-700">
          {CONSENT_NOT_FOUND}{' '}
          <Link to="/consent" className="font-semibold underline">
            Sign a new consent
          </Link>
        </p>
      )}

      {result && (
        <section aria-labelledby={`${inputId}-clips`} className="space-y-3">
          <h2 id={`${inputId}-clips`} className="text-xl">
            Review clips ({result.clips.length})
          </h2>
          {result.warnings.length > 0 && (
            <ul className="list-disc pl-5 text-sm" aria-label="Processing warnings">
              {result.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          <ul className="space-y-2">
            {result.clips.map((clip) => {
              const cbId = `${inputId}-${clip.id}`;
              return (
                <li key={clip.id} className={`card ${clip.flagged ? 'border-amber-500' : ''}`}>
                  <div className="flex flex-wrap items-center gap-3">
                    <input id={cbId} type="checkbox" checked={selected.has(clip.id)} onChange={() => toggle(clip)} />
                    <label htmlFor={cbId}>
                      Clip {clip.id} · {clip.start_s.toFixed(1)}–{clip.end_s.toFixed(1)} s · quality{' '}
                      {(clip.quality_score * 100).toFixed(0)}%{clip.flagged ? ' · possibly another speaker' : ''}
                    </label>
                    <ClipAudio url={clip.audio_url} label={`Clip ${clip.id} audio`} />
                  </div>
                  {clip.warnings.length > 0 && <p className="text-sm">{clip.warnings.join('; ')}</p>}
                </li>
              );
            })}
          </ul>
          {flaggedSelected && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={includeFlagged} onChange={(e) => setIncludeFlagged(e.target.checked)} />
              I listened to the flagged clips and only my voice is heard.
            </label>
          )}
          <div className="space-y-1">
            <p className="text-sm font-medium" aria-live="polite">
              Selected {selected.size} {selected.size === 1 ? 'clip' : 'clips'} ({(selectedSeconds / 60).toFixed(1)} min)
              {selectedQuality !== null ? ` · overall quality ${formatQuality(selectedQuality)}` : ''}
              {selected.size > 0 && selectedSeconds < RECOMMENDED_MIN_SECONDS
                ? ' · a little more audio usually gives a closer match'
                : ''}
            </p>
            <p className="text-sm text-slate-700">
              We recommend 3–5 minutes of clear speech. Selecting more is fine: clips are combined into larger files for
              cloning, so none of your audio is dropped.
            </p>
          </div>
          <div className="space-y-1">
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={attestOwnVoice}
                onChange={(e) => setAttestOwnVoice(e.target.checked)}
                aria-describedby={`${inputId}-attest-help`}
              />
              <span>{ATTESTATION_TEXT}</span>
            </label>
            <p id={`${inputId}-attest-help`} className="text-sm text-slate-700">
              Tick this to clone and activate your voice right away. Leave it unticked if this is someone else&apos;s voice:
              they activate it later with a live phrase check.
            </p>
          </div>
          <button
            type="button"
            className="btn"
            disabled={busy || selected.size === 0 || (flaggedSelected && !includeFlagged)}
            onClick={onApprove}
          >
            Approve selected clips
          </button>
        </section>
      )}
    </div>
  );
}
