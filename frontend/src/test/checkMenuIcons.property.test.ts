import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import fc from 'fast-check';
import { afterAll, describe, expect, it } from 'vitest';

/**
 * Tests for scripts/check-menu-icons.mjs (Req 28.3, 28.4, 28.7, 33.10). Each case builds a temporary
 * repository tree and runs the checker CLI with --root, so the repository's CREDITS.json and
 * config/branding/default.json are never read or changed.
 */

const here = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(here, '..', '..', '..', 'scripts', 'check-menu-icons.mjs');
const ICON_OWNER_FILE = 'config/branding/default.json';
const LICENCE_PREFIX = 'Proprietary, owned by ';
const LICENCE_URL = /^https?:\/\/\S+$/;
const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/;
const roots: string[] = [];

afterAll(() => {
  for (const root of roots) rmSync(root, { recursive: true, force: true });
});

/** The Default_Branding icon_owner value. `undefined` means the key is absent. */
type Owner = string | undefined;

const NAVIGATION = `export const navigation = [
  {
    title: 'Main',
    items: [
      { id: 'home', label: 'Home', to: '/home' },
    ],
  },
];
`;

const REGISTRY = `import { HomeGlyph } from './glyphs/home';

export const MENU_ICONS = {
  // menu-icons:registry:start
  'home': { glyph: HomeGlyph, fill: ['colors.accent'] },
  // menu-icons:registry:end
};
`;

const GLYPH = `export function HomeGlyph() {
  return (
    <svg viewBox="0 0 24 24">
      <path d="M4 11l8-7 8 7" />
    </svg>
  );
}
`;

/** A minimal repository tree that passes every check except the credits and owner rules under test. */
function buildTree(credits: unknown, owner: Owner): string {
  const root = mkdtempSync(join(tmpdir(), 'menu-icons-'));
  roots.push(root);
  const write = (name: string, text: string) => {
    const path = join(root, name);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, text);
  };
  write('frontend/src/shell/navigation.ts', NAVIGATION);
  write('frontend/src/components/layout/menuIcons/registry.ts', REGISTRY);
  write('frontend/src/components/layout/menuIcons/glyphs/home.tsx', GLYPH);
  write('frontend/src/components/layout/menuIcons/CREDITS.json', JSON.stringify(credits, null, 2));
  write('discovery/brand_kit.json', JSON.stringify({ colors: { accent: '#' + 'edcf8b' } }));
  write(ICON_OWNER_FILE, JSON.stringify({ schema_version: 1, fields: owner === undefined ? {} : { icon_owner: owner } }));
  return root;
}

function runCheck(root: string): { status: number | null; output: string } {
  const result = spawnSync(process.execPath, [SCRIPT, '--root', root], { encoding: 'utf8' });
  return { status: result.status, output: `${result.stdout}${result.stderr}` };
}

/** The owner failure reason the checker prints, or null when icon_owner is usable (Req 28.7). */
function ownerProblem(owner: Owner): string | null {
  if (owner === undefined) return 'icon_owner is missing';
  const trimmed = owner.trim();
  if (trimmed === '') return 'icon_owner is empty or whitespace-only';
  if ([...trimmed].length > 80) return 'icon_owner is longer than 80 characters';
  if (CONTROL_CHARS.test(trimmed)) return 'icon_owner contains control characters';
  return null;
}

/** Reasons one credits entry fails, given a usable owner (Req 28.3, 28.4). Empty when the entry passes. */
function entryProblems(entry: Record<string, unknown>, owner: Owner): string[] {
  const problems: string[] = [];
  for (const field of ['icon', 'source', 'licence']) {
    const value = entry[field];
    if (typeof value !== 'string' || value.trim() === '') problems.push(`${field} missing or empty`);
  }
  const url = entry.licence_url;
  if (url !== undefined) {
    if (typeof url !== 'string') problems.push('licence_url is not a string');
    else if (url.trim() !== '' && !LICENCE_URL.test(url)) problems.push('licence_url is not an http(s) URL');
  }
  const source = entry.source;
  if (typeof source === 'string' && source.startsWith('Project-authored')) {
    if (ownerProblem(owner) !== null) {
      problems.push('owner is not usable');
    } else {
      const licence = typeof entry.licence === 'string' ? entry.licence.trim() : '';
      if (licence !== `${LICENCE_PREFIX}${(owner as string).trim()}`) problems.push('licence names another owner');
    }
  }
  return problems;
}

