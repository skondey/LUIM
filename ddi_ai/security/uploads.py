"""Content-sniffed uploads (Req 19.6, 19.8).

Every upload is decided by its bytes alone:

* The content type comes from the file's magic bytes via ``filetype``. The
  client file name and the declared ``Content-Type`` are never read.
* Each upload kind has its own allowlist. Voice uploads accept the formats of
  parent Req 7.1: WAV, MP3, M4A, FLAC, OGG and MP4 (the audio track of a video).
  MP4-family video containers (M4V, MOV/QuickTime, 3GP) are accepted as MP4,
  which keeps today's behaviour of ``ddi_ai.voice_engine.upload.sniff_format``
  that treats any ISO-BMFF ``ftyp`` file as MP4.
* Each kind has a size limit (voice: ``security.voice_upload_max_mb``, default 200 MB).
* Accepted files are stored as ``<storage>/private/uploads/<kind>/<random hex>.<ext>``.
  The name comes from :func:`secrets.token_hex` and the sniffed type, never from
  the client. ``storage/private`` is not publicly served; files go back to users
  only through the Access_Gate.
* Rejected uploads leave nothing behind. Bytes are held in memory until the type
  is known, then written to a hidden ``.partial`` file that is renamed only after
  the whole upload passed the checks, and deleted on any rejection or error.
* :class:`UploadRejected` says whether the ``type`` or the ``size`` was rejected
  and carries the HTTP status to use (415 / 413). Messages hold no paths.

``filetype`` is imported lazily. When it is missing, sniffing raises
:class:`UploadSniffUnavailable` (with install instructions) at the point of use;
importing this module never fails.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

MB = 1024 * 1024
DEFAULT_VOICE_UPLOAD_MAX_MB = 200
# Bytes inspected for the content type. filetype reads at most 8 KiB.
SNIFF_BYTES = 8192
READ_CHUNK_BYTES = MB
PRIVATE_DIRNAME = "private"
UPLOADS_DIRNAME = "uploads"
PARTIAL_SUFFIX = ".partial"

RejectReason = Literal["type", "size"]


@dataclass(frozen=True)
class AllowedType:
    """One accepted content type for an upload kind."""

    mime: str  # canonical MIME type reported for the stored file
    extension: str  # suffix of the stored file (derived from content, not the client)
    format: str  # decoder format name (voice: one of voice_engine.upload.SUPPORTED_FORMATS)
    label: str  # human-readable name used in error messages


_VOICE_TYPES: dict[str, AllowedType] = {
    "wav": AllowedType("audio/wav", "wav", "wav", "WAV"),
    "mp3": AllowedType("audio/mpeg", "mp3", "mp3", "MP3"),
    "m4a": AllowedType("audio/mp4", "m4a", "m4a", "M4A"),
    "flac": AllowedType("audio/flac", "flac", "flac", "FLAC"),
    "ogg": AllowedType("audio/ogg", "ogg", "ogg", "OGG"),
    "mp4": AllowedType("video/mp4", "mp4", "mp4", "MP4"),
    # MP4-family video containers: ffmpeg extracts the audio track like for MP4.
    "m4v": AllowedType("video/x-m4v", "m4v", "mp4", "M4V"),
    "mov": AllowedType("video/quicktime", "mov", "mp4", "MOV"),
    "3gp": AllowedType("video/3gpp", "3gp", "mp4", "3GP"),
}

# Upload kind -> {sniffed extension -> allowed type}. Keys are filetype's extensions.
ALLOWED_TYPES: dict[str, dict[str, AllowedType]] = {"voice": _VOICE_TYPES}

DEFAULT_MAX_MB: dict[str, int] = {"voice": DEFAULT_VOICE_UPLOAD_MAX_MB}


class UploadSniffUnavailable(RuntimeError):
    """The ``filetype`` package needed to inspect uploads is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "Upload checks need the 'filetype' package, which is not installed. "
            "Install it with: pip install -r requirements.txt"
        )


class UploadRejected(Exception):
    """An upload failed the content-type or size check. Nothing was stored."""

    def __init__(self, reason: RejectReason, message: str) -> None:
        super().__init__(message)
        self.reason: RejectReason = reason
        self.message = message
        self.status_code = 415 if reason == "type" else 413

    def to_dict(self) -> dict[str, str]:
        return {"error": f"upload_{self.reason}_rejected", "reason": self.reason, "message": self.message}


