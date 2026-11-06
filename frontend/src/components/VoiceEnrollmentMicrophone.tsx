import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError } from '../api/client';
import { formatQuality, uploadMicrophoneEnrollment } from '../api/voice';
import { estimateQuality, NOISE_FLOOR_WARN_DBFS, type QualityEstimate } from '../audio/levels';
import { assessPreRoll, describeCaptureSettings, PRE_ROLL_MS, type PreRollResult } from '../audio/preroll';
import { RECORDING_PROMPTS } from '../audio/prompts';
import { convertToWav, startRecording, type ActiveRecording } from '../audio/recorder';
import { useMicrophone } from '../audio/useMicrophone';
import LevelMeter from './LevelMeter';
import ProgressBar from './ProgressBar';

interface VoiceEnrollmentMicrophoneProps {
  consentId: string;
}

type RecordingStatus = 'recording' | 'processing' | 'done' | 'error';

interface PromptRecording {
  status: RecordingStatus;
  wav?: Blob;
  url?: string;
  durationSec?: number;
  quality?: QualityEstimate;
  error?: string;
}

type UploadState =
  | { state: 'idle' }
  | { state: 'uploading' }
  | { state: 'success'; message: string; clipScores: (number | null)[] }
  | { state: 'error'; message: string };

/** Silent pre-roll before the first recording on a microphone (bugfix 2.7). */
type NoiseCheck =
  | { state: 'idle' }
  | { state: 'measuring' }
  | { state: 'done'; deviceId: string; result: PreRollResult };

/** Auto-stop so a forgotten recording doesn't run forever. */
const MAX_PROMPT_SECONDS = 30;
/** Requirement 6.8 guidance for instant cloning. */
const INSTANT_CLONE_TARGET_SECONDS = 180;
const PROMPTS = RECORDING_PROMPTS;

