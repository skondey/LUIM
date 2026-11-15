import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import fc from 'fast-check';
import { afterAll, describe, expect, it } from 'vitest';

/**
 * Tests for scripts/check-built-origins.mjs (Req 31.1, 31.2, 31.6). The script runs as a CLI on temporary
 * build directories, so the test covers the same code path as the CI step.
 */

const here = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(here, '..', '..', '..', 'scripts', 'check-built-origins.mjs');
const roots: string[] = [];

afterAll(() => {
  for (const root of roots) rmSync(root, { recursive: true, force: true });
});

function buildDir(files: Record<string, string>): string {
  const root = mkdtempSync(join(tmpdir(), 'built-origins-'));
  roots.push(root);
  for (const [name, text] of Object.entries(files)) {
    const path = join(root, name);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, text);
  }
  return root;
}

function runCheck(dir: string): { status: number | null; output: string } {
  const result = spawnSync(process.execPath, [SCRIPT, dir], { encoding: 'utf8' });
  return { status: result.status, output: `${result.stdout}${result.stderr}` };
}

const BUILT_CSS = '@font-face{font-family:"DM Sans";src:url(/assets/dm.ttf) format("truetype")}';

/** A build whose only references are to files it contains. */
function cleanBuild(): Record<string, string> {
  return {
    'index.html':
      '<!doctype html><html><head><script type="module" crossorigin src="/assets/app.js"></script>' +
      '<link rel="stylesheet" crossorigin href="/assets/app.css"></head><body><a href="https://example.test/docs">Docs</a>' +
      '<svg xmlns="http://www.w3.org/2000/svg"></svg></body></html>',
    'assets/app.js': 'console.log(1);',
    'assets/app.css': BUILT_CSS,
    'assets/dm.ttf': 'font',
  };
}

describe('check-built-origins CLI', () => {
  it('passes a build whose references all name built files', () => {
    const result = runCheck(buildDir(cleanBuild()));
    expect(result.status, result.output).toBe(0);
    expect(result.output).toContain('check-built-origins: OK');
  });

  it('reports the file and URL of an absolute image reference', () => {
    const files = { ...cleanBuild(), 'index.html': '<img src="https://cdn.example.test/logo.png" alt="">' };
    const result = runCheck(buildDir(files));
    expect(result.status).toBe(1);
    expect(result.output).toContain('index.html:1');
    expect(result.output).toContain('https://cdn.example.test/logo.png');
  });

  it('reports a protocol-relative stylesheet url() inside a built CSS file', () => {
    const files = { ...cleanBuild(), 'assets/app.css': '.hero{background:url(//cdn.example.test/bg.png)}' };
    const result = runCheck(buildDir(files));
    expect(result.status).toBe(1);
    expect(result.output).toContain('assets/app.css:1');
    expect(result.output).toContain('//cdn.example.test/bg.png');
  });

  it('reports a Google Fonts host named in a built file', () => {
    const files = { ...cleanBuild(), 'assets/app.css': '@import "https://fonts.googleapis.com/css2?family=Inter";' };
    const result = runCheck(buildDir(files));
    expect(result.status).toBe(1);
    expect(result.output).toContain('Google Fonts host');
  });

  it('reports a relative reference that names no built file', () => {
    const files = { ...cleanBuild(), 'index.html': '<img src="/assets/missing.png" alt="">' };
    const result = runCheck(buildDir(files));
    expect(result.status).toBe(1);
    expect(result.output).toContain('names no built file');
  });

  it('fails an empty build directory', () => {
    const result = runCheck(buildDir({ 'assets/app.js': 'console.log(1);' }));
    expect(result.status).toBe(1);
    expect(result.output).toContain('no built HTML or CSS files');
  });
});

// Feature: luim-rebrand-and-custom-branding, Property 38: Built-file origin scan
// **Validates: Requirements 31.6**
describe('Property 38: built-file origin scan', () => {
  const EXTERNAL_PREFIX = fc.constantFrom('https://', 'http://', '//');
  const EXTERNAL_PATH = fc.stringMatching(/^[a-z][a-z0-9]{0,7}\.test\/[a-z0-9]{1,8}\.(?:css|js|png|woff2)$/);
  const externalUrl = fc.tuple(EXTERNAL_PREFIX, EXTERNAL_PATH).map(([prefix, path]) => `${prefix}${path}`);

  /** Positions where a reference is a resource (fails) or where it is not (passes). */
  const POSITIONS = [
    'script-src',
    'img-src',
    'stylesheet-href',
    'css-url',
    'css-import',
    'anchor-href',
    'svg-namespace',
  ] as const;
  type Position = (typeof POSITIONS)[number];
  const RESOURCE_POSITIONS: readonly Position[] = ['script-src', 'img-src', 'stylesheet-href', 'css-url', 'css-import'];

  function documentFor(position: Position, url: string): { file: string; text: string } {
    switch (position) {
      case 'script-src':
        return { file: 'index.html', text: `<!doctype html><html><head><script type="module" src="${url}"></script></head></html>` };
      case 'img-src':
        return { file: 'index.html', text: `<!doctype html><html><body><img src="${url}" alt=""></body></html>` };
      case 'stylesheet-href':
        return { file: 'index.html', text: `<!doctype html><html><head><link rel="stylesheet" href="${url}"></head></html>` };
      case 'css-url':
        return { file: 'assets/site.css', text: `.hero{background:url("${url}")}` };
      case 'css-import':
        return { file: 'assets/site.css', text: `@import "${url}";` };
      case 'anchor-href':
        return { file: 'index.html', text: `<!doctype html><html><body><a href="${url}">Docs</a></body></html>` };
      case 'svg-namespace':
        return { file: 'index.html', text: `<!doctype html><html><body><svg xmlns="${url}"></svg></body></html>` };
    }
  }

  it('fails exactly when an external URL is a resource reference, and reports the file and URL', () => {
    fc.assert(
      fc.property(fc.constantFrom(...POSITIONS), externalUrl, (position, url) => {
        const { file, text } = documentFor(position, url);
        const dir = buildDir({ [file]: text });
        const result = runCheck(dir);
        if (RESOURCE_POSITIONS.includes(position)) {
          expect(result.status, `${position} ${url}\n${result.output}`).toBe(1);
          expect(result.output).toContain(file);
          expect(result.output).toContain(url);
        } else {
          expect(result.status, `${position} ${url}\n${result.output}`).toBe(0);
        }
      }),
      { numRuns: 100 },
    );
  }, 120_000);
});
