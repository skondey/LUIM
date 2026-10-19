interface ProgressBarProps {
  completed: number;
  total: number;
  label: string;
}

export default function ProgressBar({ completed, total, label }: ProgressBarProps) {
  const pct = total > 0 ? Math.round((completed / total) * 100) : 0;
  return (
    <div>
      <div className="mb-1 flex justify-between text-sm">
        <span id="progress-label" className="font-medium">
          {label}
        </span>
        <span className="tabular-nums text-slate-600">
          {completed} of {total} ({pct}%)
        </span>
      </div>
      <div
        role="progressbar"
        aria-labelledby="progress-label"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={completed}
        aria-valuetext={`${completed} of ${total} prompts recorded`}
        className="h-3 w-full overflow-hidden rounded bg-slate-200"
      >
        <div className="h-full bg-brand-navy transition-[width]" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
