import { useState, type FormEvent, type ReactNode } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import {
  AMOUNT_MESSAGE,
  ROLE_LABELS,
  SCOPE_LABELS,
  adjustCredits,
  adminErrorMessage,
  adminFieldErrors,
  changeRole,
  createUser,
  deactivateUser,
  getUser,
  grantEntitlement,
  parseCreditAmount,
  reasonProblem,
  revealEmail,
  revokeEntitlement,
  searchUsers,
  type AdminEntitlement,
  type AdminCreateRole,
  type AdminRole,
  type AdminUser,
  type ScopeKind,
} from './adminApi';

/**
 * Admin_Console users page (Req 13.1, 13.3, 13.5, 13.7; luim/api/routers/admin.py).
 *
 * Search is an exact address match and shows the address masked; the full address
 * appears only after "Reveal email", which the server audits first. Every change
 * carries a reason. On a refusal the form keeps what was typed and shows each
 * `fields` error next to its field; self-deactivation and last-Admin refusals
 * appear as messages. All server strings render through SafeText.
 */

type Errors = Record<string, string>;
const FIX_FIELDS = 'Fix the highlighted fields and try again.';

function roleLabel(role: string | null): string {
  return role && role in ROLE_LABELS ? ROLE_LABELS[role as AdminRole] : (role ?? 'Unknown');
}

function statusLabel(u: AdminUser): string {
  const parts = [u.is_active ? 'Active' : 'Deactivated', u.email_verified ? 'email verified' : 'email not verified'];
  if (u.deletion_state) parts.push(`deletion: ${u.deletion_state}`);
  return parts.join(', ');
}

// ------------------------------------------------------------ form plumbing

/**
 * Values, field errors and messages for one form. Values are cleared only on
 * success (the keys in `clear`), so a refused submit keeps everything typed.
 */
