import os
from datetime import datetime
from pathlib import Path

import pytest

from app import db


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    path = tmp_path / "data"
    monkeypatch.setenv("TAHAKKUK_DATA_DIR", str(path))
    db.init()
    return path


def make_file(path: Path, when: datetime, size: int = 100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    ts = when.timestamp()
    os.utime(path, (ts, ts))
    return path


@pytest.fixture
def zirvedata(tmp_path):
    root = tmp_path / "zirvedata"
    root.mkdir()
    return root
