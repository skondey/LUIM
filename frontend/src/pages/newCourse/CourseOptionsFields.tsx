import { Link } from 'react-router-dom';
import { PROGRAM_LIMITS } from '../../api/courses';
import type { ProviderVoice, VoiceProfileSummary } from '../../api/voice';
import {
  courseVoiceModes,
  luimVoiceTitle,
  type CourseFormErrors,
  type CourseFormValues,
} from '../newCourseForm';
import { ChoiceCards, Field, fieldAttrs, fieldId, Toggle } from './formParts';

export type SetCourseField = <K extends keyof CourseFormValues>(key: K, value: CourseFormValues[K]) => void;

export interface CourseOptionsProps {
  values: CourseFormValues;
  errors: CourseFormErrors;
  set: SetCourseField;
  /** The Org Product_Name, used in the Luim narrator choice (useOrgProductName in the page). */
  productName: string;
  /** The caller's active voice profiles. */
  voices: VoiceProfileSummary[];
  /** Why the voice profiles could not be loaded, or null. */
  voicesError: string | null;
  /** ElevenLabs library voices; null while they load. */
  providerVoices: ProviderVoice[] | null;
  /** Why the library could not be loaded (for example, ELEVENLABS_API_KEY is not set), or null. */
  providerVoicesError: string | null;
  /** Show the narrator choice. Learners get the stock voice, so they pass false. Default true. */
  showNarrator?: boolean;
  /** Show the certification preparation toggle. Learners do not get it, so they pass false. Default true. */
  showCertification?: boolean;
}

/** The narrator named in the summary. */
export function narratorLabel(
  values: CourseFormValues,
  voices: VoiceProfileSummary[],
  providerVoices: ProviderVoice[] | null,
  productName: string,
): string {
  if (values.voiceMode === 'profile') {
    return voices.find((v) => v.id === values.voiceProfileId)?.name ?? 'Choose a voice profile';
  }
  if (values.voiceMode === 'provider') {
    return providerVoices?.find((v) => v.id === values.providerVoiceId)?.name ?? 'Choose a library voice';
  }
  return luimVoiceTitle(productName);
}

/**
 * The Course options step: animation, narrator voice, certification and sandbox labs. Each
 * option is sent in the generate request (see newCourseForm.toCourseOptions). Learners see the
 * animation and lab options only: `showNarrator` and `showCertification` are false for them.
 */
export default function CourseOptionsFields(props: CourseOptionsProps) {
  const { values, errors, set, showNarrator = true, showCertification = true } = props;
  return (
    <>
      <Toggle
        name="childrenAnimation"
        label="Animated lessons for children's courses"
        description="Adds an animated style to the lesson videos. Turn this on only for children's courses."
        checked={values.childrenAnimation}
        onChange={(v) => set('childrenAnimation', v)}
        error={errors.childrenAnimation}
      />
      {showNarrator ? (
        <NarratorChoice {...props} />
      ) : (
        <p className="text-sm text-slate-600">Your program is narrated with the stock voice.</p>
      )}
      {showCertification && <CertificationChoice values={values} errors={errors} set={set} />}
      <fieldset className="space-y-4">
        <legend className="field-label">Hands-on labs</legend>
        <Toggle
          name="sandboxLabs"
          label="Include hands-on sandbox labs"
          description="Labs need the lab sandbox. Turn this off to skip sandbox labs and demo recordings for this run."
          checked={values.sandboxLabs}
          onChange={(v) => set('sandboxLabs', v)}
          error={errors.sandboxLabs}
        />
        <div className="space-y-3 pl-4 sm:pl-8">
          <LabSubOption
            name="labSandboxes"
            label="Sandbox labs"
            description="Hands-on labs that learners work through in the lab sandbox."
            labsOn={values.sandboxLabs}
            checked={values.labSandboxes}
            onChange={(v) => set('labSandboxes', v)}
          />
          <LabSubOption
            name="labDemos"
            label="Demo recordings"
            description="Screen recordings that walk through the demo steps of each lesson."
            labsOn={values.sandboxLabs}
            checked={values.labDemos}
            onChange={(v) => set('labDemos', v)}
          />
        </div>
      </fieldset>
    </>
  );
}

/**
 * A lab sub-option. While the lab toggle is off it shows as off and is marked aria-disabled.
 * It stays focusable (no native `disabled`), and it ignores changes until the toggle is on.
 */
