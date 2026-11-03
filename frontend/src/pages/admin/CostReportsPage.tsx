import { useEffect, useState } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import {
  adminErrorMessage,
  downloadCostReport,
  getCostReport,
  listCostReportMonths,
  type CostReport,
} from './adminApi';

/**
 * Admin_Console monthly cost reports (Req 28.8): LLM, voice and Assistant spend in
 * USD by source, totals, and Program_Builder runs whose Credit debits differ from
 * their recorded cost. The CSV is fetched with the bearer token and saved locally.
 */

const SOURCE_LABELS: Readonly<Record<string, string>> = {
  program_builder: 'Program_Builder',
  catalogue: 'Catalogue',
  assistant: 'Assistant',
};

const th = 'py-2 pr-4';
const td = 'py-2 pr-4';

export default function CostReportsPage() {
  const [months, setMonths] = useState<string[] | null>(null);
  const [available, setAvailable] = useState(true);
  const [month, setMonth] = useState<string | null>(null);
  const [report, setReport] = useState<CostReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    let live = true;
    listCostReportMonths()
      .then((r) => {
        if (!live) return;
        setMonths(r.months);
        setAvailable(r.available);
      })
      .catch((err) => live && setError(adminErrorMessage(err)));
    return () => {
      live = false;
    };
  }, []);

  async function open(m: string) {
    setMonth(m);
    setReport(null);
    setReportError(null);
    try {
      setReport(await getCostReport(m));
    } catch (err) {
      setReportError(adminErrorMessage(err));
    }
  }

  async function onDownload() {
    if (!month) return;
    setDownloading(true);
    setReportError(null);
    try {
      await downloadCostReport(month);
    } catch (err) {
      setReportError(adminErrorMessage(err));
    } finally {
      setDownloading(false);
    }
  }

  const mismatched = report?.reconciliation?.runs.filter((r) => r.mismatch) ?? [];

  return (
    <section aria-labelledby="admin-cost-reports-heading">
      <PageHero
        headingId="admin-cost-reports-heading"
        eyebrow="Admin_Console"
        title="Cost reports"
        lead="Monthly spend by source, produced within 3 days of each month's end, with Credit reconciliation."
      />
      <div className="space-y-6">
        <div className="card space-y-3">
          <h2 className="section-title">Months</h2>
          {error && (
            <div role="alert">
              <SafeText as="p" className="text-sm text-red-700" text={error} />
            </div>
          )}
          {months === null && !error && <p className="text-sm text-slate-700">Loading…</p>}
          {months && !available && <p className="text-sm text-slate-700">Cost reports are not available yet.</p>}
          {months && available && months.length === 0 && <p className="text-sm text-slate-700">No reports have been produced yet.</p>}
          {months && months.length > 0 && (
            <ul aria-label="Report months" className="flex flex-wrap gap-2">
              {months.map((m) => (
                <li key={m}>
                  <button
                    type="button"
                    className={m === month ? 'btn-primary' : 'btn-secondary'}
                    aria-pressed={m === month}
                    onClick={() => void open(m)}
                  >
                    <SafeText text={m} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {month && (
          <section aria-labelledby="admin-cost-report-heading" className="card space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 id="admin-cost-report-heading" className="section-title">
                <SafeText text={`Report for ${month}`} />
              </h2>
              <button type="button" className="btn-secondary" onClick={onDownload} disabled={downloading}>
                {downloading ? 'Downloading…' : 'Download CSV'}
              </button>
            </div>
            {reportError && (
              <div role="alert">
                <SafeText as="p" className="text-sm text-red-700" text={reportError} />
              </div>
            )}
            {!report && !reportError && <p className="text-sm text-slate-700">Loading…</p>}
            {report && (
              <>
                <div className="overflow-x-auto">
                  <table className="min-w-full text-left text-sm">
                    <caption className="sr-only">Spend by source in USD</caption>
                    <thead>
                      <tr className="border-b border-slate-300">
                        <th scope="col" className={th}>Source</th>
                        <th scope="col" className={th}>Runs</th>
                        <th scope="col" className={th}>LLM (USD)</th>
                        <th scope="col" className={th}>Voice (USD)</th>
                        <th scope="col" className={th}>Total (USD)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {report.lines.map((l) => (
                        <tr key={l.source} className="border-b border-slate-200">
                          <th scope="row" className={`${td} font-normal`}><SafeText text={SOURCE_LABELS[l.source] ?? l.source} /></th>
                          <td className={td}>{l.runs ?? '—'}</td>
                          <td className={`${td} font-mono`}><SafeText text={l.llm_usd} /></td>
                          <td className={`${td} font-mono`}><SafeText text={l.voice_usd} /></td>
                          <td className={`${td} font-mono`}><SafeText text={l.total_usd} /></td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr className="font-semibold">
                        <th scope="row" className={th}>Total</th>
                        <td className={td} />
                        <td className={`${td} font-mono`}><SafeText text={report.totals.llm_usd} /></td>
                        <td className={`${td} font-mono`}><SafeText text={report.totals.voice_usd} /></td>
                        <td className={`${td} font-mono`}><SafeText text={report.totals.total_usd} /></td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
                <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                  {report.metered_generation_usd !== undefined && (
                    <div>
                      <dt className="inline text-slate-700">Metered Program_Builder spend: </dt>
                      <dd className="inline font-mono"><SafeText text={`${report.metered_generation_usd} USD`} /></dd>
                    </div>
                  )}
                  {report.usd_per_credit !== undefined && (
                    <div>
                      <dt className="inline text-slate-700">USD per Credit: </dt>
                      <dd className="inline font-mono"><SafeText text={report.usd_per_credit} /></dd>
                    </div>
                  )}
                  {report.generated_at && (
                    <div>
                      <dt className="inline text-slate-700">Generated: </dt>
                      <dd className="inline"><SafeText text={report.generated_at} /></dd>
                    </div>
                  )}
                </dl>

                <h3 className="font-semibold text-brand-ink">Reconciliation</h3>
                <p className="text-sm text-slate-800">
                  {report.reconciliation.checked} Program_Builder runs checked; {report.reconciliation.mismatches} mismatched.
                </p>
                {mismatched.length > 0 && (
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-left text-sm">
                      <caption className="sr-only">Runs whose debited Credits differ from their cost</caption>
                      <thead>
                        <tr className="border-b border-slate-300">
                          <th scope="col" className={th}>Run id</th>
                          <th scope="col" className={th}>Billing state</th>
                          <th scope="col" className={th}>Cost (USD)</th>
                          <th scope="col" className={th}>Expected Credits</th>
                          <th scope="col" className={th}>Debited Credits</th>
                          <th scope="col" className={th}>Difference</th>
                        </tr>
                      </thead>
                      <tbody>
                        {mismatched.map((r) => (
                          <tr key={r.run_id} className="border-b border-slate-200">
                            <td className={`${td} font-mono`}><SafeText text={r.run_id} /></td>
                            <td className={td}><SafeText text={r.billing_state ?? '—'} /></td>
                            <td className={`${td} font-mono`}><SafeText text={r.cost_usd} /></td>
                            <td className={td}>{r.expected_credits}</td>
                            <td className={td}>{r.debited_credits}</td>
                            <td className={`${td} font-semibold text-red-700`}>{r.difference > 0 ? `+${r.difference}` : r.difference}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </section>
        )}
      </div>
    </section>
  );
}
