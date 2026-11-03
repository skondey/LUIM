"""Property 26: Label grounding (task 17.17).

Exercises :mod:`ddi_ai.visuals.labels`.

Checked guarantees (Req 31.10, 31.11):

* any contiguous slice of a source, with its letters re-cased and
  punctuation/whitespace inserted anywhere, matches that source;
* ``label_matches`` is true iff ``normalise(label)`` is a contiguous substring
  of ``normalise(s)`` for some source ``s``; on printable ASCII ``normalise``
  agrees with an independent oracle (lower-case, drop whitespace and the ASCII
  punctuation characters, keep the symbols ``$+<=>^`|~``);
* a label containing a character absent from every source never matches;
* ``normalise`` is idempotent and ``normalise(a + b) == normalise(a) + normalise(b)``;
* ``check_labels`` reports exactly the non-matching sites, in site order, with
  the Visual id, beat id and clock time of each;
* ``format_timestamp`` agrees with an exact-fraction ``mm:ss.s`` oracle for
  every finite ``t >= 0``.

Re-casing uses Latin letters whose upper/lower forms fold to the same text;
for arbitrary Unicode (e.g. dotless ``ı``) re-casing is not fold-preserving,
which is outside this property.
"""

from __future__ import annotations

import math
import re
import string
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.labels import (
    LabelMismatch,
    LabelSite,
    check_labels,
    format_timestamp,
    label_matches,
    normalise,
)

ASCII_SYMBOLS = "$+<=>^`|~"  # category S*: kept by normalise
ASCII_PUNCT = frozenset(string.punctuation) - frozenset(ASCII_SYMBOLS)  # category P*: dropped
RECASE_ALPHABET = string.ascii_letters + string.digits + ASCII_SYMBOLS + "éüßøåñÉÜØÅÑ"
FILLER = " \t\n\r.,;:!?-_()[]{}'\"/\\@#%&*\u00a0\u2014\u2019\u3000"  # punctuation / whitespace only


def ascii_oracle(text: str) -> str:
    return "".join(c.lower() for c in text if not c.isspace() and c not in ASCII_PUNCT)


def recase(text: str, modes: list[int]) -> str:
    out = []
    for ch, mode in zip(text, modes, strict=False):
        out.append(ch.upper() if mode == 1 else ch.lower() if mode == 2 else ch.swapcase() if mode == 3 else ch)
    return "".join(out) + text[len(modes) :]


# ---------------------------------------------------------------- strategies

recase_text = st.text(alphabet=RECASE_ALPHABET + FILLER, max_size=40)
ascii_text = st.text(alphabet=string.printable, max_size=30)
any_text = st.text(max_size=30)


@st.composite
def sliced_label(draw: st.DrawFn) -> tuple[list[str], int, str]:
    """Sources, the index of the source sliced, and a re-cased, padded slice of it."""
    sources = draw(st.lists(recase_text, min_size=1, max_size=4))
    k = draw(st.integers(0, len(sources) - 1))
    src = sources[k]
    i = draw(st.integers(0, len(src)))
    j = draw(st.integers(i, len(src)))
    piece = src[i:j]
    piece = recase(piece, draw(st.lists(st.integers(0, 3), min_size=len(piece), max_size=len(piece))))
    fillers = draw(st.lists(st.text(alphabet=FILLER, max_size=3), min_size=len(piece) + 1, max_size=len(piece) + 1))
    label = fillers[0] + "".join(ch + f for ch, f in zip(piece, fillers[1:], strict=True))
    return sources, k, label


@st.composite
def label_and_sources(draw: st.DrawFn) -> tuple[str, list[str]]:
    """ASCII sources and a label that is either cut from one of them or arbitrary."""
    sources = draw(st.lists(ascii_text, max_size=4))
    if sources and draw(st.booleans()):
        src = draw(st.sampled_from(sources))
        i = draw(st.integers(0, len(src)))
        j = draw(st.integers(i, len(src)))
        return src[i:j], sources
    return draw(st.text(alphabet=string.printable, max_size=6)), sources


site_st = st.builds(
    LabelSite,
    text=st.one_of(st.sampled_from(["Docker", "image", "Kubernetes", "C++", "run it", "...", ""]), ascii_text),
    kind=st.sampled_from(["title", "category", "element", "connection"]),
    ref=st.one_of(st.none(), st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=5)),
    beat_id=st.one_of(st.none(), st.sampled_from(["s1.b1", "s1.b2", "s2.b1"])),
    word_index=st.one_of(st.none(), st.integers(0, 40)),
)


