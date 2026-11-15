# DDI-Ai configuration

```
config/
  base.yaml            shared defaults, one top-level section per component
  profiles/dev.yaml    overlays (only the keys that differ)
  profiles/test.yaml
  profiles/prod.yaml
```

Sections: `app`, `database`, `redis`, `storage`, `llm`, `voice`, `video`, `sandbox`, `budget`, `modes`, `orchestrator`. Schemas and value ranges live in `ddi_ai/config/schema.py`. Unknown keys are rejected, so typos fail loudly.

Branding and learning records add three sections:

- `branding`: paths to the Default_Branding file (`config/branding/default.json`), the Allowed_Icon_Set (`config/branding/icon_set.json`), the shared sRGB table (`config/branding/srgb_linear.json`) and the font manifest (`assets/fonts/fonts.json`); `asset_root` (Default image paths resolve against it); `allowed_fonts`; Brand_Asset limits `asset_max_bytes` (1..10485760), `asset_max_px` (1..8192) and `asset_gc_min_age_minutes` (10..1440). Relative paths resolve against the repository root.
- `learning`: `write_rate_limit_per_minute` (1..600 per user), `search_max_results` (1..500), `search_max_query_chars` (1..1000).
- `research.user_agent_contact`: optional http(s) URL or email address for the research client User-Agent. When unset, `app.public_base_url` is used.

## Merge order (lowest to highest)

1. `base.yaml`
2. `profiles/<profile>.yaml`
3. Environment (`os.environ` beats `.env`):
   - flat variables: `DATABASE_URL`, `REDIS_URL`, `STORAGE_BACKEND`, `STORAGE_PATH`, `S3_ENDPOINT`, `S3_BUCKET`, `LOG_LEVEL`, `ENVIRONMENT`, plus the secrets below
   - nested overrides `DDI__SECTION__KEY=value`, which beat the flat ones. Example: `DDI__VOICE__QUALITY__MAX_WER=0.02`, `DDI__MODES__DEFAULT=plan-only`. Values are parsed as YAML scalars/lists (`true`, `0.9`, `[a, b]`).
4. Explicit `overrides` passed to `load_config()`

Dicts deep-merge; lists and scalars replace. Empty env values are ignored.

Profile: `DDI_PROFILE` (dev/test/prod), else `ENVIRONMENT` (`development`, `testing`, `production` also accepted), else `dev`.

## Secrets

Never in YAML (a `secrets:` section is rejected). Read from env / `.env` only, held as `SecretStr`: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ELEVENLABS_API_KEY`, `CARTESIA_API_KEY`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `SECRET_KEY`.

## Validation

```powershell
.\.venv\Scripts\python.exe -m ddi_ai.config.loader --validate            # all profiles, schema
.\.venv\Scripts\python.exe -m ddi_ai.config.loader --validate --strict   # also enforce prod-readiness
.\.venv\Scripts\python.exe -m ddi_ai.config.loader --show --profile dev  # merged config, secrets masked
```

`--validate` checks every profile against the schema and lists prod's strict (production-readiness) problems as warnings, so it passes on a dev machine without real prod secrets. `--strict` turns those warnings into failures. dev and test never run strict checks from the CLI. Strict checks: `SECRET_KEY` set, not the `change_me...` placeholder, at least 32 characters; `DATABASE_URL` not using the dev default password.

At runtime, loading the `prod` profile always enforces strict checks, so the app refuses to start in prod with dev secrets. Other profiles skip them.

## In code

```python
from ddi_ai.config.loader import get_config, load_config

cfg = get_config()                      # cached, real environment
cfg.voice.quality.min_speaker_similarity
load_config("test", env={}, overrides={"budget": {"per_run_ceiling_usd": 2}})
```

`ddi_ai.config.settings.get_settings()` still returns the flat `Settings` (`database_url`, `redis_url`, ...), now built from the loaded config (`settings.config` holds the full `AppConfig`).
