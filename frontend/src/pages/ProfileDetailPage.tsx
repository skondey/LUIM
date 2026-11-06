import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  formatQuality,
  getVoice,
  type DeleteVoiceResult,
  type VoiceConsentSummary,
  type VoiceProfileDetail,
} from '../api/voice';
import DeleteVoiceButton from '../components/DeleteVoiceButton';
import LinkElevenLabsVoice from '../components/LinkElevenLabsVoice';
import type { ProfilesNotice } from './ProfilesPage';

type LoadState =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; voice: VoiceProfileDetail };

// The backend has no standalone consent-revoke route yet (DELETE /api/voices/{id} revokes as part of deletion).
const PENDING = 'backend endpoint pending';

const formatDate = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString() : '—');

function consentState(c: VoiceConsentSummary): string {
  if (c.status === 'verified') {
    if (c.verification?.passed) return `Verified ${formatDate(c.verification.verified_at)}`;
    if (c.attestation) return `Self-attested ${formatDate(c.attestation.attested_at)}`;
    return 'Verified';
  }
  if (c.status === 'pending_verification') return 'Signed, awaiting activation';
  if (c.status === 'not_yet_valid') return 'Not yet in force';
  if (c.revoked_at) return `Revoked ${formatDate(c.revoked_at)}`;
  if (c.expires_at && new Date(c.expires_at) < new Date()) return `Expired ${formatDate(c.expires_at)}`;
  return 'Active';
}

export default function ProfileDetailPage() {
  const { id = '' } = useParams();
  const [data, setData] = useState<LoadState>({ state: 'loading' });

  useEffect(() => {
    const controller = new AbortController();
    getVoice(id, controller.signal)
      .then((voice) => setData({ state: 'ready', voice }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setData({ state: 'error', message: err instanceof ApiError ? err.message : 'Voice profile could not be loaded.' });
      });
    return () => controller.abort();
  }, [id]);

  return (
    <div className="space-y-4">
      <Link to="/profiles" className="text-sm text-brand-navy hover:underline">
        ← All voice profiles
      </Link>
      {data.state === 'loading' && <p className="card text-sm">Loading voice profile…</p>}
      {data.state === 'error' && (
        <p role="alert" className="card text-sm text-red-800">
          {data.message}
        </p>
      )}
      {data.state === 'ready' && (
        <ProfileDetail voice={data.voice} onUpdated={(voice) => setData({ state: 'ready', voice })} />
      )}
    </div>
  );
}

function ProfileDetail({
  voice,
  onUpdated,
}: {
  voice: VoiceProfileDetail;
  onUpdated: (voice: VoiceProfileDetail) => void;
}) {
  const navigate = useNavigate();
  const onDeleted = (result: DeleteVoiceResult) => {
    const notice: ProfilesNotice = { deletedName: voice.name, warnings: result.warnings };
    navigate('/profiles', { state: { notice } });
  };
  const history = voice.consent_history?.length ? voice.consent_history : voice.consent ? [voice.consent] : [];
  const pending = voice.status === 'pending_verification' || voice.verification_required === true;
  const verification = voice.consent?.verification;
  const attestation = voice.consent?.attestation;
  const attestationMode = voice.verification_mode !== 'live';
  // A voice the author cloned on ElevenLabs can be linked unless the profile already narrates through ElevenLabs.
  const canLink =
    attestationMode && voice.status !== 'revoked' && !(voice.provider === 'elevenlabs' && voice.status === 'active');
  // Keep the card (now showing the success message) mounted after a link.
  const [justLinked, setJustLinked] = useState(false);
  return (
    <>
      <h1 className="text-3xl">{voice.name}</h1>
      {pending && (
        <section aria-labelledby="verify-h" className="card space-y-3 border-2 border-brand-gold">
          <h2 id="verify-h" className="text-xl">
            {attestationMode ? 'Activation needed' : 'Live verification needed'}
          </h2>
          <p className="text-sm">
            {attestationMode
              ? 'This voice is not cloned yet. If it is your own voice, confirm that and it is cloned right away.'
              : 'This voice is not cloned yet. Read a short random phrase aloud to confirm the enrollment is your voice.'}
          </p>
          <Link to={`/profiles/${encodeURIComponent(voice.id)}/verify`} className="btn-accent">
            Activate your voice
          </Link>
        </section>
      )}
      {voice.status === 'active' && verification?.passed && (
        <p className="card text-sm text-emerald-900">
          Verified live on {new Date(verification.verified_at).toLocaleString()} · speaker similarity{' '}
          {verification.similarity.toFixed(2)}
        </p>
      )}
      {voice.status === 'active' && !verification?.passed && attestation && (
        <p className="card text-sm text-emerald-900">
          Activated by your own attestation on {new Date(attestation.attested_at).toLocaleString()}
        </p>
      )}
      {(canLink || justLinked) && (
        <LinkElevenLabsVoice
          profileId={voice.id}
          onLinked={(r) => {
            setJustLinked(true);
            onUpdated({ ...voice, status: r.status, provider: r.provider, verification_required: false });
          }}
        />
      )}
      <section className="card" aria-labelledby="profile-h">
        <h2 id="profile-h" className="sr-only">
          Profile details
        </h2>
        <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
          {[
            ['Status', voice.status ?? 'unknown'],
            ['Version', voice.version ?? '—'],
            ['Quality score', formatQuality(voice.quality_score)],
            ['Created', formatDate(voice.created_at)],
            ['Language', voice.language ?? '—'],
            ['Provider', voice.provider ?? '—'],
          ].map(([k, v]) => (
            <div key={String(k)}>
              <dt className="text-sm font-medium text-slate-600">{k}</dt>
              <dd className="text-lg">{v}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section className="card space-y-3" aria-labelledby="consent-h">
        <h2 id="consent-h" className="text-xl">
          Consent history
        </h2>
        {history.length === 0 ? (
          <p className="text-sm text-slate-600">
            Consent details are not available from the server for this profile yet. Your signed consent record is stored with
            the enrollment.
          </p>
        ) : (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200">
                <th scope="col" className="py-2">Scope</th>
                <th scope="col" className="py-2">Signed</th>
                <th scope="col" className="py-2">Expires</th>
                <th scope="col" className="py-2">State</th>
              </tr>
            </thead>
            <tbody>
              {history.map((c, i) => (
                <tr key={i} className="border-b border-slate-100">
                  <td className="py-2">{Array.isArray(c.scope) ? c.scope.join(', ') : (c.scope ?? '—')}</td>
                  <td className="py-2">{formatDate(c.signed_at)}</td>
                  <td className="py-2">{formatDate(c.expires_at)}</td>
                  <td className="py-2">{consentState(c)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card space-y-3" aria-labelledby="actions-h">
        <h2 id="actions-h" className="text-xl">
          Manage
        </h2>
        <div className="flex flex-wrap items-start gap-3">
          {/* Disabled buttons cannot receive hover/focus, so the tooltip sits on a focusable wrapper. */}
          <span title={PENDING} tabIndex={0} aria-describedby="actions-pending" className="inline-block rounded-md">
            <button type="button" className="btn-secondary" disabled>
              Revoke consent
            </button>
          </span>
          <DeleteVoiceButton id={voice.id} name={voice.name} onDeleted={onDeleted} />
        </div>
        <p id="actions-pending" className="field-hint">
          Revoking consent on its own is not available yet ({PENDING}). Deleting the profile also revokes its consent,
          removes your recordings and deletes the cloned voice at the provider.
        </p>
      </section>
    </>
  );
}
