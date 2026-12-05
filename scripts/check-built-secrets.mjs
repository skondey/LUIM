#!/usr/bin/env node
/**
 * Dependency-free safety check for the built frontend bundle.
 *
 * This is a local/CI complement to gitleaks. It rejects server-only
 * configuration names and common provider-secret assignments without printing
 * the matching content. The scan needs no deployment credentials.
 *
 * Usage: node scripts/check-built-secrets.mjs [build directory, default frontend/dist]
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const SERVER_SECRET_NAMES = [
  'DATABASE_URL',
  'REDIS_URL',
  'POSTGRES_PASSWORD',
  'JWT_SECRET',
  'SECRET_KEY',
  'LUIM_SIGNING_KEY',
  'LUIM_DATA_KEK',
  'LUIM_INDEX_KEY',
  'SMTP_PASSWORD',
  'SMTP_USERNAME',
  'BOOTSTRAP_ADMIN_PASSWORD',
  'SUPABASE_SERVICE_ROLE_KEY',
  'STRIPE_SECRET_KEY',
  'STRIPE_WEBHOOK_SECRET',
  'ELEVENLABS_API_KEY',
  'ANTHROPIC_API_KEY',
  'OPENAI_API_KEY',
  'REPLICATE_API_TOKEN',
];
const SECRET_NAME_PATTERN = new RegExp(`\\b(?:${SERVER_SECRET_NAMES.join('|')})\\b`, 'i');
const SECRET_ASSIGNMENT_PATTERN = /\b(?:api[_-]?key|secret|password|token)\b\s*[:=]\s*["']?[A-Za-z0-9_+/=-]{20,}/i;

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? walk(path) : [path];
  });
}

function scanFile(distDir, absolutePath) {
  const file = relative(distDir, absolutePath).split(sep).join('/');
  const text = readFileSync(absolutePath, 'utf8');
  const problems = [];
  text.split(/\r?\n/).forEach((line, index) => {
    if (SECRET_NAME_PATTERN.test(line) || SECRET_ASSIGNMENT_PATTERN.test(line)) {
      problems.push(`FAIL ${file}:${index + 1}: server secret or credential-like value in built bundle`);
    }
  });
  return problems;
}

export function checkBuiltSecrets(distDir) {
  if (!existsSync(distDir) || !statSync(distDir).isDirectory()) {
    return { scanned: 0, problems: [`FAIL ${distDir}: build directory not found`] };
  }
  const files = walk(distDir).sort();
  if (files.length === 0) {
    return { scanned: 0, problems: [`FAIL ${distDir}: build directory is empty`] };
  }
  const problems = files.flatMap((file) => scanFile(distDir, file));
  return { scanned: files.length, problems };
}

const isMain = process.argv[1] !== undefined && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isMain) {
  const distDir = resolve(process.argv[2] ?? join(ROOT, 'frontend', 'dist'));
  const { scanned, problems } = checkBuiltSecrets(distDir);
  if (problems.length > 0) {
    console.log(problems.join('\n'));
    console.log(`check-built-secrets: ${problems.length} problem(s) in ${scanned} files`);
    process.exit(1);
  }
  console.log(`check-built-secrets: OK (${scanned} files)`);
}
