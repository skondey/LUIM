# Implementation Plan: LUIM Rebrand and Custom Branding

## Overview

Python 3.12 (FastAPI, SQLAlchemy, Alembic, Celery, Pillow, pytest + Hypothesis) and TypeScript (React, Vite, Tailwind, vitest + fast-check, Playwright + axe), as in the design.

All code is written under the current `ddi_ai/` package paths, grouped by design Part: A–B (Default_Branding, contrast, Branding_Service), C (Brand_Assets), D (API), E (learning records and migration 0012), F (frontend), G (video pipeline), H (rebrand mechanics), then I (rename tooling). Implementation agents only create, edit and delete text files. They do not run commands, move directories, copy or delete binary files, or download anything. Those steps, and every test run, belong to the user at the checkpoints. Each checkpoint lists the exact PowerShell commands and waits for the user's results. The package move to `luim/` happens once, at the final checkpoint, through `scripts/rename_package.py`.

All test sub-tasks are required. Each property test implements one design Correctness Property, runs at least 100 examples (`@settings(max_examples=100)` or `fc.assert(..., { numRuns: 100 })`), and starts with the tag comment `Feature: luim-rebrand-and-custom-branding, Property N: <title>`. Property 57 (Compatibility_Shim identity) is left out because the design does not keep the shim (Open Question 18).

## Tasks

- [x] 1. Parts A–B: Default_Branding data, field registry, contrast and resolution
  - [x] 1.1 Create the branding data files and configuration sections
    - Create `config/branding/default.json` exactly as in the design's Data Models (schema version 1, Reference_Design values, `logo` → `design/luim/assets/logo.png`, `brand_mark`/`hero_art` → `design/luim/assets/brand.png`, `locked_fields: []`). Set `icon_owner` to `""`; the operator fills it in at checkpoint 6.
    - Create `config/branding/icon_set.json` as in the design.
    - Create `assets/fonts/fonts.json`: DM Sans (`DMSans-VariableFont.ttf`, `DMSans-OFL.txt`), Manrope (`Manrope-VariableFont.ttf`, `Manrope-OFL.txt`), Inter (`Inter-VariableFont.ttf`, `Inter-Italic-VariableFont.ttf`), Fraunces (`Fraunces-VariableFont.ttf`, `Fraunces-Italic-VariableFont.ttf`), each with weight range, style, licence file, generic fallback and an `upstream_commit` field (`"TO-BE-SET-BY-OPERATOR"` for DM Sans and Manrope). Georgia and Arial get `system: true`. Update every code and test reference to the old bracketed font file names.
    - Add the `branding`, `learning` and `research.user_agent_contact` sections, with the design's bounds, to `config/base.yaml` and `ddi_ai/config/schema.py`.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.8, 21.1, 31.1, 31.8_
  - [x] 1.2 Implement the field registry, text rules and font manifest loader
    - `ddi_ai/branding/__init__.py`; `fields.py` (`FieldSpec` registry for every Req 21.1 field, `THEME_TOKENS`, `ORG_ONLY`, `USER_OVERRIDABLE`, `COLOUR_FIELDS`); `text.py` (NFC, code points, control characters, `{name}`-only placeholders); `fonts.py` (manifest loader, `check_allowed_fonts`, `font_file`, CSS fallback stacks).
    - _Requirements: 21.1, 22.3, 27.10, 31.8, 31.9_
  - [x] 1.3 Implement contrast, derived palette and Contrast_Pairs
    - `ddi_ai/branding/contrast.py` (table lookup, `luminance`, `ratio`, `ratio_2dp` floor, `mix`, `over`, HSL conversions, `adjust_to_pass`), `derive.py` (`derive_palette`, every CSS variable in the Part B table, `-rgb` triplets, `--luim-danger`), `pairs.py` (`CONTRAST_PAIRS`, `check_pairs`).
    - Make `ddi_ai/brand/kit.py` `contrast_ratio` delegate to the shared module.
    - Create `scripts/gen_contrast_vectors.py`. It writes `config/branding/srgb_linear.json` (256 values, 17 significant digits) and `tests/fixtures/branding/contrast_vectors.json` (pairs, `adjust_to_pass` cases, Default and test-Org palettes). `--check` exits 1 when a committed file differs. The operator runs it at checkpoint 6.
    - _Requirements: 7.4, 7.5, 21.10, 22.4, 22.5, 22.8, 22.9, 29.2, 29.4_
  - [x] 1.4 Write property tests for contrast in `tests/branding/test_contrast_property.py`
    - **Property 11: Contrast computation model**. **Validates: Requirements 22.8, 22.9**
    - **Property 12: Lightness adjustment**. **Validates: Requirements 29.2**
    - Add example tests that check Tables A and B of design Part B against the vectors file, and a test that `gen_contrast_vectors.py --check` passes.
    - _Requirements: 3.3, 22.8, 22.9, 29.2_
  - [x] 1.5 Implement resolution and submission validation
    - `ddi_ai/branding/resolve.py`: `resolve_org`, `resolve_effective` (locks, empty-is-set, list-as-one-field, the two-step Req 22.10 colour fallback including `inspiration_topics`, sources), `public_view` (16 fields), `certificate_view`, `render_fields`. All pure.
    - `ddi_ai/branding/validate.py`: `validate_submission`, steps 1–5 of design Part A. It reports every failure, applies decision (c) and returns the 422 body shape.
    - _Requirements: 10.10, 17.2, 21.2, 21.3, 21.4, 21.5, 21.7, 21.8, 21.11, 21.12, 22.1, 22.2, 22.3, 22.6, 22.7, 22.10, 22.11, 24.1, 24.2, 27.1_
  - [x] 1.6 Write property tests for resolution and validation in `tests/branding/test_resolve_property.py` and `tests/branding/test_validate_property.py`
    - Put the shared generators in `tests/branding/strategies.py`. They build valid values from the `fields.py` registry and invalid values by changing exactly one aspect.
    - **Property 1: Effective_Branding completeness**. **Validates: Requirements 3.9, 21.7, 22.4, 22.5, 22.10**
    - **Property 2: Per-field resolution**. **Validates: Requirements 10.10, 21.2, 21.3, 21.4, 21.8, 21.11, 25.5**
    - **Property 5: Invalid submissions are rejected atomically**. **Validates: Requirements 21.1, 21.12, 22.1, 22.2, 22.3, 22.7, 22.11, 33.3**
    - **Property 6: Org submissions ignore stored overrides**. **Validates: Requirements 22.6**
    - **Property 10: Public and certificate views exclude overrides**. **Validates: Requirements 17.2, 24.1, 26.1**
    - _Requirements: 21.1–21.12, 22.1–22.7, 22.10, 22.11, 24.1_

