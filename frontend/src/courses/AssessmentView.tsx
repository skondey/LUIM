import type { Assessment } from './assessment';

/** Season project / capstone brief with tasks, deliverables and the marking rubric. */
export default function AssessmentView({ assessment }: { assessment: Assessment }) {
  const a = assessment;
  return (
    <div className="space-y-4">
      <h3 className="text-lg font-semibold">{a.title}</h3>
      {a.brief && <p className="text-slate-700">{a.brief}</p>}

      {a.tasks.length > 0 && (
        <div>
          <h4 className="font-semibold">Tasks</h4>
          <ol className="mt-1 list-decimal space-y-2 pl-6">
            {a.tasks.map((t) => (
              <li key={t.id}>
                <p className="font-medium">{t.title}</p>
                {t.description && <p className="text-sm text-slate-700">{t.description}</p>}
              </li>
            ))}
          </ol>
        </div>
      )}

      {a.deliverables.length > 0 && (
        <div>
          <h4 className="font-semibold">What to hand in</h4>
          <ul className="mt-1 list-disc space-y-1 pl-6 text-sm text-slate-700">
            {a.deliverables.map((d) => (
              <li key={d}>{d}</li>
            ))}
          </ul>
        </div>
      )}

      {a.rubric.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold text-brand-navy">
            Marking rubric{a.totalPoints > 0 ? ` (${a.totalPoints} points)` : ''}
          </summary>
          <table className="mt-2 w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200">
                <th scope="col" className="py-1 pr-3 font-semibold">
                  Criterion
                </th>
                <th scope="col" className="py-1 text-right font-semibold">
                  Points
                </th>
              </tr>
            </thead>
            <tbody>
              {a.rubric.map((r, i) => (
                <tr key={i} className="border-b border-slate-100 align-top">
                  <td className="py-1 pr-3">{r.criterion}</td>
                  <td className="py-1 text-right">{r.points ?? '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}
