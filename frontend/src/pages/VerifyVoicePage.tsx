import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  ATTESTATION_TEXT,
  attestOwnVoice,
  createVerificationChallenge,
  formatCountdown,
  getVoice,
  remainingMs,
  submitVerification,
  type AttestResult,
  type VerificationChallenge,
  type VerificationMode,
  type VerificationResult,
} from '../api/voice';
import { convertToWav, startRecording, type ActiveRecording } from '../audio/recorder';
import { useMicrophone } from '../audio/useMicrophone';
import LevelMeter from '../components/LevelMeter';

/** Backend limit (ddi_ai.voice_engine.verification.MAX_CLIP_SECONDS). */
const MAX_CLIP_SECONDS = 30;
const DEPENDENCY_MESSAGE =
  'Server is missing voice verification packages (faster-whisper, resemblyzer); ask the admin to install requirements-voice.txt.';
/** Bad audio (too long/short, wrong format) or network errors never use up the phrase. */
const KEEPS_CHALLENGE = new Set([0, 413, 415, 422]);

interface Take {
  blob: Blob;
  url: string;
  seconds: number;
}

interface Problem {
  message: string;
  /** The current phrase can no longer be used; offer a new one. */
  offerNewPhrase: boolean;
}

function describeError(err: unknown, context: 'challenge' | 'submit'): Problem {
  const fallback =
    context === 'challenge' ? 'Could not get a phrase. Please try again.' : 'Verification could not be submitted. Please try again.';
  if (!(err instanceof ApiError)) return { message: fallback, offerNewPhrase: false };
  if (err.status === 503) {
    return {
      message: err.message.includes('requirements-voice') ? DEPENDENCY_MESSAGE : err.message,
      offerNewPhrase: false,
    };
  }
  if (err.status === 410) return { message: 'This phrase expired. Get a new phrase and read it again.', offerNewPhrase: true };
  // 429: per-hour phrase limit (challenge) or no attempts left on this phrase (submit); the detail says which.
  return { message: err.message, offerNewPhrase: context === 'submit' && !KEEPS_CHALLENGE.has(err.status) };
}

