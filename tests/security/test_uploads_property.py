"""Property test for content-decided uploads (Req 19.6, 19.8).

Each case is a magic-byte header from a small pool (allowed voice formats and
disallowed types), zero padding past every offset ``filetype`` inspects, and a
generated tail, so sizes cross the sniff window (:data:`SNIFF_BYTES`) and the
size limit in both directions. The expected outcome comes from the pool entry
and the size, not from calling the sniffer.

The same bytes are uploaded three times with the same chunking: through
``store_upload`` (which never sees a file name) and twice as a Starlette
``UploadFile`` carrying different client file names and declared content
types. All three must reach the same decision, and accepted files must be
stored under a random hex name with a content-derived extension.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.security.uploads import (
    ALLOWED_TYPES,
    SNIFF_BYTES,
    StoredUpload,
    UploadRejected,
    store_upload,
    store_upload_stream,
)

needs_filetype = pytest.mark.skipif(
    importlib.util.find_spec("filetype") is None,
    reason="filetype is not installed (pip install -r requirements.txt)",
)

# Zero padding after the header covers every fixed offset filetype checks
# (e.g. DICOM at 128, tar at 257), so the generated tail cannot form a magic.
PAD = b"\x00" * 512


def _ftyp(major: bytes, *compatible: bytes) -> bytes:
    body = major + b"\x00\x00\x02\x00" + b"".join(compatible)
    return (8 + len(body)).to_bytes(4, "big") + b"ftyp" + body


# Header -> expected decoder format (None: type must be rejected).
HEADERS: dict[str, tuple[bytes, str | None]] = {
    "wav": (b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little"), "wav"),
    "mp3-id3": (b"ID3\x04\x00\x00\x00\x00\x00\x00", "mp3"),
    "mp3-frame": (b"\xff\xfb\x90\x64", "mp3"),
    "flac": (b"fLaC\x00\x00\x00\x22", "flac"),
    "ogg": (b"OggS\x00\x02\x00\x00", "ogg"),
    "mp4": (_ftyp(b"isom", b"isom", b"iso2", b"avc1", b"mp41"), "mp4"),
    "m4a": (_ftyp(b"M4A ", b"M4A "), "m4a"),
    "mov": (_ftyp(b"qt  ", b"qt  "), "mp4"),
    "mp4-dash": (_ftyp(b"dash", b"iso6", b"avc1"), "mp4"),
    "png": (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", None),
    "pdf": (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", None),
    "text": (b"hello, this is definitely not audio\n" * 10, None),
    "aac": (b"\xff\xf1\x50\x80\x02\x1f\xfc", None),
    "zeros": (b"", None),
}

VOICE = ALLOWED_TYPES["voice"]
ALLOWED_EXTENSIONS = {t.extension for t in VOICE.values()}
NAME_RE = re.compile(r"[0-9a-f]{32}\.([a-z0-9]+)")

HOSTILE_NAMES = (
    "voice.wav",
    "image.png",
    "../../etc/passwd.exe",
    "..\\..\\windows\\system32\\cmd.exe",
    "/etc/shadow",
    "song.mp3\x00.php",
    "",
    "a" * 300,
    "0123456789abcdef0123456789abcdef.wav",
)
DECLARED_TYPES = (
    "audio/wav",
    "audio/mpeg",
    "video/mp4",
    "image/png",
    "application/pdf",
    "application/x-msdownload",
    "text/html",
    "application/octet-stream",
    "",
)

file_names = st.one_of(st.sampled_from(HOSTILE_NAMES), st.text(max_size=80))
declared_types = st.one_of(
    st.sampled_from(DECLARED_TYPES),
    st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=60),
)


@dataclass(frozen=True)
class Case:
    label: str
    data: bytes
    expected_format: str | None  # None: type not allowed
    max_bytes: int
    chunk_size: int
    client_a: tuple[str, str]  # (file name, declared content type)
    client_b: tuple[str, str]


@st.composite
def cases(draw: st.DrawFn) -> Case:
    label = draw(st.sampled_from(sorted(HEADERS)))
    header, fmt = HEADERS[label]
    if label == "zeros" and draw(st.booleans()):
        data = b""  # empty upload
    else:
        pattern = draw(st.binary(min_size=1, max_size=64))
        tail_len = draw(st.integers(min_value=0, max_value=3 * SNIFF_BYTES))
        tail = (pattern * (tail_len // len(pattern) + 1))[:tail_len]
        data = header + PAD + tail
    # Limits around the size: under, exactly at and over it.
    delta = draw(st.one_of(st.just(0), st.integers(min_value=-2 * SNIFF_BYTES, max_value=2 * SNIFF_BYTES)))
    max_bytes = max(1, len(data) + delta)
    chunk_size = draw(st.integers(min_value=64, max_value=2 * SNIFF_BYTES))
    client_a = (draw(file_names), draw(declared_types))
    client_b = (draw(file_names), draw(declared_types))
    return Case(label, data, fmt, max_bytes, chunk_size, client_a, client_b)


def _chunks(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


def _files(root: Path) -> list[Path]:
    # Resolved like StoredUpload.path (temp dirs may be short 8.3 paths on Windows).
    return [p.resolve() for p in root.rglob("*") if p.is_file()]


Outcome = StoredUpload | UploadRejected


def _via_bytes(case: Case, root: Path) -> Outcome:
    try:
        return store_upload("voice", _chunks(case.data, case.chunk_size), storage_root=root, max_bytes=case.max_bytes)
    except UploadRejected as exc:
        return exc


def _via_upload_file(case: Case, root: Path, client: tuple[str, str]) -> Outcome:
    from starlette.datastructures import Headers, UploadFile

    filename, declared = client
    upload = UploadFile(file=io.BytesIO(case.data), filename=filename, headers=Headers({"content-type": declared}))

    async def run() -> Outcome:
        try:
            return await store_upload_stream(
                "voice", upload, storage_root=root, max_bytes=case.max_bytes, chunk_size=case.chunk_size
            )
        except UploadRejected as exc:
            return exc

    return asyncio.run(run())


def _check_outcome(case: Case, outcome: Outcome, root: Path) -> None:
    size = len(case.data)
    type_ok = case.expected_format is not None
    size_ok = size <= case.max_bytes

    if type_ok and size_ok:
        assert isinstance(outcome, StoredUpload), f"{case.label} ({size} B, limit {case.max_bytes}) was rejected"
        assert outcome.format == case.expected_format
        m = NAME_RE.fullmatch(outcome.name)
        assert m is not None and m.group(1) == outcome.extension
        assert outcome.extension in ALLOWED_EXTENSIONS
        assert outcome.path.parent == (root / "private" / "uploads" / "voice").resolve()
        assert outcome.key == f"private/uploads/voice/{outcome.name}"
        assert outcome.size_bytes == size
        assert outcome.path.read_bytes() == case.data
        assert _files(root) == [outcome.path]
        return

    assert isinstance(outcome, UploadRejected), f"{case.label} ({size} B, limit {case.max_bytes}) was accepted"
    if not type_ok and not size_ok:
        expected_reasons = {"type", "size"}  # either failing check may be reported
    else:
        expected_reasons = {"size"} if type_ok else {"type"}
    assert outcome.reason in expected_reasons
    assert outcome.status_code == (415 if outcome.reason == "type" else 413)
    assert _files(root) == []  # no part of the file retained


def _decision(outcome: Outcome) -> tuple[str, str]:
    if isinstance(outcome, StoredUpload):
        return ("accepted", f"{outcome.format}/{outcome.extension}/{outcome.mime}")
    return ("rejected", outcome.reason)


# Feature: paid-access-security-and-assistant, Property 63: Uploads decided by content
@needs_filetype
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(case=cases())
def test_uploads_decided_by_content(case: Case) -> None:
    """For any bytes, client file name and declared type, acceptance depends only on
    the sniffed content type and size, rejections retain nothing and report type or
    size, and the stored name is random hex plus a content-derived extension.

    **Validates: Requirements 19.6, 19.8**
    """
    with tempfile.TemporaryDirectory() as d0, tempfile.TemporaryDirectory() as d1:
        root0, root1 = Path(d0), Path(d1)

        baseline = _via_bytes(case, root0)  # no client metadata at all
        first = _via_upload_file(case, root1, case.client_a)
        second = _via_upload_file(case, root1, case.client_b)

        _check_outcome(case, baseline, root0)
        assert _decision(first) == _decision(baseline)
        assert _decision(second) == _decision(baseline)

        if isinstance(first, StoredUpload) and isinstance(second, StoredUpload):
            assert first.name != second.name  # random per upload, not derived from the name
            for stored in (first, second):
                assert NAME_RE.fullmatch(stored.name)
                assert stored.path.read_bytes() == case.data
            assert sorted(_files(root1)) == sorted([first.path, second.path])
        else:
            assert _files(root1) == []
