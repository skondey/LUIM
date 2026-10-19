import { useMemo, useState } from 'react';
import {
  blankAnswers,
  checkDragDrop,
  checkFillInBlank,
  checkNumeric,
  parseBlanks,
  wordCount,
  type Widget,
} from './widgets';

const DEFAULT_BRIEF_FIELDS = [
  { id: 'facts', label: 'Facts' },
  { id: 'issue', label: 'Issue' },
  { id: 'rule', label: 'Rule' },
  { id: 'analysis', label: 'Analysis' },
  { id: 'conclusion', label: 'Conclusion' },
];

function Feedback({ ok, text }: { ok: boolean | null; text?: string }) {
  return (
    <p aria-live="polite" className={`text-sm font-medium ${ok ? 'text-green-800' : 'text-red-800'}`}>
      {ok === null ? '' : (text ?? (ok ? 'Correct.' : 'Not quite, try again.'))}
    </p>
  );
}

export default function WidgetView({ widget }: { widget: Widget }) {
  return (
    <section aria-labelledby={`w-${widget.id}`} className="space-y-3">
      <h3 id={`w-${widget.id}`} className="text-lg font-semibold">
        {widget.title ?? widget.id}
      </h3>
      {widget.instructions && <p className="text-sm text-slate-700">{widget.instructions}</p>}
      <WidgetBody widget={widget} />
    </section>
  );
}

function WidgetBody({ widget }: { widget: Widget }) {
  switch (widget.type) {
    case 'fill_in_blank':
      return <FillInBlank widget={widget} />;
    case 'drag_drop':
      return <DragDrop widget={widget} />;
    case 'case_brief':
      return <CaseBrief widget={widget} />;
    case 'document_editor':
      return <DocumentEditor widget={widget} />;
    case 'problem':
      return <Problem widget={widget} />;
    case 'terminal_emulator':
      return (
        <div role="note" className="rounded-md bg-slate-900 p-4 font-mono text-sm text-slate-100">
          <p>$ _</p>
          <p className="mt-2 text-slate-300">
            Terminal lab: the live sandbox connection is pending. Commands cannot be run here yet.
          </p>
        </div>
      );
    default:
      return <p className="text-sm">Unsupported widget type: {String(widget.type)}</p>;
  }
}

function FillInBlank({ widget }: { widget: Widget }) {
  const text = widget.text ?? '';
  const segments = useMemo(() => parseBlanks(text), [text]);
  const answers = useMemo(() => blankAnswers(widget), [widget]);
  const [values, setValues] = useState<Record<string, string>>({});
  const [result, setResult] = useState<ReturnType<typeof checkFillInBlank> | null>(null);
  let n = 0;
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        setResult(checkFillInBlank(text, answers, values));
      }}
    >
      <p className="leading-loose">
        {segments.map((s, i) => {
          if (s.kind === 'text') return <span key={i}>{s.text}</span>;
          n += 1;
          const ok = result?.results[s.id];
          return (
            <input
              key={i}
              aria-label={`Blank ${n}`}
              aria-invalid={result ? !ok : undefined}
              className={`mx-1 inline-block w-36 rounded border px-2 py-1 ${result ? (ok ? 'border-green-700' : 'border-red-700') : 'border-slate-400'}`}
              value={values[s.id] ?? ''}
              onChange={(e) => {
                setValues((v) => ({ ...v, [s.id]: e.target.value }));
                setResult(null);
              }}
            />
          );
        })}
      </p>
      <button type="submit" className="btn-primary">
        Check
      </button>
      <Feedback ok={result ? result.allCorrect : null} />
    </form>
  );
}

