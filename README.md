<p align="center"><img src="design/luim/assets/Luim-moving-logo.gif" alt="Luim, LEARN • EXPLORE • MASTER" width="420"></p>

# Luim: Autonomous Course Creator

Luim turns a single program or subject name ("Docker", "Git", "Beekeeping") into a complete course series: researched curriculum, lesson scripts, real recorded demos, narrated videos, captions, quizzes and a learner package. It works for any subject, not only software.

- **Any subject**: research and SPEC adapt to software, theory and physical-skill topics (physical skills get safety review items).
- **Default branding**: thumbnails, title cards and video overlays use the brand kit (`discovery/brand_kit.json`), which is generated from the default branding file `config/branding/default.json`.
- **Real demos**: terminal demos run real commands in Docker sandboxes and browser demos are recorded with Playwright. A failed command is kept as it happened and flagged for review, never faked.
- **Consent-enforced voice**: narration uses a cloned lecturer voice only with a signed consent record and passed live verification. Without it, a profile stays `pending_verification` and nothing is cloned.

## Architecture

```mermaid
flowchart LR
    CLI["CLI (luim make / orchestrator)"] --> API
    Web["Web UI (frontend, Vite)"] --> API["FastAPI (luim.api.app)"]
    API --> ORCH["Orchestrator"]
    CLI --> ORCH
    subgraph ORCH_PHASES["Orchestrator phases"]
        U[UNDERSTAND] --> S[SCOPE CHECK] --> SP[SPEC] --> E["EXECUTE stages<br/>scripts / demos / narration / videos / assessments"] --> V[VERIFY] --> D[DELIVER]
    end
    ORCH --> ORCH_PHASES
    ORCH_PHASES --> AGENTS["Sub-agents<br/>researcher, curriculum architect, scriptwriter,<br/>demo engineer, voice, video producer, QA critic, translator"]
    AGENTS --> FS[("File storage<br/>storage/courses/&lt;slug&gt;/")]
    AGENTS --> PG[("Postgres + pgvector")]
    ORCH --> RD[("Redis<br/>checkpoints, Celery queue")]
    AGENTS --> SB["Docker sandboxes"]
    AGENTS --> FF["ffmpeg"]
```

SCOPE CHECK runs when its handler is registered (live runs); it resolves ambiguous names such as "Java" before research. Phase details and the artifact layout: [docs/COURSE_WORKFLOW.md](docs/COURSE_WORKFLOW.md).

## Quick start

Full Windows setup (Docker Desktop, Python 3.12, migrations, ffmpeg, Playwright, frontend): **[LOCAL_SETUP.md](LOCAL_SETUP.md)**.

```powershell
Copy-Item .env.example .env
docker compose up -d
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
alembic upgrade head
python -m luim.utils.healthcheck
```

## One-command run

`scripts/run_all.ps1` runs the free checks first (Docker + `docker compose up`, ffmpeg, venv, deps, migrations, fonts, unit + integration tests with the fake LLM) and only then starts the paid run. It stops at the first failure with a `FAIL:` line, prints the videos folder and the QA verdict (`Publish allowed` + `Blocking`), and logs to `storage/logs/run_all-<timestamp>.log`.

```powershell
# Resume an existing run from EXECUTE (the Docker run)
.\scripts\run_all.ps1 -RunId 22f60d39-749f-4200-8f0a-b23196292da4

# New course (auto mode, $5 cap by default)
.\scripts\run_all.ps1 -Program "Docker"

# Single-lesson trial with a $2 cap (partial runs are never published)
.\scripts\run_all.ps1 -Program "Docker" -Lessons s01e01 -CostCap 2
```

Other flags: `-SkipTests`, `-Mode review` (stops at the review gates for approval). `-CostCap` is the ceiling for the whole run including what it already spent; on resume it is applied via `LUIM__BUDGET__PER_RUN_CEILING_USD` because `luim resume` has no `--cost-cap`.

## Key commands