- [x] 2. Part C: Brand_Assets and the Default_Branding loader
  - [x] 2.1 Implement Brand_Asset inspection, sanitising, storage, GC selection and the Logo plate rule
    - `ddi_ai/branding/assets.py`: `inspect_image` (steps 1–5: size cap, content sniffing, decode limits, single frame, trailing data), re-encoding without metadata (step 6), `branding/assets/<uuid4>.<ext>` storage with `rep_color`/`opaque` for logos (step 7), `gc_unreferenced()`, and an upload helper that deletes the file on any failure.
    - `ddi_ai/branding/plate.py`: `logo_plate(rep, surface, candidates)`.
    - _Requirements: 23.1, 23.2, 23.3, 23.4, 23.7, 23.10, 26.8_
  - [x] 2.2 Write property tests for assets and the plate rule in `tests/branding/test_assets_property.py` and `tests/branding/test_plate_property.py`
    - Put the image generators in `tests/fixtures/branding/images.py`: PNG, JPEG, WebP, APNG and animated WebP files, EXIF/XMP/text chunks, appended payloads and truncation.
    - **Property 13: Upload acceptance and sanitising**. **Validates: Requirements 23.1, 23.2, 23.3, 23.4, 23.10, 33.9**
    - **Property 14: Asset garbage collection selection**. **Validates: Requirements 23.7**
    - **Property 56: Logo plate decision** (Python side; also add the plate cases to the shared vectors). **Validates: Requirements 26.8, 27.6**
    - _Requirements: 23.1–23.4, 23.7, 23.10, 26.8, 33.4, 33.9_
  - [x] 2.3 Implement the Default_Branding loader, the CI image check and the test fixtures
    - `ddi_ai/branding/defaults.py`: `load_default_branding(path, asset_root)` with path rules, `inspect_image`, field and Contrast_Check validation, the Logo's representative colour and opaque flag, `DefaultBrandingError(path, field, reason)` and `default_version` (SHA-256 of the file).
    - `ddi_ai/branding/check_images.py`: a CLI that prints `path: check: reason` and exits 1 on a failed check or 2 when `default.json` cannot be read.
    - `tests/fixtures/branding/logos.py`: synthetic Logos (opaque starfield, transparent, binary alpha, 1×1).
    - In `tests/conftest.py`, add a fixture that writes a test Default_Branding tree to `tmp_path` and points `branding.default_file`/`asset_root` at it for every test that builds the app. Tests then never depend on the real `logo.png`.
    - _Requirements: 3.1, 3.5, 3.9, 3.10, 31.9_
  - [x] 2.4 Write loader tests in `tests/branding/test_defaults_property.py` and `tests/branding/test_defaults.py`
    - **Property 43: Default_Branding loader rejects invalid files**. **Validates: Requirements 3.5, 3.10**
    - Add example tests for every Req 3.2/3.3 value in the real `default.json`, the image paths, the absence of Reference_Design learner data, and that no component code holds a Default value literal. The real-file image test fails, naming the path, until `logo.png` is added.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.8, 3.10_

- [x] 3. Part A: Branding store, Branding_Service and audit
  - [x] 3.1 Implement the branding stores with compare-and-set
    - Add the `org_branding`, `user_branding_override` and `brand_assets` table definitions to `ddi_ai/db/tables.py`, as in Data Models.
    - In `ddi_ai/branding/store.py`, implement the `BrandingStore` protocol, `SqlBrandingStore` (CAS `UPDATE … WHERE version = :expected`, first override write via `INSERT … ON CONFLICT DO NOTHING`) and `InMemoryBrandingStore` with the same semantics.
    - _Requirements: 21.9, 22.12, 23.8, 24.7_
  - [x] 3.2 Implement `BrandingService`, the audit entries, startup checks and the GC job
    - `ddi_ai/branding/service.py`: `public`, `effective`, `org_settings`, `save_org`, `reset_org`, `save_override`, `reset_override`, `admin_reset_override`, `upload_asset` and `org_names`. Audit entries go in the same transaction and follow the design table, including `_no_email` redaction. Raise `admin_alerts` when stored Org colours fail against a replaced Default.
    - In `ddi_ai/api/app.py`/`wiring.py`, call `load_default_branding` and `check_allowed_fonts` in `create_app()` before routes are built, and run the same check at Celery worker start. Register the hourly Celery beat task `branding.gc_assets` in `ddi_ai/workers/`.
    - _Requirements: 3.5, 3.9, 21.5, 21.6, 23.7, 23.8, 23.10, 24.5, 24.6, 24.11, 31.9_
  - [x] 3.3 Write stateful property tests in `tests/branding/test_service_state_machine.py` (`RuleBasedStateMachine` over the in-memory store, injectable clock)
    - **Property 3: Reset isolation**. **Validates: Requirements 21.3, 21.5, 21.6**
    - **Property 4: Settings round trip**. **Validates: Requirements 21.9**
    - **Property 7: Version compare-and-set**. **Validates: Requirements 22.12, 23.8, 24.7**
    - **Property 8: Audit entries for Org_Branding changes**. **Validates: Requirements 24.5, 24.11**
    - _Requirements: 21.3, 21.5, 21.6, 21.9, 22.12, 23.8, 24.5, 24.7, 24.11_

- [x] 4. Part D: Branding and shell API
  - [x] 4.1 Implement the branding and `me` routers and the SPA route table changes
    - `ddi_ai/api/routers/branding.py`: every branding row of the design's Part D table, including the public, effective, user and Admin routes, asset upload and serving, and `DELETE /api/admin/users/{user_id}/branding`. Use `StrictModel` bodies, `ETag: "v<version>"`, the `PlatformBodyLimits` override for asset routes, per-IP rate limits, the identical 403/404 bodies of decision (b), and owner-checked asset serving with the design's `Cache-Control` values.
    - In `ddi_ai/api/routers/me.py`, add `GET /api/me/shell` (`environment` null for `production`, `nav.allowed` via `decide()`, `latest_run_id`) and `PUT /api/me/display-name` (1–80 code points after trim and NFC, no control characters, stored in `users.display_name_ct`). Lower the sign-up name limit to 80 code points.
    - In `ddi_ai/api/routers/access.py`, make `/` a `SIGNED_IN_PAGE` and add the new `SIGNED_IN_PAGE`, `COURSE_PAGE` and `ADMIN_PAGE` (`/organisation/branding`) entries. Register the routers, and hand-edit `tests/access/route_policies.snapshot.json` with exactly the new rows.
    - _Requirements: 6.7, 7.10, 7.11, 8.2, 8.3, 8.5, 8.7, 20.2, 20.3, 20.8, 21.4, 21.5, 21.6, 22.12, 23.4, 23.5, 23.11, 24.1, 24.2, 24.3, 24.4, 24.6, 24.10_
  - [x] 4.2 Write API tests in `tests/api/test_branding_api.py` and `tests/api/test_me_shell_api.py`
    - **Property 9: Access denials do not depend on the target**. **Validates: Requirements 23.5, 23.11, 24.3, 24.4, 24.10, 33.5**
    - Add example tests for endpoint shapes and `ETag`, CSRF refusal, rate limiting, the 413/422 upload split, each Req 33.4 file (SVG, SVG or HTML named `.png`, oversize, 4097 px, APNG, animated WebP, truncated), the Admin reset audit entry with no values, Environment_Badge `null` for `production`, and the display-name rules.
    - _Requirements: 7.10, 7.11, 20.2, 23.2, 24.6, 33.3, 33.4, 33.5_