const PAD = fc.constantFrom('', ' ', '  ', '\t', '\n');
const CORE = fc.stringMatching(/^[A-Za-z][A-Za-z0-9 .&'-]{0,30}$/);
const validOwner = fc.tuple(PAD, CORE, PAD).map(([a, b, c]) => `${a}${b}${c}`);
const emojiOwner = fc.integer({ min: 1, max: 90 }).map((n) => '\u{1F600}'.repeat(n));
const blankOwner = fc.stringMatching(/^[ \t\n\r]{0,4}$/);
const longOwner = fc.integer({ min: 81, max: 120 }).map((n) => 'A'.repeat(n));
const controlOwner = fc
  .tuple(CORE, fc.constantFrom('\u0000', '\u0001', '\u0007', '\u001b', '\u007f', '\u0085', '\u009f'))
  .map(([core, control]) => `${core}${control}`);

const ownerArb: fc.Arbitrary<Owner> = fc.oneof(
  { weight: 6, arbitrary: validOwner },
  { weight: 2, arbitrary: emojiOwner },
  { weight: 1, arbitrary: fc.constant(undefined) },
  { weight: 1, arbitrary: blankOwner },
  { weight: 1, arbitrary: longOwner },
  { weight: 1, arbitrary: controlOwner },
);

const iconArb = fc.constantFrom<unknown>('home', 'home', '', '   ', undefined, 7);

const sourceArb = fc.oneof(
  fc.constant('Project-authored for Luim (glyphs/home.tsx)'),
  fc.stringMatching(/^[A-Za-z0-9 ()\/.-]{0,30}$/).map((s) => `Project-authored ${s}`),
  fc.constantFrom<unknown>('Third-party icon set', 'project-authored by someone', ' Project-authored for Luim', '', '  ', 12),
  fc.stringMatching(/^[A-Za-z ]{1,20}$/),
);

const validUrl = fc
  .tuple(
    fc.constantFrom('http', 'https'),
    fc.stringMatching(/^[a-z]{1,8}\.test$/),
    fc.stringMatching(/^[a-z0-9_\/-]{0,12}$/),
  )
  .map(([scheme, host, path]) => `${scheme}://${host}/${path}`);
const invalidUrl = fc.string({ minLength: 1, maxLength: 24 }).filter((s) => s.trim() !== '' && !LICENCE_URL.test(s));
const urlArb: fc.Arbitrary<unknown> = fc.oneof(
  { weight: 2, arbitrary: fc.constant(undefined) },
  { weight: 1, arbitrary: fc.constantFrom('', '   ', '\t') },
  { weight: 3, arbitrary: validUrl },
  { weight: 2, arbitrary: invalidUrl },
  { weight: 1, arbitrary: fc.constantFrom<unknown>(42, null, true, ['https://x.test']) },
);

const caseArb = fc
  .record({
    owner: ownerArb,
    icon: iconArb,
    source: sourceArb,
    mode: fc.constantFrom('exact', 'padded', 'otherOwner', 'blank', 'freeText', 'nonString'),
    free: fc.string({ maxLength: 24 }),
    url: urlArb,
  })
  .map(({ owner, icon, source, mode, free, url }) => {
    const ownerText = typeof owner === 'string' ? owner.trim() : '';
    const exact = `${LICENCE_PREFIX}${ownerText}`;
    const licence: unknown =
      mode === 'exact'
        ? exact
        : mode === 'padded'
          ? `  ${exact} \t`
          : mode === 'otherOwner'
            ? `${LICENCE_PREFIX}${ownerText}x`
            : mode === 'blank'
              ? '   '
              : mode === 'nonString'
                ? 3
                : free;
    const entry: Record<string, unknown> = { icon, source, licence };
    if (url !== undefined) entry.licence_url = url;
    return { owner, entry };
  });

// Feature: luim-rebrand-and-custom-branding, Property 37: Menu icon credits rules
// **Validates: Requirements 28.3, 28.4, 28.7**
describe('Property 37: menu icon credits rules', () => {
  it('passes a credits entry exactly when its licence_url, licence and icon_owner rules hold, and names the file and reason for a bad icon_owner', () => {
    fc.assert(
      fc.property(caseArb, ({ owner, entry }) => {
        const root = buildTree([entry], owner);
        const result = runCheck(root);
        const ownerFailure = ownerProblem(owner);
        const problems = ownerFailure === null ? entryProblems(entry, owner) : [ownerFailure];
        const expectedPass = problems.length === 0;
        const context = `owner=${JSON.stringify(owner)} entry=${JSON.stringify(entry)}\n${result.output}`;
        expect(result.status, context).toBe(expectedPass ? 0 : 1);
        if (expectedPass) expect(result.output).toContain('check-menu-icons: OK');
        if (ownerFailure !== null) {
          expect(result.output, context).toContain(ICON_OWNER_FILE);
          expect(result.output, context).toContain(ownerFailure);
        }
      }),
      { numRuns: 100 },
    );
  }, 120_000);
});

describe('Menu_Icon_Checker licence and owner fixtures (Req 28.3, 28.4, 28.7, 33.10)', () => {
  const OWNER = 'Acme Studio';
  const projectEntry = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
    icon: 'home',
    source: 'Project-authored for Luim (glyphs/home.tsx)',
    licence: `${LICENCE_PREFIX}${OWNER}`,
    ...extra,
  });

  it.each([
    ['absent', {}],
    ['an empty string', { licence_url: '' }],
    ['whitespace only', { licence_url: '  ' }],
    ['an https link', { licence_url: 'https://example.test/licence' }],
  ])('passes a credits entry whose licence_url is %s', (_label, extra) => {
    const result = runCheck(buildTree([projectEntry(extra)], OWNER));
    expect(result.status, result.output).toBe(0);
  });

  it.each([
    ['a non-http scheme', 'ftp://example.test/licence'],
    ['a bare host', 'example.test/licence'],
    ['an https prefix with no host', 'https://'],
    ['a number', 42],
  ])('fails a licence_url that is %s', (_label, url) => {
    const result = runCheck(buildTree([projectEntry({ licence_url: url })], OWNER));
    expect(result.status).toBe(1);
    expect(result.output).toContain('licence_url');
  });

  it('fails an entry that names an owner other than the Icon_Owner, reporting both names', () => {
    const result = runCheck(buildTree([projectEntry({ licence: `${LICENCE_PREFIX}Someone Else` })], OWNER));
    expect(result.status).toBe(1);
    expect(result.output).toContain('"Someone Else"');
    expect(result.output).toContain(`"${OWNER}"`);
  });

  it('compares the Icon_Owner after trimming surrounding whitespace', () => {
    const result = runCheck(buildTree([projectEntry()], `  ${OWNER}\t`));
    expect(result.status, result.output).toBe(0);
  });

  it('fails an empty Icon_Owner and names the data file and the reason', () => {
    const result = runCheck(buildTree([projectEntry({ licence: LICENCE_PREFIX })], '   '));
    expect(result.status).toBe(1);
    expect(result.output).toContain(`${ICON_OWNER_FILE}: icon_owner is empty or whitespace-only`);
  });

  it('fails when icon_owner is missing from the data file', () => {
    const result = runCheck(buildTree([projectEntry()], undefined));
    expect(result.status).toBe(1);
    expect(result.output).toContain(`${ICON_OWNER_FILE}: icon_owner is missing`);
  });

  it('accepts an Icon_Owner of 80 code points and rejects one of 81', () => {
    const eighty = '\u{1F600}'.repeat(80);
    const eightyOne = '\u{1F600}'.repeat(81);
    expect(runCheck(buildTree([projectEntry({ licence: `${LICENCE_PREFIX}${eighty}` })], eighty)).status).toBe(0);
    const tooLong = runCheck(buildTree([projectEntry({ licence: `${LICENCE_PREFIX}${eightyOne}` })], eightyOne));
    expect(tooLong.status).toBe(1);
    expect(tooLong.output).toContain('icon_owner is longer than 80 characters');
  });

  it('fails an Icon_Owner that contains a control character', () => {
    const owner = `${OWNER}\u0007`;
    const result = runCheck(buildTree([projectEntry({ licence: `${LICENCE_PREFIX}${owner}` })], owner));
    expect(result.status).toBe(1);
    expect(result.output).toContain('icon_owner contains control characters');
  });
});
