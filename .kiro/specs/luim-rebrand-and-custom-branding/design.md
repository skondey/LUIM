# Design Document: LUIM Rebrand and Custom Branding

## Overview

This design renames the Platform to LUIM, replaces the signed-in `Layout.tsx` with a Dashboard_Shell that follows the Reference_Design in `design/luim/`, and makes branding configurable at three levels (Default_Branding file, Org_Branding, User_Branding_Override). It also adds the server-side learning records that the new dashboard needs (Lesson_Completions, Learning_Events, Saved_List, goals, completion dates), so no number in the UI is invented.

The full LUIM Logo (`design/luim/assets/logo.png`) becomes the `logo` Branding_Field (with `logo_alt`). It replaces every Desert Diamond full logo: sign-in and sign-up pages, the Public_Pages header, the page hero, video title cards, outros and thumbnails, the README header and the Brand_Kit `full_color`, `black` and `white` variants. `brand.png` stays the Brand_Mark and the Hero_Art.

The code package is renamed from `ddi_ai` to `luim` (Requirement 34), with the `luim` CLI, `LUIM_` env names that fall back to the `DDI_` names, `luim`-based Docker names and unchanged Internal_Identifiers and Stable_Legacy_Names. Implementation agents can edit and create files but cannot run commands or move directories, so the directory move and the bulk import rewrite are done by one deterministic script, `scripts/rename_package.py`, that the operator runs once at the end (Part I).

It extends `.kiro/specs/paid-access-security-and-assistant` (Access_Gate, Audit_Log, CSRF, envelope encryption, PII_Inventory, CI) and `.kiro/specs/luim-autonomous-course-creator` (Brand_Kit, Video_Pipeline). Their guarantees stay in force.

**Paths in this document.** Module paths are written as `ddi_ai/…` because every part except the final rename script is implemented under the current package directory. The script moves them to `luim/…` with the same relative paths (Req 34.1).

| Part | New / changed code | Requirements |
|---|---|---|
| A Default_Branding and Branding_Service | `config/branding/` (new), `ddi_ai/branding/` (new), Default images read in place from `design/luim/assets/` | 3, 21, 22, 24, 25, 26 |
| B Contrast and derived colours | `ddi_ai/branding/contrast.py`, `derive.py`, `frontend/src/branding/contrast.ts`, `derive.ts`, shared JSON tables | 7.4, 7.5, 21.10, 22.4–22.9, 29.2, 29.4 |
| C Brand_Assets | `ddi_ai/branding/assets.py` (roles `logo`, `brand_mark`, `hero_art`), asset routes, GC job, `logo_plate` rule | 23, 26.8 |
| D API endpoints | `ddi_ai/api/routers/branding.py`, `learning.py`, `search.py` (new), `me.py`, `access.py` (changed) | 8.5, 10, 12, 15, 17, 19, 20, 22–24 |
| E Learning records | `ddi_ai/learning/` (new) | 9, 10, 12, 13, 15, 17, 19, 20 |
| F Frontend | `frontend/src/shell/`, `views/`, `branding/`, `storage/` (new); `Layout.tsx` removed; Logo in the Public_Pages header | 2.11, 6, 7, 8, 9, 11–14, 16–20, 25, 26, 29, 30, 31 |
| G Video pipeline | `ddi_ai/branding/render.py`, `ddi_ai/brand/kit.py`, `ddi_ai/brand/logo_variants.py` (new), `video_pipeline/slides.py`, thumbnail and demo code | 1.9, 2.2, 2.10, 3.6, 27 |
| H Rebrand mechanics | `scripts/check_brand_literals.py` (new), `ddi_ai/branding/check_images.py` (new), `scripts/check-menu-icons.mjs`, `accounts/mfa.py`, `voice_verification.py`, emails, docs and README header, `discovery/` | 1, 2, 3.10, 4, 5, 28 |
| I Package rename | `ddi_ai/config/env_names.py`, `ddi_ai/compat/legacy_names.py`, `ddi_ai/cli/legacy_alias.py` (new); `scripts/rename_package.py`, `scripts/check_package_rename.py`, `scripts/package_rename_common.py`, `scripts/package_rename_allowlist.json`, `scripts/gen_legacy_fixtures.py` (new); compose files, Dockerfiles, Caddyfile, CI, monitoring, backup scripts, `pyproject.toml` | 1.5, 32.10, 34 |
| Migration and CI (Data Models, Testing Strategy) | `migrations/versions/20270115_0012_branding_and_learning.py`, `.github/workflows/ci.yml` | 32, 33 |

### Key design decisions

1. **One Default_Branding data file is the source for every default.** `config/branding/default.json` (schema version 1) references its images in place: `design/luim/assets/logo.png` for `logo` and `design/luim/assets/brand.png` for `brand_mark` and `hero_art` (Req 3.2), with paths relative to the repository root. The backend loads and validates it at startup. The frontend bundles the same file and images through Vite aliases for the first frame. `discovery/brand_kit.json` and the `assets/brand/` images become generated files built from it by `python -m ddi_ai.branding.build_kit`, and a check fails when the committed outputs differ from the generated ones.
2. **Resolution is a pure function.** `resolve_effective(default, org, override)` returns every field with its source. Locks, empty-is-set, list-as-one-field and the Req 22.10 colour fallback all live in that function, so they are property-testable without a database.
3. **One contrast algorithm, two languages, bit-identical.** Both implementations read the same 256-entry sRGB-to-linear table (`config/branding/srgb_linear.json`) and use the same operation order, so Python and TypeScript produce the same IEEE-754 doubles. Ratios are compared unrounded and reported rounded down to 2 decimal places. `ddi_ai/brand/kit.py` `contrast_ratio` delegates to the shared module.
4. **Derived colours are formulas over the Theme_Tokens.** Gradients, hover, active item, glows, field borders and subdued labels are computed by `derive_palette(tokens)` in both languages. Text and border roles end with the Req 29.2 lightness procedure, so they reach their ratio whenever any lightness can. Component and style code reference CSS custom properties only.
5. **CSS custom properties are set through the CSSOM.** `document.documentElement.style.setProperty('--luim-accent', value)` is not governed by `style-src` (only `<style>` elements, `style` attributes, `setAttribute('style')` and `cssText` are). No CSP directive changes and no `'unsafe-inline'` is needed. The CSP end-to-end test runs the build under a stricter `style-src 'self'` to prove it.
6. **Fonts are vendored TTF files used by both the browser and Pillow.** Req 27.10 needs the same file for the dashboard and the renderer. Pillow reads TTF reliably; WOFF2 support depends on how FreeType was built. The repository already vendors Fraunces and Inter as variable TTF with OFL licences in `assets/fonts/`. DM Sans and Manrope are added the same way.
7. **The Display_Name reuses the existing encrypted column.** `users.display_name_ct` (envelope DEK `profile`, AAD `users.display_name_ct.<id>`) already exists, is filled at sign-up, and is already covered by export, deletion and the PII_Inventory. No new column is added. See decision (m).
8. **Render_Branding_Snapshot is a typed field on the run.** `GenerationRun.render_branding_snapshot` travels in the Redis checkpoint with the rest of the run and maps to a new nullable JSONB column `generation_runs.render_branding_snapshot`. The snapshot copies the Logo and Brand_Mark files and their derived variants into run storage, so later Org changes, resets, Default file replacements or asset garbage collection never change a resumed render.
9. **The Dashboard_Shell checks access per view, inside the shell.** `RequireAccess` moves inside the shell around the `<Outlet>`, so Access_Gate denials and purchase prompts render in the Main_Area with the Sidebar visible (Req 8.10). Sign-in, email verification, MFA enrolment and terms re-acceptance still redirect.
10. **Storage_Key_Migrator runs synchronously in `main.tsx` before `createRoot().render()`.** No component can read a preference before migration.
11. **Logo variants are alpha-aware.** When the Logo has real transparency, `black` and `white` are recolours (every RGB value set to black or white, alpha kept byte for byte). When the Logo is opaque (for example a dark starfield), a recolour would be a filled rectangle, so `black` and `white` are pixel copies of the full-colour image marked `plated`, and visibility comes from the plate fallback of `pick_logo`. The existing `prepare_logo` keying and trimming is not used for the Logo, because Req 3.6 requires the same pixels, dimensions and alpha as the source.
12. **The package rename is one operator-run script, run last.** Everything that does not need the moved directory is written first as normal code under `ddi_ai/`, in a form that works before and after the move: the env-name fallback, the CLI alias, the Stable_Legacy_Name registry, Celery task name pinning, cache-key compatibility, compose and CI names, docs, the Package_Rename_Check and the rename script itself. `scripts/rename_package.py` then performs `git mv ddi_ai luim`, rewrites the remaining `ddi_ai` and `ddi-ai` text outside the allowlist, and enables the guarded CI checks. It supports `--dry-run` and `--check`, is idempotent and writes nothing outside the repository (Part I).
13. **Env names are canonicalised at one boundary.** `env_names.canonicalise(env)` maps every `DDI_` variable to its LUIM_Env_Name before any reader sees the environment, applies the LUIM-wins precedence and returns value-free warnings. The loader and the few direct readers only know LUIM names, so the precedence and metamorphic properties of Req 34.8 are properties of one pure function.
14. **Stable_Legacy_Names live in one registry module.** `ddi_ai/compat/legacy_names.py` defines every kept name that contains `ddi_ai` or `ddi-ai` (Celery task name, audit logger, legacy package name for cache keys, export format, backup prefix). Call sites import the constants, so the Package_Rename_Check and the rename script need allowlist entries in one file instead of many.
15. **Compatibility_Shim is not kept by default.** Stored values that name `ddi_ai.` paths are handled by the registry's path mapping (cache keys) and by pinned names (Celery). Without a shim, `import ddi_ai` fails after the rename, which the Package_Rename_Check enforces. Part I describes the shim for the case where the owner chooses to keep it (Open Question 18).

### Research findings that inform the design

