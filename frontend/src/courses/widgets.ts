/**
 * Interactive widget model + checkers for widgets/<id>.json (task 29.2).
 */
import { normalizeAnswer } from './quiz';

export type WidgetType =
  | 'fill_in_blank'
  | 'drag_drop'
  | 'case_brief'
  | 'document_editor'
  | 'problem'
  | 'terminal_emulator';

export interface Widget {
  id: string;
  type: WidgetType | string;
  title?: string;
  instructions?: string;
  // fill_in_blank
  text?: string;
  /** {b1: ["answer", ...]} or [{id, answers}] */
  blanks?: Record<string, string[] | string> | { id: string; answers: string[] | string }[];
  // drag_drop
  items?: { id: string; text: string }[];
  targets?: { id: string; label: string }[];
  /** itemId -> targetId */
  correct?: Record<string, string>;
  // case_brief
  fields?: { id: string; label: string }[];
  // document_editor / problem
  prompt?: string;
  min_words?: number;
  max_words?: number;
  answer?: number;
  tolerance?: number;
  unit?: string;
}

export type TextSegment = { kind: 'text'; text: string } | { kind: 'blank'; id: string };

const BLANK = /\[\[([A-Za-z0-9_-]+)\]\]/g;

/** Split "The [[b1]] is red" into text and blank segments. */
export function parseBlanks(text: string): TextSegment[] {
  const out: TextSegment[] = [];
  let last = 0;
  for (const m of text.matchAll(BLANK)) {
    const at = m.index ?? 0;
    if (at > last) out.push({ kind: 'text', text: text.slice(last, at) });
    out.push({ kind: 'blank', id: m[1] });
    last = at + m[0].length;
  }
  if (last < text.length) out.push({ kind: 'text', text: text.slice(last) });
  return out;
}

export function blankAnswers(widget: Widget): Record<string, string[]> {
  const raw = widget.blanks ?? {};
  const out: Record<string, string[]> = {};
  if (Array.isArray(raw)) {
    for (const b of raw) out[b.id] = Array.isArray(b.answers) ? b.answers : [b.answers];
  } else {
    for (const [id, a] of Object.entries(raw)) out[id] = Array.isArray(a) ? a : [a];
  }
  return out;
}

/** Per-blank correctness; blanks without a known answer are marked false. */
export function checkFillInBlank(
  text: string,
  answers: Record<string, string[]>,
  values: Record<string, string>,
): { results: Record<string, boolean>; allCorrect: boolean } {
  const results: Record<string, boolean> = {};
  for (const seg of parseBlanks(text)) {
    if (seg.kind !== 'blank') continue;
    const got = normalizeAnswer(values[seg.id] ?? '');
    results[seg.id] = got !== '' && (answers[seg.id] ?? []).some((a) => normalizeAnswer(a) === got);
  }
  const ids = Object.keys(results);
  return { results, allCorrect: ids.length > 0 && ids.every((id) => results[id]) };
}

export function checkNumeric(value: string, answer: number, tolerance = 0): boolean {
  if (!value.trim()) return false;
  const n = Number(value.replace(/,/g, ''));
  return Number.isFinite(n) && Math.abs(n - answer) <= Math.abs(tolerance) + 1e-12;
}

export function wordCount(text: string): number {
  const t = text.trim();
  return t ? t.split(/\s+/).length : 0;
}

export function checkDragDrop(correct: Record<string, string>, placed: Record<string, string | undefined>): boolean {
  const ids = Object.keys(correct);
  return ids.length > 0 && ids.every((id) => placed[id] === correct[id]);
}
