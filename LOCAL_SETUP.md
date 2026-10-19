# DDI-Ai Local Setup on Windows (Docker Desktop)

This guide covers running DDI-Ai on your own Windows PC: the infrastructure we already set up (Postgres + Redis), how to check it, and the steps to run the agent once its code exists.

Status legend:
- **Done**: set up and verified on this machine
- **Planned**: depends on agent code that hasn't been written yet. Commands follow the plan in `.kiro/specs/ddi-ai-autonomous-course-creator/tasks.md` and will be updated as the code lands.

---

## 1. What runs where

| Piece | Runs in | Host port | Job |
|---|---|---|---|
| Postgres 16 + pgvector (`ddi-ai-postgres`) | Docker | `127.0.0.1:15432` | Permanent data: courses, lessons, voice profiles, consent records, run history. pgvector powers meaning-based search for the AI tutor |
| Redis 7 (`ddi-ai-redis`) | Docker | `127.0.0.1:6380` | Short-term memory: job queue, run checkpoints (resume after crash), caching |
| `./storage/` folder | Your disk | n/a | Large files: MP4s, audio, thumbnails (`STORAGE_BACKEND=local`) |
| DDI-Ai API + agent (Planned) | Python on Windows | `localhost:8080` | Orchestrator, sub-agents, voice, video, sandboxes |

Why the unusual ports: on this PC, 5432 and 6379 were already taken by another Postgres and Redis, and Windows reserves 5433. Inside Docker the services still use their normal ports (5432, 6379). Only the host-side port changed.

Both ports are bound to `127.0.0.1`, so only this PC can reach them.

---

## 2. Prerequisites

| Tool | Check | Status |
|---|---|---|
| Docker Desktop 4.x | `docker version` shows both **Client** and **Server** | Done (Docker 29.8.2) |
| Node.js 20+ | `node --version` | Done (v20.11.0) |
| Python 3.11+ | `py -3.12 --version` | Done (3.12.1). Use `py -3.12`; plain `python` opens the Microsoft Store alias until a venv is active |
| Git | `git --version` | Needed later for commits |

If `docker version` shows only **Client**, Docker Desktop isn't running. Start it from the Start menu and wait until the whale icon stops animating.

---

## 3. Infrastructure setup (Done)

All commands run in PowerShell from the project folder:

```powershell
cd C:\Users\skond\WorkSpace\DDI-Agent-Ai
```

### Step 1: Create your `.env`

```powershell
Copy-Item .env.example .env
notepad .env
```

- Docker Compose reads `.env` automatically.
- If you change `POSTGRES_PASSWORD`, change the password inside `DATABASE_URL` to match.
- Set the password **before the first start**. Postgres only reads it when it creates the database. To change it later you have to wipe the volume (see section 6).
- Never commit `.env`. It holds your API keys.

### Step 2: Start the services

```powershell
docker compose up -d
```

`-d` runs them in the background. The first run downloads the images (`pgvector/pgvector:pg16`, `redis:7-alpine`).

### Step 3: Check health

```powershell
docker compose ps
```

Expected:

```
NAME              STATUS                 PORTS
ddi-ai-postgres   Up ... (healthy)       127.0.0.1:15432->5432/tcp
ddi-ai-redis      Up ... (healthy)       127.0.0.1:6380->6379/tcp
```

`health: starting` for the first ~10 seconds is normal.

### Step 4: Test Redis

```powershell
docker exec ddi-ai-redis redis-cli ping
```

Expected: `PONG`

### Step 5: Enable pgvector (one time)

```powershell
docker exec ddi-ai-postgres psql -U ddi_ai -d ddi_ai -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

Expected: `CREATE EXTENSION` (or a notice that it already exists). This has already been run on this machine. The database migrations will also do it later (Planned), so a fresh setup won't need this step by hand.

### Step 6: Look inside Postgres

```powershell
docker exec -it ddi-ai-postgres psql -U ddi_ai -d ddi_ai
```

At the `ddi_ai=#` prompt, type **one command per line, nothing after it**:

