import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import {
  COURSE_EDIT_LIMITS,
  LESSON_TYPES,
  addLessons,
  extendLesson,
  getCourse,
  type AddLessonsRequest,
  type CourseEditRun,
  type LessonTypeName,
  type Season,
} from '../../api/courses';
import Icon from '../../components/layout/Icon';
import { editErrorMessage } from './editErrors';

export const NEW_SECTION = 'new';

export interface LessonRow {
  title: string;
  type: LessonTypeName;
  summary: string;
}

export interface AddLessonValues {
  /** A section number as text, or NEW_SECTION. */
  section: string;
  sectionTitle: string;
  lessons: LessonRow[];
}

export type AddLessonErrors = Partial<Record<'section' | 'sectionTitle' | 'lessons', string>> & {
  rows?: Record<number, string>;
};

const emptyRow = (): LessonRow => ({ title: '', type: 'theory', summary: '' });

/** Client-side checks that mirror the server's rules (ddi_ai/api/course_edits.py::add_lessons). */
export function validateAddLessons(v: AddLessonValues, seasons: Season[]): AddLessonErrors {
  const errors: AddLessonErrors = {};
  const rows: Record<number, string> = {};
  v.lessons.forEach((row, i) => {
    const title = row.title.trim();
    if (!title) rows[i] = 'Enter a lesson title.';
    else if (title.length > COURSE_EDIT_LIMITS.lessonTitle) rows[i] = `Keep the title under ${COURSE_EDIT_LIMITS.lessonTitle} characters.`;
    else if (row.summary.trim().length > COURSE_EDIT_LIMITS.lessonSummary) {
      rows[i] = `Keep the summary under ${COURSE_EDIT_LIMITS.lessonSummary} characters.`;
    }
  });
  if (Object.keys(rows).length) errors.rows = rows;
  if (!v.section) {
    errors.section = 'Choose a section.';
  } else if (v.section === NEW_SECTION) {
    if (!v.sectionTitle.trim()) errors.sectionTitle = 'Enter a section title.';
    const n = v.lessons.length;
    if (n < COURSE_EDIT_LIMITS.minLessonsNewSection || n > COURSE_EDIT_LIMITS.lessonsPerSection) {
      errors.lessons = `A new section needs ${COURSE_EDIT_LIMITS.minLessonsNewSection} to ${COURSE_EDIT_LIMITS.lessonsPerSection} lessons.`;
    }
  } else {
    const season = seasons.find((s) => String(s.number) === v.section);
    if (!season) errors.section = 'Choose a section.';
    else {
      const room = COURSE_EDIT_LIMITS.lessonsPerSection - season.lessons.length;
      if (v.lessons.length > room) {
        errors.lessons =
          room > 0
            ? `Section ${season.number} has room for ${room} more lesson(s).`
            : `Section ${season.number} is full. Choose another section or add a new section.`;
      }
    }
  }
  return errors;
}

export function toAddLessonsRequest(v: AddLessonValues): AddLessonsRequest {
  const lessons = v.lessons.map((row) => ({
    title: row.title.trim(),
    type: row.type,
    ...(row.summary.trim() ? { summary: row.summary.trim() } : {}),
  }));
  return v.section === NEW_SECTION
    ? { new_section: { title: v.sectionTitle.trim() }, lessons }
    : { section_id: Number(v.section), lessons };
}

type Load = { state: 'loading' } | { state: 'error'; message: string } | { state: 'ready'; seasons: Season[] };

interface Props {
  slug: string;
  canEdit: boolean;
}

