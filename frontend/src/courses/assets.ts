/**
 * Asset index helpers for GET /api/courses/{slug}.
 *
 * The backend returns `assets: [{key: "courses/<slug>/quizzes/s01-quiz.json",
 * path: "quizzes/s01-quiz.json"}]`. Paths are normalised defensively (backslashes,
 * leading `./` or `/`, duplicate slashes, a `courses/<slug>/` prefix) so lookups such
 * as `has("quizzes/s01-quiz.json")` work whichever form a storage backend produces.
 */

export function normalizeAssetPath(path: string, slug: string): string {
  const p = path.replace(/\\/g, '/').replace(/\/{2,}/g, '/').replace(/^(\.\/|\/)+/, '');
  const prefix = `courses/${slug}/`;
  return slug && p.startsWith(prefix) ? p.slice(prefix.length) : p;
}

/** Normalised set of relative asset paths, built from both `path` and `key`. */
export function assetPathSet(assets: readonly { key?: string; path?: string }[], slug: string): Set<string> {
  const out = new Set<string>();
  for (const a of assets) {
    if (a.path) out.add(normalizeAssetPath(a.path, slug));
    else if (a.key) out.add(normalizeAssetPath(a.key, slug));
  }
  return out;
}
