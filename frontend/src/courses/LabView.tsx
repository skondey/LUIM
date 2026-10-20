import { Fragment, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { buildRunCommands, type DemoStatus, type Lab, type LabStarterFile } from './sandbox';
import { createZip } from './zip';

/** Render `inline code` spans from lab instructions. */
export function renderInline(text: string): ReactNode {
  return text.split(/`([^`]+)`/g).map((part, i) =>
    i % 2 === 1 ? (
      <code key={i} className="rounded bg-slate-100 px-1 font-mono text-[0.9em]">
        {part}
      </code>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function baseName(path: string): string {
  return path.split('/').pop() || 'file.txt';
}

/** Copy button with a polite status message. */
function CopyButton({ text, label }: { text: string; label: string }) {
  const [status, setStatus] = useState('');
  return (
    <span className="inline-flex items-center gap-2">
      <button
        type="button"
        className="btn-secondary px-2 py-1 text-xs"
        aria-label={label}
        onClick={() => {
          const done = () => setStatus('Copied');
          const fail = () => setStatus('Copy failed, select the text instead');
          if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(done, fail);
          else fail();
        }}
      >
        Copy
      </button>
      <span aria-live="polite" className="text-xs text-slate-600">
        {status}
      </span>
    </span>
  );
}

function StarterFiles({ lessonId, files }: { lessonId: string; files: LabStarterFile[] }) {
  const [active, setActive] = useState(0);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const baseId = useId();
  const current = files[Math.min(active, files.length - 1)];

  const focusTab = (i: number) => {
    const next = (i + files.length) % files.length;
    setActive(next);
    tabs.current[next]?.focus();
  };
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'ArrowRight') focusTab(active + 1);
    else if (e.key === 'ArrowLeft') focusTab(active - 1);
    else if (e.key === 'Home') focusTab(0);
    else if (e.key === 'End') focusTab(files.length - 1);
    else return;
    e.preventDefault();
  };
  const downloadZip = () => {
    const zip = createZip(files.map((f) => ({ path: f.path, content: f.content, executable: f.executable })));
    downloadBlob(new Blob([zip], { type: 'application/zip' }), `${lessonId || 'lab'}-starter-files.zip`);
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="font-semibold">Starter files</h4>
        <button type="button" className="btn-primary px-3 py-1.5" onClick={downloadZip}>
          Download starter files (.zip)
        </button>
      </div>
      <div role="tablist" aria-label="Starter files" className="flex flex-wrap gap-1 border-b border-slate-200" onKeyDown={onKey}>
        {files.map((f, i) => (
          <button
            key={f.path}
            ref={(el) => {
              tabs.current[i] = el;
            }}
            type="button"
            role="tab"
            id={`${baseId}-tab-${i}`}
            aria-selected={i === active}
            aria-controls={`${baseId}-panel`}
            tabIndex={i === active ? 0 : -1}
            onClick={() => setActive(i)}
            className={`rounded-t px-3 py-1.5 font-mono text-sm ${i === active ? 'bg-slate-900 text-white' : 'hover:bg-brand-surface'}`}
          >
            {f.path}
          </button>
        ))}
      </div>
      {current && (
        <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${active}`} className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <CopyButton text={current.content} label={`Copy ${current.path}`} />
            <button
              type="button"
              className="btn-secondary px-2 py-1 text-xs"
              onClick={() => downloadBlob(new Blob([current.content], { type: 'text/plain' }), baseName(current.path))}
            >
              Download file
            </button>
            {current.executable && <span className="text-xs text-slate-600">Executable</span>}
          </div>
          <pre
            tabIndex={0}
            aria-label={`Contents of ${current.path} (read-only)`}
            className="max-h-96 overflow-auto rounded bg-slate-900 p-3 text-sm text-slate-100"
          >
            <code>{current.content}</code>
          </pre>
        </div>
      )}
    </div>
  );
}

function RunLocally({ lab }: { lab: Lab }) {
  const plan = buildRunCommands(lab);
  return (
    <div className="space-y-2 rounded-md border border-brand-navy/30 bg-brand-surface p-4">
      <h4 className="font-semibold">Run it on your machine</h4>
      <p className="text-sm text-slate-700">
        Needs Docker on your computer. These commands recreate this lab locally with the same image
        {lab.requiresDind ? ' and a private Docker daemon' : ''}.
      </p>
      <ul className="list-disc space-y-0.5 pl-5 text-sm text-slate-700">
        {plan.notes.map((n) => (
          <li key={n}>{n}</li>
        ))}
      </ul>
      <ol className="space-y-3">
        {plan.steps.map((s, i) => (
          <li key={s.command}>
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
              <span>
                Step {i + 1}: {s.label}
              </span>
              <CopyButton text={s.command} label={`Copy command for step ${i + 1}`} />
            </div>
            <pre className="mt-1 overflow-x-auto rounded bg-slate-900 p-2 text-sm text-slate-100">
              <code>{s.command}</code>
            </pre>
          </li>
        ))}
      </ol>
      {plan.cleanup.length > 0 && (
        <div>
          <p className="text-sm font-medium">When you are done:</p>
          {plan.cleanup.map((s) => (
            <div key={s.command} className="mt-1">
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <span>{s.label}</span>
                <CopyButton text={s.command} label="Copy clean-up command" />
              </div>
              <pre className="mt-1 overflow-x-auto rounded bg-slate-900 p-2 text-sm text-slate-100">
                <code>{s.command}</code>
              </pre>
            </div>
          ))}
        </div>
      )}
      <p className="text-xs text-slate-600">
        Commands are for bash, zsh or PowerShell. In Windows cmd.exe replace "$PWD" with "%cd%".
      </p>
    </div>
  );
}

