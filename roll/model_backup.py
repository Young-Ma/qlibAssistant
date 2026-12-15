from pathlib import Path
import tarfile

from utils import BACKUP_DIR, fix_mlflow_paths, get_local_data_date


def compress_mlruns(provider_uri: str, uri_folder: str = "~/.qlibAssistant/mlruns") -> None:
    """归档时统一使用 mlruns 作为顶层目录。"""
    source = Path(uri_folder).expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(source)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = get_local_data_date(provider_uri).strip()
    if not timestamp:
        raise ValueError("无法确定模型归档日期")
    archive = BACKUP_DIR / f"mlruns_{timestamp}.tar.gz"
    print(f"正在打包: {source} -> {archive.name}")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(source, arcname="mlruns")
    print("压缩完成。")


def decompress_mlruns(uri_folder: str = "~/.qlibAssistant/mlruns") -> None:
    """恢复归档到配置的实验目录，并立即修复本地元数据。"""
    target = Path(uri_folder).expanduser().resolve()
    archives = sorted(BACKUP_DIR.glob("mlruns_*.tar.gz"))
    if not archives:
        raise FileNotFoundError(f"未找到模型归档: {BACKUP_DIR}")
    target.mkdir(parents=True, exist_ok=True)

    def strip_root(member: tarfile.TarInfo, dest: str):
        if not member.name.startswith("mlruns/") or not (member.isdir() or member.isfile()):
            return None
        return tarfile.data_filter(member.replace(name=member.name[len("mlruns/"):]), dest)

    for archive in archives:
        print(f"正在解压: {archive.name} -> {target}")
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(path=target, filter=strip_root)
    fix_mlflow_paths(str(target))
    print("恢复完成。")
