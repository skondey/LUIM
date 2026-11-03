"""Measure Assistant first-token latency (paid-access task 25.7; Req 28.5).

Sends ``--messages`` (default 100) messages, one at a time, to
``POST /api/assistant/messages`` at ``--base-url`` and times each one from just
before the request is sent to the arrival of its first SSE ``token`` event.
Each message is the same short fixed prompt and starts a new conversation.

Excluded from the measurement (Req 28.5 counts only messages sent to the LLM
provider, and treats provider errors and no first token within 30 s as
outages):

* refusals before streaming (422, 429 rate limit or cost cap, 503 unavailable):
  the message never reached the provider;
* ``fallback`` before any token, no token within 30 s, or a transport error:
  provider outage.

Prints the count of measured and excluded messages and p50, p95 (nearest rank)
and max of the measured latencies. Exit status: 0 when p95 <= 3.0 s, 1 when
p95 > 3.0 s, 2 when no message could be measured. Fewer than 100 measured
messages is reported as a warning: rerun with a larger ``--messages`` so at
least 100 count.

The Assistant's per-user and per-IP rate limits and daily caps apply. Run
against an instance where they allow 100 messages, or slow down with
``--interval``.

Usage::

    python scripts/measure_assistant_latency.py --base-url http://127.0.0.1:8000
    python scripts/measure_assistant_latency.py --base-url https://staging.example.com --token <access token>
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
from collections import Counter
from collections.abc import Sequence

import httpx

MESSAGES_PATH = "/api/assistant/messages"
PROMPT = "What courses do you offer?"
P95_LIMIT_S = 3.0
OUTAGE_S = 30.0
DEFAULT_MESSAGES = 100


def first_token_latency(client: httpx.Client, url: str, headers: dict[str, str]) -> tuple[float | None, str]:
    """Seconds to the first ``token`` event, or ``(None, reason)`` when excluded."""
    start = time.perf_counter()
    try:
        with client.stream("POST", url, json={"message": PROMPT}, headers=headers) as resp:
            if resp.status_code != 200:
                return None, f"refused_{resp.status_code}"
            first: float | None = None
            event = ""
            for line in resp.iter_lines():
                now = time.perf_counter() - start
                if first is None and now > OUTAGE_S:
                    return None, "no_token_30s"
                if line.startswith("event:"):
                    event = line[len("event:") :].strip()
                elif line == "":
                    if event == "token" and first is None:
                        first = now
                    elif event == "fallback" and first is None:
                        return None, "fallback"
                    elif event in ("done", "fallback"):
                        break
                    event = ""
            if first is None:
                return None, "no_token"
            return first, "ok"
    except httpx.HTTPError as exc:
        return None, f"transport_{type(exc).__name__}"


def nearest_rank(sorted_values: Sequence[float], q: float) -> float:
    return sorted_values[max(0, math.ceil(q * len(sorted_values)) - 1)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", required=True, help="API origin, e.g. http://127.0.0.1:8000")
    parser.add_argument("--token", help="Bearer access token (default: anonymous)")
    parser.add_argument("--messages", type=int, default=DEFAULT_MESSAGES, help="messages to send (default 100)")
    parser.add_argument("--interval", type=float, default=0.0, help="seconds to wait between messages")
    args = parser.parse_args(argv)
    if args.messages < 1:
        parser.error("--messages must be at least 1")

    url = args.base_url.rstrip("/") + MESSAGES_PATH
    headers = {"Accept": "text/event-stream"}
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    latencies: list[float] = []
    excluded: Counter[str] = Counter()
    timeout = httpx.Timeout(connect=10.0, read=OUTAGE_S + 5.0, write=10.0, pool=10.0)
    with httpx.Client(timeout=timeout) as client:
        for i in range(args.messages):
            latency, reason = first_token_latency(client, url, headers)
            if latency is None:
                excluded[reason] += 1
            else:
                latencies.append(latency)
            if args.interval > 0 and i + 1 < args.messages:
                time.sleep(args.interval)

    print(f"sent {args.messages}, measured {len(latencies)}, excluded {sum(excluded.values())}")
    for reason, count in sorted(excluded.items()):
        print(f"  excluded {reason}: {count}")
    if not latencies:
        print("FAIL: no message produced a first token")
        return 2
    values = sorted(latencies)
    p95 = nearest_rank(values, 0.95)
    print(f"first token p50 {statistics.median(values):.3f} s, p95 {p95:.3f} s, max {values[-1]:.3f} s")
    if len(values) < DEFAULT_MESSAGES:
        print(f"WARNING: only {len(values)} measured messages; Req 28.5 needs at least {DEFAULT_MESSAGES}")
    if p95 > P95_LIMIT_S:
        print(f"FAIL: p95 {p95:.3f} s > {P95_LIMIT_S:.1f} s (Req 28.5)")
        return 1
    print(f"PASS: p95 {p95:.3f} s <= {P95_LIMIT_S:.1f} s (Req 28.5)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
