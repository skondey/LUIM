'use strict';
/**
 * LUIM Phase 0 brand discovery (Requirement 25).
 *
 * Renders a site with headless Chromium (Playwright), extracts brand evidence
 * (logo, colors, fonts, tone evidence, programs) from the REAL rendered page and
 * prints {"brand": ..., "programs": ...} as JSON on stdout. Status lines go to stderr.
 *
 * Nothing is invented: every value comes from the rendered DOM / computed styles,
 * and carries evidence. If the site is blocked, login-gated, empty or parked the
 * status says so and role fields stay null.
 *
 * Usage: node discovery/discover_brand.js <url> [--headed] [--timeout <ms>]
 * The URL is the first argument and has no default. Exit codes: 0 = ok or --help,
 * 2 = usage error (missing or invalid URL) or login_required/blocked/empty/parked_or_placeholder,
 * 1 = error
 */

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

// Playwright is required in main(), after the arguments are checked, so a usage error never loads it.
let chromium;

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------
const ROOT = path.resolve(__dirname, '..');
const DISCOVERY_DIR = __dirname;
const OUT_DIR = path.join(DISCOVERY_DIR, 'output');
const LOGO_DIR = path.join(OUT_DIR, 'logo');

const DEFAULT_TIMEOUT = 45000;
const RUNTIME_CAP_MS = 180000; // hard cap for the whole run
const SAFETY_MARGIN_MS = 15000; // time reserved for writing outputs
const MAX_LOGO_DOWNLOADS = 6;
const MAX_SUBPAGES = 5;
const MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024;

// Program/course/service pattern (word-start anchored so "subclass" etc. don't match).
const PROGRAM_PATTERN =
  '\\b(program|course|training|class|service|certif|curricul|academ|learn|workshop|bootcamp)';
const PROGRAM_RX = new RegExp(PROGRAM_PATTERN, 'i');

const CHALLENGE_PHRASES = [
  'verify you are human',
  'are you a robot',
  'checking your browser',
  'captcha',
  'cloudflare',
  'attention required',
  'just a moment',
  'access denied',
];
const PARKED_PHRASES = [
  'this domain is for sale',
  'domain is for sale',
  'buy this domain',
  'domain parking',
  'parked free',
  'parked domain',
  'website coming soon',
  'site is under construction',
  'website is under construction',
  'under construction',
  'coming soon',
  'launching soon',
];

// ---------------------------------------------------------------------------
// Small Node-side utilities
// ---------------------------------------------------------------------------
const rel = (p) => (p ? path.relative(ROOT, p).split(path.sep).join('/') : null);
const errMsg = (e) => String((e && e.message) || e).split('\n')[0].slice(0, 500);
const isTimeout = (e) => !!e && (e.name === 'TimeoutError' || /timeout/i.test(String(e.message)));
const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');
const truncateUrl = (u) => (u.startsWith('data:') ? `${u.slice(0, 80)}...` : u.slice(0, 2000));
const sameSite = (a, b) => {
  try {
    const h = (u) => new URL(u).hostname.replace(/^www\./i, '').toLowerCase();
    return h(a) === h(b);
  } catch (e) {
    return false;
  }
};

function printUsage() {
  console.log('Usage: node discovery/discover_brand.js <url> [--headed] [--timeout <ms>]');
  console.log('  url        absolute http(s) URL to render (required, first argument)');
  console.log('  --headed   show the browser window');
  console.log(`  --timeout  navigation timeout in ms (default ${DEFAULT_TIMEOUT})`);
}

/** Returns the href of an absolute http(s) URL, or throws. */
function parseUrl(raw) {
  let u;
  if (/[\s\u0000-\u001f]/.test(raw)) throw new Error('URL must be an absolute http(s) URL');
  try {
    u = new URL(raw);
  } catch (e) {
    throw new Error('URL must be an absolute http(s) URL');
  }
  if (!/^https?:$/.test(u.protocol)) throw new Error('URL must be an absolute http(s) URL');
  return u.href;
}

/** The URL is taken only from the first argument. Options may follow it. */
function parseArgs(argv) {
  const opts = { url: null, headed: false, timeout: DEFAULT_TIMEOUT, help: false };
  const [first, ...rest] = argv;
  if (first === undefined) throw new Error('a URL is required');
  if (first === '--help' || first === '-h') {
    opts.help = true;
    return opts;
  }
  opts.url = parseUrl(first);
  for (let i = 0; i < rest.length; i++) {
    const a = rest[i];
    if (a === '--headed') opts.headed = true;
    else if (a === '--help' || a === '-h') opts.help = true;
    else if (a === '--timeout' || a.startsWith('--timeout=')) {
      const raw = a.includes('=') ? a.split('=')[1] : rest[++i];
      const v = Number(raw);
      if (!Number.isFinite(v) || v <= 0) throw new Error('--timeout expects a positive number of milliseconds');
      opts.timeout = Math.round(v);
    } else throw new Error(`Unknown argument ${a}`);
  }
  return opts;
}

function parseHex(hex) {
  const m = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(hex || '');
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255, a: m[2] ? parseInt(m[2], 16) / 255 : 1 };
}

function hsl({ r, g, b }) {
  const R = r / 255, G = g / 255, B = b / 255;
  const max = Math.max(R, G, B), min = Math.min(R, G, B);
  const l = (max + min) / 2;
  const d = max - min;
  const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
  return { s, l };
}

/** Near-white, near-black, grey or mostly transparent colors are "neutral". */
function isNeutral(hex) {
  const c = parseHex(hex);
  if (!c || c.a < 0.9) return true;
  const { s, l } = hsl(c);
  return l > 0.94 || l < 0.08 || s < 0.15;
}

function colorDistance(a, b) {
  const x = parseHex(a), y = parseHex(b);
  if (!x || !y) return Infinity;
  return Math.sqrt((x.r - y.r) ** 2 + (x.g - y.g) ** 2 + (x.b - y.b) ** 2);
}

