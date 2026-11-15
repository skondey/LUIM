"""Second API worker process for ``test_revocation_cross_worker`` (not a test module).

Serves the real app factory (:func:`ddi_ai.api.main.create_app` wrapped in
:func:`~ddi_ai.api.main.secure_asgi`, test profile) on ``127.0.0.1:<port>``. The
Access_Gate it builds reads Postgres (``DATABASE_URL``) and the shared Redis
revocation keys (``REDIS_URL``) and verifies access tokens signed with
``JWT_SECRET``; the parent test sets all three in the environment.

One probe route is added: ``GET`` :data:`PROBE_PATH` returns the caller's user id
when the Gate accepts the Bearer token and 401 when it does not.

Run: ``python tests/integration/_revocation_worker.py --port 8123``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from typing import Any

from fastapi import Depends

from ddi_ai.access.gate import require
from ddi_ai.access.model import Policy, Subject
from ddi_ai.api.main import create_app, secure_asgi
from ddi_ai.config.loader import load_config

PROBE_PATH = "/api/test-probe/subject"
# Signed in is all that matters here; e-mail, terms and MFA state are not under test.
PROBE_POLICY = Policy(allow_unverified=True, allow_terms_pending=True, allow_mfa_pending=True)


def _use_test_branding() -> None:
    """Point the app's branding startup checks at a generated tree, as tests/conftest.py does.

    This process runs outside pytest, so the suite fixture does not apply; without this the
    app would need the operator's real Logo and font downloads (task 6) to start.
    """
    import tempfile
    from pathlib import Path

    from ddi_ai.branding import defaults, fonts
    from tests.fixtures.branding.default_tree import write_default_branding_tree

    tree = write_default_branding_tree(Path(tempfile.mkdtemp(prefix="ddi-test-branding-")))
    paths = (tree.default_file, tree.asset_root)
    manifest = tree.font_manifest
    defaults.configured_paths = lambda _config_or_section: paths  # type: ignore[assignment]
    fonts.configured_manifest_path = lambda _config_or_section: manifest  # type: ignore[assignment,return-value]


def build_app() -> Any:
    config = load_config("test", overrides={"api": {"auth": {"disabled": False}}})
    _use_test_branding()
    app = create_app(config)

    @app.get(PROBE_PATH, include_in_schema=False)
    async def probe(subject: Subject = Depends(require(PROBE_POLICY))) -> dict[str, str | None]:
        return {"user_id": subject.user_id}

    return secure_asgi(app)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)

    import uvicorn

    if sys.platform == "win32":  # psycopg async needs a selector loop (see ddi_ai.api.main)
        from ddi_ai.utils.proactor import install_selector_event_loop_policy

        install_selector_event_loop_policy()
    # loop="none": uvicorn keeps the policy above. asyncio.run(loop_factory=...) would need
    # Python 3.12; the policy gives a selector loop on Windows and it is the default elsewhere.
    server = uvicorn.Server(
        uvicorn.Config(build_app(), host="127.0.0.1", port=args.port, loop="none", log_level="warning")
    )
    asyncio.run(server.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
