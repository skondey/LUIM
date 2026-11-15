/**
 * Stylesheet contracts for the self-hosted fonts and the LUIM stylesheet (design Part F, "Fonts";
 * Req 7.5, 29.6, 29.7, 31.1, 31.2). The tests read the files from disk, so they check the real
 * sheets the build ships.
 */
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = join(here, '..', '..');
const repoRoot = join(frontendRoot, '..');
const read = (path: string) => readFileSync(path, 'utf8');

interface FaceFile {
  file: string;
  style: string;
  weight: [number, number];
}

interface Family {
  family: string;
  system: boolean;
  files?: FaceFile[];
}

const manifest = JSON.parse(read(join(repoRoot, 'assets', 'fonts', 'fonts.json'))) as { families: Family[] };
const fontsCss = read(join(here, 'fonts.css'));
const luimCss = read(join(here, 'luim.css'));

/** Every declaration block of `css` as `{ selector, body }`, with comments removed. */
function rules(css: string): Array<{ selector: string; body: string }> {
  const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const out: Array<{ selector: string; body: string }> = [];
  const pattern = /([^{}]+)\{([^{}]*)\}/g;
  for (const match of stripped.matchAll(pattern)) {
    out.push({ selector: match[1].trim(), body: match[2] });
  }
  return out;
}

function declarations(body: string): Array<[string, string]> {
  return body
    .split(';')
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      const index = part.indexOf(':');
      return [part.slice(0, index).trim(), part.slice(index + 1).trim().replace(/\s*!important$/, '')];
    });
}

describe('fonts.css', () => {
  const faces = [...fontsCss.matchAll(/@font-face\s*\{([^}]*)\}/g)].map((match) => match[1]);

  it('declares one @font-face per manifest file, with the manifest weight range and style', () => {
    const expected = manifest.families
      .filter((family) => !family.system)
      .flatMap((family) =>
        (family.files ?? []).map((file) => ({ family: family.family, ...file })),
      );
    expect(faces).toHaveLength(expected.length);
    for (const entry of expected) {
      const face = faces.find((body) => body.includes(`'${entry.family}'`) && body.includes(entry.file));
      expect(face, `${entry.family} ${entry.file}`).toBeDefined();
      expect(face).toContain(`font-style: ${entry.style};`);
      expect(face).toContain(`font-weight: ${entry.weight[0]} ${entry.weight[1]};`);
    }
  });

  it('points every url() at a file that exists in assets/fonts and uses font-display swap', () => {
    for (const body of faces) {
      const url = /url\('([^']+)'\)/.exec(body)?.[1];
      expect(url).toBeDefined();
      expect(existsSync(join(here, url as string))).toBe(true);
      expect(body).toContain('font-display: swap;');
    }
  });

  it('loads nothing from a third-party host, and the page no longer links Google Fonts', () => {
    expect(fontsCss).not.toMatch(/googleapis|gstatic|@import/);
    expect(read(join(frontendRoot, 'index.html'))).not.toMatch(/fonts\.googleapis|fonts\.gstatic/);
    expect(read(join(here, '..', 'index.css'))).not.toMatch(/fonts\.googleapis|@import/);
  });

  it('has no @font-face for the system fonts Georgia and Arial', () => {
    for (const family of manifest.families.filter((entry) => entry.system)) {
      expect(fontsCss).not.toContain(`'${family.family}'`);
    }
  });
});

describe('luim.css', () => {
  const colourProperty = /(^|-)(color|background|border|outline|fill|stroke)$|^background$/;

  it('takes every colour from a --luim-* token, with no colour literal', () => {
    expect(luimCss).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/);
    for (const rule of rules(luimCss)) {
      for (const [property, value] of declarations(rule.body)) {
        if (!colourProperty.test(property) || value === 'none' || value === 'transparent') continue;
        expect(value, `${rule.selector} ${property}`).toContain('var(--luim-');
      }
    }
  });

  it('sets every font-size in rem and never below 0.75rem', () => {
    const sizes = rules(luimCss).flatMap((rule) =>
      declarations(rule.body).filter(([property]) => property === 'font-size'),
    );
    expect(sizes.length).toBeGreaterThan(0);
    for (const [, value] of sizes) {
      const match = /^(\d*\.?\d+)rem$/.exec(value);
      expect(match, value).not.toBeNull();
      expect(Number(match?.[1])).toBeGreaterThanOrEqual(0.75);
    }
  });

  it('removes transitions and animations under prefers-reduced-motion: reduce', () => {
    const block = /@media \(prefers-reduced-motion: reduce\)\s*\{([\s\S]*?)\n\}/.exec(luimCss);
    expect(block).not.toBeNull();
    const props = rules(block?.[1] ?? '').flatMap((rule) => declarations(rule.body));
    expect(props).toContainEqual(['animation', 'none']);
    expect(props).toContainEqual(['transition', 'none']);
  });
});