function formatTime(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

const GRADE_STYLES: Record<QualityEstimate['grade'], string> = {
  good: 'bg-emerald-100 text-emerald-900',
  fair: 'bg-amber-100 text-amber-900',
  poor: 'bg-red-100 text-red-900',
};

export default function VoiceEnrollmentMicrophone({ consentId }: VoiceEnrollmentMicrophoneProps) {
  const mic = useMicrophone();
  const [index, setIndex] = useState(0);
  const [recordings, setRecordings] = useState<Record<string, PromptRecording>>({});
  const [recordingId, setRecordingId] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [announcement, setAnnouncement] = useState('');
  const [profileName, setProfileName] = useState('');
  const [upload, setUpload] = useState<UploadState>({ state: 'idle' });
  const [noiseCheck, setNoiseCheck] = useState<NoiseCheck>({ state: 'idle' });

  const activeRef = useRef<{ rec: ActiveRecording; promptId: string; startedAt: number } | null>(null);
  const timerRef = useRef<number | null>(null);
  const urlByPrompt = useRef(new Map<string, string>());
  const finishRef = useRef<() => Promise<void>>(async () => {});

  const prompt = PROMPTS[index];
  const current = recordings[prompt.id];
  const isRecording = recordingId !== null;
  const measuring = noiseCheck.state === 'measuring';
  const noiseResult = noiseCheck.state === 'done' && noiseCheck.deviceId === mic.deviceId ? noiseCheck.result : null;
  const busy = isRecording || measuring;
  const processing = Object.values(recordings).some((r) => r.status === 'processing');
  const completed = PROMPTS.filter((p) => recordings[p.id]?.status === 'done').length;
  const totalSeconds = PROMPTS.reduce((sum, p) => sum + (recordings[p.id]?.durationSec ?? 0), 0);
  const promptNumber = (id: string) => PROMPTS.findIndex((p) => p.id === id) + 1;

  const replaceRecording = (id: string, rec: PromptRecording | undefined) => {
    const prevUrl = urlByPrompt.current.get(id);
    if (prevUrl && prevUrl !== rec?.url) {
      URL.revokeObjectURL(prevUrl);
      urlByPrompt.current.delete(id);
    }
    if (rec?.url) urlByPrompt.current.set(id, rec.url);
    setRecordings((prev) => {
      const next = { ...prev };
      if (rec) next[id] = rec;
      else delete next[id];
      return next;
    });
  };

  const clearTimer = () => {
    if (timerRef.current !== null) window.clearInterval(timerRef.current);
    timerRef.current = null;
  };

  const finishRecording = async () => {
    const active = activeRef.current;
    if (!active) return;
    activeRef.current = null;
    clearTimer();
    setRecordingId(null);
    const { promptId } = active;
    const n = promptNumber(promptId);
    replaceRecording(promptId, { status: 'processing' });
    setAnnouncement(`Recording stopped. Processing prompt ${n}.`);
    try {
      const blob = await active.rec.stop();
      const result = await convertToWav(blob);
      const quality = estimateQuality(result.analysis);
      const url = URL.createObjectURL(result.wav);
      replaceRecording(promptId, {
        status: 'done',
        wav: result.wav,
        url,
        durationSec: result.durationSec,
        quality,
      });
      setAnnouncement(
        `Prompt ${n} saved: ${result.durationSec.toFixed(1)} seconds, quality ${quality.grade}.` +
          (quality.grade === 'poor' ? ' Consider retrying this prompt.' : ''),
      );
    } catch {
      replaceRecording(promptId, {
        status: 'error',
        error: 'This recording could not be processed. Please record it again.',
      });
      setAnnouncement(`Prompt ${n} could not be processed. Please record it again.`);
    }
  };
  finishRef.current = finishRecording;

  const beginRecording = () => {
    if (!mic.stream || activeRef.current || processing) return;
    const id = prompt.id;
    setUpload({ state: 'idle' });
    try {
      const rec = startRecording(mic.stream);
      activeRef.current = { rec, promptId: id, startedAt: performance.now() };
      replaceRecording(id, { status: 'recording' });
      setRecordingId(id);
      setElapsed(0);
      timerRef.current = window.setInterval(() => {
        const a = activeRef.current;
        if (!a) return;
        const secs = (performance.now() - a.startedAt) / 1000;
        setElapsed(secs);
        if (secs >= MAX_PROMPT_SECONDS) void finishRef.current();
      }, 200);
      setAnnouncement(`Recording prompt ${index + 1}. Read the sentence, then press Stop.`);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Recording could not start.';
      replaceRecording(id, { status: 'error', error: message });
      setAnnouncement(message);
    }
  };

  /** Measure the room for PRE_ROLL_MS of silence on the current microphone. */
  const checkRoomNoise = async (): Promise<PreRollResult | null> => {
    if (!mic.stream || measuring || isRecording) return null;
    const device = mic.deviceId;
    setNoiseCheck({ state: 'measuring' });
    const result = assessPreRoll(await mic.measureNoiseFloor(PRE_ROLL_MS));
    setNoiseCheck({ state: 'done', deviceId: device, result });
    return result;
  };

  /**
   * Record: the first take on a microphone starts with the silent pre-roll. A quiet room goes
   * straight on to recording; a noisy one shows the guidance first, and the next press records.
   */
  const onRecord = async () => {
    if (!mic.stream || activeRef.current || processing || measuring) return;
    if (noiseResult) {
      beginRecording();
      return;
    }
    const result = await checkRoomNoise();
    if (result && !result.noisy) beginRecording();
  };

  // If the microphone disappears mid-take, close out the recording.
  useEffect(() => {
    if (!mic.stream && activeRef.current) void finishRef.current();
  }, [mic.stream]);

  // Unmount: stop any recorder and release object URLs.
  useEffect(() => {
    const urls = urlByPrompt.current;
    return () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
      void activeRef.current?.rec.stop();
      activeRef.current = null;
      urls.forEach((u) => URL.revokeObjectURL(u));
      urls.clear();
    };
  }, []);

  const canSubmit =
    completed === PROMPTS.length &&
    profileName.trim().length > 0 &&
    !isRecording &&
    !processing &&
    upload.state !== 'uploading';

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    setUpload({ state: 'uploading' });
    try {
      const items = PROMPTS.map((p) => {
        const r = recordings[p.id];
        if (!r?.wav) throw new Error(`Missing recording for prompt ${p.id}`);
        return { promptId: p.id, wav: r.wav, durationSec: r.durationSec ?? 0 };
      });
      const res = await uploadMicrophoneEnrollment({ profileName: profileName.trim(), consentId, items });
      const uploaded = res.profile_id ? `Enrollment uploaded. Profile ID: ${res.profile_id}.` : 'Enrollment uploaded.';
      setUpload({
        state: 'success',
        // bugfix 2.8: overall and per-prompt quality of the cleaned audio, as scored by the server.
        message: res.quality_score != null ? `${uploaded} Overall quality: ${formatQuality(res.quality_score)}.` : uploaded,
        clipScores: res.clip_scores ?? [],
      });
    } catch (err) {
      setUpload({
        state: 'error',
        message: err instanceof ApiError ? err.message : 'Upload failed. Please try again.',
      });
    }
  };

  return (
    <div className="space-y-6">
      {/* Screen-reader announcements for recording state changes. */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>

      <section aria-labelledby="mic-setup-title" className="card space-y-4">
        <h2 id="mic-setup-title" className="text-xl">
          1. Microphone setup
        </h2>

        {mic.status === 'idle' && (
          <div className="space-y-3">
            <p className="text-sm">
              Use a quiet room and keep about a hand&apos;s width between you and the microphone. Your browser will ask
              for permission to use it.
            </p>
            <button type="button" className="btn-primary" onClick={() => void mic.start()}>
              Enable microphone
            </button>
          </div>
        )}

        {mic.status === 'requesting' && (
          <p role="status" className="text-sm">
            Waiting for microphone permission. Check the prompt from your browser.
          </p>
        )}

        {(mic.status === 'denied' || mic.status === 'error') && mic.error && (
          <div role="alert" className="space-y-3 rounded-md border-2 border-red-700 bg-red-50 p-4 text-sm text-red-900">
            <p className="font-semibold">
              {mic.status === 'denied' ? 'Microphone permission denied' : 'Microphone unavailable'}
            </p>
            <p>{mic.error.message}</p>
            {mic.error.kind !== 'unsupported' && (
              <button type="button" className="btn-primary" onClick={() => void mic.start(mic.deviceId || undefined)}>
                Try again
              </button>
            )}
          </div>
        )}

        {mic.status === 'granted' && (
          <div className="space-y-4">
            <div>
              <label htmlFor="mic-device" className="field-label">
                Microphone
              </label>
              <select
                id="mic-device"
                className="field-input max-w-md"
                value={mic.deviceId}
                disabled={busy}
                onChange={(e) => mic.selectDevice(e.target.value)}
              >
                {mic.devices.length === 0 && <option value="">Default microphone</option>}
                {mic.devices.map((d, i) => (
                  <option key={d.deviceId || i} value={d.deviceId}>
                    {d.label || `Microphone ${i + 1}`}
                  </option>
                ))}
              </select>
              {describeCaptureSettings(mic.settings) && (
                <p className="mt-1 text-sm text-slate-600">Capture: {describeCaptureSettings(mic.settings)}</p>
              )}
            </div>

            <LevelMeter percent={mic.level.percent} db={mic.level.db} clipping={mic.level.clipping} />

            <div className="space-y-2 text-sm">
              <p>
                Before your first recording we listen to {PRE_ROLL_MS / 1000} seconds of silence to measure the room
                noise. Stay quiet while it runs.
              </p>
              {measuring && (
                <p role="status" className="rounded-md bg-brand-surface px-3 py-2 text-brand-navy">
                  Measuring room noise. Stay silent for {PRE_ROLL_MS / 1000} seconds…
                </p>
              )}
              {noiseResult && !noiseResult.noisy && (
                <p role="status" className="rounded-md bg-emerald-100 px-3 py-2 text-emerald-900">
                  {noiseResult.floorDb === null
                    ? 'Room noise could not be measured. You can still record; listen back to each take.'
                    : `Room noise is fine (about ${Math.round(noiseResult.floorDb)} dBFS). You can record.`}
                </p>
              )}
              {noiseResult?.noisy && (
                <div role="alert" className="space-y-2 rounded-md border-2 border-amber-600 bg-amber-50 px-3 py-2 text-amber-900">
                  <p>
                    <strong>Noisy room:</strong> the background is about {Math.round(noiseResult.floorDb ?? 0)} dBFS
                    while you are silent (aim for below {NOISE_FLOOR_WARN_DBFS} dBFS). Before you record:
                  </p>
                  <ul className="list-disc pl-5">
                    {noiseResult.guidance.map((g) => (
                      <li key={g}>{g}</li>
                    ))}
                  </ul>
                  <p>Then check again, or press Record to record anyway.</p>
                </div>
              )}
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void checkRoomNoise()}
                disabled={busy || processing}
              >
                {noiseResult ? 'Check room noise again' : 'Check room noise'}
              </button>
            </div>

            <div aria-live="polite" className="space-y-2 text-sm">
              {mic.level.clipping && (
                <p className="rounded-md bg-red-100 px-3 py-2 text-red-900">
                  <strong>Clipping:</strong> your input is too loud. Lower the mic gain or move back a little.
                </p>
              )}
              {mic.level.noisy && (
                <p className="rounded-md bg-amber-100 px-3 py-2 text-amber-900">
                  <strong>Background noise:</strong> the room is noisy during pauses
                  {mic.level.noiseFloorDb !== null ? ` (about ${Math.round(mic.level.noiseFloorDb)} dBFS)` : ''}. Try a
                  quieter space or switch off fans and notifications.
                </p>
              )}
            </div>
          </div>
        )}
      </section>

      <section aria-labelledby="prompts-title" className="card space-y-5">
        <h2 id="prompts-title" className="text-xl">
          2. Read the prompts
        </h2>
        <ProgressBar completed={completed} total={PROMPTS.length} label="Recording progress" />
        <p className="text-sm text-slate-600">
          Total recorded: {formatTime(totalSeconds)}. Instant cloning needs at least {formatTime(INSTANT_CLONE_TARGET_SECONDS)}{' '}
          of audio overall.
        </p>

        <div className="rounded-lg border border-slate-200 bg-brand-surface p-5">
          <p className="text-sm font-medium text-slate-600">
            Prompt {index + 1} of {PROMPTS.length}
          </p>
          <p className="mt-2 font-heading text-2xl leading-snug text-brand-navy">{prompt.text}</p>
          <p className="mt-2 text-sm text-slate-700">{prompt.direction}</p>

          <div className="mt-4 flex flex-wrap items-center gap-3">
            {recordingId === prompt.id ? (
              <button type="button" className="btn-danger" onClick={() => void finishRecording()}>
                <span className="h-2.5 w-2.5 rounded-sm bg-white" aria-hidden="true" />
                Stop recording
              </button>
            ) : current?.status === 'done' || current?.status === 'error' ? (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void onRecord()}
                disabled={mic.status !== 'granted' || busy || processing}
              >
                Retry prompt {index + 1}
              </button>
            ) : (
              <button
                type="button"
                className="btn-primary"
                onClick={() => void onRecord()}
                disabled={mic.status !== 'granted' || busy || processing}
              >
                <span className="h-2.5 w-2.5 rounded-full bg-red-500" aria-hidden="true" />
                {measuring ? 'Checking room noise…' : 'Record'}
              </button>
            )}

            {recordingId === prompt.id && (
              <span className="flex items-center gap-2 text-sm font-medium text-red-800">
                <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-red-600" aria-hidden="true" />
                Recording {formatTime(elapsed)} / {formatTime(MAX_PROMPT_SECONDS)}
              </span>
            )}
            {current?.status === 'processing' && <span className="text-sm">Processing…</span>}
            {mic.status !== 'granted' && <span className="text-sm text-slate-600">Enable the microphone to record.</span>}
          </div>

          {current?.status === 'error' && current.error && (
            <p className="mt-3 text-sm text-red-800">{current.error}</p>
          )}

          {current?.status === 'done' && current.url && current.quality && (
            <div className="mt-4 space-y-2">
              <audio controls src={current.url} className="w-full" aria-label={`Playback of prompt ${index + 1}`} />
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span>Duration: {(current.durationSec ?? 0).toFixed(1)} s</span>
                <span className={`rounded px-2 py-0.5 font-semibold ${GRADE_STYLES[current.quality.grade]}`}>
                  Quality: {current.quality.grade} ({current.quality.score}/100)
                </span>
              </div>
              {current.quality.issues.length > 0 && (
                <ul className="list-disc pl-5 text-sm text-slate-800">
                  {current.quality.issues.map((issue) => (
                    <li key={issue}>{issue}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <div className="mt-5 flex gap-2">
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setIndex((i) => Math.max(0, i - 1))}
              disabled={index === 0 || busy}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setIndex((i) => Math.min(PROMPTS.length - 1, i + 1))}
              disabled={index === PROMPTS.length - 1 || busy}
            >
              Next
            </button>
          </div>
        </div>

        <nav aria-label="All prompts">
          <ol className="grid gap-2 sm:grid-cols-3 lg:grid-cols-5">
            {PROMPTS.map((p, i) => {
              const r = recordings[p.id];
              const state =
                r?.status === 'done'
                  ? `done, ${r.quality?.grade ?? ''} quality`
                  : r?.status === 'error'
                    ? 'needs retry'
                    : r?.status === 'recording'
                      ? 'recording'
                      : r?.status === 'processing'
                        ? 'processing'
                        : 'not recorded';
              return (
                <li key={p.id}>
                  <button
                    type="button"
                    onClick={() => setIndex(i)}
                    disabled={busy}
                    aria-current={i === index ? 'step' : undefined}
                    className={`w-full rounded-md border px-3 py-2 text-left text-sm ${
                      i === index ? 'border-brand-navy bg-brand-navy text-white' : 'border-slate-300 bg-white'
                    } disabled:cursor-not-allowed`}
                  >
                    <span className="font-semibold">Prompt {i + 1}</span>
                    <span className="block text-xs">{state}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>
      </section>

      <form onSubmit={handleSubmit} aria-labelledby="submit-title" className="card space-y-4">
        <h2 id="submit-title" className="text-xl">
          3. Create voice profile
        </h2>
        <div>
          <label htmlFor="profile-name" className="field-label">
            Profile name
          </label>
          <input
            id="profile-name"
            type="text"
            className="field-input max-w-md"
            value={profileName}
            onChange={(e) => setProfileName(e.target.value)}
            placeholder="e.g. My lecture voice"
          />
        </div>
        {!canSubmit && upload.state !== 'uploading' && (
          <p className="text-sm text-slate-600" id="submit-hint">
            {completed < PROMPTS.length
              ? `Record all ${PROMPTS.length} prompts to continue (${PROMPTS.length - completed} left).`
              : 'Enter a profile name to continue.'}
          </p>
        )}
        <button type="submit" className="btn-accent" disabled={!canSubmit} aria-describedby="submit-hint">
          {upload.state === 'uploading' ? 'Uploading…' : 'Upload enrollment'}
        </button>
        <div aria-live="polite">
          {upload.state === 'success' && (
            <div className="space-y-2">
              <p className="text-sm text-emerald-900">{upload.message}</p>
              {upload.clipScores.length > 0 && (
                <ul className="grid gap-1 text-sm text-slate-800 sm:grid-cols-3" aria-label="Quality of each cleaned prompt">
                  {upload.clipScores.map((score, i) => (
                    <li key={PROMPTS[i]?.id ?? i}>
                      Prompt {i + 1}: {formatQuality(score)}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {upload.state === 'error' && (
            <p role="alert" className="text-sm text-red-800">
              {upload.message}
            </p>
          )}
        </div>
      </form>
    </div>
  );
}
