import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
import pandas as pd
from qlib.data.dataset import Dataset

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roll"))
sys.path.insert(1, str(ROOT))

from roll import RollingTrader
from script.run import run_batch_experiments
from traincli import TrainCLI, run_train_blocking
from utils import append_to_file, fix_mlflow_paths
from walk_forward.core.predict import run_predict_process
from walk_forward.core.state import WFStateManager


class TinyDataset(Dataset):
    """无需行情下载，用可精确验证的线性关系测试训练和推理。"""

    def __init__(self, segments):
        self.segments = segments

    def prepare(self, segment, **kwargs):
        if segment == "test":
            return pd.DataFrame({"x": [4.0]})
        return pd.DataFrame({("feature", "x"): [1., 2., 3.], ("label", "y"): [2., 4., 6.]})


def test_spawn_train_and_predict(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = tmp_path / "实验 目录"
    provider = tmp_path / "data"
    provider.mkdir()
    task = {
        "model": {"class": "LinearModel", "module_path": "qlib.contrib.model.linear"},
        "dataset": {"class": "TinyDataset", "module_path": __name__, "kwargs": {"segments": {}}},
    }
    assert run_train_blocking(task, "smoke", "cn", uri_folder=str(store), provider_uri=str(provider))
    (model,) = store.glob("*/*/artifacts/params.pkl")
    config = {
        "provider_uri": str(provider), "region": "cn",
        "exp_manager": {
            "class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
            "kwargs": {"uri": store.as_uri(), "default_exp_name": "Default"},
        },
    }
    scores = run_predict_process(task, "smoke", model.parents[1].name, "2025-01-02", "2025-01-03", config)
    assert scores.tolist() == pytest.approx([8.0])


def test_gbk_restore_from_unrelated_directory(tmp_path, monkeypatch):
    import model_backup

    repo = tmp_path / "项目 副本"
    shutil.copytree(ROOT / "roll", repo / "roll", ignore=shutil.ignore_patterns("__pycache__", "home"))
    monkeypatch.setattr(model_backup, "BACKUP_DIR", repo / "model_pkl")
    monkeypatch.setattr(model_backup, "get_local_data_date", lambda _: "2025-01-02")
    source = tmp_path / "source"
    source.mkdir()
    (source / "sample").write_bytes(b"model")
    model_backup.compress_mlruns("unused", str(source))
    target = tmp_path / "模型 目录"
    env = dict(os.environ, PYTHONIOENCODING="gbk", HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run(
        [sys.executable, str(repo / "roll/roll.py"), f"--uri_folder={target}", "model", "decompress_mlruns"],
        cwd=tmp_path, env=env, capture_output=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr.decode("gbk", errors="replace")
    assert (target / "sample").read_bytes() == b"model"


def test_config_outside_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch("roll.fix_mlflow_paths") as repair, patch("roll.get_local_data_date", return_value="2025-01-01"):
        trader = RollingTrader(uri_folder=str(tmp_path))
        repair.assert_not_called()
        with patch("roll.ModelCLI"):
            _ = trader.model
    assert trader.config_path == ROOT / "roll/config.yaml"
    assert trader.stock_pool == "csi300"
    repair.assert_called_once_with(str(tmp_path))


@pytest.mark.parametrize("source", ["file:///home/runner/mlruns", "file:///C:/Users/old/mlruns"])
def test_relocate_store(tmp_path, source):
    root = tmp_path / "模型 目录"
    run = root / "123/abc"
    run.mkdir(parents=True)
    exp_meta = run.parent / "meta.yaml"
    meta = run / "meta.yaml"
    exp_meta.write_text(f"artifact_location: {source}/123\n", encoding="utf8")
    meta.write_text(f"run_id: abc\nartifact_uri: {source}/123/abc/artifacts\n", encoding="utf8")
    fix_mlflow_paths(str(root))
    assert yaml.safe_load(exp_meta.read_text(encoding="utf8"))["artifact_location"] == run.parent.as_uri()
    assert yaml.safe_load(meta.read_text(encoding="utf8")) == {
        "run_id": "abc", "artifact_uri": (run / "artifacts").as_uri()
    }
    meta.write_text("artifact_uri: s3://bucket/123/abc/artifacts", encoding="utf8")
    fix_mlflow_paths(str(root))
    assert meta.read_text(encoding="utf8").startswith("artifact_uri: s3://")


def test_report_failure_is_visible(tmp_path):
    with pytest.raises(FileNotFoundError):
        append_to_file(tmp_path / "missing/report.md", "内容", "w")


def test_failed_training_stops_command():
    cli = TrainCLI.__new__(TrainCLI)
    cli.region, cli.step = "cn", 60
    cli.kwargs = dict(pfx_name="p", sfx_name="s", rolling_type="custom")
    task = {"model": {"class": "Linear"}, "dataset": {"kwargs": {
        "handler": {"class": "Alpha158", "kwargs": {"instruments": "csi300"}},
        "segments": {"train": ("2020-01-01", "2020-12-31")},
    }}}
    with patch("traincli.R"), patch("traincli.TrainerR"), patch("traincli.run_train_blocking", return_value=False):
        with pytest.raises(RuntimeError, match="训练失败"):
            cli.task_training([task])


def test_batch_reports_failures_after_remaining_tasks():
    with patch("script.run.subprocess.run", side_effect=[subprocess.CalledProcessError(1, "train")] + [None] * 4) as run:
        with pytest.raises(RuntimeError, match="XGBoost"):
            run_batch_experiments()
    assert run.call_count == 5
    assert run.call_args.args[0][:2] == [sys.executable, str(ROOT / "roll/roll.py")]
    assert run.call_args.kwargs == {"cwd": ROOT / "roll", "check": True}


def test_missing_models_trigger_retraining(tmp_path):
    root = tmp_path / "store"
    state = WFStateManager(str(tmp_path / "wf_state.json"), str(root))
    state.save_retrain_event("2025-01-01", {"model": "old"})
    assert not state.verify_consistency()
    assert not state.history
    artifact = root / "1/new/artifacts/params.pkl"
    artifact.parent.mkdir(parents=True)
    artifact.touch()
    state.save_retrain_event("2025-01-01", {"model": "new"})
    assert state.verify_consistency()
    artifact.unlink()
    assert not state.verify_consistency()


def test_failed_prediction_is_visible():
    with patch("walk_forward.core.predict.multiprocessing.Process", return_value=MagicMock(exitcode=1)):
        with pytest.raises(RuntimeError, match="推理子进程失败"):
            run_predict_process({}, "exp", "id", "2025-01-01", "2025-01-02", {})