- [x] 5. Part E: Learning records and migration 0012
  - [x] 5.1 Add the learning tables, migration 0012, PII entries and redaction keys
    - In `ddi_ai/db/tables.py`, add `lesson_completions`, `learning_events`, `saved_courses`, `learner_goals` and `course_completions` with their slug CHECKs and indexes, plus the `generation_runs.render_branding_snapshot` JSONB column.
    - Create `migrations/versions/20270115_0012_branding_and_learning.py` (revision `0012`, `down_revision` `0011`, the style of `0009`). It creates all eight tables, seeds `org_branding` row 1, adds the column, and `downgrade()` reverses this without touching existing tables.
    - Add the `branding_overrides`, `user_brand_assets` and `learning_records` categories and the `names` note to `ddi_ai/security/egress.py` and `docs/privacy/pii_inventory.yaml`. Add the `displayname` and `milestonetext` fragments to the Log_Redactor.
    - _Requirements: 24.9, 24.12, 32.1, 32.3, 32.6, 32.7, 32.9_
  - [x] 5.2 Implement the pure learning functions
    - `ddi_ai/learning/__init__.py`; `progress.py` (`course_progress`, `learning_days`, `learning_streak`, `week_days`, `milestone_bar`); `search.py` (NFC + casefold substring of title or `program_name`, ordering, 50 cap, 200 code-point cut); `notifications.py` (Req 20.5 selection).
    - Pin `tzdata` in `requirements.txt`, and treat invalid or empty zones as UTC.
    - _Requirements: 10.2, 10.4, 10.9, 15.6, 15.7, 19.1, 19.2, 19.3, 19.6, 20.5_
  - [x] 5.3 Write property tests for the pure learning functions in `tests/learning/test_progress_property.py`, `test_search_property.py` and `test_notifications_property.py`
    - **Property 21: Learning_Streak and weekly count**. **Validates: Requirements 10.2, 10.4, 10.9**
    - **Property 24: Search**. **Validates: Requirements 19.1, 19.2, 19.3, 19.6**
    - **Property 25: Notifications selection**. **Validates: Requirements 20.5**
    - _Requirements: 10.2, 10.4, 10.9, 19.1–19.3, 19.6, 20.5_
  - [x] 5.4 Implement the learning catalog, stores, service and privacy coverage
    - `ddi_ai/learning/catalog.py`: My learning list, lesson ids from `spec/course.json` (cached by ETag), card fields, subject → glyph from `icon_set.json`.
    - `ddi_ai/learning/store.py`: SQL and in-memory stores.
    - `ddi_ai/learning/service.py`: the `complete_lesson` transaction (completion, event, `course_completions` at 100 %), `record_event`, `stats`, `courses` ordering, `certificates` (including decision q), `save`/`unsave`, and `set_goals` (milestone text envelope-encrypted with AAD `learner_goals.milestone_text_ct.<user_id>`, 503 `profile_data_unavailable` handling).
    - Add `learning.json` and `branding.json` to `ddi_ai/privacy/export.py`. In `ddi_ai/privacy/deletion.py`, delete all seven new user-scoped tables.
    - _Requirements: 9.5, 10.1, 10.3, 10.5, 10.6, 10.7, 10.8, 10.11, 12.2, 12.3, 12.4, 12.7, 12.8, 12.11, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.7, 15.8, 15.9, 17.1, 17.3, 17.6, 17.8_
  - [x] 5.5 Write stateful property tests for learning records in `tests/learning/test_learning_state_machine.py`
    - **Property 19: Saved_List set semantics**. **Validates: Requirements 12.8**
    - **Property 20: Lesson completion and Course_Progress**. **Validates: Requirements 15.4, 15.5, 15.6, 15.7, 15.8**
    - **Property 22: Completion dates and Certificates**. **Validates: Requirements 17.1, 17.3, 17.6**
    - **Property 23: My learning partition and order**. **Validates: Requirements 9.5, 9.7, 12.2, 12.3, 12.4, 12.11**
    - _Requirements: 9.5, 9.7, 12.2–12.4, 12.8, 12.11, 15.4–15.8, 17.1, 17.3, 17.6_
  - [x] 5.6 Write property tests for input validation and redaction in `tests/learning/test_goals_names_property.py` and `tests/security/test_redaction_names_property.py`
    - **Property 26: Text input validation for goals and names**. **Validates: Requirements 10.5, 10.6, 10.7, 10.11, 20.2, 20.8**
    - **Property 44: Display_Name redaction**. **Validates: Requirements 24.9**
    - _Requirements: 10.5–10.7, 10.11, 20.2, 20.8, 24.9_
  - [x] 5.7 Implement the learning, search and notifications routes
    - `ddi_ai/api/routers/learning.py`: every `/api/learning/...` row of the Part D table, with the `COURSE_VIEW` policy, `tz` validation, per-user write rate limit and `404 lesson_unavailable`.
    - `ddi_ai/api/routers/search.py`: `GET /api/search/courses`.
    - Add `GET /api/me/notifications` to `me.py`. Add `lessons:[{id,title}]` to the `/api/me/courses` `previews`. Add the `COURSE_VIEW` policy in `access.py`, register the routers, and add exactly these rows to `tests/access/route_policies.snapshot.json`.
    - _Requirements: 9.5, 10.1, 10.5, 12.1, 12.7, 13.6, 13.8, 14.8, 15.1, 15.2, 15.3, 15.5, 15.11, 16.2, 17.1, 17.4, 19.1, 19.4, 20.5_
  - [x] 5.8 Write API and integration tests for learning and migration 0012
    - `tests/api/test_learning_api.py`: endpoint shapes, Gate refusals, rate limit, timezone fallback.
    - `tests/migrations/test_0012_roundtrip.py` (`integration` marker): **Property 47: Migration round trip**. **Validates: Requirements 32.8**. Also check that seeded row counts are unchanged and no branding or learning rows exist for existing users.
    - `tests/branding/test_store_integration.py` and `tests/learning/test_store_integration.py` (`integration`): concurrent same-version writes save exactly one, audit rollback on a forced append failure, and export and deletion of the new data.
    - _Requirements: 15.9, 17.8, 24.7, 24.11, 32.2, 32.3, 32.6, 32.7, 32.8_

