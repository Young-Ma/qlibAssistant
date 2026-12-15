# QlibAssistant 开发指南

本指南适用于整个仓库。项目使用 Microsoft Qlib 生成沪深 300 股票评分，并通过复盘、回测和 VitePress 页面展示结果。修改前阅读相关模块的 `GEMINI.md`。文档与实现不一致时，先核对入口代码、配置和 `.github/workflows/`，避免依据旧说明改变业务行为。

## 选择入口

- 日常数据更新、滚动训练和选股从 `roll/roll.py` 的 `RollingTrader` 进入。先读 `roll/GEMINI.md`。数据同步见 `datacli.py`，训练见 `traincli.py`，筛选与集成见 `modelcli.py`，复盘见 `model_review.py`，模型归档见 `model_backup.py`。
- 定期重训和分段预测从 `walk_forward/wf_cli.py` 进入。先读 `walk_forward/GEMINI.md`。保持该模块独立，避免导入 `roll/` 的业务代码。配置位于根目录的 `walk_forward_config.yaml`。
- 仪表盘从 `page/script/gen_page.py` 生成内容。修改展示时优先改生成脚本、模板或组件。调整 CSV 文件名、列名或日期格式时，同步检查复盘、页面和工作流的读取逻辑。

## 开发约束

- 兼容 Windows 和 Linux。用 `pathlib.Path` 拼接路径，用 `expanduser()` 展开 `~`。迁移 MLflow 的 `mlruns` 后，使用 `roll/utils.py` 的 `fix_mlflow_paths` 修复路径。
- 沿用 Python Fire 的命令结构和类型注解。`roll` 配置按命令行参数、`roll/config.yaml`、代码默认值的顺序取值。新增模型超参数集中放在 `roll/myconfig.py`。
- 按需初始化 Qlib。训练必须在独立子进程中执行，复用已有进程入口。`walk_forward` 的推理也在子进程中执行，避免在调度模块顶层导入 Qlib。
- 保护本地行情、MLflow 实验和已有结果。常规验证使用临时目录和模拟数据。提交前检查差异，排除无关的 `model_pkl/`、`backtest_csv/`、`qlib_score_csv/`、`review_csv/`、`walk_forward_output/`、`wf_state.json` 和日志变更。

## 量化逻辑

- T 日评分对应从 T+1 收盘到 T+2 收盘的收益，标签为 `Ref($close, -2)/Ref($close, -1) - 1`。按交易日计算偏移，避免未来收益进入特征、拟合或当期模型筛选。
- `script/run.py` 当前依次调用 XGBoost、Linear、DoubleEnsemble、LightGBM 和 CatBoost。每次 `start_custom` 生成 1 至 5 年的回溯窗口。实际入选数量取决于训练结果和筛选条件。
- `roll` 根据 IC、ICIR、Rank IC、Rank ICIR 等指标筛选 Recorder。按 Rank ICIR 归一化分配权重，总和为零时等权。分组内权重和为零时取评分算术平均。`walk_forward` 按日期和证券代码对各任务评分取算术平均。
- 修改前向回测时，核对 `walk_forward/utils/calendar.py` 和 `walk_forward/core/task_builder.py` 的日期边界。训练和验证可用数据截至重训日前第 3 个交易日，训练集结束时间早于验证集开始时间。通过 `walk_forward/core/state.py` 维护重训日期与 run ID 的映射，恢复运行时校验模型产物。

## 开发与验证

从仓库根目录执行，Python 版本与 CI 保持一致（3.12）。建议使用独立虚拟环境。

```sh
python -m pip install -r requirements.txt
python -m pip install pytest pytest-cov
python -m pytest tests/test_roll.py
python -m pytest --cov=. --cov-report=xml
```

Windows 和 Linux CI 都运行测试。`tests/test_platform.py` 包含 GBK 输出、模型迁移和合成数据子进程训练与推理测试。先运行与改动对应的测试，再按影响范围运行全套。配置合并参考 `tests/test_roll.py`，集成逻辑参考 `tests/test_model.py`。修改时间窗口、权重或续跑逻辑时，补充交易日边界、零权重或缺失产物的回归用例。说明实际运行的检查和未验证的部分。

页面验证在 `page/` 下执行 `npm ci` 和 `npm run docs:build`，本地预览用 `npm run docs:dev`。构建和开发命令都会先运行 Python 生成脚本。

## 业务命令

以下命令按需单独执行，可能联网、耗时训练或写入本地数据。运行前核对配置中的行情路径、实验目录和输出位置。

下列示例在 `roll/` 目录执行。也可在仓库根目录用 `python roll/roll.py` 和 `python script/run.py` 启动，默认配置固定为 `roll/config.yaml`。批量训练和解压已有模型是两种获取模型的方式。

```sh
# 更新行情
python roll.py data update
# 获取模型，以下两条任选其一
python ../script/run.py
python roll.py model decompress_mlruns
# 生成评分、复盘和回测
python roll.py model selection
python roll.py model review
python roll.py model backtest
```

前向回测在仓库根目录执行。`run` 执行重训和预测，`analyze` 分析已有预测结果。

```sh
python -m walk_forward.wf_cli run
python -m walk_forward.wf_cli analyze
```
