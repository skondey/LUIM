#!/usr/bin/env node
/**
 * CI check for Sidebar Menu_Icons (Req 14.1, 14.2, 14.8, 14.10). Node >= 18, ESM, no dependencies.
 *
 * Usage: node scripts/check-menu-icons.mjs [--root <repo root>]
 * Exit 0 when every check passes; exit 1 and print one `FAIL` line per offender otherwise.
 *
 * Checks
 *  1. Every navigation item in navigation.ts has a literal `id` and a registry entry (no missing icon).
 *  2. No glyph is used by two items, and no two glyph files draw the same shapes.
 *  3. No two items in the same Sidebar section share a fill (compared after resolving keys to hex).
 *  4. Every fill key, and every Brand_Kit-style key or colour literal in menuIcons/ source, resolves
 *     to a colour defined in discovery/brand_kit.json. rgb()/hsl() and named colours are rejected.
 *  5. Every glyph file in menuIcons/glyphs/ has a complete CREDITS.json entry
 *     ({icon, source, licence}; licence_url optional, and an http(s) URL when non-empty).
 *  6. config/branding/default.json is readable and its fields.icon_owner is non-empty after trimming,
 *     at most 80 code points and free of control characters (Req 28.7). Each project-authored entry
 *     (source starts with "Project-authored") must have the licence "Proprietary, owned by <icon_owner>"
 *     (Req 28.1, 28.4). The owner is compared after trimming. The checker never supplies a default owner.
 *
 * How the TypeScript sources are read (no TS compiler, no generated JSON)
 *  - navigation.ts: a small tokenizer (strings, template literals, regex literals and comments are
 *    understood) tracks bracket nesting. A *section* is an object literal with `title` and `items`
 *    properties; an *item* is an object literal with `label` and `to`, assigned to the nearest
 *    enclosing section. The item's `id` must be a string literal. Interface/type bodies are ignored.
 *  - registry.ts: entries are read from the text between the `menu-icons:registry:start` and
 *    `menu-icons:registry:end` comments, in the form `'<id>': { glyph: XGlyph, fill: ['k1', 'k2'] }`
 *    (formatting and line wrapping are free). Glyph components map to files through
 *    `import { XGlyph } from './glyphs/<icon>'` lines.
 *  Anything the checker cannot parse (unbalanced brackets, leftover text inside the registry markers,
 *  a missing marker) is itself a failure, so a format change can never make the check pass silently.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { basename, dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

// ------------------------------------------------------------------ paths
const argRoot = process.argv.indexOf('--root');
if (argRoot !== -1 && !process.argv[argRoot + 1]) {
  console.error('FAIL  --root needs a directory argument: node scripts/check-menu-icons.mjs --root <repo root>');
  process.exit(1);
}
const ROOT = argRoot !== -1
  ? process.argv[argRoot + 1]
  : join(dirname(fileURLToPath(import.meta.url)), '..');
const LAYOUT_DIR = join(ROOT, 'frontend', 'src', 'components', 'layout');
const NAV_FILE = join(ROOT, 'frontend', 'src', 'shell', 'navigation.ts');
const ICON_DIR = join(LAYOUT_DIR, 'menuIcons');
const REGISTRY_FILE = join(ICON_DIR, 'registry.ts');
const CREDITS_FILE = join(ICON_DIR, 'CREDITS.json');
const GLYPH_DIR = join(ICON_DIR, 'glyphs');
const BRAND_KIT_FILE = join(ROOT, 'discovery', 'brand_kit.json');
const DEFAULT_BRANDING_FILE = join(ROOT, 'config', 'branding', 'default.json');
const PROJECT_SOURCE_PREFIX = 'Project-authored';
const LICENCE_PREFIX = 'Proprietary, owned by ';
const ICON_OWNER_MAX = 80;
const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/;

const failures = [];
const warnings = [];
const fail = (msg) => failures.push(msg);
const rel = (p) => relative(ROOT, p).split('\\').join('/');

class ParseError extends Error {}

// ------------------------------------------------------------------ tokenizer
const PUNCT = new Set(['{', '}', '[', ']', '(', ')', ',', ':', ';']);
const OP_CHARS = '=<>!&|?+-*%^~.@#';
const REGEX_AFTER_KEYWORDS = new Set([
  'return', 'typeof', 'case', 'do', 'else', 'in', 'of', 'new', 'delete', 'void', 'throw', 'instanceof', 'yield', 'await',
]);
const PAIRS = { '{': '}', '[': ']', '(': ')' };

const lineOf = (src, offset) => src.slice(0, offset).split('\n').length;

function lex(src, file) {
  const n = src.length;
  const tokens = [];
  const bad = (msg, at) => {
    throw new ParseError(`${file}:${lineOf(src, at)}: ${msg}`);
  };

  const skipQuoted = (i) => {
    const q = src[i];
    let j = i + 1;
    while (j < n) {
      const ch = src[j];
      if (ch === '\\') j += 2;
      else if (ch === q) return j + 1;
      else if (ch === '\n') bad('unterminated string', i);
      else j += 1;
    }
    return bad('unterminated string', i);
  };
  const skipTemplateExpr = (i) => {
    let depth = 1;
    let j = i;
    while (j < n) {
      const ch = src[j];
      if (ch === '"' || ch === "'") j = skipQuoted(j);
      else if (ch === '`') j = skipTemplate(j);
      else if (ch === '{') { depth += 1; j += 1; }
      else if (ch === '}') {
        depth -= 1;
        j += 1;
        if (depth === 0) return j;
      } else j += 1;
    }
    return bad('unterminated template expression', i);
  };
  const skipTemplate = (i) => {
    let j = i + 1;
    while (j < n) {
      const ch = src[j];
      if (ch === '\\') j += 2;
      else if (ch === '`') return j + 1;
      else if (ch === '$' && src[j + 1] === '{') j = skipTemplateExpr(j + 2);
      else j += 1;
    }
    return bad('unterminated template literal', i);
  };
  const skipRegex = (i) => {
    let j = i + 1;
    let inClass = false;
    while (j < n) {
      const ch = src[j];
      if (ch === '\\') { j += 2; continue; }
      if (ch === '\n') bad('unterminated regex literal', i);
      if (inClass) {
        if (ch === ']') inClass = false;
      } else if (ch === '[') inClass = true;
      else if (ch === '/') {
        j += 1;
        while (j < n && /[a-z]/i.test(src[j])) j += 1;
        return j;
      }
      j += 1;
    }
    return bad('unterminated regex literal', i);
  };
  const regexAllowed = () => {
    const prev = tokens[tokens.length - 1];
    if (!prev) return true;
    if (prev.type === 'punct') return prev.value !== ')' && prev.value !== ']';
    if (prev.type === 'op') return true;
    if (prev.type === 'ident') return REGEX_AFTER_KEYWORDS.has(prev.value);
    return false;
  };
  const push = (type, start, end) => tokens.push({ type, value: src.slice(start, end), start, end });

  let i = 0;
  while (i < n) {
    const c = src[i];
    const d = src[i + 1];
    if (/\s/.test(c)) { i += 1; continue; }
    if (c === '/' && d === '/') {
      const e = src.indexOf('\n', i);
      i = e === -1 ? n : e;
      continue;
    }
    if (c === '/' && d === '*') {
      const e = src.indexOf('*/', i + 2);
      if (e === -1) bad('unterminated comment', i);
      i = e + 2;
      continue;
    }
    const s = i;
    if (c === '"' || c === "'") { i = skipQuoted(i); push('string', s, i); continue; }
    if (c === '`') { i = skipTemplate(i); push('template', s, i); continue; }
    if (PUNCT.has(c)) { i += 1; push('punct', s, i); continue; }
    if (/[A-Za-z_$]/.test(c)) {
      i += 1;
      while (i < n && /[\w$]/.test(src[i])) i += 1;
      push('ident', s, i);
      continue;
    }
    if (/[0-9]/.test(c)) {
      i += 1;
      while (i < n && /[\w.]/.test(src[i])) i += 1;
      push('num', s, i);
      continue;
    }
    if (c === '/') {
      const prev = tokens[tokens.length - 1];
      // JSX `</tag>` and `/>` are never regex literals.
      const jsx = d === '>' || (prev && prev.type === 'op' && prev.value.endsWith('<') && prev.end === i);
      if (!jsx && regexAllowed()) { i = skipRegex(i); push('regex', s, i); continue; }
      i += 1;
      push('op', s, i);
      continue;
    }
    if (OP_CHARS.includes(c)) {
      i += 1;
      while (i < n && OP_CHARS.includes(src[i])) i += 1;
      push('op', s, i);
      continue;
    }
    i += 1;
    push('other', s, i);
  }
  return tokens;
}