function useAdminForm<V extends Record<string, string>>(initial: V) {
  const [values, setValues] = useState<V>(initial);
  const [errors, setErrors] = useState<Errors>({});
  const [message, setMessage] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const set = (key: keyof V, value: string) => setValues((prev) => ({ ...prev, [key]: value }));

  async function run(check: (v: V) => Errors, action: (v: V) => Promise<string>, clear: Partial<V> = {}) {
    setDone(null);
    const local = check(values);
    if (Object.keys(local).length) {
      setErrors(local);
      setMessage(FIX_FIELDS);
      return;
    }
    setBusy(true);
    setErrors({});
    setMessage(null);
    try {
      const ok = await action(values);
      setValues((prev) => ({ ...prev, ...clear }));
      setDone(ok);
    } catch (err) {
      const fields = adminFieldErrors(err);
      setErrors(fields);
      setMessage(fields.user_id ? 'This user no longer exists.' : adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return { values, set, errors, message, done, busy, run };
}

function reasonCheck(reason: string): Errors {
  const problem = reasonProblem(reason);
  return problem ? { reason: problem } : {};
}

function inputProps(id: string, error: string | undefined, hint?: boolean) {
  const describedBy = [hint ? `${id}-hint` : '', error ? `${id}-error` : ''].filter(Boolean).join(' ');
  return {
    id,
    'aria-invalid': error ? true : undefined,
    'aria-describedby': describedBy || undefined,
    className: 'field-input sm:max-w-md',
  } as const;
}

function FieldShell({ id, label, error, hint, children }: { id: string; label: string; error?: string; hint?: string; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="field-label">
        {label}
      </label>
      {children}
      {hint && (
        <p id={`${id}-hint`} className="field-hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="field-error">
          {error}
        </p>
      )}
    </div>
  );
}

function ReasonField({ id, value, error, onChange }: { id: string; value: string; error?: string; onChange: (v: string) => void }) {
  return (
    <FieldShell id={id} label="Reason" error={error} hint="10 to 500 characters. It is kept in the audit log; do not include email addresses.">
      <textarea rows={2} maxLength={1000} value={value} onChange={(e) => onChange(e.target.value)} {...inputProps(id, error, true)} />
    </FieldShell>
  );
}

function Feedback({ message, done }: { message: string | null; done: string | null }) {
  return (
    <>
      <Alert message={message} />
      <p role="status" className="text-sm text-slate-800">
        {done ?? ''}
      </p>
    </>
  );
}

function Alert({ message }: { message: string | null }) {
  return message ? (
    <div role="alert">
      <SafeText as="p" className="text-sm text-red-700" text={message} />
    </div>
  ) : null;
}

function CreateUserForm({ onCreated }: { onCreated: (user: AdminUser) => void }) {
  const f = useAdminForm({ email: '', password: '', role: 'regular', reason: '' });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void f.run(
      (v) => {
        const errors = reasonCheck(v.reason);
        if (!/^\S+@\S+\.\S+$/.test(v.email.trim())) errors.email = 'Enter a valid email address.';
        if (!v.password) errors.password = 'Enter a password.';
        return errors;
      },
      async (v) => {
        const user = await createUser(v.email.trim(), v.password, v.role as AdminCreateRole, v.reason.trim());
        onCreated(user);
        return 'User created. They must verify their email before using the account.';
      },
      { email: '', password: '', reason: '' },
    );
  }

  return (
    <form onSubmit={onSubmit} className="card space-y-4" aria-label="Create user" noValidate>
      <div>
        <h2 className="section-title">Create a user</h2>
        <p className="field-hint">Regular users receive the Learner permission. New Admins must enrol MFA at first sign-in.</p>
      </div>
      <FieldShell id="admin-create-email" label="Email address" error={f.errors.email}>
        <input
          type="email"
          autoComplete="email"
          spellCheck={false}
          value={f.values.email}
          onChange={(e) => f.set('email', e.target.value)}
          {...inputProps('admin-create-email', f.errors.email)}
        />
      </FieldShell>
      <FieldShell id="admin-create-password" label="Temporary password" error={f.errors.password} hint="Share it securely and ask the user to change it after signing in.">
        <input
          type="password"
          autoComplete="new-password"
          value={f.values.password}
          onChange={(e) => f.set('password', e.target.value)}
          {...inputProps('admin-create-password', f.errors.password, true)}
        />
      </FieldShell>
      <FieldShell id="admin-create-role" label="Permission" error={f.errors.role}>
        <select value={f.values.role} onChange={(e) => f.set('role', e.target.value)} {...inputProps('admin-create-role', f.errors.role)}>
          <option value="regular">Regular user</option>
          <option value="admin">Admin</option>
        </select>
      </FieldShell>
      <ReasonField id="admin-create-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
      <button type="submit" className="btn-primary" disabled={f.busy}>
        {f.busy ? 'Creating…' : 'Create user'}
      </button>
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}

// ------------------------------------------------------------ page

export default function UsersPage() {
  const [email, setEmail] = useState('');
  const [results, setResults] = useState<AdminUser[] | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSearch(e: FormEvent) {
    e.preventDefault();
    const query = email.trim();
    if (!query) {
      setError('Enter the exact email address.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const users = await searchUsers(query);
      setResults(users);
      setSelectedId(users.length === 1 ? users[0].id : null);
    } catch (err) {
      setResults(null);
      setSelectedId(null);
      setError(adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const replace = (updated: AdminUser) => setResults((prev) => prev?.map((u) => (u.id === updated.id ? updated : u)) ?? null);
  const selected = results?.find((u) => u.id === selectedId) ?? null;

  return (
    <section aria-labelledby="admin-users-heading">
      <PageHero
        headingId="admin-users-heading"
        eyebrow="Admin_Console"
        title="Users"
        lead="Find a user by their exact email address. Addresses stay masked unless you reveal one, which is audited."
      />
      <div className="space-y-6">
        <CreateUserForm
          onCreated={(user) => {
            setResults([user]);
            setSelectedId(user.id);
          }}
        />
        <form onSubmit={onSearch} className="card space-y-4" aria-label="Find a user" noValidate>
          <FieldShell id="admin-search-email" label="Email address" error={undefined}>
            <input
              type="email"
              autoComplete="off"
              spellCheck={false}
              maxLength={1000}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              {...inputProps('admin-search-email', undefined)}
            />
          </FieldShell>
          <button type="submit" className="btn-primary" disabled={busy}>
            {busy ? 'Searching…' : 'Search'}
          </button>
          <Alert message={error} />
        </form>

        {results && (
          <div className="card space-y-3">
            <h2 className="section-title">Results</h2>
            {results.length === 0 ? (
              <p className="text-sm text-slate-700">No user has this email address.</p>
            ) : (
              <ul aria-label="Search results" className="space-y-2">
                {results.map((u) => (
                  <li key={u.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
                    <SafeText className="font-mono text-fg" text={u.masked_email ?? '(no address)'} />
                    <SafeText text={roleLabel(u.role)} />
                    <SafeText className="text-slate-700" text={statusLabel(u)} />
                    {u.id !== selectedId && (
                      <button type="button" className="btn-secondary" onClick={() => setSelectedId(u.id)}>
                        Manage
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {selected && <UserPanel key={selected.id} user={selected} onChanged={replace} />}
      </div>
    </section>
  );
}

// ------------------------------------------------------------ per-user panel

function UserPanel({ user, onChanged }: { user: AdminUser; onChanged: (u: AdminUser) => void }) {
  const [granted, setGranted] = useState<AdminEntitlement[]>([]);
  const [revokeId, setRevokeId] = useState('');

  async function refresh() {
    try {
      onChanged(await getUser(user.id));
    } catch {
      // The change succeeded; a stale row is acceptable until the next search.
    }
  }

  return (
    <section aria-labelledby="admin-user-heading" className="card space-y-8">
      <div className="space-y-1">
        <h2 id="admin-user-heading" className="section-title">
          <SafeText text={user.masked_email ?? '(no address)'} />
        </h2>
        <p className="text-sm text-slate-700">
          <SafeText text={`${roleLabel(user.role)} · ${statusLabel(user)}`} />
        </p>
      </div>
      <RevealEmail userId={user.id} />
      <RoleForm user={user} onDone={refresh} />
      <DeactivateForm user={user} onDone={refresh} />
      <GrantForm userId={user.id} onGranted={(e) => setGranted((prev) => [e, ...prev])} />
      <RevokeForm
        userId={user.id}
        granted={granted}
        id={revokeId}
        setId={setRevokeId}
        onRevoked={(e) => setGranted((prev) => prev.map((g) => (g.id === e.id ? e : g)))}
      />
      <CreditForm userId={user.id} />
    </section>
  );
}

function RevealEmail({ userId }: { userId: string }) {
  const [email, setEmail] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onReveal() {
    setBusy(true);
    setError(null);
    try {
      setEmail(await revealEmail(userId));
    } catch (err) {
      setError(adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      <h3 className="font-semibold text-fg">Email address</h3>
      {email ? (
        <p className="text-sm">
          <SafeText className="font-mono text-fg" text={email} />
        </p>
      ) : (
        <button type="button" className="btn-secondary" onClick={onReveal} disabled={busy}>
          Reveal email
        </button>
      )}
      <p className="field-hint">Revealing the full address is recorded in the audit log.</p>
      <Alert message={error} />
    </div>
  );
}

function RoleForm({ user, onDone }: { user: AdminUser; onDone: () => void }) {
  const current = (user.role && user.role in ROLE_LABELS ? user.role : 'student') as AdminRole;
  const f = useAdminForm({ role: current as string, reason: '' });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void f.run(
      (v) => reasonCheck(v.reason),
      async (v) => {
        const res = await changeRole(user.id, v.role as AdminRole, v.reason.trim());
        onDone();
        return res.status === 'unchanged' ? 'The role was already set.' : `Role changed to ${roleLabel(v.role)}.`;
      },
      { reason: '' },
    );
  }

  return (
    <form onSubmit={onSubmit} className="space-y-3" aria-label="Change role" noValidate>
      <h3 className="font-semibold text-fg">Role</h3>
      <FieldShell id="admin-role" label="New role" error={f.errors.role}>
        <select value={f.values.role} onChange={(e) => f.set('role', e.target.value)} {...inputProps('admin-role', f.errors.role)}>
          {(Object.keys(ROLE_LABELS) as AdminRole[]).map((r) => (
            <option key={r} value={r}>
              {ROLE_LABELS[r]}
            </option>
          ))}
        </select>
      </FieldShell>
      <ReasonField id="admin-role-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
      <button type="submit" className="btn-primary" disabled={f.busy}>
        Change role
      </button>
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}

function DeactivateForm({ user, onDone }: { user: AdminUser; onDone: () => void }) {
  const f = useAdminForm({ reason: '' });
  const [confirming, setConfirming] = useState(false);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!confirming) {
      // A missing reason is reported (by `run`'s check) before asking for confirmation.
      if (reasonProblem(f.values.reason)) void f.run((v) => reasonCheck(v.reason), async () => '');
      else setConfirming(true);
      return;
    }
    setConfirming(false);
    void f.run(
      (v) => reasonCheck(v.reason),
      async (v) => {
        await deactivateUser(user.id, v.reason.trim());
        onDone();
        return 'The account is deactivated and its Sessions are signed out.';
      },
      { reason: '' },
    );
  }

  return (
    <form onSubmit={onSubmit} className="space-y-3" aria-label="Deactivate account" noValidate>
      <h3 className="font-semibold text-fg">Deactivate</h3>
      {user.is_active ? (
        <>
          <ReasonField id="admin-deactivate-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
          <div className="flex flex-wrap gap-3">
            <button type="submit" className="btn-danger" disabled={f.busy}>
              {confirming ? 'Confirm deactivation' : 'Deactivate account'}
            </button>
            {confirming && (
              <button type="button" className="btn-secondary" onClick={() => setConfirming(false)}>
                Cancel
              </button>
            )}
          </div>
          {confirming && <p className="text-sm text-slate-800">The user will be signed out everywhere. Confirm to continue.</p>}
        </>
      ) : (
        <p className="text-sm text-slate-700">This account is deactivated.</p>
      )}
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}

function GrantForm({ userId, onGranted }: { userId: string; onGranted: (e: AdminEntitlement) => void }) {
  const f = useAdminForm({ kind: 'course', slug: '', validUntil: '', reason: '' });
  const isCourse = f.values.kind === 'course';

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void f.run(
      (v) => {
        const errs = reasonCheck(v.reason);
        if (v.kind === 'course' && !v.slug.trim()) errs.scope = 'Enter the course slug.';
        if (v.validUntil && Number.isNaN(new Date(v.validUntil).getTime())) errs.valid_until = 'Enter a valid date and time.';
        return errs;
      },
      async (v) => {
        const record = await grantEntitlement({
          userId,
          kind: v.kind as ScopeKind,
          courseRef: v.slug.trim(),
          validUntil: v.validUntil ? new Date(v.validUntil).toISOString() : undefined,
          reason: v.reason.trim(),
        });
        onGranted(record);
        return 'Entitlement granted.';
      },
      { slug: '', validUntil: '', reason: '' },
    );
  }

  const scopeError = f.errors.scope;
  return (
    <form onSubmit={onSubmit} className="space-y-3" aria-label="Grant Entitlement" noValidate>
      <h3 className="font-semibold text-fg">Grant Entitlement</h3>
      <FieldShell id="admin-grant-kind" label="Scope" error={isCourse ? undefined : scopeError}>
        <select value={f.values.kind} onChange={(e) => f.set('kind', e.target.value)} {...inputProps('admin-grant-kind', isCourse ? undefined : scopeError)}>
          {(Object.keys(SCOPE_LABELS) as ScopeKind[]).map((k) => (
            <option key={k} value={k}>
              {SCOPE_LABELS[k]}
            </option>
          ))}
        </select>
      </FieldShell>
      {isCourse && (
        <FieldShell id="admin-grant-slug" label="Course slug" error={scopeError}>
          <input type="text" spellCheck={false} maxLength={1000} value={f.values.slug} onChange={(e) => f.set('slug', e.target.value)} {...inputProps('admin-grant-slug', scopeError)} />
        </FieldShell>
      )}
      <FieldShell id="admin-grant-until" label="Valid until (optional, your local time)" error={f.errors.valid_until ?? f.errors.valid_from}>
        <input type="datetime-local" value={f.values.validUntil} onChange={(e) => f.set('validUntil', e.target.value)} {...inputProps('admin-grant-until', f.errors.valid_until ?? f.errors.valid_from)} />
      </FieldShell>
      <ReasonField id="admin-grant-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
      <button type="submit" className="btn-primary" disabled={f.busy}>
        Grant
      </button>
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}

function scopeText(e: AdminEntitlement): string {
  return e.scope.kind === 'course' ? `Course ${e.scope.ref ?? ''}` : (SCOPE_LABELS[e.scope.kind] ?? e.scope.kind);
}

function RevokeForm({
  userId,
  granted,
  id,
  setId,
  onRevoked,
}: {
  userId: string;
  granted: AdminEntitlement[];
  id: string;
  setId: (id: string) => void;
  onRevoked: (e: AdminEntitlement) => void;
}) {
  const f = useAdminForm({ reason: '' });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const target = id.trim();
    void f.run(
      (v) => ({ ...reasonCheck(v.reason), ...(target ? {} : { entitlement_id: 'Enter the Entitlement id.' }) }),
      async (v) => {
        onRevoked(await revokeEntitlement(target, userId, v.reason.trim()));
        setId('');
        return 'Entitlement revoked.';
      },
      { reason: '' },
    );
  }

  return (
    <form onSubmit={onSubmit} className="space-y-3" aria-label="Revoke Entitlement" noValidate>
      <h3 className="font-semibold text-fg">Revoke Entitlement</h3>
      {granted.length > 0 && (
        <ul aria-label="Entitlements granted here" className="space-y-1 text-sm">
          {granted.map((g) => (
            <li key={g.id} className="flex flex-wrap items-center gap-x-3">
              <SafeText text={`${scopeText(g)} · ${g.status}${g.valid_until ? ` · until ${g.valid_until}` : ''}`} />
              {g.status === 'active' && (
                <button type="button" className="btn-secondary" onClick={() => setId(g.id)}>
                  Select
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      <FieldShell id="admin-revoke-id" label="Entitlement id" error={f.errors.entitlement_id}>
        <input type="text" spellCheck={false} maxLength={64} value={id} onChange={(e) => setId(e.target.value)} {...inputProps('admin-revoke-id', f.errors.entitlement_id)} />
      </FieldShell>
      <ReasonField id="admin-revoke-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
      <button type="submit" className="btn-danger" disabled={f.busy}>
        Revoke
      </button>
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}

function CreditForm({ userId }: { userId: string }) {
  const f = useAdminForm({ amount: '', reason: '' });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void f.run(
      (v) => ({ ...reasonCheck(v.reason), ...(parseCreditAmount(v.amount) === null ? { amount: AMOUNT_MESSAGE } : {}) }),
      async (v) => {
        const res = await adjustCredits(userId, parseCreditAmount(v.amount) as number, v.reason.trim());
        return `Credits adjusted by ${res.amount}. Balance: ${res.balance_before} → ${res.balance}.`;
      },
      { amount: '', reason: '' },
    );
  }

  return (
    <form onSubmit={onSubmit} className="space-y-3" aria-label="Adjust Credits" noValidate>
      <h3 className="font-semibold text-fg">Adjust Credits</h3>
      <FieldShell id="admin-credit-amount" label="Amount" error={f.errors.amount} hint="A whole number from -100,000 to +100,000, other than 0. Negative removes Credits.">
        <input type="text" inputMode="numeric" value={f.values.amount} onChange={(e) => f.set('amount', e.target.value)} {...inputProps('admin-credit-amount', f.errors.amount, true)} />
      </FieldShell>
      <ReasonField id="admin-credit-reason" value={f.values.reason} error={f.errors.reason} onChange={(v) => f.set('reason', v)} />
      <button type="submit" className="btn-primary" disabled={f.busy}>
        Adjust Credits
      </button>
      <Feedback message={f.message} done={f.done} />
    </form>
  );
}