/** Practice lab card body for sandboxes/<lesson_id>.json. */
export default function LabView({ lab }: { lab: Lab }) {
  const comingSoonId = useId();
  return (
    <div className="space-y-5">
      <div>
        <h3 className="text-lg font-semibold">{lab.title}</h3>
        <p className="mt-1 flex flex-wrap gap-2 text-xs">
          <span className="rounded bg-slate-100 px-2 py-0.5">Environment: {lab.environment}</span>
          {lab.image && <span className="rounded bg-slate-100 px-2 py-0.5 font-mono">{lab.image}</span>}
          {lab.ttlMinutes !== undefined && <span className="rounded bg-slate-100 px-2 py-0.5">{lab.ttlMinutes} min session</span>}
        </p>
      </div>

      <div>
        <h4 className="font-semibold">Your tasks</h4>
        {lab.tasks.length === 0 ? (
          <p className="text-sm text-slate-600">Follow the README in the starter files.</p>
        ) : (
          <ol className="mt-2 list-decimal space-y-4 pl-6">
            {lab.tasks.map((t) => (
              <li key={t.id}>
                <p className="font-medium">{t.title}</p>
                {t.instruction && <p className="text-sm text-slate-800">{renderInline(t.instruction)}</p>}
                {t.checks.length > 0 && (
                  <div className="mt-1 text-sm">
                    <p className="text-slate-600">What gets checked:</p>
                    <ul className="list-disc pl-5 text-slate-700">
                      {t.checks.map((c) => (
                        <li key={c}>{renderInline(c)}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {t.hints.length > 0 && (
                  <details className="mt-1 text-sm">
                    <summary className="cursor-pointer text-brand-navy">
                      Show hints ({t.hints.length}, each one gives a little more away)
                    </summary>
                    <ol className="mt-1 list-decimal pl-5 text-slate-700">
                      {t.hints.map((h, i) => (
                        <li key={i}>{renderInline(h)}</li>
                      ))}
                    </ol>
                  </details>
                )}
              </li>
            ))}
          </ol>
        )}
        {lab.otherChecks.length > 0 && (
          <div className="mt-3 text-sm">
            <p className="text-slate-600">Also checked:</p>
            <ul className="list-disc pl-5 text-slate-700">
              {lab.otherChecks.map((c) => (
                <li key={c}>{renderInline(c)}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {lab.starterFiles.length > 0 ? (
        <StarterFiles lessonId={lab.lessonId} files={lab.starterFiles} />
      ) : (
        <p className="text-sm text-slate-600">This lab starts from an empty /workspace folder.</p>
      )}

      <RunLocally lab={lab} />

      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn-accent" disabled aria-describedby={comingSoonId}>
          Launch live sandbox (coming soon)
        </button>
        <span id={comingSoonId} className="text-sm text-slate-600">
          Hosted labs with automatic checking are on the way. Until then, run the lab locally.
        </span>
      </div>
    </div>
  );
}

/** Recording status for demos/<lesson_id>/shotlist.json. */
export function DemoStatusView({ demo }: { demo: DemoStatus }) {
  if (!demo.recorded) return <p className="text-sm text-slate-600">The demo for this lesson has not been recorded yet.</p>;
  return (
    <div className="space-y-2 text-sm">
      <p>
        <span className="rounded bg-green-100 px-2 py-0.5 font-semibold text-green-900">Demo recorded</span>
        {demo.failedSteps > 0 && (
          <span className="ml-2 text-red-800">
            {demo.failedSteps} step{demo.failedSteps === 1 ? '' : 's'} did not complete cleanly
          </span>
        )}
        {demo.reviewRequired && <span className="ml-2 font-medium text-brand-ink">Awaiting review</span>}
      </p>
      {demo.commands.length > 0 && (
        <>
          <p className="text-slate-600">Commands shown in the demo:</p>
          <ol className="list-decimal space-y-1 pl-6">
            {demo.commands.map((c, i) => (
              <li key={i}>
                <code className="rounded bg-slate-100 px-1 font-mono">{c}</code>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}
