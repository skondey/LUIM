import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SELF = fileURLToPath(import.meta.url);
/** The frontend source tree, `frontend/src`. */
const SRC = join(dirname(SELF), '..');

const CODE_FILE = /\.(?:tsx?|jsx?|mjs|cjs)$/;
/** A line that imports, re-exports or requires something, or that spans a `from` clause. */
const MODULE_LINE = /\b(?:import|require|export|from)\b/;
/** A quoted module path into the repository `assets/brand` folder, directly or through the `@brand` alias. */
const BRAND_SPECIFIER = /['"`][^'"`]*(?:assets[\\/]brand[\\/]|@brand[\\/])[^'"`]*['"`]/;

function filesUnder(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? filesUnder(path) : [path];
  });
}

describe('frontend source imports', () => {
  /** **Validates: Requirements 26.7** */
  it('imports nothing from assets/brand/, so the Logo and Brand_Mark come from the branding fields', () => {
    const files = filesUnder(SRC).filter((path) => CODE_FILE.test(path) && path !== SELF);
    // A check over a handful of files would pass for the wrong reason.
    expect(files.length).toBeGreaterThan(100);

    const offenders: string[] = [];
    for (const path of files) {
      readFileSync(path, 'utf8')
        .split(/\r?\n/)
        .forEach((line, index) => {
          if (MODULE_LINE.test(line) && BRAND_SPECIFIER.test(line)) {
            offenders.push(`${relative(SRC, path).split(sep).join('/')}:${index + 1}`);
          }
        });
    }
    expect(offenders).toEqual([]);
  });
});