- **CSP and the CSSOM.** MDN's `style-src` reference states that inline `<style>` blocks, `style` attributes, `setAttribute("style", …)` and `cssText` assignments are blocked without `'unsafe-inline'`, while setting properties on an element's `style` object is not blocked. React applies `style` props through the same CSSOM property API, and uses `style.setProperty` for names starting with `--`. [MDN: CSP style-src](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/style-src)
- **Current CSPs.** `frontend/nginx.conf` sends `default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; connect-src 'self' wss:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`. `ddi_ai/security/headers.py` sends `style-src 'self'` (no `'unsafe-inline'`) and `img-src 'self' data:`. Fonts fall under `default-src 'self'` in both, so self-hosted fonts need no new directive. The design leaves both policies unchanged.
- **WCAG 2.1 relative luminance and contrast** use the sRGB linearisation with the 0.04045 threshold and the coefficients 0.2126, 0.7152, 0.0722. This is the formula already in `ddi_ai/brand/kit.py` and `frontend/src/components/layout/menuIcons/contrast.ts`. [W3C: relative luminance](https://www.w3.org/TR/WCAG21/#dfn-relative-luminance)
- **TOTP issuer.** In `ddi_ai/accounts/mfa.py`, `ISSUER` is used only by `provisioning_uri()` and stored on `MfaService.issuer` for enrolment. `verify()` computes codes from the decrypted secret and the time step (`VALID_WINDOW = 1`, `mfa_last_step` replay guard) and never reads the issuer. Changing the issuer therefore cannot invalidate existing enrolments (Req 4.2).
- **Voice clone recognition** lives in `voice_verification.py`: `APP_CLONE_DESCRIPTION_PREFIX = "Luim voice profile "` and two `clone_verified_voice(..., description=f"Luim voice profile {profile_id}")` calls.
- **Runs** are persisted as JSON in the Redis checkpoint store (`RedisStateManager`, one key per run). `ddi_ai/storage/run_repository.py` maps the same model to `generation_runs`.
- **Fonts.** `assets/fonts/` already holds `Fraunces[SOFT,WONK,opsz,wght].ttf`, `Inter[opsz,wght].ttf`, their italics and `*-OFL.txt`. `find_fonts()` looks there by glob. DM Sans and Manrope are published under the SIL Open Font License in the `google/fonts` repository as variable TTF files.
- **Logo preparation and contrast.** `ddi_ai/brand/prepare_logos.py` keys out an opaque background (sampled from the four corners) and trims to the content box. That changes pixels and dimensions, so it cannot produce the Req 3.6 variants, and a starfield has no uniform corner colour to key out. Its `has_real_alpha` (minimum alpha below 250), `recolor_white` (RGB set to white, alpha kept) and `sample_logo_colors` (most frequent warm and cool colour after a 32-colour quantize) are reusable. `pick_logo` in `ddi_ai/brand/kit.py` scores each variant by one representative colour (`logo_colors.blue` for `full_color`, `#000000` for `black`, `text_on_dark` for `white`) against the background and returns `full_color` with `needs_plate=True` when no variant reaches 3:1.
- **Environment loading.** `ddi_ai/config/loader.py` reads `LUIM__SECTION__KEY` overrides (`ENV_PREFIX = "LUIM__"`), a `FLAT_ENV_MAP` with `LUIM_SIGNING_KEY`, `LUIM_WEBHOOK_SECRET`, `LUIM_DATA_KEK` and `LUIM_INDEX_KEY`, `LUIM_PROFILE` in `resolve_profile`, and `LUIM_CONFIG_DIR`. Keys are upper-cased and blank values are skipped. Outside the loader, `api/app.py` reads `LUIM_RATE_LIMIT_PER_MINUTE`, `LUIM_API_KEYS` and `LUIM_API_KEY_REQUIRED`, `accounts/device.py` reads `LUIM_GEOIP_CITY_DB`, and `pacing/preflight.py` matches the prefixes `LUIM__PACING__` and `LUIM__VIDEO__DEMO__`. Tests read `LUIM_E2E`, `LUIM_E2E_UI_URL`, `LUIM_UPDATE_SNAPSHOT`, `LUIM_UPDATE_GOLDEN` and `LUIM_TEST_DIND`. The Dockerfile sets `ENV LUIM_PROFILE=prod`.
- **Celery.** `workers/celery_app.py` uses the JSON serializer for tasks and results, so a queued message carries only the task name and JSON arguments. Every task is registered with an explicit `name=`: `ddi_ai.scripts.generate_lesson_script` and names under `auth.`, `billing.`, `privacy.` and `security.`. The Celery app main name is `"ddi_ai"`; it only affects tasks without an explicit name.
- **Stored module paths.** The only module path written into stored data is the LLM cache key: `CachedLLMClient.complete_json` hashes `schema_name=f"{schema.__module__}.{schema.__qualname__}"`. Run checkpoints are `GenerationRun.to_json()` under `ddi:run:<id>` and carry no module paths.
- **Other names containing "ddi".** `AUDIT_GENESIS_SEED = "ddi-ai-audit-genesis"` (`db/tables.py`, frozen in migration 0006) seeds the audit hash chain, and `ddi-ai:dek:<category>` is the wrapped-DEK AAD (`security/crypto.py`). `X-DDI-Timestamp` accompanies `X-DDI-Signature` (`agents/publisher.py`). The Prometheus metrics are `ddi_http_requests_total`, `ddi_http_request_duration_seconds`, `ddi_run_phase_duration_seconds`, `ddi_run_failures_total` and `ddi_llm_cost_usd_total` (`api/metrics.py`), scraped as job `ddi-api`. Trigger guards read the Postgres settings `ddi.audit_purge` and `ddi.ledger_erase`. Privacy exports carry `"format": "ddi-ai-export"`. `scripts/backup.sh` writes `ddi-ai-db-<stamp>.dump`, `ddi-ai-storage-<stamp>.tar.gz` and `ddi-ai-<stamp>.sha256`, prunes `ddi-ai-*` and `restore.sh` reads the same names. Sandboxes use the resource prefix `ddi-sbx-` and pass `LUIM_REGISTRY` into lab containers. The dev database password default is `ddi_ai_dev_password` (`config/base.yaml`, `.env.example`, `docker-compose.yml`, `config/schema.py`), and existing dev volumes were initialised with it.
- **Compose interpolation.** Docker Compose supports nested defaults such as `${VARIABLE:-${FOO:-default}}`, so each compose variable can read its `LUIM_` name, then its `DDI_` name, then the old default. [Docker: Compose interpolation](https://docs.docker.com/reference/compose-file/interpolation/)
- **Monitoring.** `docker-compose.monitoring.yml` joins the external network `ddi-edge` and names its own network `ddi-monitoring`; the Grafana dashboard has uid `ddi-ai-api`, title "Luim API" and tag `ddi-ai`, and its provisioning file is `monitoring/grafana/provisioning/dashboards/ddi-ai.yml`.

Content from these sources was rephrased for compliance with licensing restrictions.

### Decisions on open points

The requirements stay unchanged. The table states how this design resolves each inconsistency found during review, and whether a requirements edit is recommended so that the text matches the design. Items (a) to (j) were flagged in the requirements review; (k) to (r) were found while writing this design; (s) to (ad) were found while adding Requirement 34 and the Logo.

| # | Point | Resolution in this design | Requirements edit? |
|---|---|---|---|
| a | Environment_Badge at 651–950 px (Req 7.2 vs 30.3) | Req 30.3 and 30.4 win: the badge renders only at ≥ 951 px and only when `app.environment` is not `production`. Req 7.2's ordered Header content applies at ≥ 951 px for the badge. | Yes: add "and Requirement 30.3" to the "subject to" clause of 7.2. |
| b | 403 vs 404 (Req 23.11, 24.10, 33.5) | Role-denied Admin operations (read full Org_Branding, change or reset it, Org asset upload, lock changes, resetting another user's override) get the Access_Gate `403 {"error":"forbidden"}`, audited by the existing role-refusal path, identical whatever the target user. User-owned objects (a user Brand_Asset) answer `404 {"error":"not_found"}` with the same body as a non-existent id. No endpoint accepts another user's id for reading or changing an override, so "another user's override" can only be reached through asset ids or the Admin reset route. | No. |
| c | Null on Locked or Org-only fields (Req 21.12 vs 22.1) | 21.12 wins inside User_Branding_Override submissions: naming a Locked_Field or an Org-only field with any value, including `null`, rejects the whole submission with 422. 22.1's "null means unset" applies to every other field and to Org_Branding submissions. This protects the stored value that Req 21.3 says must survive a lock. | Yes: add "except as Requirement 21.12 states" to the null clause of 22.1. |
| d | Topic tint fallback (Req 21.7, 22.10) | `inspiration_topics` is a colour-carrying list field resolved as a whole (Req 21.2). When a failing Contrast_Pair involves a tint from the user's overridden list, the whole `inspiration_topics` field is resolved from Org_Branding, else Default_Branding. The last fallback step resolves all seven Theme_Tokens and `inspiration_topics` from Org_Branding. The effective endpoint lists `inspiration_topics` among the replaced colour fields. | Yes: name `inspiration_topics` next to "all Theme_Tokens" in 22.10. |
| e | Certificate Wordmark and Tagline when Org is unset (Req 17.2, 17.7) | The Certificate uses the Org-resolved value (Org_Branding, else Default_Branding) for `product_name`, `wordmark_dot` and `tagline`, never the override. An Org Tagline stored as `""` is "set and empty" (Req 21.11), so the line is omitted. | No. |
| f | Fixed "LUIM" labels in the Branding_Editor (Req 25.5, 25.10) | "the LUIM defaults" and "Reset to LUIM defaults" are fixed UI strings in `frontend/src/branding/strings.ts`. They name the shipped default set, not the product, so they stay when an Org renames the product. They are not Branding_Field values (Req 3.4) and not Legacy_Brand_Literals. | No. |
| g | `app.name` checks (Req 1.4 vs 4.9) | One validator on `AppSection.name`: NFC-normalised, 1–40 code points, no control characters (U+0000–U+001F, U+007F–U+009F). Config loading fails with an error naming `app.name`, and startup exits non-zero. | No. |
| h | Sidebar width when collapsed (Req 7.1 vs 30.1) | The existing desktop collapse toggle is shown only at ≥ 1201 px. Collapsed width is 80 px (the current `w-20`), with labels hidden and tooltips as today. 30.1's 226 px applies to the expanded Sidebar. At 951–1200 px the Sidebar is always 195 px. | Yes: 30.1 should read "226 px wide when not collapsed". |
| i | Auditing refusals (Req 33.5 vs 24.5, 24.8) | A role refusal writes the existing Access_Gate refusal entry (`action=access.denied`, `outcome=failure`). It is not a branding change entry. 24.5 and 24.8 forbid change entries for unsaved changes, so both hold. CSRF, body-size and rate-limit refusals keep their current behaviour and write no change entry. | No. |
| j | Accessibility suite coverage (Req 29.1 vs 33.6) | The suite covers every Public_Page of Req 26.1 (sign-in, sign-up, email verification, password reset request and completion, pricing, the three legal pages) at all five widths, in addition to the views in 33.6. | Recommended: list all Public_Pages in 33.6. |
| k | Rounding of reported ratios (Req 22.7 "rounded" vs 25.3 "rounded down") | Every reported ratio is rounded down to 2 decimal places (`floor(raw × 100) / 100`) on server and client. Pass or fail uses the unrounded ratio. `kit.contrast_ratio` uses the same rounding, which keeps 22.9's equality. | Yes: 22.7 should say "rounded down". |
| l | Req 29.2 and non-token reference colours | The failing reference colours (`#687387`, `#6c7585`, `#3a4355`, `#776a50`, select border `#252b37`) are literals in `style.css`, not Theme_Tokens. Req 21.10 requires those roles to be derived from tokens. The design applies the 29.2 procedure to the token-derived colour that replaces each one. Table B in Part B lists both the procedure applied to the reference colour and the value the derivation renders. | Yes: 29.2 should say the procedure applies to the token-derived colour that replaces a failing reference colour. |
| m | Display_Name storage (Req 20.2, 32.1, 32.6, 6.7) | `users.display_name_ct` already exists and holds the optional sign-up name (1–100 characters). The design reuses it. Users who gave a name at sign-up therefore already have a server-side Display_Name after the migration. The sign-up limit drops to 80 code points with the Req 20.8 rules. Stored names of 81–100 characters stay and display unchanged until the user edits them. The downgrade cannot remove this pre-existing column and does not touch it. | Yes: 32.1, 32.5 and 32.6 should exclude Display_Name, which already exists. |
| n | Default image paths (Req 3.2) | Revised in this update. `default.json` references `design/luim/assets/logo.png` and `design/luim/assets/brand.png` in place, as Req 3.2 states; no copy is made (implementation agents cannot copy binary files, and a copy could drift). `.dockerignore` excludes `design/**` and re-includes only `design/luim/assets/**`, and both Dockerfiles copy that folder, so the Reference_Design HTML and the Cloudflare script are never shipped (Req 3.7). | No. |
| o | Organisation branding active item (Req 8.4 vs 8.9) | An editor at `/admin/branding` would make both "Admin console" (any `/admin/*`) and "Organisation branding" (own path) active. The Org Branding_Editor lives at `/organisation/branding` instead (Admin-only SPA route), so exactly one item is active. | No. |
| p | `/` route | `/` is currently a `PUBLIC_PAGE` in `SPA_ROUTES` with no landing page (`App.tsx` redirects it to `/courses/new`). It becomes `SIGNED_IN_PAGE` and renders Home (Req 8.7). | No. |
| q | Course progress reaching 100% by lesson removal (Req 17.1, 17.3) | 17.3 records a date only when a Lesson_Completion brings progress to 100%. A course that reaches 100% because lessons were removed has no date yet. The Certificates endpoint then stores, once, the date of the latest current-lesson completion in the user's time zone. | No. |
| r | Lab and quiz events are client-reported | Lab validators and quiz scoring run in the browser today. `POST /api/learning/courses/{slug}/events` records the event with server time after checking that the course is viewable and the lab or quiz exists. This only affects the caller's own streak. | No. |
| s | Values that contain `ddi_ai`/`ddi-ai` and protect existing data but are not named in the Internal_Identifier list (Req 1.5, 34.15) | The audit-chain seed `ddi-ai-audit-genesis` is treated as a kind (1) cryptographic context string: changing it breaks verification of the existing audit chain. The dev database password default `ddi_ai_dev_password` is treated as part of kind (4): existing dev volumes were initialised with it, and Postgres ignores a changed `POSTGRES_PASSWORD` after initialisation. Both keep their values and get allowlist entries. | Yes: name both in the Internal_Identifier glossary entry. |
| t | Names kept for stored data or outside systems that the Stable_Legacy_Name list does not name (Req 34.12–34.18) | Kept unchanged and listed in Table I-2: `X-DDI-Timestamp` (verified together with `X-DDI-Signature`), the Prometheus job `ddi-api` (a label of every stored series), the Postgres settings `ddi.audit_purge` and `ddi.ledger_erase` (read by existing trigger bodies), the export manifest format `ddi-ai-export` (inside archives users already downloaded), the backup file prefix `ddi-ai-` (restore and retention must find pre-rename backups), and the sandbox prefix `ddi-sbx-` and lab variable `LUIM_REGISTRY` (the reaper must find pre-rename sandboxes; stored lab text may name the variable). Only `ddi-ai-export` and `ddi-ai-` match the Package_Rename_Check, so only they need allowlist entries. | Yes: add them to the Stable_Legacy_Name glossary list. |
| u | Package_Rename_Check scope (Req 34.15) | The check also reports a tracked file path that contains `ddi_ai` or `ddi-ai`, as the Brand_Literal_Check does for literals, so a file left under `ddi_ai/` or the Grafana file `ddi-ai.yml` fails. | Optional: say "in the content or path of a tracked file". |
| v | Package_Rename_Check before the move (Req 33.1, 34.15) | Before the rename script runs, every import still names `ddi_ai`, so the check cannot pass. Its CI step, and the step that runs `rename_package.py --check`, carry the guard `if: hashFiles('luim/__init__.py') != ''` until the script removes the guard as its last edit. The check's fixture tests (Req 34.20) run unguarded from the start. | No: this is a transition inside one change set. |
| w | Profile chosen by the image (Req 32.10, 34.5) | The Dockerfile's `ENV LUIM_PROFILE=prod` becomes `ENV LUIM_DEFAULT_PROFILE=prod`, read after `LUIM_PROFILE` and `LUIM_PROFILE` and before `ENVIRONMENT`. An image-level `LUIM_PROFILE=prod` would otherwise beat an operator's `LUIM_PROFILE` in an existing env file, which today overrides the image value. The resulting profile is the same as before for every combination. | No. |
| x | Test-harness switches (Req 34.5) | `LUIM_E2E`, `LUIM_E2E_UI_URL`, `LUIM_UPDATE_SNAPSHOT`, `LUIM_UPDATE_GOLDEN` and `LUIM_TEST_DIND` are not Platform settings, but they are renamed to `LUIM_` with the same fallback so contributors' scripts keep working. | No. |
| y | Grafana dashboard identity (Req 34.18) | The dashboard uid `ddi-ai-api`, its title, tag and provisioning provider are renamed to `luim-api`, "LUIM API", `luim` and `luim`. Metric history is unaffected because metric names and the job label stay. Bookmarked dashboard URLs change; the deployment guide says so. | No. |
| z | Celery app main name | `APP_NAME = "ddi_ai"` becomes `"luim"` through the rewrite. This is safe because every task has an explicit name, which a test enforces (Property 50). | No. |
| aa | Logger names | Loggers named from `__name__` and the hard-coded `ddi_ai.*` logger names become `luim.*`; only the audit logger keeps `ddi_ai.access.audit` (Req 34.18). The upgrade section tells operators who route logs by the `ddi_ai` prefix to add `luim`. | No. |
| ab | Logo contrast for an opaque image (Req 3.6, 26.8, 27.6) | The existing `pick_logo` measure is kept: `full_color` is scored by its sampled cool colour, and the `plated` copies of an opaque Logo are scored with the same colour, because they have the same pixels. For the dark starfield Logo the cool sample is expected to be the starfield, so the Logo gets a light plate on dark backgrounds, including the default dark theme. A Logo with a transparent background avoids that. | No; see Open Question 17. |
| ac | Logo representative colour for uploads (Req 23, 26.8) | An uploaded Logo gets its representative colour and opaque flag computed once at upload with the same sampler, stored on the `brand_assets` row and returned with the asset reference, so the browser can apply the plate rule without decoding the image. | No. |
| ad | Legacy fixtures (Req 34.19) | The fixtures must come from the pre-rename code, and implementation agents cannot run code. `scripts/gen_legacy_fixtures.py` is written in advance and run by the operator on the pre-rename tree at the checkpoint; the rename script refuses to move the package until the fixture manifest exists. | No. |

### Open Questions: working defaults

| OQ | Working default used by this design | Where it is used |
|---|---|---|
| 1 Icon owner | Operator input. `config/branding/default.json` must carry it before release; until then startup and the Menu_Icon_Checker fail on purpose (Req 3.5, 28.7). Test fixtures use their own owner value. The design invents no name. | Parts A, H |
| 2 Private course branding | All media uses Org_Branding (current rule). | Part G |
| 3 Name on Certificates | Display_Name only. | Part E |
| 4 Completion rule | Video end or "Mark lesson complete". Re-completion creates no Learning_Event. | Part E |
| 5 Length options | Empty (let the Program_Builder decide), 2, 5, 10, 20 hours, in `frontend/src/views/create/options.ts`. | Part F |
| 6 Learning style | Maps to `demo_emphasis` (`demo_heavy`, `balanced`). | Part F |
| 7 Audit of user overrides | Not audited. | Part A |
| 8 Desktop collapse toggle | Kept, ≥ 1201 px only, 80 px collapsed. | Part F |
| 9 Minimum text size | 0.75 rem (12 px at the default root) for every text element, replacing the reference 9–10 px. | Part F |
| 10 Desert Diamond source files | Deleted. | Part H |
| 11 Reference quote | Kept as the Default_Branding quote. | Data Models |
| 12 Research client contact | New optional `research.user_agent_contact`. When unset, `app.public_base_url` is used; when both are unset the User-Agent carries no contact and startup logs a warning. | Part H |
| 13 My learning pagination | No pagination. The endpoint returns every accessible course. | Part E |
| 14 Timings and limits | As written: 300 ms preview, 1 s apply, 10 s save timeout, 5 s loads, 2,097,152 bytes. | Parts A, C, F |
| 15 Flat `DDI_` env variables | Renamed with fallback, like the `LUIM__` prefix: every flat variable in the Findings, plus the compose variables and the test-harness switches of decision (x). | Part I |
| 16 Monitoring and webhook names | Unchanged: metric names `ddi_*`, job `ddi-api`, `X-DDI-Signature`, `X-DDI-Timestamp` and the audit logger `ddi_ai.access.audit`. Grafana dashboard identity is renamed (decision y). | Part I |
| 17 Logo file | Alpha-aware variants (decision 11). Until the owner adds `design/luim/assets/logo.png`, startup, `build_kit` and CI fail on purpose, naming the path; tests use generated synthetic Logos. With an opaque dark Logo the light plate appears on dark backgrounds (decision ab). A transparent version is recommended. | Parts A, F, G, H |
| 18 Compatibility_Shim | Not kept. `rename_package.py --with-shim` can add it later as described in Part I. | Part I |
| 19 Values chosen in the requirements update | `logo_alt` "Luim, LEARN • EXPLORE • MASTER"; images `luim` and `luim-frontend`; the `ddi` alias and `DDI_` fallback stay through the second release that ships `luim` and may be removed from the third, announced in `CHANGELOG.md`. | Parts A, I |

## Architecture

### System context

```mermaid
flowchart LR
  subgraph Browser
    MAIN[main.tsx<br/>Storage_Key_Migrator, first-paint branding]
    BP[BrandingProvider<br/>CSSOM custom properties]
    SHELL[Dashboard_Shell<br/>Sidebar, Header, Footer, Toast, Modal]
    VIEWS[Views<br/>Home, Create, My learning, Outline, Lesson,<br/>Explore, Certificates, Saved, Settings, Assistant, Search, Branding_Editor]
    PUB[Public_Pages<br/>PublicBrandingProvider]
  end
  subgraph API[FastAPI]
    MW[Security middleware<br/>headers, CORS, body limit, CSRF, default deny]
    BR[branding router]
    LR[learning router, search router]
    ME[me router<br/>shell, display name, notifications]
    BS[Branding_Service<br/>ddi_ai/branding]
    LS[Learning service<br/>ddi_ai/learning]
    AU[Audit_Log]
  end
  subgraph Workers[Celery]
    GC[branding.gc_assets hourly]
    ORCH[Orchestrator<br/>Render_Branding_Snapshot -> run Brand_Kit]
  end
  CFG[(config/branding/default.json<br/>+ design/luim/assets/logo.png, brand.png)]
  FONTS[(assets/fonts/*.ttf<br/>fonts.json manifest)]
  PG[(Postgres<br/>org_branding, user_branding_override,<br/>brand_assets, learning tables)]
  ST[(File storage<br/>branding/assets, runs/RUN_ID/branding)]
  RD[(Redis<br/>run checkpoints, rate limits)]

  MAIN --> BP --> SHELL --> VIEWS
  PUB --> MW
  VIEWS --> MW --> BR & LR & ME
  BR --> BS --> PG & ST & AU
  LR --> LS --> PG
  ME --> PG & RD
  BS --> CFG & FONTS
  GC --> PG & ST
  ORCH --> BS & RD & ST & FONTS
```

### Branding resolution

```mermaid
flowchart TD
  D[Default_Branding<br/>validated at startup] --> R
  O[Org_Branding stored fields<br/>+ locked_fields] --> R
  U[User_Branding_Override stored fields] --> R
  R[resolve_effective: per field<br/>locked -> Org else Default<br/>override set -> override<br/>Org set -> Org<br/>else Default] --> P[derive_palette]
  P --> C{Contrast_Check<br/>on rendered pairs}
  C -->|pass| E[Effective_Branding + sources]
  C -->|fail| F1[Replace overridden colour fields of failing pairs<br/>with Org-resolved values]
  F1 --> C2{pass?}
  C2 -->|yes| E
  C2 -->|no| F2[Replace all Theme_Tokens and inspiration_topics<br/>with Org-resolved values]
  F2 --> E
  E --> V1[GET /api/branding/effective]
  E --> V2[Branding_Editor notice: replaced fields]
  D --> PUBV[GET /api/branding/public<br/>Org else Default, 16 fields]
  O --> PUBV
```

Org-resolved values (Org_Branding else Default_Branding) passed the Contrast_Check when they were saved (Req 22.6), so the second fallback always passes. The stored override is never modified by resolution.

### Dashboard start and first paint

```mermaid
sequenceDiagram
  participant M as main.tsx
  participant LS as localStorage / sessionStorage
  participant DOM as document.documentElement
  participant A as AuthProvider
  participant B as BrandingProvider
  participant API as API
  M->>LS: migrateStorageKeys() (sync, per-key try/catch)
  M->>LS: read luim.branding.owner and luim.branding.cache.USER_ID
  alt dashboard route and cache valid (Req 21.1 constraints)
    M->>DOM: applyBranding(cache) via style.setProperty
  else
    M->>DOM: applyBranding(Default_Branding bundled)
  end
  M->>M: createRoot().render(App), first frame
  A->>API: POST /api/auth/refresh, GET /api/auth/me
  A-->>B: user id
  alt cache owner differs from user id
    B->>DOM: applyBranding(Default_Branding)
    B->>LS: drop cache
  end
  B->>API: GET /api/branding/effective (5 s timeout)
  alt valid response that differs
    B->>DOM: applyBranding(effective)
    B->>LS: write cache for user id
  else error, invalid or timeout
    B->>B: keep current branding, no Modal
  end
```

### Render_Branding_Snapshot

```mermaid
sequenceDiagram
  participant L as RunLauncher / CLI new run
  participant BS as Branding_Service
  participant S as File storage
  participant R as Redis checkpoint
  participant O as Orchestrator phases
  L->>BS: capture_render_snapshot(run_id)
  BS->>BS: org_resolved render fields (no override)
  BS->>S: copy Logo and Brand_Mark to runs/RUN_ID/branding, derive alpha-aware black and white variants
  BS-->>L: RenderBrandingSnapshot
  L->>R: save run with snapshot
  O->>R: load run (new or resumed)
  O->>BS: kit_for_run(run) returns BrandKit (snapshot, else Default for pre-migration runs)
  O->>O: SlideStyle.from_kit / thumbnails / demo notice use that kit and FontSet
```

## Components and Interfaces

### Part A: Default_Branding and Branding_Service (`ddi_ai/branding/`)

**Files in `config/branding/`**

| File | Content |
|---|---|
| `default.json` | Default_Branding, schema version 1 (Data Models). Its image fields reference `design/luim/assets/logo.png` (`logo`) and `design/luim/assets/brand.png` (`brand_mark`, `hero_art`) in place, relative to `branding.asset_root` (the repository root, `/app` in images) |
| `icon_set.json` | Allowed_Icon_Set glyphs and the subject-theme → course-icon glyph map |
| `srgb_linear.json` | 256 sRGB→linear values (17 significant digits), shared by Python and TypeScript |

`assets/fonts/fonts.json` is the font manifest shared by the browser `@font-face` sheet, the startup check (Req 31.9) and the renderer (Req 27.10).

**Module layout**

| Module | Responsibility | Req |
|---|---|---|
| `fields.py` | `FieldSpec(name, kind, org, user, min_len, max_len, …)` registry for every Branding_Field of Req 21.1; `THEME_TOKENS`, `ORG_ONLY`, `USER_OVERRIDABLE`, `COLOUR_FIELDS = THEME_TOKENS ∪ {inspiration_topics}` | 21.1 |
| `text.py` | `normalise(text) -> str` (NFC), `code_points`, `has_control_chars` (U+0000–U+001F, U+007F–U+009F), `greeting_placeholders_ok` (only `{name}`) | 22.3 |
| `validate.py` | `validate_submission(level, fields, ctx) -> list[FieldProblem]`; all failures, never just the first | 21.12, 22.1–22.3, 22.11 |
| `contrast.py` | linear table, `luminance`, `ratio`, `ratio_2dp` (floor), `mix`, `over`, `rgb_to_hsl`, `hsl_to_rgb`, `adjust_to_pass` | 22.4, 22.9, 29.2 |
| `derive.py` | `derive_palette(tokens, topics) -> DerivedPalette` | 7.4, 7.5, 21.10 |
| `pairs.py` | `CONTRAST_PAIRS` and `check_pairs(palette, topics) -> list[PairFailure]` | 22.4, 22.5, 22.7 |
| `resolve.py` | `resolve_org`, `resolve_effective`, `public_view`, `certificate_view`, `render_fields` (pure) | 21.2–21.8, 21.11, 22.10, 24.1, 24.2, 27.1 |
| `defaults.py` | `load_default_branding(path, asset_root) -> DefaultBranding`; image paths must be relative, contain no `..`, resolve inside `asset_root` and pass `assets.inspect_image`; raises `DefaultBrandingError(path, field, reason)` | 3.1, 3.5, 3.9 |
| `check_images.py` | CLI for CI (`python -m ddi_ai.branding.check_images`): runs the image part of the loader on every image `default.json` references and prints `path: check: reason` per failure, exit 1 on any failure, 2 when `default.json` cannot be read | 3.10 |
| `fonts.py` | manifest loader, `check_allowed_fonts(allowed, manifest)`, `font_file(family, role)`, CSS fallback stacks | 31.1, 31.8, 31.9, 27.10, 27.12 |
| `store.py` | `BrandingStore` protocol; `SqlBrandingStore`, `InMemoryBrandingStore`; compare-and-set writes | 24.7 |
| `assets.py` | upload pipeline, storage, `gc_unreferenced()` | 23 |
| `service.py` | `BrandingService`: `public()`, `effective(user_id)`, `org_settings()`, `save_org`, `reset_org`, `save_override`, `reset_override`, `admin_reset_override`, `upload_asset`, `org_names()` | 21–25 |
| `render.py` | `capture_render_snapshot(run_id)`, `default_render_snapshot()`, `kit_for_run(run, base_kit)`, `fontset_for(snapshot)` | 27 |
| `build_kit.py` | generates `discovery/brand_kit.json` and every image in `assets/brand/` (Logo variants, marks, preview) from Default_Branding and removes any other file there; `--check` regenerates in memory and compares JSON and decoded pixels, exit 1 on a difference | 2.2, 2.10, 3.6 |

**Startup.** `create_app()` calls `load_default_branding(config.branding.default_file, config.branding.asset_root)` and `check_allowed_fonts(...)` before building routes. Both are file-only, so `create_app` stays offline. Any failure raises; the entry points (`python -m ddi_ai.api.main`, gunicorn) exit non-zero and the log names the file path, the first failing field and the reason (Req 3.5, 31.9). Celery workers run the same check at worker start. A missing Logo gives, for example, `Default_Branding invalid: design/luim/assets/logo.png (field logo): file not found`. The loader also computes the Default Logo's representative colour and opaque flag (Part C) once and keeps them with the loaded defaults.

**Validation of a submission.** `fields` is a partial map. An absent key leaves the stored value unchanged, `null` clears it (unset), and any other value sets it. Steps:

1. Unknown names fail (`unknown_field`). For a user submission, any key in `ORG_ONLY` or the current `locked_fields` fails (`org_only_field`, `locked_field`), with or without a value (decision c).
2. Each non-null value is checked against its `FieldSpec`. Text is NFC-normalised first and stored normalised. Colours must match `^#[0-9a-fA-F]{6}$` and are stored lower-case. Fonts must be in `branding.allowed_fonts`, glyphs in the Allowed_Icon_Set, lists within their item limits, and `locked_fields` must be a duplicate-free subset of `USER_OVERRIDABLE`.
3. Asset references must name an existing, non-deleted `brand_assets` row of the same owner kind and owner (`asset_unavailable`, one reason for missing and foreign, Req 22.11).
4. The would-be Effective_Branding (Req 22.6) is built with `resolve_effective` using the submitted fields, then derived and checked. Pairs whose colours all passed step 2 are reported together with field problems (Req 22.7).
5. Any problem gives `422 {"error":"invalid_input","fields":[{"name","rule","message"}],"pairs":[{"foreground","background","ratio","required"}]}` and nothing is saved.

**Save.** Each save is one transaction built around a compare-and-set, so no row lock is held while validating: `UPDATE org_branding SET values=:v, locked_fields=:l, version=version+1, updated_by=:a, updated_at=now() WHERE id=1 AND version=:expected RETURNING version`. Zero rows means `409 {"error":"version_conflict","current_version":n}`. For overrides the first write is `INSERT … ON CONFLICT (user_id) DO NOTHING` when the expected version is 0, then the same `UPDATE … WHERE version=:expected`. Two concurrent writes with the same version therefore save exactly one (Req 24.7). For Org changes, `AuditLog.append(session, entry)` runs in the same transaction, so an audit failure rolls the change back (Req 24.11). The response is `{version, effective}` (Req 22.12).

**Audit entries** (Req 24.5, 24.6), `actor_id` = Admin id, `outcome=success`:

| Action | `details` |
|---|---|
| `branding.org.changed` | `{"changes":[{"field","previous","new"}]}`; assets as `{"asset_id": "<uuid>"}`, unset as `{"unset": true}` |
| `branding.org.reset` | same shape, every previously set field to unset |
| `branding.org.asset_uploaded` | `{"field","previous","new"}` |
| `branding.org.locks_changed` | `{"previous":[…],"new":[…]}` (written as part of `changed` when other fields change in the same save) |
| `branding.override.admin_reset` | `target_id` = user id, `details` = `{}` (no field values) |

Org text values are product copy, not personal data. Free-text values pass the existing audit `_no_email` guard; a value that contains an email address is stored in the entry as `{"redacted": true}`.

### Part B: Contrast, derived colours and Req 29.2

**Shared algorithm** (`contrast.py`, `contrast.ts`; identical order of operations):

```text
lin[c]        = srgb_linear.json[c]                       (c in 0..255)
L(rgb)        = 0.2126 * lin[r] + 0.7152 * lin[g] + 0.0722 * lin[b]
ratio(a, b)   = (max(La, Lb) + 0.05) / (min(La, Lb) + 0.05)
ratio_2dp(x)  = floor(x * 100) / 100
passes(a,b,m) = ratio(a, b) >= m                          (unrounded)
mix(a, b, t)  = per channel floor(a + (b - a) * t + 0.5)
over(top, α, bottom) = mix(bottom, top, α)
```

`rgb_to_hsl` and `hsl_to_rgb` are the standard CSS Color 4 conversions on unrounded floats, with output channels rounded by `floor(x * 255 + 0.5)`.

**Req 29.2 procedure** `adjust_to_pass(fg, bg, minimum)`:
1. If `passes(fg, bg, minimum)`, return `fg`.
2. Convert `fg` to (H, S, L). Lightness moves up when the luminance of `fg` is at least that of `bg`, and down otherwise. That is the direction that raises contrast.
3. For k = 1, 2, …: L_k = L ± k percentage points, clamped to [0, 100]. Convert (H, S, L_k) to RGB. Return the first candidate that passes, which is the nearest passing lightness.
4. If the clamp is reached without a pass, return `None`. Derivation then uses the fallback stated per role.

**Contrast_Pairs** (`pairs.py`). The text pairs need 4.5:1 and the non-text pairs 3:1, as listed in Req 22.4 and 22.5. The derived colours used in them are defined below. Each topic tint is checked with `text` as the label colour.

**Derived palette** (`derive.py` / `derive.ts`). All values are `#rrggbb` computed from the seven tokens. CSS variables are set on `:root`, plus an `-rgb` triplet (`"237 207 139"`) for each so Tailwind alpha modifiers work without colour literals.

| CSS variable | Formula | Default value | Used for |
|---|---|---|---|
| `--luim-bg`, `--luim-panel`, `--luim-line`, `--luim-text`, `--luim-muted`, `--luim-accent`, `--luim-accent-2` | the Theme_Tokens | `#070a10`, `#10151f`, `#252b37`, `#f6f3ed`, `#9099ab`, `#edcf8b`, `#b88b44` | everything |
| `--luim-chrome` | `background` | `#070a10` | Sidebar and Header (the reference `#090d14` differs by at most 4 per channel) |
| `--luim-panel-to` | `mix(panel, background, 0.33)`, or `panel` when the luminance of `text`, `muted` or `accent` lies between those of `background` and `panel` | `#0d111a` | panel gradient end, so text is always on colours between `panel` and `background` |
| `--luim-hover` | `mix(background, line, 0.5)` | `#161b24` | nav hover, active gradient end |
| `--luim-nav-text` | `mix(muted, text, 0.25)` | `#aab0bc` | inactive nav labels, hero lead |
| `--luim-label` | `adjust_to_pass(dim(muted, 15), background, 4.5)`; fallback `muted` | `#6e7991` | Workspace_Label, Footer, quote attribution |
| `--luim-label-panel` | `adjust_to_pass(dim(muted, 15), panel, 4.5)`; fallback `muted` | `#737f95` | small captions inside panels |
| `--luim-field-border` | `adjust_to_pass(line, panel, 3.0)`; fallback `muted` | `#566480` | inputs, selects, textareas |
| `--luim-on-accent` | `background` or `text`, whichever has the higher minimum ratio against `accent` and `accent_2` | `#070a10` | primary button text |
| `--luim-active-from` | `over(accent_2, 0.25, background)` | `#332a1d` | active nav gradient start |
| `--luim-active-to` | `--luim-hover` | `#161b24` | active nav gradient end |
| `--luim-active-text` | `adjust_to_pass(mix(text, accent, 0.5), worse stop, 4.5)` | `#f2e1bc` | active nav label |
| `--luim-active-border` | `over(accent_2, 0.5, background)` | `#604b2a` | active nav 1 px border |
| `--luim-progress-track` | `line` | `#252b37` | progress tracks |
| `--luim-focus` | `accent` | `#edcf8b` | 2 px focus outline |
| `--luim-toast-bg` | `mix(text, accent, 0.5)` with text `--luim-on-accent` | `#f2e1bc` | Toast |
| per idea card `--tint`, `--tint-muted` | topic tint; `adjust_to_pass(muted, tint, 4.5)` | per topic | idea card gradient and secondary line |

`dim(c, p)` moves the HSL lightness of `c` by `p` percentage points toward the surface (darker on dark themes), so the label starts dimmer than `muted` and is then raised only as far as the ratio requires. Gradients and glows are written in CSS with these variables only, for example `linear-gradient(135deg, var(--luim-accent), var(--luim-accent-2))` for primary buttons, `linear-gradient(110deg, var(--luim-active-from), var(--luim-active-to))` for the active item, and `0 3px 18px rgb(var(--luim-accent-rgb) / 0.1)` for glows.

**Table A: Default_Branding pairs** (hand-computed with the formulas above; the shared-vector test in the Testing Strategy recomputes them from `srgb_linear.json` and fails on any difference, and the generated values win). No Theme_Token and no topic tint needs adjustment, so Req 3.3's exception list is empty.

| Pair | Required | Ratio |
|---|---|---|
| `text` on `background` / on `panel` | 4.5 | 17.88 / 16.50 |
| `muted` on `background` / on `panel` | 4.5 | 6.91 / 6.37 |
| `accent` on `background` / on `panel` | 4.5 | 13.11 / 12.09 |
| primary text (`--luim-on-accent` = `background`) on `accent` / on `accent_2` | 4.5 | 13.11 / 6.42 |
| active text `#f2e1bc` on `#332a1d` / on `#161b24` | 4.5 | 10.92 / 13.37 |
| topic label `text` on `#153b5c`, `#392452`, `#153949`, `#48321d`, `#382944`, `#29344c`, `#183d35`, `#45371d` | 4.5 | 10.46, 12.24, 11.06, 10.83, 12.08, 11.22, 10.78, 10.43 |
| focus `accent` on `background` / on `panel` | 3.0 | 13.11 / 12.09 |
| field border `#566480` on `panel` | 3.0 | 3.07 |
| progress fill (`accent_2` → `accent`) on track `line` | 3.0 | 4.60 (worst stop) |

**Table B: reference colours that fail (Req 29.2)**

| Reference colour (style.css use) | Pair | Ratio before | 29.2 procedure applied to the reference colour | Ratio after | Rendered derived colour (Default) | Ratio |
|---|---|---|---|---|---|---|
| `#687387` nav label | on `#090d14` | 4.06 | `#6f7a90` (+3 pp) | 4.50 | `--luim-label` `#6e7991` on `background` | 4.53 |
| `#6c7585` footer | on `#090d14` / on `#070a10` | 4.18 / 4.26 | `#71798b` (+2 pp) | 4.50 / 4.58 | `--luim-label` `#6e7991` on `background` | 4.53 |
| `#776a50` quote attribution | on `#070a10` | 3.73 | `#86785a` (+5 pp) | 4.57 | `--luim-label` `#6e7991` | 4.53 |
| `#3a4355` input border | on `panel` `#10151f` | 1.83 | `#57647f` (+14 pp) | 3.07 | `--luim-field-border` `#566480` | 3.07 |
| `#252b37` select border | on `panel` | 1.28 | `#566480` (+24 pp) | 3.07 | `--luim-field-border` `#566480` | 3.07 |
| 9–10 px text | size | n/a | n/a | n/a | minimum 0.75 rem (Open Question 9) | n/a |

Method: hue and saturation are taken from the colour's RGB; lightness moves in 1-point steps; each candidate is converted back to 8-bit RGB and its unrounded ratio checked. Two margins are thin (`#6f7a90` at 4.5057, `#71798b` at 4.5024). If the generated table differs, the implementation's value is used and this table is updated in the same change.

### Part C: Brand_Assets (`ddi_ai/branding/assets.py`)

`inspect_image(data: bytes) -> ImageFacts | AssetRejection` holds steps 1 to 5 below as one pure function. The upload route, the Default_Branding loader and `check_images` all call it, so the same checks and reason codes apply to uploads, startup and CI (Req 3.5, 3.10, 23.1, 23.2).

**Upload pipeline** (`POST …/assets/{role}`, multipart, `role` ∈ `logo`, `brand_mark`, `hero_art`):
1. Read the part with a hard cap of `branding.asset_max_bytes + 1` bytes; more is `422 asset_too_large`.
2. Sniff the format from content only (magic bytes; file name, extension and declared type are ignored). SVG, HTML or anything not PNG, JPEG or WebP is `422 asset_format`.
3. Decode with Pillow under `Image.MAX_IMAGE_PIXELS = 4096 × 4096` and `ImageFile.LOAD_TRUNCATED_IMAGES = False`. Decode errors are `422 asset_corrupt`; width or height over 4096 is `422 asset_dimensions`.
4. `getattr(img, "n_frames", 1) > 1` (APNG, animated WebP) is `422 asset_animated`.
5. Trailing data: for PNG, parse chunks to `IEND` and require EOF; for JPEG, require the last `FFD9` marker at EOF; for WebP, require the RIFF size to equal the file length. Otherwise `422 asset_trailing_data`.
6. Re-encode in the decoded format with the same width and height from pixel data only (`Image.new` + `paste`; no `info`, EXIF, XMP, ICC or text chunks are copied). PNG keeps alpha, JPEG uses quality 90, WebP lossless when the source has alpha.
7. Store under `branding/assets/<uuid4>.<ext>` in private file storage. The id is random and carries no file name, user or time. For `role = logo`, compute `opaque = not has_real_alpha(img)` and `rep_color` (the cool colour from `sample_logo_colors`, else the mean border colour when sampling finds none) and store both on the row.
8. In one transaction: insert the `brand_assets` row, set the field on the Org_Branding or the caller's override (compare-and-set on `version`, Req 23.8), and for Org write the audit entry. On any failure the stored file is deleted before the error is returned (Req 23.10).

**Serving** `GET /api/branding/assets/{asset_id}`: declared `PUBLIC` for the Access_Gate. The handler resolves the optional Subject the same way the media routes do. Org assets are served to anyone with `Cache-Control: public, max-age=31536000, immutable`. User assets are served only when `owner_user_id` equals the Subject, with `Cache-Control: private, max-age=3600`. Every other case, including a malformed id, gets the same `404 {"error":"not_found"}` (Req 23.5, 23.11). Responses carry the stored `Content-Type` and the global `X-Content-Type-Options: nosniff` (Req 23.4).

**Garbage collection.** Celery beat runs `branding.gc_assets` hourly. It selects assets created more than one hour ago that no Org_Branding or override value references, deletes the file, then the row. A missed run is caught up on the next hour, which keeps the 24-hour bound (Req 23.7). Render snapshots hold their own copy, so they never block or depend on GC. Account deletion removes the user's override in the `delete_rows` step, and GC removes the files.

**Rendering in the browser.** `<BrandImage field="brand_mark">` renders `<img alt={brand_mark_alt}>`; `<BrandImage field="logo" surface={hex}>` renders `<img alt={logo_alt}>` with `logo_alt` from the same branding as the Logo (Effective_Branding in the shell, Org else Default on Public_Pages); Hero_Art renders `<img alt="">`. `onError` swaps to the bundled Default_Branding image for that field once, together with the Default `logo_alt` and representative colour (Req 23.6, 23.9).

**Logo plate rule** (`branding/plate.py`, `frontend/src/branding/plate.ts`, same algorithm and shared vectors as Part B):

```text
logo_plate(rep, surface, candidates) =
    None                                     if ratio(rep, surface) >= 3.0
    first c in candidates with ratio(c, rep) >= 3.0, else the better of #ffffff and #000000
candidates = [text, background, #ffffff, #000000]   (Theme_Tokens of the branding in use)
```

`rep` is the Logo's representative colour: for the Default Logo, `logo_colors.blue` sampled by `build_kit`; for an uploaded Logo, the stored `rep_color`. When a plate is returned, `BrandImage` wraps the image in a `span.luim-logo-plate` whose `--luim-plate` custom property is set through the CSSOM, with 0.5 rem padding and the panel radius (Req 26.8). The Video_Pipeline uses `pick_logo`, whose plate decision is the same comparison (Part G).

### Part D: API endpoints

All bodies are `StrictModel` (`extra="forbid"`) with bounded strings and lists. State-changing routes are covered by the existing CSRF middleware and the 1 MB body limit, except the asset routes, which get a `PlatformBodyLimits` override of `asset_max_bytes + 1 MB` so that a file just over 2 MB reaches the handler and gets the 422 of Req 23.2 while larger bodies still get the existing 413. Branding writes, resets and uploads are limited per IP with the existing `RedisRateLimiter` at `auth.endpoint_rate_limit_per_minute` (default 10 per minute per endpoint). Learning writes are limited per user at `learning.write_rate_limit_per_minute` (default 60). Every response carrying a version also sends `ETag: "v<version>"`.

| Method and path | Policy | Request | Response | Req |
|---|---|---|---|---|
| `GET /api/branding/public` | `PUBLIC` | — | the 16 public fields of Req 24.1 (`product_name`, `wordmark_dot`, `logo`, `logo_alt`, `brand_mark`, `brand_mark_alt`, seven Theme_Tokens, three fonts), Org else Default; `ETag` of the JSON, `Cache-Control: no-cache` | 24.1, 26.1 |
| `GET /api/branding/effective` | `SIGNED_IN` | — | `{fields:{name:{value,source}}, override:{…stored}, locked_fields, replaced_colour_fields, version, default_version}` | 24.2 |
| `PATCH /api/me/branding` | `SIGNED_IN` | `{version, fields:{…}}` | `200 {version, effective}`; 409, 422 | 21.4, 21.12, 22, 24.4, 24.7 |
| `POST /api/me/branding/reset` | `SIGNED_IN` | `{version}` | `200 {version, effective}` | 21.5 |
| `POST /api/me/branding/assets/{role}` | `SIGNED_IN` | multipart `file`, `version` | `201 {asset_id, version, effective}` | 23 |
| `GET /api/admin/branding` | `ADMIN_ONLY` | — | `{fields:{name: {value} or {unset:true}}, locked_fields, version}` | 24.3 |
| `PATCH /api/admin/branding` | `ADMIN_ONLY` | `{version, fields:{…, locked_fields?}}` | `200 {version, org}`; audit | 22, 24.5 |
| `POST /api/admin/branding/reset` | `ADMIN_ONLY` | `{version}` | `200 {version, org}`; audit | 21.6 |
| `POST /api/admin/branding/assets/{role}` | `ADMIN_ONLY` | multipart `file`, `version` | `201 {asset_id, version, org}`; audit | 23, 24.5 |
| `DELETE /api/admin/users/{user_id}/branding` | `ADMIN_ONLY` | — | `204` whether or not an override exists (an existing row keeps its id, gets empty values and version + 1); audit | 24.6, 24.10 |
| `GET /api/branding/assets/{asset_id}` | `PUBLIC` + owner check in handler | — | image bytes or the 404 above | 23.4, 23.5, 23.11 |
| `GET /api/me/shell` | `SIGNED_IN` | — | `{display_name, display_name_stored, environment, nav:{allowed:[item ids]}, latest_run_id}` | 7.10, 7.11, 8.3, 8.5, 20.3 |
| `PUT /api/me/display-name` | `SIGNED_IN` | `{display_name}` | `200 {display_name}`; 422 | 6.7, 20.2, 20.8 |
| `GET /api/me/notifications` | `SIGNED_IN` | — | `{runs:[{id, status, changed_at}]}` ≤ 20 | 20.5 |
| `GET /api/learning/courses?tz=` | `SIGNED_IN` | — | My learning list with card fields, `progress`, `last_event_at`, `saved` | 9.5, 12, 15.11 |
| `GET /api/learning/courses/{slug}?tz=` | `COURSE_VIEW` | — | `{progress, completed_lesson_ids, saved, completed_on}` | 13, 14.8 |
| `PUT /api/learning/courses/{slug}/lessons/{lesson_id}/completion` | `COURSE_VIEW` | `{tz}` | `200 {completed_at, created, progress, completed_on}`; `404 lesson_unavailable` | 15.1–15.5, 17.3 |
| `POST /api/learning/courses/{slug}/events` | `COURSE_VIEW` | `{kind, lesson_id?, season?}`, `kind` is `lab_passed` or `quiz_submitted` | `201`; `404 lesson_unavailable` when the lab or quiz does not exist | 15.3 |
| `GET /api/learning/stats?tz=` | `SIGNED_IN` | — | `{streak, courses_total, courses_completed, week:{days, goal, milestone_text, milestone_source}}` | 10 |
| `PATCH /api/learning/goals` | `SIGNED_IN` | `{weekly_goal?, milestone_text?}` | `200 {weekly_goal, milestone_text}`; 422 | 10.5–10.7, 10.11 |
| `PUT /api/learning/saved/{slug}` / `DELETE …` | `SIGNED_IN` | — | `200 {saved}` (idempotent); 404 when the course is not visible at save time | 12.7, 12.8 |
| `GET /api/learning/certificates?tz=` | `SIGNED_IN` | — | `{branding:{product_name, wordmark_dot, tagline}, certificates:[{course_slug, title, completed_on}], display_name}` | 17 |
| `GET /api/search/courses?q=` | `SIGNED_IN` | `q` ≤ 200 after trim (longer is cut) | `{query, mine:[…], catalogue:[…]}` ≤ 50 | 19 |

`COURSE_VIEW = Policy(entitlement=course_requirement, production=True)` reuses the resolver of `COURSE_CONTENT` (decide steps 9–11). Preview_Lessons do not grant completions, because Course_Progress is never shown without an Entitlement (Req 16.2). `tz` is validated with `zoneinfo.ZoneInfo` (the `tzdata` package is pinned for slim images); an empty or unknown value means UTC (Req 10.2).

`GET /api/me/shell` returns `environment` as the `app.environment` value unchanged, or `null` when it is exactly `production` (Req 7.10, 7.11). It computes `nav.allowed` by running `decide()` for the current Subject against the `SPA_ROUTES` entry of each Studio and Admin item, the same table `/api/access/check` uses (Req 8.5). `latest_run_id` is the newest run with `params.owner_id` equal to the caller.

**SPA route table changes** (`ddi_ai/api/routers/access.py`): `/` becomes `SIGNED_IN_PAGE`; new `SIGNED_IN_PAGE` entries for `/certificates`, `/saved`, `/settings`, `/settings/branding`, `/assistant`, `/search`; `COURSE_PAGE` for `/courses/:slug/lessons/:lessonId` and `/courses/:slug/capstone`; `ADMIN_PAGE` for `/organisation/branding`. `/catalogue` stays `PUBLIC_PAGE`.

**Route policy snapshot.** `tests/access/route_policies.snapshot.json` is regenerated with `LUIM_UPDATE_SNAPSHOT=1` (the deprecated `LUIM_UPDATE_SNAPSHOT=1` also works, decision x) and reviewed. The diff must contain exactly the rows of the table above and no change to existing rows.

### Part E: Learning records (`ddi_ai/learning/`)

| Module | Responsibility |
|---|---|
| `progress.py` (pure) | `course_progress(completed, current_lessons) -> int` (floor percentage, 0 for no lessons); `learning_days(events, tz)`; `learning_streak(days, today)`; `week_days(days, today)` (Monday-based ISO week, 0–7); `milestone_bar(n, goal)` (floor, capped at 100) |
| `catalog.py` | `LearningCatalog`: My learning list = `CatalogueService.my_courses()` ∪ (all stored courses when the role bypass of `COURSE_CONTENT` applies); lesson ids from `courses/<slug>/spec/course.json` (cached by ETag of the stored file); card fields `title`, `level`, `hours` (from `spec/course_meta.json`, else the course's first run `params.hours`), `seasons`, `icon` (subject theme → glyph from `icon_set.json`) |
| `store.py` | SQL and in-memory stores for completions, events, saved, goals, course completions |
| `service.py` | `complete_lesson`, `record_event`, `stats`, `courses`, `certificates`, `save`, `unsave`, `set_goals` |
| `search.py` (pure) | `match(query, course)`: NFC + `casefold()` contiguous substring of title or `program_name` (the course subject); `search(query, mine, catalogue)` ordering and cap |
| `notifications.py` (pure) | run selection for Req 20.5 (`awaiting_approval(run)`, `completed`, `failed`; latest change = `updated_at`; 168 h window; newest first; ≤ 20) |

**Lesson completion** (one transaction): `INSERT INTO lesson_completions … ON CONFLICT DO NOTHING RETURNING completed_at`. Only when a row was inserted: insert a `learning_events` row (`lesson_completed`), compute progress against the current lesson set, and when it is 100 insert `course_completions (completed_on = completion date in tz) ON CONFLICT DO NOTHING`. A repeated call returns `created=false` with the original time (Req 15.4). The user id always comes from the Subject (Req 15.5).

**Streak.** Let D be the set of Learning_Days in tz, T today in tz. Start at T if T ∈ D, else T − 1. Count consecutive days in D going back from the start; if the start is not in D, the streak is 0.

**Ordering** (Req 9.5, 12.11). Courses with a Learning_Event come first by `last_event_at` descending; the rest follow by `title.casefold()` ascending, ties by slug.

**Privacy.** The export adds a `learning.json` (completions with times, events, completion dates, saved list, weekly goal, decrypted milestone text) and a `branding.json` (the user's stored override and asset ids, plus the asset files). Deletion removes the rows of all seven new user-scoped tables in the `delete_rows` step (Req 15.9, 17.8).

### Part F: Frontend

**New folders**

| Path | Content |
|---|---|
| `src/storage/migrateKeys.ts` | Storage_Key_Migrator: pure `planMigration(entries)` and `migrateStorageKeys(local, session)` |
| `src/storage/keys.ts` | LUIM key builders: `luim.pref.<name>.<uid>` (or `.anon`), `luim.sidebar.collapsed`, `luim.voice.consent`, `luim.branding.owner`, `luim.branding.cache.<uid>` |
| `src/branding/` | `defaults.ts` (imports `@branding/default.json`), `validate.ts`, `resolve.ts`, `contrast.ts`, `derive.ts`, `pairs.ts` (TypeScript ports used for the cache check and the editor preview; the server stays authoritative), `apply.ts`, `cache.ts`, `BrandingProvider.tsx`, `PublicBrandingProvider.tsx`, `BrandImage.tsx`, `Wordmark.tsx`, `strings.ts` |
| `src/shell/` | `DashboardShell.tsx`, `Sidebar.tsx`, `Header.tsx`, `Footer.tsx`, `ToastProvider.tsx`, `Modal.tsx` (+ `useFocusTrap`), `NotificationsPanel.tsx`, `SearchBox.tsx`, `EnvironmentBadge.tsx`, `ProfileButton.tsx`, `PromoCard.tsx`, `navigation.ts` |
| `src/views/` | one folder per view (below) |
| `src/learning/api.ts` | typed client for Part D with 5 s and 10 s `AbortController` timeouts |
| `src/styles/fonts.css`, `src/styles/luim.css` | `@font-face` rules (relative `url()` to `../../../assets/fonts/…`, `font-display: swap`), shell and component styles using only `var(--luim-*)` |

**Storage_Key_Migrator.** `main.tsx` calls `migrateStorageKeys(window.localStorage, window.sessionStorage)` inside a `try` before `createRoot`. For each area that can be opened: list keys (snapshot first, since `Storage` indices shift on writes), and for each key with a legacy prefix (`ddi-ai.pref.`, `ddi.sidebar.`, `ddi.voice.`; case-sensitive, from the first character) compute the LUIM key by replacing only the prefix. If the LUIM key has no entry (`getItem` returns `null`), `setItem(luim, value)`, read it back, and remove the legacy key only when the read-back equals the value. If the LUIM key already holds a value, remove the legacy key. Every step has its own `try`; a failure leaves that legacy key as it was and continues (Req 6.1–6.6, 6.8). `preferences.ts`, the Sidebar collapse state and `ConsentContext` switch to `keys.ts` (Req 6.9). `fallbackDisplayName()` changes to the local part of the email, unchanged except truncation to 80 code points (Req 20.3).

**Display name upload** (Req 6.7, 6.10). After `/api/me/shell` reports `display_name_stored: false`, the shell reads `luim.pref.display_name.<uid>`; if the trimmed value is 1–80 code points it sends one `PUT /api/me/display-name` per dashboard start. On failure the local value is shown for the session and retried at the next start.

**BrandingProvider.** Holds `{effective, sources, replaced, status}` in context. `applyBranding(b)`:
- computes `derive_palette` and calls `root.style.setProperty(name, value)` for each token, derived colour and `-rgb` triplet;
- sets `--luim-font-body`, `--luim-font-heading`, `--luim-font-wordmark` to the family plus the manifest fallback stack ending in `serif` or `sans-serif` (Req 31.8);
- never creates `<style>` elements and never assigns `style.cssText` or a `style` attribute.

The cache value is `{v:1, user_id, saved_at, effective}`. It is validated with `validate.ts` (Req 21.1 constraints, same rules as the server) before use and discarded when invalid, unreadable or owned by another user (Req 26.6). Sign-out and session expiry remove the cache and the owner pointer before the sign-in page renders (Req 26.4). On a confirmed save, the editor hands the returned Effective_Branding to the provider, which applies it within the same render (Req 25.6). The Assistant name shown in the Assistant card and input label comes from `fields.assistant_name`, which is Org-only and therefore never an override value (Req 18.3).

**Public_Pages** use `PublicBrandingProvider`: first frame Default_Branding, then `GET /api/branding/public` with a 5 s timeout; errors keep Default_Branding (Req 26.1, 26.3). Headings use the Org Product_Name ("Sign in to …", "Create your … account", Req 1.3). The document title is set with `document.title` by a `useDocumentTitle(viewName)` hook (Req 1.2).

**Logo placements** (Req 2.11, 26.7, 26.8). A shared `PublicHeader` component renders `<BrandImage field="logo" surface={background}>` above the page heading on every Public_Page (sign-in, sign-up, email verification, password reset request and completion, pricing, the three legal pages); it replaces the `logo_full_color.png` image in `LoginPage.tsx` and `public/authUi.tsx`. The page hero that showed `logo_white.png` shows the Effective_Branding Logo on `panel` with the same plate rule. The Sidebar and the Catalogue page show the Brand_Mark. No frontend file imports from `assets/brand/` any more; a test fails on such an import.

**Dashboard_Shell layout**

```mermaid
flowchart LR
  subgraph Shell[Dashboard_Shell]
    SK[Skip to main content link] --> SB
    SB[Sidebar: nav landmark 'Main'<br/>BrandImage + Wordmark<br/>Workspace_Label<br/>7 items, Studio, Admin<br/>Promo_Card, Profile_Button]
    HD[Header: banner<br/>menu toggle ≤650 px, Search_Box,<br/>Environment_Badge ≥951 px, Notifications ≥651 px, avatar]
    MA[Main_Area: main element id main<br/>RequireAccess inline, then Outlet]
    FT[Footer: contentinfo<br/>Wordmark, Tagline, Footer_Text, LegalFooter]
  end
  TO[Toast role=status, polite, mounted at load]
  MO[Modal layer: focus trap, inert outside]
```

- **Sidebar.** `navigation.ts` keeps the checker-readable object-literal format. Sections: `menu` (Home `/`, Create a course `/courses/new`, My learning `/courses`, Explore `/catalogue`, Certificates `/certificates`, Saved `/saved`, Settings `/settings`), `studio` (Runs, Consent, Upload recording, Record with microphone, Voice profiles, Edit program), `admin` (Admin console `/admin/users`, Organisation branding `/organisation/branding`). Each item has a pure `isActive(pathname)` implementing Req 8.9; `activeItem(pathname)` returns at most one id. Studio and Admin items render only when their id is in `nav.allowed`.
- **Header.** Search_Box: `<input type="search" aria-label="Search courses">`; Enter with non-blank text navigates to `/search?q=<encoded, trimmed, ≤200>`. Notifications_Button: `aria-label="Notifications"`, `aria-expanded`, `aria-controls`; the panel closes on Escape or a second activation and returns focus (Req 20.10). Avatar initials use `initials(displayName)` (Req 20.4).
- **Toast.** `ToastProvider` exposes `show(message)`. The live region is in the DOM from page load. A new message replaces the current one and restarts a 3,200 ms timer. Under reduced motion the slide transition is removed and the timer is unchanged (Req 7.8, 7.13, 29.6, 29.9).
- **Modal.** Rendered in a portal. Siblings of the portal root get `inert` while open. Focus moves to the first focusable element, Tab and Shift+Tab cycle inside, Escape or Cancel closes without saving and restores focus to the opener (Req 7.9, 7.14, 7.15).
- **Mobile drawer** (≤ 650 px). The Sidebar gets `inert` and `aria-hidden` while closed. Opening moves focus into it and traps it there. Escape, the toggle, navigation or widening past 650 px closes it and returns focus to the toggle, which carries `aria-expanded` (Req 29.5, 30.4–30.7).
- **Menu_Icons.** The registry gains ids `home`, `create-course`, `my-learning`, `explore`, `certificates`, `saved`, `settings`, `runs`, `consent`, `upload-recording`, `record-microphone`, `voice-profiles`, `edit-program`, `admin-console`, `org-branding`. New project-authored glyphs: `home`, `sparkle`, `stack`, `compass`, `award`, `bookmark`, `gear`, `palette`; existing: `pulse`, `shield-check`, `upload-tray`, `microphone`, `voice-user`, `pencil`, `padlock`. Unused glyph files (`dashboard`, `plus-circle`, `user`) and their credits entries are removed. `MenuIcon` draws the glyph stroke with its fill gradient and no tile, like the reference. Fill keys are Brand_Kit keys that map to tokens (`colors.accent` → `--luim-accent`, `subject_themes.default.accent_2` → `--luim-accent-2`, `colors.text_on_dark` → `--luim-text`), so icons follow the current branding while the checker still validates keys against `discovery/brand_kit.json`. Each section uses distinct fills from single and two-stop combinations of these three keys.

**Route map** (all signed-in routes are children of `DashboardShell`)

| Path | View | Reused code |
|---|---|---|
| `/` | `HomeView` | Program_Builder form values (`newCourseForm.ts`) |
| `/courses/new` | `CreateView`; `?builder=1` with history state shows `NewCoursePage` pre-filled | `NewCoursePage`, `EstimateStep` |
| `/courses` | `MyLearningView` | — |
| `/courses/:slug` | `CourseOutlineView` | `api/courses.ts` |
| `/courses/:slug/lessons/:lessonId` | `LessonView` | `VideoPlayer`, `QuizView`, `LabView`, `WidgetView`, `labApi`, `useLoad` |
| `/courses/:slug/capstone` | `CapstoneView` (existing assessment view) | `AssessmentView` |
| `/catalogue` | signed in: `ExploreView`; signed out: existing `CataloguePage` | `CataloguePage` purchase prompt |
| `/certificates`, `/saved`, `/settings`, `/settings/branding`, `/assistant`, `/search` | `CertificatesView`, `SavedView`, `SettingsView`, `BrandingEditorView` (user), `AssistantView`, `SearchView` | `AssistantContext`, `sse.ts` |
| `/organisation/branding` | `BrandingEditorView` (Org) | — |
| existing paths | unchanged pages inside the shell (`/runs/:id`, `/profiles…`, `/consent`, `/enroll/*`, `/programs/edit`, `/courses/:slug/edit`, `/account…`, `/profile`, `/billing…`, `/my-courses`, `/settings/privacy`, `/admin/*`) | existing pages |
| Public_Pages | unchanged routes with `PublicBrandingProvider` | existing pages |

**Views** (selected behaviour; the rest follows the requirements text):
- **Home.** Greeting: `render(greeting, firstWord(displayName))` replaces every `{name}`; the accent ✦ is a separate `aria-hidden` span. Hero feature chips take decorative glyphs from a fixed cycle (✧, ◈, ↗) by position, `aria-hidden`; the Default `hero_features` items are stored without glyphs. Courses, progress and stats load in parallel; each panel has its own error-with-retry state (Req 9.12, 10.12).
- **Create.** Inline Program_Builder validation of the goal reuses `validateCourseForm` messages. Submit navigates to `/courses/new?builder=1` with `state.prefill = {program, level, hours, demoEmphasis}`; a reload without state shows the Create view again. The Program_Builder's visual style text becomes "Backgrounds in your organisation's brand colours." (Req 2.4).
- **Course outline.** `RequireAccess` gets an `onDenied` render prop for course routes, so a 402 renders the purchase prompt plus Preview_Lesson links from `/api/me/courses` `previews` (which gain `lessons:[{id,title}]`), and a 404 or a denial with no preview renders "course not found" (Req 13.6, 13.8).
- **Lesson.** ARIA tabs with roving `tabIndex` and Left/Right/Home/End/Enter/Space (Req 14.9). `VideoPlayer` gets an `onEnded` callback that calls the completion endpoint (Req 15.1). Lab `onAllValidatorsPassed` and quiz `onSubmitted` call `POST /api/learning/courses/{slug}/events`.
- **Explore.** Merges the public `GET /api/catalogue` list with `GET /api/learning/courses`: entitled courses show Course_Progress and Continue or Review; others show the existing `CataloguePage` purchase prompt and no progress (Req 16.2).
- **Settings.** Display_Name form, Workspace_Subtitle, links to `/settings/branding`, `/profile`, `/account`, `/billing` and `/settings/privacy`, the Edit learning goal Modal, a Sign out button (moved here from the old Sidebar), and the icon credits section. The credits section names the Org-resolved `icon_owner` as plain text, shows a link only when the bundled `CREDITS.json` entry has a non-empty http(s) `licence_url`, and shows a "no icon owner is configured" notice when the value is empty (Req 20.1, 28.6, 28.8, 28.9).
- **Assistant.** Uses the existing `AssistantContext` (shared with the panel), so limits, isolation and sign-out clearing are unchanged. The chat log is `role="log" aria-live="polite"`. While a reply streams, its bubble carries `aria-hidden="true"`; when the `done` or `fallback` event arrives, the final text is inserted as a new node without `aria-hidden`, so the full reply is announced once and focus does not move (Req 18.6).
- **Branding_Editor.** Form state is the unsaved submission. On each change (debounced to 16 ms), it runs `validate.ts`, `resolve.ts`, `derive.ts` and `pairs.ts` in TypeScript on the would-be Effective_Branding and renders the preview from a scoped palette applied with `style.setProperty` on the preview container element only (Req 25.2). Lock toggles and Org-only fields appear only for Admins (Req 25.1, 25.4, 25.8). The Identity section has upload controls for `logo` and `brand_mark` and text fields for `logo_alt` and `brand_mark_alt`; the preview shows the Logo with the plate rule.

**Tailwind.** `tailwind.config.js` drops the `brand.*` hex colours and the hard-coded gradients and shadows. New semantic colours use the variables: `bg: 'rgb(var(--luim-bg-rgb) / <alpha-value>)'`, likewise `panel`, `line`, `fg`, `muted`, `accent`, `accent2`, `chrome`, `label`, `on-accent`, `danger`. `fontFamily` maps to `var(--luim-font-*)`. Screens are mobile-first: `tablet: '651px'`, `laptop: '951px'`, `desktop: '1201px'`, `wide: '1550px'`. The shared component classes in `index.css` (`.card`, `.btn-*`, `.field-input`, `.badge-*`, headings) are restyled on these tokens, so existing pages adopt the LUIM look without per-page edits. `scripts/check-tailwind-legacy.mjs` fails CI when `brand-(navy|gold|surface|ink|bronze|blue|night|deep)` or `bg-brand-*` gradient utilities remain in `frontend/src`. The error colour `--luim-danger` is derived as `adjust_to_pass(hsl(0°, 70 %, 60 %), panel, 4.5)`.

**Responsive sizes** (rem at a 16 px root; layout widths in px)

| Viewport | Sidebar | Header | Hero headline | Other |
|---|---|---|---|---|
| ≥ 1550 | 226 (80 collapsed) | 82 | 3 rem (48 px) | rail 280 px |
| 1201–1549 | 226 (80 collapsed) | 82 | `clamp(2.325rem, 3.1vw, 3rem)` (3.1 vw at the default root) | rail 280 px |
| 951–1200 | 195 | 82 | 2.1875 rem (35 px) | rail 240 px, ideas 2 columns, prompt row wraps |
| 651–950 | 195 | 82 | 2.625 rem (42 px) | single column, rail below as 2 columns, Quote and badge hidden, lesson list scrolls horizontally (items ≥ 140 px) |
| ≤ 650 | drawer 226 | 65 | 2.3125 rem (37 px) | menu toggle, Notifications hidden, rail 1 column |

Text uses rem only, minimum 0.75 rem. Long labels wrap rather than truncate, so 200 % text size clips nothing (Req 29.7). `@media (prefers-reduced-motion: reduce)` removes transforms and transitions for idea cards, drawer, Toast, hover, active item and progress fill (Req 29.6).

**Fonts.** `assets/fonts/fonts.json` lists each family with its files, weight range, style, licence file and generic fallback. DM Sans (`DMSans-VariableFont.ttf`, `DMSans-OFL.txt`) and Manrope (`Manrope-VariableFont.ttf`, `Manrope-OFL.txt`) are vendored from the upstream `google/fonts` repository with exact upstream commit hashes recorded in the manifest; the existing Fraunces and Inter files are renamed to bracket-free names (the `find_fonts` globs still match). Georgia and Arial are marked `system: true`. Vite copies and hashes the font files referenced in `fonts.css`; `vite.config.ts` adds `../assets/fonts`, `../config/branding` and `../design/luim/assets` to `server.fs.allow` (alias `@luim-assets` for the last), and the frontend Dockerfile copies the three directories. The Google Fonts `<link>` tags are removed from `frontend/index.html` (Req 31.1, 31.2).

### Part G: Video pipeline

**Logo variants** (`ddi_ai/brand/logo_variants.py`, pure over Pillow images; used by `build_kit`, snapshot capture and tests):

```text
derive_variants(src) -> {full_color, black, white}, each with pixels, status, plated, note
  full_color = src unchanged (byte copy when written from a file)
  if has_real_alpha(src):                       # min alpha < 250
      black = RGB set to #000000, alpha kept    status "derived", plated false
      white = RGB set to #ffffff, alpha kept    status "derived", plated false
  else:                                         # opaque, e.g. a starfield
      black = white = pixel copy of src         status "derived", plated true,
                                                note "opaque source: full image used; plate where contrast requires"
  every output has src.size and src's alpha channel
use_on(variant) = "light" if ratio(rep, #ffffff) >= ratio(rep, #000000) else "dark"
  rep = #000000 (recoloured black), #ffffff (recoloured white), logo_colors.blue (full_color and plated copies)
```

The same function makes the marks from the Brand_Mark. `kit._logo_contrast` scores a `plated` variant with `logo_colors.blue`, as it scores `full_color`, because the pixels are the same; recoloured variants keep `#000000` and `text_on_dark`. Nothing else in `pick_logo` changes.

**Snapshot capture** (Req 27.1). `RunLauncher.launch` and the CLI's new-run path call `capture_render_snapshot(run_id)` before the run is first saved. It resolves Org_Branding else Default_Branding (never an override) for `product_name`, `tagline`, `logo`, `brand_mark`, `accent`, `accent_2`, `background`, `text`, `font_heading`, `font_body`, `use_subject_themes`. It copies the Logo to `runs/<run_id>/branding/logo.<ext>` and the Brand_Mark to `runs/<run_id>/branding/brand_mark.<ext>`, and writes their variants next to them with `derive_variants` (Req 3.6). It samples `logo_colors` from the Logo with the existing sampler. Resumes and re-renders never capture again. A run with no snapshot (created before migration 0012) uses `default_render_snapshot()`, computed on each load from the committed Brand_Kit files and never stored (Req 27.8, 32.4).

**`kit_for_run(run, base_kit) -> BrandKit`** builds an in-memory `BrandKit`:
- `name` and `tagline` from the snapshot; `website = ""`;
- `colors`: `primary = background`, `accent = accent`, `background = text`, `text = background`, `text_on_dark = text`, so the existing `text_color_for` chooses between the snapshot `text` and `background` (Req 27.7);
- the `default` subject theme: `accent`, `accent_2`, `background_dark = background`, `background_light = text`, `default_background = "dark"`;
- `use_subject_themes` on: the other base-kit themes are kept (Req 27.4); off: every theme key maps to a copy of the `default` theme, so `theme_for()` returns the snapshot palette for every course (Req 27.5);
- `logos[variant].prepared` points at the run's Logo variant and `logos[variant].mark` at the run's Brand_Mark variant, with `status`, `plated` and `use_on` from `derive_variants`; `logo_colors` comes from the snapshot. For the Default Logo the variants are the committed Brand_Kit files, so `full_color` is the Brand_Kit `full_color` variant (Req 27.13). `pick_logo` and its plate fallback are unchanged (Req 27.6). An unreadable Logo or Brand_Mark copy switches that image's variants to the Default_Branding files of the same field and the run continues with a QA note (Req 27.11).

**Logo placement in media** (Req 27.13). Title cards, outros and thumbnails draw `prepared` of `full_color` through `pick_full_logo(kit, bg)`, which returns `full_color` with `needs_plate = _logo_contrast(kit, "full_color", bg) < 3.0` and the plate drawn as `pick_logo` draws it. Other surfaces that draw a logo keep `pick_logo`. Places that draw `mark` today draw the Brand_Mark variant; no other place draws the Brand_Mark.

**Fonts.** `fontset_for(snapshot)` resolves heading and body families through the manifest to the same TTF files the dashboard serves (Req 27.10). A system family or an unreadable file uses the Default_Branding family of the same role (Manrope for headings, DM Sans for body) and records a warning (Req 27.12). `find_fonts()` gains `heading_family` and `body_family` parameters and caches per (directory, families).

**Call sites** that load the kit directly today switch to the run kit passed in `PhaseContext.brand_kit`: `orchestrator/stages.py` `_kit()`, `orchestrator/phases.py` packaging, `agents/thumbnail_designer.py`, `agents/qa_critic.py`, `spec/documents.py`, `publisher/packager.py`, `visuals/palette.py`. Standalone CLIs (`agents/publisher.py`, `video_pipeline/icons.py`) use `default_render_snapshot()`. The demo truncation notice becomes `[output truncated by {kit.name}]` (Req 1.9). Files rendered before deployment are not touched until their run resumes or a lesson is re-rendered (Req 27.9); `RENDER_VERSION` is not bumped, so caches of unchanged inputs stay valid, and the brand-kit hash in the render cache keys changes only when the kit content changes.

**Brand_Kit file.** `discovery/brand_kit.json` is regenerated by `build_kit.py` from Default_Branding: `name` "Luim", `tagline` "Learn. Explore. Master.", `website` "", `colors` as mapped above, and `logos` with `source` naming the Default file. `build_kit` writes into `assets/brand/` `logo_full_color.png` (byte copy of `design/luim/assets/logo.png`), `logo_black.png` and `logo_white.png` (from `derive_variants` of the Logo), `logo_full_color_mark.png`, `logo_black_mark.png` and `logo_white_mark.png` (from `derive_variants` of `design/luim/assets/brand.png`), and `logo_preview.png` (existing `make_preview` on the three Logo variants). It removes every other file in `assets/brand/`, which deletes the seven Desert Diamond images. `logo_colors` is sampled from the Logo, with the note naming `design/luim/assets/logo.png` as the source. The default theme label is `"Site default"`, and `subject_themes_note` states that every subject theme uses the Logo, Brand_Mark and fonts from the run's Render_Branding_Snapshot (Req 2.2, 2.3, 2.10). Because `build_kit` writes binary files, it is run by the operator at the checkpoint of Part I, after the Logo file is added.

### Part H: Rebrand mechanics

**Brand_Literal_Check** (`scripts/check_brand_literals.py`, Python 3.12, no dependencies beyond the standard library):
- Files: `git ls-files -z` (tracked files only). Each path is checked as text; each file's bytes are scanned too.
- Patterns: `desert[ _-]?diamond[ _-]?inc`, `desert[ _-]?diamond`, `discovery[ _-]?and[ _-]?pursuit` (case-insensitive), and `DDI-A[Ii]` (case-sensitive). The patterns are built so the script's own source does not match them. Overlapping matches report the longest.
- Text files (UTF-8 decodable) report `path:line: literal`. Binary files report `path@offset: literal`; PNG `zTXt` and `iTXt` chunks are also decompressed and scanned. Path matches report `path (file name): literal`.
- Allowlist `scripts/brand_literals_allowlist.json`: `{"directories": [".kiro/"], "entries": [{"path": "…", "literal": "…", "reason": "…"}]}`. A match in an allowlisted file passes only when it lies inside an occurrence of that entry's exact string. Expected entries: the legacy voice prefix in `voice_verification.py` (Req 5.2). The legacy storage keys and the internal identifiers are lower-case and never match. No legacy MFA issuer entry is needed because verification does not read the issuer. Test fixtures build literals at run time in a temporary directory, so no committed fixture needs an entry.
- Exit 1 with one line per match; exit 2 when it cannot run (for example, `git` missing).

**Clean-up sweep** (occurrences found by reading the repository; the check confirms nothing is missed): frontend strings and alt text (`Layout.tsx` removed, `LoginPage.tsx`, `SignInPage.tsx`, `SignUpPage.tsx`, `NewCoursePage.tsx`, `ConsentForm.tsx`, `api/client.ts` comment, `MfaEnrolPage.test.tsx` fixture), backend strings (`assistant/service.py` prompt, `assistant/guard.py` decline text, `workers/auth_mail.py`, `privacy/deletion.py`, `privacy/export.py`, `accounts/breach.py`, `cli/main.py`, `orchestrator/agent.py`, `demo/executor.py`, module docstrings and comments), `config/schema.py` and `config/base.yaml` (`app.name: LUIM`), `Caddyfile` and Dockerfile comments, `.github/workflows/ci.yml` header, `README.md`, `frontend/README.md`, `DEPLOYMENT_GUIDE.md`, `discovery/README.md`, `assets/backgrounds/README.md`, menu icon credits. `Luim Prompt.txt` at the repository root matches by file name; the working default is to move it under `.kiro/` with `git mv`.

**Removals** (Req 2.2, 3.7): the three `discovery/desert diamond logo*.png` files, `discovery/brand.json`, `discovery/homepage.png`, `discovery/programs.json` and `discovery/output/` (outputs of the earlier run against the old site); the old `assets/brand/` images are replaced by `build_kit` (Part G). `.dockerignore` gains `design/**` followed by `!design/luim/assets/**`, and a CI step greps `frontend/dist` for `cdn-cgi/challenge-platform`.

**Discovery scripts** (Req 2.5, 2.9). `discover_brand.py` and `discover_brand.js` take the URL only from `argv[1]`, validate it with `urllib.parse` / `new URL()` (absolute, `http` or `https`), and print usage and exit 2 before importing Playwright or opening any connection.

**Menu_Icon_Checker** (Req 28). `licence_url` becomes optional: absent, empty or whitespace-only passes; present and not a string fails; a non-empty string that is not `^https?://\S+$` fails. `icon`, `source` and `licence` remain required and non-empty. New check: read `config/branding/default.json` and fail with the file and reason when it is unreadable or `icon_owner` is missing, empty, whitespace-only, over 80 code points or has control characters; for every entry whose `source` starts with `Project-authored`, the `licence` must equal `"Proprietary, owned by " + icon_owner` after trimming. `source` format: `Project-authored for Luim (glyphs/<file>.tsx)`. Existing checks are unchanged.

**MFA** (Req 4.1, 4.2). `MfaService.issuer` becomes `issuer: Callable[[], Awaitable[str]]`, wired to `BrandingService.org_names().product_name`. `enrol()` awaits it and passes it to `provisioning_uri()` for both the issuer parameter and the label prefix (pyotp percent-encodes reserved characters). `verify()` is unchanged.

**Voice clones** (Req 5). `LUIM_CLONE_PREFIX = "LUIM voice profile "` and `LEGACY_CLONE_PREFIX = "Luim voice profile "` (allowlisted). `clone_description(profile_id) = LUIM_CLONE_PREFIX + str(uuid)` (canonical lower-case form). `parse_clone_description(text) -> profile_id | None` accepts either prefix, case-sensitive with the trailing space. The 409 message becomes "this ElevenLabs voice was cloned by {Org Product_Name} for another voice profile". No code edits provider voice descriptions.

**Consent** (Req 1.7, 1.8). `ConsentForm.tsx` renders the Org-resolved Product_Name. `CONSENT_TEXT_VERSION` becomes `voice-consent-v2`. The server adds `product_name` (Org-resolved at signing) to the stored consent form, so the shown wording can be reproduced. Existing records are not touched.

**Names in backend services.** `app.name` (default "LUIM") feeds the API title and description, CLI help, the alert email subject prefix `[LUIM]`, and User-Agents: breach client `"{app.name with spaces as hyphens}-Auth-Service"`, research client `"{…}/{version} (+{contact})"` (Req 1.4, 4.3, 4.4, 4.8). Account, privacy and consent emails take the Org-resolved Product_Name at send time from `BrandingService.org_names()` (Req 1.7). The dev profile sets `email.from_address: no-reply@luim.localhost` and `assistant.support.email: support@luim.localhost` (Req 4.5). The Assistant system prompt and fixed replies take `org_names()` and pass both names as JSON-quoted data fields in the context block, never in the instruction text (Req 4.6, 4.7, 18.4).

**Docs.** `README.md`, `frontend/README.md` and `DEPLOYMENT_GUIDE.md` use "Luim" in prose and, in commands, code blocks and paths, the `luim/` package, the `luim` command and `LUIM_` env names (Req 1.6); a Legacy_Alias is named only in the upgrade section or where the text says it is deprecated. The deployment guide's migration section gains, before the upgrade step, the backup instruction, the restore procedure and the data-loss statement of Req 32.5, and states that replacing `config/branding/default.json` or a Default image needs both images rebuilt so the first-paint fallback matches the server. The upgrade section of Req 34.11 is specified in Part I.

**README header** (Req 1.10). The first element of `README.md`, above the first heading, is `<p align="center"><img src="design/luim/assets/logo.png" alt="Luim, LEARN • EXPLORE • MASTER" width="420"></p>`. A test reads `default.json` and asserts that `src` equals the Default `logo` file and `alt` equals the Default `logo_alt`, and that no user-facing document references `assets/brand/` or a Desert Diamond image.

**Default image check in CI** (Req 3.10). The `checks` job runs `python -m ddi_ai.branding.check_images` (Part A). It fails with, for example, `design/luim/assets/logo.png: exists: file not found` or `design/luim/assets/logo.png: dimensions: 5120x2880 exceeds 4096 px`.

### Part I: Package rename (`ddi_ai` → `luim`)

#### Implementation order

Implementation agents can create and edit files but cannot run commands or move directories. The work is therefore split into two stages and one operator checkpoint, and the task list follows this order.

```mermaid
flowchart TD
  S1["Stage 1, agents: all other rebrand work under ddi_ai/<br/>Parts A-H, env_names fallback, CLI alias, legacy_names registry,<br/>Celery and cache-key pinning, compose, Docker, Caddy, CI, monitoring,<br/>backup scripts, docs, upgrade section"]
  S2["Stage 2, agents: rename tooling<br/>package_rename_common.py, check_package_rename.py + allowlist,<br/>rename_package.py, gen_legacy_fixtures.py, compatibility tests,<br/>guarded CI steps; tool tests run on temporary trees"]
  CP["Checkpoint, operator"]
  C1["1. add design/luim/assets/logo.png"]
  C2["2. python scripts/gen_legacy_fixtures.py<br/>on the pre-rename tree"]
  C3["3. python scripts/rename_package.py --dry-run, review"]
  C4["4. python scripts/rename_package.py"]
  C5["5. python scripts/rename_package.py --check, expect exit 0"]
  C6["6. pip install -e .[dev], so the luim and ddi commands exist"]
  C7["7. python -m luim.branding.build_kit, writes assets/brand/"]
  C8["8. pytest, npm test, vite build, Playwright suites, then commit"]
  S1 --> S2 --> CP --> C1 --> C2 --> C3 --> C4 --> C5 --> C6 --> C7 --> C8
```

Every Stage 1 and Stage 2 file is written so it works both before and after the move: imports inside the package are absolute `ddi_ai.` imports that the script rewrites, or relative imports where the code must not name the package (the CLI alias); code that needs the package name reads it at run time (`__name__.split(".")[0]`); compose, Docker and CI edits that do not depend on the directory use only the new names plus the `DDI_` fallbacks. The two CI steps that cannot pass before the move are guarded (decision v). Stage 2 tests exercise the tools on temporary trees and do not depend on the real move.

#### Table I-1: Renamed names

| Item | Before | After | Written by |
|---|---|---|---|
| Package directory | `ddi_ai/` | `luim/` | script (`git mv`) |
| Imports, `-A`, `python -m`, gunicorn app path, `pyproject.toml` package discovery, package data, coverage, bandit target | `ddi_ai…` | `luim…` | script (rewrite) |
| Distribution name, frontend package name | `ddi-ai`, `ddi-ai-voice-studio` | `luim`, `luim-voice-studio` | script (rewrite) |
| Console commands | `ddi` | `luim`, plus the deprecated `ddi` alias | agents write both `[project.scripts]` entries pointing at `ddi_ai.cli.*`; the script rewrites the paths |
| Nested env prefix | `LUIM__` | `LUIM__`, `LUIM__` read as fallback | agents |
| Flat env variables | `LUIM_PROFILE`, `LUIM_CONFIG_DIR`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, `LUIM_SIGNING_KEY`, `LUIM_WEBHOOK_SECRET`, `LUIM_API_KEYS`, `LUIM_API_KEY_REQUIRED`, `LUIM_RATE_LIMIT_PER_MINUTE`, `LUIM_GEOIP_CITY_DB` and the test switches of decision (x) | same names with `LUIM_`, `DDI_` read as fallback | agents |
| Compose variables | `LUIM_SECURE_ROOT`, `LUIM_DOMAIN`, `LUIM_IMAGE_TAG` | `${LUIM_X:-${LUIM_X:-<old default>}}` (for `DOMAIN`: `${LUIM_DOMAIN:-${LUIM_DOMAIN:?set LUIM_DOMAIN}}`) | agents |
| Image profile | `ENV LUIM_PROFILE=prod` | `ENV LUIM_DEFAULT_PROFILE=prod` (decision w) | agents |
| Images | `ddi-ai`, `ddi-ai-frontend` | `luim`, `luim-frontend` | agents |
| Containers (dev compose) | `ddi-ai-postgres`, `ddi-ai-redis` | `luim-postgres`, `luim-redis` | agents |
| Networks | `ddi-edge`, `ddi-backend`, `ddi-monitoring` | `luim-edge`, `luim-backend`, `luim-monitoring`; the monitoring file joins external `luim-edge` | agents |
| Caddy site address | `{$LUIM_DOMAIN}` | `{$LUIM_DOMAIN}`, set by compose from either name | agents |
| Grafana dashboard | uid `ddi-ai-api`, title, tag, provider `ddi-ai`, file `…/dashboards/ddi-ai.yml`, mount `ddi-ai.json` | `luim-api`, "LUIM API", `luim`, `luim`, `luim.yml`, `luim.json` | agents for content; the script moves the provisioning file |
| Celery app main name, hard-coded logger names | `"ddi_ai"`, `"ddi_ai.orchestrator"`, … | `"luim"`, `"luim.orchestrator"`, … (decisions z, aa) | script (rewrite) |

#### Table I-2: Names that keep their values

| Name | Kind | Where (post-rename path) | Matched by the Package_Rename_Check? |
|---|---|---|---|
| `ddi-ai:kek:v1`, `ddi-ai:dek:<category>` | Internal_Identifier (1) | `luim/security/crypto.py` | yes, allowlisted |
| `ddi-ai:csrf:v1:`, cookie `__Host-ddi_csrf`, cookie `__Host-ddi_rt` | Internal_Identifier (1), (2) | `luim/security/csrf.py`, auth routes | context string yes; cookies no |
| `ddi-ai:csrf-key:v1` | Internal_Identifier (1) | `luim/api/wiring.py` | yes |
| `ddi-ai-audit-genesis` | Internal_Identifier (1), decision (s) | `luim/db/tables.py`, migration 0006 | yes |
| JWT issuer `ddi-ai` | Internal_Identifier (3) | `luim/accounts/jwt_keys.py` | yes |
| Postgres database and user `ddi_ai`, dev password `ddi_ai_dev_password` | Internal_Identifier (4), decision (s) | compose files, `config/base.yaml`, `.env*.example`, `luim/config/settings.py`, `luim/config/schema.py`, CI service settings, `scripts/backup.sh`, `scripts/restore.sh`, docs | yes, one entry per file and string |
| Celery task `ddi_ai.scripts.generate_lesson_script` and every other registered task name | Stable_Legacy_Name | `luim/compat/legacy_names.py` | first one yes |
| Redis prefixes `ddi:run:`, `ddi:auth:` and every other key prefix | Stable_Legacy_Name | `legacy_names.py`, used by `state_manager.py`, `lockout.py` | no |
| Legacy package name in LLM cache keys (`ddi_ai`) | Stable_Legacy_Name | `legacy_names.py` | yes |
| Alembic revision ids, `down_revision`s, table `alembic_version` | Stable_Legacy_Name | `migrations/` | no |
| Metrics `ddi_*`, Prometheus job `ddi-api` | Stable_Legacy_Name, decision (t) | `luim/api/metrics.py`, `monitoring/` | no |
| `X-DDI-Signature`, `X-DDI-Timestamp` | Stable_Legacy_Name, decision (t) | `luim/agents/publisher.py` | no |
| Audit logger `ddi_ai.access.audit` | Stable_Legacy_Name | `legacy_names.py`, used by `access/middleware.py` | yes |
| `ddi.audit_purge`, `ddi.ledger_erase` | Stable_Legacy_Name, decision (t) | `luim/db/tables.py`, migrations | no |
| Export format `ddi-ai-export` | Stable_Legacy_Name, decision (t) | `legacy_names.py`, used by `privacy/export.py` | yes |
| Backup prefix `ddi-ai-` | Stable_Legacy_Name, decision (t) | `BACKUP_PREFIX=ddi-ai` at the top of `scripts/backup.sh` and `scripts/restore.sh` | yes |
| `ddi-sbx-`, `LUIM_REGISTRY` | Stable_Legacy_Name, decision (t) | `luim/sandbox/manager.py` | no |
| Named volumes `postgres_data`, `redis_data`, `caddy_data`, `caddy_config`, `prometheus_data`, `grafana_data`; bind root `/srv/ddi-secure` and its `postgres`, `redis`, `storage`, `backups` subfolders | Stable_Legacy_Name | compose files | no |
| Storage prefixes `ddi-ai.pref.`, `ddi.sidebar.`, `ddi.voice.` | Legacy_Alias (Storage_Key_Migrator) | `frontend/src/storage/migrateKeys.ts` | first one yes |

#### I.1 Env names (`ddi_ai/config/env_names.py`, pure)

```python
def luim_name(name: str) -> str | None        # "LUIM_X" -> "LUIM_X", "LUIM__A__B" -> "LUIM__A__B", else None

@dataclass(frozen=True)
class EnvNotice:
    kind: Literal["deprecated", "ignored"]
    legacy: str                                # e.g. "LUIM_DATA_KEK"
    current: str                               # e.g. "LUIM_DATA_KEK"
    def message(self) -> str                   # names only, never a value

def canonicalise(env: Mapping[str, str]) -> tuple[dict[str, str], tuple[EnvNotice, ...]]
def log_notices(notices, logger) -> None       # at most once per (kind, legacy) per process
def read(env: Mapping[str, str], suffix: str) -> str | None   # for direct readers
```

Rules, applied to upper-cased names as the loader does. A name is set when present and its value is not blank (`value.strip() != ""`), which is how the loader already treats empty values.

| `LUIM_X` | `LUIM_X` | Result | Notice |
|---|---|---|---|
| set | unset | `LUIM_X` | none |
| unset | set | value of `LUIM_X` under `LUIM_X` | `deprecated`: "environment variable LUIM_X is deprecated; use LUIM_X" |
| set | set | `LUIM_X`, whatever the values | `ignored`: "environment variable LUIM_X is ignored because LUIM_X is set" |
| unset | unset | nothing | none |

Every `DDI_` key is removed from the result, and every other key passes through unchanged. Notices never contain a value (Req 34.6, 34.7).

**Loader.** `load_config` calls `canonicalise` first and `log_notices` after, and from then on uses only LUIM names: `ENV_PREFIX = "LUIM__"`, `FLAT_ENV_MAP` keys `LUIM_SIGNING_KEY`, `LUIM_WEBHOOK_SECRET`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, `LUIM_CONFIG_DIR`, and `resolve_profile` in the order profile argument, `LUIM_PROFILE`, `LUIM_DEFAULT_PROFILE`, `ENVIRONMENT`, `dev`. Parsing and precedence over YAML and flat variables are unchanged (Req 34.5). Error messages name the LUIM forms ("set the profile with LUIM_PROFILE instead"). The schema attribute names such as `secrets.ddi_data_kek` stay: they are internal, contain no `ddi_ai`, and renaming them would touch every caller for no visible change.

**Direct readers.** `api/app.py` (`RATE_LIMIT_PER_MINUTE`, `API_KEYS`, `API_KEY_REQUIRED`), `accounts/device.py` (`GEOIP_CITY_DB`), `pacing/preflight.py` (prefixes `LUIM__PACING__` and `LUIM__VIDEO__DEMO__` over the canonicalised environment) and the test switches use `env_names.read` or the canonicalised mapping. Messages such as "LUIM_DATA_KEK is not set" name the new variable.

#### I.2 CLI (`ddi_ai/cli/main.py`, `ddi_ai/cli/legacy_alias.py`)

- `main.py`: `app = typer.Typer(name="luim", …)` and `def main() -> None: app(prog_name="luim")`, so usage lines say `luim` however the program was started (Req 34.2).
- `legacy_alias.py`:

```python
DEPRECATION_LINE = "ddi: this command is deprecated and will be removed in a later release; use luim"

def main() -> None:
    sys.stderr.write(DEPRECATION_LINE + "\n")
    sys.stderr.flush()
    from .main import main as luim_main   # relative: works under ddi_ai/ and luim/
    luim_main()                           # same argv, same stdout, stderr and SystemExit code
```

- `pyproject.toml` `[project.scripts]` is written in Stage 1 as `luim = "ddi_ai.cli.main:main"` and `ddi = "ddi_ai.cli.legacy_alias:main"`; the script rewrites both paths (Req 34.3, 34.4).

#### I.3 Stable_Legacy_Name registry (`ddi_ai/compat/legacy_names.py`)

```python
CURRENT_PACKAGE = __name__.split(".", 1)[0]          # "ddi_ai" before the move, "luim" after
LEGACY_PACKAGE = "ddi_ai"
GENERATE_LESSON_SCRIPT_TASK = "ddi_ai.scripts.generate_lesson_script"
CELERY_TASK_NAMES: frozenset[str]                     # every task name registered before the rename
AUDIT_LOGGER = "ddi_ai.access.audit"
EXPORT_ARCHIVE_FORMAT = "ddi-ai-export"
RUN_KEY_PREFIX, AUTH_KEY_PREFIX = "ddi:run:", "ddi:auth:"
WEBHOOK_SIGNATURE_HEADER, WEBHOOK_TIMESTAMP_HEADER = "X-DDI-Signature", "X-DDI-Timestamp"
METRIC_NAMES: tuple[str, ...]; PROMETHEUS_JOB = "ddi-api"

def to_legacy_path(path: str) -> str      # "luim.x.Y" -> "ddi_ai.x.Y"; identity for other paths
def from_legacy_path(path: str) -> str    # "ddi_ai.x.Y" -> "<CURRENT_PACKAGE>.x.Y"
```

Call sites import these constants: `workers/celery_app.TASK_NAME`, `access/middleware.AUDIT_LOGGER`, `privacy/export.ARCHIVE_FORMAT`, the Redis key prefixes, the publisher headers and the metric definitions. The crypto strings stay in the security modules where they are used, each with its own allowlist entry.

- **Celery** (Req 34.12). Every task keeps its explicit `name=`. A test asserts that the set of registered names, excluding Celery built-ins, equals `CELERY_TASK_NAMES` and the pre-rename list recorded by the fixture generator.
- **Checkpoints** (Req 34.13). `RedisStateManager` keeps `RUN_KEY_PREFIX`. `GenerationRun.render_branding_snapshot` is optional, so checkpoints saved before this feature validate unchanged.
- **LLM cache** (Req 34.14). `CachedLLMClient.complete_json` passes `schema_name=to_legacy_path(f"{schema.__module__}.{schema.__qualname__}")`, so the key for a request is the same before and after the move. `CACHE_FORMAT` is unchanged. Stored values that name `ddi_ai.` paths are read through `from_legacy_path`; today only cache keys carry such paths.
- **Alembic** (Req 34.17). The script rewrites imports in `migrations/env.py` and in revision files; it changes no `revision`, `down_revision` or version table name.
- **Metrics, webhook headers, audit logger** (Req 34.18). Unchanged constants. `METRIC_NAMES` lists every metric the API exposes: the `ddi_*` names in `api/metrics.py` and the `http_*` names registered by `_Metrics` in `api/app.py`. A test asserts the pinned values, that both modules register exactly those names, and that every metric and job named in `monitoring/alerts.yml`, `monitoring/prometheus.yml` and the dashboard is in `METRIC_NAMES` or equals `PROMETHEUS_JOB`.

#### I.4 Compose, Docker, CI and operations files (Stage 1)

- `docker-compose.yml`: container names `luim-postgres` and `luim-redis`; `POSTGRES_DB`, `POSTGRES_USER`, the password default and the `pg_isready` arguments keep `ddi_ai`.
- `docker-compose.prod.yml`: `image: luim:${LUIM_IMAGE_TAG:-${LUIM_IMAGE_TAG:-latest}}` and `luim-frontend:…`; network keys `edge` and `backend` stay, with `name: luim-edge` and `name: luim-backend`; every bind mount reads `${LUIM_SECURE_ROOT:-${LUIM_SECURE_ROOT:-/srv/ddi-secure}}`; Caddy gets `LUIM_DOMAIN: ${LUIM_DOMAIN:-${LUIM_DOMAIN:?set LUIM_DOMAIN}}`. The `-A ddi_ai.workers.celery_app` arguments are left for the script.
- `docker-compose.monitoring.yml`: external network `luim-edge`, own network `name: luim-monitoring`, dashboard mount `…/dashboards/luim.json`.
- `Dockerfile`: `ENV LUIM_DEFAULT_PROFILE=prod`, comments with `luim:latest`, `COPY design/luim/assets ./design/luim/assets`. `frontend/Dockerfile`: comments and the same `COPY`.
- `Caddyfile`: `{$LUIM_DOMAIN}`. `.env.example`, `.env.production.example`: LUIM names, with a comment that `DDI_` names still work but are deprecated.
- `scripts/backup.sh`, `scripts/restore.sh`: `BACKUP_PREFIX=ddi-ai` at the top and every file name built from it; `restore.sh` prints `${LUIM_DOMAIN:-${LUIM_DOMAIN:-}}`.
- `.github/workflows/ci.yml`: image tags `luim:ci` and `luim-frontend:ci`, env names `LUIM_`, and the new steps of the Testing Strategy.
- `CHANGELOG.md` (new if absent): the rename, the deprecated aliases and the earliest removal release (Open Question 19).

The named volume keys and bind-mount sources are not edited, so `docker compose up` from the same checkout directory or with the same `COMPOSE_PROJECT_NAME` mounts the same data (Req 34.10, 32.10). Renaming `container_name` makes Compose recreate those containers on the same volumes. The new network names make Compose create `luim-edge` and `luim-backend`; the old networks are left unused and can be removed after the upgrade.

#### I.5 Package_Rename_Check (`scripts/check_package_rename.py`)

- Shared code in `scripts/package_rename_common.py` (standard library only, Python 3.11+): file listing, text detection, matching, allowlist loading and path normalisation. The rename script uses the same module, so the check and the rewrite agree on every occurrence.
- Files: `git ls-files -z`. When git is unavailable, a directory walk that skips `.git`, `node_modules`, `.venv`, `venv`, `.hypothesis`, `storage`, `dist`, `build` and cache folders, with a warning.
- Matches, case-sensitive: the substrings `ddi_ai` and `ddi-ai`, built by string concatenation so the tools do not match themselves. Each match is classified `import` (`^\s*(from|import)\s+ddi_ai\b`), `module_path` (`ddi_ai\.[A-Za-z_]`) or `other`. Text files (UTF-8 without NUL bytes) are scanned line by line; every tracked path is checked too (decision u); binary contents are skipped.
- Output `path:line: kind: matched text | <line, at most 120 characters>`, or `path (file name): …`; exit 1 on any finding, 2 when it cannot run, 0 otherwise (Req 34.15).
- Allowlist `scripts/package_rename_allowlist.json`:

```json
{
  "version": 1,
  "directories": [".kiro/"],
  "entries": [
    {"path": "luim/compat/legacy_names.py", "text": "\"ddi_ai.scripts.generate_lesson_script\"",
     "kind": "stable_legacy_name", "reason": "Celery task name, Req 34.12"},
    {"path": "luim/security/crypto.py", "text": "b\"ddi-ai:kek:v1\"",
     "kind": "internal_identifier", "reason": "KEK HKDF info, Req 1.5"}
  ]
}
```

  `kind` is one of `internal_identifier`, `legacy_alias`, `stable_legacy_name`, `storage_key`, `migration_data`, `legacy_fixture`. Paths are written in post-rename form; a file under `ddi_ai/` is looked up as `luim/…`, so the same allowlist works before and after the move. A match passes only when it lies inside an occurrence of an entry's exact `text` in that entry's file, so any other occurrence in the same file still fails. The three files of the check itself (check script, common module, allowlist) are its own definitions and are exempt by fixed path.
- The entries are built in Stage 2 from a repository-wide search for `ddi_ai` and `ddi-ai`, classified against Table I-2. Everything not in Table I-2 is rewritten.

#### I.6 Rename script (`scripts/rename_package.py`)

```text
python scripts/rename_package.py [--dry-run | --check] [--with-shim] [--no-git] [--root PATH]
```

1. **Root and safety.** The root is `git rev-parse --show-toplevel`, else the nearest parent of the script that holds `pyproject.toml`. Every path the script reads or writes is resolved and must lie inside the root; anything else stops the script with exit 2 before any change. Writes go to a temporary file in the same directory followed by `os.replace`. `sys.dont_write_bytecode` is set. Nothing is written outside the repository.
2. **State.** `pre`: `ddi_ai/__init__.py` exists and `luim/` does not. `moved`: `luim/__init__.py` exists and `ddi_ai/` is absent or holds only the shim. Anything else, such as both packages present, is `conflict` and exits 2 naming both paths. In `pre` state, applying changes requires `tests/fixtures/legacy/manifest.json` (decision ad); `--dry-run` only warns.
3. **Moves.** `PATH_MOVES = [("ddi_ai", "luim"), ("monitoring/grafana/provisioning/dashboards/ddi-ai.yml", "monitoring/grafana/provisioning/dashboards/luim.yml")]`. Each move runs when the source exists and the target does not: `git mv -- <src> <dst>` when git is available and the source is tracked, else `os.rename` inside the root. A leftover `ddi_ai/` that holds only `__pycache__` folders is removed.
4. **Rewrite.** For every listed text file outside `.kiro/` and outside the check's own files, each `ddi_ai` and `ddi-ai` occurrence that the allowlist does not permit is replaced by `luim`. Bytes are decoded as UTF-8 without newline translation, so line endings and a BOM are kept.
5. **Fix-ups**, each idempotent: remove the line `if: hashFiles('luim/__init__.py') != ''` that follows the marker comment `# luim-rename: guarded until scripts/rename_package.py runs` in `ci.yml`; with `--with-shim`, write the shim and its `pyproject.toml` and Dockerfile lines (I.8).
6. **Report.** Moves, then each changed file with its line numbers and old and new text, in sorted path order, then a summary. `--dry-run` prints the report and exits 0 without writing. `--check` exits 1 if any move, rewrite or fix-up is pending and 0 otherwise. Applying exits 0 after success; a run in `moved` state with nothing pending changes nothing (idempotent).

#### I.7 Legacy fixtures (`scripts/gen_legacy_fixtures.py`)

Run by the operator on the pre-rename tree; it refuses to run when `luim/` exists. It uses test-only keys from `tests/fixtures/legacy/keys.json` (marked as never valid in production) and a fixed clock, and writes `tests/fixtures/legacy/`:

| File | Content | Used by |
|---|---|---|
| `manifest.json` | commit hash, generator version, creation time | rename-script precondition |
| `session.json`, `csrf.json`, `jwt.json` | refresh cookie value with the session row to seed, CSRF token with its session id, an access JWT | session, CSRF and JWT acceptance |
| `encrypted_record.json` | wrapped DEK, ciphertext, AAD and expected plaintext | decryption |
| `celery_message.json`, `celery_task_names.json` | the raw JSON message for `generate_lesson_script` built with `app.amqp.as_task_v2`, the registered names | task run, name pinning |
| `run_checkpoint.json` | Redis key and value bytes (base64) of a saved run | resume, round trip |
| `llm_cache.json` | request, schema path, key and cached value | cache reuse |
| `env.ddi`, `env_resolved.json` | an env file with only `DDI_` names and the resolved configuration, secrets replaced by SHA-256 digests | configuration equality |
| `alembic_revisions.json` | revision ids and `down_revision`s | Alembic history |

Fixture strings that contain `ddi_ai` get `legacy_fixture` allowlist entries.

#### I.8 Compatibility_Shim (only with `--with-shim`)

After the move the script writes `ddi_ai/__init__.py`. On import it issues `DeprecationWarning("ddi_ai is deprecated; import luim")` and installs a `MetaPathFinder` for names under `ddi_ai.`: `find_spec` imports the matching `luim.` module and returns a spec whose loader returns that module object from `create_module` and restores the module's own `__spec__` in `exec_module`, so `import ddi_ai.x` yields the same object as `import luim.x` (Req 34.16). The script adds `"ddi_ai"` to the `pyproject.toml` package list and a `COPY ddi_ai ./ddi_ai` line to the Dockerfile build stage, and the allowlist gets entries for the three. `python -m ddi_ai.…` is not supported by the shim; the upgrade section lists the `luim` replacements.

#### I.9 Upgrade section of the deployment guide (Req 34.11)

Placed before the upgrade step, it states that existing env files work unchanged; lists every renamed variable with its previous name (Table I-1); says `DDI_` names are deprecated and logged with a warning; names the `luim` command and the deprecated `ddi` alias with the earliest removal release; says that the checkout directory name or `COMPOSE_PROJECT_NAME` and the bind-mount root must stay the same; and gives, for an operator who changes either, the procedure: back up, copy each named volume to its new name (`docker run --rm -v old:/from -v new:/to alpine cp -a /from/. /to/`), compare Postgres row counts per table and Redis `DBSIZE` with the originals, and only then start the renamed stack. It also covers stopping the monitoring stack before the upgrade and recreating it afterwards (network rename), the new Grafana dashboard URL, removing the unused `ddi-edge` and `ddi-backend` networks, logger names now under `luim.*` except the audit logger, and replacing `ddi_ai` module paths in any operator-owned scripts.

## Data Models

### Default_Branding file (`config/branding/default.json`, schema version 1)

```json
{
  "schema_version": 1,
  "fields": {
    "product_name": "Luim",
    "wordmark_dot": true,
    "workspace_label": "Your workspace",
    "workspace_subtitle": "Personal workspace",
    "tagline": "Learn. Explore. Master.",
    "footer_text": "Built around your curiosity.",
    "greeting": "Good to see you, {name}",
    "hero_eyebrow": "THE AI LEARNING PLATFORM",
    "hero_headline": "Learn anything.",
    "hero_highlight": "Make it yours.",
    "hero_lead": "From your first question to your next big skill. A learning journey built around you.",
    "hero_features": ["Personalized courses", "Hands-on labs", "Real progress"],
    "promo_kicker": "A little more possibility",
    "promo_title": "Make room for curiosity.",
    "promo_body": "Your next skill starts with a question.",
    "promo_cta": "Create something new",
    "logo": {"file": "design/luim/assets/logo.png"},
    "logo_alt": "Luim, LEARN • EXPLORE • MASTER",
    "brand_mark": {"file": "design/luim/assets/brand.png"},
    "hero_art": {"file": "design/luim/assets/brand.png"},
    "brand_mark_alt": "Luim",
    "background": "#070a10",
    "panel": "#10151f",
    "line": "#252b37",
    "text": "#f6f3ed",
    "muted": "#9099ab",
    "accent": "#edcf8b",
    "accent_2": "#b88b44",
    "font_body": "DM Sans",
    "font_heading": "Manrope",
    "font_wordmark": "Georgia",
    "inspiration_topics": [
      {"label": "Cybersecurity", "glyph": "⛨", "tint": "#153b5c"},
      {"label": "AI & Prompt Engineering", "glyph": "✧", "tint": "#392452"},
      {"label": "Cloud Engineering", "glyph": "⌘", "tint": "#153949"},
      {"label": "Entrepreneurship", "glyph": "↗", "tint": "#48321d"},
      {"label": "Design & Creativity", "glyph": "◉", "tint": "#382944"},
      {"label": "Music Theory", "glyph": "♬", "tint": "#29344c"},
      {"label": "Mathematics", "glyph": "∑", "tint": "#183d35"},
      {"label": "Personal Development", "glyph": "◎", "tint": "#45371d"}
    ],
    "quote_text": "The beautiful thing about learning is that nobody can take it away from you.",
    "quote_attribution": "B. B. KING",
    "milestone_default": "Build a habit. Learn a little every day.",
    "assistant_name": "Luim",
    "icon_owner": "(operator value, Open Question 1)",
    "use_subject_themes": true
  },
  "locked_fields": []
}
```

- Every field of Req 21.1 is present. `use_subject_themes` is `true`, which keeps today's subject palettes; the Reference_Design supplies no value for it.
- **Image references.** An image field holds `{"file": "<path>"}`. The path is relative to `branding.asset_root`, uses `/`, contains no `..` or absolute part, resolves inside the root, has the extension `.png`, `.jpg`, `.jpeg` or `.webp`, and the file passes `inspect_image` (PNG, JPEG or WebP by content, at most 2,097,152 bytes, at most 4096 px on each side, one frame, no trailing data). `logo_alt` repeats only the text in the Logo image; `tagline` keeps "Learn. Explore. Master.".
- **Logo derived data.** The representative colour and opaque flag of the Default Logo are computed at load (Part C) and are not stored in the file. `discovery/brand_kit.json` carries the same values (`logo_colors`, variant `plated`) for the frontend's first frame.
- The greeting, hero, promo, quote and milestone strings are the `design/luim/app.js` and `index.html` texts with the learner name replaced by `{name}` and decorative glyphs removed (Req 3.2). Typographic quote marks around `quote_text` are added by the view.
- The loader rejects any other `schema_version` and any key not in the field registry.
- `default_version` (returned by the effective endpoint) is the SHA-256 of the file bytes.

`config/branding/icon_set.json`:

```json
{"version": 1,
 "glyphs": ["⌂", "✧", "▤", "◈", "⛨", "⌘", "↗", "◉", "♬", "∑", "◎", "✺"],
 "course_icons": {"technology": "⌘", "engineering": "◈", "science": "◎", "mathematics": "∑", "health": "✺",
                  "psychology": "◉", "business": "↗", "law": "▤", "humanities": "▤", "language": "✧",
                  "arts": "◉", "trades": "◈", "other": "✧", "default": "✧"}}
```

All glyphs come from the Reference_Design.

### Stored branding values

`org_branding.values` and `user_branding_override.values` hold only set fields, keyed by field name, in the same JSON shapes as the Default_Branding file. Brand_Asset references are `{"asset_id": "<uuid>"}`. A missing key means unset; `""` and `[]` are set values (Req 21.11). Text is stored NFC-normalised and colours lower-case.

### Effective branding response (`GET /api/branding/effective`)

```json
{
  "fields": {
    "product_name": {"value": "Luim", "source": "default"},
    "accent": {"value": "#e0b84f", "source": "org"},
    "logo": {"value": {"kind": "default", "field": "logo", "rep_color": "#0b1224", "opaque": true}, "source": "default"},
    "logo_alt": {"value": "Luim, LEARN • EXPLORE • MASTER", "source": "default"},
    "brand_mark": {"value": {"kind": "asset", "asset_id": "…", "url": "/api/branding/assets/…"}, "source": "user"},
    "hero_art": {"value": {"kind": "default", "field": "hero_art"}, "source": "default"}
  },
  "override": {"accent": "#ffcc00"},
  "locked_fields": ["product_name"],
  "replaced_colour_fields": ["accent"],
  "version": 4,
  "default_version": "sha256:…"
}
```

`source` is `user`, `org` or `default`. `replaced_colour_fields` lists the override fields resolved from Org_Branding under Req 22.10. The public endpoint returns `{"fields": {…16 fields: value only…}}`. A Logo value always carries `rep_color` and `opaque`; the `rep_color` shown above is illustrative, the real one is sampled. A `kind: "default"` value is rendered from the image bundled with the frontend build, as for the other default images.

### Render_Branding_Snapshot (`GenerationRun.render_branding_snapshot`)

```json
{
  "schema": 1,
  "captured_at": "2027-01-20T10:00:00Z",
  "product_name": "Luim",
  "tagline": "Learn. Explore. Master.",
  "logo": {"source": "default", "storage_key": "runs/<run_id>/branding/logo.png", "sha256": "…", "opaque": true,
           "variants": {"full_color": {"key": "runs/<run_id>/branding/logo_full_color.png", "plated": false, "use_on": "light"},
                        "black": {"key": "runs/<run_id>/branding/logo_black.png", "plated": true, "use_on": "light"},
                        "white": {"key": "runs/<run_id>/branding/logo_white.png", "plated": true, "use_on": "light"}},
           "logo_colors": {"gold": "#……", "blue": "#……"}},
  "brand_mark": {"source": "default", "storage_key": "runs/<run_id>/branding/brand_mark.png", "sha256": "…",
                 "variants": {"full_color": "runs/<run_id>/branding/mark_full_color.png",
                              "black": "runs/<run_id>/branding/mark_black.png",
                              "white": "runs/<run_id>/branding/mark_white.png"}},
  "colors": {"accent": "#edcf8b", "accent_2": "#b88b44", "background": "#070a10", "text": "#f6f3ed"},
  "fonts": {"heading": "Manrope", "body": "DM Sans"},
  "use_subject_themes": true
}
```

`logo.source` and `brand_mark.source` are `default` or `org`. `logo_colors`, `opaque`, `plated` and `use_on` are computed at capture time by `derive_variants` and the sampler; the values above show an opaque dark Logo and are not fixed by the design.

### Tables (migration `0012`)

```text
org_branding           id SMALLINT PK CHECK (id = 1), values JSONB NOT NULL DEFAULT '{}',
                       locked_fields JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(locked_fields) = 'array'),
                       version INT NOT NULL DEFAULT 0 CHECK (version >= 0),
                       updated_by UUID NULL REFERENCES users(id) ON DELETE SET NULL, updated_at TIMESTAMPTZ
                       -- one row (id 1, empty values, version 0) seeded by the migration: no field is set
user_branding_override user_id UUID PK REFERENCES users(id) ON DELETE CASCADE,
                       values JSONB NOT NULL DEFAULT '{}'      info pii=branding_overrides,
                       version INT NOT NULL DEFAULT 0 CHECK (version >= 0), updated_at TIMESTAMPTZ
brand_assets           id UUID PK, owner_kind VARCHAR(8) CHECK IN ('org','user'),
                       owner_user_id UUID NULL REFERENCES users(id) ON DELETE CASCADE,
                       uploaded_by UUID NULL REFERENCES users(id) ON DELETE SET NULL,
                       role VARCHAR(16) CHECK IN ('logo','brand_mark','hero_art'),
                       format VARCHAR(8) CHECK IN ('png','jpeg','webp'),
                       rep_color CHAR(7) NULL CHECK (rep_color ~ '^#[0-9a-f]{6}$'),
                       opaque BOOLEAN NOT NULL DEFAULT false,
                       CHECK ((role = 'logo') = (rep_color IS NOT NULL)),
                       width INT CHECK (width BETWEEN 1 AND 4096), height INT CHECK (height BETWEEN 1 AND 4096),
                       byte_size INT CHECK (byte_size > 0), sha256 CHAR(64),
                       storage_key VARCHAR(255) UNIQUE   info pii=user_brand_assets (user rows),
                       created_at TIMESTAMPTZ DEFAULT now(),
                       CHECK ((owner_kind = 'user') = (owner_user_id IS NOT NULL))
                       INDEX (owner_user_id), INDEX (created_at)
lesson_completions     user_id UUID REFERENCES users(id) ON DELETE CASCADE, course_slug VARCHAR(255),
                       lesson_id VARCHAR(32), completed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                       PK (user_id, course_slug, lesson_id)
learning_events        id BIGINT GENERATED ALWAYS AS IDENTITY PK, user_id UUID REFERENCES users(id) ON DELETE CASCADE,
                       kind VARCHAR(16) CHECK IN ('lesson_completed','lab_passed','quiz_submitted'),
                       course_slug VARCHAR(255), lesson_id VARCHAR(32) NULL, season SMALLINT NULL,
                       occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
                       INDEX (user_id, occurred_at DESC), INDEX (user_id, course_slug, occurred_at DESC)
saved_courses          user_id UUID REFERENCES users(id) ON DELETE CASCADE, course_slug VARCHAR(255),
                       saved_at TIMESTAMPTZ NOT NULL DEFAULT now(), PK (user_id, course_slug)
learner_goals          user_id UUID PK REFERENCES users(id) ON DELETE CASCADE,
                       weekly_goal SMALLINT NULL CHECK (weekly_goal BETWEEN 1 AND 7),
                       milestone_text_ct BYTEA NULL      info pii=learning_records, updated_at TIMESTAMPTZ
course_completions     user_id UUID REFERENCES users(id) ON DELETE CASCADE, course_slug VARCHAR(255),
                       completed_on DATE NOT NULL, recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                       PK (user_id, course_slug)
generation_runs (+)    render_branding_snapshot JSONB NULL
```

- Every `course_slug` column carries `CHECK (course_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$')`, the slug rule of `courses.slug`. There is no foreign key to `courses`, because courses also live in file storage; progress is computed against the current lesson set (Req 15.7).
- `milestone_text_ct` is envelope-encrypted (AES-256-GCM) under the existing `profile` DEK with AAD `learner_goals.milestone_text_ct.<user_id>`, like `users.display_name_ct`. User override values are not field-encrypted: they are cosmetic settings read on every effective-branding request, stored on the LUKS2 volume, readable only by their owner, and listed in the PII_Inventory. User Brand_Asset files are stored the same way.
- New PII categories in `ddi_ai/security/egress.py` and `docs/privacy/pii_inventory.yaml`: `branding_overrides`, `user_brand_assets`, `learning_records` (completions, events, saved list, goals, milestone text, completion dates). The `names` category gains a note that `users.display_name_ct` is now shown in the greeting, avatar, Profile_Button and Certificates. Each entry gives purpose, legal basis, location, encryption, roles and retention (until account deletion) (Req 24.12).
- The Log_Redactor adds `displayname` and `milestonetext` to its sensitive key fragments, so values under keys such as `display_name` and `milestoneText` are masked in application, worker and Assistant logs (Req 24.9).

```mermaid
erDiagram
  users ||--o| user_branding_override : owns
  users ||--o{ brand_assets : "owns (user kind)"
  users ||--o{ lesson_completions : records
  users ||--o{ learning_events : records
  users ||--o{ saved_courses : saves
  users ||--o| learner_goals : sets
  users ||--o{ course_completions : earns
  org_branding ||--o{ brand_assets : "references (org kind)"
```

### Migration `migrations/versions/20270115_0012_branding_and_learning.py`

- `revision = '0012'`, `down_revision = '0011'`, following the naming, `op.f()` constraint names and helper style of `0009`.
- `upgrade()`: create the eight tables above with their constraints and indexes; seed `org_branding (id 1, '{}', '[]', 0)`; `op.add_column('generation_runs', sa.Column('render_branding_snapshot', postgresql.JSONB(), nullable=True))`. Nothing else is altered and no existing row is written (Req 32.1, 32.3, 32.6).
- `downgrade()`: drop the added column, then the tables in reverse dependency order. Pre-existing tables and rows are not touched.
- Alembic runs the revision in one transaction on Postgres, so a failure rolls back every step, and the command exits non-zero with the failing operation in the error (Req 32.7).
- Storage paths of existing media are not touched (Req 32.9).

### Configuration additions (`config/base.yaml`, `ddi_ai/config/schema.py`)

```yaml
app:
  name: LUIM                         # 1..40 code points, no control characters (Req 1.4, 4.9)
branding:
  default_file: config/branding/default.json
  asset_root: .                      # Default image paths resolve against this (repo root; /app in images)
  icon_set_file: config/branding/icon_set.json
  srgb_table_file: config/branding/srgb_linear.json
  font_manifest: assets/fonts/fonts.json
  allowed_fonts: [DM Sans, Manrope, Inter, Fraunces, Georgia, Arial]
  asset_max_bytes: 2097152           # 1..10485760
  asset_max_px: 4096                 # 1..8192
  asset_gc_min_age_minutes: 60       # 10..1440; GC runs hourly
learning:
  write_rate_limit_per_minute: 60    # 1..600 per user
  search_max_results: 50
  search_max_query_chars: 200
research:
  user_agent_contact: null           # optional OPERATOR (Open Question 12)
```

`config/profiles/dev.yaml` sets `email.from_address: no-reply@luim.localhost` and `assistant.support.email: support@luim.localhost`.

### Frontend storage keys

| Key | Area | Value |
|---|---|---|
| `luim.pref.<name>.<uid>` (or `.anon`) | local | as before (`display_name`, `default_voice`, `last_run`) |
| `luim.sidebar.collapsed` | local | `"1"` / `"0"` |
| `luim.voice.consent` | session | consent draft JSON |
| `luim.branding.owner` | local | user id of the cached Effective_Branding |
| `luim.branding.cache.<uid>` | local | `{v:1, user_id, saved_at, effective}` |

### Package rename artefacts

| File | Shape | Rules |
|---|---|---|
| `scripts/package_rename_allowlist.json` | `{version: 1, directories: [".kiro/"], entries: [{path, text, kind, reason}]}` | `path` in post-rename form, one file each; `text` non-empty and containing `ddi_ai` or `ddi-ai`; `kind` from the list in I.5; no duplicate (`path`, `text`); `directories` may only hold `.kiro/` |
| `tests/fixtures/legacy/manifest.json` | `{generator_version, commit, created_at, files: {name: sha256}}` | written only by `gen_legacy_fixtures.py`; the compatibility tests verify each listed hash before use |
| `tests/fixtures/legacy/keys.json` | test-only KEK, index key, JWT and CSRF keys (hex) | never accepted by the prod profile: `secrets_check` rejects these exact values |


## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Most properties target pure functions extracted for this purpose: `branding.resolve`, `branding.validate`, `branding.contrast`, `branding.derive`, `branding.assets` (decode and checks), `learning.progress`, `learning.search`, `learning.notifications`, the Storage_Key_Migrator, `navigation.ts` and the CI scripts. Stateful properties use Hypothesis `RuleBasedStateMachine` against the in-memory stores, each with a DB-backed integration counterpart. Property reflection merged overlapping criteria: completeness and contrast pass are one property, the three access-denial shapes are one property, and the separate migrator criteria form one model-based property plus idempotence and fault tolerance.

### Branding resolution and validation

### Property 1: Effective_Branding completeness

*For any* valid Default_Branding, any Org_Branding that passed validation against it, and any stored User_Branding_Override (including overrides saved before a later Org_Branding change), the resolved Effective_Branding has a value for every Branding_Field that meets the field's Req 21.1 constraint, every rendered Contrast_Pair meets its required ratio, every field in `replaced_colour_fields` is a colour field (Theme_Token or `inspiration_topics`) that the override sets, and the stored override is unchanged by resolution.

**Validates: Requirements 3.9, 21.7, 22.4, 22.5, 22.10**

### Property 2: Per-field resolution

*For any* Default_Branding, Org_Branding and User_Branding_Override, each field of the Effective_Branding equals the override value when the field is set in the override and not a Locked_Field (and not replaced under Property 1), else the Org_Branding value when set there, else the Default_Branding value; a field stored as `""` or `[]` resolves to that empty value; Org-only fields never take an override value; and the reported `source` names the level the value came from.

**Validates: Requirements 10.10, 21.2, 21.3, 21.4, 21.8, 21.11, 25.5**

### Property 3: Reset isolation

*For any* sequence of saves and resets across several users and the Org_Branding, resetting one user's override empties exactly that override (asset references included) and leaves the Org_Branding and every other override unchanged; resetting the Org_Branding empties its fields and `locked_fields` and leaves every override unchanged; and a value stored for a field that was locked resolves again from the override after the lock is removed.

**Validates: Requirements 21.3, 21.5, 21.6**

### Property 4: Settings round trip

*For any* valid Org_Branding or User_Branding_Override submission, saving it and reading it back yields the same set of stored fields, text equal after NFC normalisation, colours equal ignoring case, list items in the same order and the same Brand_Asset references.

**Validates: Requirements 21.9**

### Property 5: Invalid submissions are rejected atomically

*For any* valid stored state and any submission containing one or more invalid entries (text over its limit after NFC, control characters, malformed colours, fonts outside the Allowed_Font_List, glyphs outside the Allowed_Icon_Set, lists over their item limits, placeholders other than `{name}`, unknown fields, Org-only or Locked_Fields in a user submission with any value including `null`, references to missing or foreign Brand_Assets, or colours failing a Contrast_Pair), the response is 422, it names every failing field with its rule and every failing pair whose colours are well-formed with its foreground, background, ratio rounded down to 2 decimals and required ratio, and the stored settings, their version and the stored Brand_Assets are unchanged.

**Validates: Requirements 21.1, 21.12, 22.1, 22.2, 22.3, 22.7, 22.11, 33.3**

### Property 6: Org submissions ignore stored overrides

*For any* Org_Branding submission and any two sets of stored User_Branding_Overrides, the accept or reject outcome and the reported failures of the submission are the same under both sets.

**Validates: Requirements 22.6**

### Property 7: Version compare-and-set

*For any* interleaving of writes, resets and uploads against one Org_Branding or one override, each carrying some version, an operation is saved if and only if its version equals the current stored version; each saved operation increments the version by exactly 1; a rejected one returns 409 with the current version and changes nothing; and after any sequence an override references at most one Logo, one Brand_Mark and one Hero_Art asset.

**Validates: Requirements 22.12, 23.8, 24.7**

### Property 8: Audit entries for Org_Branding changes

*For any* Org_Branding change, reset, Org asset upload or lock change, the Audit_Log gains exactly one entry with the Admin id, action, every changed field and its previous and new values (assets by id, unset as unset) when the change is saved, no entry when it is rejected, and when the audit append fails the change is not saved and the stored settings and Brand_Assets are unchanged.

**Validates: Requirements 24.5, 24.11**

### Property 9: Access denials do not depend on the target

*For any* Learner or Author, any Admin-only branding operation and any target user with or without an override, the response is the Access_Gate 403 with an identical body and nothing changes; and *for any* requester and any Brand_Asset id, image bytes are returned if and only if the asset is an Org asset or the requester owns it, with every other case (including ids that do not exist) returning an identical 404.

**Validates: Requirements 23.5, 23.11, 24.3, 24.4, 24.10, 33.5**

### Property 10: Public and certificate views exclude overrides

*For any* Default_Branding, Org_Branding and stored overrides, the public branding response contains exactly the 16 fields of Req 24.1 (including `logo` and `logo_alt`) with Org-resolved values, and the certificate branding (`product_name`, `wordmark_dot`, `tagline`) equals the Org-resolved values, so changing any override changes neither.

**Validates: Requirements 17.2, 24.1, 26.1**

### Contrast and derived colours

### Property 11: Contrast computation model

*For any* pair of `#rrggbb` colours, the ratio rounded down to 2 decimals is symmetric, lies in [1, 21], equals 1 for identical colours and 21 for `#000000`/`#ffffff`, equals `ddi_ai.brand.kit.contrast_ratio`; and *for any* token set, the Python and TypeScript implementations return identical unrounded ratios, identical `adjust_to_pass` results and identical derived palettes (checked through the shared vector file and generated inputs).

**Validates: Requirements 22.8, 22.9**

### Property 12: Lightness adjustment

*For any* foreground, background and required ratio, `adjust_to_pass` returns the foreground unchanged when it already passes; otherwise it returns a colour whose hue and saturation equal the input's within 8-bit rounding, that passes, and whose lightness differs from the input by the smallest whole number of percentage points that passes in the contrast-raising direction, or `None` when no lightness in that direction passes.

**Validates: Requirements 29.2**

### Brand_Assets

### Property 13: Upload acceptance and sanitising

*For any* byte string submitted as a Brand_Asset, the upload is accepted if and only if its content decodes as a single-frame PNG, JPEG or WebP image no larger than the byte and pixel limits with no bytes after the image data, regardless of file name or declared type; an accepted file is stored re-encoded in the same format with the same width and height, without EXIF, XMP, IPTC or text metadata, without any planted payload bytes, under an id unrelated to the name, uploader or time, and is served with the matching content type; and a rejected upload leaves no stored file and no change.

**Validates: Requirements 23.1, 23.2, 23.3, 23.4, 23.10, 33.9**

### Property 14: Asset garbage collection selection

*For any* set of Brand_Asset rows and stored Org and override values, the GC job deletes exactly the assets that no stored value references and that are older than the minimum age, and never deletes a referenced asset.

**Validates: Requirements 23.7**

### Browser storage

### Property 15: Storage_Key_Migrator postcondition

*For any* initial localStorage and sessionStorage contents, after migration every legacy key whose LUIM key had no entry has its value at the LUIM key (prefix replaced, rest unchanged, character for character) and is removed; every legacy key whose LUIM key already had a value is removed and that LUIM value is unchanged; every other key is unchanged; and no other key exists.

**Validates: Requirements 6.1, 6.2, 6.3, 6.5, 6.8**

### Property 16: Storage_Key_Migrator idempotence

*For any* initial localStorage and sessionStorage contents, running the migrator twice produces the same contents as running it once.

**Validates: Requirements 6.4**

### Property 17: Storage failures are tolerated

*For any* contents and any pattern of failing storage areas or failing writes, the migrator completes without throwing, every legacy key whose value was not copied keeps its value, and the remaining keys are processed.

**Validates: Requirements 6.6**

### Property 18: Display name upload decision

*For any* signed-in user id, server Display_Name state and set of local preference keys, the dashboard sends a Display_Name save only when the server holds none, sends at most one per start, and sends exactly the trimmed value of `luim.pref.display_name.<that user id>` when it is 1 to 80 code points, never a value stored under another user id or `anon`.

**Validates: Requirements 6.7**

### Learning records

### Property 19: Saved_List set semantics

*For any* Saved_List and course, adding twice equals adding once, removing an unsaved course changes nothing, and adding then removing a course that was not saved restores the original list.

**Validates: Requirements 12.8**

### Property 20: Lesson completion and Course_Progress

*For any* course lesson set and sequence of completion requests by one user (including repeats, lessons of other courses and missing lessons), only requests naming an existing lesson of the named, viewable course create a Lesson_Completion, each first completion creates exactly one Learning_Event and repeats create none and keep the original time, Course_Progress is non-decreasing while the lesson set is fixed, equals floor(100 × completed current lessons / current lessons) (0 for no lessons) after any change of the lesson set, and is 100 only when every current lesson is completed.

**Validates: Requirements 15.4, 15.5, 15.6, 15.7, 15.8**

### Property 21: Learning_Streak and weekly count

*For any* set of Learning_Event times, IANA time zone (or an invalid one, treated as UTC) and current time, the streak is between 0 and the number of distinct Learning_Days, the weekly count n is between 0 and 7 and counts distinct days from Monday to today in that zone, the bar fill is min(100, floor(100 n / goal)), and adding an event dated today never decreases the streak or n.

**Validates: Requirements 10.2, 10.4, 10.9**

### Property 22: Completion dates and Certificates

*For any* sequence of completions and lesson-set changes for one user, a course's completion date is set once, by the completion that first brings progress to 100, as that completion's date in the user's zone, and never changes afterwards; and the Certificates list contains exactly the user's courses at 100 %, ordered by completion date descending then title ignoring case, with no other user's courses.

**Validates: Requirements 17.1, 17.3, 17.6**

### Property 23: My learning partition and order

*For any* set of accessible courses with progress, Saved_List and Learning_Events, the In progress tab holds exactly the courses at 0–99 %, Completed exactly those at 100 %, Saved exactly the saved courses that are accessible; every list is ordered by latest Learning_Event descending followed by courses without events by title ignoring case; and the Home "pick up" list is the first two In progress courses and the learning path the first three of all courses in that order.

**Validates: Requirements 9.5, 9.7, 12.2, 12.3, 12.4, 12.11**

### Property 24: Search

*For any* query and set of My learning and Catalogue courses (published or not, owned by the caller or others), the results are the courses whose title or subject contains the query trimmed, cut to 200 code points, NFC-normalised and compared case-insensitively, drawn only from the caller's My learning list and published Catalogue courses, each listed once, My learning first then Catalogue, each group by title, at most 50 in total.

**Validates: Requirements 19.1, 19.2, 19.3, 19.6**

### Property 25: Notifications selection

*For any* set of runs with owners, statuses and status-change times, the panel lists exactly the caller's runs that are awaiting approval, completed or failed with a status change in the 168 hours before opening, newest first, at most 20.

**Validates: Requirements 20.5**

### Property 26: Text input validation for goals and names

*For any* submitted Weekly_Goal, Milestone_Text or Display_Name, the value is stored if and only if it meets its rule (whole number 1–7; 1–120 or 1–80 code points after trim and NFC with no control characters), the stored text is the trimmed normalised value, and a rejected value leaves the stored value unchanged and returns an error naming the rule.

**Validates: Requirements 10.5, 10.6, 10.7, 10.11, 20.2, 20.8**

### Property 27: Display name derivation, initials and greeting

*For any* email and stored Display_Name (or none), the displayed name is the stored value or else the email local part truncated to 80 code points; the initials are the upper-cased first characters of the first two whitespace-separated words (one when there is one word) and are the same in Header and Profile_Button; and the rendered greeting equals the greeting text with every `{name}` replaced by the first word of the displayed name.

**Validates: Requirements 9.1, 18.9, 20.3, 20.4**

### Dashboard_Shell

### Property 28: Active navigation item

*For any* path, at most one Sidebar item is active and carries `aria-current="page"`, and the active item (or none) is the one given by the rules of Req 8.9.

**Validates: Requirements 7.4, 8.9, 29.8**

### Property 29: Sidebar sections by role

*For any* role and any set of Studio and Admin items the server reports as allowed, the Sidebar shows the seven main items in order for every role, and shows a Studio or Admin item if and only if it is allowed, in the order of Req 8.3 and 8.4.

**Validates: Requirements 8.1, 8.3, 8.4, 8.5**

### Property 30: Plain-text rendering

*For any* string containing HTML tags, entities or Markdown used as a course title, level, season or lesson title, query, Display_Name, document title or Branding_Field text, the rendered text content equals the string and no element, link or formatting is created from it.

**Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5**

### Property 31: Optional content hiding

*For any* Effective_Branding, the Footer shows Tagline and Footer_Text only when non-empty, the Home view shows one chip per `hero_features` item in order and hides each empty hero text, greeting and Quote element (attribution alone when only it is empty), Home and Create show the first min(4, n) Inspiration_Topics in order, and Explore shows all n in order.

**Validates: Requirements 7.3, 9.2, 9.4, 9.8, 11.1, 16.1**

### Property 32: First-paint branding choice

*For any* signed-in user id and any stored cache content (missing, unparsable, invalid under Req 21.1, owned by another user, or valid), the first frame uses the cache only when it is valid and owned by that user, otherwise Default_Branding; and an endpoint error, invalid response or timeout leaves both the rendered branding and the cache unchanged.

**Validates: Requirements 26.2, 26.3, 26.6**

### Property 33: Lesson tabs and order helpers

*For any* lesson (with or without demo, lab and season quiz) and key sequence in the tab list, the visible tabs are Lesson plus exactly the available ones, only the selected tab is in the Tab order, arrows wrap over visible tabs and Home/End go to the ends; and *for any* course, "Start learning" targets the first uncompleted lesson in season then lesson order (the first lesson when all are complete), the next-lesson link targets the following lesson in course order, and the eyebrow is "Season n of N" for the lesson's season.

**Validates: Requirements 13.3, 14.1, 14.6, 14.9, 14.10**

### Property 34: Create view prefill and validation

*For any* learning goal and select values, a goal that is 1–200 characters after trimming opens the Program_Builder with the trimmed goal and the selected level, hours and demo emphasis and every other field at its default; any other goal shows the validation message and keeps the entered values; and selecting a topic replaces only the goal text.

**Validates: Requirements 9.11, 11.5, 11.7, 11.8, 11.11**

### Property 35: Document title

*For any* Product_Name and view name (or none), the document title is "<Product_Name> · <view name>", or the Product_Name alone.

**Validates: Requirements 1.2**

### Rebrand mechanics

### Property 36: Brand_Literal_Check detection

*For any* file content or path containing generated variants of the legacy literals (any letter case and any of space, hyphen, underscore or nothing between words for the three phrases; exact case for `Luim` and `DDI-AI`), the check reports each occurrence with the path and the line, byte offset or "file name"; it reports nothing for lower-case `ddi-ai` or `ddi_ai`; and an allowlist entry suppresses only matches inside occurrences of its exact string in its own file.

**Validates: Requirements 2.6, 2.7, 2.8**

### Property 37: Menu icon credits rules

*For any* `CREDITS.json` entry and Default_Branding `icon_owner`, the Menu_Icon_Checker passes the entry if and only if `icon`, `source` and `licence` are non-empty strings, `licence_url` is absent, empty, whitespace-only or an http(s) URL string, and, for a `Project-authored` entry, the licence names exactly the trimmed `icon_owner`; and it fails, naming the file and reason, for an `icon_owner` that is missing, blank, over 80 code points or contains control characters.

**Validates: Requirements 28.3, 28.4, 28.7**

### Property 38: Built-file origin scan

*For any* HTML or CSS file with resource references (`src`, stylesheet, preload, font or icon `href`, `@import`, `url()`) and hyperlinks or XML namespace identifiers, the scan reports exactly the resource references whose URL is absolute `http:`, `https:` or protocol-relative, with the file path and URL.

**Validates: Requirements 31.6**

### Property 39: Voice clone descriptions

*For any* profile id and description string, new clones get exactly `"LUIM voice profile " + canonical id`; a description starting with either prefix (case-sensitive, trailing space included) is a Platform clone naming the text after the prefix; a clone naming another id is rejected with 409 and a message containing the Org Product_Name and no legacy literal; a clone naming the same id passes; and any other description is not rejected for its description.

**Validates: Requirements 5.1, 5.2, 5.3, 5.5, 5.6**

### Property 40: MFA issuer and legacy verification

*For any* Org Product_Name, an enrolment URI has that issuer and label prefix; and *for any* secret enrolled under any earlier issuer, the TOTP codes and unused recovery codes that were valid before an issuer change are accepted after it.

**Validates: Requirements 4.1, 4.2**

### Property 41: app.name validation and derived User-Agents

*For any* candidate `app.name`, configuration loads if and only if the NFC value has 1–40 code points and no control characters, the error names `app.name` otherwise, and the breach and research User-Agents begin with the name with spaces replaced by hyphens.

**Validates: Requirements 1.4, 4.4, 4.8, 4.9**

### Property 42: Org names in Assistant, emails and consent

*For any* Org Product_Name and Assistant_Name (or unset) and any User_Branding_Override values, including instruction-like text, the Assistant prompt, the decline and other fixed replies, the account and privacy emails and the consent text use the Org-resolved names, are identical whatever the override holds, and contain no legacy literal.

**Validates: Requirements 1.7, 4.6, 4.7, 18.3, 18.4**

### Property 43: Default_Branding loader rejects invalid files

*For any* single mutation of a valid Default_Branding file or of one of its referenced images, including the Logo (missing file or image, unsupported schema version, a value violating its constraint or the Contrast_Check, an image path outside `asset_root`, an image that is SVG, animated, over 2,097,152 bytes, over 4096 px, truncated or followed by trailing bytes), loading raises an error naming the file, the first failing field and the reason, and `check_images` exits 1 and reports the same image path and failed check.

**Validates: Requirements 3.5, 3.10**

### Property 44: Display_Name redaction

*For any* log record carrying a Display_Name or Milestone_Text under a key such as `display_name`, `displayName` or `milestone_text`, the emitted record contains the redaction marker instead of the value.

**Validates: Requirements 24.9**

### Video pipeline and migration

### Property 45: Render snapshot capture

*For any* Default_Branding, Org_Branding and override of the starting user, the captured snapshot equals the Org-resolved values of the Req 27.1 fields (Product_Name, Tagline, Logo, Brand_Mark, four Theme_Tokens, two fonts, `use_subject_themes`), its Logo and Brand_Mark copies have the same bytes as the resolved images, and it is the same whatever the override holds.

**Validates: Requirements 27.1, 27.3**

### Property 46: Run Brand_Kit from snapshot

*For any* snapshot (or none, for runs created before migration 0012) and base Brand_Kit, the run kit has the snapshot (else Default_Branding) name, tagline, colours and fonts, its logo variants come from the snapshot Logo and its marks from the snapshot Brand_Mark, it keeps non-default subject palettes exactly when `use_subject_themes` is on, maps every theme to the snapshot palette when it is off, and `text_color_for` on a snapshot background picks the higher-contrast of the snapshot `text` and `background`; the logo chosen for a title card, outro or thumbnail is always the `full_color` variant (the Brand_Kit file when the Logo is the Default Logo) with a plate exactly when its contrast is below 3:1; and a resumed run uses the same kit whatever the current Org_Branding.

**Validates: Requirements 1.9, 27.2, 27.4, 27.5, 27.7, 27.8, 27.13, 32.4**

### Property 47: Migration round trip

*For any* generated set of rows in the pre-existing tables, upgrading to 0012, downgrading, and upgrading again completes without error and leaves every pre-existing table and row identical to its state before the first upgrade.

**Validates: Requirements 32.8**

### Package rename

Property reflection for Requirement 34 merged the four env criteria (34.5 to 34.8) into one property over `canonicalise` plus the loader, kept the Package_Rename_Check fixture criteria (34.20) as examples under the detection property, and folded the completeness of 34.1 into the rename-script property. Constants (34.18), compose files (34.9, 34.10), Alembic history (34.17) and the legacy fixtures (34.19) are example or integration tests.

### Property 48: Env name canonicalisation

*For any* environment over the known nested and flat setting names with arbitrary values: renaming every `DDI_` variable to its LUIM_Env_Name, when no setting is given under both names, yields the same resolved configuration, profile and config directory as the original; adding a `DDI_` variable whose LUIM_Env_Name is already set leaves the resolved configuration unchanged; a `DDI_` value is used exactly when its LUIM_Env_Name is absent or blank; and the notices contain one `deprecated` or `ignored` entry per affected `DDI_` variable, are logged at most once per process, and contain no substring of length 4 or more of any variable's value.

**Validates: Requirements 32.10, 34.5, 34.6, 34.7, 34.8**

### Property 49: Deprecated CLI alias

*For any* argument list (generated from the command tree's commands, options and values plus arbitrary tokens), running the `ddi` alias produces the same standard output and exit status as `luim`, and its standard error equals the deprecation line followed by exactly the standard error of `luim`.

**Validates: Requirements 34.2, 34.3**

### Property 50: Celery task names are pinned

*For any* JSON payload and any task name in the pre-rename list, a message carrying that name is routed by the renamed worker to the task registered under it with the payload unchanged; and the set of registered task names, excluding Celery built-ins, equals `CELERY_TASK_NAMES` and every task declares its name explicitly.

**Validates: Requirements 34.12**

### Property 51: Run checkpoint round trip

*For any* `GenerationRun` (with or without a Render_Branding_Snapshot), saving it under the `ddi:run:` prefix, listing, loading and saving it again yields an equal run and an identical stored value, and the listing contains its id.

**Validates: Requirements 34.13**

### Property 52: LLM cache key stability

*For any* request (model, role, messages, params) and any module path under the current package with a qualified name, the cache key computed by the renamed code equals the key from the reference pre-rename formula with the `ddi_ai.` module path; and `from_legacy_path(to_legacy_path(p)) == p` for every path `p` under the current package, while paths outside it are unchanged by both functions.

**Validates: Requirements 34.14**

### Property 53: Package_Rename_Check detection

*For any* set of tracked files with generated content and paths containing `import ddi_ai`, `from ddi_ai`, `ddi_ai.` module paths in strings or commands, other `ddi_ai` or `ddi-ai` occurrences, and lookalikes (`LUIM_AI`, `ddi.ai`, `ddi_api`), the check reports exactly the lowercase occurrences outside the allowlist, each with path, line (or "file name") and matched text, and exits 1 when it reports any; an allowlist entry suppresses only matches inside occurrences of its exact text in its own file, a file under `ddi_ai/` matches entries written for `luim/`, and `.kiro/` is exempt.

**Validates: Requirements 34.15, 34.20**

### Property 54: Rename script is safe and idempotent

*For any* generated repository tree (git or plain directory) in `pre` or `moved` state with tracked text and binary files, allowlist entries and the guarded CI step: `--dry-run` leaves every byte unchanged and exits 0; `--check` exits 1 exactly when applying would change something; applying moves `ddi_ai/` to `luim/` with every module at the same relative path, leaves allowlisted occurrences, binary files, `.kiro/` and line endings byte-identical, removes the CI guard, and leaves no occurrence that the Package_Rename_Check reports; applying a second time changes nothing and `--check` then exits 0; a `conflict` tree or a path resolving outside the root makes it exit 2 before any change; and no file outside the root is created or modified.

**Validates: Requirements 34.1, 34.15**

### Logo

### Property 55: Logo variant derivation

*For any* image (RGB or RGBA, any size from 1×1, with no transparency, binary alpha or partial alpha), `derive_variants` returns `full_color` with the same pixels, and `black` and `white` with the same size and the same alpha channel as the source; when the source has real alpha they have uniform RGB `#000000` and `#ffffff` and `plated` false, otherwise they equal the source pixels with `plated` true; and each variant's `use_on` names the side (`light` for `#ffffff`, `dark` for `#000000`) on which its representative colour reaches at least 3:1.

**Validates: Requirements 2.2, 3.6**

### Property 56: Logo plate decision

*For any* representative colour, surface colour and branding Theme_Tokens, `logo_plate` returns no plate if and only if the ratio of the representative colour to the surface is at least 3:1, and otherwise returns the first candidate colour that reaches at least 3:1 against the representative colour (`#ffffff` or `#000000` when no token does); the TypeScript port returns the same result for the shared vectors; and the renderer's `pick_full_logo` sets `needs_plate` by the same comparison.

**Validates: Requirements 26.8, 27.6**

### Property 57: Compatibility_Shim identity (only when the shim is kept)

*For any* module under `luim`, importing the same path under `ddi_ai` returns the identical module object, leaves `luim.<module>.__spec__.name` unchanged, and the first `ddi_ai` import issues one `DeprecationWarning` naming `luim`.

**Validates: Requirements 34.16**

## Error Handling

The API keeps the paid-access envelope `{"error", "message", "fields"?, …}` from one exception handler, passed through the redactor.

| Condition | Status / code | Notes |
|---|---|---|
| Not signed in on a signed-in route | 401 `authentication_required` | SPA redirects to sign-in |
| Non-Admin on an Admin branding route | 403 `forbidden` | Access_Gate refusal entry; identical body for every target |
| Foreign or missing user Brand_Asset | 404 `not_found` | identical body |
| Course not viewable for learning routes | 402 `payment_required` / 404 `not_found` | from the Gate |
| Lesson not in course | 404 `lesson_unavailable` | no records written |
| Field validation or contrast failure | 422 `invalid_input` + `fields` + `pairs` | nothing saved |
| Asset rejected | 422 `asset_too_large`, `asset_format`, `asset_dimensions`, `asset_animated`, `asset_trailing_data`, `asset_corrupt` | no file kept |
| Version mismatch | 409 `version_conflict` + `current_version` | nothing saved |
| CSRF failure | 403 `csrf_failed` | existing middleware |
| Body over the route limit | 413 | existing middleware |
| Rate limit | 429 `too_many_requests` + `Retry-After` | existing limiter |
| Audit append fails on an Org change | 503 `not_recorded` | transaction rolled back (Req 24.11) |
| Storage or database unavailable | 503 `branding_unavailable` / `learning_unavailable` | no partial writes |
| Envelope key unavailable for milestone text | 503 `profile_data_unavailable` | stats still return without the text; the panel shows the Org-resolved default text and an error on save |

**Startup.** An invalid Default_Branding file, a missing or invalid referenced image (including the Logo), a non-system Allowed_Font_List family without a font file, or an invalid `app.name` stops the API and workers with a non-zero exit and a log line naming the file or setting, the first failing field and the reason (Req 3.5, 4.9, 31.9). If the stored Org_Branding combined with a newly replaced Default_Branding fails the Contrast_Check, startup continues, Org colour fields resolve from Default_Branding, an error is logged and an `admin_alerts` row is raised, and the Org Branding_Editor shows the affected fields.

**Frontend.** Branding endpoints that fail, time out (5 s) or return invalid values never block rendering: the current branding and cache stay (Req 26.3). View loads use 5 s (Home, stats, search, notifications) or 10 s (course outline, Explore, saves) timeouts and show an error with a retry control and no placeholder numbers. Failed progress and save-toggle writes revert the optimistic state and show a Toast. A Brand_Asset image error swaps to the Default image. A font load failure falls back to the stack's generic family. Storage access errors in the migrator, cache and preferences are caught per key.

**Video pipeline.** Snapshot capture failures (an Org Logo or Brand_Mark unreadable at run start) fall back to the Default_Branding image of the same field and record a run log warning; they never block the run start. During rendering, an unreadable snapshot Logo, Brand_Mark or font file falls back to the Default_Branding file of the same role and adds a QA note (Req 27.11, 27.12).

**Migration.** Postgres transactional DDL rolls the whole revision back on failure. The deployment guide's backup and restore steps cover data recovery after a downgrade.

**Logo.** A missing or invalid Default Logo stops the API and workers at startup and fails `check_images` and `build_kit` in CI, each naming `design/luim/assets/logo.png` and the failed check (Req 3.5, 3.10). An uploaded Logo whose colours cannot be sampled gets the mean border colour as `rep_color`, so the plate rule always has an input. In the browser, a Logo that fails to load is replaced once by the bundled Default Logo with the Default `logo_alt`; a Logo plate is computed from the colour data only, so it never waits for the image.

**Env names.** A `DDI_` variable used as a fallback or ignored because its LUIM_Env_Name is set logs one warning per process with names only. Malformed nested names (`LUIM__` or `LUIM__` with an empty part) keep the existing `ConfigError`, which now names the LUIM form. A test-only key from `tests/fixtures/legacy/keys.json` in a prod configuration fails the existing strict secrets check.

**CLI alias.** `ddi` prints the deprecation line to standard error before anything else, so a failure inside `luim` still follows the line; the exit status is the one `luim` produces.

**Rename tooling.**

| Condition | Tool | Exit | Message |
|---|---|---|---|
| Not run from inside the repository, or no `pyproject.toml` at the root | rename script, check | 2 | names the directory tried |
| Both `ddi_ai/` (not a shim) and `luim/` exist | rename script | 2 | names both paths, changes nothing |
| `tests/fixtures/legacy/manifest.json` missing in `pre` state | rename script (apply) | 2 | "run scripts/gen_legacy_fixtures.py on the pre-rename tree first"; `--dry-run` only warns |
| A target path resolves outside the root (symlink or `..`) | rename script | 2 | names the path, changes nothing |
| `git` missing or not a work tree | rename script, check | continues with the directory walk | warning that untracked files may be included |
| `git mv` fails | rename script | 2 | git's message; no rewrite is attempted, so a re-run starts from the same state |
| A file cannot be decoded as UTF-8 | rename script, check | continues | the file is treated as binary and not rewritten |
| A write fails part-way | rename script | 2 | names the file; files already written are complete (atomic replace), and a re-run finishes the rest |
| Allowlist unreadable or invalid | rename script, check | 2 | names the file and the rule broken |
| Findings remain | check, `--check` | 1 | one line per finding or pending change |
| Run on a tree where `luim/` exists | fixture generator | 2 | "legacy fixtures must be generated before the rename" |
| Fixture file hash differs from the manifest | compatibility tests | fail | names the fixture |

## Testing Strategy

**Dual approach.** Unit and example tests pin concrete flows (each view's states, Toast timing, Modal and drawer focus, endpoint shapes, emails, the seeded Default_Branding values). Property-based tests cover the universal properties above. Both are required.

**Libraries.**
- Backend: `pytest` + `hypothesis` (already used). Stateful properties (3, 7, 8, 20, 22) use `hypothesis.stateful.RuleBasedStateMachine` with an injectable clock.
- Frontend: `vitest` + `fast-check` (pinned `3.23.2`, already in `package.json`) + `@testing-library/react`.
- End to end: `@playwright/test` + `@axe-core/playwright` (both already pinned).
- No property-testing framework is written from scratch.

**Property test configuration.**
- Every property is implemented by exactly one property-based test with at least 100 examples (`@settings(max_examples=100)` or `fc.assert(…, { numRuns: 100 })`; the CI Hypothesis profile keeps 100 as the minimum).
- Each test carries a tag comment: `# Feature: luim-rebrand-and-custom-branding, Property 2: Per-field resolution` (TypeScript uses `//`).
- Placement: `tests/branding/`, `tests/learning/`, `tests/rebrand/`, `tests/rename/` (env names, CLI alias, Celery, checkpoints, cache keys, compatibility fixtures), `tests/video/test_render_snapshot_property.py`, `tests/migrations/` (integration marker), `frontend/src/**/*.property.test.ts`, `scripts/tests/` (Brand_Literal_Check, Package_Rename_Check, rename script).
- Language split: Properties 11, 15–18 and 27–35 run in vitest (11 also in pytest against the same vectors). Properties 37 and 38 run in vitest with fast-check against the Node scripts (`check-menu-icons.mjs` through a temporary `--root`, `check-built-origins.mjs` on generated files). Property 56 runs in pytest, and the TypeScript `plate.ts` is asserted against the same shared vectors in vitest. Every other property, including 36 and 48–55, runs in pytest. Property 57 exists only if the shim is kept.
- Generators: branding generators build valid values from the `fields.py` registry and invalid ones by mutating exactly one aspect, so shrinking points at the failing rule. Image generators build small PNG, JPEG, WebP, APNG and animated WebP files with Pillow, add EXIF/XMP/text chunks, append payloads and truncate bytes. Time zones are drawn from `zoneinfo.available_timezones()` plus invalid strings.
- Rename generators: env maps are drawn over the setting names known to the loader (`FLAT_ENV_MAP`, the flat names of Table I-1 and nested paths from the schema) with printable values that include sentinel substrings, so value leaks in notices are detectable. Repository trees for Property 54 are built in `tmp_path` (some initialised with `git init` when git is on PATH, some plain) with a small `ddi_ai/` package, files containing imports, module paths, allowlisted strings, CRLF and LF line endings, a BOM, a binary file and the guarded CI step; every write is checked against a snapshot of all files outside the tree root.
- Synthetic Logos: `tests/fixtures/branding/logos.py` builds images in memory with Pillow: an opaque "starfield" (dark background with random light dots and a gold shape), a transparent version of the same shape, a binary-alpha image and a 1×1 image. Tests never need the real `design/luim/assets/logo.png`; only the repository-level checks (`check_images`, `build_kit --check`, the README test) read it, and they fail with the path until the owner adds the file.

**Shared vectors.** `tests/fixtures/branding/contrast_vectors.json` holds colour pairs with unrounded and rounded ratios, `adjust_to_pass` inputs and outputs, and the derived palettes of the Default_Branding and the test Org_Branding. `scripts/gen_contrast_vectors.py` writes it, a pytest checks the committed file equals the generator output, and both suites assert every vector. Tables A and B of Part B are asserted from the same file.

**Unit and example tests (selected).**
- Default_Branding: every value of Req 3.2 and 3.3, including `logo` = `design/luim/assets/logo.png` and `logo_alt`; `brand_mark` and `hero_art` reference `design/luim/assets/brand.png`; `build_kit --check` passes; `assets/brand/` holds exactly the seven generated files; `.dockerignore` excludes `design/**` and re-includes only `design/luim/assets/**`.
- Logo: README header test (Req 1.10); `PublicHeader` on every Public_Page above the `h1`, alt from Org-else-Default `logo_alt`, plate shown for a low-contrast fixture Logo (Req 26.7, 26.8); page hero and Sidebar placements; no frontend import from `assets/brand/` (Req 2.11); `onError` fallback to the Default Logo (Req 23.9); upload of a `logo` stores `rep_color` and `opaque`.
- Rename (examples): constants of Table I-2 equal their pinned values (Req 1.5, 34.18); `pyproject.toml` declares the `luim` and `ddi` scripts and `luim` help text (Req 34.2); compose files parsed with PyYAML: image, container and network names, nested interpolation strings, monitoring network, and volume keys and bind sources equal to the pre-rename list (Req 34.9, 34.10); deployment guide upgrade section contains every item of Req 34.11, including each renamed variable with its previous name; the Package_Rename_Check fixture cases of Req 34.20; `resolve_profile` order with `LUIM_DEFAULT_PROFILE` (decision w).
- Compatibility (Req 34.19), from `tests/fixtures/legacy/` after verifying the manifest hashes: the session cookie refreshes, the CSRF token validates, the JWT verifies with issuer `ddi-ai`, the encrypted record decrypts to its plaintext, the Celery message runs on an in-memory worker with a stubbed job runner and its original payload, the checkpoint lists, loads and resumes from its last completed phase, the LLM cache entry is a hit, and `env.ddi` resolves to `env_resolved.json`. A missing fixture fails the test with the generator command in the message.
- API: endpoint shapes, `ETag`, CSRF refusal, rate limiting, the 413/422 split for uploads, the Admin reset audit entry with no values (Req 24.6), and each Req 33.4 file (SVG, SVG or HTML named `.png`, oversize, 4097 px, APNG, animated WebP, truncated).
- Shell and views: Sidebar order and glyph uniqueness, Promo and Profile navigation, Toast 3.2 s and replacement with fake timers, Modal and drawer focus and Escape, Environment_Badge rules, Notifications panel close and focus return, Home and Explore error states, Create options, outline denial with previews, lesson tabs hiding, Assistant live region announcing once, Branding_Editor sections, locks, source labels, Save disabled with failures, conflict message and reset confirmation.
- Rebrand: alert subject, CLI help, API title, dev profile addresses, consent version `voice-consent-v2` with stored `product_name`, discovery scripts exit 2 without a URL and import no browser, voice provider client receives no description edit, the existing e2e headings updated per Req 33.7.
- Existing tests that encode replaced behaviour (`Sidebar.test.tsx`, `navigation.test.ts`, `MfaEnrolPage.test.tsx` URI fixture, e2e heading names) are updated, not deleted.

**Render tests (Req 33.8).** With the fake TTS, a fixture course and synthetic Logos, four runs: started after an Admin changes Product_Name and Logo (title card shows the new name and Logo, neither old value); started before the change and resumed after (original snapshot values); started by a user whose override sets a different Product_Name and Logo (Org values); and a run under Default_Branding whose title card, outro and thumbnail show the Brand_Kit `full_color` Logo variant, with the plate when the fixture Logo is below 3:1 on the slide background. Assertions use OCR-free checks: the rendered text list recorded by `SlideRender.visible_text` and a perceptual hash of the logo region against each candidate Logo.

**Integration tests (Postgres + Redis, `integration` marker).** Migration 0012 upgrade, downgrade and re-upgrade with Property 47; seeded row counts unchanged and no branding or learning rows for existing users (Req 32.2, 32.3, 32.6); concurrent same-version writes save exactly one; audit rollback on a forced append failure; export and deletion include and remove the new data (Req 15.9, 17.8). For the rename: a database at revision 0011 reports the same current revision through the renamed `migrations/env.py`, `alembic upgrade head` applies only 0012, and the revision ids and `down_revision`s equal `alembic_revisions.json` (Req 34.17); a Redis instance seeded with the legacy checkpoint and lockout keys is read by the renamed code (Req 34.13).

**End-to-end accessibility suite** (`frontend/e2e/luim.a11y.spec.ts`, API mocked with `page.route`):
- Pages: sign-in, sign-up, email verification, password reset request and completion, pricing, legal (terms, privacy, cookies), and the Home, Create, My learning, course outline, lesson, Explore, Certificates, Saved, Settings, Assistant, search and Branding_Editor (user and Org) views.
- Widths 1600, 1200, 950, 650 and 320 CSS px; drawer closed and open at 650 and 320.
- Two brandings: Default_Branding, and a test Org_Branding in which all seven Theme_Tokens, the three fonts and the Product_Name differ from Default_Branding and which passes the Contrast_Check (stored in `frontend/e2e/fixtures/org-branding.json` and verified by a pytest against the server validator).
- Each case runs axe with `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa` and fails on any violation; checks no page-level horizontal scroll; collects `securitypolicyviolation` events and fails on any (Req 31.7); and fails on any request to a non-Platform origin (Req 31.2). Document responses are re-served with the nginx CSP with `'unsafe-inline'` removed from `style-src`, which proves the CSSOM approach does not depend on it.
- A 200 % text-size run (root font size doubled) at 1200 and 320 px checks for clipped or overlapping text with `elementFromPoint` sampling on headings, nav labels and buttons.

**CI wiring (`.github/workflows/ci.yml`).**
- `backend` job: unchanged command; the new tests are collected automatically.
- `frontend` job: after `vite build`, run `node scripts/check-built-origins.mjs frontend/dist` (Req 31.6) and `grep -R "cdn-cgi/challenge-platform" frontend/dist` must find nothing (Req 3.7).
- `a11y` job: unchanged; the new spec runs with the existing `npx playwright test e2e`.
- `checks` job: add `python scripts/check_brand_literals.py` (Req 2.6, 33.1), `node scripts/check-tailwind-legacy.mjs`, `python -m ddi_ai.branding.check_images` (Req 3.10), `python -m ddi_ai.branding.build_kit --check` and `python scripts/gen_contrast_vectors.py --check`; `node scripts/check-menu-icons.mjs` stays and now reads the Default_Branding file. The module paths become `luim.` when the rename script rewrites the workflow.
- `checks` job, package rename: `python scripts/check_package_rename.py` (Req 34.15) and `python scripts/rename_package.py --check`, each preceded by the marker comment `# luim-rename: guarded until scripts/rename_package.py runs` and carrying `if: hashFiles('luim/__init__.py') != ''` until the script removes the guard (decision v). The tests in `scripts/tests/` and `tests/rename/` run unguarded in the existing jobs.
- Image build job: tags `luim:ci` and `luim-frontend:ci`. The `backend` job installs the package with `pip install -e .`, so the `luim` and `ddi` entry points exist for the CLI tests.
- New `migrations` job: Postgres 16 service container, `alembic upgrade head`, then `pytest -m integration tests/migrations tests/branding/test_store_integration.py tests/learning/test_store_integration.py`.
- No `continue-on-error`; a script that cannot run exits non-zero and fails its job (Req 33.1).

**Before and at the checkpoint.** Until the operator completes the Part I checkpoint, two groups of repository-level tests fail on purpose and name the missing step: the Logo-dependent checks (no `logo.png`) and the compatibility tests (no legacy fixtures). Every other test, including all property tests, the tool tests on temporary trees and the Package_Rename_Check fixture tests, passes under the `ddi_ai/` layout. The checkpoint ends with the full suite passing on the renamed tree: `pytest`, `npm test`, the frontend build with its origin and Cloudflare checks, the Playwright accessibility suite, `rename_package.py --check` and `check_package_rename.py` with exit 0.