# ---------------------------------------------------------------- properties


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(case=sliced_label(), others=st.lists(any_text, max_size=3))
def test_slice_of_source_always_matches(case: tuple[list[str], int, str], others: list[str]) -> None:
    """**Validates: Requirements 31.10, 31.11**"""
    sources, k, label = case
    assert normalise(label) in normalise(sources[k])
    assert label_matches(label, [*others, *sources])
    assert label_matches(label, [sources[k]])


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(sources=st.lists(any_text, min_size=1, max_size=3), data=st.data())
def test_unicode_slice_matches(sources: list[str], data: st.DataObject) -> None:
    """**Validates: Requirements 31.10, 31.11**"""
    src = data.draw(st.sampled_from(sources))
    i = data.draw(st.integers(0, len(src)))
    j = data.draw(st.integers(i, len(src)))
    assert label_matches(src[i:j], sources)


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(case=label_and_sources())
def test_label_matches_equals_substring_oracle(case: tuple[str, list[str]]) -> None:
    """**Validates: Requirements 31.10, 31.11**"""
    label, sources = case
    assert normalise(label) == ascii_oracle(label)
    for s in sources:
        assert normalise(s) == ascii_oracle(s)
    expected = any(ascii_oracle(label) in ascii_oracle(s) for s in sources)
    assert label_matches(label, sources) is expected
    assert label_matches(label, sources) is any(normalise(label) in normalise(s) for s in sources)


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(label=any_text, sources=st.lists(any_text, max_size=4))
def test_label_matches_equals_normalised_oracle_unicode(label: str, sources: list[str]) -> None:
    """**Validates: Requirements 31.10, 31.11**"""
    assert label_matches(label, sources) is any(normalise(label) in normalise(s) for s in sources)
    assert label_matches(label, iter(sources)) is label_matches(label, sources)


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(
    sources=st.lists(st.text(alphabet=string.printable.replace("z", "").replace("Z", ""), max_size=30), max_size=4),
    prefix=ascii_text,
    suffix=ascii_text,
)
def test_label_with_absent_token_never_matches(sources: list[str], prefix: str, suffix: str) -> None:
    """**Validates: Requirements 31.10, 31.11**"""
    assert not label_matches(prefix + "z" + suffix, sources)
    assert not label_matches(prefix + "Z" + suffix, sources)


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(a=any_text, b=any_text)
def test_normalise_idempotent_and_homomorphic(a: str, b: str) -> None:
    """**Validates: Requirements 31.11**"""
    assert normalise(normalise(a)) == normalise(a)
    assert normalise(a + b) == normalise(a) + normalise(b)


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(
    visual_id=st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=6),
    sites=st.lists(site_st, max_size=8),
    sources=st.lists(st.sampled_from(["Docker builds an image", "kubectl run it", "C++ code", ""]) | ascii_text,
                     max_size=3),
    with_clock=st.booleans(),
)
def test_check_labels_reports_exactly_unmatched_sites(
    visual_id: str, sites: list[LabelSite], sources: list[str], with_clock: bool
) -> None:
    """**Validates: Requirements 31.10, 31.11**"""

    def clock(beat_id: str, word_index: int) -> float:
        return len(beat_id) * 10 + word_index * 0.25

    got = check_labels(visual_id, sites, sources, clock if with_clock else None)
    expected = []
    for s in sites:
        if label_matches(s.text, sources):
            continue
        timed = with_clock and s.beat_id is not None and s.word_index is not None
        at_s = clock(s.beat_id, s.word_index) if timed else None  # type: ignore[arg-type]
        expected.append(LabelMismatch(s.text, visual_id, s.beat_id, at_s))
    assert got == expected
    for m in got:
        assert m.timestamp == (None if m.at_s is None else format_timestamp(m.at_s))


def oracle_timestamp(t: float) -> str:
    """Exact rational rounding half up to a tenth of the shortest decimal for ``t``."""
    tenths = math.floor(Fraction(repr(t)) * 10 + Fraction(1, 2))
    minutes = tenths // 600
    secs = Fraction(tenths - minutes * 600, 10)
    return f"{minutes:02d}:{float(secs):04.1f}"


# Feature: paid-access-security-and-assistant, Property 26: Label grounding
@settings(max_examples=200, deadline=None)
@given(
    t=st.one_of(
        st.floats(min_value=0.0, max_value=1e9, allow_nan=False, allow_infinity=False),
        st.integers(0, 10**6).map(lambda k: k / 20),  # exact .x5 halves near the rounding edge
        st.integers(0, 10**7),
    )
)
def test_format_timestamp_matches_oracle(t: float) -> None:
    """**Validates: Requirements 31.11**"""
    out = format_timestamp(t)
    assert out == oracle_timestamp(t)
    m = re.fullmatch(r"(\d{2,}):(\d{2})\.(\d)", out)
    assert m is not None
    assert int(m.group(2)) < 60
