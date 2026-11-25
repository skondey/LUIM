# End-to-end tests

Opt-in. Without `LUIM_E2E=1` every test here is skipped (marker `e2e`).

| Test | Needs |
|---|---|
| `test_cli_plan_only.py` | Nothing external. Runs `python -m luim.orchestrator.agent --program "Git" --mode plan-only --research placeholder --state memory` |
| `test_api_flow.py` | Nothing external. Production app (`build_app`) via TestClient, in-memory stores, offline fake launcher |
| `test_ui_playwright.py` | Frontend dev server on http://localhost:5173 and Playwright Chromium. Skips if either is missing |

## Run (PowerShell, venv active)

```powershell
$env:LUIM_E2E = "1"
pytest tests/e2e -m e2e -v
Remove-Item Env:LUIM_E2E
```

For the UI test, start the frontend first in another terminal:

```powershell
cd frontend
npm run dev
```

and install the browser once: `python -m playwright install chromium`.
Point at another URL with `$env:LUIM_E2E_UI_URL = "http://127.0.0.1:4173"`.