function parseStack(stack) {
  return String(stack || '')
    .split(',')
    .map((f) => f.trim().replace(/^["']|["']$/g, ''))
    .filter(Boolean);
}

// ---------------------------------------------------------------------------
// In-page helpers (installed on window.__ddi for every page we visit)
// ---------------------------------------------------------------------------
async function installHelpers(page) {
  await page.evaluate(() => {
    if (window.__ddi) return;
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const H = {};
    H.clean = (s, max) => {
      const t = (s == null ? '' : String(s)).replace(/\s+/g, ' ').trim();
      return max && t.length > max ? t.slice(0, max) : t;
    };
    H.abs = (u) => {
      if (!u) return null;
      try {
        return new URL(u, location.href).href;
      } catch (e) {
        return null;
      }
    };
    H.isVisible = (el) => {
      if (!el || !el.getBoundingClientRect) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) return false;
      const s = getComputedStyle(el);
      return s.display !== 'none' && s.visibility !== 'hidden' && s.visibility !== 'collapse' &&
        parseFloat(s.opacity || '1') > 0.01;
    };
    // Rasterise any CSS color onto a 1x1 canvas => exact sRGB(A), whatever the input syntax.
    H.toRgba = (str) => {
      if (!str) return null;
      str = String(str).trim();
      if (!str || /var\(/i.test(str) || /^(none|inherit|initial|unset|revert|currentcolor)$/i.test(str)) return null;
      if (!(window.CSS && CSS.supports && CSS.supports('color', str))) return null;
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = '#000';
      ctx.fillStyle = str;
      ctx.fillRect(0, 0, 1, 1);
      const d = ctx.getImageData(0, 0, 1, 1).data;
      return { r: d[0], g: d[1], b: d[2], a: Math.round((d[3] / 255) * 1000) / 1000 };
    };
    H.hex = (c) =>
      '#' + [c.r, c.g, c.b].map((x) => x.toString(16).padStart(2, '0')).join('') +
      (c.a < 1 ? Math.round(c.a * 255).toString(16).padStart(2, '0') : '');
    H.colorHex = (str) => {
      const c = H.toRgba(str);
      return c && c.a > 0 ? H.hex(c) : null;
    };
    H.where = (el) => {
      if (el.closest('footer, [role=contentinfo]')) return 'footer';
      if (el.closest('header, nav, [role=banner], [role=navigation]')) return 'header';
      return 'other';
    };
    H.desc = (el) => {
      if (!el || !el.localName) return null;
      let s = el.localName;
      if (el.id) s += '#' + el.id;
      const cls = (el.getAttribute('class') || '').trim().split(/\s+/).filter(Boolean).slice(0, 2);
      if (cls.length) s += '.' + cls.join('.');
      return s.slice(0, 80);
    };
    window.__ddi = H;
  });
}

// ---------------------------------------------------------------------------
// Page settling / blocker detection
// ---------------------------------------------------------------------------
async function navigate(page, url, timeout, state, label) {
  try {
    return { response: await page.goto(url, { waitUntil: 'networkidle', timeout }) };
  } catch (e) {
    if (!isTimeout(e)) return { response: null, error: e };
    state.errors.push({ step: `${label}:goto`, message: 'networkidle not reached; fell back to load + 5s' });
    try {
      const response = await page.goto(url, { waitUntil: 'load', timeout });
      await page.waitForTimeout(5000);
      return { response };
    } catch (e2) {
      if (!isTimeout(e2)) return { response: null, error: e2 };
      state.errors.push({ step: `${label}:goto`, message: 'load event not reached; using whatever rendered' });
      return { response: null, timedOut: true };
    }
  }
}

async function settle(page, textWaitMs, state, label) {
  try {
    await page.waitForFunction(
      () => document.body && document.body.innerText && document.body.innerText.trim().length > 200,
      null,
      { timeout: textWaitMs }
    );
  } catch (e) {
    state.errors.push({ step: `${label}:wait_text`, message: 'body text stayed <= 200 chars during wait' });
  }
  try {
    await page.evaluate(async () => {
      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
      const stepPx = Math.max(200, Math.floor(window.innerHeight * 0.8));
      let y = 0;
      for (let i = 0; i < 60; i++) {
        y += stepPx;
        window.scrollTo(0, y);
        await sleep(250);
        if (y >= document.documentElement.scrollHeight) break;
      }
      window.scrollTo(0, 0);
      await sleep(500);
    });
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
  } catch (e) {
    state.errors.push({ step: `${label}:scroll`, message: errMsg(e) });
  }
}

async function probePage(page) {
  return page.evaluate(() => {
    const text = (document.body && document.body.innerText) || '';
    const vis = (el) => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
    };
    const pw = [...document.querySelectorAll('input[type=password]')].filter(vis);
    let coverage = 0;
    for (const p of pw) {
      const box = (p.closest('form') || p.parentElement || p).getBoundingClientRect();
      coverage = Math.max(coverage, (box.width * box.height) / (window.innerWidth * window.innerHeight));
    }
    return {
      textLength: text.trim().length,
      textLower: text.slice(0, 6000).toLowerCase(),
      title: document.title || '',
      passwordInputs: pw.length,
      passwordCoverage: Math.round(coverage * 100) / 100,
    };
  });
}

/** Returns [status, detail]. Never guesses past a blocker. */
function classify(nav, probe) {
  if (nav.error) return ['error', `Navigation failed: ${errMsg(nav.error)}`];
  if (!probe) return ['error', 'Could not inspect the rendered page'];
  const httpStatus = nav.response ? nav.response.status() : null;
  if (httpStatus === 401 || httpStatus === 407) return ['login_required', `HTTP ${httpStatus}`];
  if (httpStatus && httpStatus >= 400) return ['blocked', `HTTP ${httpStatus}`];

  const title = probe.title.toLowerCase();
  const shortPage = probe.textLength < 3000;
  for (const p of CHALLENGE_PHRASES) {
    if (title.includes(p) || (shortPage && probe.textLower.includes(p))) {
      return ['blocked', `Bot/challenge page detected (matched "${p}")`];
    }
  }
  if (probe.passwordInputs > 0 && (probe.textLength < 1500 || probe.passwordCoverage > 0.25)) {
    return ['login_required', `Visible password field covering the page (coverage ${probe.passwordCoverage})`];
  }
  const tinyPage = probe.textLength < 1500;
  for (const p of PARKED_PHRASES) {
    if (title.includes(p) || (tinyPage && probe.textLower.includes(p))) {
      return ['parked_or_placeholder', `Parked/placeholder page detected (matched "${p}")`];
    }
  }
  if (probe.textLength < 200) return ['empty', `Only ${probe.textLength} characters of visible text rendered`];
  return ['ok', `Rendered ${probe.textLength} characters of visible text${httpStatus ? `, HTTP ${httpStatus}` : ''}`];
}

// ---------------------------------------------------------------------------
// Extraction: logos
// ---------------------------------------------------------------------------
async function extractLogos(page) {
  return page.evaluate(() => {
    const H = window.__ddi;
    const out = [];
    const markup = {};
    const hint = (s) => /logo/i.test(s || '');
    const extOf = (url) => {
      if (!url) return null;
      if (url.startsWith('data:')) {
        const m = /^data:image\/([a-z0-9.+-]+)/i.exec(url);
        return m ? m[1].toLowerCase().replace('svg+xml', 'svg').replace('jpeg', 'jpg') : null;
      }
      try {
        const m = /\.([a-z0-9]{2,5})$/i.exec(new URL(url).pathname);
        return m ? m[1].toLowerCase() : null;
      } catch (e) {
        return null;
      }
    };
    const host = (u) => u.hostname.replace(/^www\./i, '');
    const isHomeLink = (a) => {
      if (!a) return false;
      if (a.getAttribute('href') === '/') return true;
      try {
        const u = new URL(a.href);
        return host(u) === host(location) && (u.pathname === '/' || u.pathname === '');
      } catch (e) {
        return false;
      }
    };

    // 1. DOM elements
    const SEL = [
      'header img', 'header svg', 'nav img', 'nav svg', '[role=banner] img', '[role=banner] svg',
      '[class*="logo" i] img', '[class*="logo" i] svg', '[id*="logo" i] img', '[id*="logo" i] svg',
      'a[href="/"] img', 'a[href="/"] svg', 'picture img',
      'img[alt*="logo" i]', 'img[src*="logo" i]', 'img[class*="logo" i]', 'svg[class*="logo" i]',
      '[class*="logo" i]', '[id*="logo" i]',
    ].join(',');
    const targets = [];
    const seen = new Set();
    for (const el of document.querySelectorAll(SEL)) {
      let t = null;
      if (el.localName === 'img') t = el;
      else if (el.localName === 'svg') t = el.ownerSVGElement ? null : el;
      else if (el.namespaceURI === 'http://www.w3.org/1999/xhtml') {
        const bg = getComputedStyle(el).backgroundImage;
        if (bg && /url\(/.test(bg)) t = el;
      }
      if (t && !seen.has(t)) {
        seen.add(t);
        targets.push(t);
      }
      if (targets.length >= 40) break;
    }

    let idx = 0;
    for (const el of targets) {
      const r = el.getBoundingClientRect();
      const visible = H.isVisible(el);
      const loc = H.where(el);
      const a = el.closest('a');
      const cls = `${el.getAttribute('class') || ''} ${el.id || ''}`;
      const evidence = [];
      let kind, src = null, alt = null, type = null;
      let natural = { width: null, height: null };
      if (loc === 'header') evidence.push('inside header/nav');
      if (loc === 'footer') evidence.push('inside footer');

      if (el.localName === 'img') {
        kind = 'img';
        src = H.abs(el.currentSrc || el.getAttribute('src'));
        alt = el.getAttribute('alt');
        natural = { width: el.naturalWidth || null, height: el.naturalHeight || null };
        type = extOf(src);
        if (hint(alt)) evidence.push('alt contains "logo"');
        if (hint(el.getAttribute('src'))) evidence.push('src contains "logo"');
      } else if (el.localName === 'svg') {
        kind = 'svg_inline';
        type = 'svg';
        const titleEl = el.querySelector('title');
        alt = el.getAttribute('aria-label') || (titleEl && H.clean(titleEl.textContent)) || null;
        const vb = el.viewBox && el.viewBox.baseVal;
        if (vb && vb.width) natural = { width: Math.round(vb.width), height: Math.round(vb.height) };
        let svg = el.outerHTML;
        if (/currentColor/i.test(svg)) {
          const c = H.colorHex(getComputedStyle(el).color);
          if (c) {
            svg = svg.replace(/currentColor/gi, c.slice(0, 7));
            evidence.push(`currentColor resolved to computed color ${c.slice(0, 7)} when saving`);
          }
        }
        if (el.querySelector('use')) evidence.push('contains <use> reference; saved SVG may be incomplete');
        markup[idx] = svg.slice(0, 2000000);
      } else {
        kind = 'css_background';
        const m = /url\(["']?(.*?)["']?\)/.exec(getComputedStyle(el).backgroundImage);
        src = H.abs(m && m[1]);
        type = extOf(src);
        alt = el.getAttribute('aria-label') || el.getAttribute('title') || H.clean(el.textContent, 100) || null;
        evidence.push('CSS background-image');
      }
      if (hint(cls)) evidence.push('class/id contains "logo"');
      else if (el.closest('[class*="logo" i], [id*="logo" i]')) evidence.push('ancestor class/id contains "logo"');
      const home = isHomeLink(a);
      if (home) evidence.push('inside link to home page');
      const inButton = el.localName === 'svg' && !!el.closest('button');
      if (inButton) evidence.push('inside <button> (likely an icon)');

      let score = 0;
      if (loc === 'header') score += 40;
      if (loc === 'footer') score -= 15;
      if (evidence.some((e) => e.includes('"logo"'))) score += 30;
      if (home) score += 20;
      if (r.top + window.scrollY < 200) score += 10;
      if (r.width >= 60) score += 10;
      if (r.width < 20 || r.height < 12) score -= 30;
      if (!visible) score -= 25;
      if (inButton) score -= 40;

      el.setAttribute('data-ddi-logo-idx', String(idx));
      out.push({
        dom_index: idx, kind, src, alt: alt || null, type, location: loc, visible,
        natural, rendered: { width: Math.round(r.width), height: Math.round(r.height) },
        page_y: Math.round(r.top + window.scrollY), element: H.desc(el), evidence, score,
      });
      idx++;
    }

    // 2. <link rel=icon|apple-touch-icon|mask-icon>
    for (const l of document.querySelectorAll('link[rel]')) {
      const relv = (l.getAttribute('rel') || '').toLowerCase();
      if (!/(^|\s)(icon|shortcut icon|apple-touch-icon(-precomposed)?|mask-icon)(\s|$)/.test(relv)) continue;
      const src = H.abs(l.getAttribute('href'));
      if (!src) continue;
      const score = relv.includes('apple-touch-icon') ? 8 : relv.includes('mask-icon') ? 6 : 5;
      out.push({
        dom_index: null, kind: 'icon_link', rel: relv, sizes: l.getAttribute('sizes') || null, src, alt: null,
        type: extOf(src) || (l.getAttribute('type') || null), location: 'head', visible: false,
        natural: { width: null, height: null }, rendered: { width: null, height: null },
        evidence: [`<link rel="${relv}">`], score,
      });
    }

    // 3. og:image
    const meta = (p) => {
      const m = document.querySelector(`meta[property="${p}"], meta[name="${p}"]`);
      return m ? m.getAttribute('content') : null;
    };
    for (const p of ['og:image', 'og:image:secure_url']) {
      const src = H.abs(meta(p));
      if (src) {
        out.push({
          dom_index: null, kind: 'og_image', src, alt: meta('og:image:alt'), type: extOf(src), location: 'head',
          visible: false, natural: { width: null, height: null }, rendered: { width: null, height: null },
          evidence: [`<meta property="${p}">`], score: 3,
        });
      }
    }

    // 4. JSON-LD Organization.logo / name
    const orgs = [];
    const walk = (o, depth) => {
      if (!o || depth > 6 || typeof o !== 'object') return;
      if (Array.isArray(o)) return o.forEach((x) => walk(x, depth + 1));
      const t = [].concat(o['@type'] || []).join(',');
      if (/Organization|LocalBusiness|Corporation|School|WebSite/i.test(t)) {
        const logo = typeof o.logo === 'string' ? o.logo : o.logo && (o.logo.url || o.logo.contentUrl);
        orgs.push({ type: t, name: typeof o.name === 'string' ? o.name : null, logo: H.abs(logo || null) });
      }
      for (const k of Object.keys(o)) if (o[k] && typeof o[k] === 'object') walk(o[k], depth + 1);
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        walk(JSON.parse(s.textContent), 0);
      } catch (e) { /* invalid JSON-LD is ignored */ }
    }
    for (const o of orgs) {
      if (!o.logo) continue;
      out.push({
        dom_index: null, kind: 'jsonld', src: o.logo, alt: o.name, type: extOf(o.logo), location: 'head',
        visible: false, natural: { width: null, height: null }, rendered: { width: null, height: null },
        evidence: [`JSON-LD ${o.type}.logo`], score: 25,
      });
    }
    return { candidates: out, markup, jsonld_orgs: orgs };
  });
}

function rankLogos(raw) {
  const byKey = new Map();
  for (const c of raw.candidates) {
    const key = c.src || `inline-svg-${c.dom_index}`;
    const prev = byKey.get(key);
    if (!prev) byKey.set(key, { ...c, evidence: [...c.evidence] });
    else {
      for (const e of c.evidence) if (!prev.evidence.includes(e)) prev.evidence.push(e);
      if (c.score > prev.score) Object.assign(prev, { ...c, evidence: prev.evidence });
    }
  }
  return [...byKey.values()].sort((a, b) => b.score - a.score);
}

const MIME_EXT = {
  'image/svg+xml': 'svg', 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif',
  'image/x-icon': 'ico', 'image/vnd.microsoft.icon': 'ico', 'image/avif': 'avif',
};

async function fetchBinary(context, url, timeout) {
  if (url.startsWith('data:')) {
    const m = /^data:([^;,]*)((?:;[^;,]*)*?),([\s\S]*)$/.exec(url);
    if (!m) throw new Error('Unparseable data: URL');
    const isB64 = /;base64/i.test(m[2]);
    const buf = isB64 ? Buffer.from(m[3], 'base64') : Buffer.from(decodeURIComponent(m[3]), 'utf8');
    return { buf, contentType: m[1] || '' };
  }
  const res = await context.request.get(url, { timeout, failOnStatusCode: false, maxRedirects: 5 });
  if (!res.ok()) throw new Error(`HTTP ${res.status()}`);
  const buf = await res.body();
  if (buf.length > MAX_DOWNLOAD_BYTES) throw new Error(`File too large (${buf.length} bytes)`);
  return { buf, contentType: (res.headers()['content-type'] || '').split(';')[0].trim().toLowerCase() };
}

async function saveLogos(page, context, ranked, markup, state) {
  const files = [];
  let n = 0;
  for (const c of ranked) {
    if (n >= MAX_LOGO_DOWNLOADS || state.remaining() < 20000) break;
    if (!c.src && c.kind !== 'svg_inline') continue;
    n++;
    const base = `logo_${n}_${c.kind}`;
    try {
      let buf, ext;
      if (c.kind === 'svg_inline') {
        let svg = markup[c.dom_index];
        if (!svg) throw new Error('inline SVG markup missing');
        if (!/xmlns=/.test(svg)) svg = svg.replace(/^<svg/i, '<svg xmlns="http://www.w3.org/2000/svg"');
        buf = Buffer.from(svg, 'utf8');
        ext = 'svg';
      } else {
        const r = await fetchBinary(context, c.src, 15000);
        buf = r.buf;
        ext = MIME_EXT[r.contentType] || (c.type && /^[a-z0-9]{2,5}$/.test(c.type) ? c.type : 'bin');
      }
      const file = path.join(LOGO_DIR, `${base}.${ext}`);
      fs.writeFileSync(file, buf);
      c.file = rel(file);
      c.sha256 = sha256(buf);
      c.bytes = buf.length;
      files.push({ path: c.file, sha256: c.sha256, bytes: buf.length, source: c.src || 'inline svg', kind: c.kind });
    } catch (e) {
      c.download_error = errMsg(e);
      state.errors.push({ step: `logo_download:${base}`, message: errMsg(e) });
    }
  }

  // Screenshot of the best *rendered* logo element (prefer header).
  const el = ranked.find((c) => c.dom_index !== null && c.visible && c.score > 0);
  if (el) {
    try {
      const file = path.join(LOGO_DIR, 'logo_rendered.png');
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.locator(`[data-ddi-logo-idx="${el.dom_index}"]`).first().screenshot({ path: file, timeout: 10000 });
      const buf = fs.readFileSync(file);
      el.rendered_screenshot = rel(file);
      state.artifacts.logo_rendered = rel(file);
      files.push({ path: rel(file), sha256: sha256(buf), bytes: buf.length, source: `screenshot of ${el.element}`, kind: 'rendered_screenshot' });
    } catch (e) {
      state.errors.push({ step: 'logo_rendered_screenshot', message: errMsg(e) });
    }
  }
  return files;
}

// ---------------------------------------------------------------------------
// Extraction: colors
// ---------------------------------------------------------------------------
async function extractColors(page) {
  return page.evaluate(() => {
    const H = window.__ddi;
    const docEl = document.documentElement;
    const docArea = Math.max(1, docEl.scrollWidth * docEl.scrollHeight);
    const BOX = ['color', 'background-color', 'border-top-color', 'border-bottom-color', 'background-image'];
    const BTN_SEL = 'button, [class*="btn" i], a[role=button], input[type=submit], input[type=button], [class*="button" i]';
    const GROUPS = [
      ['body', 'body', 1, ['color', 'background-color']],
      ['html', 'html', 1, ['background-color']],
      ['header', 'header, [role=banner], #header, .header', 5, BOX],
      ['nav', 'nav, [role=navigation]', 5, BOX],
      ['nav_link', 'nav a, header a, [role=navigation] a', 40, ['color', 'background-color']],
      ['h1', 'h1', 10, ['color']],
      ['h2', 'h2', 15, ['color']],
      ['h3', 'h3', 15, ['color']],
      ['button', BTN_SEL, 50, BOX],
      ['link', 'a[href]', 80, ['color', 'background-color']],
      ['footer', 'footer, [role=contentinfo]', 5, BOX],
      ['hero', '[class*="hero" i], [class*="banner" i], main > section:first-of-type', 5, BOX],
    ];
    const samples = [];
    for (const [group, sel, limit, props] of GROUPS) {
      let n = 0;
      for (const el of document.querySelectorAll(sel)) {
        if (n >= limit) break;
        const isRoot = el === document.body || el === docEl;
        if (!isRoot && !H.isVisible(el)) continue;
        if (group === 'link' && (el.closest('nav, header, [role=navigation], [role=banner]') || el.matches(BTN_SEL))) continue;
        n++;
        const cs = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        const area = isRoot ? docArea : Math.max(1, Math.round(r.width * r.height));
        for (const prop of props) {
          if (prop === 'border-top-color' && !(parseFloat(cs.borderTopWidth) > 0)) continue;
          if (prop === 'border-bottom-color' && !(parseFloat(cs.borderBottomWidth) > 0)) continue;
          if (prop === 'background-image') {
            const bi = cs.backgroundImage || '';
            if (!/gradient/i.test(bi)) continue;
            for (const m of bi.match(/(rgba?|hsla?|color|oklch|oklab|lab|lch)\([^()]*\)|#[0-9a-f]{3,8}\b/gi) || []) {
              const hex = H.colorHex(m);
              if (hex) samples.push({ group, element: H.desc(el), prop: 'background-image(gradient)', hex, area });
            }
            continue;
          }
          const hex = H.colorHex(cs.getPropertyValue(prop));
          if (hex) samples.push({ group, element: H.desc(el), prop, hex, area });
        }
      }
    }

    // CSS custom properties on :root / html / body that parse as colors.
    const names = new Map();
    const collect = (style, scope) => {
      for (let i = 0; i < style.length; i++) if (style[i].startsWith('--') && !names.has(style[i])) names.set(style[i], scope);
    };
    collect(getComputedStyle(docEl), ':root');
    if (document.body) collect(getComputedStyle(document.body), 'body');
    const inaccessible = [];
    const walkRules = (rules) => {
      for (const rule of rules) {
        if (rule.selectorText && /(^|,)\s*(:root|html|body)\s*(,|$)/.test(rule.selectorText)) collect(rule.style, rule.selectorText.trim());
        if (rule.cssRules) walkRules(rule.cssRules);
      }
    };
    for (const sheet of document.styleSheets) {
      try {
        walkRules(sheet.cssRules);
      } catch (e) {
        if (sheet.href) inaccessible.push(sheet.href);
      }
    }
    const vars = {};
    let count = 0;
    for (const [name, scope] of names) {
      if (count >= 300) break;
      const holder = scope === 'body' && document.body ? document.body : docEl;
      const raw = getComputedStyle(holder).getPropertyValue(name).trim();
      const hex = H.colorHex(raw);
      if (hex) {
        vars[name] = { raw: raw.slice(0, 200), hex, scope };
        count++;
      }
    }
    return { samples, css_variables: vars, inaccessible_stylesheets: inaccessible };
  });
}

function buildColors(raw) {
  const samples = raw.samples;
  const totalArea = samples.reduce((s, x) => s + x.area, 0) || 1;
  const map = new Map();
  for (const s of samples) {
    let e = map.get(s.hex);
    if (!e) map.set(s.hex, (e = { hex: s.hex, count: 0, area_weight: 0, sources: [] }));
    e.count++;
    e.area_weight += s.area;
    const src = `${s.group} ${s.element} :: ${s.prop}`;
    if (e.sources.length < 12 && !e.sources.includes(src)) e.sources.push(src);
  }
  const palette = [...map.values()]
    .map((e) => ({ ...e, area_weight: Math.round(e.area_weight), area_share: Math.round((e.area_weight / totalArea) * 10000) / 10000, neutral: isNeutral(e.hex) }))
    .sort((a, b) => b.area_weight - a.area_weight || b.count - a.count);

  // primary: most-used non-neutral background of buttons/header/nav, or link color.
  const WEIGHTS = {
    'button:background-color': 3, 'button:background-image(gradient)': 3, 'header:background-color': 2,
    'nav:background-color': 2, 'nav_link:color': 1, 'link:color': 1, 'nav_link:background-color': 1, 'button:border-top-color': 1,
  };
  const scores = new Map();
  for (const s of samples) {
    const w = WEIGHTS[`${s.group}:${s.prop}`];
    if (!w || isNeutral(s.hex)) continue;
    let e = scores.get(s.hex);
    if (!e) scores.set(s.hex, (e = { hex: s.hex, score: 0, n: 0, groups: new Map() }));
    e.score += w;
    e.n++;
    const g = `${s.group} ${s.prop}`;
    e.groups.set(g, (e.groups.get(g) || 0) + 1);
  }
  const ranked = [...scores.values()].sort((a, b) => b.score - a.score);
  const ev = (e) => [...e.groups].map(([g, n]) => `${g} (${n}x)`);
  const conf = (e) => {
    const groups = new Set([...e.groups.keys()].map((g) => g.split(' ')[0]));
    if (groups.size >= 2 && e.n >= 3) return 'high';
    if (e.n >= 2 || e.groups.has('button background-color')) return 'medium';
    return 'low';
  };
  let primary = null, accent = null;
  if (ranked.length) primary = { hex: ranked[0].hex, evidence: ev(ranked[0]), confidence: conf(ranked[0]) };
  if (primary) {
    const a = ranked.find((e) => colorDistance(e.hex, primary.hex) > 60);
    if (a) accent = { hex: a.hex, evidence: ev(a), confidence: conf(a) === 'high' ? 'medium' : conf(a) };
    else {
      const p = palette.find((e) => !e.neutral && colorDistance(e.hex, primary.hex) > 60);
      if (p) accent = { hex: p.hex, evidence: p.sources.slice(0, 5), confidence: 'low' };
    }
  }

  const first = (group, prop) => samples.find((s) => s.group === group && s.prop === prop);
  let background = null;
  const bodyBg = first('body', 'background-color');
  const htmlBg = first('html', 'background-color');
  if (bodyBg) background = { hex: bodyBg.hex, evidence: ['computed background-color of <body>'], confidence: 'high' };
  else if (htmlBg) background = { hex: htmlBg.hex, evidence: ['computed background-color of <html> (body transparent)'], confidence: 'high' };
  else background = { hex: '#ffffff', evidence: ['<body> and <html> backgrounds are transparent; browser default canvas is white'], confidence: 'low' };

  const bodyColor = first('body', 'color');
  const text = bodyColor ? { hex: bodyColor.hex, evidence: ['computed color of <body>'], confidence: 'high' } : null;
  const h1 = first('h1', 'color');
  const h2 = first('h2', 'color');
  const heading = h1
    ? { hex: h1.hex, evidence: [`computed color of first visible h1 (${h1.element})`], confidence: 'high' }
    : h2 ? { hex: h2.hex, evidence: [`no visible h1; computed color of first visible h2 (${h2.element})`], confidence: 'medium' } : null;

  return {
    roles: { primary, accent, background, text, heading },
    palette,
    css_variables: raw.css_variables,
    inaccessible_stylesheets: raw.inaccessible_stylesheets,
    note: 'All values come from computed styles of the rendered page. Neutral = near-white/near-black/grey (not eligible for primary/accent).',
  };
}

// ---------------------------------------------------------------------------
// Extraction: fonts
// ---------------------------------------------------------------------------
async function extractFonts(page) {
  return page.evaluate(async () => {
    const H = window.__ddi;
    try {
      await Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 5000))]);
    } catch (e) { /* ignore */ }
    const strip = (f) => String(f || '').trim().replace(/^["']|["']$/g, '');
    const faces = [];
    document.fonts.forEach((f) => faces.push({ family: strip(f.family), weight: f.weight, style: f.style, status: f.status }));

    const roleSel = { body: 'body', h1: 'h1', h2: 'h2', h3: 'h3', nav: 'nav a, nav, header a', button: 'button, [class*="btn" i], a[role=button]', paragraph: 'p' };
    const roles = {};
    for (const [role, sel] of Object.entries(roleSel)) {
      const el = [...document.querySelectorAll(sel)].find((e) => e === document.body || H.isVisible(e));
      if (el) {
        const cs = getComputedStyle(el);
        roles[role] = { element: H.desc(el), stack: cs.fontFamily, weight: cs.fontWeight, size: cs.fontSize };
      }
    }

    // Usage ranking: first family of elements that directly contain text.
    const usage = {};
    let n = 0;
    for (const el of document.querySelectorAll('body, h1, h2, h3, h4, h5, h6, p, a, li, button, label, span, td, th, blockquote, input')) {
      if (n >= 800) break;
      const own = [...el.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim());
      if (!own || !H.isVisible(el)) continue;
      n++;
      const fam = strip(getComputedStyle(el).fontFamily.split(',')[0]);
      const tag = el.localName;
      const u = usage[fam] || (usage[fam] = { family: fam, elements: 0, chars: 0, tags: {} });
      u.elements++;
      u.chars += [...el.childNodes].filter((c) => c.nodeType === 3).reduce((s, c) => s + c.textContent.trim().length, 0);
      u.tags[tag] = (u.tags[tag] || 0) + 1;
    }

    const rules = [];
    const imports = [];
    const inaccessible = [];
    const walk = (list) => {
      for (const r of list) {
        if (typeof CSSFontFaceRule !== 'undefined' && r instanceof CSSFontFaceRule) {
          rules.push({
            family: strip(r.style.getPropertyValue('font-family')),
            weight: r.style.getPropertyValue('font-weight') || null,
            style: r.style.getPropertyValue('font-style') || null,
            src: (r.style.getPropertyValue('src') || '').slice(0, 600),
          });
        } else if (typeof CSSImportRule !== 'undefined' && r instanceof CSSImportRule) {
          imports.push(r.href);
          try {
            if (r.styleSheet) walk(r.styleSheet.cssRules);
          } catch (e) { /* cross-origin */ }
        } else if (r.cssRules) walk(r.cssRules);
      }
    };
    for (const s of document.styleSheets) {
      try {
        walk(s.cssRules);
      } catch (e) {
        if (s.href) inaccessible.push(s.href);
      }
    }
    const WEBFONT = /fonts\.googleapis\.com|fonts\.gstatic\.com|use\.typekit\.net|p\.typekit\.net|fonts\.adobe\.com|fonts\.bunny\.net|fast\.fonts\.net|cloud\.typography\.com/i;
    const links = [...document.querySelectorAll('link[href]')]
      .map((l) => ({ rel: l.getAttribute('rel'), href: H.abs(l.getAttribute('href')) }))
      .filter((l) => l.href && WEBFONT.test(l.href));
    for (const i of imports) if (i && WEBFONT.test(i)) links.push({ rel: '@import', href: H.abs(i) });
    for (const s of inaccessible) if (WEBFONT.test(s)) links.push({ rel: 'stylesheet (cross-origin)', href: s });
    return { faces, roles, usage: Object.values(usage), rules, links, inaccessible };
  });
}

const GENERIC_FAMILIES = new Set(['serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui', 'ui-sans-serif', 'ui-serif', 'ui-monospace', '-apple-system', 'blinkmacsystemfont', 'math', 'emoji']);

function buildFonts(raw, networkFonts) {
  const loaded = new Set(raw.faces.filter((f) => f.status === 'loaded').map((f) => f.family.toLowerCase()));
  const role = (r, label) => {
    if (!r) return null;
    const family = parseStack(r.stack)[0] || null;
    return {
      family, stack: r.stack, weight: r.weight, size: r.size, element: r.element,
      webfont_loaded: family ? loaded.has(family.toLowerCase()) : false,
      evidence: `computed font-family of ${label} (${r.element})`,
    };
  };
  const families = raw.usage
    .map((u) => ({
      ...u,
      generic: GENERIC_FAMILIES.has(u.family.toLowerCase()),
      webfont_loaded: loaded.has(u.family.toLowerCase()),
    }))
    .sort((a, b) => b.elements - a.elements || b.chars - a.chars);
  const webfontLinks = [...raw.links];
  for (const u of networkFonts) if (!webfontLinks.some((l) => l.href === u)) webfontLinks.push({ rel: 'network:font', href: u });
  return {
    roles: {
      body: role(raw.roles.body, '<body>'),
      headings: raw.roles.h1 ? role(raw.roles.h1, 'first visible h1') : role(raw.roles.h2, 'first visible h2'),
    },
    element_fonts: raw.roles,
    families,
    font_faces: raw.faces,
    font_face_rules: raw.rules,
    webfont_links: webfontLinks,
    inaccessible_stylesheets: raw.inaccessible,
    note: 'webfont_loaded=false means the first family in the stack was not loaded as a web font; the browser may have rendered a fallback.',
  };
}

// ---------------------------------------------------------------------------
// Extraction: content / tone evidence
// ---------------------------------------------------------------------------
async function extractContent(page) {
  return page.evaluate(() => {
    const H = window.__ddi;
    const txt = (el) => H.clean(el && (el.innerText || el.textContent));
    const meta = (p) => {
      const m = document.querySelector(`meta[property="${p}"], meta[name="${p}"]`);
      return m ? H.clean(m.getAttribute('content')) || null : null;
    };
    const headings = [...document.querySelectorAll('h1, h2, h3')]
      .filter((h) => H.isVisible(h) && txt(h))
      .slice(0, 20)
      .map((h) => ({ level: h.localName, text: txt(h).slice(0, 300) }));

    const navSeen = new Set();
    const nav = [];
    for (const a of document.querySelectorAll('nav a[href], header a[href], [role=navigation] a[href]')) {
      const text = H.clean(a.innerText || a.textContent || a.getAttribute('aria-label'), 150);
      const href = H.abs(a.getAttribute('href'));
      const key = `${text}|${href}`;
      if (!text || navSeen.has(key)) continue;
      navSeen.add(key);
      nav.push({ text, href, visible: H.isVisible(a) });
      if (nav.length >= 80) break;
    }

    const ctaSeen = new Set();
    const ctas = [];
    for (const el of document.querySelectorAll('button, [class*="btn" i], a[role=button], input[type=submit], [class*="cta" i], [class*="button" i]')) {
      if (!H.isVisible(el)) continue;
      const text = H.clean(el.innerText || el.value || el.getAttribute('aria-label'));
      if (!text || text.length > 80 || ctaSeen.has(text.toLowerCase())) continue;
      ctaSeen.add(text.toLowerCase());
      ctas.push({ text, href: el.href ? H.abs(el.getAttribute('href')) : null, element: H.desc(el) });
      if (ctas.length >= 30) break;
    }

    const footerEl = document.querySelector('footer, [role=contentinfo]');
    const footerText = footerEl ? H.clean(footerEl.innerText).slice(0, 500) : null;

    const SOCIAL = /(^|\.)(facebook|instagram|linkedin|twitter|x|youtube|youtu|tiktok|pinterest|threads|github|vimeo)\.(com|be|net)$/i;
    const social = [];
    for (const a of document.querySelectorAll('a[href]')) {
      try {
        const u = new URL(a.href);
        const h = u.hostname.replace(/^www\./, '');
        const m = SOCIAL.exec(h);
        if (m && !social.some((s) => s.href === u.href)) social.push({ network: m[2].toLowerCase(), href: u.href });
      } catch (e) { /* ignore */ }
      if (social.length >= 20) break;
    }

    const bodyText = (document.body && document.body.innerText) || '';
    const emails = new Set();
    const phones = new Set();
    for (const a of document.querySelectorAll('a[href^="mailto:" i]')) emails.add(decodeURIComponent(a.getAttribute('href').slice(7).split('?')[0]));
    for (const a of document.querySelectorAll('a[href^="tel:" i]')) phones.add(H.clean(a.innerText) || a.getAttribute('href').slice(4));
    for (const m of bodyText.match(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi) || []) emails.add(m);
    for (const m of bodyText.match(/(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b/g) || []) phones.add(m.trim());
    const addresses = [...document.querySelectorAll('address')].map((a) => H.clean(a.innerText, 300)).filter(Boolean).slice(0, 5);

    const copyright = (bodyText.split('\n').map((l) => l.trim()).find((l) => /©|\(c\)\s*\d{4}|copyright/i.test(l)) || null);

    // Tone evidence: verbatim short strings, no interpretation.
    const tone = [];
    const addTone = (text, source) => {
      const t = H.clean(text);
      const words = t.split(' ').filter(Boolean).length;
      if (!t || words < 2 || words > 20 || tone.some((x) => x.text.toLowerCase() === t.toLowerCase())) return;
      tone.push({ text: t, source });
    };
    document.querySelectorAll('h1').forEach((h) => H.isVisible(h) && addTone(txt(h), 'h1'));
    addTone(meta('og:description'), 'og:description');
    addTone(meta('description'), 'meta description');
    document.querySelectorAll('[class*="tagline" i], [class*="slogan" i], [class*="subtitle" i], [class*="subheading" i]')
      .forEach((e) => H.isVisible(e) && addTone(txt(e), `element ${H.desc(e)}`));
    const hero = document.querySelector('[class*="hero" i], [class*="banner" i], main > section:first-of-type');
    if (hero) [...hero.querySelectorAll('p')].slice(0, 3).forEach((p) => H.isVisible(p) && addTone(txt(p), 'hero paragraph'));
    document.querySelectorAll('h2').forEach((h) => H.isVisible(h) && addTone(txt(h), 'h2'));

    return {
      title: document.title || null,
      description: meta('description'),
      meta: {
        'og:title': meta('og:title'), 'og:description': meta('og:description'), 'og:site_name': meta('og:site_name'),
        'og:image': meta('og:image'), 'application-name': meta('application-name'), 'twitter:title': meta('twitter:title'),
      },
      lang: document.documentElement.getAttribute('lang'),
      headings, nav, ctas, footer_text: footerText, social,
      contact: { emails: [...emails].slice(0, 10), phones: [...phones].slice(0, 10), addresses },
      copyright: copyright ? copyright.slice(0, 300) : null,
      tone_evidence: tone.slice(0, 10),
    };
  });
}

function buildName(content, logos, jsonldOrgs) {
  const evidence = [];
  const add = (source, value) => {
    const v = (value || '').trim();
    if (v && !evidence.some((e) => e.source === source && e.value === v)) evidence.push({ source, value: v });
  };
  if (content) {
    add('og:site_name', content.meta['og:site_name']);
    add('application-name', content.meta['application-name']);
    if (content.title) {
      const segs = content.title.split(/\s+[|–—\-:·•]\s+/).map((s) => s.trim()).filter(Boolean);
      const good = segs.filter((s) => !/^(home|homepage|welcome|index|main)$/i.test(s));
      if (good.length) add('title segment', good.sort((a, b) => b.length - a.length)[0]);
    }
    if (content.copyright) {
      const m = /(?:©|\(c\)|copyright)\s*(?:©\s*)?(?:\d{4}(?:\s*[-–]\s*\d{4})?)?\s*,?\s*([^|•\n]+?)(?:\.\s|\.$|,\s*all rights|\s+all rights|\s*\||$)/i.exec(content.copyright);
      if (m && m[1]) add('copyright holder', m[1].replace(/\s*(all rights reserved).*$/i, '').trim());
    }
  }
  for (const o of jsonldOrgs || []) add(`JSON-LD ${o.type}.name`, o.name);
  const logoAlt = logos && logos.find((c) => c.dom_index !== null && c.alt && !/^\s*logo\s*$/i.test(c.alt));
  if (logoAlt) add('logo alt text', logoAlt.alt.replace(/\s*logo\s*$/i, ''));
  const order = ['og:site_name', 'JSON-LD', 'copyright holder', 'logo alt text', 'application-name', 'title segment'];
  let value = null;
  for (const o of order) {
    const e = evidence.find((x) => x.source.startsWith(o));
    if (e) {
      value = e.value;
      break;
    }
  }
  return { value, evidence };
}

// ---------------------------------------------------------------------------
// Extraction: programs
// ---------------------------------------------------------------------------
async function extractPrograms(page, isSubpage) {
  return page.evaluate(({ pattern, isSubpage }) => {
    const H = window.__ddi;
    const RX = new RegExp(pattern, 'i');
    const EXCLUDE = /terms of service|privacy|cookie|customer service|log ?in|sign ?(in|up)|my account|\bcart\b|checkout/i;
    const GENERIC = /\b(our|all|view|see|the|and|more|explore|browse|my|of|for|available|current|upcoming|featured|programs?|courses?|trainings?|classes?|services?|certifications?|curriculum|academy|learning|learn|workshops?|bootcamps?)\b/gi;
    const isGeneric = (t) => t.replace(GENERIC, ' ').replace(/[\s&,/|+\-–—:.!?()]+/g, '').length === 0;
    const txt = (el) => H.clean(el && (el.innerText || el.textContent));
    const pathOf = (href) => {
      try {
        return decodeURIComponent(new URL(href).pathname);
      } catch (e) {
        return '';
      }
    };
    const level = (el) => (/^h[1-6]$/.test(el.localName) ? Number(el.localName[1]) : 6);
    const programs = [];
    const links = [];
    const matchedHeadings = [];
    const push = (p) => {
      if (!p.title || p.title.length > 200) return;
      programs.push({ description: null, url: null, price_text: null, image: null, found_on: location.href, ...p });
    };
    const PRICE = /(\$\s?\d[\d,]*(?:\.\d{2})?(?:\s*(?:\/|per)\s*[a-z]+)?|\bUSD\s?\d[\d,]*(?:\.\d{2})?|\bfree\b)/i;
    const imageOf = (scope) => {
      const img = scope.querySelector('img');
      if (img) return H.abs(img.currentSrc || img.getAttribute('src'));
      const m = /url\(["']?(.*?)["']?\)/.exec(getComputedStyle(scope).backgroundImage || '');
      return m ? H.abs(m[1]) : null;
    };

    // 1. Navigation links / submenus.
    for (const a of document.querySelectorAll('nav a[href], header a[href], [role=navigation] a[href]')) {
      const t = txt(a);
      const href = H.abs(a.getAttribute('href'));
      if (!href || (t && EXCLUDE.test(t))) continue;
      const textMatch = !!t && RX.test(t);
      if (!textMatch && !RX.test(pathOf(href))) continue;
      links.push({ text: t, href, source: 'nav' });
      if (textMatch && !isGeneric(t)) push({ title: t, url: href, evidence: 'navigation link text matches program pattern' });
      const li = a.closest('li');
      if (li && textMatch) {
        for (const sub of li.querySelectorAll('a[href]')) {
          if (sub === a) continue;
          const st = txt(sub);
          const sh = H.abs(sub.getAttribute('href'));
          if (!st || st.length > 150 || EXCLUDE.test(st)) continue;
          links.push({ text: st, href: sh, source: 'nav_submenu' });
          push({ title: st, url: sh, evidence: `navigation submenu item under "${t}"` });
        }
      }
    }
    // Content links (for following only).
    for (const a of document.querySelectorAll('main a[href], section a[href], footer a[href]')) {
      if (links.length >= 150) break;
      const t = txt(a);
      const href = H.abs(a.getAttribute('href'));
      if (!href || (t && EXCLUDE.test(t))) continue;
      if ((t && RX.test(t)) || RX.test(pathOf(href))) links.push({ text: t, href, source: 'content' });
    }

    // 2. Sections whose own heading matches; cards = sub-level titles inside them.
    const TITLE_SEL = 'h2, h3, h4, h5, h6, [class*="title" i]';
    const CARD_SEL = 'article, li, [class*="card" i], [class*="item" i], [class*="course" i], [class*="program" i], [class*="product" i], [class*="service" i], [class*="tile" i], [class*="box" i]';
    const titlesIn = (container, h) =>
      [...container.querySelectorAll(TITLE_SEL)].filter((t) =>
        t !== h && !t.contains(h) && !h.contains(t) && level(t) > level(h) &&
        !t.querySelector(TITLE_SEL) && txt(t) && !t.closest('nav, header, footer'));
    const sectionFor = (h) => {
      let el = h.parentElement;
      let best = null;
      for (let d = 0; el && el !== document.body && d < 8; d++, el = el.parentElement) {
        const peers = [...el.querySelectorAll('h1, h2, h3, h4')].filter((x) => x !== h && level(x) <= level(h) && txt(x));
        if (peers.length) break;
        best = el;
        if (titlesIn(el, h).length) return el;
      }
      return best;
    };
    const headingSel = isSubpage ? 'h1, h2, h3, h4' : 'h2, h3, h4';
    for (const h of document.querySelectorAll(headingSel)) {
      if (h.closest('nav, header, footer') || !H.isVisible(h)) continue;
      const ht = txt(h);
      if (!ht || ht.length > 150 || !RX.test(ht) || EXCLUDE.test(ht)) continue;
      const sec = sectionFor(h);
      if (!sec) continue;
      const titles = titlesIn(sec, h);
      matchedHeadings.push({ heading: ht, level: h.localName, items: titles.length });
      if (titles.length > 40) continue; // too broad to be a single listing
      if (titles.length) {
        for (const t of titles) {
          const title = txt(t);
          if (!title || title.length > 150 || EXCLUDE.test(title)) continue;
          const card = t.closest(CARD_SEL);
          let scope = card && sec.contains(card) && card !== sec ? card : t.parentElement;
          if (!scope || scope === sec || scope.querySelectorAll(TITLE_SEL).length > 1 && !card) scope = t;
          const p = [...scope.querySelectorAll('p')].map(txt).find((x) => x && x !== title);
          let desc = p || H.clean(txt(scope).replace(title, '')) || null;
          if (desc) desc = desc.slice(0, 300);
          const link = t.closest('a[href]') || scope.querySelector('a[href]');
          const priceM = PRICE.exec(txt(scope));
          push({
            title, description: desc, url: link ? H.abs(link.getAttribute('href')) : null,
            price_text: priceM ? priceM[0] : null, image: imageOf(scope),
            evidence: `${t.localName} inside section with heading "${ht}" (${h.localName})`,
          });
        }
      } else {
        let n = 0;
        for (const li of sec.querySelectorAll('li')) {
          if (n >= 50 || li.closest('nav') || !H.isVisible(li)) continue;
          const t = txt(li);
          if (!t || t.length > 150 || EXCLUDE.test(t)) continue;
          n++;
          const link = li.querySelector('a[href]');
          push({ title: t, url: link ? H.abs(link.getAttribute('href')) : null, evidence: `list item in section with heading "${ht}" (${h.localName})` });
        }
      }
    }
    return { programs, links, matched_headings: matchedHeadings };
  }, { pattern: PROGRAM_PATTERN, isSubpage });
}

function pickSubpages(links, homeUrl) {
  const out = [];
  const seen = new Set([homeUrl.split('#')[0].replace(/\/$/, '')]);
  for (const l of links) {
    if (out.length >= MAX_SUBPAGES) break;
    if (!l.href || !/^https?:/i.test(l.href) || !sameSite(l.href, homeUrl)) continue;
    const clean = l.href.split('#')[0];
    const key = clean.replace(/\/$/, '');
    if (seen.has(key) || /\.(pdf|jpe?g|png|gif|zip|docx?|xlsx?|mp4|mp3)$/i.test(new URL(clean).pathname)) continue;
    let pathname = '';
    try {
      pathname = decodeURIComponent(new URL(clean).pathname);
    } catch (e) { /* ignore */ }
    if (!PROGRAM_RX.test(l.text || '') && !PROGRAM_RX.test(pathname)) continue;
    seen.add(key);
    out.push({ url: clean, text: l.text });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Output
// ---------------------------------------------------------------------------
function buildOutputs(state) {
  const ok = state.status === 'ok';
  const logos = state.logos || [];
  const best = ok && logos.length ? logos[0] : null;
  const colors = state.colors || { roles: {}, palette: [], css_variables: {} };
  const fonts = state.fonts || { roles: {}, families: [], font_faces: [], webfont_links: [] };
  const content = state.content;
  const name = buildName(content, logos, state.jsonldOrgs);
  const nullRoles = { primary: null, accent: null, background: null, text: null, heading: null };
  const okNote = ok ? undefined : `Status is "${state.status}": captured values below come from whatever rendered and must NOT be used as the brand kit. Ask the user for brand assets.`;

  const brand = {
    schema_version: 1,
    source_url: state.opts.url,
    final_url: state.finalUrl,
    fetched_at: state.fetchedAt,
    status: state.status,
    status_detail: state.statusDetail,
    http_status: state.httpStatus,
    usable: ok,
    note: okNote || 'Every value was extracted from the rendered site and carries evidence. Nothing was invented.',
    name: { value: ok ? name.value : null, evidence: name.evidence },
    logo: {
      best,
      candidates: logos,
      selection_note: 'best = highest score (header location, "logo" in alt/src/class, home link, near top, size). Review candidates before use.',
    },
    colors: {
      roles: ok ? colors.roles : nullRoles,
      palette: colors.palette,
      css_variables: colors.css_variables,
      inaccessible_stylesheets: colors.inaccessible_stylesheets || [],
      note: colors.note || null,
    },
    fonts: {
      roles: ok ? fonts.roles : { body: null, headings: null },
      families: fonts.families,
      font_faces: fonts.font_faces,
      font_face_rules: fonts.font_face_rules || [],
      webfont_links: fonts.webfont_links,
      element_fonts: fonts.element_fonts || {},
      note: fonts.note || null,
    },
    tone: null,
    tone_note: 'to be written by a human or the LLM from tone_evidence',
    tone_evidence: content ? content.tone_evidence : [],
    content: content
      ? {
        title: content.title, description: content.description, meta: content.meta, lang: content.lang,
        headings: content.headings, nav: content.nav, ctas: content.ctas, footer_text: content.footer_text,
        social: content.social, contact: content.contact, copyright: content.copyright,
      }
      : null,
    artifacts: state.artifacts,
    errors: state.errors,
  };

  let programs = [];
  let note;
  if (!ok) {
    note = `Site status "${state.status}" (${state.statusDetail}). No programs extracted; ask the user for the program list.`;
  } else {
    const seen = new Set();
    for (const p of state.programs) {
      const key = `${p.title.toLowerCase()}|${(p.url || '').replace(/\/$/, '')}`;
      if (seen.has(key)) continue;
      seen.add(key);
      programs.push({
        title: p.title, description: p.description, url: p.url, price_text: p.price_text,
        image: p.image, found_on: p.found_on, evidence: p.evidence,
      });
    }
    note = programs.length
      ? 'Candidates found by pattern matching on rendered pages; review before use (nav-derived entries may be categories rather than programs). Nothing was inferred.'
      : 'No program/course/service listings were found on the rendered pages checked. Nothing was inferred; ask the user for the program list.';
  }
  const programsDoc = {
    schema_version: 1,
    source_url: state.opts.url,
    final_url: state.finalUrl,
    fetched_at: state.fetchedAt,
    status: state.status,
    status_detail: state.statusDetail,
    programs,
    pages_checked: state.pagesChecked,
    matched_headings: state.matchedHeadings || [],
    note,
  };
  return { brand, programsDoc };
}

function finalize(state) {
  if (state.finalized) return null;
  state.finalized = true;
  try {
    fs.mkdirSync(OUT_DIR, { recursive: true });
    const netFile = path.join(OUT_DIR, 'network.json');
    fs.writeFileSync(netFile, JSON.stringify(state.network, null, 2));
    state.artifacts.network = rel(netFile);
  } catch (e) {
    state.errors.push({ step: 'write_network', message: errMsg(e) });
  }
  const out = buildOutputs(state);
  process.stdout.write(JSON.stringify({ brand: out.brand, programs: out.programsDoc }, null, 2) + '\n');
  return out;
}

function printSummary(state, out) {
  const b = out.brand;
  const roleOf = {};
  for (const [r, v] of Object.entries(b.colors.roles || {})) if (v && v.hex) (roleOf[v.hex] = roleOf[v.hex] || []).push(r);
  const top = (b.colors.palette || []).slice(0, 5).map((p) => `${p.hex}${roleOf[p.hex] ? ` (${roleOf[p.hex].join('/')})` : ''}`);
  const fams = (b.fonts.families || []).filter((f) => !f.generic).slice(0, 4).map((f) => f.family);
  const bestLogo = b.logo.best ? b.logo.best.file || b.logo.best.src || b.logo.best.element : null;
  console.error('');
  console.error('DDI brand discovery');
  console.error(`  status:    ${b.status} - ${b.status_detail}`);
  console.error(`  url:       ${b.final_url || b.source_url}`);
  console.error(`  title:     ${(b.content && b.content.title) || '(none)'}`);
  console.error(`  name:      ${b.name.value || '(not determined)'}`);
  console.error(`  best logo: ${bestLogo || '(none)'}`);
  console.error(`  palette:   ${top.join(', ') || '(none)'}`);
  console.error(`  fonts:     ${fams.join(', ') || '(none)'}`);
  console.error(`  programs:  ${out.programsDoc.programs.length} (pages checked: ${out.programsDoc.pages_checked.length})`);
  console.error(`  output:    ${rel(OUT_DIR)}/  +  JSON on stdout`);
  if (b.errors.length) console.error(`  warnings:  ${b.errors.length} (see "errors" in the JSON on stdout)`);
  if (b.status !== 'ok') {
    console.error('');
    console.error('  The site could not be used as a brand source. Please provide brand assets manually');
    console.error('  (logo SVG/PNG, hex colors, font names, program list) - see discovery/README.md.');
  }
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------
async function main() {
  let opts;
  try {
    opts = parseArgs(process.argv.slice(2));
  } catch (e) {
    console.error(`Argument error: ${errMsg(e)}`);
    printUsage();
    process.exit(2);
  }
  if (opts.help) {
    printUsage();
    process.exitCode = 0;
    return;
  }

  try {
    ({ chromium } = require('playwright'));
  } catch (e) {
    console.error('Cannot load "playwright". Run `npm install` in the project root first.');
    process.exit(1);
  }

  const startedAt = Date.now();
  const state = {
    opts,
    fetchedAt: new Date().toISOString(),
    finalUrl: null,
    httpStatus: null,
    status: 'error',
    statusDetail: 'run did not complete',
    errors: [],
    network: [],
    artifacts: { screenshot: null, viewport: null, html: null, text: null, network: null, logo_rendered: null, logo_files: [] },
    logos: null,
    jsonldOrgs: [],
    colors: null,
    fonts: null,
    content: null,
    programs: [],
    pagesChecked: [],
    matchedHeadings: [],
    finalized: false,
    remaining: () => RUNTIME_CAP_MS - SAFETY_MARGIN_MS - (Date.now() - startedAt),
  };
  const step = async (name, fn) => {
    try {
      return await fn();
    } catch (e) {
      state.errors.push({ step: name, message: errMsg(e) });
      return undefined;
    }
  };

  fs.mkdirSync(LOGO_DIR, { recursive: true });
  for (const f of fs.readdirSync(LOGO_DIR)) if (/^logo_/.test(f)) fs.rmSync(path.join(LOGO_DIR, f), { force: true });

  let browser = null;
  const hardTimer = setTimeout(() => {
    state.errors.push({ step: 'runtime', message: `runtime cap of ${RUNTIME_CAP_MS / 1000}s exceeded` });
    state.status = 'error';
    state.statusDetail = `Runtime cap exceeded (${RUNTIME_CAP_MS / 1000}s); partial results only`;
    const out = finalize(state);
    if (out) printSummary(state, out);
    if (browser) browser.close().catch(() => {});
    setTimeout(() => process.exit(1), 2000).unref();
  }, RUNTIME_CAP_MS);

  console.error(`Rendering ${opts.url} (timeout ${opts.timeout} ms)...`);
  try {
    browser = await chromium.launch({ headless: !opts.headed });
  } catch (e) {
    state.statusDetail = `Could not launch Chromium: ${errMsg(e)}. If the browser is missing run: npx playwright install chromium`;
    clearTimeout(hardTimer);
    const out = finalize(state);
    printSummary(state, out);
    process.exit(1);
  }

  try {
    const ua = `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${browser.version()} Safari/537.36`;
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 }, userAgent: ua, ignoreHTTPSErrors: false, locale: 'en-US', colorScheme: 'light',
    });
    const page = await context.newPage();
    page.setDefaultTimeout(opts.timeout);
    let label = 'home';
    page.on('request', (req) => {
      if (state.network.length < 3000) state.network.push({ page: label, url: truncateUrl(req.url()), resource_type: req.resourceType(), method: req.method() });
    });

    // --- Home page ---
    const nav = await navigate(page, opts.url, opts.timeout, state, 'home');
    state.httpStatus = nav.response ? nav.response.status() : null;
    if (!nav.error) {
      await settle(page, 10000, state, 'home');
      state.finalUrl = page.url();
    }
    const probe = nav.error ? null : await step('probe', () => probePage(page));
    [state.status, state.statusDetail] = classify(nav, probe);
    console.error(`Status: ${state.status} - ${state.statusDetail}`);

    if (!nav.error) {
      // Artifacts are captured even for blocked pages (as evidence of the blocker).
      const shot = path.join(OUT_DIR, 'homepage.png');
      const vp = path.join(OUT_DIR, 'viewport.png');
      const htmlFile = path.join(OUT_DIR, 'page.html');
      const textFile = path.join(OUT_DIR, 'text.txt');
      await step('screenshot_viewport', async () => {
        await page.screenshot({ path: vp, fullPage: false, timeout: 20000 });
        state.artifacts.viewport = rel(vp);
      });
      await step('screenshot_full', async () => {
        await page.screenshot({ path: shot, fullPage: true, timeout: 30000 });
        state.artifacts.screenshot = rel(shot);
      });
      await step('save_html', async () => {
        fs.writeFileSync(htmlFile, await page.content());
        state.artifacts.html = rel(htmlFile);
      });
      await step('save_text', async () => {
        fs.writeFileSync(textFile, await page.evaluate(() => (document.body ? document.body.innerText : '')));
        state.artifacts.text = rel(textFile);
      });

      await step('install_helpers', () => installHelpers(page));
      const rawLogos = await step('logos', () => extractLogos(page));
      if (rawLogos) {
        state.logos = rankLogos(rawLogos);
        state.jsonldOrgs = rawLogos.jsonld_orgs;
      }
      const rawColors = await step('colors', () => extractColors(page));
      if (rawColors) state.colors = await step('colors_build', async () => buildColors(rawColors));
      const rawFonts = await step('fonts', () => extractFonts(page));
      if (rawFonts) {
        const netFonts = [...new Set(state.network.filter((n) => n.resource_type === 'font').map((n) => n.url))];
        state.fonts = await step('fonts_build', async () => buildFonts(rawFonts, netFonts));
      }
      state.content = await step('content', () => extractContent(page));

      if (state.status === 'ok') {
        if (state.logos && state.logos.length && rawLogos) {
          state.artifacts.logo_files = (await step('logo_files', () => saveLogos(page, context, state.logos, rawLogos.markup, state))) || [];
        }

        // --- Programs: home page ---
        const home = await step('programs_home', () => extractPrograms(page, false));
        let links = [];
        if (home) {
          state.programs.push(...home.programs);
          state.matchedHeadings.push(...home.matched_headings.map((m) => ({ ...m, page: state.finalUrl })));
          links = home.links;
        }
        state.pagesChecked.push({ url: state.finalUrl, status: 'ok', http_status: state.httpStatus, count: home ? home.programs.length : 0 });

        // --- Programs: up to 5 same-site program-like pages ---
        for (const sp of pickSubpages(links, state.finalUrl || opts.url)) {
          if (state.remaining() < 25000) {
            state.pagesChecked.push({ url: sp.url, status: 'skipped', count: 0, error: 'runtime budget exhausted' });
            continue;
          }
          label = sp.url;
          const entry = { url: sp.url, link_text: sp.text, status: 'error', http_status: null, count: 0 };
          try {
            const t = Math.min(opts.timeout, Math.max(10000, state.remaining() - 15000));
            const resp = await page.goto(sp.url, { waitUntil: 'domcontentloaded', timeout: t });
            entry.http_status = resp ? resp.status() : null;
            await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
            await settle(page, 5000, state, `subpage:${sp.url}`);
            entry.final_url = page.url();
            const [st, detail] = classify({ response: resp }, await probePage(page));
            entry.status = st;
            if (st !== 'ok') entry.detail = detail;
            else {
              await installHelpers(page);
              const r = await extractPrograms(page, true);
              entry.count = r.programs.length;
              state.programs.push(...r.programs);
              state.matchedHeadings.push(...r.matched_headings.map((m) => ({ ...m, page: entry.final_url })));
            }
          } catch (e) {
            entry.error = errMsg(e);
            state.errors.push({ step: `subpage:${sp.url}`, message: errMsg(e) });
          }
          state.pagesChecked.push(entry);
        }
      }
    }
  } catch (e) {
    state.status = 'error';
    state.statusDetail = `Unexpected failure: ${errMsg(e)}`;
    state.errors.push({ step: 'main', message: errMsg(e) });
  } finally {
    if (browser) await browser.close().catch(() => {});
  }

  clearTimeout(hardTimer);
  const out = finalize(state);
  if (!out) return; // the hard timer already wrote outputs
  printSummary(state, out);
  const code = state.status === 'ok' ? 0 : state.status === 'error' ? 1 : 2;
  process.exitCode = code;
}

main().catch((e) => {
  console.error(`Fatal: ${errMsg(e)}`);
  process.exit(1);
});
