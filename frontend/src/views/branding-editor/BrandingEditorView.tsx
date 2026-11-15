import { useEffect, useId, useMemo, useState } from 'react';
import { ApiError } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import { useBranding } from '../../branding/brandingContext';
import { bundledDefault } from '../../branding/bundled';
import { USER_OVERRIDABLE } from '../../branding/fields';
import { parseEffective, parsePublicFields } from '../../branding/snapshot';
import { isRecord } from '../../branding/util';
import Modal from '../../shell/Modal';
import { useToast } from '../../shell/ToastProvider';
import ErrorPanel from '../shared/ErrorPanel';
import * as api from './brandingApi';
import BrandingPreview from './BrandingPreview';
import FieldRow from './EditorFields';
import {
  FIELD_LABELS,
  SECTIONS,
  buildOrgBase,
  buildUserBase,
  currentLocks,
  draftOf,
  evaluate,
  labelFor,
  overrideOf,
  pairMessage,
  parseAdminBody,
  replacedLabels,
  setEdit,
  toggleLock,
  validateAssetFile,
  visibleFields,
  type EditorBase,
  type EditorMode,
  type Edits,
} from './editorModel';

type Load = { kind: 'loading' } | { kind: 'error' } | { kind: 'ready'; base: EditorBase };

type Action = 'save' | 'reset' | 'upload';

type Banner =
  | { kind: 'conflict' }
  | { kind: 'timeout'; action: Action }
  | { kind: 'rejected'; details: string[] }
  | { kind: 'failed'; action: Action };

const ROLE_LABELS: Readonly<Record<'logo' | 'brand_mark' | 'hero_art', string>> = {
  logo: 'Logo',
  brand_mark: 'Brand mark',
  hero_art: 'Hero image',
};

const IMAGE_FIELDS: readonly string[] = ['logo', 'brand_mark', 'hero_art'];

/** The `*_alt` field that describes an image. Hero_Art has none. */
const ALT_FIELD: Readonly<Record<string, string>> = { logo: 'logo_alt', brand_mark: 'brand_mark_alt' };

const ACTION_TEXT: Readonly<Record<Action, string>> = {
  save: 'save',
  reset: 'reset',
  upload: 'upload',
};

const COPY: Readonly<Record<EditorMode, { eyebrow: string; title: string; intro: string; reset: string; resetBody: string }>> = {
  user: {
    eyebrow: 'Settings',
    title: 'Branding',
    intro:
      "Choose your own colours, fonts, logo and wording. Your changes apply only to your account. Anything you leave unset follows your organisation's branding.",
    reset: "Reset to organisation branding",
    resetBody:
      "This removes every branding change you have made, including your uploaded logo, brand mark and hero image. Your organisation's branding applies again.",
  },
  org: {
    eyebrow: 'Organisation',
    title: 'Organisation branding',
    intro:
      'Set the branding for everyone in your organisation. Users can change any field you do not lock.',
    reset: 'Reset to default branding',
    resetBody:
      'This clears every organisation branding field, the locked fields and the uploaded logo, brand mark and hero image. The default branding applies. User overrides are kept.',
  },
};

/** Loads the stored branding that the editor edits, with the public view for a user. */
async function loadBase(mode: EditorMode): Promise<EditorBase> {
  const defaults = bundledDefault();
  if (defaults === null) throw new Error('The bundled Default_Branding is not valid.');
  if (mode === 'org') {
    const admin = parseAdminBody(await api.readAdmin());
    if (admin === null) throw new Error('Unexpected Org_Branding response.');
    return buildOrgBase(admin, defaults.values);
  }
  const [body, publicBody] = await Promise.all([
    api.readEffective(),
    api.readPublic().catch(() => null),
  ]);
  const effective = parseEffective(body);
  if (effective === null) throw new Error('Unexpected effective branding response.');
  return buildUserBase({
    effective,
    override: overrideOf(body),
    publicValues: parsePublicFields(publicBody),
    defaults: defaults.values,
  });
}

/** The `effective` member of a save, reset or upload response. */
function effectiveOf(body: unknown): unknown {
  return isRecord(body) ? body.effective : undefined;
}

/** The message of a failed upload: the server's reason when it gave one, else a general text. */
function uploadFailure(error: unknown): string {
  if (error instanceof ApiError && isRecord(error.detail) && typeof error.detail.message === 'string') {
    return error.detail.message;
  }
  return 'The image could not be uploaded. Try again.';
}