@dataclass(frozen=True)
class StoredUpload:
    """An accepted upload on disk."""

    kind: str
    path: Path  # absolute path under <storage>/private/uploads/<kind>/
    key: str  # path relative to the storage root, POSIX separators
    name: str  # "<32 hex chars>.<ext>"
    mime: str
    extension: str
    format: str
    size_bytes: int


class _AsyncReadable(Protocol):
    async def read(self, size: int = -1) -> bytes: ...


# ------------------------------------------------------------------ config


def _allowed(kind: str) -> dict[str, AllowedType]:
    try:
        return ALLOWED_TYPES[kind]
    except KeyError:
        raise ValueError(f"unknown upload kind {kind!r}; known: {sorted(ALLOWED_TYPES)}") from None


def upload_limit_bytes(kind: str, config: Any = None) -> int:
    """Size limit in bytes for ``kind``: ``config.security.<kind>_upload_max_mb`` or the default.

    ``config`` is an ``AppConfig`` (or anything with the same attribute shape);
    a missing ``security`` section or setting falls back to the default.
    """
    _allowed(kind)
    value = getattr(getattr(config, "security", None), f"{kind}_upload_max_mb", None)
    if value is None:
        value = DEFAULT_MAX_MB[kind]
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"security.{kind}_upload_max_mb must be a positive number")
    return int(value * MB)


def private_upload_dir(storage_root: str | os.PathLike[str] | None, kind: str) -> Path:
    """``<storage_root>/private/uploads/<kind>``; ``None`` uses ``STORAGE_PATH`` from settings."""
    _allowed(kind)
    if storage_root is None:
        from ddi_ai.config.settings import get_settings

        storage_root = get_settings().storage_path
    return Path(storage_root).resolve() / PRIVATE_DIRNAME / UPLOADS_DIRNAME / kind


# ------------------------------------------------------------------- sniff


def _filetype() -> Any:
    try:
        import filetype
    except ImportError as exc:
        raise UploadSniffUnavailable() from exc
    return filetype


def _iso_bmff_brand(head: bytes) -> str | None:
    """Classify an ISO-BMFF (``ftyp``) file that filetype did not recognise, by major brand.

    filetype's MP4 matcher only knows a few brands (mp41, mp42, isom); MP4 files
    from cameras and encoders often use others (avc1, iso2-iso6, dash, ...).
    """
    if len(head) < 12 or head[4:8] != b"ftyp":
        return None
    brand = head[8:12]
    if brand in (b"M4A ", b"M4B ", b"M4P ", b"F4A "):
        return "m4a"
    if brand == b"M4V ":
        return "m4v"
    if brand == b"qt  ":
        return "mov"
    if brand.startswith(b"3g"):
        return "3gp"
    return "mp4"


def sniff_extension(data: bytes | bytearray | memoryview) -> str | None:
    """The content type of ``data`` as a filetype extension (e.g. ``"wav"``), or ``None``.

    Only the first :data:`SNIFF_BYTES` bytes are inspected.
    Raises :class:`UploadSniffUnavailable` when ``filetype`` is not installed.
    """
    ft = _filetype()
    head = bytes(data[:SNIFF_BYTES])
    if not head:
        return None
    try:
        kind = ft.guess(head)
    except (IndexError, ValueError, TypeError):  # malformed headers in a matcher
        kind = None
    if kind is not None:
        return str(kind.extension).lower()
    return _iso_bmff_brand(head)


def check_type(kind: str, data: bytes | bytearray | memoryview) -> AllowedType:
    """The allowed type of ``data`` for ``kind``, or :class:`UploadRejected` (``type``)."""
    allowed = _allowed(kind)
    ext = sniff_extension(data)
    match = allowed.get(ext) if ext else None
    if match is None:
        labels = ", ".join(dict.fromkeys(t.label for t in allowed.values()))
        raise UploadRejected("type", f"This file type is not allowed for {kind} uploads. Allowed types: {labels}.")
    return match


def _size_error(kind: str, max_bytes: int) -> UploadRejected:
    mb = max_bytes / MB
    limit = f"{mb:g} MB" if mb >= 1 else f"{max_bytes} bytes"
    return UploadRejected("size", f"This file is larger than the {limit} limit for {kind} uploads.")


