"""Manual smoke test: make ONE tiny real LLM call and print model, tokens, and cost.

Usage (PowerShell)::

    .\\.venv\\Scripts\\python.exe -m ddi_ai.llm.smoke --provider anthropic
    .\\.venv\\Scripts\\python.exe -m ddi_ai.llm.smoke --provider openai --model gpt-4.1-mini
    .\\.venv\\Scripts\\python.exe -m ddi_ai.llm.smoke --provider azure --model <deployment-name>

Reads keys from env / .env (ANTHROPIC_API_KEY, OPENAI_API_KEY, AZURE_API_KEY +
AZURE_API_BASE). Costs a fraction of a cent. Exits non-zero with a clear message
if the key is missing or the call fails.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from ddi_ai.config.loader import ConfigError, load_config
from ddi_ai.config.schema import ModelRoute
from ddi_ai.llm.client import PROVIDER_KEYS, LLMClient
from ddi_ai.llm.errors import LLMConfigError, LLMError

# Last-resort fallback only; the loaded config (llm.default_model / router) wins.
DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5", "openai": "gpt-4.1-mini"}


def _default_model(config, provider: str) -> str | None:
    """Model for ``provider``: config default model, else first router route, else DEFAULT_MODELS."""
    if config.llm.default_provider == provider and config.llm.default_model:
        return config.llm.default_model
    for route in config.llm.router.values():
        if route.provider == provider:
            return route.model
    return DEFAULT_MODELS.get(provider)


async def _run(client: LLMClient, route: ModelRoute):
    return await client.complete(
        [{"role": "user", "content": "Reply with the word OK"}], route=route, max_tokens=10, temperature=0
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ddi_ai.llm.smoke", description=__doc__.splitlines()[0])
    parser.add_argument("--provider", choices=sorted(PROVIDER_KEYS), default="anthropic")
    parser.add_argument("--model", help="model name (Azure: deployment name). Defaults from config.")
    parser.add_argument("--profile", help="config profile (default: from env, else dev)")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.profile, strict=False)
    except ConfigError as exc:
        print(f"[FAIL] could not load config: {exc}")
        return 2

    model = args.model or _default_model(config, args.provider)
    if not model:
        print(f"[FAIL] no model known for provider {args.provider!r}; pass --model")
        return 2

    route = ModelRoute(provider=args.provider, model=model)
    client = LLMClient(config)
    try:
        response = asyncio.run(_run(client, route))
    except LLMConfigError as exc:
        print(f"[FAIL] {exc}")
        return 2
    except LLMError as exc:
        print(f"[FAIL] call failed: {exc}")
        return 1

    cost_note = "" if response.cost_known else " (no exact price for this model; conservative estimate)"
    print(f"[OK]   provider : {response.provider}")
    print(f"       model    : {response.model}")
    print(f"       reply    : {response.text.strip()!r}")
    print(f"       tokens   : {response.prompt_tokens} prompt + {response.completion_tokens} completion")
    print(f"       cost     : ${response.cost_usd:.6f}{cost_note}")
    print(f"       latency  : {response.latency_s:.2f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