- [ ] 6. Checkpoint: backend Parts A–E
  - Operator steps, before any test run:
    1. Set `fields.icon_owner` in `config/branding/default.json` to the owner's name (Open Question 1).
    2. Download from `https://github.com/google/fonts`: `ofl/dmsans/DMSans[opsz,wght].ttf` saved as `assets\fonts\DMSans-VariableFont.ttf`, `ofl/dmsans/OFL.txt` saved as `assets\fonts\DMSans-OFL.txt`, `ofl/manrope/Manrope[wght].ttf` saved as `assets\fonts\Manrope-VariableFont.ttf`, and `ofl/manrope/OFL.txt` saved as `assets\fonts\Manrope-OFL.txt`. Put the commit hash into the two `upstream_commit` fields of `assets\fonts\fonts.json`.
    3. Rename the vendored fonts:
       `git mv "assets/fonts/Fraunces[SOFT,WONK,opsz,wght].ttf" "assets/fonts/Fraunces-VariableFont.ttf"`
       `git mv "assets/fonts/Fraunces-Italic[SOFT,WONK,opsz,wght].ttf" "assets/fonts/Fraunces-Italic-VariableFont.ttf"`
       `git mv "assets/fonts/Inter[opsz,wght].ttf" "assets/fonts/Inter-VariableFont.ttf"`
       `git mv "assets/fonts/Inter-Italic[opsz,wght].ttf" "assets/fonts/Inter-Italic-VariableFont.ttf"`
    4. Recommended: add the owner's Logo now as `design\luim\assets\logo.png` (at most 2,097,152 bytes and 4096 px per side). Until it exists, the real-file Logo checks fail on purpose and name the path.
    5. `.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py`
  - Commands:
    - `.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py --check`
    - `.\.venv\Scripts\python.exe -m ddi_ai.branding.check_images`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\branding tests\learning tests\api tests\access -q`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `docker compose up -d postgres redis`
    - `.\.venv\Scripts\python.exe -m alembic upgrade head`
    - `.\.venv\Scripts\python.exe -m pytest -m integration tests\migrations tests\branding\test_store_integration.py tests\learning\test_store_integration.py -q`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 7.

- [x] 7. Part F: Frontend shell, views, Branding_Editor, fonts and storage migrator
  - [x] 7.1 Implement the Storage_Key_Migrator and LUIM storage keys
    - Create `frontend/src/storage/keys.ts` (LUIM key builders) and `frontend/src/storage/migrateKeys.ts` (pure `planMigration`, plus `migrateStorageKeys(local, session)` with a key snapshot, read-back, and `try` per step).
    - Call `migrateStorageKeys` synchronously in `frontend/src/main.tsx` before `createRoot().render()`.
    - Switch `frontend/src/profile/preferences.ts`, the sidebar collapse state and `ConsentContext` to `keys.ts`. Change `fallbackDisplayName()` to the email local part truncated to 80 code points.
    - _Requirements: 6.1, 6.2, 6.3, 6.5, 6.6, 6.8, 6.9, 20.3_
  - [x] 7.2 Write property tests in `frontend/src/storage/migrateKeys.property.test.ts`
    - **Property 15: Storage_Key_Migrator postcondition**. **Validates: Requirements 6.1, 6.2, 6.3, 6.5, 6.8**
    - **Property 16: Storage_Key_Migrator idempotence**. **Validates: Requirements 6.4**
    - **Property 17: Storage failures are tolerated**. **Validates: Requirements 6.6**
    - _Requirements: 6.1–6.6, 6.8_
  - [x] 7.3 Port the branding logic to TypeScript and wire the build inputs
    - In `frontend/src/branding/`, create `contrast.ts`, `derive.ts`, `pairs.ts`, `plate.ts`, `validate.ts`, `resolve.ts` and `defaults.ts`. They use the same order of operations as the Python modules and read `@branding/srgb_linear.json` and `@branding/default.json`.
    - In `frontend/vite.config.ts`, add the `@branding` and `@luim-assets` aliases and add `../assets/fonts`, `../config/branding` and `../design/luim/assets` to `server.fs.allow`. Add the matching `tsconfig.json` paths. In `frontend/Dockerfile`, copy the three directories.
    - _Requirements: 3.4, 21.1, 21.10, 22.4, 22.8, 22.9, 26.2, 26.8, 29.2_
  - [x] 7.4 Implement branding application, the cache and the providers
    - In `frontend/src/branding/`, create `apply.ts` (`style.setProperty` only, never `<style>`, `cssText` or `style` attributes; font variables with fallback stacks), `cache.ts` (`{v:1, user_id, saved_at, effective}`, validated, owner pointer, cleared on sign-out), `BrandingProvider.tsx` (5 s effective fetch, keeps current branding on error), `PublicBrandingProvider.tsx`, `BrandImage.tsx` (alt rules, plate span, one `onError` fallback), `Wordmark.tsx`, `strings.ts` and the `useDocumentTitle` hook.
    - In `frontend/src/main.tsx`, apply first-paint branding from a valid cache or the bundled Default.
    - Create `frontend/src/learning/api.ts`: a typed Part D client with 5 s and 10 s `AbortController` timeouts.
    - _Requirements: 1.2, 21.10, 23.6, 23.9, 25.6, 26.1, 26.2, 26.3, 26.4, 26.6, 26.8, 31.3, 31.4, 31.8_
  - [x] 7.5 Implement self-hosted fonts, the token-based styles and the Tailwind migration
    - Create `frontend/src/styles/fonts.css` (`@font-face`, relative `url()` into `assets/fonts`, `font-display: swap`) and `frontend/src/styles/luim.css` (only `var(--luim-*)`, rem text with a 0.75 rem minimum, reduced-motion rules).
    - Remove the Google Fonts `<link>` tags from `frontend/index.html`.
    - In `frontend/tailwind.config.js`, switch to semantic colours on `rgb(var(--luim-*-rgb) / <alpha-value>)`, `var(--luim-font-*)` font families and the `tablet`/`laptop`/`desktop`/`wide` screens. Restyle the shared classes in `frontend/src/index.css`.
    - Replace every `brand-*` utility in `frontend/src`. Add `scripts/check-tailwind-legacy.mjs`.
    - _Requirements: 7.5, 21.10, 29.6, 29.7, 30.1, 30.2, 31.1, 31.2, 31.3, 31.8_
  - [x] 7.6 Write branding tests in `frontend/src/branding/*.property.test.ts` and `frontend/src/branding/apply.test.ts`
    - Assert every entry of `tests/fixtures/branding/contrast_vectors.json`, which is the TypeScript side of Property 11, and the plate cases, which are the TypeScript side of Property 56.
    - **Property 32: First-paint branding choice**. **Validates: Requirements 26.2, 26.3, 26.6**
    - **Property 35: Document title**. **Validates: Requirements 1.2**
    - Add a unit test that `applyBranding` never creates `<style>` and never sets `cssText` or a `style` attribute.
    - _Requirements: 1.2, 22.9, 26.2, 26.3, 26.6, 26.8, 31.3_
  - [x] 7.7 Implement the Dashboard_Shell, navigation and the route map
    - In `frontend/src/shell/`, create `DashboardShell.tsx`, `Sidebar.tsx`, `Header.tsx`, `Footer.tsx`, `ToastProvider.tsx` (3,200 ms, replace and restart), `Modal.tsx` + `useFocusTrap` (portal, `inert`, focus return), `NotificationsPanel.tsx`, `SearchBox.tsx`, `EnvironmentBadge.tsx`, `ProfileButton.tsx`, `PromoCard.tsx` and `navigation.ts` (checker-readable sections, `isActive`/`activeItem` per Req 8.9, Studio/Admin filtered by `nav.allowed`). Add the ≤ 650 px drawer, the ≥ 1201 px collapse toggle (80 px), landmarks and the skip link.
    - Create `frontend/src/shell/displayNameSync.ts`: one `PUT /api/me/display-name` per start when `display_name_stored` is false.
    - In `frontend/src/App.tsx`, make every signed-in route a child of `DashboardShell`, move `RequireAccess` inside the shell around `<Outlet>`, make `/` render Home, and wrap Public_Pages in `PublicBrandingProvider`. Delete `Layout.tsx`.
    - _Requirements: 1.1, 6.7, 6.10, 7.1–7.15, 8.1–8.10, 20.4, 20.5, 20.9, 20.10, 29.3, 29.5, 29.8, 29.11, 30.1–30.8_
  - [x] 7.8 Update the Menu_Icons for the new navigation
    - Add the registry ids of design Part F and new project-authored glyphs (`home`, `sparkle`, `stack`, `compass`, `award`, `bookmark`, `gear`, `palette`) under `frontend/src/components/layout/menuIcons/`. Use stroke drawing with token-mapped fill keys.
    - Delete the unused `dashboard`, `plus-circle` and `user` glyph files and their entries. Update `CREDITS.json` and `CREDITS.md` to `source` `Project-authored for Luim (glyphs/<file>.tsx)` and licence `Proprietary, owned by <icon_owner>`, with no `licence_url`.
    - _Requirements: 8.6, 28.1, 28.2, 28.3, 28.5_
  - [x] 7.9 Write shell tests in `frontend/src/shell/*.property.test.ts` and `*.test.tsx`
    - **Property 18: Display name upload decision**. **Validates: Requirements 6.7**
    - **Property 27: Display name derivation, initials and greeting**. **Validates: Requirements 9.1, 18.9, 20.3, 20.4**
    - **Property 28: Active navigation item**. **Validates: Requirements 7.4, 8.9, 29.8**
    - **Property 29: Sidebar sections by role**. **Validates: Requirements 8.1, 8.3, 8.4, 8.5**
    - Add unit tests for Sidebar order and glyph uniqueness, Promo and Profile navigation, Toast timing with fake timers, Modal and drawer focus and Escape, Environment_Badge rules, and the Notifications panel closing and returning focus. Update `Sidebar.test.tsx` and `navigation.test.ts`; do not delete them.
    - _Requirements: 6.7, 7.4, 7.6–7.15, 8.1–8.9, 20.3, 20.4, 20.10, 29.5, 29.8_
  - [x] 7.10 Implement the Home, Create, My learning, course outline, lesson and capstone views
    - In `frontend/src/views/`, create:
      - `home/`: greeting, hero, prompt, idea cards, pick up, right rail with stats, milestone, Edit learning goal Modal, Assistant card, Quote and learning path. Each panel has its own error and retry.
      - `create/`: `options.ts` with lengths empty, 2, 5, 10 and 20 hours and the demo emphasis values; Program_Builder prefill via `/courses/new?builder=1`; the new visual style text in `NewCoursePage.tsx`.
      - `my-learning/`: tabs and course cards.
      - `course-outline/`: purchase prompt with Preview_Lesson links via `onDenied`.
      - `lesson/`: ARIA tabs; `VideoPlayer` `onEnded` calls the completion endpoint; lab and quiz events.
      - `capstone/`: uses `AssessmentView`.
    - Register these routes in `App.tsx`.
    - _Requirements: 2.4, 9.1–9.12, 10.1, 10.3–10.7, 10.11, 10.12, 11.1–11.11, 12.1–12.13, 13.1–13.10, 14.1–14.13, 15.1, 15.2, 15.3, 15.10, 15.11_
  - [x] 7.11 Implement the Explore, Certificates, Saved, Settings, Assistant and search views
    - In `frontend/src/views/`, create:
      - `explore/`: merges the Catalogue and learning lists; signed out uses the existing `CataloguePage`.
      - `certificates/`: Org-resolved Wordmark and Tagline, Display_Name, not-accredited label.
      - `saved/`.
      - `settings/`: Display_Name form, links, Edit learning goal, Sign out, icon credits with the Org-resolved `icon_owner`.
      - `assistant/`: existing `AssistantContext`; `role="log"`; the final reply is announced once.
      - `search/`.
    - Register these routes in `App.tsx`.
    - _Requirements: 16.1–16.7, 17.1, 17.2, 17.4, 17.5, 17.7, 18.1–18.9, 19.1–19.8, 20.1, 20.2, 20.6, 20.7, 20.8, 28.6, 28.8, 28.9_
  - [x] 7.12 Implement the Branding_Editor for users and Admins
    - Create `frontend/src/views/branding-editor/`, used at `/settings/branding` for the user and `/organisation/branding` for the Admin.
    - Build the sections: Identity with `logo` and `brand_mark` uploads and alt fields, Theme_Tokens, fonts, texts, topics and locks. Validate and preview live with the TS ports in a scoped preview container (`style.setProperty` on the container only, 16 ms debounce).
    - Show source labels, the replaced-field notice and Contrast_Pair failures, and disable Save while failures exist. Handle a 409 conflict, confirm resets in a Modal, and apply a confirmed save through the provider.
    - Register both routes in `App.tsx`.
    - _Requirements: 8.4, 21.4, 21.5, 21.6, 22.7, 23.6, 25.1–25.10_
  - [x] 7.13 Show the Logo and Org Product_Name on Public_Pages and remove the old logo imports
    - Create `frontend/src/components/PublicHeader.tsx` (`<BrandImage field="logo" surface=…>` above the `h1`) and use it on every Public_Page.
    - Replace `logo_full_color.png` in `LoginPage.tsx` and `public/authUi.tsx`. Use the headings "Sign in to <Product_Name>" and "Create your <Product_Name> account".
    - Make the page hero show the Effective Logo on `panel`, and make the Catalogue page show the Brand_Mark. Remove every import from `assets/brand/` in `frontend/src`.
    - _Requirements: 1.3, 2.11, 26.1, 26.3, 26.5, 26.7, 26.8_
  - [x] 7.14 Write view tests in `frontend/src/views/**/*.property.test.ts(x)` and `*.test.tsx`
    - **Property 30: Plain-text rendering**. **Validates: Requirements 12.10, 13.10, 14.1, 17.5, 19.5, 31.5**
    - **Property 31: Optional content hiding**. **Validates: Requirements 7.3, 9.2, 9.4, 9.8, 11.1, 16.1**
    - **Property 33: Lesson tabs and order helpers**. **Validates: Requirements 13.3, 14.1, 14.6, 14.9, 14.10**
    - **Property 34: Create view prefill and validation**. **Validates: Requirements 9.11, 11.5, 11.7, 11.8, 11.11**
    - Add unit tests for the Home and Explore error states, Create options, outline denial with previews, lesson tab hiding, the Assistant live region announcing once, the Branding_Editor sections, locks, source labels, Save disabled, conflict and reset confirmation, `PublicHeader` on every Public_Page, the `onError` Logo fallback, and no import from `assets/brand/`.
    - _Requirements: 2.11, 9.12, 11.1–11.8, 13.6, 14.13, 16.7, 18.6, 23.9, 25.1–25.10, 26.7, 26.8_
  - [x] 7.15 Write the accessibility end-to-end suite and the built-origin check
    - Create `frontend/e2e/luim.a11y.spec.ts` (API mocked with `page.route`) covering every Public_Page and view of the design list. Run it at widths 1600/1200/950/650/320 with the drawer open and closed, under Default and `frontend/e2e/fixtures/org-branding.json`. Run axe with the WCAG 2.1 AA tags, fail on horizontal scroll, on `securitypolicyviolation`, and on any non-Platform origin. Re-serve documents with the nginx CSP minus `'unsafe-inline'`. Add a 200 % text-size run.
    - Add `tests/branding/test_e2e_org_fixture.py`, which checks the fixture against the server validator.
    - Create `scripts/check-built-origins.mjs` and its test `frontend/src/test/checkBuiltOrigins.property.test.ts`: **Property 38: Built-file origin scan**. **Validates: Requirements 31.6**
    - Update the existing e2e heading names.
    - _Requirements: 29.1, 29.3, 29.4, 29.5, 29.7, 29.10, 30.8, 31.2, 31.6, 31.7, 33.6, 33.7_

- [x] 8. Checkpoint: frontend Part F
  - Operator note: `design\luim\assets\logo.png` must exist before `vite build`, because `defaults.ts` bundles it. If it is still missing, add it now (it is also step 1 of the final checkpoint) or report the build failure as expected.
  - Commands:
    - `Push-Location frontend`
    - `npm.cmd test`
    - `npx.cmd tsc --noEmit`
    - `npx.cmd vite build`
    - `npx.cmd playwright install chromium`
    - `npx.cmd playwright test e2e`
    - `Pop-Location`
    - `node scripts\check-built-origins.mjs frontend\dist`
    - `Get-ChildItem frontend\dist -Recurse -File | Select-String -SimpleMatch "cdn-cgi/challenge-platform"` (expect no output)
    - `node scripts\check-tailwind-legacy.mjs`
    - `node scripts\check-menu-icons.mjs`
    - `.\.venv\Scripts\python.exe -m pytest tests\branding\test_e2e_org_fixture.py -q`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 9.

- [x] 9. Part G: Video pipeline and Logo variants
  - [x] 9.1 Implement the Logo variants, the full-logo pick and the Brand_Kit generator
    - Create `ddi_ai/brand/logo_variants.py`: `derive_variants(src)` (alpha-aware recolour or `plated` pixel copies, same size and alpha) and `use_on`.
    - In `ddi_ai/brand/kit.py`, make `_logo_contrast` score `plated` variants with `logo_colors.blue`, and add `pick_full_logo(kit, bg)`.
    - Create `ddi_ai/branding/build_kit.py`. It writes `discovery/brand_kit.json` (`name`, `tagline`, `website: ""`, token-mapped `colors`, the `"Site default"` theme label, the new `subject_themes_note`, `logo_colors` sampled from the Logo) and the seven `assets/brand/` files, and removes any other file there. `--check` compares the JSON and the decoded pixels in memory.
    - _Requirements: 2.2, 2.3, 2.10, 3.6, 27.6, 27.13_
  - [x] 9.2 Write Logo variant tests in `tests/video/test_logo_variants_property.py`
    - **Property 55: Logo variant derivation**. **Validates: Requirements 2.2, 3.6**
    - Add example tests that `pick_full_logo` sets `needs_plate` by the 3:1 comparison of Property 56, and that `build_kit --check` reports a difference for a modified output (synthetic Logo tree).
    - _Requirements: 2.2, 3.6, 27.6_
  - [x] 9.3 Implement Render_Branding_Snapshot capture and the run Brand_Kit
    - Create `ddi_ai/branding/render.py`: `capture_render_snapshot(run_id)` (Org-resolved fields only, file copies and variants under `runs/<run_id>/branding/`, falls back to Default on an unreadable Org image), `default_render_snapshot()`, `kit_for_run(run, base_kit)` and `fontset_for(snapshot)`.
    - Add the optional `GenerationRun.render_branding_snapshot`, map it in `ddi_ai/storage/run_repository.py`, and call capture in `RunLauncher.launch` and the CLI new-run path in `ddi_ai/cli/main.py`. Add the `heading_family`/`body_family` parameters to `find_fonts()`, cached per (directory, families).
    - _Requirements: 27.1, 27.2, 27.3, 27.4, 27.5, 27.7, 27.8, 27.10, 27.11, 27.12, 32.4_
  - [x] 9.4 Switch pipeline call sites to the run kit
    - Use `PhaseContext.brand_kit` in `orchestrator/stages.py` `_kit()`, `orchestrator/phases.py` packaging, `agents/thumbnail_designer.py`, `agents/qa_critic.py`, `spec/documents.py`, `publisher/packager.py` and `visuals/palette.py`. Use `default_render_snapshot()` in `agents/publisher.py` and `video_pipeline/icons.py`.
    - Draw `full_color` through `pick_full_logo` on title cards, outros and thumbnails (`video_pipeline/slides.py` and thumbnail code), and draw the Brand_Mark only where `mark` is drawn today.
    - Change the demo truncation notice to `[output truncated by {kit.name}]`.
    - _Requirements: 1.9, 27.2, 27.6, 27.9, 27.13_
  - [x] 9.5 Write render tests in `tests/video/test_render_snapshot_property.py` and `tests/video/test_render_branding.py`
    - **Property 45: Render snapshot capture**. **Validates: Requirements 27.1, 27.3**
    - **Property 46: Run Brand_Kit from snapshot**. **Validates: Requirements 1.9, 27.2, 27.4, 27.5, 27.7, 27.8, 27.13, 32.4**
    - Add the four Req 33.8 render runs with the fake TTS and synthetic Logos, asserting on `SlideRender.visible_text` and a perceptual hash of the logo region.
    - _Requirements: 1.9, 27.1–27.13, 32.4, 33.8_

- [x] 10. Part H: Rebrand mechanics
  - [x] 10.1 Implement the Brand_Literal_Check
    - Create `scripts/check_brand_literals.py`: tracked files via `git ls-files -z`, path and byte scans, PNG `zTXt`/`iTXt` decompression, the patterns of design Part H (built so the script does not match itself), the output formats, and exit codes 1 and 2.
    - Create `scripts/brand_literals_allowlist.json` with `.kiro/` and the legacy voice prefix entry for `voice_verification.py`.
    - _Requirements: 2.1, 2.6, 2.7, 2.8_
  - [x] 10.2 Update the Menu_Icon_Checker
    - In `scripts/check-menu-icons.mjs`, make `licence_url` optional (absent, empty or whitespace passes; a non-string or a non-`^https?://\S+$` value fails), keep `icon`/`source`/`licence` required, and add the `icon_owner` read from `config/branding/default.json` with the `Project-authored` licence rule. Add a `--root` option for tests.
    - _Requirements: 8.6, 28.3, 28.4, 28.7_
  - [x] 10.3 Write CI check tests in `scripts/tests/test_check_brand_literals.py` and `frontend/src/test/checkMenuIcons.property.test.ts`
    - **Property 36: Brand_Literal_Check detection**. **Validates: Requirements 2.6, 2.7, 2.8**
    - **Property 37: Menu icon credits rules**. **Validates: Requirements 28.3, 28.4, 28.7**
    - Add the Req 33.10 fixture tests: a literal in a non-allowlisted file fails with path and line, the same literal passes in an allowlisted location, and the `licence_url` and owner cases. Build the fixtures at run time in temporary directories.
    - _Requirements: 2.6, 2.7, 2.8, 28.3, 28.4, 28.7, 33.10_
  - [x] 10.4 Implement the MFA issuer, voice clone prefixes and the consent text version
    - In `ddi_ai/accounts/mfa.py`, change `MfaService.issuer` to an async callable wired in `ddi_ai/api/wiring.py` to `BrandingService.org_names().product_name`, used for both the issuer and the label prefix. Leave `verify()` unchanged.
    - In `ddi_ai/api/routers/voice_verification.py`, add `LUIM_CLONE_PREFIX`, `LEGACY_CLONE_PREFIX`, `clone_description` and `parse_clone_description`, and change the 409 message to name the Org Product_Name. Do not edit any provider description.
    - Set `CONSENT_TEXT_VERSION = "voice-consent-v2"`, store the Org-resolved `product_name` with new consents, and render it in `ConsentForm.tsx`.
    - _Requirements: 1.7, 1.8, 4.1, 4.2, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7_
  - [x] 10.5 Implement configured names in backend services
    - In `ddi_ai/config/schema.py` and `config/base.yaml`, set the `app.name` validator (NFC, 1–40 code points, no control characters, error names `app.name`) and the default `LUIM`.
    - Use `app.name` for the API title and description (`api/app.py`), the CLI help, the alert email subject `[<app.name>]` and body, the breach client User-Agent `<name>-Auth-Service` (`accounts/breach.py`), and the research client User-Agent with `research.user_agent_contact`, else `app.public_base_url`, else a startup warning.
    - In `config/profiles/dev.yaml`, set `no-reply@luim.localhost` and `support@luim.localhost`.
    - Use the Org-resolved names in the account, privacy and consent emails (`workers/auth_mail.py`, privacy mails), and as JSON-quoted context data in the Assistant prompt (`assistant/service.py`) and fixed replies (`assistant/guard.py`).
    - _Requirements: 1.4, 1.7, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 18.3, 18.4_
  - [ ] 10.6 Remove the remaining legacy literals and fix the discovery scripts
    - Sweep the files in design Part H "Clean-up sweep": frontend strings and alt text, the `api/client.ts` comment, the `MfaEnrolPage.test.tsx` fixture, `privacy/deletion.py`, `privacy/export.py`, `cli/main.py`, `orchestrator/agent.py`, `demo/executor.py`, module docstrings and comments, `Caddyfile` and Dockerfile comments, and the `.github/workflows/ci.yml` header.
    - Make `discovery/discover_brand.py` and `discover_brand.js` take the URL only from `argv[1]`, validate it as absolute http(s), and print usage and exit 2 before importing Playwright.
    - Delete the text files `discovery/brand.json` and `discovery/programs.json`. Add `design/**` and `!design/luim/assets/**` to `.dockerignore`.
    - _Requirements: 2.1, 2.5, 2.9, 3.7_
  - [x] 10.7 Update the documentation, the README header and the CI checks job
    - In `README.md`, put the Logo `<p align="center"><img src="design/luim/assets/logo.png" alt="Luim, LEARN • EXPLORE • MASTER" width="420"></p>` first. Rewrite the prose of `README.md`, `frontend/README.md`, `DEPLOYMENT_GUIDE.md`, `discovery/README.md` and `assets/backgrounds/README.md` with "Luim", the `luim` package, the `luim` command and `LUIM_` names. In `DEPLOYMENT_GUIDE.md`, add the backup, restore and data-loss text of Req 32.5 and the note on rebuilding both images after replacing Default files.
    - In `.github/workflows/ci.yml`, add these `checks` steps: `check_brand_literals.py`, `check-tailwind-legacy.mjs`, `python -m ddi_ai.branding.check_images`, `python -m ddi_ai.branding.build_kit --check`, `gen_contrast_vectors.py --check`. Add the frontend `check-built-origins.mjs` and `cdn-cgi` grep steps after `vite build`, and the new `migrations` job (Postgres 16, `alembic upgrade head`, integration tests).
    - _Requirements: 1.6, 1.10, 2.1, 3.7, 3.10, 31.6, 32.5, 33.1, 33.2_
  - [-] 10.8 Write rebrand tests in `tests/rebrand/`
    - **Property 39: Voice clone descriptions**. **Validates: Requirements 5.1, 5.2, 5.3, 5.5, 5.6**
    - **Property 40: MFA issuer and legacy verification**. **Validates: Requirements 4.1, 4.2**
    - **Property 41: app.name validation and derived User-Agents**. **Validates: Requirements 1.4, 4.4, 4.8, 4.9**
    - **Property 42: Org names in Assistant, emails and consent**. **Validates: Requirements 1.7, 4.6, 4.7, 18.3, 18.4**
    - Add unit tests for the alert subject, CLI help, API title, dev profile addresses, consent `voice-consent-v2` with the stored `product_name`, no provider description edit, the discovery scripts exiting 2 without importing a browser, the README header `src`/`alt` matching `default.json`, no user-facing document referencing `assets/brand/` or a Desert Diamond image, and `.dockerignore`.
    - _Requirements: 1.4, 1.6, 1.7, 1.8, 1.10, 2.5, 2.9, 3.7, 4.1–4.9, 5.1–5.7, 18.3, 18.4_

