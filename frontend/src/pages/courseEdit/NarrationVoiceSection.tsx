import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  confirmVoiceChange,
  describeNarrator,
  estimateVoiceChange,
  getCourseVoice,
  listVoices,
  type CourseEditRun,
  type CourseVoiceInfo,
  type VoiceChangeEstimate,
  type VoiceSummary,
} from '../../api/courses';
import Icon from '../../components/layout/Icon';
import { editErrorMessage } from './editErrors';

type Load =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; info: CourseVoiceInfo; voices: VoiceSummary[] };

interface Props {
  slug: string;
  /** The caller's role may edit courses (Author or Admin). */
  canEdit: boolean;
}

/**
 * "Narration voice": the current narrator, the caller's active voice profiles,
 * an estimate (characters, ElevenLabs credits, USD when priced), then confirm.
 * Nothing is queued until the estimate is confirmed.
 */
export default function NarrationVoiceSection({ slug, canEdit }: Props) {
  const [load, setLoad] = useState<Load>({ state: 'loading' });
  const [selected, setSelected] = useState('');
  const [selectError, setSelectError] = useState<string | null>(null);
  const [estimate, setEstimate] = useState<VoiceChangeEstimate | null>(null);
  const [phrase, setPhrase] = useState('');
  const [busy, setBusy] = useState<'estimate' | 'confirm' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [started, setStarted] = useState<CourseEditRun | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoad({ state: 'loading' });
    Promise.all([getCourseVoice(slug, ctrl.signal), listVoices(ctrl.signal)])
      .then(([info, voices]) => {
        setLoad({ state: 'ready', info, voices: voices.filter((v) => (v.status ?? 'active') === 'active') });
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setLoad({ state: 'error', message: editErrorMessage(err, 'The narration voice could not be loaded.') });
      });
    return () => ctrl.abort();
  }, [slug]);

  if (load.state === 'loading') {
    return (
      <section aria-labelledby="voice-section-title" className="card">
        <h2 id="voice-section-title" className="section-title">
          <span className="icon-tile">
            <Icon name="mic" />
          </span>
          Narration voice
        </h2>
        <p role="status" className="mt-3 text-sm">
          Loading the narration voice…
        </p>
      </section>
    );
  }
  if (load.state === 'error') {
    return (
      <section aria-labelledby="voice-section-title" className="card">
        <h2 id="voice-section-title" className="section-title">
          <span className="icon-tile">
            <Icon name="mic" />
          </span>
          Narration voice
        </h2>
        <p role="alert" className="mt-3 text-sm text-red-800">
          {load.message}
        </p>
      </section>
    );
  }

  const { info, voices } = load;
  const allowed = canEdit && info.can_edit && !info.edit_blocked_reason;
  const talkOnly = estimate?.talk_only_hands_on;
  const staleLessons = talkOnly?.lesson_ids ?? [];

  async function onEstimate() {
    if (!selected) {
      setSelectError('Choose a voice profile.');
      document.getElementById('voice-profile')?.focus();
      return;
    }
    setSelectError(null);
    setError(null);
    setStarted(null);
    setEstimate(null);
    setBusy('estimate');
    try {
      setEstimate(await estimateVoiceChange(slug, selected));
    } catch (err) {
      setError(editErrorMessage(err, 'Could not estimate the voice change.'));
    } finally {
      setBusy(null);
    }
  }

  async function onConfirm() {
    if (!estimate) return;
    setError(null);
    setBusy('confirm');
    try {
      const run = await confirmVoiceChange(slug, estimate.voice_profile_id, estimate.estimate_id, phrase.trim() || undefined);
      setStarted(run);
      setEstimate(null);
      setPhrase('');
    } catch (err) {
      setError(editErrorMessage(err, 'Could not start the voice change.'));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section aria-labelledby="voice-section-title" className="card space-y-4">
      <h2 id="voice-section-title" className="section-title">
        <span className="icon-tile">
          <Icon name="mic" />
        </span>
        Narration voice
      </h2>
      <p className="text-sm text-slate-700">
        Current narrator: <strong className="text-brand-navy">{describeNarrator(info.narrator)}</strong>
      </p>
      {!info.can_edit && (
        <p className="rounded-xl bg-brand-surface p-3 text-sm text-slate-700">
          Only the course owner or an Admin can change the narration voice.
        </p>
      )}
      {info.can_edit && info.edit_blocked_reason && (
        <p className="rounded-xl bg-brand-surface p-3 text-sm text-slate-700">{info.edit_blocked_reason}</p>
      )}
      <div>
        <label htmlFor="voice-profile" className="field-label">
          New voice
        </label>
        <select
          id="voice-profile"
          value={selected}
          onChange={(e) => {
            setSelected(e.target.value);
            setEstimate(null);
            setSelectError(null);
          }}
          disabled={!allowed || voices.length === 0}
          aria-invalid={selectError ? true : undefined}
          aria-describedby={['voice-profile-hint', selectError ? 'voice-profile-error' : ''].filter(Boolean).join(' ')}
          className="field-input"
        >
          <option value="">Choose a voice</option>
          {voices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.version ? `${v.name} v${v.version}` : v.name}
            </option>
          ))}
        </select>
        <p id="voice-profile-hint" className="field-hint">
          {voices.length === 0 ? (
            <>
              You have no active voice profiles. <Link to="/profiles">Manage voice profiles</Link>
            </>
          ) : (
            'Every lesson is narrated again in this voice, with new captions. Your consent must cover this course.'
          )}
        </p>
        {selectError && (
          <p id="voice-profile-error" className="field-error">
            {selectError}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn-secondary" onClick={onEstimate} disabled={!allowed || busy !== null}>
          {busy === 'estimate' ? 'Estimating…' : 'Get estimate'}
        </button>
      </div>

      {estimate && (
        <div role="region" aria-label="Voice change estimate" className="space-y-3 rounded-xl bg-brand-surface p-4">
          <dl className="grid gap-2 text-sm sm:grid-cols-2">
            <div>
              <dt className="font-semibold text-brand-ink">Narration characters</dt>
              <dd data-testid="estimate-characters">{estimate.characters.toLocaleString('en-US')}</dd>
            </div>
            <div>
              <dt className="font-semibold text-brand-ink">ElevenLabs credits</dt>
              <dd data-testid="estimate-credits">{estimate.elevenlabs_credits.toLocaleString('en-US')}</dd>
            </div>
            <div>
              <dt className="font-semibold text-brand-ink">Cost</dt>
              <dd>{estimate.usd_known && estimate.usd ? `$${estimate.usd}` : 'No price configured'}</dd>
            </div>
            <div>
              <dt className="font-semibold text-brand-ink">Lessons with scripts</dt>
              <dd>
                {estimate.lessons_with_scripts} of {estimate.lessons}
              </dd>
            </div>
          </dl>
          {!estimate.within_credit_cap && (
            <p role="alert" className="text-sm text-red-800">
              This needs more ElevenLabs credits than the configured cap ({estimate.credit_cap}). Ask an Admin to raise it.
            </p>
          )}
          {staleLessons.length > 0 && (
            <div>
              <p className="text-sm text-slate-700">
                {staleLessons.length} hands-on lesson(s) ({staleLessons.join(', ')}) have talk-only scripts. Rewriting them
                lets their demos be recorded
                {talkOnly?.llm_usd ? ` (about $${talkOnly.llm_usd} of LLM use)` : ''}. Without a rewrite they stay
                unpublished.
              </p>
              <label htmlFor="voice-rewrite-phrase" className="field-label mt-2">
                Type {talkOnly?.confirmation_phrase ?? 'the course slug'} to rewrite them (optional)
              </label>
              <input
                id="voice-rewrite-phrase"
                type="text"
                value={phrase}
                onChange={(e) => setPhrase(e.target.value)}
                className="field-input"
              />
            </div>
          )}
          <button
            type="button"
            className="btn-accent"
            onClick={onConfirm}
            disabled={busy !== null || !estimate.within_credit_cap}
          >
            <Icon name="check" className="h-4 w-4" />
            {busy === 'confirm' ? 'Starting…' : 'Confirm voice change'}
          </button>
        </div>
      )}

      {error && (
        <p role="alert" className="text-sm text-red-800">
          {error}
        </p>
      )}
      <p role="status" className="text-sm font-medium text-brand-navy">
        {started && (
          <>
            Voice change started.{' '}
            <Link to={`/runs/${encodeURIComponent(started.run_id)}`}>Follow the run</Link>
          </>
        )}
      </p>
    </section>
  );
}
