import { useEffect, useState, type FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  COURSE_META_LIMITS,
  diffCourseMeta,
  getCourseMeta,
  updateCourse,
  type CourseMeta,
} from '../api/courses';
import { useAuth } from '../auth/AuthContext';
import Icon from '../components/layout/Icon';
import PageHero from '../components/layout/PageHero';
import { EDIT_PICKER_PATH } from '../components/layout/navigation';
import AddContentSection from './courseEdit/AddContentSection';
import NarrationVoiceSection from './courseEdit/NarrationVoiceSection';
import { LANGUAGES, LEVELS } from './newCourseForm';

interface EditValues {
  title: string;
  subtitle: string;
  description: string;
  level: string;
  language: string;
}

type EditErrors = Partial<Record<keyof EditValues, string>>;

const LANGUAGE_CODE = /^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$/;

export function validateEdit(v: EditValues): EditErrors {
  const errors: EditErrors = {};
  const title = v.title.trim();
  if (!title) errors.title = 'Enter a title.';
  else if (title.length > COURSE_META_LIMITS.title) errors.title = `Keep the title under ${COURSE_META_LIMITS.title} characters.`;
  if (v.subtitle.trim().length > COURSE_META_LIMITS.subtitle) {
    errors.subtitle = `Keep the subtitle under ${COURSE_META_LIMITS.subtitle} characters.`;
  }
  if (v.description.trim().length > COURSE_META_LIMITS.description) {
    errors.description = `Keep the description under ${COURSE_META_LIMITS.description} characters.`;
  }
  if (!LANGUAGE_CODE.test(v.language.trim())) errors.language = 'Use a language code such as "en" or "pt-BR".';
  return errors;
}

const toValues = (m: CourseMeta): EditValues => ({
  title: m.title ?? '',
  subtitle: m.subtitle ?? '',
  description: m.description ?? '',
  level: m.level ?? '',
  language: m.language ?? 'en',
});

type Load = { state: 'loading' } | { state: 'error'; message: string } | { state: 'ready'; meta: CourseMeta };