- [ ] 11. Checkpoint: Parts G–H
  - Operator steps (binary deletions and file moves the agents cannot do):
    - `git rm "discovery/desert diamond logo1.png" "discovery/desert diamond logo2.png" "discovery/desert diamond logo3.png" discovery/homepage.png`
    - `git rm -r discovery/output`
    - `git mv "DDI-Ai Prompt.txt" ".kiro/DDI-Ai Prompt.txt"`
  - Commands:
    - `.\.venv\Scripts\python.exe scripts\check_brand_literals.py` (matches in `assets/brand/*.png` and `discovery/brand_kit.json` are expected until `build_kit` runs at the final checkpoint; report any other match)
    - `node scripts\check-menu-icons.mjs`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\video tests\rebrand scripts\tests -q`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `Push-Location frontend`
    - `npm.cmd test`
    - `npx.cmd vite build`
    - `Pop-Location`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 12.

- [x] 12. Part I: Package rename tooling
  - [x] 12.1 Implement env-name canonicalisation and switch every reader to LUIM names
    - Create `ddi_ai/config/env_names.py` (`luim_name`, `EnvNotice`, `canonicalise`, `log_notices` once per kind and name, `read`).
    - In `ddi_ai/config/loader.py`, call `canonicalise` first, then `ENV_PREFIX = "LUIM__"`, LUIM `FLAT_ENV_MAP` keys, `LUIM_CONFIG_DIR`, and the `resolve_profile` order argument → `LUIM_PROFILE` → `LUIM_DEFAULT_PROFILE` → `ENVIRONMENT` → `dev`. Error messages name the LUIM forms.
    - Switch the direct readers in `api/app.py`, `accounts/device.py` and `pacing/preflight.py`, and the test switches (`LUIM_E2E`, `LUIM_E2E_UI_URL`, `LUIM_UPDATE_SNAPSHOT`, `LUIM_UPDATE_GOLDEN`, `LUIM_TEST_DIND`, each with the `DDI_` fallback).
    - _Requirements: 32.10, 34.5, 34.6, 34.7, 34.8_
  - [x] 12.2 Implement the `luim` CLI and the deprecated `ddi` alias
    - In `ddi_ai/cli/main.py`, use `typer.Typer(name="luim")` and `main()` with `prog_name="luim"`.
    - Create `ddi_ai/cli/legacy_alias.py`: deprecation line to stderr, then the relative import of `main`.
    - In `pyproject.toml` `[project.scripts]`, set `luim = "ddi_ai.cli.main:main"` and `ddi = "ddi_ai.cli.legacy_alias:main"`.
    - _Requirements: 34.2, 34.3, 34.4_
  - [x] 12.3 Implement the Stable_Legacy_Name registry and pin the call sites
    - Create `ddi_ai/compat/__init__.py` and `legacy_names.py` with every constant of design I.3 and `to_legacy_path`/`from_legacy_path`.
    - Import the constants in `workers/celery_app.py` (explicit `name=` everywhere), `access/middleware.py` (audit logger), `privacy/export.py` (`ARCHIVE_FORMAT`), `state_manager.py` and `lockout.py` (Redis prefixes), `agents/publisher.py` (headers) and `api/metrics.py`.
    - In `cache/llm_cache.py`, pass `schema_name=to_legacy_path(...)`.
    - _Requirements: 1.5, 34.12, 34.13, 34.14, 34.18_
  - [x] 12.4 Write rename compatibility property tests in `tests/rename/`
    - **Property 48: Env name canonicalisation**. **Validates: Requirements 32.10, 34.5, 34.6, 34.7, 34.8**
    - **Property 49: Deprecated CLI alias**. **Validates: Requirements 34.2, 34.3**
    - **Property 50: Celery task names are pinned**. **Validates: Requirements 34.12**
    - **Property 51: Run checkpoint round trip**. **Validates: Requirements 34.13**
    - **Property 52: LLM cache key stability**. **Validates: Requirements 34.14**
    - Add example tests: the Table I-2 constants equal their pinned values; `METRIC_NAMES` matches both metric modules and every metric and job in `monitoring/`; the `resolve_profile` order with `LUIM_DEFAULT_PROFILE`; and `pyproject.toml` declares the `luim` and `ddi` scripts.
    - _Requirements: 1.5, 32.10, 34.2, 34.3, 34.5–34.8, 34.12, 34.13, 34.14, 34.18_
  - [x] 12.5 Rename the operations files, write the changelog and the upgrade section
    - `docker-compose.yml`: rename the containers to `luim-postgres` and `luim-redis`, keeping the `ddi_ai` DB, user and password.
    - `docker-compose.prod.yml`: `luim`/`luim-frontend` images, `luim-edge`/`luim-backend` network names, `${LUIM_X:-${DDI_X:-…}}` interpolation, unchanged volume keys and bind sources.
    - `docker-compose.monitoring.yml`: `luim-edge`/`luim-monitoring` networks and the `luim.json` mount.
    - `Dockerfile`: `ENV LUIM_DEFAULT_PROFILE=prod` and `COPY design/luim/assets`. Also update the `frontend/Dockerfile` comments.
    - `Caddyfile`: `{$LUIM_DOMAIN}`.
    - `.env.example` and `.env.production.example`: LUIM names, with a deprecation comment.
    - `scripts/backup.sh` and `scripts/restore.sh`: `BACKUP_PREFIX=ddi-ai`.
    - Grafana dashboard JSON and provisioning content: `luim-api`, "LUIM API", `luim`.
    - `ci.yml`: `luim:ci` and `luim-frontend:ci` image tags, `LUIM_` env names, `pip install -e .`.
    - Create `CHANGELOG.md`. Add the upgrade section of design I.9 to `DEPLOYMENT_GUIDE.md`.
    - _Requirements: 32.10, 34.4, 34.9, 34.10, 34.11, 34.18_
  - [ ] 12.6 Implement the Package_Rename_Check, its allowlist and the guarded CI steps
    - Create `scripts/package_rename_common.py` (file listing with git and walk fallback, text detection, concatenated patterns, classification, allowlist loading with `ddi_ai/` → `luim/` path normalisation).
    - Create `scripts/check_package_rename.py`: output format and exit codes 0, 1 and 2.
    - Create `scripts/package_rename_allowlist.json`, built from a repository-wide search for `ddi_ai`/`ddi-ai` and classified against Table I-2, with one entry per file and exact string.
    - Add the two `checks` steps to `ci.yml` with the marker comment `# luim-rename: guarded until scripts/rename_package.py runs` and `if: hashFiles('luim/__init__.py') != ''`.
    - _Requirements: 1.5, 34.15, 34.18, 33.1_
  - [x] 12.7 Implement the rename script
    - Create `scripts/rename_package.py` with `--dry-run`, `--check`, `--with-shim`, `--no-git` and `--root`. It implements the root and safety checks, the `pre`/`moved`/`conflict` states with the legacy-manifest precondition, `PATH_MOVES` (`git mv` or `os.rename`), the allowlist-aware rewrite that keeps line endings and BOM, idempotent fix-ups (CI guard removal, optional shim per I.8), the sorted report, and the exit codes of the Error Handling table.
    - _Requirements: 34.1, 34.15, 34.16, 34.17_
  - [x] 12.8 Implement the legacy fixture generator and the compatibility tests
    - Create `scripts/gen_legacy_fixtures.py`. It refuses to run when `luim/` exists, uses `tests/fixtures/legacy/keys.json` (test-only keys) and a fixed clock, and writes every file of design I.7 plus `manifest.json` with hashes.
    - Make the strict prod `secrets_check` reject the exact test keys.
    - Create `tests/rename/test_legacy_compat.py`. It verifies the manifest hashes first, then checks the session refresh, CSRF, JWT issuer `ddi-ai`, decryption, the Celery message on an in-memory worker, checkpoint list/load/resume, the LLM cache hit and that `env.ddi` resolves to `env_resolved.json`. A missing fixture fails with the generator command in the message.
    - Add `legacy_fixture` entries to the allowlist.
    - _Requirements: 1.5, 34.12, 34.13, 34.14, 34.19_
  - [-] 12.9 Write tooling tests in `scripts/tests/` and `tests/rename/`
    - **Property 53: Package_Rename_Check detection**. **Validates: Requirements 34.15, 34.20**
    - **Property 54: Rename script is safe and idempotent** (temporary trees in `tmp_path`, git and plain, a snapshot of files outside the root). **Validates: Requirements 34.1, 34.15**
    - Add the Req 34.20 fixture cases, and example tests that parse the compose files with PyYAML (images, containers, networks, interpolation strings, volume keys and bind sources equal to the pre-rename list) and check that the upgrade section contains every Req 34.11 item.
    - _Requirements: 34.1, 34.9, 34.10, 34.11, 34.15, 34.20_

