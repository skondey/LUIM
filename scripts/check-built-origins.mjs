#!/usr/bin/env node
/**
 * CI check for the built frontend (Req 31.1, 31.2, 31.6; design Testing Strategy, CI wiring).
 *
 * Usage: node scripts/check-built-origins.mjs [build directory, default frontend/dist]
 * Exit 0 when every built file passes. Exit 1 and print one `FAIL` line per offender otherwise.
 * Node >= 18, ESM, no dependencies.
 *
 * Checks, over the built files:
 *  1. No resource reference in a built HTML or CSS file is an absolute `http:`, `https:` or
 *     protocol-relative (`//`) URL. Resource references are `src`, `srcset`, `poster`, and `href` on
 *     elements other than `a` and `area` (stylesheets, preloads, icons, fonts), plus CSS `url()` and
 *     `@import`. Hyperlinks and XML namespace identifiers do not count (Req 31.6).
 *  2. Every relative resource reference names a file in the build, so fonts and images load from the
 *     built assets (Req 31.1).
 *  3. No built HTML, CSS or JS file names a Google Fonts host (Req 31.2).
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, extname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

/** A reference that leaves the origin: an absolute http(s) URL or a protocol-relative URL. */
const EXTERNAL_URL = /^(?:https?:|\/\/)/i;
/** References that name no file: inline data, object URLs, mail links and same-page fragments. */
const NOT_A_FILE = /^(?:data:|blob:|mailto:|#)/i;
const GOOGLE_FONTS_HOST = /fonts\.(?:googleapis|gstatic)\.com/i;

const HTML_COMMENT = /<!--[\s\S]*?-->/g;
const HTML_TAG = /<([a-zA-Z][a-zA-Z0-9-]*)(\s[^>]*)?>/g;
const HTML_ATTRIBUTE = /\s([a-zA-Z][a-zA-Z0-9-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>=`]+)))?/g;
const RESOURCE_ATTRIBUTES = new Set(['src', 'srcset', 'poster', 'href']);
const NO_RESOURCE_HREF = new Set(['a', 'area']);

const CSS_COMMENT = /\/\*[\s\S]*?\*\//g;
const CSS_URL = /url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"'\s]*))\s*\)/gi;
const CSS_IMPORT = /@import\s+(?:"([^"]*)"|'([^']*)')/gi;

/** Replaces every character except line breaks, so line numbers stay correct after masking. */
function mask(text, pattern) {
  return text.replace(pattern, (match) => match.replace(/[^\n]/g, ' '));
}

function lineOf(text, index) {
  let line = 1;
  for (let i = 0; i < index; i++) {
    if (text.charCodeAt(i) === 10) line += 1;
  }
  return line;
}

/** Resource references in an HTML document, with the line each one is on. */
export function htmlReferences(text) {
  const masked = mask(text, HTML_COMMENT);
  const refs = [];
  for (const tag of masked.matchAll(HTML_TAG)) {
    const element = tag[1].toLowerCase();
    const line = lineOf(masked, tag.index);
    for (const attribute of (tag[2] ?? '').matchAll(HTML_ATTRIBUTE)) {
      const name = attribute[1].toLowerCase();
      if (!RESOURCE_ATTRIBUTES.has(name)) continue;
      if (name === 'href' && NO_RESOURCE_HREF.has(element)) continue;
      const value = attribute[2] ?? attribute[3] ?? attribute[4] ?? '';
      const urls =
        name === 'srcset' ? value.split(',').map((candidate) => candidate.trim().split(/\s+/)[0]) : [value.trim()];
      for (const url of urls) {
        if (url) refs.push({ line, url });
      }
    }
  }
  return refs;
}

/** Resource references in a stylesheet: `url()` and quoted `@import`, with the line each is on. */
export function cssReferences(text) {
  const masked = mask(text, CSS_COMMENT);
  const refs = [];
  for (const match of masked.matchAll(CSS_URL)) {
    const url = (match[1] ?? match[2] ?? match[3] ?? '').trim();
    if (url) refs.push({ line: lineOf(masked, match.index), url });
  }
  for (const match of masked.matchAll(CSS_IMPORT)) {
    const url = (match[1] ?? match[2] ?? '').trim();
    if (url) refs.push({ line: lineOf(masked, match.index), url });
  }
  return refs;
}

/** Google Fonts host names in a built file, one FAIL line per offending line. */
export function googleFontsProblems(file, text) {
  const problems = [];
  text.split(/\r?\n/).forEach((content, index) => {
    if (GOOGLE_FONTS_HOST.test(content)) {
      problems.push(`FAIL ${file}:${index + 1}: names a Google Fonts host (Req 31.2)`);
    }
  });
  return problems;
}

/**
 * The problems in one built HTML or CSS file. `resolves(url)` says whether a relative reference names a
 * built file. Google Fonts host names are reported for HTML and CSS too.
 */
export function problemsIn({ file, kind, text, resolves }) {
  const problems = [];
  const refs = kind === 'css' ? cssReferences(text) : htmlReferences(text);
  for (const { line, url } of refs) {
    if (url === '' || NOT_A_FILE.test(url)) continue;
    if (EXTERNAL_URL.test(url)) {
      problems.push(`FAIL ${file}:${line}: resource references external URL ${url} (Req 31.6)`);
      continue;
    }
    if (!resolves(url)) problems.push(`FAIL ${file}:${line}: resource ${url} names no built file (Req 31.1)`);
  }
  problems.push(...googleFontsProblems(file, text));
  return problems;
}

/** A resolver that maps a reference to a file under `distDir`, relative to the file that holds it. */
function resolverFor(distDir, file) {
  return (url) => {
    const path = url.split(/[?#]/, 1)[0];
    let decoded;
    try {
      decoded = decodeURIComponent(path);
    } catch {
      return false;
    }
    const target = path.startsWith('/')
      ? join(distDir, decoded)
      : join(dirname(join(distDir, file)), decoded);
    return existsSync(target) && statSync(target).isFile();
  };
}

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? walk(path) : [path];
  });
}

/**
 * Checks every built file under `distDir`. Returns the number of files scanned and the list of problems.
 * A missing directory, or one with no HTML or CSS file, is a problem: an empty build must not pass.
 */
export function checkBuild(distDir) {
  if (!existsSync(distDir) || !statSync(distDir).isDirectory()) {
    return { scanned: 0, problems: [`FAIL ${distDir}: build directory not found`] };
  }
  const files = walk(distDir)
    .map((path) => relative(distDir, path).split(sep).join('/'))
    .sort();
  const problems = [];
  let scanned = 0;
  let documents = 0;
  for (const file of files) {
    const extension = extname(file).toLowerCase();
    if (!['.html', '.htm', '.css', '.js', '.mjs'].includes(extension)) continue;
    scanned += 1;
    const text = readFileSync(join(distDir, file), 'utf8');
    if (extension === '.css' || extension === '.html' || extension === '.htm') {
      documents += 1;
      problems.push(
        ...problemsIn({
          file,
          kind: extension === '.css' ? 'css' : 'html',
          text,
          resolves: resolverFor(distDir, file),
        }),
      );
    } else {
      problems.push(...googleFontsProblems(file, text));
    }
  }
  if (documents === 0) problems.push(`FAIL ${distDir}: no built HTML or CSS files to check`);
  return { scanned, problems };
}

const isMain = process.argv[1] !== undefined && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isMain) {
  const distDir = resolve(process.argv[2] ?? join(ROOT, 'frontend', 'dist'));
  const { scanned, problems } = checkBuild(distDir);
  if (problems.length > 0) {
    console.log(problems.join('\n'));
    console.log(`check-built-origins: ${problems.length} problem(s) in ${scanned} files`);
    process.exit(1);
  }
  console.log(`check-built-origins: OK (${scanned} files)`);
}
