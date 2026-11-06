import { useId, useState, type FormEvent } from 'react';
import { ApiError } from '../api/client';
import {
  ATTESTATION_TEXT,
  ELEVENLABS_VOICE_ID_PATTERN,
  linkElevenLabsVoice,
  type LinkProviderVoiceResult,
} from '../api/voice';

export interface LinkElevenLabsVoiceProps {
  profileId: string;
  onLinked?: (result: LinkProviderVoiceResult) => void;
}

/** Inline message for a refused link; the server's message names the exact reason. */
export function describeLinkError(err: unknown): string {
  if (!(err instanceof ApiError)) return 'The voice could not be linked. Please try again.';
  const reason = err.message.replace(/\.+$/, '');
  switch (err.status) {
    case 403:
      return `Not allowed: ${reason}. Only the profile owner can link their own voice, with a signed consent that is in force and covers narration.`;
    case 409:
      return `Can't link this voice: ${reason}.`;
    case 422:
      return `ElevenLabs voice not accepted: ${reason}.`;
    case 503:
      return `ElevenLabs is not available on the server: ${reason}.`;
    case 0:
      return 'Network error: the server could not be reached. Please try again.';
    default:
      return reason ? `${reason}.` : 'The voice could not be linked. Please try again.';
  }
}

/**
 * "Link an existing ElevenLabs voice": the speaker pastes the id of a voice they cloned in their own
 * ElevenLabs account and ticks the attestation (unticked by default). The backend checks the voice at
 * ElevenLabs and activates the profile.
 */
export default function LinkElevenLabsVoice({ profileId, onLinked }: LinkElevenLabsVoiceProps) {
  const uid = useId();
  const inputId = `${uid}-voice-id`;
  const [voiceId, setVoiceId] = useState('');
  const [attested, setAttested] = useState(false);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [linked, setLinked] = useState<LinkProviderVoiceResult | null>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy || !attested) return;
    const id = voiceId.trim();
    if (!ELEVENLABS_VOICE_ID_PATTERN.test(id)) {
      setFieldError('Enter the voice id from ElevenLabs (10 to 64 letters or digits).');
      return;
    }
    setFieldError(null);
    setError(null);
    setBusy(true);
    try {
      const result = await linkElevenLabsVoice(profileId, id, true);
      setLinked(result);
      onLinked?.(result);
    } catch (err: unknown) {
      setError(describeLinkError(err));
    } finally {
      setBusy(false);
    }
  }

  const headingId = `${uid}-h`;
  if (linked) {
    return (
      <section aria-labelledby={headingId} className="card space-y-2 border-2 border-emerald-700 bg-emerald-50">
        <h2 id={headingId} className="text-xl text-emerald-900">
          ElevenLabs voice linked
        </h2>
        <p role="status" className="text-sm text-emerald-900">
          Voice {linked.provider_voice_id} is linked. Status: {linked.status}. Courses narrated with this profile now
          use your ElevenLabs voice.
        </p>
      </section>
    );
  }

  return (
    <section aria-labelledby={headingId} className="card space-y-4 border-2 border-brand-gold">
      <h2 id={headingId} className="text-xl">
        Link an existing ElevenLabs voice
      </h2>
      <p className="text-sm text-slate-700">
        Already cloned your voice in your own ElevenLabs account? Paste its voice id (ElevenLabs › Voices › My Voices).
        We check with ElevenLabs that it is a voice you cloned, then activate this profile with it.
      </p>
      <form className="space-y-4" onSubmit={(e) => void onSubmit(e)} noValidate>
        <div>
          <label htmlFor={inputId} className="field-label">
            ElevenLabs voice id
          </label>
          <input
            id={inputId}
            name="provider_voice_id"
            className="field-input max-w-md"
            autoComplete="off"
            spellCheck={false}
            value={voiceId}
            disabled={busy}
            aria-invalid={fieldError !== null}
            aria-describedby={fieldError ? `${inputId}-error` : `${inputId}-hint`}
            onChange={(e) => setVoiceId(e.target.value)}
          />
          {fieldError ? (
            <p id={`${inputId}-error`} role="alert" className="mt-1 text-sm text-red-800">
              {fieldError}
            </p>
          ) : (
            <p id={`${inputId}-hint`} className="field-hint">
              Only voices you cloned yourself are accepted, not premade or Voice Library voices.
            </p>
          )}
        </div>
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1"
            checked={attested}
            disabled={busy}
            onChange={(e) => setAttested(e.target.checked)}
          />
          <span>{ATTESTATION_TEXT}</span>
        </label>
        {error && (
          <p role="alert" className="rounded-md border-2 border-red-700 bg-red-50 px-3 py-2 text-sm text-red-900">
            {error}
          </p>
        )}
        <button type="submit" className="btn-primary" disabled={!attested || busy} aria-busy={busy}>
          {busy ? 'Linking…' : 'Link voice'}
        </button>
      </form>
    </section>
  );
}