- [ ] 13. Final checkpoint: package rename (operator)
  - Run these steps in order from the repository root and report each result:
    1. Add the owner's Logo as `design\luim\assets\logo.png` (skip if done earlier), then run `git add design\luim\assets\logo.png` and `.\.venv\Scripts\python.exe -m ddi_ai.branding.check_images` (expect exit 0).
    2. `.\.venv\Scripts\python.exe scripts\gen_legacy_fixtures.py`, then `git add tests\fixtures\legacy`.
    3. Recommended: commit the pre-rename state so the rename can be reverted with git.
    4. `.\.venv\Scripts\python.exe scripts\rename_package.py --dry-run`, and review the report.
    5. `.\.venv\Scripts\python.exe scripts\rename_package.py`
    6. `.\.venv\Scripts\python.exe scripts\rename_package.py --check` and `.\.venv\Scripts\python.exe scripts\check_package_rename.py` (expect exit 0 for both).
    7. `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"`, then `.\.venv\Scripts\luim.exe --help` and `.\.venv\Scripts\ddi.exe --help` (expect the deprecation line on stderr).
    8. `.\.venv\Scripts\python.exe -m luim.branding.build_kit --out "$env:TEMP\luim-brandkit-out"`, then `.\.venv\Scripts\python.exe -m luim.branding.build_kit --check`. The owner reviews the files in `$env:TEMP\luim-brandkit-out` and copies any approved file into the repository by hand. Do not copy or delete files with a command.
    9. `.\.venv\Scripts\python.exe scripts\check_brand_literals.py`, `node scripts\check-menu-icons.mjs`, `node scripts\check-tailwind-legacy.mjs` and `.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py --check` (expect exit 0 for all).
    10. `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    11. `docker compose up -d postgres redis` (recreates the containers as `luim-postgres`/`luim-redis` on the same volumes), then `.\.venv\Scripts\python.exe -m alembic upgrade head` and `.\.venv\Scripts\python.exe -m pytest -m integration -q`.
    12. `Push-Location frontend`, `npm.cmd test`, `npx.cmd tsc --noEmit`, `npx.cmd vite build`, `npx.cmd playwright test e2e`, `Pop-Location`.
    13. `node scripts\check-built-origins.mjs frontend\dist` and `Get-ChildItem frontend\dist -Recurse -File | Select-String -SimpleMatch "cdn-cgi/challenge-platform"` (expect no output).
    14. Commit the renamed tree.
  - Ensure all tests pass, ask the user if questions arise. Wait for the user's results and fix any reported failure before marking this task complete.

## Notes

- All sub-tasks are required, test sub-tasks included. None carries the optional `*` marker.
- Related properties are grouped into one test sub-task to keep the list compact. Each property is still its own test, named after the design's Correctness Property.
- Implementation agents do not run commands. Every test run, font download, binary deletion, file move and the package rename happen at the checkpoints and need the user's results before work continues.
- Until the operator adds `design/luim/assets/logo.png` and generates the legacy fixtures, the Logo-dependent checks and `tests/rename/test_legacy_compat.py` fail on purpose and name the missing step. Every other test passes under the `ddi_ai/` layout.
- Module paths stay `ddi_ai.…` until task 13 step 5. After that, the commands use `luim.…`.
- Every `build_kit` run that writes files uses `--out` with a folder outside the repository, because the default root deletes untracked files in `assets/brand/`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["1.3"] },
    { "id": 3, "tasks": ["1.4", "1.5"] },
    { "id": 4, "tasks": ["1.6", "2.1"] },
    { "id": 5, "tasks": ["2.2", "2.3"] },
    { "id": 6, "tasks": ["2.4", "3.1"] },
    { "id": 7, "tasks": ["3.2", "5.2"] },
    { "id": 8, "tasks": ["3.3", "4.1", "5.3"] },
    { "id": 9, "tasks": ["4.2", "5.1"] },
    { "id": 10, "tasks": ["5.4"] },
    { "id": 11, "tasks": ["5.5", "5.6", "5.7"] },
    { "id": 12, "tasks": ["5.8"] },
    { "id": 13, "tasks": ["7.1", "7.3"] },
    { "id": 14, "tasks": ["7.2", "7.4"] },
    { "id": 15, "tasks": ["7.5", "7.6"] },
    { "id": 16, "tasks": ["7.8"] },
    { "id": 17, "tasks": ["7.7"] },
    { "id": 18, "tasks": ["7.9", "7.10"] },
    { "id": 19, "tasks": ["7.11"] },
    { "id": 20, "tasks": ["7.12", "7.13"] },
    { "id": 21, "tasks": ["7.14"] },
    { "id": 22, "tasks": ["7.15"] },
    { "id": 23, "tasks": ["9.1", "10.1", "10.2"] },
    { "id": 24, "tasks": ["9.2", "9.3", "10.3"] },
    { "id": 25, "tasks": ["9.4", "10.4"] },
    { "id": 26, "tasks": ["9.5", "10.5"] },
    { "id": 27, "tasks": ["10.6"] },
    { "id": 28, "tasks": ["10.7"] },
    { "id": 29, "tasks": ["10.8"] },
    { "id": 30, "tasks": ["12.1", "12.2", "12.3"] },
    { "id": 31, "tasks": ["12.4", "12.5"] },
    { "id": 32, "tasks": ["12.6"] },
    { "id": 33, "tasks": ["12.7"] },
    { "id": 34, "tasks": ["12.8"] },
    { "id": 35, "tasks": ["12.9"] }
  ]
}
```