const unquote = (raw) => raw.slice(1, -1).replace(/\\(.)/g, '$1');

/** Object literals with their own literal-valued properties, nesting tracked. Type bodies are skipped. */
function parseObjects(tokens, src, file) {
  const stack = [];
  const objects = [];
  let pendingType = false;
  for (let k = 0; k < tokens.length; k += 1) {
    const t = tokens[k];
    const next = tokens[k + 1];
    if (t.type === 'ident' && next && next.type === 'ident' && t.value === 'interface') pendingType = true;
    if (t.type === 'ident' && t.value === 'type' && next && next.type === 'ident') {
      const after = tokens[k + 2];
      if (after && after.type === 'op' && (after.value.startsWith('=') || after.value.startsWith('<'))) pendingType = true;
    }
    if (t.type === 'punct' && PAIRS[t.value]) {
      const top = stack[stack.length - 1];
      const frame = {
        open: t.value,
        start: t.start,
        props: new Map(),
        parent: [...stack].reverse().find((f) => f.open === '{' && !f.isType) ?? null,
        isType: (t.value === '{' && pendingType) || Boolean(top && top.isType),
      };
      if (t.value === '{') {
        pendingType = false;
        if (!frame.isType) objects.push(frame);
      }
      stack.push(frame);
      continue;
    }
    if (t.type === 'punct' && (t.value === '}' || t.value === ']' || t.value === ')')) {
      const frame = stack.pop();
      if (!frame || PAIRS[frame.open] !== t.value) {
        throw new ParseError(`${file}:${lineOf(src, t.start)}: unbalanced '${t.value}'`);
      }
      frame.end = t.end;
      continue;
    }
    const top = stack[stack.length - 1];
    if (!top || top.open !== '{' || top.isType || (t.type !== 'ident' && t.type !== 'string')) continue;
    const prev = tokens[k - 1];
    if (!prev || prev.type !== 'punct' || (prev.value !== '{' && prev.value !== ',')) continue;
    if (!next || next.type !== 'punct' || next.value !== ':') continue;
    const key = t.type === 'string' ? unquote(t.value) : t.value;
    const v = tokens[k + 2];
    const after = tokens[k + 3];
    const ends =
      after &&
      ((after.type === 'punct' && (after.value === ',' || after.value === '}')) ||
        (after.type === 'ident' && (after.value === 'as' || after.value === 'satisfies')));
    top.props.set(key, { literal: v && v.type === 'string' && ends ? unquote(v.value) : null, start: t.start });
  }
  if (stack.length) throw new ParseError(`${file}:${lineOf(src, stack[stack.length - 1].start)}: unclosed '${stack[stack.length - 1].open}'`);
  return objects;
}

