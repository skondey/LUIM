"""Property 74: Message length gate (task 14.8).

For any message string and configured maximum, :func:`check_message` accepts the
message if and only if ``1 <= len(message.strip()) <= max``. An accepted check
carries the stripped message as its text and counts toward limits; a rejected
check names the reason, carries no text for the LLM and does not count toward
rate limits or cost caps.

**Validates: Requirements 26.5**
"""

# Feature: paid-access-security-and-assistant, Property 74: Message length gate

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assistant.guard import MESSAGE_EMPTY, MESSAGE_TOO_LONG, check_message

WHITESPACE = " \t\n\r\x0b\x0c\u00a0\u2003\u3000"

padding = st.text(alphabet=WHITESPACE, max_size=5)
core = st.text(max_size=60)
# Messages around the boundaries: optional whitespace padding around arbitrary text.
messages = st.one_of(
    st.text(max_size=80),
    st.builds(lambda pre, body, post: pre + body + post, padding, core, padding),
    padding,
)


@settings(max_examples=200, deadline=None)
@given(message=messages, max_chars=st.integers(min_value=1, max_value=70))
def test_message_length_gate(message: str, max_chars: int):
    check = check_message(message, max_chars)
    stripped = message.strip()

    assert check.ok == (1 <= len(stripped) <= max_chars)
    assert check.max_chars == max_chars
    assert check.counts_toward_limits == check.ok
    if check.ok:
        assert check.text == stripped
        assert check.length == len(stripped)
        assert check.reason is None and check.error_body() is None
    else:
        assert check.text == ""
        assert check.reason == (MESSAGE_EMPTY if not stripped else MESSAGE_TOO_LONG)
        body = check.error_body()
        assert body is not None and body["error"] == check.reason
