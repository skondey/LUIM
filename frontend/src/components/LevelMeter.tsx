interface LevelMeterProps {
  /** 0..100 */
  percent: number;
  db: number;
  clipping: boolean;
  label?: string;
}

function barColor(percent: number, clipping: boolean): string {
  if (clipping || percent >= 95) return 'bg-red-600';
  if (percent >= 80) return 'bg-brand-gold';
  return 'bg-emerald-600';
}

/** Horizontal VU bar exposed to assistive tech as an ARIA meter. */
export default function LevelMeter({ percent, db, clipping, label = 'Microphone input level' }: LevelMeterProps) {
  const value = Math.round(Math.min(100, Math.max(0, percent)));
  const dbText = db <= -99 ? 'silent' : `${Math.round(db)} dBFS`;
  return (
    <div>
      <div className="mb-1 flex justify-between text-sm">
        <span id="level-meter-label" className="font-medium">
          {label}
        </span>
        <span className="tabular-nums text-slate-600" aria-hidden="true">
          {dbText}
        </span>
      </div>
      <div
        role="meter"
        aria-labelledby="level-meter-label"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={value}
        aria-valuetext={`${value} percent, ${dbText}${clipping ? ', clipping' : ''}`}
        className="relative h-4 w-full overflow-hidden rounded bg-slate-200"
      >
        <div
          className={`h-full transition-[width] duration-75 ${barColor(value, clipping)}`}
          style={{ width: `${value}%` }}
        />
        {/* Target zone marker: speech peaks should land around here. */}
        <div className="absolute inset-y-0 left-[80%] w-px bg-slate-500" aria-hidden="true" />
      </div>
    </div>
  );
}
