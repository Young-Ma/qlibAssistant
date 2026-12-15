"""Qlib 快照差分格式与校验。CI 和客户端共用，仅依赖标准库。"""
import gzip
import hashlib
import json
import re
import tarfile
from datetime import date
from pathlib import Path

PARTS = ("calendars", "features", "instruments")
ASSET = "qlib-v1.gz"


def iso(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"无效日期 {value}")
    return value


def calendar(root: Path) -> list[str]:
    days = (root / "calendars/day.txt").read_text(encoding="utf-8-sig").splitlines()
    return [iso(d.strip()) for d in days if d.strip()]


def check_snapshot(root: Path, expected: str) -> None:
    days = calendar(root)
    if not days or days[-1] != expected or days != sorted(set(days)):
        raise ValueError(f"行情日历不匹配，预期 {expected}")
    for name in ("all", "csi300"):
        if not (root / f"instruments/{name}.txt").stat().st_size:
            raise ValueError(f"股票池为空: {name}")
    if not any(p.stat().st_size > 4 for p in (root / "features").glob("*/close.day.bin")):
        raise ValueError("缺少收盘价数据")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack(archive: Path, dest: Path, expected: str) -> Path:
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not (member.isfile() or member.isdir()):
                raise ValueError(f"不支持的归档成员 {member.name}")
            tar.extract(member, dest, filter="data")
    root = dest / "qlib_bin"
    check_snapshot(root, expected)
    return root


def _path(root: Path, name: str) -> Path:
    parts = name.split("/")
    if parts[0] not in PARTS or len(parts) < 2 or any(
        not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) or part.endswith(".")
        for part in parts
    ):
        raise ValueError(f"无效的行情文件名 {name}")
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"行情文件越界 {name}")
    return path


def _prefix(before: bytes, after: bytes) -> int:
    # 日线通常只追加 4 字节。历史修订时，从首个不同字节开始替换。
    if after.startswith(before):
        return len(before)
    lo, hi = 0, min(len(before), len(after))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if before[:mid] == after[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _record(tree, name: str, content: bytes) -> None:
    tree.update(name.encode() + b"\0" + hashlib.sha256(content).digest())


def build_delta(base: Path, target: Path, output: Path) -> None:
    start, end = calendar(base)[-1], calendar(target)[-1]
    if calendar(target)[-2:] != [start, end] or start >= end:
        raise ValueError("差分必须覆盖相邻交易日")
    check_snapshot(base, start)
    check_snapshot(target, end)
    tree = hashlib.sha256()
    with gzip.open(output, "wb", compresslevel=6) as out:
        out.write(f"QLIB1 {start} {end}\n".encode())
        for part in PARTS:
            for file in sorted((target / part).rglob("*")):
                if not file.is_file():
                    continue
                name = file.relative_to(target).as_posix()
                old = _path(base, name)
                before = old.read_bytes() if old.is_file() else b""
                after = file.read_bytes()
                keep = _prefix(before, after)
                out.write(json.dumps([name, keep, len(after) - keep]).encode() + b"\n")
                out.write(after[keep:])
                _record(tree, name, after)
        out.write(f"END {tree.hexdigest()}\n".encode())


def apply_delta(base: Path, patch: Path, target: Path, start: str, latest: str) -> str:
    """重建全新快照并校验全部文件，绝不原地修改基线。"""
    tree = hashlib.sha256()
    target.mkdir()
    with gzip.open(patch, "rb") as stream:
        version, source, end = stream.readline(128).decode().split()
        if version != "QLIB1" or source != start or not start < iso(end) <= latest:
            raise ValueError("差分版本或日期不匹配")
        while True:
            line = stream.readline(1024)
            if line.startswith(b"END "):
                if line != f"END {tree.hexdigest()}\n".encode() or stream.read(1):
                    raise ValueError("重建结果校验失败，请检查本地基线或使用 --full")
                break
            name, keep, size = json.loads(line)
            if not (0 <= keep <= 128 * 1024**2 and 0 <= size <= 128 * 1024**2):
                raise ValueError("差分记录长度无效")
            old = _path(base, name)
            prefix = old.read_bytes()[:keep] if keep else b""
            tail = stream.read(size)
            if len(prefix) != keep or len(tail) != size:
                raise ValueError(f"差分或基线不完整: {name}")
            dest = _path(target, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                out.write(prefix + tail)
            _record(tree, name, prefix + tail)
    check_snapshot(target, end)
    if calendar(target)[-2:] != [start, end]:
        raise ValueError("交易日不连续")
    return end
