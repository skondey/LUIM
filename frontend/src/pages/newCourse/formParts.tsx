import type { ReactNode } from 'react';
import type { CourseFormValues } from '../newCourseForm';

/** Element id of a form field. The hint and error ids are derived from it. */
export const fieldId = (key: keyof CourseFormValues) => `course-${key}`;

/** Attributes shared by the text, select and textarea controls: id, invalid state and the text they describe. */
export function fieldAttrs(key: keyof CourseFormValues, error: string | undefined, withHint = false) {
  const describedBy =
    [withHint ? `${fieldId(key)}-hint` : undefined, error ? `${fieldId(key)}-error` : undefined]
      .filter(Boolean)
      .join(' ') || undefined;
  return {
    id: fieldId(key),
    'aria-invalid': error ? true : undefined,
    'aria-describedby': describedBy,
    className: 'field-input',
  };
}

export function Field({
  name,
  label,
  hint,
  error,
  optional,
  children,
}: {
  name: keyof CourseFormValues;
  label: string;
  hint?: ReactNode;
  error?: string;
  optional?: boolean;
  children: ReactNode;
}) {
  return (
    <div>
      <label htmlFor={fieldId(name)} className="field-label">
        {label} {optional ? <span className="font-normal text-slate-600">(optional)</span> : null}
      </label>
      {children}
      {hint && (
        <p id={`${fieldId(name)}-hint`} className="field-hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${fieldId(name)}-error`} className="field-error">
          {error}
        </p>
      )}
    </div>
  );
}

export function ChoiceCards<T extends string>({
  name,
  legend,
  value,
  options,
  onChange,
  error,
}: {
  name: keyof CourseFormValues;
  legend: string;
  value: T;
  options: { value: T; title: string; description: string }[];
  onChange: (v: T) => void;
  error?: string;
}) {
  return (
    <fieldset aria-describedby={error ? `${fieldId(name)}-error` : undefined}>
      <legend className="field-label">{legend}</legend>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {options.map((o, i) => {
          const checked = value === o.value;
          return (
            <label
              key={o.value}
              className={[
                'flex cursor-pointer gap-3 rounded-xl border p-3 transition motion-reduce:transition-none',
                'focus-within:ring-2 focus-within:ring-focus',
                checked
                  ? 'border-field-border bg-panel shadow-glow'
                  : 'border-slate-300 bg-white hover:border-muted',
              ].join(' ')}
            >
              <input
                // The first radio carries the field id so error focus lands in the group.
                id={i === 0 ? fieldId(name) : undefined}
                type="radio"
                name={name}
                value={o.value}
                checked={checked}
                onChange={() => onChange(o.value)}
                aria-describedby={`${name}-${o.value}-desc`}
                className="mt-1 accent-accent"
              />
              <span>
                <span className="block font-semibold text-fg">{o.title}</span>
                <span id={`${name}-${o.value}-desc`} className="block text-sm text-slate-600">
                  {o.description}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      {error && (
        <p id={`${fieldId(name)}-error`} className="field-error">
          {error}
        </p>
      )}
    </fieldset>
  );
}

export function Toggle({
  name,
  label,
  description,
  checked,
  onChange,
  error,
}: {
  name: keyof CourseFormValues;
  label: string;
  description: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  error?: string;
}) {
  const descId = `${fieldId(name)}-desc`;
  return (
    <div className="space-y-2">
      <label
        htmlFor={fieldId(name)}
        className="flex cursor-pointer items-start gap-3 rounded-xl border border-slate-300 bg-white p-3 focus-within:ring-2 focus-within:ring-focus hover:border-muted"
      >
        <input
          id={fieldId(name)}
          type="checkbox"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          aria-describedby={error ? `${descId} ${fieldId(name)}-error` : descId}
          aria-invalid={error ? true : undefined}
          className="mt-1 h-4 w-4 accent-accent"
        />
        <span>
          <span className="block font-semibold text-fg">{label}</span>
          <span id={descId} className="block text-sm text-slate-600">
            {description}
          </span>
        </span>
      </label>
      {error && (
        <p id={`${fieldId(name)}-error`} className="field-error">
          {error}
        </p>
      )}
    </div>
  );
}