export default function VerifyVoicePage() {
  const { id = '' } = useParams();
  const profilePath = `/profiles/${encodeURIComponent(id)}`;
  const mic = useMicrophone();

  const [challenge, setChallenge] = useState<VerificationChallenge | null>(null);
  const [spent, setSpent] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [recording, setRecording] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [take, setTake] = useState<Take | null>(null);
  const [busy, setBusy] = useState<'challenge' | 'submit' | null>(null);
  const [result, setResult] = useState<VerificationResult | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [announcement, setAnnouncement] = useState('');
  // Self-attestation (voice.verification.mode = attestation): the box starts unticked.
  const [mode, setMode] = useState<VerificationMode | null>(null);
  // Where `mode` came from; 'missing'/'error' fall back to live and show a notice.
  const [modeSource, setModeSource] = useState<'server' | 'missing' | 'error' | null>(null);
  const [modeError, setModeError] = useState('');
  const [attestChecked, setAttestChecked] = useState(false);
  const [attestBusy, setAttestBusy] = useState(false);
  const [attested, setAttested] = useState<AttestResult | null>(null);
  const [attestError, setAttestError] = useState<string | null>(null);

  const activeRef = useRef<{ rec: ActiveRecording; startedAt: number } | null>(null);
  const timerRef = useRef<number | null>(null);
  const takeUrlRef = useRef<string | null>(null);
  const finishRef = useRef<() => Promise<void>>(async () => {});
  const phraseRef = useRef<HTMLParagraphElement>(null);
  const resultRef = useRef<HTMLHeadingElement>(null);
  const recordRef = useRef<HTMLButtonElement>(null);

  const passed = result?.passed === true;
  const activated = passed || attested !== null;
  const attestationMode = mode === 'attestation';
  const msLeft = challenge ? remainingMs(challenge.expires_at, now) : 0;
  const expired = challenge !== null && msLeft === 0;
  const outOfAttempts = result !== null && !result.passed && result.attempts_remaining <= 0;
  const usable = challenge !== null && !expired && !spent && !outOfAttempts && !passed;

  const replaceTake = (next: Take | null) => {
    if (takeUrlRef.current && takeUrlRef.current !== next?.url) URL.revokeObjectURL(takeUrlRef.current);
    takeUrlRef.current = next?.url ?? null;
    setTake(next);
  };

  const clearTimer = () => {
    if (timerRef.current !== null) window.clearInterval(timerRef.current);
    timerRef.current = null;
  };

  // Countdown tick while a phrase is live.
  useEffect(() => {
    if (!challenge || expired || passed) return;
    const t = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(t);
  }, [challenge, expired, passed]);

  useEffect(() => {
    if (expired && !passed) setAnnouncement('The phrase expired. Get a new phrase to continue.');
  }, [expired, passed]);

  // Move focus to the phrase / result so keyboard and screen-reader users land on it.
  useEffect(() => {
    if (challenge) phraseRef.current?.focus();
  }, [challenge]);
  useEffect(() => {
    if (result || attested) resultRef.current?.focus();
  }, [result, attested]);

  // The profile says which activation path applies (attestation shows the checkbox card first).
  useEffect(() => {
    const controller = new AbortController();
    getVoice(id, controller.signal)
      .then((voice) => {
        // An older API process does not report verification_mode at all.
        setMode(voice.verification_mode ?? 'live');
        setModeSource(voice.verification_mode === undefined ? 'missing' : 'server');
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setMode('live');
        setModeSource('error');
        setModeError(err instanceof Error && err.message ? err.message : 'unknown error');
      });
    return () => controller.abort();
  }, [id]);

  const attest = async () => {
    if (!attestChecked || attestBusy) return;
    setAttestBusy(true);
    setAttestError(null);
    setAnnouncement('Activating your voice. This can take a few seconds.');
    try {
      const r = await attestOwnVoice(id);
      setAttested(r);
      mic.stop();
      setAnnouncement('Your voice is active.');
    } catch (err) {
      const message = err instanceof ApiError ? err.message : 'Your voice could not be activated. Please try again.';
      setAttestError(message);
      setAnnouncement(message);
    } finally {
      setAttestBusy(false);
    }
  };

  const finishRecording = async () => {
    const active = activeRef.current;
    if (!active) return;
    activeRef.current = null;
    clearTimer();
    setRecording(false);
    const seconds = Math.min(MAX_CLIP_SECONDS, (performance.now() - active.startedAt) / 1000);
    try {
      const blob = await active.rec.stop();
      replaceTake({ blob, url: URL.createObjectURL(blob), seconds });
      setAnnouncement(`Recording stopped after ${seconds.toFixed(1)} seconds. Listen back, then submit.`);
    } catch {
      setProblem({ message: 'The recording could not be saved. Please record again.', offerNewPhrase: false });
    }
  };
  finishRef.current = finishRecording;

  const beginRecording = () => {
    if (!mic.stream || activeRef.current || !usable || busy) return;
    setProblem(null);
    setResult(null);
    replaceTake(null);
    try {
      const rec = startRecording(mic.stream); // audio/webm;codecs=opus where supported
      activeRef.current = { rec, startedAt: performance.now() };
      setRecording(true);
      setElapsed(0);
      timerRef.current = window.setInterval(() => {
        const a = activeRef.current;
        if (!a) return;
        const secs = (performance.now() - a.startedAt) / 1000;
        setElapsed(secs);
        if (secs >= MAX_CLIP_SECONDS) void finishRef.current();
      }, 200);
      setAnnouncement('Recording. Read the phrase aloud, then press Stop.');
    } catch (err) {
      setProblem({ message: err instanceof Error ? err.message : 'Recording could not start.', offerNewPhrase: false });
    }
  };

  // Microphone unplugged mid-take: close out the recording.
  useEffect(() => {
    if (!mic.stream && activeRef.current) void finishRef.current();
  }, [mic.stream]);

  // Unmount: stop the recorder and release the playback URL.
  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
      void activeRef.current?.rec.stop();
      activeRef.current = null;
      if (takeUrlRef.current) URL.revokeObjectURL(takeUrlRef.current);
      takeUrlRef.current = null;
    },
    [],
  );

  const requestChallenge = async () => {
    if (busy || recording) return;
    setBusy('challenge');
    setProblem(null);
    setResult(null);
    replaceTake(null);
    try {
      const c = await createVerificationChallenge(id);
      setNow(Date.now());
      setSpent(false);
      setChallenge(c);
      setAnnouncement(`New phrase ready. You have ${c.max_attempts} attempts.`);
    } catch (err) {
      setProblem(describeError(err, 'challenge'));
    } finally {
      setBusy(null);
    }
  };

  const submit = async () => {
    if (!challenge || !take || busy || recording || !usable) return;
    setBusy('submit');
    setProblem(null);
    setAnnouncement('Checking your recording. This can take a few seconds.');
    try {
      // The backend takes WebM/Opus, Ogg/Opus or WAV; other containers (Safari's MP4) go as WAV.
      const type = take.blob.type.toLowerCase();
      const audio = type.includes('webm') || type.includes('ogg') ? take.blob : (await convertToWav(take.blob)).wav;
      const r = await submitVerification(id, challenge.challenge_id, audio);
      setResult(r);
      if (r.passed) {
        mic.stop();
        replaceTake(null);
        setAnnouncement('Voice verified. Your voice is active.');
      } else {
        setAnnouncement(`Verification did not pass. ${r.attempts_remaining} attempts remaining for this phrase.`);
      }
    } catch (err) {
      const p = describeError(err, 'submit');
      if (p.offerNewPhrase) setSpent(true);
      setProblem(p);
      setAnnouncement(p.message);
    } finally {
      setBusy(null);
    }
  };

  const tryAgain = () => {
    setResult(null);
    setProblem(null);
    replaceTake(null);
    recordRef.current?.focus();
  };

  const newPhraseButton = (label = 'New phrase') => (
    <button type="button" className="btn-secondary" onClick={() => void requestChallenge()} disabled={busy !== null || recording}>
      {busy === 'challenge' ? 'Getting phrase…' : label}
    </button>
  );

  return (
    <div className="space-y-6">
      <Link to={profilePath} className="text-sm text-brand-navy hover:underline">
        ← Back to voice profile
      </Link>
      <header>
        <h1 className="text-3xl">{attestationMode ? 'Activate your voice' : 'Verify your voice'}</h1>
        <p className="mt-2 max-w-2xl text-slate-700">
          {attestationMode
            ? 'Your profile is enrolled but not cloned yet. If this is your own voice, confirm it below and it is cloned right away.'
            : 'Your profile is enrolled but not cloned yet. To confirm the enrollment is really you, read a random phrase aloud, live. We check that you said the phrase and that your voice matches your enrollment samples. Each phrase expires after a few minutes and allows a limited number of attempts.'}
        </p>
      </header>

      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>

      {problem && (
        <div role="alert" className="card space-y-3 border-2 border-red-700 bg-red-50 text-sm text-red-900">
          <p>{problem.message}</p>
          {problem.offerNewPhrase && newPhraseButton('Get a new phrase')}
        </div>
      )}

      {activated ? (
        <section aria-labelledby="verify-result-h" className="card space-y-3 border-2 border-emerald-700 bg-emerald-50">
          <h2 id="verify-result-h" ref={resultRef} tabIndex={-1} className="text-2xl text-emerald-900 focus:outline-none">
            {passed ? 'Voice verified — your voice is active' : 'Your voice is active'}
          </h2>
          {passed && result?.similarity != null && (
            <p className="text-sm text-emerald-900">Speaker similarity: {result.similarity.toFixed(2)}</p>
          )}
          <Link to={profilePath} className="btn-primary">
            Go to your voice profile
          </Link>
        </section>
      ) : (
        <>
          {(modeSource === 'missing' || modeSource === 'error') && (
            <div role="status" className="card border-2 border-amber-600 bg-amber-50 text-sm text-amber-900">
              {modeSource === 'missing' ? (
                <p>
                  The API didn&apos;t report how voices are activated, so it&apos;s probably still running an older
                  version. Restart the API (Ctrl+C, then <code>python -m ddi_ai.api.main --profile dev</code>) and
                  reload this page to get the &apos;Activate my voice&apos; option.
                </p>
              ) : (
                <p>Could not load this voice profile ({modeError}). The live phrase check is shown instead.</p>
              )}
            </div>
          )}
          {attestationMode && (
            <section aria-labelledby="attest-h" className="card space-y-4 border-2 border-brand-gold">
              <h2 id="attest-h" className="text-xl">
                Activate my voice
              </h2>
              <p className="text-sm text-slate-700">
                Only for your own voice. Your voice is cloned with the voice provider as soon as you confirm.
              </p>
              <label className="flex items-start gap-2">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={attestChecked}
                  disabled={attestBusy}
                  onChange={(e) => setAttestChecked(e.target.checked)}
                />
                <span>{ATTESTATION_TEXT}</span>
              </label>
              {attestError && (
                <p role="alert" className="rounded-md border-2 border-red-700 bg-red-50 px-3 py-2 text-sm text-red-900">
                  {attestError}
                </p>
              )}
              <button
                type="button"
                className="btn-primary"
                disabled={!attestChecked || attestBusy}
                aria-busy={attestBusy}
                onClick={() => void attest()}
              >
                {attestBusy ? 'Activating…' : 'Activate my voice'}
              </button>
            </section>
          )}
          <LiveFlow collapsed={attestationMode}>
          <section aria-labelledby="verify-mic-h" className="card space-y-4">
            <h2 id="verify-mic-h" className="text-xl">
              1. Microphone
            </h2>
            {mic.status === 'idle' && (
              <button type="button" className="btn-primary" onClick={() => void mic.start()}>
                Enable microphone
              </button>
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
                  <label htmlFor="verify-mic-device" className="field-label">
                    Microphone
                  </label>
                  <select
                    id="verify-mic-device"
                    className="field-input max-w-md"
                    value={mic.deviceId}
                    disabled={recording}
                    onChange={(e) => mic.selectDevice(e.target.value)}
                  >
                    {mic.devices.length === 0 && <option value="">Default microphone</option>}
                    {mic.devices.map((d, i) => (
                      <option key={d.deviceId || i} value={d.deviceId}>
                        {d.label || `Microphone ${i + 1}`}
                      </option>
                    ))}
                  </select>
                </div>
                <LevelMeter percent={mic.level.percent} db={mic.level.db} clipping={mic.level.clipping} />
                {mic.level.clipping && (
                  <p className="rounded-md bg-red-100 px-3 py-2 text-sm text-red-900">
                    <strong>Clipping:</strong> your input is too loud. Lower the mic gain or move back a little.
                  </p>
                )}
              </div>
            )}
          </section>

          <section aria-labelledby="verify-phrase-h" className="card space-y-4">
            <h2 id="verify-phrase-h" className="text-xl">
              2. Your phrase
            </h2>
            {!challenge ? (
              <button type="button" className="btn-primary" onClick={() => void requestChallenge()} disabled={busy !== null}>
                {busy === 'challenge' ? 'Getting phrase…' : 'Get phrase'}
              </button>
            ) : (
              <div className="space-y-3 rounded-lg border border-slate-200 bg-brand-surface p-5">
                <p className="text-sm font-medium text-slate-600">Read this aloud, exactly as written:</p>
                <p
                  ref={phraseRef}
                  tabIndex={-1}
                  lang="en"
                  className="font-heading text-3xl leading-relaxed text-brand-navy focus:outline-none sm:text-4xl"
                >
                  {challenge.phrase}
                </p>
                <p role="timer" className={`text-sm ${expired ? 'font-semibold text-red-800' : msLeft < 60_000 ? 'text-amber-900' : 'text-slate-700'}`}>
                  {expired ? (
                    'This phrase expired.'
                  ) : (
                    <>
                      Expires in <span className="tabular-nums font-semibold">{formatCountdown(msLeft)}</span>
                    </>
                  )}
                  {` · up to ${challenge.max_attempts} attempts`}
                </p>
                {newPhraseButton()}
              </div>
            )}
          </section>

          <section aria-labelledby="verify-record-h" className="card space-y-4">
            <h2 id="verify-record-h" className="text-xl">
              3. Record and submit
            </h2>
            <div className="flex flex-wrap items-center gap-3">
              {recording ? (
                <button ref={recordRef} type="button" className="btn-danger" onClick={() => void finishRecording()}>
                  <span className="h-2.5 w-2.5 rounded-sm bg-white" aria-hidden="true" />
                  Stop recording
                </button>
              ) : (
                <button
                  ref={recordRef}
                  type="button"
                  className="btn-primary"
                  onClick={beginRecording}
                  disabled={mic.status !== 'granted' || !usable || busy !== null}
                >
                  <span className="h-2.5 w-2.5 rounded-full bg-red-500" aria-hidden="true" />
                  {take ? 'Record again' : 'Record'}
                </button>
              )}
              {recording && (
                <span className="flex items-center gap-2 text-sm font-medium text-red-800">
                  <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-red-600" aria-hidden="true" />
                  Recording {Math.floor(elapsed)} s of {MAX_CLIP_SECONDS} s (stops automatically)
                </span>
              )}
              {!recording && mic.status !== 'granted' && (
                <span className="text-sm text-slate-600">Enable the microphone to record.</span>
              )}
              {!recording && mic.status === 'granted' && !challenge && (
                <span className="text-sm text-slate-600">Get a phrase first.</span>
              )}
            </div>

            {take && (
              <div className="space-y-3">
                <audio controls src={take.url} className="w-full" aria-label="Playback of your verification recording" />
                <p className="text-sm text-slate-700">Recorded {take.seconds.toFixed(1)} s. Listen back before you submit.</p>
                <button
                  type="button"
                  className="btn-accent"
                  onClick={() => void submit()}
                  disabled={busy !== null || recording || !usable}
                  aria-busy={busy === 'submit'}
                >
                  {busy === 'submit' ? 'Checking your recording…' : 'Submit recording'}
                </button>
              </div>
            )}
          </section>

          {result && !result.passed && (
            <section aria-labelledby="verify-result-h" className="card space-y-3 border-2 border-amber-600 bg-amber-50">
              <h2 id="verify-result-h" ref={resultRef} tabIndex={-1} className="text-xl text-amber-900 focus:outline-none">
                Not verified yet
              </h2>
              {result.reasons.length > 0 && (
                <ul className="list-disc pl-5 text-sm text-slate-900">
                  {result.reasons.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              )}
              <p className="text-sm text-slate-900">
                {result.attempts_remaining > 0
                  ? `${result.attempts_remaining} attempt${result.attempts_remaining === 1 ? '' : 's'} remaining for this phrase.`
                  : 'No attempts left for this phrase. Get a new phrase to try again.'}
              </p>
              <div className="flex flex-wrap gap-3">
                <button type="button" className="btn-primary" onClick={tryAgain} disabled={!usable || busy !== null}>
                  Try again
                </button>
                {newPhraseButton()}
              </div>
            </section>
          )}
          </LiveFlow>
        </>
      )}
    </div>
  );
}

/** The live phrase flow: shown as is in live mode, collapsed under a disclosure in attestation mode. */
function LiveFlow({ collapsed, children }: { collapsed: boolean; children: ReactNode }) {
  if (!collapsed) return <>{children}</>;
  return (
    <details className="rounded-lg border border-slate-200 bg-white p-4">
      <summary className="cursor-pointer font-semibold text-brand-navy">Verify with a live phrase instead</summary>
      <div className="mt-4 space-y-6">{children}</div>
    </details>
  );
}
