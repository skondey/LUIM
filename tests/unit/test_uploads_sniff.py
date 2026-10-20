"""Content-sniffed uploads (task 4.9, Req 19.6, 19.8).

Small hand-built magic-byte headers stand in for real media files: the checks
only look at the first bytes, so a valid header plus padding is enough.
"""

from __future__ import annotations

import importlib.util
import io
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from ddi_ai.security import uploads
from ddi_ai.security.uploads import (
    MB,
    SNIFF_BYTES,
    UploadRejected,
    UploadSniffUnavailable,
    check_type,
    store_upload,
    store_upload_stream,
    upload_limit_bytes,
)

needs_filetype = pytest.mark.skipif(
    importlib.util.find_spec("filetype") is None,
    reason="filetype is not installed (pip install -r requirements.txt)",
)

PAD = b"\x00" * 256


def _ftyp(major: bytes, *compatible: bytes) -> bytes:
    body = major + b"\x00\x00\x02\x00" + b"".join(compatible)
    return (8 + len(body)).to_bytes(4, "big") + b"ftyp" + body


WAV = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") + PAD
MP3_ID3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + PAD
MP3_FRAME = b"\xff\xfb\x90\x64" + PAD
FLAC = b"fLaC\x00\x00\x00\x22" + PAD
OGG = b"OggS\x00\x02\x00\x00" + PAD
MP4 = _ftyp(b"isom", b"isom", b"iso2", b"avc1", b"mp41") + PAD
M4A = _ftyp(b"M4A ", b"M4A ") + PAD
MOV = _ftyp(b"qt  ", b"qt  ") + PAD
MP4_OTHER_BRAND = _ftyp(b"dash", b"iso6", b"avc1") + PAD  # camera/encoder brand filetype may not know

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + PAD
PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + PAD
TEXT = b"hello, this is definitely not audio\n" * 10
AAC_ADTS = b"\xff\xf1\x50\x80\x02\x1f\xfc" + PAD  # raw AAC is not in parent Req 7.1


def _files(root: Path) -> list[Path]:
    return [p.resolve() for p in root.rglob("*") if p.is_file()]


@needs_filetype
@pytest.mark.parametrize(
    ("data", "fmt"),
    [
        (WAV, "wav"),
        (MP3_ID3, "mp3"),
        (MP3_FRAME, "mp3"),
        (FLAC, "flac"),
        (OGG, "ogg"),
        (MP4, "mp4"),
        (M4A, "m4a"),
        (MOV, "mp4"),
        (MP4_OTHER_BRAND, "mp4"),
    ],
    ids=["wav", "mp3-id3", "mp3-frame", "flac", "ogg", "mp4", "m4a", "mov", "mp4-dash-brand"],
)
def test_voice_formats_accepted_and_stored_under_random_private_name(tmp_path: Path, data: bytes, fmt: str) -> None:
    stored = store_upload("voice", data, storage_root=tmp_path, max_bytes=MB)

    assert stored.format == fmt
    assert stored.path.parent == (tmp_path / "private" / "uploads" / "voice").resolve()
    assert re.fullmatch(rf"[0-9a-f]{{32}}\.{re.escape(stored.extension)}", stored.name)
    assert stored.key == f"private/uploads/voice/{stored.name}"
    assert stored.path.read_bytes() == data
    assert stored.size_bytes == len(data)
    assert _files(tmp_path) == [stored.path]  # no .partial left behind