# ------------------------------------------------------------------- store


class _UploadWriter:
    """Buffers the head, checks type and size, writes to a ``.partial`` file, renames on finish."""

    def __init__(self, kind: str, directory: Path, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.kind = kind
        self.directory = directory
        self.max_bytes = max_bytes
        self.size = 0
        self._token = secrets.token_hex(16)
        self._head = bytearray()
        self._type: AllowedType | None = None
        self._partial: Path | None = None
        self._fh: Any = None

    def _open_partial(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self._partial = self.directory / f".{self._token}{PARTIAL_SUFFIX}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        self._fh = os.fdopen(os.open(self._partial, flags, 0o600), "wb")

    def _decide_type(self) -> None:
        self._type = check_type(self.kind, self._head)
        self._open_partial()
        self._fh.write(self._head)
        self._head = bytearray()

    def feed(self, chunk: bytes | bytearray | memoryview) -> None:
        if not chunk:
            return
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise _size_error(self.kind, self.max_bytes)
        if self._type is None:
            self._head += chunk
            if len(self._head) >= SNIFF_BYTES:
                self._decide_type()
        else:
            self._fh.write(chunk)

    def finish(self) -> StoredUpload:
        if self._type is None:
            self._decide_type()  # short file (or empty: rejected as type)
        if self._type is None or self._partial is None:  # pragma: no cover - _decide_type sets both or raises
            raise RuntimeError("upload type was not decided")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._fh.close()
        self._fh = None
        name = f"{self._token}.{self._type.extension}"
        final = self.directory / name
        os.replace(self._partial, final)
        self._partial = None
        rel = Path(PRIVATE_DIRNAME, UPLOADS_DIRNAME, self.kind, name).as_posix()
        return StoredUpload(
            kind=self.kind, path=final, key=rel, name=name, mime=self._type.mime,
            extension=self._type.extension, format=self._type.format, size_bytes=self.size,
        )

    def abort(self) -> None:
        """Drop everything received so far (no part of the file is kept)."""
        self._head = bytearray()
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None
        if self._partial is not None:
            self._partial.unlink(missing_ok=True)
            self._partial = None


def _writer(kind: str, storage_root: str | os.PathLike[str] | None, max_bytes: int | None, config: Any) -> _UploadWriter:
    directory = private_upload_dir(storage_root, kind)
    limit = upload_limit_bytes(kind, config) if max_bytes is None else max_bytes
    return _UploadWriter(kind, directory, limit)


def store_upload(
    kind: str,
    chunks: bytes | bytearray | memoryview | Iterable[bytes],
    *,
    storage_root: str | os.PathLike[str] | None = None,
    max_bytes: int | None = None,
    config: Any = None,
) -> StoredUpload:
    """Check and store an upload given as bytes or an iterable of byte chunks.

    ``max_bytes`` overrides the configured limit (``config.security.<kind>_upload_max_mb``).
    Raises :class:`UploadRejected` (nothing stored) or :class:`UploadSniffUnavailable`.
    """
    writer = _writer(kind, storage_root, max_bytes, config)
    parts: Iterable[Any] = [chunks] if isinstance(chunks, bytes | bytearray | memoryview) else chunks
    try:
        for chunk in parts:
            writer.feed(chunk)
        return writer.finish()
    except BaseException:
        writer.abort()
        raise


async def store_upload_stream(
    kind: str,
    source: _AsyncReadable | AsyncIterable[bytes],
    *,
    storage_root: str | os.PathLike[str] | None = None,
    max_bytes: int | None = None,
    config: Any = None,
    chunk_size: int = READ_CHUNK_BYTES,
) -> StoredUpload:
    """Async variant for a Starlette ``UploadFile`` (or any ``async read(n)``) or an async iterable.

    The client file name and declared content type of an ``UploadFile`` are ignored.
    Reading stops as soon as the size limit is passed.
    """
    writer = _writer(kind, storage_root, max_bytes, config)
    try:
        if hasattr(source, "read"):
            while True:
                chunk = await source.read(chunk_size)  # type: ignore[union-attr]
                if not chunk:
                    break
                writer.feed(chunk)
        else:
            async for chunk in source:  # type: ignore[union-attr]
                writer.feed(chunk)
        return writer.finish()
    except BaseException:
        writer.abort()
        raise
