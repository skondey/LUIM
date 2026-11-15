// Feature: luim-rebrand-and-custom-branding, Property 18: Display name upload decision
// **Validates: Requirements 6.7**
// Feature: luim-rebrand-and-custom-branding, Property 27: Display name derivation, initials and greeting
// **Validates: Requirements 9.1, 18.9, 20.3, 20.4**
import { render } from '@testing-library/react';
import fc from 'fast-check';
import { createElement, createRef } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getDisplayName } from '../profile/preferences';
import { prefKey } from '../storage/keys';
import Header from './Header';
import { resolveDisplayName, initials } from './identity';
import ProfileButton from './ProfileButton';
import { ShellContext, type ShellValue } from './shellContext';

const RUNS = { numRuns: 100 };

/**
 * The upload rule written from the spec, not from the implementation: NFC, then trim, then 1 to 80
 * code points, then no control characters. Returns the value that must be sent, or null.
 */
function expectedUpload(raw: string | null): string | null {
  if (raw === null) return null;
  const trimmed = raw.normalize('NFC').trim();
  const codePoints = Array.from(trimmed).length;
  if (codePoints < 1 || codePoints > 80) return null;
  return /[\u0000-\u001f\u007f-\u009f]/.test(trimmed) ? null : trimmed;
}

/**
 * Initials from the first two whitespace-separated words, read one code point at a time. Written
 * apart from the implementation's split-based version, so the two can disagree.
 */
function expectedInitials(name: string): string {
  const words: string[] = [];
  let current: string | null = null;
  for (const ch of name) {
    if (/\s/.test(ch)) {
      if (current !== null) words.push(current);
      current = null;
    } else {
      current = (current ?? '') + ch;
    }
  }
  if (current !== null) words.push(current);
  return words
    .slice(0, 2)
    .map((word) => String.fromCodePoint(word.codePointAt(0) as number).toUpperCase())
    .join('');
}

// ---------------------------------------------------------------------------------------------
// Generators
// ---------------------------------------------------------------------------------------------

/** Pieces that mix plain text, composed and decomposed accents, emoji and the edge cases of the rule. */
const RAW_NAME_PIECES = ['a', 'Z', 'é', 'e\u0301', 'ß', '😀', '1', '.', '-', ' ', '\t', '\n', '\u00a0', '\u0007', '\u009f', '\u200b'];

/** A value as it could sit in localStorage: valid, invalid, empty, or straddling the 80 code point limit. */
const rawNameArb: fc.Arbitrary<string> = fc.oneof(
  { weight: 4, arbitrary: fc.array(fc.constantFrom(...RAW_NAME_PIECES), { maxLength: 30 }).map((p) => p.join('')) },
  { weight: 1, arbitrary: fc.fullUnicodeString({ maxLength: 40 }) },
  { weight: 1, arbitrary: fc.integer({ min: 76, max: 84 }).map((n) => 'x'.repeat(n)) },
  { weight: 1, arbitrary: fc.integer({ min: 76, max: 84 }).map((n) => '😀'.repeat(n)) },
  { weight: 1, arbitrary: fc.integer({ min: 0, max: 4 }).map((n) => ' '.repeat(n)) },
);

/** One word: no whitespace and no control characters, so word boundaries are known to the generator. */
const WORD_PIECES = ['a', 'B', 'z', 'é', 'e\u0301', 'ß', 'ǆ', '😀', '1', '-', '.', '_', 'Ω'];
const wordArb = (maxLength: number): fc.Arbitrary<string> =>
  fc.array(fc.constantFrom(...WORD_PIECES), { minLength: 1, maxLength }).map((pieces) => pieces.join(''));

function joinWords(words: string[], separators: string[]): string {
  return words.map((word, i) => (i === 0 ? word : separators[i - 1] + word)).join('');
}

/** A stored Display_Name as the server keeps it: trimmed, no control characters, at most 80 code points. */
const storedNameArb: fc.Arbitrary<string> = fc
  .tuple(
    fc.array(wordArb(15), { minLength: 1, maxLength: 4 }),
    fc.array(fc.constantFrom(' ', '  ', '\u00a0'), { minLength: 3, maxLength: 3 }),
  )
  .map(([words, separators]) => joinWords(words, separators));

/** The local part of an email. It can run past 80 code points, so the cut is exercised. */
const localPartArb: fc.Arbitrary<string> = fc
  .tuple(
    fc.array(wordArb(20), { minLength: 1, maxLength: 12 }),
    fc.array(fc.constantFrom(' ', '  ', '\t', '\n'), { minLength: 11, maxLength: 11 }),
  )
  .map(([words, separators]) => joinWords(words, separators));