// ------------------------------------------------------------------ brand kit
function loadBrandColors() {
  const kit = JSON.parse(readFileSync(BRAND_KIT_FILE, 'utf8'));
  const byKey = new Map();
  const walk = (node, prefix) => {
    if (typeof node === 'string') {
      if (/^#[0-9a-f]{6}$/i.test(node) && prefix) byKey.set(prefix, node.toLowerCase());
    } else if (node && typeof node === 'object' && !Array.isArray(node)) {
      for (const [k, v] of Object.entries(node)) walk(v, prefix ? `${prefix}.${k}` : k);
    }
  };
  walk(kit, '');
  return { byKey, values: new Set(byKey.values()) };
}

// ------------------------------------------------------------------ navigation.ts
function readNavigation() {
  const src = readFileSync(NAV_FILE, 'utf8');
  const file = rel(NAV_FILE);
  const objects = parseObjects(lex(src, file), src, file);
  const sections = new Set(objects.filter((o) => o.props.has('title') && o.props.has('items')));
  const items = [];
  for (const o of objects) {
    if (!o.props.has('label') || !o.props.has('to')) continue;
    let section = o.parent;
    while (section && !sections.has(section)) section = section.parent;
    const labelProp = o.props.get('label');
    const labelLine = src.slice(labelProp.start).split('\n')[0];
    const shownLabel =
      labelProp.literal ?? ([...labelLine.matchAll(/'([^']*)'|"([^"]*)"/g)].map((m) => m[1] ?? m[2]).join(' / ') || '(dynamic label)');
    const sectionName = section ? section.props.get('id')?.literal ?? section.props.get('title')?.literal ?? '?' : '(no section)';
    items.push({
      idProp: o.props.get('id'),
      label: shownLabel,
      section: sectionName,
      where: `${file}:${lineOf(src, o.start)}`,
    });
  }
  if (sections.size === 0 || items.length === 0) {
    throw new ParseError(`${file}: found ${sections.size} sections and ${items.length} items; expected object literals with title/items and label/to`);
  }
  return items;
}

// ------------------------------------------------------------------ registry.ts
const START = 'menu-icons:registry:start';
const END = 'menu-icons:registry:end';
const ENTRY =
  /(?:'([^']+)'|"([^"]+)"|([A-Za-z_$][\w$]*))\s*:\s*\{\s*glyph\s*:\s*([A-Za-z_$][\w$]*)\s*,\s*fill\s*:\s*\[([^\]]*)\]\s*,?\s*\}\s*,?/g;

function readRegistry() {
  const src = readFileSync(REGISTRY_FILE, 'utf8');
  const file = rel(REGISTRY_FILE);
  const s = src.indexOf(START);
  const e = src.indexOf(END);
  if (s === -1 || e === -1 || e < s) throw new ParseError(`${file}: missing '// ${START}' / '// ${END}' markers`);
  const blockStart = src.indexOf('\n', s) + 1;
  const blockEnd = src.lastIndexOf('\n', e);
  const block = src
    .slice(blockStart, blockEnd)
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/\/\/[^\n]*/g, ' ');

  const entries = [];
  for (const m of block.matchAll(ENTRY)) {
    const id = m[1] ?? m[2] ?? m[3];
    const fillParts = m[5].split(',').map((p) => p.trim()).filter(Boolean);
    const fill = [];
    for (const part of fillParts) {
      const q = /^(['"])([^'"]+)\1$/.exec(part);
      if (q) fill.push(q[2]);
      else fail(`registry entry '${id}': fill value ${part} is not a quoted Brand_Kit colour key`);
    }
    if (fill.length === 0) fail(`registry entry '${id}': fill is empty`);
    entries.push({ id, glyph: m[4], fill });
  }
  const leftover = block.replace(ENTRY, '').trim();
  if (leftover) throw new ParseError(`${file}: cannot parse registry text between markers: ${leftover.slice(0, 120)}`);
  if (entries.length === 0) throw new ParseError(`${file}: no registry entries between markers`);

  const glyphFiles = new Map();
  for (const m of src.matchAll(/import\s*\{([^}]*)\}\s*from\s*['"]\.\/glyphs\/([^'"]+)['"]/g)) {
    for (const spec of m[1].split(',').map((x) => x.trim()).filter(Boolean)) {
      if (spec.startsWith('type ')) continue;
      const local = spec.split(/\s+as\s+/).pop().trim();
      const exported = spec.split(/\s+as\s+/)[0].trim();
      glyphFiles.set(local, { icon: m[2].replace(/\.(tsx|ts)$/, ''), exported });
    }
  }
  return { entries, glyphFiles };
}

// ------------------------------------------------------------------ glyph files and credits
function listGlyphFiles() {
  if (!existsSync(GLYPH_DIR)) return [];
  return readdirSync(GLYPH_DIR)
    .filter((f) => f.endsWith('.tsx') && !/\.test\.tsx$/.test(f))
    .map((f) => join(GLYPH_DIR, f));
}

function shapeSignature(src) {
  return [...src.matchAll(/<(path|rect|circle|ellipse|line|polyline|polygon)\b[^>]*>/g)]
    .map((m) => m[0].replace(/\s+/g, ' ').replace(/\s*\/?>$/, ''))
    .sort()
    .join('|');
}

/** Reads fields.icon_owner from Default_Branding. Returns the trimmed owner, or null after a failure. */
function loadIconOwner() {
  let data;
  try {
    data = JSON.parse(readFileSync(DEFAULT_BRANDING_FILE, 'utf8'));
  } catch (err) {
    fail(`${rel(DEFAULT_BRANDING_FILE)}: cannot read Default_Branding (${err.message}); icon_owner is unknown`);
    return null;
  }
  const raw = data && data.fields ? data.fields.icon_owner : undefined;
  let reason = null;
  if (raw === undefined) reason = 'icon_owner is missing';
  else if (typeof raw !== 'string') reason = 'icon_owner must be a string';
  else {
    const owner = raw.trim();
    if (!owner) reason = 'icon_owner is empty or whitespace-only';
    else if ([...owner].length > ICON_OWNER_MAX) reason = `icon_owner is longer than ${ICON_OWNER_MAX} characters`;
    else if (CONTROL_CHARS.test(owner)) reason = 'icon_owner contains control characters';
    else return owner;
  }
  fail(`${rel(DEFAULT_BRANDING_FILE)}: ${reason}; the operator sets fields.icon_owner (Req 28.7)`);
  return null;
}
function checkCredits(glyphPaths, owner) {
  let credits;
  try {
    credits = JSON.parse(readFileSync(CREDITS_FILE, 'utf8'));
  } catch (err) {
    fail(`${rel(CREDITS_FILE)}: cannot read credits (${err.message})`);
    return;
  }
  if (!Array.isArray(credits)) {
    fail(`${rel(CREDITS_FILE)}: must be a JSON array of {icon, source, licence, licence_url}`);
    return;
  }
  const byIcon = new Map();
  credits.forEach((entry, i) => {
    const name = entry && typeof entry.icon === 'string' && entry.icon.trim() ? entry.icon.trim() : `#${i}`;
    for (const field of ['icon', 'source', 'licence']) {
      if (!entry || typeof entry[field] !== 'string' || !entry[field].trim()) {
        fail(`credits entry ${name}: missing or empty '${field}'`);
      }
    }
    // licence_url is optional (Req 28.3): absent, empty or whitespace-only passes.
    if (entry && entry.licence_url !== undefined) {
      if (typeof entry.licence_url !== 'string') {
        fail(`credits entry ${name}: licence_url must be a string when present`);
      } else if (entry.licence_url.trim() && !/^https?:\/\/\S+$/.test(entry.licence_url)) {
        fail(`credits entry ${name}: licence_url is not an http(s) URL`);
      }
    }
    // Project-authored entries name the Icon_Owner exactly (Req 28.1, 28.4). Without a usable owner
    // the licence cannot match, so the entry fails and the owner failure above explains why.
    if (entry && typeof entry.source === 'string' && entry.source.startsWith(PROJECT_SOURCE_PREFIX)) {
      const licence = typeof entry.licence === 'string' ? entry.licence.trim() : '';
      if (owner === null) {
        fail(`credits entry ${name}: licence cannot be checked because icon_owner is not usable`);
      } else if (licence !== `${LICENCE_PREFIX}${owner}`) {
        const found = licence.startsWith(LICENCE_PREFIX) ? licence.slice(LICENCE_PREFIX.length).trim() : licence;
        fail(`credits entry ${name}: licence owner found "${found}", expected "${owner}" (licence must be "${LICENCE_PREFIX}${owner}")`);
      }
    }
    if (byIcon.has(name)) fail(`credits entry ${name}: listed more than once`);
    byIcon.set(name, entry);
  });
  const glyphNames = new Set(glyphPaths.map((p) => basename(p, '.tsx')));
  for (const icon of glyphNames) {
    if (!byIcon.has(icon)) fail(`glyph '${icon}' (${rel(join(GLYPH_DIR, `${icon}.tsx`))}) has no entry in ${rel(CREDITS_FILE)}`);
  }
  for (const icon of byIcon.keys()) {
    if (!icon.startsWith('#') && !glyphNames.has(icon)) warnings.push(`credits entry ${icon} has no glyph file`);
  }
}

// ------------------------------------------------------------------ colour literals in source
const COLOR_ATTRS = new Set(['fill', 'stroke', 'stopColor', 'color', 'floodColor', 'lightingColor']);
const KEY_PATTERN = /^(colors|logo_colors|subject_themes)\.[\w.]+$/;

function checkSourceColors(brand) {
  const files = [
    ...readdirSync(ICON_DIR).filter((f) => /\.(ts|tsx)$/.test(f)).map((f) => join(ICON_DIR, f)),
    ...(existsSync(GLYPH_DIR) ? readdirSync(GLYPH_DIR).filter((f) => /\.(ts|tsx)$/.test(f)).map((f) => join(GLYPH_DIR, f)) : []),
  ].filter((f) => !/\.test\.(ts|tsx)$/.test(f));

  for (const path of files) {
    const src = readFileSync(path, 'utf8');
    const file = rel(path);
    let tokens;
    try {
      tokens = lex(src, file);
    } catch (err) {
      fail(err.message);
      continue;
    }
    tokens.forEach((t, k) => {
      if (t.type !== 'string' && t.type !== 'template') return;
      const where = `${file}:${lineOf(src, t.start)}`;
      for (const m of t.value.matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
        if (!brand.values.has(m[0].toLowerCase())) fail(`${where}: colour ${m[0]} is not a Brand_Kit colour`);
      }
      if (/\b(rgba?|hsla?|hwb|lab|lch|oklab|oklch)\s*\(/i.test(t.value)) fail(`${where}: functional colour ${t.value} is not allowed; use a Brand_Kit key`);
      const value = t.type === 'string' ? unquote(t.value) : null;
      if (value && KEY_PATTERN.test(value) && !brand.byKey.has(value)) fail(`${where}: '${value}' is not a Brand_Kit colour key`);
      const attr = tokens[k - 2];
      const eq = tokens[k - 1];
      if (value !== null && eq && eq.type === 'op' && eq.value === '=' && attr && attr.type === 'ident' && COLOR_ATTRS.has(attr.value)) {
        if (value !== 'none' && !/^url\(#/.test(value) && !brand.values.has(value.toLowerCase())) {
          fail(`${where}: ${attr.value}="${value}" is not a Brand_Kit colour`);
        }
      }
    });
  }
}

// ------------------------------------------------------------------ main
function main() {
  const brand = loadBrandColors();
  const navItems = readNavigation();
  const { entries, glyphFiles } = readRegistry();
  const registry = new Map();
  for (const entry of entries) {
    if (registry.has(entry.id)) fail(`registry entry '${entry.id}' is defined more than once`);
    registry.set(entry.id, entry);
  }

  // 1. every nav item has an id with a registry entry
  const used = [];
  for (const item of navItems) {
    const name = `nav item "${item.label}" (section ${item.section}, ${item.where})`;
    if (!item.idProp) { fail(`${name} has no \`id\`, so no Menu_Icon is assigned`); continue; }
    if (item.idProp.literal === null) { fail(`${name}: \`id\` must be a string literal`); continue; }
    const entry = registry.get(item.idProp.literal);
    if (!entry) { fail(`${name}: no Menu_Icon registered for id '${item.idProp.literal}'`); continue; }
    used.push({ ...item, id: item.idProp.literal, entry });
  }
  if (used.length > 0) {
    for (const id of registry.keys()) {
      if (!navItems.some((i) => i.idProp?.literal === id)) warnings.push(`registry entry '${id}' matches no navigation item`);
    }
  }

  // 4a. fill keys resolve to Brand_Kit colours
  const resolvedFill = new Map();
  for (const entry of entries) {
    const hexes = entry.fill.map((key) => {
      const hex = brand.byKey.get(key);
      if (!hex) fail(`registry entry '${entry.id}': fill colour '${key}' is not in the Brand_Kit`);
      return hex ?? key;
    });
    resolvedFill.set(entry.id, hexes.join('>'));
  }

  // 2. glyphs: mapped to files, used once, drawn differently
  const glyphPaths = listGlyphFiles();
  const glyphUsers = new Map();
  const iconOwner = loadIconOwner();
  for (const entry of entries) {
    const src = glyphFiles.get(entry.glyph);
    if (!src) { fail(`registry entry '${entry.id}': glyph ${entry.glyph} is not imported from './glyphs/<icon>'`); continue; }
    const path = join(GLYPH_DIR, `${src.icon}.tsx`);
    if (!existsSync(path)) fail(`registry entry '${entry.id}': glyph file ${rel(path)} does not exist`);
    else if (!new RegExp(`export\\s+(function|const)\\s+${src.exported}\\b`).test(readFileSync(path, 'utf8'))) {
      fail(`registry entry '${entry.id}': ${rel(path)} does not export ${src.exported}`);
    }
    const key = src.icon;
    glyphUsers.set(key, [...(glyphUsers.get(key) ?? []), entry.id]);
  }
  for (const [icon, ids] of glyphUsers) {
    if (ids.length > 1) fail(`glyph '${icon}' is used by more than one item: ${ids.join(', ')}`);
  }
  const signatures = new Map();
  for (const path of glyphPaths) {
    const sig = shapeSignature(readFileSync(path, 'utf8'));
    const icon = basename(path, '.tsx');
    if (!sig) { fail(`glyph '${icon}' (${rel(path)}) draws no SVG shapes`); continue; }
    if (signatures.has(sig)) fail(`glyphs '${signatures.get(sig)}' and '${icon}' draw identical shapes`);
    else signatures.set(sig, icon);
  }

  // 3. fills unique within a section
  const bySection = new Map();
  for (const item of used) bySection.set(item.section, [...(bySection.get(item.section) ?? []), item]);
  for (const [section, items] of bySection) {
    const seen = new Map();
    for (const item of items) {
      const fill = resolvedFill.get(item.id);
      if (seen.has(fill)) fail(`section ${section}: items '${seen.get(fill)}' and '${item.id}' share the fill ${fill}`);
      else seen.set(fill, item.id);
    }
  }

  // 4b. colour literals and keys anywhere in menuIcons/ source
  checkSourceColors(brand);

  // 5. credits
  checkCredits(glyphPaths, iconOwner);

  for (const w of warnings) console.warn(`WARN  ${w}`);
  if (failures.length) {
    for (const f of failures) console.error(`FAIL  ${f}`);
    console.error(`\ncheck-menu-icons: ${failures.length} problem(s) found.`);
    process.exitCode = 1;
  } else {
    console.log(`check-menu-icons: OK (${used.length} navigation items, ${glyphPaths.length} glyphs, all colours from the Brand_Kit).`);
  }
}

try {
  main();
} catch (err) {
  console.error(`FAIL  ${err instanceof ParseError ? err.message : err.stack ?? err}`);
  console.error('\ncheck-menu-icons: could not read the menu icon sources (see the format notes at the top of this script).');
  process.exitCode = 1;
}
