import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { listVoices, type VoiceSummary } from '../api/courses';
import { useAuth } from '../auth/AuthContext';
import Icon from '../components/layout/Icon';
import PageHero from '../components/layout/PageHero';
import {
  fallbackDisplayName,
  getDefaultVoiceId,
  getDisplayName,
  setDefaultVoiceId,
  setDisplayName,
} from '../profile/preferences';

const ROLE_HINT: Record<string, string> = {
  admin: 'Full access, including user registration and answer keys.',
  lecturer: 'Can create and edit programs and enroll voices.',
  student: 'Can browse and watch published courses.',
};

export default function ProfilePage() {
  const { user } = useAuth();
  const userId = user?.id ?? null;
  const [name, setName] = useState(() => getDisplayName(userId) ?? '');
  const [voiceId, setVoiceId] = useState(() => getDefaultVoiceId(userId) ?? '');
  const [voices, setVoices] = useState<VoiceSummary[]>([]);
  const [voicesError, setVoicesError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    listVoices(ctrl.signal)
      .then((list) => setVoices(list.filter((v) => v.status === 'active')))
      .catch((err) => {
        if (!ctrl.signal.aborted) setVoicesError(err instanceof Error ? err.message : 'Could not load voices.');
      });
    return () => ctrl.abort();
  }, []);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    setDisplayName(userId, name);
    setDefaultVoiceId(userId, voiceId || null);
    setSaved(true);
  }

  // A stored default that is no longer active is shown as such instead of silently vanishing.
  const staleVoice = voiceId && voices.length > 0 && !voices.some((v) => v.id === voiceId);

  return (
    <section aria-labelledby="profile-heading">
      <PageHero
        headingId="profile-heading"
        eyebrow="Profile"
        title={name.trim() || fallbackDisplayName(user?.email) || 'Your profile'}
        lead="How you appear in the studio and the defaults used when you start a new program."
      >
        {user && (
          <div className="mt-4 flex flex-wrap gap-2">
            <span className="badge-gold capitalize">{user.role}</span>
            <span className="badge-on-dark">{user.email}</span>
          </div>
        )}
      </PageHero>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <form onSubmit={onSubmit} className="card space-y-5" aria-labelledby="profile-form-title">
          <h2 id="profile-form-title" className="section-title">
            <span className="icon-tile">
              <Icon name="user" />
            </span>
            Personal details
          </h2>
          <div>
            <label htmlFor="profile-name" className="field-label">
              Display name
            </label>
            <input
              id="profile-name"
              type="text"
              maxLength={80}
              autoComplete="name"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setSaved(false);
              }}
              placeholder={fallbackDisplayName(user?.email)}
              aria-describedby="profile-name-hint"
              className="field-input"
            />
            <p id="profile-name-hint" className="field-hint">
              Stored in this browser only.
            </p>
          </div>
          <div className="grid gap-5 sm:grid-cols-2">
            <div>
              <label htmlFor="profile-email" className="field-label">
                Email
              </label>
              <input
                id="profile-email"
                type="email"
                readOnly
                aria-readonly="true"
                value={user?.email ?? ''}
                aria-describedby="profile-email-hint"
                className="field-input bg-brand-surface text-slate-700"
              />
              <p id="profile-email-hint" className="field-hint">
                Ask an admin to change your sign-in email.
              </p>
            </div>
            <div>
              <p className="field-label">Role</p>
              <p className="mt-2">
                <span className="badge-navy capitalize">{user?.role ?? 'unknown'}</span>
              </p>
              <p className="field-hint">{ROLE_HINT[user?.role ?? ''] ?? ''}</p>
            </div>
          </div>

          <div>
            <label htmlFor="profile-voice" className="field-label">
              Default narration voice
            </label>
            <select
              id="profile-voice"
              value={voiceId}
              onChange={(e) => {
                setVoiceId(e.target.value);
                setSaved(false);
              }}
              aria-describedby="profile-voice-hint"
              className="field-input"
            >
              <option value="">Stock voice</option>
              {staleVoice && <option value={voiceId}>Previously selected voice (no longer active)</option>}
              {voices.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name}
                  {v.language ? ` (${v.language})` : ''}
                </option>
              ))}
            </select>
            <p id="profile-voice-hint" className="field-hint">
              {voicesError
                ? `Voice profiles are unavailable: ${voicesError}`
                : 'Pre-selected in the New program form. Stored in this browser.'}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" className="btn-primary">
              <Icon name="check" className="h-4 w-4" />
              Save profile
            </button>
            <p role="status" className="text-sm text-slate-700">
              {saved ? 'Profile saved.' : ''}
            </p>
          </div>
        </form>

        <aside className="space-y-4">
          <div className="card-interactive">
            <h2 className="font-heading text-lg font-semibold">Voices</h2>
            <p className="mt-1 text-sm text-slate-600">Enroll or manage the voices used for narration.</p>
            <Link to="/profiles" className="btn-secondary mt-4">
              Voice profiles
            </Link>
          </div>
          <div className="card-interactive">
            <h2 className="font-heading text-lg font-semibold">Security</h2>
            <p className="mt-1 text-sm text-slate-600">Change your password or sign out.</p>
            <Link to="/account" className="btn-secondary mt-4">
              Account settings
            </Link>
          </div>
        </aside>
      </div>
    </section>
  );
}