function LabSubOption({
  name,
  label,
  description,
  labsOn,
  checked,
  onChange,
}: {
  name: keyof CourseFormValues;
  label: string;
  description: string;
  labsOn: boolean;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  const id = fieldId(name);
  const descId = `${id}-desc`;
  const offId = `${id}-off`;
  return (
    <label
      htmlFor={id}
      className={[
        'flex items-start gap-3 rounded-xl border border-slate-300 bg-white p-3 focus-within:ring-2 focus-within:ring-focus',
        labsOn ? 'cursor-pointer hover:border-muted' : 'cursor-not-allowed',
      ].join(' ')}
    >
      <input
        id={id}
        type="checkbox"
        checked={labsOn && checked}
        aria-disabled={labsOn ? undefined : true}
        aria-describedby={labsOn ? descId : `${descId} ${offId}`}
        onChange={(e) => {
          if (labsOn) onChange(e.target.checked);
        }}
        className="mt-1 h-4 w-4 accent-accent"
      />
      <span>
        <span className="block font-semibold text-fg">{label}</span>
        <span id={descId} className="block text-sm text-slate-600">
          {description}
        </span>
        {!labsOn && (
          <span id={offId} className="block text-sm text-slate-600">
            Turn on hands-on sandbox labs to change this.
          </span>
        )}
      </span>
    </label>
  );
}

function NarratorChoice(props: CourseOptionsProps) {
  const { values, errors, set } = props;
  return (
    <div className="space-y-4">
      <ChoiceCards
        name="voiceMode"
        legend="Narrator voice"
        value={values.voiceMode}
        options={courseVoiceModes(props.productName)}
        onChange={(v) => set('voiceMode', v)}
        error={errors.voiceMode}
      />
      {values.voiceMode === 'profile' && <ProfileSelect {...props} />}
      {values.voiceMode === 'provider' && <LibrarySelect {...props} />}
    </div>
  );
}

function ProfileSelect({ values, errors, set, voices, voicesError }: CourseOptionsProps) {
  const error = errors.voiceProfileId ?? (voicesError ? `The voice profiles could not be loaded: ${voicesError}` : undefined);
  const hint =
    voices.length === 0 ? (
      <>
        You have no active voice profiles yet.{' '}
        <Link to="/profiles" className="font-semibold text-fg underline">
          Manage voice profiles
        </Link>
      </>
    ) : (
      'Only active voice profiles are listed.'
    );
  return (
    <Field name="voiceProfileId" label="Voice profile" hint={hint} error={error}>
      <select
        {...fieldAttrs('voiceProfileId', error, true)}
        value={values.voiceProfileId}
        onChange={(e) => set('voiceProfileId', e.target.value)}
      >
        <option value="">Choose a voice profile</option>
        {voices.map((v) => (
          <option key={v.id} value={v.id}>
            {v.name}
            {v.language ? ` (${v.language})` : ''}
          </option>
        ))}
      </select>
    </Field>
  );
}

function LibrarySelect({ values, errors, set, providerVoices, providerVoicesError }: CourseOptionsProps) {
  const error =
    errors.providerVoiceId ??
    (providerVoicesError ? `The voice library could not be loaded: ${providerVoicesError}` : undefined);
  const loading = providerVoices === null && providerVoicesError === null;
  const selected = providerVoices?.find((v) => v.id === values.providerVoiceId) ?? null;
  return (
    <div className="space-y-3">
      <Field
        name="providerVoiceId"
        label="Library voice"
        error={error}
        hint={
          <>
            The voice must first be linked to one of your voice profiles. Open{' '}
            <Link to="/profiles" className="font-semibold text-fg underline">
              voice profiles
            </Link>{' '}
            or{' '}
            <Link to="/enroll" className="font-semibold text-fg underline">
              enroll a voice
            </Link>
            .
          </>
        }
      >
        <select
          {...fieldAttrs('providerVoiceId', error, true)}
          value={values.providerVoiceId}
          disabled={!providerVoices?.length}
          onChange={(e) => set('providerVoiceId', e.target.value)}
        >
          <option value="">{loading ? 'Loading voices…' : 'Choose a library voice'}</option>
          {(providerVoices ?? []).map((v) => (
            <option key={v.id} value={v.id}>
              {v.category ? `${v.name} (${v.category})` : v.name}
            </option>
          ))}
        </select>
      </Field>
      {selected?.preview_url && (
        <audio controls preload="none" src={selected.preview_url} aria-label={`Preview of ${selected.name}`} className="w-full" />
      )}
    </div>
  );
}

function CertificationChoice({
  values,
  errors,
  set,
}: {
  values: CourseFormValues;
  errors: CourseFormErrors;
  set: SetCourseField;
}) {
  return (
    <div className="space-y-4">
      <Toggle
        name="certification"
        label="Certification preparation"
        description="Prepare learners for a certification exam."
        checked={values.certification}
        onChange={(v) => set('certification', v)}
        error={errors.certification}
      />
      {values.certification && (
        <div className="space-y-4">
          <p className="field-hint">
            Adds a question bank per season, a practice exam, and quizzes that match the exam objectives.
          </p>
          <Field name="examName" label="Certification exam name" optional error={errors.examName}>
            <input
              {...fieldAttrs('examName', errors.examName)}
              type="text"
              maxLength={PROGRAM_LIMITS.examName + 50}
              value={values.examName}
              onChange={(e) => set('examName', e.target.value)}
            />
          </Field>
        </div>
      )}
    </div>
  );
}
