import { useEffect, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  generateCourse,
  listVoices,
  type CourseLevel,
  type GenerateCourseRequest,
  type RunMode,
  type VoiceSummary,
} from '../api/courses';

const LEVELS = ['Beginner', 'Intermediate', 'Advanced'];
const LANGUAGES = [
  { value: 'en', label: 'English' },
  { value: 'es', label: 'Spanish' },
  { value: 'fr', label: 'French' },
  { value: 'de', label: 'German' },
  { value: 'pt', label: 'Portuguese' },
];

const MODES: { value: RunMode; title: string; description: string }[] = [
  { value: 'plan', title: 'Plan only', description: 'Builds the course outline and spec, then stops so you can review it.' },
  { value: 'auto', title: 'Fully automatic', description: 'Runs every phase end to end and delivers the finished course.' },
  {
    value: 'review',
    title: 'Review checkpoints',
    description: 'Pauses after planning and waits for your approval before producing content.',
  },
];

export interface CourseFormValues {
  program: string;
  level: string;
  language: string;
  hours: string;
  mode: RunMode;
  voiceProfileId: string;
  costCap: string;
}

export type CourseFormErrors = Partial<Record<keyof CourseFormValues, string>>;

/** Pure validation so the rules are easy to reason about and reuse. */
export function validateCourseForm(v: CourseFormValues): CourseFormErrors {
  const errors: CourseFormErrors = {};
  const program = v.program.trim();
  if (!program) errors.program = 'Enter a program name.';
  else if (program.length > 200) errors.program = 'Keep the program name under 200 characters.';
  if (!v.level) errors.level = 'Choose a level.';
  if (!v.language) errors.language = 'Choose a language.';
  if (v.hours.trim()) {
    const h = Number(v.hours);
    if (!Number.isFinite(h) || h <= 0 || h > 500) errors.hours = 'Hours must be a number between 0 and 500.';
  }
  if (v.costCap.trim()) {
    const c = Number(v.costCap);
    if (!Number.isFinite(c) || c <= 0) errors.costCap = 'Cost cap must be a positive amount in USD.';
  }
  return errors;
}

export function toRequest(v: CourseFormValues): GenerateCourseRequest {
  const body: GenerateCourseRequest = {
    program: v.program.trim(),
    // The API only accepts lower-case levels ("beginner" ...); the form shows capitalised labels.
    level: v.level.toLowerCase() as CourseLevel,
    language: v.language,
    mode: v.mode,
  };
  if (v.hours.trim()) body.hours = Number(v.hours);
  if (v.voiceProfileId) body.voice_profile_id = v.voiceProfileId;
  if (v.costCap.trim()) body.cost_cap = Number(v.costCap);
  return body;
}

const inputClass =
  'w-full rounded border border-slate-300 bg-white px-3 py-2 text-brand-ink focus:border-brand-navy focus:outline-none focus:ring-2 focus:ring-brand-gold aria-[invalid=true]:border-red-600';

function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) return null;
  return (
    <p id={id} className="mt-1 text-sm text-red-700">
      {message}
    </p>
  );
}

