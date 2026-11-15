"""Access_Gate overhead load test (paid-access task 25.7; Req 28.3).

Req 28.3: the Access_Gate may add at most 50 ms to the 95th-percentile API
response time, measured as the difference between the p95 of authorised
requests with and without Gate checks, over at least 1,000 requests per
endpoint under the same load.

Each simulated user alternates, with equal weight, between:

* ``gated``: ``GET /api/access/check?route=/courses`` with the Bearer token
  from ``LUIM_PERF_TOKEN`` (the deprecated ``DDI_PERF_TOKEN`` also works); it
  exercises token verification, Subject load and the full ``decide`` path.
  Anything other than ``200`` with ``{"allow": true}`` is counted as a failure,
  so the token must belong to a user who may open
  ``/courses``.
* ``baseline``: ``GET /health``, a public route that skips the Gate checks.

Both endpoints share the same users, wait times and server, so they see the
same load.

Run (the target's global rate limit must allow the load, e.g. set
``LUIM_RATE_LIMIT_PER_MINUTE=1000000`` on the perf instance, or ``gated``
requests fail with 429)::

    set LUIM_PERF_TOKEN=<access token>           # PowerShell: $env:LUIM_PERF_TOKEN = "..."
    locust -f tests/perf/locustfile.py --headless -u 50 -r 10 --run-time 5m \
        --host http://127.0.0.1:8000 --csv perf/gate

Computing the overhead: take the ``95%`` column of ``perf/gate_stats.csv``
for the ``gated`` and ``baseline`` rows (milliseconds) and subtract::

    overhead_ms = p95(gated) - p95(baseline)

Req 28.3 passes when ``overhead_ms <= 50`` and both rows show at least 1,000
requests. Failed requests must be zero, or the run is not a measurement of
authorised requests. When Locust exits, this file prints the same calculation
and sets exit code 1 if the overhead exceeds 50 ms, an endpoint has fewer than
1,000 requests, or any request failed.
"""

from __future__ import annotations

import logging
import os
import sys

from locust import HttpUser, between, events, task
from locust.runners import WorkerRunner

from ddi_ai.config.env_names import read

logger = logging.getLogger(__name__)

TOKEN_ENV = "LUIM_PERF_TOKEN"  # read through env_names.read, which also accepts DDI_PERF_TOKEN
GATED_NAME = "gated"
BASELINE_NAME = "baseline"
GATED_PATH = "/api/access/check?route=/courses"
BASELINE_PATH = "/health"
MAX_OVERHEAD_MS = 50.0
MIN_REQUESTS = 1_000


def _token() -> str:
    return (read(os.environ, "PERF_TOKEN") or "").strip()


@events.init.add_listener
def _require_token(environment, **_kwargs) -> None:  # noqa: ANN001 - Locust hook signature
    if not _token():
        sys.exit(f"{TOKEN_ENV} is not set: export a Bearer access token for a user allowed to open /courses")


class GateUser(HttpUser):
    wait_time = between(0.05, 0.2)

    def on_start(self) -> None:
        self.auth_headers = {"Authorization": f"Bearer {_token()}"}

    @task
    def gated(self) -> None:
        with self.client.get(GATED_PATH, headers=self.auth_headers, name=GATED_NAME, catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"status {resp.status_code}")
                return
            try:
                allowed = resp.json().get("allow") is True
            except ValueError:
                allowed = False
            if allowed:
                resp.success()
            else:
                resp.failure(f"not authorised: {resp.text[:200]}")

    @task
    def baseline(self) -> None:
        with self.client.get(BASELINE_PATH, name=BASELINE_NAME, catch_response=True) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"status {resp.status_code}")


@events.quitting.add_listener
def _report_overhead(environment, **_kwargs) -> None:  # noqa: ANN001 - Locust hook signature
    if isinstance(environment.runner, WorkerRunner):
        return  # the master (or local runner) holds the aggregated stats
    gated = environment.stats.get(GATED_NAME, "GET")
    baseline = environment.stats.get(BASELINE_NAME, "GET")
    problems: list[str] = []
    for entry in (gated, baseline):
        if entry.num_requests < MIN_REQUESTS:
            problems.append(f"{entry.name}: {entry.num_requests} requests (< {MIN_REQUESTS})")
        if entry.num_failures:
            problems.append(f"{entry.name}: {entry.num_failures} failed requests")
    p95_gated = gated.get_response_time_percentile(0.95) or 0.0
    p95_base = baseline.get_response_time_percentile(0.95) or 0.0
    overhead = p95_gated - p95_base
    print(
        f"Access_Gate overhead (Req 28.3): p95 gated {p95_gated:.0f} ms ({gated.num_requests} req), "
        f"p95 baseline {p95_base:.0f} ms ({baseline.num_requests} req), overhead {overhead:.0f} ms "
        f"(limit {MAX_OVERHEAD_MS:.0f} ms)"
    )
    if overhead > MAX_OVERHEAD_MS:
        problems.append(f"overhead {overhead:.0f} ms > {MAX_OVERHEAD_MS:.0f} ms")
    if problems:
        print("FAIL: " + "; ".join(problems))
        environment.process_exit_code = 1
    else:
        print("PASS")