function DragDrop({ widget }: { widget: Widget }) {
  const items = widget.items ?? [];
  const targets = widget.targets ?? [];
  const [placed, setPlaced] = useState<Record<string, string | undefined>>({});
  const [ok, setOk] = useState<boolean | null>(null);
  const place = (itemId: string, targetId: string | undefined) => {
    setPlaced((p) => ({ ...p, [itemId]: targetId }));
    setOk(null);
  };
  const unplaced = items.filter((i) => !placed[i.id]);

  const chip = (item: { id: string; text: string }) => (
    <li
      key={item.id}
      draggable
      onDragStart={(e) => e.dataTransfer.setData('text/plain', item.id)}
      className="rounded border border-slate-300 bg-white px-3 py-2"
    >
      <span className="font-medium">{item.text}</span>
      {/* Keyboard / screen-reader alternative to dragging. */}
      <span className="mt-1 flex flex-wrap gap-1" role="group" aria-label={`Place "${item.text}"`}>
        {targets.map((t) => (
          <button
            key={t.id}
            type="button"
            className="btn-secondary px-2 py-0.5 text-xs"
            aria-pressed={placed[item.id] === t.id}
            onClick={() => place(item.id, t.id)}
          >
            {t.label}
          </button>
        ))}
        {placed[item.id] && (
          <button type="button" className="btn-secondary px-2 py-0.5 text-xs" onClick={() => place(item.id, undefined)}>
            Remove
          </button>
        )}
      </span>
    </li>
  );

  return (
    <div className="space-y-3">
      <p className="field-hint">Drag items onto a box, or use the buttons under each item.</p>
      <ul className="grid gap-2 sm:grid-cols-2" aria-label="Unplaced items">
        {unplaced.map(chip)}
      </ul>
      <div className="grid gap-3 sm:grid-cols-2">
        {targets.map((t) => (
          <div
            key={t.id}
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              const id = e.dataTransfer.getData('text/plain');
              if (id) place(id, t.id);
            }}
            className="min-h-[6rem] rounded-md border-2 border-dashed border-brand-navy/40 bg-brand-surface p-3"
          >
            <h4 className="mb-2 text-sm font-semibold text-brand-navy">{t.label}</h4>
            <ul className="space-y-2">{items.filter((i) => placed[i.id] === t.id).map(chip)}</ul>
          </div>
        ))}
      </div>
      <button type="button" className="btn-primary" onClick={() => setOk(checkDragDrop(widget.correct ?? {}, placed))}>
        Check
      </button>
      <Feedback ok={ok} />
    </div>
  );
}

function CaseBrief({ widget }: { widget: Widget }) {
  const fields = widget.fields?.length ? widget.fields : DEFAULT_BRIEF_FIELDS;
  const [values, setValues] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        setSaved(true);
      }}
    >
      {fields.map((f) => (
        <div key={f.id}>
          <label htmlFor={`${widget.id}-${f.id}`} className="field-label">
            {f.label}
          </label>
          <textarea
            id={`${widget.id}-${f.id}`}
            rows={3}
            className="field-input"
            value={values[f.id] ?? ''}
            onChange={(e) => {
              setValues((v) => ({ ...v, [f.id]: e.target.value }));
              setSaved(false);
            }}
          />
        </div>
      ))}
      <button type="submit" className="btn-primary">
        Review brief
      </button>
      <p aria-live="polite" className="text-sm">
        {saved && `${fields.filter((f) => (values[f.id] ?? '').trim()).length} of ${fields.length} sections completed (kept in this page only).`}
      </p>
    </form>
  );
}

function DocumentEditor({ widget }: { widget: Widget }) {
  const [text, setText] = useState('');
  const count = wordCount(text);
  const { min_words: min, max_words: max } = widget;
  const out = (min !== undefined && count < min) || (max !== undefined && count > max);
  const id = `${widget.id}-doc`;
  return (
    <div className="space-y-2">
      {widget.prompt && <p>{widget.prompt}</p>}
      <label htmlFor={id} className="field-label">
        Your draft
      </label>
      <textarea id={id} rows={10} className="field-input" value={text} onChange={(e) => setText(e.target.value)} aria-describedby={`${id}-count`} />
      <p id={`${id}-count`} aria-live="polite" className={`text-sm ${out ? 'text-red-800' : 'text-slate-600'}`}>
        {count} words
        {min !== undefined || max !== undefined ? ` (target ${min ?? 0}–${max ?? '∞'})` : ''}
      </p>
    </div>
  );
}

function Problem({ widget }: { widget: Widget }) {
  const [value, setValue] = useState('');
  const [ok, setOk] = useState<boolean | null>(null);
  const id = `${widget.id}-answer`;
  return (
    <form
      className="space-y-2"
      onSubmit={(e) => {
        e.preventDefault();
        setOk(widget.answer === undefined ? false : checkNumeric(value, widget.answer, widget.tolerance ?? 0));
      }}
    >
      {widget.prompt && <p>{widget.prompt}</p>}
      <label htmlFor={id} className="field-label">
        Answer{widget.unit ? ` (${widget.unit})` : ''}
      </label>
      <input
        id={id}
        inputMode="decimal"
        className="field-input max-w-xs"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          setOk(null);
        }}
      />
      <button type="submit" className="btn-primary">
        Check
      </button>
      <Feedback ok={ok} />
    </form>
  );
}