export default function NewCoursePage() {
  const navigate = useNavigate();
  const [values, setValues] = useState<CourseFormValues>({
    program: '',
    level: 'Beginner',
    language: 'en',
    hours: '',
    mode: 'review',
    voiceProfileId: '',
    costCap: '',
  });
  const [errors, setErrors] = useState<CourseFormErrors>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [voices, setVoices] = useState<VoiceSummary[]>([]);
  const [voicesError, setVoicesError] = useState<string | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    listVoices(ctrl.signal)
      .then((list) => setVoices(Array.isArray(list) ? list : []))
      .catch((err) => {
        if (!ctrl.signal.aborted) setVoicesError(err instanceof Error ? err.message : 'Could not load voices.');
      });
    return () => ctrl.abort();
  }, []);

  function set<K extends keyof CourseFormValues>(key: K, value: CourseFormValues[K]) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found = validateCourseForm(values);
    setErrors(found);
    if (Object.keys(found).length > 0) {
      const first = Object.keys(found)[0];
      document.getElementById(`course-${first}`)?.focus();
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await generateCourse(toRequest(values));
      navigate(`/runs/${encodeURIComponent(res.run_id)}`);
    } catch (err) {
      setSubmitError(
        err instanceof ApiError && err.status === 422
          ? 'The server rejected some fields. Check the form and try again.'
          : err instanceof Error
            ? err.message
            : 'Could not start the course.',
      );
      setSubmitting(false);
    }
  }

  const describedBy = (key: keyof CourseFormValues, hint?: string) =>
    [hint, errors[key] ? `course-${key}-error` : undefined].filter(Boolean).join(' ') || undefined;

  return (
    <section aria-labelledby="new-course-heading" className="mx-auto max-w-2xl">
      <h1 id="new-course-heading" className="mb-2 font-heading text-3xl font-semibold text-brand-navy">
        Create a course
      </h1>
      <p className="mb-6 text-slate-700">Describe the program and DDI-Ai will research, plan and build it.</p>

      <form onSubmit={onSubmit} noValidate className="space-y-5 rounded-lg bg-white p-6 shadow">
        <div>
          <label htmlFor="course-program" className="mb-1 block text-sm font-medium text-slate-800">
            Program <span aria-hidden="true">*</span>
          </label>
          <input
            id="course-program"
            type="text"
            required
            value={values.program}
            onChange={(e) => set('program', e.target.value)}
            aria-invalid={errors.program ? true : undefined}
            aria-describedby={describedBy('program')}
            placeholder="e.g. Certified Medical Assistant"
            className={inputClass}
          />
          <FieldError id="course-program-error" message={errors.program} />
        </div>

        <div className="grid gap-5 sm:grid-cols-2">
          <div>
            <label htmlFor="course-level" className="mb-1 block text-sm font-medium text-slate-800">
              Level
            </label>
            <select
              id="course-level"
              value={values.level}
              onChange={(e) => set('level', e.target.value)}
              aria-invalid={errors.level ? true : undefined}
              aria-describedby={describedBy('level')}
              className={inputClass}
            >
              {LEVELS.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </select>
            <FieldError id="course-level-error" message={errors.level} />
          </div>
          <div>
            <label htmlFor="course-language" className="mb-1 block text-sm font-medium text-slate-800">
              Language
            </label>
            <select
              id="course-language"
              value={values.language}
              onChange={(e) => set('language', e.target.value)}
              aria-invalid={errors.language ? true : undefined}
              aria-describedby={describedBy('language')}
              className={inputClass}
            >
              {LANGUAGES.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
            <FieldError id="course-language-error" message={errors.language} />
          </div>
          <div>
            <label htmlFor="course-hours" className="mb-1 block text-sm font-medium text-slate-800">
              Target hours (optional)
            </label>
            <input
              id="course-hours"
              type="number"
              inputMode="decimal"
              min={0}
              step="any"
              value={values.hours}
              onChange={(e) => set('hours', e.target.value)}
              aria-invalid={errors.hours ? true : undefined}
              aria-describedby={describedBy('hours', 'course-hours-hint')}
              className={inputClass}
            />
            <p id="course-hours-hint" className="mt-1 text-xs text-slate-600">
              Leave blank to let DDI-Ai size the course.
            </p>
            <FieldError id="course-hours-error" message={errors.hours} />
          </div>
          <div>
            <label htmlFor="course-costCap" className="mb-1 block text-sm font-medium text-slate-800">
              Cost cap in USD (optional)
            </label>
            <input
              id="course-costCap"
              type="number"
              inputMode="decimal"
              min={0}
              step="0.01"
              value={values.costCap}
              onChange={(e) => set('costCap', e.target.value)}
              aria-invalid={errors.costCap ? true : undefined}
              aria-describedby={describedBy('costCap', 'course-costCap-hint')}
              className={inputClass}
            />
            <p id="course-costCap-hint" className="mt-1 text-xs text-slate-600">
              The run stops before spending more than this.
            </p>
            <FieldError id="course-costCap-error" message={errors.costCap} />
          </div>
        </div>

        <div>
          <label htmlFor="course-voiceProfileId" className="mb-1 block text-sm font-medium text-slate-800">
            Narration voice (optional)
          </label>
          <select
            id="course-voiceProfileId"
            value={values.voiceProfileId}
            onChange={(e) => set('voiceProfileId', e.target.value)}
            aria-describedby={voicesError ? 'course-voices-error' : undefined}
            className={inputClass}
          >
            <option value="">Default voice</option>
            {voices.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name} ({v.status})
              </option>
            ))}
          </select>
          {voicesError && (
            <p id="course-voices-error" className="mt-1 text-sm text-slate-600">
              Voice profiles are unavailable: {voicesError}
            </p>
          )}
        </div>

        <fieldset>
          <legend className="mb-2 text-sm font-medium text-slate-800">Run mode</legend>
          <div className="space-y-2">
            {MODES.map((m) => (
              <label
                key={m.value}
                className={[
                  'flex cursor-pointer gap-3 rounded border p-3',
                  values.mode === m.value ? 'border-brand-navy bg-brand-surface' : 'border-slate-200',
                ].join(' ')}
              >
                <input
                  type="radio"
                  name="mode"
                  value={m.value}
                  checked={values.mode === m.value}
                  onChange={() => set('mode', m.value)}
                  aria-describedby={`mode-${m.value}-desc`}
                  className="mt-1 accent-brand-navy"
                />
                <span>
                  <span className="block font-medium text-brand-ink">{m.title}</span>
                  <span id={`mode-${m.value}-desc`} className="block text-sm text-slate-600">
                    {m.description}
                  </span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        {submitError && (
          <p role="alert" className="text-sm text-red-700">
            {submitError}
          </p>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="rounded bg-brand-navy px-5 py-2 font-medium text-white hover:bg-brand-navy/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold disabled:opacity-60"
        >
          {submitting ? 'Starting…' : 'Generate course'}
        </button>
      </form>
    </section>
  );
}