function bannerText(banner: Banner): string {
  switch (banner.kind) {
    case 'conflict':
      return 'The branding was changed somewhere else, so this change was not applied. The latest values are loaded. Check your edits against them and save again, or load the latest values to discard your edits.';
    case 'timeout':
      return `The ${ACTION_TEXT[banner.action]} could not be completed. Your edits are still here. Try again.`;
    case 'rejected':
      return 'Nothing was saved. Fix the fields listed below, then save again.';
    case 'failed':
      return `The ${ACTION_TEXT[banner.action]} could not be completed. Your edits are still here. Try again.`;
  }
}

/**
 * The Branding_Editor. The user editor is at `/settings/branding` and edits the user's override.
 * The Admin editor is at `/organisation/branding` and edits Org_Branding.
 */
export default function BrandingEditorView({ mode }: { mode: EditorMode }) {
  const idPrefix = useId();
  const { user } = useAuth();
  const branding = useBranding();
  const toast = useToast();
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [edits, setEdits] = useState<Edits>({});
  const [busy, setBusy] = useState<Action | null>(null);
  const [banner, setBanner] = useState<Banner | null>(null);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [assetErrors, setAssetErrors] = useState<Record<string, string>>({});
  const [resetOpen, setResetOpen] = useState(false);

  const base = load.kind === 'ready' ? load.base : null;
  const userId = user?.id ?? null;
  const model = useMemo(() => (base ? evaluate(base, edits, userId) : null), [base, edits, userId]);

  useEffect(() => {
    let cancelled = false;
    loadBase(mode).then(
      (next) => {
        if (!cancelled) setLoad({ kind: 'ready', base: next });
      },
      () => {
        // A failed reload keeps the values on screen, so pending edits are not lost.
        if (!cancelled) setLoad((current) => (current.kind === 'ready' ? current : { kind: 'error' }));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [mode, attempt]);

  // The loading and error states keep the page title as the level-1 heading (Req 29.11).
  const stateHeader = (
    <header className="space-y-2">
      <p className="eyebrow">{COPY[mode].eyebrow}</p>
      <h1 className="font-heading text-3xl font-semibold text-fg">{COPY[mode].title}</h1>
    </header>
  );
  if (load.kind === 'loading') {
    return (
      <section className="space-y-6">
        {stateHeader}
        <p role="status" className="py-8 text-center text-muted">
          Loading branding…
        </p>
      </section>
    );
  }
  if (base === null || model === null) {
    return (
      <section className="space-y-6">
        {stateHeader}
        <ErrorPanel
          message="Your branding could not be loaded."
          onRetry={() => {
            setLoad({ kind: 'loading' });
            setAttempt((n) => n + 1);
          }}
        />
      </section>
    );
  }

  const copy = COPY[base.mode];
  const titleId = `${idPrefix}-title`;

  /** Adopts a saved user branding for the shell and returns the base it describes, or `null` when the body is not valid. */
  const adoptMine = (effectiveBody: unknown): EditorBase | null => {
    const effective = parseEffective(effectiveBody);
    if (effective === null) return null;
    branding.applyEffective(effectiveBody);
    return buildUserBase({
      effective,
      override: overrideOf(effectiveBody),
      publicValues: base.publicValues,
      defaults: base.defaults,
    });
  };

  /** Sets the base after a user write. A body that does not parse makes the page reload the stored values. */
  const adoptOrRefresh = (effectiveBody: unknown) => {
    const next = adoptMine(effectiveBody);
    if (next) {
      setLoad({ kind: 'ready', base: next });
    } else {
      void branding.refresh();
      setAttempt((n) => n + 1);
    }
  };

  /** Shows a failed write: a conflict reloads the stored version, a 422 names the fields, the rest say so. */
  const failWrite = (error: unknown, action: Action) => {
    if (api.isVersionConflict(error)) {
      setBanner({ kind: 'conflict' });
      setAttempt((n) => n + 1);
      return;
    }
    if (api.isTimedOut(error)) {
      setBanner({ kind: 'timeout', action });
      return;
    }
    const rejected = api.rejectionOf(error);
    if (rejected) {
      setServerErrors(Object.fromEntries(rejected.fields.map((field) => [field.name, field.message])));
      setBanner({
        kind: 'rejected',
        details: [
          ...rejected.fields.map((field) => `${FIELD_LABELS[field.name] ?? field.name}: ${field.message}`),
          ...rejected.pairs.map((pair) => pairMessage(pair.foreground, pair.background, pair.ratio, pair.required)),
        ],
      });
      return;
    }
    setBanner({ kind: 'failed', action });
  };

  const changeField = (name: string, value: unknown) => {
    setEdits((current) => setEdit(base, current, name, value));
    setServerErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => key !== name)));
  };

  const toggleLockField = (name: string) => {
    setEdits((current) => toggleLock(base, current, name));
  };

  const discardEdits = () => {
    setEdits({});
    setServerErrors({});
    setBanner(null);
  };

  const save = async () => {
    if (!model.canSave || busy !== null) return;
    setBusy('save');
    setBanner(null);
    setServerErrors({});
    try {
      if (base.mode === 'user') {
        const body = await api.saveMine(base.version, edits);
        setEdits({});
        adoptOrRefresh(effectiveOf(body));
      } else {
        await api.saveAdmin(base.version, edits);
        setEdits({});
        setAttempt((n) => n + 1);
        void branding.refresh();
      }
      toast.show('Branding saved.');
    } catch (error) {
      failWrite(error, 'save');
    } finally {
      setBusy(null);
    }
  };

  const confirmReset = async () => {
    setResetOpen(false);
    if (busy !== null) return;
    setBusy('reset');
    setBanner(null);
    setServerErrors({});
    try {
      if (base.mode === 'user') {
        const body = await api.resetMine(base.version);
        setEdits({});
        adoptOrRefresh(effectiveOf(body));
        toast.show("Your branding now follows your organisation's branding.");
      } else {
        await api.resetAdmin(base.version);
        setEdits({});
        setAttempt((n) => n + 1);
        void branding.refresh();
        toast.show('Organisation branding was reset to the default branding.');
      }
    } catch (error) {
      failWrite(error, 'reset');
    } finally {
      setBusy(null);
    }
  };

  const upload = async (role: 'logo' | 'brand_mark' | 'hero_art', file: File) => {
    if (busy !== null) return;
    const problem = validateAssetFile(file);
    setAssetErrors((current) => ({ ...current, [role]: problem ?? '' }));
    if (problem !== null) return;
    setBusy('upload');
    setBanner(null);
    try {
      if (base.mode === 'user') {
        const body = await api.uploadMine(role, file, base.version);
        adoptOrRefresh(effectiveOf(body));
      } else {
        await api.uploadAdmin(role, file, base.version);
        setAttempt((n) => n + 1);
        void branding.refresh();
      }
      setAssetErrors((current) => ({ ...current, [role]: '' }));
      toast.show(`${ROLE_LABELS[role]} saved.`);
    } catch (error) {
      if (api.isVersionConflict(error) || api.isTimedOut(error)) {
        failWrite(error, 'upload');
      } else {
        setAssetErrors((current) => ({ ...current, [role]: uploadFailure(error) }));
      }
    } finally {
      setBusy(null);
    }
  };

  const fieldMessages = (name: string): string[] => {
    const messages = [...(model.messages[name] ?? [])];
    const server = serverErrors[name];
    if (server) messages.push(server);
    return messages;
  };

  const textDraft = (name: string): string => {
    const value = draftOf(edits, model.values, name);
    return typeof value === 'string' ? value : '';
  };

  const renderField = (name: string) => {
    const altName = ALT_FIELD[name];
    const isImage = IMAGE_FIELDS.includes(name);
    return (
      <FieldRow
        key={name}
        name={name}
        value={draftOf(edits, model.values, name)}
        mode={base.mode}
        source={labelFor(base, edits, name)}
        locked={base.mode === 'user' && base.locks.includes(name)}
        messages={fieldMessages(name)}
        idPrefix={idPrefix}
        alt={altName ? textDraft(altName) : ''}
        uploading={isImage && busy === 'upload'}
        uploadMessage={assetErrors[name] || undefined}
        onChange={(value) => changeField(name, value)}
        onUpload={(file) => {
          void upload(name as 'logo' | 'brand_mark' | 'hero_art', file);
        }}
      />
    );
  };

  const sections = SECTIONS.map((section) => ({ ...section, fields: visibleFields(section, base.mode) })).filter(
    (section) => section.fields.length > 0,
  );

  const status =
    busy === 'save'
      ? 'Saving…'
      : !model.dirty
        ? 'No unsaved changes.'
        : model.validation.ok
          ? 'Ready to save.'
          : 'Fix the highlighted fields to save.';

  const replacedNames = base.replaced.length > 0 ? replacedLabels(base.replaced) : '';

  return (
    <section aria-labelledby={titleId} className="space-y-6">
      <header className="space-y-2">
        <p className="eyebrow">{copy.eyebrow}</p>
        <h1 id={titleId} className="font-heading text-3xl font-semibold text-fg">
          {copy.title}
        </h1>
        <p className="text-muted">{copy.intro}</p>
      </header>

      {banner !== null && (
        <div role="alert" className="space-y-3 rounded-2xl border border-danger bg-panel p-4">
          <p className="text-sm font-medium text-fg">{bannerText(banner)}</p>
          {banner.kind === 'rejected' && banner.details.length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-sm text-fg">
              {banner.details.map((detail) => (
                <li key={detail}>{detail}</li>
              ))}
            </ul>
          )}
          {banner.kind === 'conflict' && (
            <button type="button" onClick={discardEdits} className="btn-secondary">
              Load the latest values
            </button>
          )}
        </div>
      )}

      {replacedNames !== '' && (
        <div role="status" className="rounded-2xl border border-line bg-panel p-4 text-sm text-fg">
          {base.mode === 'user'
            ? `Your colour choices for ${replacedNames} do not pass the contrast check with the organisation's branding, so the organisation's colours are used for them. Save colours that pass, or reset your branding, to clear this notice.`
            : `The organisation colours for ${replacedNames} fail the contrast check with the current default branding, so the default branding is used for them. Save passing colours to clear this notice.`}
        </div>
      )}

      <div className="grid min-w-0 gap-8 grid-cols-[minmax(0,1fr)] laptop:grid-cols-[minmax(0,1fr)_minmax(0,24rem)] laptop:items-start">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
          noValidate
          className="min-w-0 space-y-8"
        >
          {sections.map((section) => (
            <section key={section.id} aria-labelledby={`${idPrefix}-${section.id}`} className="card space-y-6">
              <h2 id={`${idPrefix}-${section.id}`} className="section-title">
                {section.title}
              </h2>
              {section.fields.map(renderField)}
            </section>
          ))}

          {base.mode === 'org' && (
            <section aria-labelledby={`${idPrefix}-locks`} className="card space-y-4">
              <h2 id={`${idPrefix}-locks`} className="section-title">
                Locks
              </h2>
              <p className="field-hint">
                A locked field cannot be changed by users. Their saved values are kept and apply again when you unlock
                the field.
              </p>
              <ul className="grid gap-3 tablet:grid-cols-2">
                {[...USER_OVERRIDABLE].map((name) => {
                  const label = FIELD_LABELS[name] ?? name;
                  return (
                    <li key={name}>
                      <label className="flex items-center gap-3 text-fg">
                        <input
                          type="checkbox"
                          checked={currentLocks(base, edits).includes(name)}
                          aria-label={`Lock ${label}`}
                          onChange={() => toggleLockField(name)}
                          className="h-5 w-5 accent-accent"
                        />
                        <span>{label}</span>
                      </label>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          <div className="sticky bottom-0 z-10 flex flex-wrap items-center gap-3 rounded-2xl border border-line bg-panel p-4 shadow-card">
            <p role="status" className="mr-auto text-sm text-muted">
              {status}
            </p>
            <button type="button" onClick={discardEdits} disabled={!model.dirty || busy !== null} className="btn-secondary">
              Discard changes
            </button>
            <button type="button" onClick={() => setResetOpen(true)} disabled={busy !== null} className="btn-danger">
              {copy.reset}
            </button>
            <button type="submit" disabled={!model.canSave || busy !== null} className="btn-accent">
              Save
            </button>
          </div>
        </form>

        <div className="laptop:sticky laptop:top-6">
          <BrandingPreview values={model.values} />
        </div>
      </div>

      <Modal open={resetOpen} title={copy.reset} onClose={() => setResetOpen(false)}>
        <div className="space-y-4">
          <p className="text-fg">{copy.resetBody}</p>
          <div className="flex flex-wrap gap-3">
            <button type="button" onClick={() => void confirmReset()} className="btn-danger">
              Reset
            </button>
            <button type="button" onClick={() => setResetOpen(false)} className="btn-secondary">
              Cancel
            </button>
          </div>
        </div>
      </Modal>
    </section>
  );
}
