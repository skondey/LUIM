#!/usr/bin/env node
/**
 * CI check for the LUIM token migration (design Part F, "Tailwind"; Req 21.10, 31.3, 31.8).
 *
 * Usage: node scripts/check-tailwind-legacy.mjs [--root <repo root>]
 * Exit 0 when frontend/src is clean; exit 1 and print one `FAIL` line per offender otherwise.
 * Node >= 18, ESM, no dependencies.
 *
 * Checks, over every .ts, .tsx, .js, .jsx, .mjs, .cjs and .css file under frontend/src:
 *  1. No legacy brand-* utility remains: the palette names (navy, gold, surface, ink, bronze, blue,
 *     night, deep) or the gradient names (shell, hero, accent, dots) with a `brand-` prefix. Every
 *     colour must come from a `--luim-*` token through the semantic Tailwind colours.
 *  2. No colour literal (`#rgb`, `#rrggbb`, `#rrggbbaa`, or `rgb()`/`hsl()` with numbers) outside
 *     the token files. Token files are src/branding/ (the TypeScript ports and the Default_Branding
 *     loader) and src/styles/ (the @font-face sheet and the LUIM stylesheet).
 *
 * Literal exceptions are listed in LITERAL_EXCEPTIONS with a reason. A new exception needs a review.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const argRoot = process.argv.indexOf('--root');
const ROOT = argRoot !== -1 && process.argv[argRoot + 1]
  ? process.argv[argRoot + 1]
  : join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(ROOT, 'frontend', 'src');

const SCANNED_EXTENSIONS = /\.(?:tsx?|jsx?|mjs|cjs|css)$/;
const TOKEN_DIRS = ['frontend/src/branding/', 'frontend/src/styles/'];

/** Files that keep a literal colour for a functional reason, not a brand reason. */
const LITERAL_EXCEPTIONS = new Map([
  [
    'frontend/src/components/SignatureField.tsx',
    'signature ink and paper: a signature must stay dark on white whatever the branding',
  ],
  [
    'frontend/src/pages/account/MfaEnrolPage.tsx',
    'QR code colours: scanners need black on white',
  ],
]);

const LEGACY_BRAND = /(?<![A-Za-z0-9_])brand-(?:navy|gold|surface|ink|bronze|blue|night|deep|shell|hero|accent|dots)(?![A-Za-z0-9_-])/;
const HEX_LITERAL = /#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})(?![0-9A-Za-z_-])/;
const FUNCTION_LITERAL = /\b(?:rgba?|hsla?)\(\s*\d/;

const failures = [];
let scanned = 0;

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

const rel = (path) => relative(ROOT, path).split(sep).join('/');

function isTokenFile(path) {
  return TOKEN_DIRS.some((dir) => rel(path).startsWith(dir));
}

function checkFile(path) {
  const name = rel(path);
  const lines = readFileSync(path, 'utf8').split(/\r?\n/);
  const literalsAllowed = isTokenFile(path) || LITERAL_EXCEPTIONS.has(name);
  lines.forEach((line, index) => {
    const where = `${name}:${index + 1}`;
    const legacy = LEGACY_BRAND.exec(line);
    if (legacy) {
      failures.push(`FAIL ${where}: legacy brand utility "${legacy[0]}" (use a --luim-* semantic colour)`);
    }
    if (!literalsAllowed && (HEX_LITERAL.test(line) || FUNCTION_LITERAL.test(line))) {
      failures.push(`FAIL ${where}: colour literal outside the token files: ${line.trim().slice(0, 120)}`);
    }
  });
}

for (const path of walk(SRC).filter((p) => SCANNED_EXTENSIONS.test(p))) {
  scanned += 1;
  checkFile(path);
}

if (failures.length > 0) {
  console.log(failures.join('\n'));
  console.log(`check-tailwind-legacy: ${failures.length} failure(s) in ${scanned} files`);
  process.exit(1);
}
console.log(`check-tailwind-legacy: OK (${scanned} files, ${LITERAL_EXCEPTIONS.size} literal exception(s))`);