/** "Add content": add lessons to a section or a new section, or extend one lesson. */
export default function AddContentSection({ slug, canEdit }: Props) {
  const [load, setLoad] = useState<Load>({ state: 'loading' });
  const [values, setValues] = useState<AddLessonValues>({ section: '', sectionTitle: '', lessons: [emptyRow()] });
  const [errors, setErrors] = useState<AddLessonErrors>({});
  const [lessonId, setLessonId] = useState('');
  const [instructions, setInstructions] = useState('');
  const [extendError, setExtendError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'add' | 'extend' | null>(null);
  const [error, setError] = useState<{ form: 'add' | 'extend'; message: string } | null>(null);
  const [started, setStarted] = useState<{ form: 'add' | 'extend'; run: CourseEditRun } | null>(null);

  const reload = useCallback(
    (signal?: AbortSignal) =>
      getCourse(slug, signal)
        .then((detail) => setLoad({ state: 'ready', seasons: detail.course.seasons }))
        .catch((err: unknown) => {
          if (signal?.aborted) return;
          setLoad({ state: 'error', message: editErrorMessage(err, 'The course outline could not be loaded.') });
        }),
    [slug],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    setLoad({ state: 'loading' });
    void reload(ctrl.signal);
    return () => ctrl.abort();
  }, [reload]);

  const seasons = load.state === 'ready' ? load.seasons : [];

  function setRow(i: number, patch: Partial<LessonRow>) {
    setValues((prev) => ({ ...prev, lessons: prev.lessons.map((row, j) => (j === i ? { ...row, ...patch } : row)) }));
  }

  async function onAdd(e: FormEvent) {
    e.preventDefault();
    const found = validateAddLessons(values, seasons);
    setErrors(found);
    if (found.section || found.sectionTitle || found.lessons || found.rows) {
      const firstRow = found.rows ? Number(Object.keys(found.rows)[0]) : null;
      const target = found.section
        ? 'add-section'
        : found.sectionTitle
          ? 'add-section-title'
          : firstRow !== null
            ? `add-lesson-${firstRow}-title`
            : 'add-lesson-0-title';
      document.getElementById(target)?.focus();
      return;
    }
    setBusy('add');
    setError(null);
    setStarted(null);
    try {
      const run = await addLessons(slug, toAddLessonsRequest(values));
      setStarted({ form: 'add', run });
      setValues({ section: '', sectionTitle: '', lessons: [emptyRow()] });
      void reload();
    } catch (err) {
      setError({ form: 'add', message: editErrorMessage(err, 'Could not add the lessons.') });
    } finally {
      setBusy(null);
    }
  }

  async function onExtend(e: FormEvent) {
    e.preventDefault();
    const text = instructions.trim();
    let problem: string | null = null;
    if (!lessonId) problem = 'Choose a lesson.';
    else if (text.length < COURSE_EDIT_LIMITS.instructionsMin) {
      problem = `Describe what to add in at least ${COURSE_EDIT_LIMITS.instructionsMin} characters.`;
    } else if (text.length > COURSE_EDIT_LIMITS.instructionsMax) {
      problem = `Keep the instructions under ${COURSE_EDIT_LIMITS.instructionsMax} characters.`;
    }
    setExtendError(problem);
    if (problem) {
      document.getElementById(lessonId ? 'extend-instructions' : 'extend-lesson')?.focus();
      return;
    }
    setBusy('extend');
    setError(null);
    setStarted(null);
    try {
      const run = await extendLesson(slug, lessonId, text);
      setStarted({ form: 'extend', run });
      setInstructions('');
    } catch (err) {
      setError({ form: 'extend', message: editErrorMessage(err, 'Could not extend the lesson.') });
    } finally {
      setBusy(null);
    }
  }

  const runLink = (form: 'add' | 'extend', text: string) =>
    started?.form === form ? (
      <>
        {text}{' '}
        <Link to={`/runs/${encodeURIComponent(started.run.run_id)}`}>Follow the run</Link>
      </>
    ) : null;
  const errorFor = (form: 'add' | 'extend') =>
    error?.form === form ? (
      <p role="alert" className="text-sm text-red-800">
        {error.message}
      </p>
    ) : null;

  return (
    <section aria-labelledby="content-section-title" className="card space-y-6">
      <h2 id="content-section-title" className="section-title">
        <span className="icon-tile">
          <Icon name="plus" />
        </span>
        Add content
      </h2>
      <p className="text-sm text-slate-700">
        Only the new or changed lessons are generated: script, narration in the course&apos;s voice, demos, video and quality
        checks. Published lessons stay as they are.
      </p>
      {load.state === 'loading' && (
        <p role="status" className="text-sm">
          Loading the course outline…
        </p>
      )}
      {load.state === 'error' && (
        <p role="alert" className="text-sm text-red-800">
          {load.message}
        </p>
      )}
      {load.state === 'ready' && (
        <>
          <form onSubmit={onAdd} noValidate className="space-y-4" aria-labelledby="add-lessons-title">
            <h3 id="add-lessons-title" className="font-heading text-lg font-semibold text-brand-navy">
              Add lessons
            </h3>
            <div>
              <label htmlFor="add-section" className="field-label">
                Section
              </label>
              <select
                id="add-section"
                value={values.section}
                onChange={(e) => setValues((prev) => ({ ...prev, section: e.target.value }))}
                aria-invalid={errors.section ? true : undefined}
                aria-describedby={errors.section ? 'add-section-error' : undefined}
                className="field-input"
                disabled={!canEdit}
              >
                <option value="">Choose a section</option>
                {seasons.map((s) => (
                  <option key={s.number} value={String(s.number)}>
                    {`Section ${s.number}: ${s.title} (${s.lessons.length} lessons)`}
                  </option>
                ))}
                <option value={NEW_SECTION}>New section (before the capstone)</option>
              </select>
              {errors.section && (
                <p id="add-section-error" className="field-error">
                  {errors.section}
                </p>
              )}
            </div>
            {values.section === NEW_SECTION && (
              <div>
                <label htmlFor="add-section-title" className="field-label">
                  Section title
                </label>
                <input
                  id="add-section-title"
                  type="text"
                  value={values.sectionTitle}
                  onChange={(e) => setValues((prev) => ({ ...prev, sectionTitle: e.target.value }))}
                  aria-invalid={errors.sectionTitle ? true : undefined}
                  aria-describedby={['add-section-title-hint', errors.sectionTitle ? 'add-section-title-error' : '']
                    .filter(Boolean)
                    .join(' ')}
                  className="field-input"
                />
                <p id="add-section-title-hint" className="field-hint">
                  A new section needs {COURSE_EDIT_LIMITS.minLessonsNewSection} to {COURSE_EDIT_LIMITS.lessonsPerSection}{' '}
                  lessons.
                </p>
                {errors.sectionTitle && (
                  <p id="add-section-title-error" className="field-error">
                    {errors.sectionTitle}
                  </p>
                )}
              </div>
            )}
            {values.lessons.map((row, i) => (
              <fieldset key={i} className="space-y-3 rounded-xl border border-brand-navy/10 p-4">
                <legend className="px-1 text-sm font-semibold text-brand-ink">Lesson {i + 1}</legend>
                <div>
                  <label htmlFor={`add-lesson-${i}-title`} className="field-label">
                    Title
                  </label>
                  <input
                    id={`add-lesson-${i}-title`}
                    type="text"
                    value={row.title}
                    onChange={(e) => setRow(i, { title: e.target.value })}
                    aria-invalid={errors.rows?.[i] ? true : undefined}
                    aria-describedby={errors.rows?.[i] ? `add-lesson-${i}-error` : undefined}
                    className="field-input"
                  />
                  {errors.rows?.[i] && (
                    <p id={`add-lesson-${i}-error`} className="field-error">
                      {errors.rows?.[i]}
                    </p>
                  )}
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label htmlFor={`add-lesson-${i}-type`} className="field-label">
                      Type
                    </label>
                    <select
                      id={`add-lesson-${i}-type`}
                      value={row.type}
                      onChange={(e) => setRow(i, { type: e.target.value as LessonTypeName })}
                      className="field-input"
                    >
                      {LESSON_TYPES.map((t) => (
                        <option key={t.value} value={t.value}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor={`add-lesson-${i}-summary`} className="field-label">
                      Summary <span className="font-normal text-slate-600">(optional)</span>
                    </label>
                    <input
                      id={`add-lesson-${i}-summary`}
                      type="text"
                      value={row.summary}
                      onChange={(e) => setRow(i, { summary: e.target.value })}
                      className="field-input"
                    />
                  </div>
                </div>
                {values.lessons.length > 1 && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setValues((prev) => ({ ...prev, lessons: prev.lessons.filter((_, j) => j !== i) }))}
                  >
                    Remove lesson {i + 1}
                  </button>
                )}
              </fieldset>
            ))}
            {errors.lessons && (
              <p id="add-lessons-error" role="alert" className="field-error">
                {errors.lessons}
              </p>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                className="btn-secondary"
                disabled={values.lessons.length >= COURSE_EDIT_LIMITS.lessonsPerSection}
                onClick={() => setValues((prev) => ({ ...prev, lessons: [...prev.lessons, emptyRow()] }))}
              >
                <Icon name="plus" className="h-4 w-4" />
                Add another lesson
              </button>
              <button type="submit" className="btn-accent" disabled={!canEdit || busy !== null}>
                <Icon name="check" className="h-4 w-4" />
                {busy === 'add' ? 'Adding…' : 'Add and generate'}
              </button>
            </div>
            {errorFor('add')}
            <p role="status" className="text-sm font-medium text-brand-navy">
              {runLink('add', `Lessons ${started?.run.lesson_ids?.join(', ') ?? ''} added; generation started.`)}
            </p>
          </form>

          <form onSubmit={onExtend} noValidate className="space-y-4" aria-labelledby="extend-lesson-title">
            <h3 id="extend-lesson-title" className="font-heading text-lg font-semibold text-brand-navy">
              Extend a lesson
            </h3>
            <div>
              <label htmlFor="extend-lesson" className="field-label">
                Lesson
              </label>
              <select
                id="extend-lesson"
                value={lessonId}
                onChange={(e) => setLessonId(e.target.value)}
                className="field-input"
                disabled={!canEdit}
              >
                <option value="">Choose a lesson</option>
                {seasons.flatMap((s) =>
                  s.lessons.map((l) => (
                    <option key={l.id} value={l.id}>
                      {`${l.id}: ${l.title}`}
                    </option>
                  )),
                )}
              </select>
            </div>
            <div>
              <label htmlFor="extend-instructions" className="field-label">
                What to add
              </label>
              <textarea
                id="extend-instructions"
                rows={4}
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                aria-invalid={extendError ? true : undefined}
                aria-describedby={['extend-instructions-hint', extendError ? 'extend-error' : ''].filter(Boolean).join(' ')}
                className="field-input"
              />
              <p id="extend-instructions-hint" className="field-hint">
                The lesson script is rewritten to cover this, then narrated and rendered again. The previous script is kept.
              </p>
              {extendError && (
                <p id="extend-error" className="field-error">
                  {extendError}
                </p>
              )}
            </div>
            <button type="submit" className="btn-accent" disabled={!canEdit || busy !== null}>
              <Icon name="edit" className="h-4 w-4" />
              {busy === 'extend' ? 'Starting…' : 'Extend lesson'}
            </button>
            {errorFor('extend')}
            <p role="status" className="text-sm font-medium text-brand-navy">
              {runLink('extend', 'Lesson update started.')}
            </p>
          </form>
        </>
      )}
    </section>
  );
}
