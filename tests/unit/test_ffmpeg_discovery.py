"""ffmpeg / ffprobe discovery: config path, PATH, then (Windows) the winget install folders."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from ddi_ai.video_pipeline import ffmpeg as ff


def _touch(path: Path, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def no_path(monkeypatch):
    """Nothing on PATH."""
    monkeypatch.setattr(ff.shutil, "which", lambda name: None)


def _winget(tmp_path: Path) -> Path:
    return tmp_path / "Microsoft" / "WinGet"


def test_winget_links_used_when_not_on_path(tmp_path, no_path, caplog):
    link = _touch(_winget(tmp_path) / "Links" / "ffmpeg.exe")
    with caplog.at_level(logging.INFO, logger=ff.__name__):
        found = ff.find_ffmpeg(windows=True, env={"LOCALAPPDATA": str(tmp_path)})
    assert found == str(link)
    assert f"using ffmpeg at {link}" in caplog.text


def test_winget_packages_newest_build_wins(tmp_path, no_path):
    packages = _winget(tmp_path) / "Packages"
    old = _touch(packages / "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe" / "ffmpeg-7.0-full_build" / "bin"
                 / "ffmpeg.exe", mtime=1_000_000)
    new = _touch(packages / "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe" / "ffmpeg-7.1-full_build" / "bin"
                 / "ffmpeg.exe", mtime=2_000_000)
    _touch(new.with_name("ffprobe.exe"))
    _touch(packages / "Other.Tool" / "x" / "bin" / "ffmpeg.exe", mtime=3_000_000)  # not Gyan.FFmpeg
    env = {"LOCALAPPDATA": str(tmp_path)}

    found = ff.find_ffmpeg(windows=True, env=env)
    assert found == str(new) and found != str(old)
    assert ff.find_ffprobe(found, windows=True, env=env) == str(new.with_name("ffprobe.exe"))


def test_ffprobe_from_winget_when_not_next_to_ffmpeg(tmp_path, no_path):
    probe = _touch(_winget(tmp_path) / "Links" / "ffprobe.exe")
    assert ff.find_ffprobe(str(tmp_path / "elsewhere" / "ffmpeg.exe"), windows=True,
                           env={"LOCALAPPDATA": str(tmp_path)}) == str(probe)


def test_path_wins_over_winget(tmp_path, monkeypatch):
    _touch(_winget(tmp_path) / "Links" / "ffmpeg.exe")
    monkeypatch.setattr(ff.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert ff.find_ffmpeg(windows=True, env={"LOCALAPPDATA": str(tmp_path)}) == "/usr/bin/ffmpeg"


def test_configured_path_does_not_fall_back_to_winget(tmp_path, no_path):
    _touch(_winget(tmp_path) / "Links" / "ffmpeg.exe")
    with pytest.raises(ff.FFmpegNotFoundError, match="video.ffmpeg_path"):
        ff.find_ffmpeg(str(tmp_path / "missing.exe"), windows=True, env={"LOCALAPPDATA": str(tmp_path)})


def test_winget_not_checked_off_windows(tmp_path, no_path):
    _touch(_winget(tmp_path) / "Links" / "ffmpeg.exe")
    with pytest.raises(ff.FFmpegNotFoundError):
        ff.find_ffmpeg(windows=False, env={"LOCALAPPDATA": str(tmp_path)})


def test_missing_localappdata(no_path):
    assert ff.winget_binary("ffmpeg", env={}) is None
    with pytest.raises(ff.FFmpegNotFoundError):
        ff.find_ffmpeg(windows=True, env={})
