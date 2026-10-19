#!/bin/sh
# Reference solution (python): must pass validators/python.sh.
set -e
cat > /workspace/word_count.py <<'PY'
"""Count how often each word appears in a text."""

from collections import Counter


def word_count(text: str) -> dict[str, int]:
    """Return ``{word: count}``. Words are lowercase; ``. , ! ?`` are ignored."""
    words = (w.strip(".,!?") for w in text.lower().split())
    return dict(Counter(w for w in words if w))
PY