```
\dx
```
Lists extensions. You should see `vector` (0.8.7) and `plpgsql`.

```
\dt
```
Lists tables. `Did not find any relations` is expected until the app creates its tables.

```
\q
```
Quits back to PowerShell.

psql tips:
- Don't put comments after a backslash command. psql treats extra words as arguments.
- `ddi_ai=#` means ready. `ddi_ai-#` means a query is half-typed. Press **Ctrl+C** to cancel it.
- SQL statements end with `;`. Backslash commands don't.
- `docker ...` commands only work at the `PS C:\...>` prompt, not inside psql.

---

## 4. Everyday commands

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Status | `docker compose ps` |
| Logs (Postgres) | `docker compose logs postgres` |
| Follow logs live (Redis) | `docker compose logs -f redis` (Ctrl+C stops following; the container keeps running) |
| Pause (keep data) | `docker compose stop` |
| Resume | `docker compose start` |
| Remove containers (keep data) | `docker compose down` |
| Restart one service | `docker compose restart postgres` |

`docker run docker-compose.yml` is **not** a valid command. Always use `docker compose ...`.

---

## 5. Connection details for the app

These are already in `.env.example`:

```
DATABASE_URL=postgresql://ddi_ai:<POSTGRES_PASSWORD>@127.0.0.1:15432/ddi_ai
REDIS_URL=redis://127.0.0.1:6380/0
STORAGE_BACKEND=local
STORAGE_PATH=./storage
```

Use `127.0.0.1`, not `localhost`. Windows tries IPv6 `::1` first, Docker only listens on IPv4 here, and each connection then waits ~5 s before falling back. If your `.env` still says `localhost`, change it.

You can also connect with a desktop tool like DBeaver or pgAdmin: host `127.0.0.1`, port `15432`, database `ddi_ai`, user `ddi_ai`.

### Configuration

Non-secret settings live in `config/base.yaml` with per-profile overlays in `config/profiles/{dev,test,prod}.yaml`. Secrets (API keys, `SECRET_KEY`) come only from `.env` / environment. Pick the profile with `DDI_PROFILE` (default `dev`); override any YAML key with `DDI__SECTION__KEY=value`. Details in `config/README.md`.

```powershell
.\.venv\Scripts\python.exe -m ddi_ai.config.loader --validate           # all profiles
.\.venv\Scripts\python.exe -m ddi_ai.config.loader --show --profile dev # secrets masked
```

Prod strict checks (real `SECRET_KEY`, non-default DB password) show as warnings here; `--strict` enforces them, and loading the prod profile at runtime always does.

---

## 6. Troubleshooting (problems we actually hit)

| Error | Cause | Fix |
|---|---|---|
| `no configuration file provided: not found` | No `docker-compose.yml` in the current folder | `cd` into the project folder |
| `failed to connect to the docker API ... dockerDesktopLinuxEngine` or `500 Internal Server Error ... _ping` | Docker Desktop isn't running or is still starting | Start Docker Desktop, wait, check `docker version` shows **Server** |
| `pull access denied for minio/minio` | The MinIO image isn't available on Docker Hub without login | MinIO removed. Files use `./storage` on disk |
| `the attribute version is obsolete` | Old `version:` line in the compose file | Removed |
| `bind: Only one usage of each socket address` on 5432 / 6379 | Another Postgres/Redis already uses that port | Host ports moved to 15432 / 6380 |
| `bind: An attempt was made to access a socket in a way forbidden` on 5433 | Windows (Hyper-V/WSL) reserved that port | Moved to 15432. To see reserved ranges: `netsh interface ipv4 show excludedportrange protocol=tcp` |
| Container shows `Created` but not `Up` | An earlier error aborted startup | Run `docker compose up -d` again |

To find what owns a port:

```powershell
Get-NetTCPConnection -LocalPort 5432 -State Listen | Select-Object LocalAddress, LocalPort, OwningProcess
Get-Process -Id <OwningProcess>
```

