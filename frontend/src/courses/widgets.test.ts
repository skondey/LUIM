import { describe, expect, it } from 'vitest';
import { blankAnswers, checkDragDrop, checkFillInBlank, checkNumeric, parseBlanks, wordCount } from './widgets';

const text = 'A [[b1]] runs an [[b2]].';

describe('fill-in-blank', () => {
  it('parses text and blank segments', () => {
    expect(parseBlanks(text)).toEqual([
      { kind: 'text', text: 'A ' },
      { kind: 'blank', id: 'b1' },
      { kind: 'text', text: ' runs an ' },
      { kind: 'blank', id: 'b2' },
      { kind: 'text', text: '.' },
    ]);
  });

  it('accepts any listed answer, case/whitespace-insensitive', () => {
    const answers = blankAnswers({ id: 'w', type: 'fill_in_blank', blanks: { b1: ['container', 'Container'], b2: 'image' } });
    const r = checkFillInBlank(text, answers, { b1: '  CONTAINER ', b2: 'image' });
    expect(r).toEqual({ results: { b1: true, b2: true }, allCorrect: true });
  });

  it('flags wrong and empty blanks', () => {
    const answers = blankAnswers({ id: 'w', type: 'fill_in_blank', blanks: [{ id: 'b1', answers: ['container'] }, { id: 'b2', answers: 'image' }] });
    const r = checkFillInBlank(text, answers, { b1: 'vm' });
    expect(r).toEqual({ results: { b1: false, b2: false }, allCorrect: false });
  });

  it('is never all-correct without blanks', () => {
    expect(checkFillInBlank('no blanks', {}, {}).allCorrect).toBe(false);
  });
});

describe('other widget checkers', () => {
  it('checks numeric answers with tolerance', () => {
    expect(checkNumeric('3.14', 3.14159, 0.01)).toBe(true);
    expect(checkNumeric('3.2', 3.14159, 0.01)).toBe(false);
    expect(checkNumeric('1,000', 1000)).toBe(true);
    expect(checkNumeric('', 0)).toBe(false);
    expect(checkNumeric('abc', 0, 1)).toBe(false);
  });

  it('counts words', () => {
    expect(wordCount('  one two\nthree  ')).toBe(3);
    expect(wordCount('   ')).toBe(0);
  });

  it('checks drag-and-drop placements', () => {
    expect(checkDragDrop({ i1: 't1', i2: 't2' }, { i1: 't1', i2: 't2' })).toBe(true);
    expect(checkDragDrop({ i1: 't1', i2: 't2' }, { i1: 't1' })).toBe(false);
  });
});
