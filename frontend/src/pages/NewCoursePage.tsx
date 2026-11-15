import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import { generateCourse, listVoices, PROGRAM_LIMITS } from '../api/courses';
import { listProviderVoices, type ProviderVoice, type VoiceProfileSummary } from '../api/voice';
import { useAuth } from '../auth/AuthContext';
import { useOrgProductName } from '../branding/useOrgProductName';
import Icon, { type IconName } from '../components/layout/Icon';
import PageHero from '../components/layout/PageHero';
import { getDefaultVoiceId, setLastRunId } from '../profile/preferences';
import EstimateStep from '../runs/EstimateStep';
import type { ProgramRequest } from '../runs/programsApi';
import {
  DEFAULT_COURSE_FORM,
  DEMO_EMPHASIS,
  FIELD_STEP,
  LANGUAGES,
  LEVELS,
  MODES,
  STEPS,
  VISUAL_STYLES,
  courseOptionErrors,
  firstErrorField,
  parseList,
  toCourseOptions,
  toGenerateRequest,
  toRequest,
  validateCourseForm,
  type CourseFormErrors,
  type CourseFormValues,
  type StepId,
} from './newCourseForm';
import CourseOptionsFields, { narratorLabel } from './newCourse/CourseOptionsFields';
import { ChoiceCards, Field, fieldAttrs, fieldId, Toggle } from './newCourse/formParts';

const STEP_ICONS: Record<StepId, IconName> = {
  program: 'book',
  audience: 'target',
  content: 'layers',
  course: 'mic',
  voice: 'palette',
  budget: 'wallet',
};

function StepCard({ id, index, children }: { id: StepId; index: number; children: ReactNode }) {
  const step = STEPS.find((s) => s.id === id)!;
  return (
    <section id={`step-${id}`} aria-labelledby={`step-${id}-title`} className="card scroll-mt-6">
      <div className="mb-5 flex items-start gap-3">
        <span className="icon-tile">
          <Icon name={STEP_ICONS[id]} />
        </span>
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-600">Step {index + 1}</p>
          <h2 id={`step-${id}-title`} className="font-heading text-xl font-semibold">
            {step.title}
          </h2>
          <p className="text-sm text-slate-600">{step.hint}</p>
        </div>
      </div>
      <div className="space-y-5">{children}</div>
    </section>
  );
}

function SummaryRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-3 border-b border-white/10 py-2 last:border-0">
      <dt className="text-white/70">{label}</dt>
      <dd className="text-right font-medium text-white">{children}</dd>
    </div>
  );
}

const onOff = (on: boolean) => (on ? 'On' : 'Off');

/** Moves focus to the first field with an error. Returns false when there is none. */
function focusFirstError(errors: CourseFormErrors): boolean {
  const first = firstErrorField(errors);
  if (first === undefined) return false;
  document.getElementById(fieldId(first))?.focus();
  return true;
}

/** The message for a failed generate call that is not about the course options. */
function genericSubmitMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 422) return 'The server rejected some fields. Check the form and try again.';
  return err instanceof Error ? err.message : 'Could not start the program.';
}

/**
 * The Program_Builder form. `prefill` sets the initial values, such as the goal, level, hours and
 * demo emphasis that the Create view passes (Req 11.5). Every other field keeps its default.
 */
