"""生成并校验只读 Actions 工作流的差分附件，不创建 Release。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "roll"))
from market_delta import ASSET, apply_delta, build_delta, digest, iso, unpack

UPSTREAM = "chenditc/investment_data"


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True).strip()


def plan(days: int, end: str) -> list[dict]:
    end = iso(end or gh("api", f"repos/{UPSTREAM}/releases/latest", "--jq", ".tag_name"))
    tags = gh("api", f"repos/{UPSTREAM}/releases?per_page=100",
              "--jq", ".[] | select(.prerelease == false and .draft == false) | .tag_name").splitlines()
    dates = sorted({iso(tag) for tag in tags if re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag) and tag <= end})
    if len(dates) <= days or dates[-1] != end:
        raise ValueError("可用的上游日期不足，请检查截止日及回补天数")
    pairs = []
    for start, target in zip(dates[-days-1:-1], dates[-days:]):
        endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts?name=qlib-from-{start}"
        existing = json.loads(gh("api", endpoint))["artifacts"]
        if not any(not item["expired"] and item["workflow_run"]["head_branch"] == "main"
                   and item["workflow_run"]["head_repository_id"] == item["workflow_run"]["repository_id"]
                   for item in existing):
            pairs.append({"start": start, "end": target})
    return pairs


def snapshot(folder: Path, tag: str) -> Path:
    folder.mkdir()
    gh("release", "download", tag, "--repo", UPSTREAM, "--dir", str(folder),
       "--pattern", "qlib_bin.manifest.json", "--pattern", "qlib_bin.tar.gz")
    info = json.loads((folder / "qlib_bin.manifest.json").read_bytes())
    archive = folder / "qlib_bin.tar.gz"
    if (info["release_tag"] != tag or info["target_trade_date"] != tag
            or info["archive_sha256"] != "sha256:" + digest(archive)):
        raise ValueError(f"上游快照校验失败 {tag}")
    root = unpack(archive, folder / "data", tag)
    archive.unlink()
    return root


def build(start: str, end: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        base = snapshot(work / start, start)
        target = snapshot(work / end, end)
        patch = Path(ASSET)
        build_delta(base, target, patch)
        apply_delta(base, patch, work / "verify", start, end)
        print(f"{start} -> {end}: {patch.stat().st_size:,} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, choices=range(1, 21), default=1)
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    args = parser.parse_args()
    if args.start:
        build(iso(args.start), iso(args.end))
    else:
        print("pairs=" + json.dumps(plan(args.days, args.end), separators=(",", ":")))