export default function EditCoursePage() {
  const { slug = '' } = useParams();
  const { user } = useAuth();
  const canEdit = user?.role === 'admin' || user?.role === 'lecturer';
  const [load, setLoad] = useState<Load>({ state: 'loading' });
  const [values, setValues] = useState<EditValues>({ title: '', subtitle: '', description: '', level: '', language: 'en' });
  const [errors, setErrors] = useState<EditErrors>({});
  const [status, setStatus] = useState<string>('');
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoad({ state: 'loading' });
    getCourseMeta(slug, ctrl.signal)
      .then((meta) => {
        setLoad({ state: 'ready', meta });
        setValues(toValues(meta));
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        const message =
          err instanceof ApiError && err.status === 404
            ? 'This course does not exist.'
            : err instanceof Error
              ? err.message
              : 'The course could not be loaded.';
        setLoad({ state: 'error', message });
      });
    return () => ctrl.abort();
  }, [slug]);

  function set<K extends keyof EditValues>(key: K, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
    setStatus('');
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (load.state !== 'ready') return;
    const found = validateEdit(values);
    setErrors(found);
    const first = (Object.keys(found) as (keyof EditValues)[])[0];
    if (first) {
      document.getElementById(`edit-${first}`)?.focus();
      return;
    }
    const changes = diffCourseMeta(load.meta, values);
    if (Object.keys(changes).length === 0) {
      setStatus('Nothing to save: no changes.');
      return;
    }
    setSaving(true);
    setSubmitError(null);
    try {
      const meta = await updateCourse(slug, changes);
      setLoad({ state: 'ready', meta });
      setValues(toValues(meta));
      setStatus('Changes saved.');
    } catch (err) {
      setSubmitError(
        err instanceof ApiError && err.status === 403
          ? 'Only admins and lecturers can edit programs.'
          : err instanceof ApiError && err.status === 422
            ? 'The server rejected the changes. Check the fields and try again.'
            : err instanceof Error
              ? err.message
              : 'Could not save the changes.',
      );
    } finally {
      setSaving(false);
    }
  }

  const describedBy = (key: keyof EditValues, hint?: boolean) =>
    [hint ? `edit-${key}-hint` : '', errors[key] ? `edit-${key}-error` : ''].filter(Boolean).join(' ') || undefined;

  const languages: { value: string; label: string }[] = [...LANGUAGES];
  if (values.language && !languages.some((l) => l.value === values.language)) {
    languages.push({ value: values.language, label: values.language });
  }

  const fieldError = (key: keyof EditValues) =>
    errors[key] ? (
      <p id={`edit-${key}-error`} className="field-error">
        {errors[key]}
      </p>
    ) : null;

  return (
    <section aria-labelledby="edit-heading">
      <PageHero
        headingId="edit-heading"
        eyebrow="Edit program"
        title={load.state === 'ready' ? load.meta.title : 'Edit program'}
        lead="Update how the course is presented, change its narration voice or add lessons. Only what you change is generated again."
        actions={
          <>
            <Link to={EDIT_PICKER_PATH} className="btn-ghost">
              All programs
            </Link>
            <Link to={`/courses/${encodeURIComponent(slug)}`} className="btn-ghost">
              View course
            </Link>
          </>
        }
      />

      {load.state === 'loading' && (
        <p role="status" className="card text-sm">
          Loading course…
        </p>
      )}
      {load.state === 'error' && (
        <p role="alert" className="card text-sm text-red-800">
          {load.message}
        </p>
      )}
      {load.state === 'ready' && (
        <form onSubmit={onSubmit} noValidate className="card space-y-5" aria-labelledby="edit-form-title">
          <h2 id="edit-form-title" className="section-title">
            <span className="icon-tile">
              <Icon name="edit" />
            </span>
            Course details
          </h2>
          {!canEdit && (
            <p className="rounded-xl bg-brand-surface p-3 text-sm text-slate-700">
              Your role can view these details but not save changes.
            </p>
          )}
          <div>
            <label htmlFor="edit-title" className="field-label">
              Title
            </label>
            <input
              id="edit-title"
              type="text"
              required
              value={values.title}
              onChange={(e) => set('title', e.target.value)}
              aria-invalid={errors.title ? true : undefined}
              aria-describedby={describedBy('title')}
              className="field-input"
            />
            {fieldError('title')}
          </div>
          <div>
            <label htmlFor="edit-subtitle" className="field-label">
              Subtitle <span className="font-normal text-slate-600">(optional)</span>
            </label>
            <input
              id="edit-subtitle"
              type="text"
              value={values.subtitle}
              onChange={(e) => set('subtitle', e.target.value)}
              aria-invalid={errors.subtitle ? true : undefined}
              aria-describedby={describedBy('subtitle', true)}
              className="field-input"
            />
            <p id="edit-subtitle-hint" className="field-hint">
              One line shown under the title.
            </p>
            {fieldError('subtitle')}
          </div>
          <div>
            <label htmlFor="edit-description" className="field-label">
              Description <span className="font-normal text-slate-600">(optional)</span>
            </label>
            <textarea
              id="edit-description"
              rows={5}
              value={values.description}
              onChange={(e) => set('description', e.target.value)}
              aria-invalid={errors.description ? true : undefined}
              aria-describedby={describedBy('description', true)}
              className="field-input"
            />
            <p id="edit-description-hint" className="field-hint">
              {values.description.trim().length} / {COURSE_META_LIMITS.description} characters.
            </p>
            {fieldError('description')}
          </div>
          <div className="grid gap-5 sm:grid-cols-2">
            <div>
              <label htmlFor="edit-level" className="field-label">
                Level
              </label>
              <select
                id="edit-level"
                value={values.level}
                onChange={(e) => set('level', e.target.value)}
                className="field-input"
              >
                {!values.level && <option value="">Not set</option>}
                {LEVELS.map((l) => (
                  <option key={l} value={l.toLowerCase()}>
                    {l}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="edit-language" className="field-label">
                Language
              </label>
              <select
                id="edit-language"
                value={values.language}
                onChange={(e) => set('language', e.target.value)}
                aria-invalid={errors.language ? true : undefined}
                aria-describedby={describedBy('language')}
                className="field-input"
              >
                {languages.map((l) => (
                  <option key={l.value} value={l.value}>
                    {l.label}
                  </option>
                ))}
              </select>
              {fieldError('language')}
            </div>
          </div>
          {submitError && (
            <p role="alert" className="text-sm text-red-800">
              {submitError}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" disabled={saving || !canEdit} className="btn-accent">
              <Icon name="check" className="h-4 w-4" />
              {saving ? 'Saving…' : 'Save changes'}
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                setValues(toValues(load.meta));
                setErrors({});
                setStatus('');
              }}
            >
              Reset
            </button>
            <p role="status" className="text-sm font-medium text-brand-navy">
              {status}
            </p>
          </div>
        </form>
      )}
      {load.state === 'ready' && (
        <div className="mt-6 space-y-6">
          <NarrationVoiceSection slug={slug} canEdit={canEdit} />
          <AddContentSection slug={slug} canEdit={canEdit} />
        </div>
      )}
    </section>
  );
}
