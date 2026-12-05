"""File storage interface and local-disk implementation.

Keys are POSIX-style relative paths such as ``courses/<id>/lesson-1.mp4``.
The local backend maps keys onto files under a root directory and rejects any
key that would resolve outside that root.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol, runtime_checkable
from urllib.parse import quote

from luim.config.settings import Settings, get_settings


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
        use it through ``getattr`` and fall back to hashing the content (``luim.learning.catalog``).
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


class S3FileStorage:
    """S3-compatible object storage for durable, shared deployment storage.

    The bucket is treated as private. ``url`` returns an object URL for server-side
    references; callers that need browser access must use an authenticated API route
    or a separately generated presigned URL.
    """

    def __init__(
        self,
        bucket: str,
        *,
        endpoint: str | None = None,
        region: str | None = None,
        access_key: object | None = None,
        secret_key: object | None = None,
        client: object | None = None,
    ) -> None:
        if not isinstance(bucket, str) or not bucket.strip():
            raise StorageError("S3 bucket is required")
        self.bucket = bucket.strip()
        self.endpoint = endpoint.rstrip("/") if isinstance(endpoint, str) and endpoint.strip() else None
        self.region = region or None
        self.client = client or self._build_client(access_key, secret_key)

    def _build_client(self, access_key: object | None, secret_key: object | None) -> object:
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - production dependency check
            raise StorageError("boto3 is required for STORAGE_BACKEND=s3") from exc
        kwargs: dict[str, object] = {}
        if self.endpoint:
            kwargs["endpoint_url"] = self.endpoint
        if self.region:
            kwargs["region_name"] = self.region
        access = access_key.get_secret_value() if hasattr(access_key, "get_secret_value") else access_key
        secret = secret_key.get_secret_value() if hasattr(secret_key, "get_secret_value") else secret_key
        if access:
            kwargs["aws_access_key_id"] = access
        if secret:
            kwargs["aws_secret_access_key"] = secret
        return boto3.client("s3", **kwargs)

    @staticmethod
    def _normalize_key(key: str) -> str:
        return LocalFileStorage._normalize_key(key)

    def save(self, key: str, data: bytes | BinaryIO) -> str:
        normalized = self._normalize_key(key)
        body = io.BytesIO(bytes(data)) if isinstance(data, (bytes, bytearray, memoryview)) else data
        try:
            self.client.upload_fileobj(body, self.bucket, normalized)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - provider-specific errors are normalized
            raise StorageError("S3 object could not be saved") from exc
        return normalized

    def open(self, key: str) -> BinaryIO:
        normalized = self._normalize_key(key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=normalized)  # type: ignore[attr-defined]
            body = response["Body"].read()
        except Exception as exc:  # noqa: BLE001
            if self._is_not_found(exc):
                raise FileNotFoundError(key) from exc
            raise StorageError("S3 object could not be opened") from exc
        return io.BytesIO(body)

    def read_bytes(self, key: str) -> bytes:
        with self.open(key) as fh:
            return fh.read()

    def exists(self, key: str) -> bool:
        normalized = self._normalize_key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=normalized)  # type: ignore[attr-defined]
            return True
        except Exception as exc:  # noqa: BLE001
            if self._is_not_found(exc):
                return False
            raise StorageError("S3 object existence check failed") from exc

    def delete(self, key: str) -> bool:
        normalized = self._normalize_key(key)
        if not self.exists(normalized):
            return False
        try:
            self.client.delete_object(Bucket=self.bucket, Key=normalized)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            raise StorageError("S3 object could not be deleted") from exc
        return True

    def list(self, prefix: str = "") -> list[str]:
        normalized = "" if not prefix else self._normalize_key(prefix).rstrip("/") + "/"
        keys: list[str] = []
        try:
            paginator = self.client.get_paginator("list_objects_v2")  # type: ignore[attr-defined]
            for page in paginator.paginate(Bucket=self.bucket, Prefix=normalized):
                keys.extend(str(item["Key"]) for item in page.get("Contents", []) if "Key" in item)
        except Exception as exc:  # noqa: BLE001
            raise StorageError("S3 object listing failed") from exc
        return sorted(keys)

    def url(self, key: str) -> str:
        normalized = self._normalize_key(key)
        if self.endpoint:
            return f"{self.endpoint}/{quote(self.bucket)}/{quote(normalized, safe='/')}"
        return f"s3://{self.bucket}/{quote(normalized, safe='/')}"

    @staticmethod
    def _is_not_found(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        return isinstance(response, dict) and response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}



def get_storage(settings: Settings | None = None) -> FileStorage:
    """Build the storage backend selected by ``STORAGE_BACKEND``."""
    settings = settings or get_settings()
    backend = settings.storage_backend.lower()
    if backend == "local":
        return LocalFileStorage(settings.storage_path)
    if backend == "s3":
        return S3FileStorage(
            settings.s3_bucket or "",
            endpoint=settings.s3_endpoint,
            region=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
    raise StorageError(f"Unknown STORAGE_BACKEND: {settings.storage_backend!r}")
