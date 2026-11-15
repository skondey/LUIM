"""File storage interface and local-disk implementation.

Keys are POSIX-style relative paths such as ``courses/<id>/lesson-1.mp4``.
The local backend maps keys onto files under a root directory and rejects any
key that would resolve outside that root.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol, runtime_checkable

from ddi_ai.config.settings import Settings, get_settings


class StorageError(Exception):
    """Raised for invalid keys or storage failures."""


@runtime_checkable
class FileStorage(Protocol):
    """Minimal storage interface shared by local and (future) S3 backends."""

    def save(self, key: str, data: bytes | BinaryIO) -> str:
        """Store data under key and return the normalized key."""
        ...

    def open(self, key: str) -> BinaryIO:
        """Open the object for binary reading. Caller closes it."""
        ...

    def read_bytes(self, key: str) -> bytes:
        """Return the full object contents."""
        ...

    def exists(self, key: str) -> bool:
        """Return True if the object exists."""
        ...

    def delete(self, key: str) -> bool:
        """Delete the object. Return True if something was deleted."""
        ...

    def list(self, prefix: str = "") -> list[str]:
        """Return sorted keys under prefix."""
        ...

    def url(self, key: str) -> str:
        """Return a URL that can be used to fetch the object."""
        ...


class LocalFileStorage:
    """Stores objects as files under ``root`` on the local disk."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _normalize_key(key: str) -> str:
        if not isinstance(key, str) or not key.strip():
            raise StorageError("Storage key must be a non-empty string")
        cleaned = key.replace("\\", "/")
        pure = PurePosixPath(cleaned)
        if pure.is_absolute() or (len(cleaned) > 1 and cleaned[1] == ":"):
            raise StorageError(f"Storage key must be relative: {key!r}")
        if any(part == ".." for part in pure.parts):
            raise StorageError(f"Storage key may not contain '..': {key!r}")
        parts = [p for p in pure.parts if p not in ("", ".")]
        if not parts:
            raise StorageError(f"Storage key is empty after normalization: {key!r}")
        return "/".join(parts)

    def _path_for(self, key: str) -> Path:
        normalized = self._normalize_key(key)
        path = (self.root / normalized).resolve()
        # Defense in depth: catches symlinks or anything else escaping the root.
        if path != self.root and self.root not in path.parents:
            raise StorageError(f"Storage key resolves outside storage root: {key!r}")
        return path

    # -- FileStorage API ---------------------------------------------------

    def save(self, key: str, data: bytes | BinaryIO) -> str:
        path = self._path_for(key)
        if path == self.root:
            raise StorageError("Cannot write to the storage root itself")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as fh:
            if isinstance(data, (bytes, bytearray, memoryview)):
                fh.write(data)
            else:
                shutil.copyfileobj(data, fh)
        os.replace(tmp, path)  # atomic on the same filesystem
        return self._normalize_key(key)

    def open(self, key: str) -> BinaryIO:
        path = self._path_for(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        return open(path, "rb")

    def read_bytes(self, key: str) -> bytes:
        with self.open(key) as fh:
            return fh.read()

    def exists(self, key: str) -> bool:
        return self._path_for(key).is_file()

    def etag(self, key: str) -> str | None:
        """A validator that changes whenever the object is replaced; ``None`` when it is missing.

        Built from the modification time (ns) and size. :meth:`save` writes through
        ``os.replace``, so every save gives the file a new modification time. Optional: callers
        use it through ``getattr`` and fall back to hashing the content (``ddi_ai.learning.catalog``).
        """
        path = self._path_for(key)
        try:
            st = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'

    def delete(self, key: str) -> bool:
        path = self._path_for(key)
        if path.is_file():
            path.unlink()
            return True
        return False

    def list(self, prefix: str = "") -> list[str]:
        if prefix:
            base = self._path_for(prefix)
        else:
            base = self.root
        if base.is_file():
            return [base.relative_to(self.root).as_posix()]
        if not base.is_dir():
            return []
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in base.rglob("*")
            if p.is_file() and not p.name.endswith(".tmp")
        )

    def url(self, key: str) -> str:
        return self._path_for(key).as_uri()


def get_storage(settings: Settings | None = None) -> FileStorage:
    """Build the storage backend selected by ``STORAGE_BACKEND``."""
    settings = settings or get_settings()
    backend = settings.storage_backend.lower()
    if backend == "local":
        return LocalFileStorage(settings.storage_path)
    if backend == "s3":
        raise NotImplementedError(
            "STORAGE_BACKEND=s3 is not implemented yet. Use STORAGE_BACKEND=local for now."
        )
    raise StorageError(f"Unknown STORAGE_BACKEND: {settings.storage_backend!r}")
