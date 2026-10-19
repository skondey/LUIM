# Troubleshooting

Production incidents and recovery steps: [RUNBOOK.md](RUNBOOK.md). Docker Compose setup problems: [LOCAL_SETUP.md section 6](../LOCAL_SETUP.md#6-troubleshooting-problems-we-actually-hit).

## Local issues

| Symptom | Cause | Fix |
|---|---|---|
| Postgres/Redis connection refused | Host ports are `15432` (Postgres) and `6380` (Redis), not the defaults | Check `DATABASE_URL` / `REDIS_URL` in `.env` match `.env.example` |
| Every DB/Redis call takes ~5 s | `localhost` resolves to IPv6 `::1` first; Docker listens on IPv4 only | Use `127.0.0.1` in all URLs |
| `Error 10061 ... 6380` / Redis not running, orchestrator fails at startup | Docker services stopped | `docker compose up -d`, then `docker compose ps`; or pass `--state memory` for a one-off run |
| `python` opens the Microsoft Store | Windows store alias, no venv active | Use `py -3.12`, or activate `.\.venv\Scripts\Activate.ps1` |
| PowerShell error `The '<' operator is reserved for future use` | A doc placeholder such as `<ID>` was pasted literally | Replace `<ID>` / `<RUN_ID>` / `<slug>` with the real value, no angle brackets |
| Activate script blocked | Execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Videos stage skipped "ffmpeg" | ffmpeg not on PATH | `winget install Gyan.FFmpeg`, then open a new terminal |
| Demos stage skipped "Docker" | Docker Desktop not running | Start Docker Desktop, wait until `docker version` shows **Server** |
| Browser demos / UI e2e test skipped | Playwright Chromium missing | `python -m playwright install chromium` |
| Frontend calls fail with 502/ECONNREFUSED | API not on port 8000 (Vite proxies `/api` to `127.0.0.1:8000`) | `python -m ddi_ai.api.main --profile dev` (serves on `127.0.0.1:8000`) |
| Windows: `POST /api/auth/register` (or any DB endpoint) returns 500; traceback ends in the SQLAlchemy pool connect, "Psycopg cannot use the 'ProactorEventLoop'" | Raw `uvicorn` uses the ProactorEventLoop on Windows; psycopg async needs a selector loop | Start the API with `python -m ddi_ai.api.main --profile dev`, not `uvicorn ...`; it runs on a SelectorEventLoop on Windows |
| `alembic upgrade head` fails | Postgres not up, or wrong `DATABASE_URL` | `docker compose ps`; current head revision is `0003` |
