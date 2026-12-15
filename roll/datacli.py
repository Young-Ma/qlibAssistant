"""按上游清单检查行情，优先使用本仓库的逐交易日差分。"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from loguru import logger
import requests

from market_delta import ASSET, PARTS, apply_delta, check_snapshot, digest, iso, unpack
from utils import get_local_data_date

UPSTREAM = "https://github.com/chenditc/investment_data/releases"
PROXIES = {
    "A": "https://gh-proxy.org/",
    "B": "https://hk.gh-proxy.org/",
    "C": "https://cdn.gh-proxy.org/",
    "D": "https://edgeone.gh-proxy.org/",
    "E": "",
}


def _download(url: str, dest: Path, expected: str, headers=None) -> None:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", expected):
        raise ValueError("缺少有效 SHA256")
    with requests.get(url, stream=True, timeout=(10, 300), headers=headers) as response:
        response.raise_for_status()
        with dest.open("wb") as out:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                out.write(chunk)
    if "sha256:" + digest(dest) != expected:
        raise ValueError("下载的文件 SHA256 校验失败")


def _manifest(prefix: str) -> dict:
    url = f"{prefix}{UPSTREAM}/latest/download/qlib_bin.manifest.json"
    with requests.get(url, timeout=(10, 30)) as response:
        response.raise_for_status()
        info = response.json()
    iso(info["target_trade_date"])
    iso(info["release_tag"])
    return info


def _full(prefix: str, info: dict, work: Path) -> Path:
    cache = Path.home() / "tmp/qlib_bin.tar.gz"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if (cache.is_file() and cache.stat().st_size == info["archive_size_bytes"]
            and "sha256:" + digest(cache) == info["archive_sha256"]):
        logger.info("复用校验通过的本地行情包")
    else:
        url = f"{prefix}{UPSTREAM}/download/{info['release_tag']}/qlib_bin.tar.gz"
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            part = Path(tmp) / "download"
            _download(url, part, info["archive_sha256"])
            part.replace(cache)
    return unpack(cache, work / "full", info["target_trade_date"])


def _artifact(repo: str, start: str, work: Path) -> Path:
    # 凭证只发送给 GitHub API，绝不发送给下载代理。
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("差分仓库名无效")
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token and shutil.which("gh"):
        result = subprocess.run(["gh", "auth", "token", "--hostname", "github.com"],
                                text=True, capture_output=True)
        if result.returncode == 0:
            token = result.stdout.strip()
    if not token:
        raise RuntimeError("差分需要 GH_TOKEN (Actions 只读) 或 gh auth login；全量更新请显式指定 --full")
    headers = {"Authorization": f"Bearer {token}"}
    api = f"https://api.github.com/repos/{repo}/actions/artifacts"
    with requests.get(api, params={"name": f"qlib-from-{start}"},
                      headers=headers, timeout=(10, 30)) as response:
        response.raise_for_status()
        items = response.json()["artifacts"]
    item = next((a for a in items if not a["expired"] and a["name"] == f"qlib-from-{start}"
                 and a["workflow_run"]["head_branch"] == "main"
                 and a["workflow_run"]["head_repository_id"] == a["workflow_run"]["repository_id"]), None)
    if item is None:
        raise RuntimeError(f"缺少从 {start} 开始的差分，请回补 CI 或显式指定 --full")
    archive = work / "artifact.zip"
    _download(f"{api}/{int(item['id'])}/zip", archive, item["digest"], headers)
    patch = work / ASSET
    with zipfile.ZipFile(archive) as bundle, bundle.open(ASSET) as src, patch.open("wb") as out:
        shutil.copyfileobj(src, out)
    return patch


def _install(root: Path, snapshot: Path, start: str) -> None:
    # 同卷切换，只替换 Qlib 管理的三个目录。备份在临时区外，回滚失败时也可恢复。
    root.mkdir(parents=True, exist_ok=True)
    backup = root.parent / f".{root.name}.update-backup"
    backup.mkdir()
    moved = []
    installed = []
    try:
        if get_local_data_date(root) != start:
            raise RuntimeError("本地行情已变化，请重新执行更新")
        for name in PARTS:
            if (root / name).exists():
                (root / name).rename(backup / name)
                moved.append(name)
            (snapshot / name).rename(root / name)
            installed.append(name)
    except BaseException:
        for name in reversed(installed):
            (root / name).rename(snapshot / name)
        for name in moved:
            (backup / name).rename(root / name)
        backup.rmdir()
        raise
    shutil.rmtree(backup)


class DataCLI:
    def __init__(self, region: str, **kwargs):
        self.region = region
        self.kwargs = kwargs

    def need_update(self, proxy: str = "A") -> bool:
        """比较实际已发布的行情日期，不依赖交易日历服务。"""
        info = _manifest(PROXIES.get(proxy.upper(), proxy))
        local = get_local_data_date(self.kwargs["provider_uri"])
        return not local or iso(local) < info["target_trade_date"]

    def update(self, proxy: str = "A", full: bool = False) -> None:
        """首次安装获取全量包；已有行情逐日更新。--full 显式重建。"""
        prefix = PROXIES.get(proxy.upper(), proxy)
        info = _manifest(prefix)
        latest = info["target_trade_date"]
        root = Path(self.kwargs["provider_uri"]).expanduser().resolve()
        start = get_local_data_date(root)
        if start and iso(start) > latest:
            logger.warning(f"本地 {start} 领先发布版本 {latest}，拒绝回退")
            return
        if start == latest and not full:
            check_snapshot(root, start)
            logger.info(f"已是最新发布版本 {latest}")
            return
        if not start and not full and any((root / part).exists() for part in PARTS):
            raise ValueError("已有行情但缺少日历，检查目录后可用 --full 重建")
        root.parent.mkdir(parents=True, exist_ok=True)
        repo = self.kwargs.get("delta_repo", "Young-Ma/qlibAssistant")
        while True:
            with tempfile.TemporaryDirectory(dir=root.parent, prefix=".qlib-") as tmp:
                work = Path(tmp)
                if full or not start:
                    snapshot = _full(prefix, info, work)
                    end = latest
                else:
                    patch = _artifact(repo, start, work)
                    snapshot = work / "next"
                    end = apply_delta(root, patch, snapshot, start, latest)
                    logger.info(f"差分 {start} → {end}，{patch.stat().st_size:,} 字节")
                _install(root, snapshot, start)
            logger.info(f"已更新至 {end}")
            if end == latest:
                return
            start = end

    def status(self) -> None:
        logger.info(f"Checking local data status... {get_local_data_date(self.kwargs['provider_uri'])}")
