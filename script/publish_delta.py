"""生成并校验只读 Actions 工作流的差分附件，不创建 Release。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "roll"))
from market_delta import ASSET, apply_delta, build_delta, digest, iso, unpack

UPSTREAM = "chenditc/investment_data"


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True).strip()


def trade_date(tag: str) -> str:
    url = f"https://github.com/{UPSTREAM}/releases/download/{iso(tag)}/qlib_bin.manifest.json"
    with urlopen(url, timeout=30) as response:
        info = json.load(response)
    day = iso(info["target_trade_date"])
    if info["release_tag"] != tag or day > tag:
        raise ValueError(f"上游清单日期异常: {tag} -> {day}")
    return day


def plan(days: int, end: str) -> list[dict]:
    end = iso(end or gh("api", f"repos/{UPSTREAM}/releases/latest", "--jq", ".tag_name"))
    tags = gh("api", f"repos/{UPSTREAM}/releases?per_page=100",
              "--jq", ".[] | select(.prerelease == false and .draft == false) | .tag_name").splitlines()
    releases = sorted({iso(tag) for tag in tags if re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag) and tag <= end}, reverse=True)
    if not releases or releases[0] != end:
        raise ValueError(f"找不到截止发布日 {end}")
    # 休市期间仍有发布。优先使用交易日当天的版本，以兼容已生成的差分。
    by_day = {}
    for tag in releases:
        if len(by_day) >= days + 1 and tag < min(by_day):
            break
        day = trade_date(tag)
        if day == tag or day not in by_day:
            by_day[day] = tag
    if len(by_day) < days + 1:
        raise ValueError(f"需要 {days + 1} 个不同交易日，仅找到 {len(by_day)} 个")
    dates = sorted(by_day)[-days-1:]
    pairs = []
    for start, target in zip(dates, dates[1:]):
        endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts?name=qlib-from-{start}"
        existing = json.loads(gh("api", endpoint))["artifacts"]
        if not any(not item["expired"] and item["workflow_run"]["head_branch"] == "main"
                   and item["workflow_run"]["head_repository_id"] == item["workflow_run"]["repository_id"]
                   for item in existing):
            pairs.append({"start": start, "end": target,
                          "start_tag": by_day[start], "end_tag": by_day[target]})
    return pairs


def snapshot(folder: Path, tag: str, day: str) -> Path:
    folder.mkdir()
    gh("release", "download", tag, "--repo", UPSTREAM, "--dir", str(folder),
       "--pattern", "qlib_bin.manifest.json", "--pattern", "qlib_bin.tar.gz")
    info = json.loads((folder / "qlib_bin.manifest.json").read_bytes())
    archive = folder / "qlib_bin.tar.gz"
    if info["release_tag"] != tag or info["target_trade_date"] != day:
        raise ValueError(f"清单与计划不符，发布日 {tag}，交易日 {day}")
    if info["archive_sha256"] != "sha256:" + digest(archive):
        raise ValueError(f"上游快照 SHA256 校验失败 {tag}")
    root = unpack(archive, folder / "data", day)
    archive.unlink()
    return root


def build(start: str, end: str, start_tag: str, end_tag: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        base = snapshot(work / start, start_tag, start)
        target = snapshot(work / end, end_tag, end)
        patch = Path(ASSET)
        build_delta(base, target, patch)
        apply_delta(base, patch, work / "verify", start, end)
        print(f"{start} -> {end}: {patch.stat().st_size:,} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, choices=range(1, 21), default=1)
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--start-tag", default="")
    parser.add_argument("--end-tag", default="")
    args = parser.parse_args()
    if args.start:
        build(iso(args.start), iso(args.end), iso(args.start_tag or args.start), iso(args.end_tag or args.end))
    else:
        print("pairs=" + json.dumps(plan(args.days, args.end), separators=(",", ":")))