@needs_filetype
@pytest.mark.parametrize("data", [PNG, PDF, TEXT, AAC_ADTS, b""], ids=["png", "pdf", "text", "aac", "empty"])
def test_disallowed_content_rejected_as_type_and_nothing_stored(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(UploadRejected) as info:
        store_upload("voice", data, storage_root=tmp_path, max_bytes=MB)

    assert info.value.reason == "type"
    assert info.value.status_code == 415
    assert "type" in info.value.message and "WAV" in info.value.message
    assert _files(tmp_path) == []


@needs_filetype
def test_oversized_upload_rejected_as_size_and_partial_removed(tmp_path: Path) -> None:
    limit = 4 * SNIFF_BYTES
    # Valid type, so the partial file is created before the limit is passed.
    chunks = [WAV.ljust(SNIFF_BYTES, b"\x00")] + [b"\x01" * SNIFF_BYTES] * 4

    with pytest.raises(UploadRejected) as info:
        store_upload("voice", chunks, storage_root=tmp_path, max_bytes=limit)

    assert info.value.reason == "size"
    assert info.value.status_code == 413
    assert "larger" in info.value.message
    assert _files(tmp_path) == []


@needs_filetype
def test_upload_exactly_at_limit_is_accepted(tmp_path: Path) -> None:
    data = WAV.ljust(2 * SNIFF_BYTES, b"\x00")
    stored = store_upload("voice", data, storage_root=tmp_path, max_bytes=len(data))
    assert stored.size_bytes == len(data)


@needs_filetype
def test_error_while_streaming_leaves_no_partial_file(tmp_path: Path) -> None:
    def broken() -> Iterator[bytes]:
        yield MP4.ljust(SNIFF_BYTES, b"\x00")
        yield b"\x02" * 1000
        raise ConnectionResetError("client went away")

    with pytest.raises(ConnectionResetError):
        store_upload("voice", broken(), storage_root=tmp_path, max_bytes=MB)
    assert _files(tmp_path) == []


@needs_filetype
def test_small_chunks_sniff_the_same_as_one_buffer(tmp_path: Path) -> None:
    data = FLAC.ljust(3 * SNIFF_BYTES + 17, b"\x03")
    chunks = [data[i : i + 1000] for i in range(0, len(data), 1000)]

    stored = store_upload("voice", chunks, storage_root=tmp_path, max_bytes=MB)

    assert stored.format == "flac"
    assert stored.path.read_bytes() == data


@needs_filetype
def test_same_content_gets_different_server_names(tmp_path: Path) -> None:
    a = store_upload("voice", WAV, storage_root=tmp_path, max_bytes=MB)
    b = store_upload("voice", WAV, storage_root=tmp_path, max_bytes=MB)
    assert a.name != b.name


@needs_filetype
async def test_upload_file_name_and_declared_type_are_ignored(tmp_path: Path) -> None:
    from starlette.datastructures import Headers, UploadFile

    # Audio content with a hostile name and a lying content type: accepted, named by content.
    good = UploadFile(
        file=io.BytesIO(MP3_ID3), filename="../../etc/passwd.exe",
        headers=Headers({"content-type": "application/x-msdownload"}),
    )
    stored = await store_upload_stream("voice", good, storage_root=tmp_path, max_bytes=MB)
    assert stored.extension == "mp3"
    assert "passwd" not in stored.name and ".exe" not in stored.name

    # Non-audio content claiming to be WAV: rejected by content.
    bad = UploadFile(file=io.BytesIO(PNG), filename="voice.wav", headers=Headers({"content-type": "audio/wav"}))
    with pytest.raises(UploadRejected) as info:
        await store_upload_stream("voice", bad, storage_root=tmp_path, max_bytes=MB)
    assert info.value.reason == "type"
    assert _files(tmp_path) == [stored.path]


@needs_filetype
def test_check_type_reports_canonical_mime() -> None:
    assert check_type("voice", WAV).mime == "audio/wav"
    assert check_type("voice", MP4).mime == "video/mp4"


def test_missing_filetype_raises_informative_error_at_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "filetype", None)  # makes `import filetype` raise ImportError

    with pytest.raises(UploadSniffUnavailable, match="filetype"):
        store_upload("voice", WAV, storage_root=tmp_path, max_bytes=MB)
    assert _files(tmp_path) == []


def test_limit_from_config_and_default() -> None:
    assert upload_limit_bytes("voice") == 200 * MB
    assert upload_limit_bytes("voice", SimpleNamespace(security=None)) == 200 * MB
    assert upload_limit_bytes("voice", SimpleNamespace(security=SimpleNamespace(voice_upload_max_mb=5))) == 5 * MB
    with pytest.raises(ValueError):
        upload_limit_bytes("voice", SimpleNamespace(security=SimpleNamespace(voice_upload_max_mb=0)))


def test_unknown_upload_kind_is_a_programming_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown upload kind"):
        store_upload("avatar", WAV, storage_root=tmp_path, max_bytes=MB)


def test_voice_allowlist_covers_parent_req_7_1_formats() -> None:
    formats = {t.format for t in uploads.ALLOWED_TYPES["voice"].values()}
    assert formats == {"wav", "mp3", "m4a", "flac", "ogg", "mp4"}