// ---------------------------------------------------------------------------------------------
// Property 18: Display name upload decision
// ---------------------------------------------------------------------------------------------

const POOL = ['user-1', 'user-2', 'user-3'] as const;

interface UserSetup {
  storedOnServer: boolean;
  local: string | null;
}

const userSetupArb: fc.Arbitrary<UserSetup> = fc.record({
  storedOnServer: fc.boolean(),
  local: fc.option(rawNameArb, { nil: null }),
});

const uploadRunArb = fc.record({
  users: fc.tuple(userSetupArb, userSetupArb, userSetupArb),
  anonLocal: fc.option(rawNameArb, { nil: null }),
  starts: fc.array(fc.constantFrom(...POOL), { minLength: 1, maxLength: 8 }),
});

describe('Property 18: Display name upload decision', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('sends a save only when the server holds no name, the local value is valid, and no upload started for that user in this page load', async () => {
    await fc.assert(
      fc.asyncProperty(uploadRunArb, async (run) => {
        window.localStorage.clear();
        // A fresh module instance is a fresh page load: the once-per-load guard starts empty.
        vi.resetModules();
        const { startDisplayNameSync } = await import('./displayNameSync');

        const setup = new Map<string, UserSetup>(POOL.map((id, i) => [id, run.users[i]]));
        for (const [id, user] of setup) {
          if (user.local !== null) window.localStorage.setItem(prefKey('display_name', id), user.local);
        }
        if (run.anonLocal !== null) window.localStorage.setItem(prefKey('display_name', null), run.anonLocal);

        const started = new Set<string>();
        for (const id of run.starts) {
          const user = setup.get(id);
          if (user === undefined) throw new Error(`no setup for ${id}`);
          const put = vi.fn(async (name: string) => name);
          // The same read path as DashboardShell: the value under this user's own key only.
          const pending = startDisplayNameSync({
            userId: id,
            storedOnServer: user.storedOnServer,
            localName: getDisplayName(id),
            put,
          });

          const expected = user.storedOnServer || started.has(id) ? null : expectedUpload(user.local);
          if (expected === null) {
            expect(pending).toBeNull();
            expect(put).not.toHaveBeenCalled();
          } else {
            started.add(id);
            expect(put).toHaveBeenCalledTimes(1);
            expect(put).toHaveBeenCalledWith(expected);
            await expect(pending).resolves.toEqual({ ok: true, name: expected });
          }
        }
      }),
      RUNS,
    );
  }, 60_000);
});

// ---------------------------------------------------------------------------------------------
// Property 27: Display name derivation, initials and greeting
// ---------------------------------------------------------------------------------------------

const identityArb = fc.record({
  local: localPartArb,
  domain: fc.constantFrom('example.com', 'learn.test'),
  serverName: fc.option(storedNameArb, { nil: null }),
});

describe('Property 27: Display name derivation and initials', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('shows the stored name or else the email local part cut to 80 code points, with the same initials in Header and Profile_Button', () => {
    fc.assert(
      fc.property(identityArb, ({ local, domain, serverName }) => {
        const email = `${local}@${domain}`;
        const storedBefore = window.localStorage.length;

        // No browser value is involved: the derivation of Property 27 is the stored name or the email.
        const displayed = resolveDisplayName({
          serverName,
          stored: serverName !== null,
          localName: null,
          email,
        });
        const expectedName = serverName ?? Array.from(local).slice(0, 80).join('');
        expect(displayed).toBe(expectedName);
        // The derived value is never written to browser storage.
        expect(window.localStorage.length).toBe(storedBefore);

        const shell: ShellValue = {
          status: 'ready',
          email,
          displayName: displayed,
          displayNameStored: serverName !== null,
          environment: null,
          allowed: [],
          latestRunId: null,
        };
        const view = render(
          createElement(
            ShellContext.Provider,
            { value: shell },
            createElement(
              MemoryRouter,
              null,
              createElement(Header, {
                menuOpen: false,
                menuToggleRef: createRef<HTMLButtonElement>(),
                onToggleMenu: () => undefined,
              }),
              createElement(ProfileButton, { collapsed: false }),
            ),
          ),
        );
        try {
          const expectedInitialsText = expectedInitials(expectedName);
          expect(initials(displayed)).toBe(expectedInitialsText);

          const avatars = Array.from(view.container.querySelectorAll('span.bg-accent-gradient')).map(
            (el) => el.textContent,
          );
          expect(avatars).toEqual([expectedInitialsText, expectedInitialsText]);

          const profile = view.container.querySelector('a[href="/settings"]');
          expect(profile?.textContent).toContain(expectedName);
        } finally {
          view.unmount();
        }
      }),
      RUNS,
    );
  });
});