export default function NewCoursePage({ prefill }: { prefill?: Partial<CourseFormValues> } = {}) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const productName = useOrgProductName();
  const [values, setValues] = useState<CourseFormValues>(() => ({ ...DEFAULT_COURSE_FORM, ...prefill }));
  const [errors, setErrors] = useState<CourseFormErrors>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [voices, setVoices] = useState<VoiceProfileSummary[]>([]);
  const [voicesError, setVoicesError] = useState<string | null>(null);
  const [providerVoices, setProviderVoices] = useState<ProviderVoice[] | null>(null);
  const [providerVoicesError, setProviderVoicesError] = useState<string | null>(null);
  // Learners build metered Custom_Courses: estimate, then an explicit confirm (Req 11.1).
  // Stored roles are student/lecturer/admin (`/api/auth/me`); 'learner' is kept as an alias.
  const isLearner = user?.role === 'student' || user?.role === 'learner';
  const [programRequest, setProgramRequest] = useState<ProgramRequest | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    listVoices(ctrl.signal)
      .then((list) => {
        const active = (Array.isArray(list) ? list : []).filter((v) => v.status === 'active');
        setVoices(active);
        // Pre-select the Profile page's default voice if it is still active. It is used once the
        // narrator is set to "One of my voice profiles".
        const preferred = getDefaultVoiceId(user?.id);
        if (preferred && active.some((v) => v.id === preferred)) {
          setValues((prev) => (prev.voiceProfileId ? prev : { ...prev, voiceProfileId: preferred }));
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setVoicesError(err instanceof Error ? err.message : 'Could not load voices.');
      });
    // The library is only offered to Studio users; learners do not see the narrator choice.
    if (!isLearner) {
      listProviderVoices(ctrl.signal)
        .then((list) => setProviderVoices(list))
        .catch((err) => {
          if (!ctrl.signal.aborted) {
            setProviderVoicesError(err instanceof Error ? err.message : 'Could not load the voice library.');
          }
        });
    }
    return () => ctrl.abort();
  }, [user?.id, isLearner]);

  function set<K extends keyof CourseFormValues>(key: K, value: CourseFormValues[K]) {
    setValues((prev) => ({ ...prev, [key]: value }));
    // Clear a field's error as soon as it is edited.
    setErrors((prev) => {
      if (!prev[key]) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }

  const stepsWithErrors = useMemo(() => {
    const s = new Set<StepId>();
    for (const key of Object.keys(errors) as (keyof CourseFormValues)[]) s.add(FIELD_STEP[key]);
    return s;
  }, [errors]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found = validateCourseForm(values);
    setErrors(found);
    if (focusFirstError(found)) return;
    if (isLearner) {
      // Program_Builder runs are always auto mode with the stock voice. Learners send the animation
      // and lab options only (no voice or certification). `include_labs` comes from toRequest and
      // carries the same lab state as `labs`.
      const { children_animation, labs, lab_options } = toCourseOptions(values);
      setProgramRequest({ ...toRequest(values), children_animation, labs, lab_options, mode: 'auto' } as ProgramRequest);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await generateCourse(toGenerateRequest(values));
      setLastRunId(user?.id, res.run_id);
      navigate(`/runs/${encodeURIComponent(res.run_id)}`);
    } catch (err) {
      const optionErrors = courseOptionErrors(err, values);
      if (optionErrors) {
        // The server message goes next to the control it is about.
        setErrors(optionErrors);
        focusFirstError(optionErrors);
      } else {
        setSubmitError(genericSubmitMessage(err));
      }
      setSubmitting(false);
    }
  }

  const inputProps = (key: keyof CourseFormValues, withHint = false) => fieldAttrs(key, errors[key], withHint);

  const goals = parseList(values.goals);
  const focus = parseList(values.focusTopics, { commas: true });
  const exclude = parseList(values.excludeTopics, { commas: true });
  const errorCount = Object.keys(errors).length;

  return (
    <section aria-labelledby="new-course-heading">
      <PageHero
        headingId="new-course-heading"
        eyebrow="New program"
        title={
          <>
            Build a <span className="text-accent">demo-rich</span> course
          </>
        }
        lead={`Describe the program and ${productName} researches, plans and produces it. Only the program name is required; every other option has a sensible default.`}
      >
        <nav aria-label="Form steps" className="mt-6">
          <ol className="flex flex-wrap gap-2">
            {STEPS.map((s, i) => (
              <li key={s.id}>
                <a
                  href={`#step-${s.id}`}
                  className={[
                    'badge-on-dark px-3 py-1 text-sm hover:border-accent',
                    stepsWithErrors.has(s.id) ? 'border-accent text-accent' : '',
                  ].join(' ')}
                >
                  <span aria-hidden="true">{i + 1}.</span> {s.title}
                  {stepsWithErrors.has(s.id) && <span className="sr-only"> (has errors)</span>}
                </a>
              </li>
            ))}
          </ol>
        </nav>
      </PageHero>

      {programRequest && (
        <EstimateStep
          request={programRequest}
          onBack={() => setProgramRequest(null)}
          onStarted={(res) => {
            setLastRunId(user?.id, res.run_id);
            navigate(`/runs/${encodeURIComponent(res.run_id)}`);
          }}
        />
      )}

      <form
        onSubmit={onSubmit}
        noValidate
        className={programRequest ? 'hidden' : 'grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]'}
      >
        <div className="space-y-6">
          {errorCount > 0 && (
            <p role="alert" className="rounded-xl border border-red-700/30 bg-red-50 p-3 text-sm text-red-800">
              Please fix {errorCount === 1 ? 'one field' : `${errorCount} fields`} before generating.
            </p>
          )}

          <StepCard id="program" index={0}>
            <Field name="program" label="Program" hint="The single input the whole course is built from." error={errors.program}>
              <input
                {...inputProps('program', true)}
                type="text"
                required
                maxLength={PROGRAM_LIMITS.program + 50}
                value={values.program}
                onChange={(e) => set('program', e.target.value)}
                placeholder="e.g. Docker for DevOps engineers"
              />
            </Field>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field name="level" label="Level" error={errors.level}>
                <select {...inputProps('level')} value={values.level} onChange={(e) => set('level', e.target.value)}>
                  {LEVELS.map((l) => (
                    <option key={l} value={l}>
                      {l}
                    </option>
                  ))}
                </select>
              </Field>
              <Field name="language" label="Language" error={errors.language}>
                <select
                  {...inputProps('language')}
                  value={values.language}
                  onChange={(e) => set('language', e.target.value)}
                >
                  {LANGUAGES.map((l) => (
                    <option key={l.value} value={l.value}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            {!isLearner && (
              <ChoiceCards name="mode" legend="Run mode" value={values.mode} options={MODES} onChange={(v) => set('mode', v)} />
            )}
          </StepCard>

          <StepCard id="audience" index={1}>
            <Field
              name="audience"
              label="Target audience"
              optional
              hint="Who the learners are, e.g. “junior sysadmins moving to cloud”."
              error={errors.audience}
            >
              <input
                {...inputProps('audience', true)}
                type="text"
                value={values.audience}
                onChange={(e) => set('audience', e.target.value)}
              />
            </Field>
            <Field
              name="goals"
              label="Learning goals"
              optional
              hint={`One goal per line, up to ${PROGRAM_LIMITS.goals}.`}
              error={errors.goals}
            >
              <textarea
                {...inputProps('goals', true)}
                rows={4}
                value={values.goals}
                onChange={(e) => set('goals', e.target.value)}
                placeholder={'Containerise a web app\nRun a multi-service stack with Compose'}
              />
            </Field>
            <Field
              name="prerequisites"
              label="Prerequisites"
              optional
              hint="What learners should already know."
              error={errors.prerequisites}
            >
              <textarea
                {...inputProps('prerequisites', true)}
                rows={2}
                value={values.prerequisites}
                onChange={(e) => set('prerequisites', e.target.value)}
              />
            </Field>
          </StepCard>

          <StepCard id="content" index={2}>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field
                name="focusTopics"
                label="Focus topics"
                optional
                hint="Comma or line separated. The researcher gives these extra depth."
                error={errors.focusTopics}
              >
                <textarea
                  {...inputProps('focusTopics', true)}
                  rows={3}
                  value={values.focusTopics}
                  onChange={(e) => set('focusTopics', e.target.value)}
                  placeholder="Compose, networking, volumes"
                />
              </Field>
              <Field
                name="excludeTopics"
                label="Exclude topics"
                optional
                hint="Topics to leave out of the curriculum."
                error={errors.excludeTopics}
              >
                <textarea
                  {...inputProps('excludeTopics', true)}
                  rows={3}
                  value={values.excludeTopics}
                  onChange={(e) => set('excludeTopics', e.target.value)}
                  placeholder="Swarm"
                />
              </Field>
            </div>
            <Field
              name="hours"
              label="Target hours"
              optional
              hint={`Leave blank to let ${productName} size the course.`}
              error={errors.hours}
            >
              <input
                {...inputProps('hours', true)}
                type="number"
                inputMode="decimal"
                min={0}
                max={PROGRAM_LIMITS.hours}
                step="any"
                value={values.hours}
                onChange={(e) => set('hours', e.target.value)}
                className="field-input sm:max-w-xs"
              />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Toggle
                name="includeQuizzes"
                label="Include quizzes"
                description="A quiz at the end of every season."
                checked={values.includeQuizzes}
                onChange={(v) => set('includeQuizzes', v)}
              />
              <Toggle
                name="includeLabs"
                label="Include labs"
                description="Hands-on practice tasks and season projects."
                checked={values.sandboxLabs}
                onChange={(v) => set('sandboxLabs', v)}
              />
            </div>
            <ChoiceCards
              name="demoEmphasis"
              legend="Demo emphasis"
              value={values.demoEmphasis}
              options={DEMO_EMPHASIS}
              onChange={(v) => set('demoEmphasis', v)}
            />
          </StepCard>

          <StepCard id="course" index={3}>
            <CourseOptionsFields
              values={values}
              errors={errors}
              set={set}
              productName={productName}
              voices={voices}
              voicesError={voicesError}
              providerVoices={providerVoices}
              providerVoicesError={providerVoicesError}
              showNarrator={!isLearner}
              showCertification={!isLearner}
            />
          </StepCard>

          <StepCard id="voice" index={4}>
            <ChoiceCards
              name="visualStyle"
              legend="Visual style"
              value={values.visualStyle}
              options={VISUAL_STYLES}
              onChange={(v) => set('visualStyle', v)}
            />
          </StepCard>

          <StepCard id="budget" index={5}>
            <Field
              name="costCap"
              label="Cost cap in USD"
              optional
              hint="The run stops before spending more than this. It can only lower the configured ceiling."
              error={errors.costCap}
            >
              <input
                {...inputProps('costCap', true)}
                type="number"
                inputMode="decimal"
                min={0}
                step="0.01"
                value={values.costCap}
                onChange={(e) => set('costCap', e.target.value)}
                className="field-input sm:max-w-xs"
              />
            </Field>
          </StepCard>
        </div>

        <aside aria-labelledby="summary-heading" className="lg:sticky lg:top-6 lg:self-start">
          <div className="hero-band px-5 py-6 sm:px-5 sm:py-6">
            <p className="eyebrow mb-1">Summary</p>
            <h2 id="summary-heading" className="mb-3 font-heading text-xl font-semibold">
              {values.program.trim() || 'Untitled program'}
            </h2>
            <dl className="text-sm">
              <SummaryRow label="Level">{values.level}</SummaryRow>
              <SummaryRow label="Language">
                {LANGUAGES.find((l) => l.value === values.language)?.label ?? values.language}
              </SummaryRow>
              <SummaryRow label="Mode">
                {MODES.find((m) => m.value === (isLearner ? 'auto' : values.mode))?.title}
              </SummaryRow>
              <SummaryRow label="Audience">{values.audience.trim() || 'General'}</SummaryRow>
              <SummaryRow label="Goals">{goals.length || 'None'}</SummaryRow>
              <SummaryRow label="Focus / exclude">
                {focus.length} / {exclude.length}
              </SummaryRow>
              <SummaryRow label="Length">{values.hours.trim() ? `${values.hours} h` : 'Auto'}</SummaryRow>
              <SummaryRow label="Quizzes / labs">
                {values.includeQuizzes ? 'Yes' : 'No'} / {values.sandboxLabs ? 'Yes' : 'No'}
              </SummaryRow>
              <SummaryRow label="Demos">
                {DEMO_EMPHASIS.find((d) => d.value === values.demoEmphasis)?.title}
              </SummaryRow>
              {!isLearner && <SummaryRow label="Narrator">{narratorLabel(values, voices, providerVoices, productName)}</SummaryRow>}
              <SummaryRow label="Animated lessons">{onOff(values.childrenAnimation)}</SummaryRow>
              {!isLearner && (
                <SummaryRow label="Certification">
                  {values.certification ? values.examName.trim() || 'On' : 'Off'}
                </SummaryRow>
              )}
              <SummaryRow label="Sandbox labs">{onOff(values.sandboxLabs)}</SummaryRow>
              <SummaryRow label="Style">{VISUAL_STYLES.find((s) => s.value === values.visualStyle)?.title}</SummaryRow>
              <SummaryRow label="Cost cap">{values.costCap.trim() ? `$${values.costCap}` : 'Default'}</SummaryRow>
            </dl>
            {submitError && (
              <p role="alert" className="mt-4 rounded-lg bg-white p-3 text-sm text-red-800">
                {submitError}
              </p>
            )}
            <button type="submit" disabled={submitting} className="btn-accent mt-5 w-full py-3 text-base">
              <Icon name="sparkle" />
              {submitting ? 'Starting…' : isLearner ? 'Review Credits' : 'Generate program'}
            </button>
          </div>
        </aside>
      </form>
    </section>
  );
}
