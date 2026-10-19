"""Unit tests for LocalFileStorage."""

import io

import pytest

from ddi_ai.config.settings import Settings
from ddi_ai.storage.files import LocalFileStorage, StorageError, get_storage


@pytest.fixture
def storage(tmp_path):
    return LocalFileStorage(tmp_path / "root")


def test_save_and_read_round_trip(storage):
    key = storage.save("courses/c1/lesson-1.mp4", b"\x00\x01video")
    assert key == "courses/c1/lesson-1.mp4"
    assert storage.read_bytes(key) == b"\x00\x01video"
    with storage.open(key) as fh:
        assert fh.read() == b"\x00\x01video"


def test_save_from_file_object_and_overwrite(storage):
    storage.save("a.bin", io.BytesIO(b"first"))
    storage.save("a.bin", b"second")
    assert storage.read_bytes("a.bin") == b"second"


def test_backslash_keys_are_normalized(storage):
    key = storage.save("audio\\clip.wav", b"x")
    assert key == "audio/clip.wav"
    assert storage.exists("audio/clip.wav")


def test_exists_and_delete(storage):
    assert not storage.exists("thumb.png")
    storage.save("thumb.png", b"png")
    assert storage.exists("thumb.png")
    assert storage.delete("thumb.png") is True
    assert not storage.exists("thumb.png")
    assert storage.delete("thumb.png") is False


def test_open_missing_raises(storage):
    with pytest.raises(FileNotFoundError):
        storage.open("missing.txt")


def test_list_with_and_without_prefix(storage):
    storage.save("courses/c1/a.txt", b"a")
    storage.save("courses/c1/sub/b.txt", b"b")
    storage.save("courses/c2/c.txt", b"c")
    assert storage.list() == ["courses/c1/a.txt", "courses/c1/sub/b.txt", "courses/c2/c.txt"]
    assert storage.list("courses/c1") == ["courses/c1/a.txt", "courses/c1/sub/b.txt"]
    assert storage.list("nope") == []


def test_url_is_file_uri(storage):
    storage.save("x.txt", b"x")
    assert storage.url("x.txt").startswith("file:")


@pytest.mark.parametrize(
    "bad_key",
    [
        "../escape.txt",
        "a/../../escape.txt",
        "..\\escape.txt",
        "/etc/passwd",
        "C:/Windows/evil.txt",
        "C:\\Windows\\evil.txt",
        "",
        "   ",
        ".",
    ],
)
def test_path_traversal_and_invalid_keys_rejected(storage, tmp_path, bad_key):
    with pytest.raises(StorageError):
        storage.save(bad_key, b"nope")
    assert not (tmp_path / "escape.txt").exists()


def test_get_storage_local_and_s3(tmp_path):
    local = get_storage(Settings(storage_backend="local", storage_path=tmp_path / "s"))
    assert isinstance(local, LocalFileStorage)
    with pytest.raises(NotImplementedError):
        get_storage(Settings(storage_backend="s3", storage_path=tmp_path / "s"))
