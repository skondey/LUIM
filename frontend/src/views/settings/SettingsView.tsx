import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useBranding } from '../../branding/brandingContext';
import { getLearningStats, type GoalsResponse, type LearningStatsResponse } from '../../learning/api';
import { textValue } from '../../shell/identity';
import { useShell } from '../../shell/shellContext';
import EditGoalModal from '../home/EditGoalModal';
import ErrorPanel from '../shared/ErrorPanel';
import { useAsync } from '../shared/useAsync';
import DisplayNameForm from './DisplayNameForm';
import { BUNDLED_CREDITS, creditLinks } from './iconCredits';

const ACCOUNT_LINKS: readonly { to: string; label: string; detail: string }[] = [
  { to: '/profile', label: 'Profile', detail: 'Your profile and voice details.' },
  { to: '/account', label: 'Account & security', detail: 'Password, sessions and two-step sign-in.' },
  { to: '/billing', label: 'Billing', detail: 'Plans, purchases and invoices.' },
  { to: '/settings/privacy', label: 'Privacy', detail: 'Export or delete your data.' },
];

/**
 * Settings at `/settings` (Req 20.1, 20.2, 20.7, 28.6, 28.8). Each section is a labelled region. The
 * Display_Name form saves through the shell, so the greeting and avatar change without a reload.
 */
export default function SettingsView() {
  const baseId = useId();
  const shell = useShell();
  const { signOut } = useAuth();
  const { values } = useBranding();
  const stats = useAsync('settings-stats', () => getLearningStats());
  const [editingGoal, setEditingGoal] = useState(false);
  const subtitle = textValue(values, 'workspace_subtitle');

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-8">
      <header className="space-y-2">
        <p className="eyebrow">Your space</p>
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          Settings
        </h1>
        {subtitle !== '' && <p className="text-muted">{subtitle}</p>}
      </header>

      <section aria-labelledby={`${baseId}-profile`} className="card space-y-4 p-4 tablet:p-6">
        <h2 id={`${baseId}-profile`} className="font-heading text-xl font-semibold text-fg">
          Profile
        </h2>
        <DisplayNameForm current={shell.displayName} onSaved={(name) => shell.renameDisplayName?.(name)} />
      </section>

      <section aria-labelledby={`${baseId}-preferences`} className="card space-y-4">
        <h2 id={`${baseId}-preferences`} className="font-heading text-xl font-semibold text-fg">
          Preferences
        </h2>
        {stats.status === 'loading' && (
          <p role="status" className="text-muted">
            Loading your learning goal…
          </p>
        )}
        {stats.status === 'error' && (
          <ErrorPanel message="Your learning goal could not be loaded." onRetry={stats.retry} />
        )}
        {stats.status === 'ready' && (
          <div className="space-y-3">
            <GoalSummary stats={stats.value} />
            <button type="button" onClick={() => setEditingGoal(true)} className="btn-secondary">
              Edit learning goal
            </button>
            <EditGoalModal
              open={editingGoal}
              weeklyGoal={stats.value.week.goal}
              milestone={stats.value.week.milestone_text}
              onClose={() => setEditingGoal(false)}
              onSaved={(saved: GoalsResponse) => {
                stats.update((value) => ({
                  ...value,
                  week: {
                    ...value.week,
                    goal: saved.weekly_goal,
                    milestone_text: saved.milestone_text,
                    milestone_source: 'user',
                  },
                }));
                setEditingGoal(false);
              }}
            />
          </div>
        )}
      </section>

      <section aria-labelledby={`${baseId}-branding`} className="card space-y-3">
        <h2 id={`${baseId}-branding`} className="font-heading text-xl font-semibold text-fg">
          Branding
        </h2>
        <p className="text-muted">Choose your own colours, logo and wording. Your changes apply only to your account.</p>
        <Link to="/settings/branding" className="btn-secondary inline-flex">
          Edit your branding
        </Link>
      </section>

      <section aria-labelledby={`${baseId}-account`} className="card space-y-4">
        <h2 id={`${baseId}-account`} className="font-heading text-xl font-semibold text-fg">
          Account
        </h2>
        <ul className="space-y-3">
          {ACCOUNT_LINKS.map((link) => (
            <li key={link.to}>
              <Link to={link.to} className="font-semibold text-fg underline-offset-4 hover:underline">
                {link.label}
              </Link>
              <p className="text-sm text-muted">{link.detail}</p>
            </li>
          ))}
        </ul>
        <button type="button" onClick={() => void signOut()} className="btn-danger">
          Sign out
        </button>
      </section>

      <IconCredits owner={textValue(values, 'icon_owner').trim()} />
    </section>
  );
}

function GoalSummary({ stats }: { stats: LearningStatsResponse }) {
  return (
    <dl className="grid gap-3 text-sm tablet:grid-cols-2">
      <div>
        <dt className="text-muted">Weekly goal</dt>
        <dd className="font-semibold text-fg">
          {stats.week.goal} {stats.week.goal === 1 ? 'learning day' : 'learning days'}
        </dd>
      </div>
      <div>
        <dt className="text-muted">Milestone</dt>
        <dd className="break-words font-semibold text-fg">{stats.week.milestone_text}</dd>
      </div>
    </dl>
  );
}

/**
 * The icon credits. The owner is the Org-resolved Icon_Owner, as plain text. A link appears only for a
 * credits entry with an http(s) licence URL (Req 28.6, 28.8).
 */
function IconCredits({ owner }: { owner: string }) {
  const baseId = useId();
  const links = creditLinks(BUNDLED_CREDITS);
  return (
    <section aria-labelledby={`${baseId}-credits`} className="card space-y-3">
      <h2 id={`${baseId}-credits`} className="font-heading text-xl font-semibold text-fg">
        Icon credits
      </h2>
      {owner === '' ? (
        <p className="text-muted">No icon owner is configured.</p>
      ) : (
        <p className="text-fg">
          Menu icons are owned by <span className="font-semibold">{owner}</span>.
        </p>
      )}
      {links.length > 0 && (
        <ul className="space-y-1 text-sm">
          {links.map((link) => (
            <li key={link.icon}>
              <a href={link.url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4">
                Licence for the {link.icon} icon
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