| Task | Command |
|---|---|
| Plan a course (CLI) | `luim make "Docker" --mode plan` |
| Orchestrator directly, free dry run | `python -m luim.orchestrator.agent --program "Git" --mode plan-only --research placeholder --state memory` |
| Orchestrator, live research (paid) | `python -m luim.orchestrator.agent --program "Docker" --mode plan-only` |
| API | `uvicorn luim.api.app:app --port 8000` (docs at http://127.0.0.1:8000/docs) |
| Frontend | `cd frontend; npm run dev` (http://localhost:5173, proxies `/api` to port 8000) |
| Frontend, port 8000 blocked | Run the API with `--port 18000`, then `cd frontend; $env:LUIM_API_PROXY_TARGET="http://127.0.0.1:18000"; npm run dev` (loopback hosts only) |
| Celery worker | `celery -A luim.workers.celery_app worker --loglevel=info --pool=solo` |

Endpoint reference: [docs/API.md](docs/API.md). Voice: [docs/VOICE_ENROLLMENT.md](docs/VOICE_ENROLLMENT.md).

## Configuration

Non-secret settings live in `config/base.yaml` plus `config/profiles/{dev,test,prod}.yaml` (see [config/README.md](config/README.md)). Secrets come only from `.env` / the environment. Keys (names only; see `.env.example`):

- LLM: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`
- Voice: `ELEVENLABS_API_KEY`, `CARTESIA_API_KEY`
- Research: `BRAVE_SEARCH_API_KEY`
- Images: `REPLICATE_API_TOKEN`
- Profile: `LUIM_PROFILE`, plus `LUIM__SECTION__KEY` overrides
- Database / cache: `POSTGRES_PASSWORD`, `DATABASE_URL`, `REDIS_URL`
- Storage: `STORAGE_BACKEND`, `STORAGE_PATH`, `S3_ENDPOINT`, `S3_BUCKET`
- Security: `SECRET_KEY`, `JWT_SECRET`, `LUIM_API_KEYS`, `LUIM_API_KEY_REQUIRED`, `LUIM_RATE_LIMIT_PER_MINUTE`
- App: `LOG_LEVEL`, `ENVIRONMENT`

## Testing

```powershell
pytest tests/unit -q                                  # offline unit + property tests
pytest tests/integration -m integration -v            # needs Docker services; skips if unreachable
pytest --cov --cov-report=term-missing                # coverage (pytest-cov, target 80%)
$env:LUIM_E2E = "1"; pytest tests/e2e -m e2e -v        # opt-in end-to-end, see tests/e2e/README.md
cd frontend; npm test                                 # frontend tests
```

## Deployment and operations

- [docs/DEPLOY_HOSTINGER.md](docs/DEPLOY_HOSTINGER.md): VPS deployment
- [docs/DEPLOY_CLOUD.md](docs/DEPLOY_CLOUD.md): cloud deployment
- [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md): overview
- [docs/RUNBOOK.md](docs/RUNBOOK.md), [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md), [docs/SECURITY.md](docs/SECURITY.md)
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md): common local problems

## Limitations and unverified items

- Live voice verification (random-phrase check) has no API endpoint yet, so web-enrolled voices stay `pending_verification` and are not cloned.
- Coverage target of 80% is configured but not enforced (`fail_under` commented out); the current figure has not been measured.
- `pytest-cov==6.0.0` is pinned but not yet verified against pytest 9 in this environment.
- The e2e suite is a scaffold: the UI test only checks that the login page renders.
- Live research, LLM scripting and voice cloning call paid services; costs are estimates from the cost tracker.
- Docker-topic demos need `sandbox.allow_dind: true` (privileged daemon container).
- Video rendering needs `ffmpeg` on PATH; without it the videos stage is skipped with a reason.

## One-command run

```powershell
# resume the existing Docker run
.\scripts\run_all.ps1 -RunId 22f60d39-749f-4200-8f0a-b23196292da4
# cheap single-lesson trial of a new course
.\scripts\run_all.ps1 -Program "Beekeeping" -Lessons s01e01 -CostCap 2
# full new course
.\scripts\run_all.ps1 -Program "Contract Law" -CostCap 15
```

If PowerShell blocks the script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.
