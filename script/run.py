import itertools
import sys
from pathlib import Path
import subprocess
import time
from loguru import logger

def run_batch_experiments() -> None:
    # 1. 定义参数列表
    model_names = ["XGBoost", "Linear", "DoubleEnsemble", "LightGBM", "CatBoost"]
    dataset_names = ["Alpha158"] #, "Alpha360"]
    stock_pools = ["csi300"] #, "csi500"]
    rolling_types = ["custom"]

    # 2. 生成所有组合 (笛卡尔积)
    roll_dir = Path(__file__).resolve().parents[1] / "roll"
    failures = []
    combinations = list(itertools.product(model_names, dataset_names, stock_pools, rolling_types))

    total_tasks = len(combinations)
    logger.info(f"总共生成了 {total_tasks} 个组合任务，准备顺序执行...\n")

    # 3. 顺序执行
    for i, (model, dataset, pool, r_type) in enumerate(combinations, start=1):

        cmd = [
            sys.executable, str(roll_dir / "roll.py"), "--pfx_name=EXP",
            f"--model_name={model}", f"--dataset_name={dataset}",
            f"--stock_pool={pool}", f"--rolling_type={r_type}", "train", "start_custom",
        ]
        logger.info(f"[{i}/{total_tasks}] 开始训练 {model}")
        start_time = time.monotonic()
        try:
            subprocess.run(cmd, cwd=roll_dir, check=True)
        except subprocess.CalledProcessError as exc:
            logger.error(f"{model} 训练失败，退出码 {exc.returncode}")
            failures.append(model)
        else:
            logger.info(f"{model} 耗时 {time.monotonic() - start_time:.2f} 秒")

    if failures:
        raise RuntimeError(f"批量训练失败: {', '.join(failures)}")


if __name__ == "__main__":
    run_batch_experiments()
