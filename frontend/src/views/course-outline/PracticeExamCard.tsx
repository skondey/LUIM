import { useId } from 'react';

/** The Exam_Settings from the course detail `exam_settings` object (Req 7.3). `pass_mark` is a fraction from 0 to 1. */
export interface ExamSettings {
  question_count: number;
  pass_mark: number;
}

interface PracticeExamCardProps {
  settings: ExamSettings;
  /** Starts an Exam_Run. The caller owns the request and any error handling (Req 7.5). */
  onStart: () => void;
}

/**
 * Practice_Exam_Card on the course outline (Req 7). It shows the question count and pass mark,
 * with no time limit, and a control that starts an Exam_Run. It never shows question text, option
 * text, answers or hints (Req 7.4).
 */
export default function PracticeExamCard({ settings, onStart }: PracticeExamCardProps) {
  const headingId = useId();
  const passPercent = Math.round(settings.pass_mark * 100);

  return (
    <section aria-labelledby={headingId} className="card space-y-4">
      <p className="eyebrow">Certification</p>
      <h2 id={headingId} className="font-heading text-2xl font-semibold text-fg">
        Practice exam
      </h2>
      <dl className="grid gap-4 sm:grid-cols-2">
        <ExamFact label="Questions" value={String(settings.question_count)} />
        <ExamFact label="Pass mark" value={`${passPercent}%`} />
      </dl>
      <button type="button" onClick={onStart} className="btn-accent">
        Start practice exam
      </button>
    </section>
  );
}

function ExamFact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-line p-4">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-1 font-heading text-xl font-semibold tabular-nums text-fg">{value}</dd>
    </div>
  );
}
