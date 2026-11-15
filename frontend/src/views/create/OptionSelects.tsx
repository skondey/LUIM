import { LENGTH_OPTIONS, LEVEL_OPTIONS, STYLE_OPTIONS, type Choice, type LearningChoices } from './options';

/** The level, length and learning style selects. Home and Create both use these (Req 9.3, 11.2 to 11.4). */
export default function OptionSelects({
  idPrefix,
  value,
  onChange,
}: {
  idPrefix: string;
  value: LearningChoices;
  onChange: (next: LearningChoices) => void;
}) {
  const select = (
    key: keyof LearningChoices,
    label: string,
    options: readonly Choice[],
  ) => (
    <div>
      <label htmlFor={`${idPrefix}-${key}`} className="field-label">
        {label}
      </label>
      <select
        id={`${idPrefix}-${key}`}
        className="field-input"
        value={value[key]}
        onChange={(event) => onChange({ ...value, [key]: event.target.value })}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );

  return (
    <div className="grid gap-4 tablet:grid-cols-3">
      {select('level', 'Learning level', LEVEL_OPTIONS)}
      {select('length', 'Course length', LENGTH_OPTIONS)}
      {select('style', 'Learning style', STYLE_OPTIONS)}
    </div>
  );
}
