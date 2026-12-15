import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
from unittest.mock import MagicMock, patch
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roll"))
sys.path.insert(1, str(ROOT))

from datacli import DataCLI, _install
from market_delta import ASSET, build_delta
from script.publish_delta import plan
from utils import get_local_data_date

DAYS = ["2025-01-03", "2025-01-06", "2025-01-07"]


def snapshot(root, count):
    for folder in ("calendars", "features/sh600000", "instruments"):
        (root / folder).mkdir(parents=True)
    (root / "calendars/day.txt").write_bytes("\n".join(DAYS[:count]).encode())
    for name in ("all", "csi300"):
        (root / f"instruments/{name}.txt").write_bytes(f"pool{count}".encode())
    (root / "features/sh600000/close.day.bin").write_bytes(b"base" + b"1234" * count)
    (root / "features/sh600000/volume.day.bin").write_bytes(bytes([count]) * 20)
    (root / f"features/sh600000/extra{count}.day.bin").write_bytes(b"value")
    return root


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def response(info=None, payload=None):
    result = MagicMock()
    stream = result.__enter__.return_value
    stream.json.return_value = info
    stream.iter_content.return_value = [payload]
    return result


def artifact(base, target, patch_file, start):
    build_delta(base, target, patch_file)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.write(patch_file, ASSET)
    payload = buf.getvalue()
    item = {"id": 1, "name": "qlib-from-" + start, "expired": False,
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
            "workflow_run": {"head_branch": "main", "repository_id": 1, "head_repository_id": 1}}
    return [response({"artifacts": [item]}), response(payload=payload)]


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("GH_TOKEN", "offline")
    with patch("datacli.requests.get") as get:
        yield get


def manifest(day):
    return {"target_trade_date": day, "release_tag": day}


def test_incremental_chain(tmp_path, offline):
    start, middle, last = [snapshot(tmp_path / str(n), n) for n in range(1, 4)]
    offline.side_effect = [
        response(manifest(DAYS[2])),
        *artifact(start, middle, tmp_path / "first", DAYS[0]),
        *artifact(middle, last, tmp_path / "second", DAYS[1]),
    ]
    cli = DataCLI(region="cn", provider_uri=start)
    cli.update()
    assert files(start) == files(last)
    assert offline.call_count == 5
    assert all("qlib_bin.tar.gz" not in c.args[0] for c in offline.call_args_list)
    assert "headers" not in offline.call_args_list[0].kwargs


@pytest.mark.parametrize("day", DAYS[:2])
def test_no_download_for_current_or_older(tmp_path, offline, day):
    root = snapshot(tmp_path / "data", 2)
    offline.return_value = response(manifest(day))
    cli = DataCLI("cn", provider_uri=root)
    assert not cli.need_update()
    cli.update()
    assert offline.call_count == 2
    assert get_local_data_date(root) == DAYS[1]


@pytest.mark.parametrize("failure", ["missing", "baseline", "checksum"])
def test_no_silent_full_download(tmp_path, offline, failure):
    base = snapshot(tmp_path / "data", 1)
    target = snapshot(tmp_path / "other", 2)
    calls = artifact(base, target, tmp_path / "delta", DAYS[0])
    if failure == "missing":
        calls = [response({"artifacts": []})]
    elif failure == "baseline":
        (base / "features/sh600000/close.day.bin").write_bytes(b"wrong123")
    else:
        calls[1] = response(payload=b"corrupt")
    before = files(base)
    offline.side_effect = [response(manifest(DAYS[1])), *calls]
    with pytest.raises((RuntimeError, ValueError)):
        DataCLI("cn", provider_uri=base).update()
    assert files(base) == before


def test_full_and_cache(tmp_path, offline):
    target = snapshot(tmp_path / "source", 2)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        archive.add(target, arcname="qlib_bin")
    payload = buf.getvalue()
    info = dict(manifest(DAYS[1]), archive_size_bytes=len(payload),
                archive_sha256="sha256:" + hashlib.sha256(payload).hexdigest())
    offline.side_effect = [response(info), response(payload=payload), response(info)]
    base = tmp_path / "行情 数据"
    cli = DataCLI("cn", provider_uri=base)
    cli.update(proxy="B")
    cli.update(full=True)
    assert files(base) == files(target)
    assert offline.call_count == 3
    assert offline.call_args_list[1].args[0].startswith("https://hk.gh-proxy.org/")


def test_locked_directory_rolls_back(tmp_path, monkeypatch):
    base = snapshot(tmp_path / "base", 1)
    target = snapshot(tmp_path / "next", 2)
    before = files(base)
    rename = Path.rename

    def locked(path, dest):
        if path == base / "features":
            raise PermissionError("locked")
        return rename(path, dest)

    monkeypatch.setattr(Path, "rename", locked)
    with pytest.raises(PermissionError):
        _install(base, target, DAYS[0])
    assert files(base) == before


def test_plan_skips_published_pair(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/demo")
    with patch("script.publish_delta.gh", side_effect=[
        "\n".join(reversed(DAYS)), json.dumps({"artifacts": [{"expired": False, "workflow_run": {
            "head_branch": "main", "head_repository_id": 1, "repository_id": 1}}]}),
        json.dumps({"artifacts": []}),
    ]):
        assert plan(2, DAYS[-1]) == [{"start": DAYS[1], "end": DAYS[2]}]


def test_calendar_blank_lines(tmp_path):
    base = snapshot(tmp_path / "base", 1)
    (base / "calendars/day.txt").write_bytes(b"2025-01-03\r\n\r\n")
    assert get_local_data_date(base) == DAYS[0]
