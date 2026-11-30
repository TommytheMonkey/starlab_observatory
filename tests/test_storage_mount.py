"""The "data disk mounted" health check: the data root is a folder on the data disk, not a mount point itself."""

from __future__ import annotations

import types
from typing import Any

import pytest

from aobs.scheduling import status


def fake_mounts(monkeypatch: pytest.MonkeyPatch, mounts: set[str]) -> None:
    monkeypatch.setattr(status.os.path, "ismount", lambda p: p in mounts)
    monkeypatch.setattr(status.os.path, "realpath", lambda p: p)


@pytest.mark.parametrize("mounts,root,want_mp,want", [
    ({"/", "/data"}, "/data/starlab", "/data", True),                  # observatory: folder on the data disk
    ({"/", "/data"}, "/data", "/data", True),                          # the root is the mount point itself
    ({"/"}, "/data/starlab", "/", False),                              # data disk not mounted: on the system disk
    ({"/", "/data", "/data/starlab"}, "/data/starlab/x", "/data/starlab", True),   # its own mount (or a bind)
])
def test_mount_point(monkeypatch: pytest.MonkeyPatch, mounts: set[str], root: str, want_mp: str, want: bool) -> None:
    fake_mounts(monkeypatch, mounts)
    assert status.mount_point(root) == want_mp
    s: Any = types.SimpleNamespace(config=types.SimpleNamespace(data_root=root), settings={})
    monkeypatch.setattr(status.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=500e9, total=900e9, used=400e9))
    monkeypatch.setattr(status.os, "statvfs", lambda p: types.SimpleNamespace(f_favail=90, f_files=100))
    st = status.storage(s)
    assert (st["mounted"], st["mount_point"]) == (want, want_mp)


def test_real_tmp_is_found_on_some_mount() -> None:
    import tempfile
    assert status.mount_point(tempfile.gettempdir()).startswith("/")