### Full reset (deletes all data)

```powershell
docker compose down -v
docker compose up -d
```

`-v` deletes the `postgres_data` and `redis_data` volumes. All courses, voice profiles, and run history are gone. Only do this on purpose, for example to change the Postgres password.

---

## 7. Running the agent (Planned, after the code is written)

These steps depend on code from tasks 1.1-5 and 27-28 in `tasks.md`. Commands may change as it's built; this file will be updated to match.

### Step 1: Infrastructure up

```powershell
docker compose up -d
docker compose ps        # both healthy
```

### Step 2: Python virtual environment (one time)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
# optional: local voice preprocessing / XTTS (large download)
pip install -r requirements-voice.txt
# required after requirements-voice.txt: resemblyzer pulls the old `webrtcvad` package,
# which overwrites the webrtcvad-wheels module and fails with
# "No module named 'pkg_resources'" (setuptools 84+). Restore the wheel build:
.\.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps webrtcvad-wheels==2.0.14
```

Brand fonts (optional, one time): `.\scripts\fetch_fonts.ps1` downloads Fraunces and Inter (OFL) into `assets/fonts/`; without them slides fall back to Georgia / Segoe UI.

Extra tools (one time):

```powershell
winget install Gyan.FFmpeg              # video rendering; open a new terminal so ffmpeg is on PATH
ffmpeg -version
python -m playwright install chromium   # browser demos and the UI e2e test
cd frontend; npm install; cd ..         # web UI dependencies
```

If PowerShell blocks the activate script:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Your prompt shows `(.venv)` when active. Inside the venv, plain `python` and `pip` point to the venv's Python 3.12. Run `.\.venv\Scripts\Activate.ps1` again in every new terminal.

### Step 3: Add API keys to `.env`

At minimum:
- `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`) for planning and scripts
- `ELEVENLABS_API_KEY` (or `CARTESIA_API_KEY`) for voice cloning and narration
- `BRAVE_SEARCH_API_KEY` for web research (free key at https://api-dashboard.search.brave.com; without it DuckDuckGo is used and is often blocked)

These are paid services. The cost tracker will show an estimate before any run.

### Step 4: Create the database tables

The migrations live in `migrations/` (current head revision `0003`). They read `DATABASE_URL` from `.env`. Run this again after every pull that adds a revision.

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

(or plain `alembic upgrade head` with the venv active). Check it with:

```powershell
docker exec ddi-ai-postgres psql -U ddi_ai -d ddi_ai -c "\dt"
```

You should see `courses`, `voice_profiles`, `generation_runs`, `documents`, and `alembic_version`.

### Step 5: Start the API

```powershell
uvicorn ddi_ai.api.app:app --host 127.0.0.1 --port 8000 --reload
```

Port 8000 is what the frontend dev server proxies `/api` to. Check it:

```powershell
curl.exe http://127.0.0.1:8000/health
```

API docs at http://127.0.0.1:8000/docs

Web UI (third terminal):

```powershell
cd frontend
npm run dev     # http://localhost:5173
```

### Step 6: Start background workers (second terminal)

```powershell
.\.venv\Scripts\Activate.ps1
celery -A ddi_ai.workers.celery_app worker --loglevel=info --pool=solo
```

`--pool=solo` is needed on Windows. Workers pull jobs from Redis (`redis.url`, default `127.0.0.1:6380`); today that is one lesson-script task per lesson (`scripts.executor: celery`). Without Redis or a running worker the orchestrator writes scripts in-process instead (`scripts.fallback_to_local`).

### Step 7: First run (plan only, cheap)

```powershell
ddi make "Docker" --mode plan
```

This should produce the curriculum outline and spec without rendering anything.

Today (task 6.3) the orchestrator CLI does real research in the UNDERSTAND phase:

```powershell
python -m ddi_ai.orchestrator.agent --program "Docker" --mode plan-only
```

It needs `ANTHROPIC_API_KEY` and `BRAVE_SEARCH_API_KEY` in `.env` and Redis running (or add `--state memory`), and costs about $0.10. `--max-pages N` (default 8) limits the pages read. The topic map, sources and cost are stored in the run state (`--json` prints them). Later phases are still placeholders. For a free dry run with no network calls, add `--research placeholder`.

### Step 8: Full run

With your own cloned voice: enroll it in Voice Studio first (consent and live verification required), then:

```powershell
ddi make "Docker" --mode review --voice-profile <id>
```

Replace `<id>` with the real profile id (no angle brackets; PowerShell rejects `<`).

Without a voice profile, lessons are narrated with a premade ElevenLabs **stock voice** (no consent needed: it is not a cloned likeness). Set up once:

1. `ELEVENLABS_API_KEY=...` in `.env`.
2. A premade voice id (ElevenLabs app: Voices -> Default voices) in `config/base.yaml` under `voice.stock_voice.voice_id`, or in `.env` as `DDI__VOICE__STOCK_VOICE__VOICE_ID=<id>`.
3. The `dev` profile uses the offline `fake` voice engine (a test tone). For real speech set `DDI__VOICE__ENGINE_PROVIDER=elevenlabs`.
4. Optional: `voice.stock_voice.usd_per_1k_chars` with your ElevenLabs rate, so narration counts against the run's cost cap.

```powershell
ddi make "Docker" --mode review
```

Narration skips and stage skips (no ffmpeg, no Docker, missing key) are printed on the console as warnings, as well as stored in the run log. Voice details: `docs/VOICE_ENROLLMENT.md`. More problems and fixes: `docs/TROUBLESHOOTING.md`.

Output goes to `./storage/courses/<course-id>/`.

### Free voice (Piper)

The dev profile narrates with Piper, a free offline TTS (stock voice, no cloning). Install it with `.\.venv\Scripts\python.exe -m pip install "piper-tts>=1.3,<2"` (1.2.x has no Windows wheels; floor not yet verified here).
The first narration downloads the voice model (~60 MB, `en_US-lessac-medium`) to `storage/models/piper`. Change it under `voice.piper` in `config/base.yaml`.
Without piper-tts installed, runs log a warning and use the offline test tone instead.
Before commercial use, check the voice's licence on its model card at huggingface.co/rhasspy/piper-voices.

### Demo capture (screen-capture lessons)

Terminal demos run real commands in a Docker sandbox (Docker Desktop must be running). Browser demos need Playwright and its Chromium build (one time):

```powershell
pip install playwright==1.64.0
python -m playwright install chromium
python -m ddi_ai.agents.demo_engineer --slug docker --lesson s01e01 --allow-domain hub.docker.com
```

Files land in `./storage/courses/<slug>/demos/<lesson_id>/` (`terminal.cast`, `browser.webm`, `screenshots/`, `shotlist.json`). A failed command is kept as it happened and the shot list says `review_required: true`. Docker-topic demos need `sandbox.allow_dind: true` (privileged daemon container; see `ddi_ai/sandbox/manager.py`). Commands that download images also need `sandbox.network_enabled: true` and egress in the lesson's sandbox spec.

Docker-in-Docker on this PC: the `dev` profile (`config/profiles/dev.yaml`) sets `sandbox.allow_dind: true`, so Docker-course demos record against Docker Desktop. The privileged daemon stays inside Docker Desktop's VM. `test` and `prod` keep it off. The first Docker demo pulls `docker:27-dind` and `registry:2` (a few hundred MB), so the first run is slow. A sandbox is only handed out once the inner daemon answers `docker version` (up to `sandbox.dind_ready_timeout_seconds`, default 30). The sandbox network is internal by default, so lessons that run `docker pull` / `docker run <image>` inside the sandbox need `DDI__SANDBOX__NETWORK_ENABLED=true` plus egress in the lesson's spec.

---

## 8. Shutting down

```powershell
# Ctrl+C in the API and worker terminals, then:
docker compose stop
```

Data stays in the Docker volumes until you run `docker compose down -v`.
