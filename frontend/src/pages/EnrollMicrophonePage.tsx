import { Link } from 'react-router-dom';
import VoiceEnrollmentMicrophone from '../components/VoiceEnrollmentMicrophone';
import { useConsent } from '../consent/ConsentContext';

export default function EnrollMicrophonePage() {
  const { consent, hasActiveConsent } = useConsent();

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-3xl">Record your voice</h1>
        <p className="mt-2 max-w-2xl text-slate-700">
          Read each prompt in your natural teaching voice. You can listen back and retry any prompt.
        </p>
      </header>

      {hasActiveConsent && consent ? (
        <VoiceEnrollmentMicrophone consentId={consent.consentId} />
      ) : (
        <section aria-labelledby="consent-required-title" className="card space-y-3">
          <h2 id="consent-required-title" className="text-xl">
            Consent required
          </h2>
          <p className="text-sm">
            Before recording, sign the voice consent form. It sets how your voice may be used, when consent expires,
            and how to revoke it.
          </p>
          <Link to="/consent" className="btn-primary">
            Review and sign consent
          </Link>
        </section>
      )}
    </div>
  );
}
