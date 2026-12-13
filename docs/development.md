# 开发者指南

[English](development.en.md) · [文档导航](README.md) · [项目约定](../AGENTS.md) · [领域指南](agents/domain.md)

## 从源码运行

准备 Python 3.12 和 [uv](https://docs.astral.sh/uv/)，在项目根目录安装锁定依赖并启动。

```sh
git clone https://github.com/MuZiJin701/seu-lecture-reserve-http.git
cd seu-lecture-reserve-http
uv sync --locked
uv run --locked seu-reserve
```

源码运行默认使用当前用户的 `~/.seu-reserve/`。如需让开发实例使用单独的数据目录，请通过 `uv run --locked seu-reserve --data-dir ./dev-data` 指定（可用 `--paths` 先核对路径）。 [数据目录要求](web.md#数据目录选址)

## 检查与独立打包

```sh
uv run --locked mypy seu_reserve
uv run --locked pytest -q
uv run --locked --with "pyinstaller>=6.10" python scripts/build_release.py
```

`mypy` 做静态检查，`pytest` 运行离线回归。构建先写入私有暂存目录并校验发布包（不含 `data/`）与校验值，验证通过后才原子替换整个 `dist/`；失败会保留上一份可用产物。**重新构建会清除旧 `dist/` 中的数据**：如果曾直接运行旧版产物或将 `--data-dir` 指向 `dist/` 内，请先将需要保留的文件备份到 `dist/` 之外。详见[架构决策](adr/0027-single-user-data-directory-and-release-alignment.md)。

在本机生成发布包后，可以运行 `uv run --locked python -m scripts.check_release smoke`。它用临时目录验证免安装解压包不含 `data/`、`--version`/`-v`/`--paths` 只读查询、`--data-dir` 启动、一键脚本安装、覆盖升级和用户数据保留，无需学校账号，也不会使用现有数据。发布流程要求 Windows `x86_64`、macOS `arm64`、Linux `x86_64` 与 Linux `arm64` 四个目标全部通过检查，并在 `guard` 前置核对版本号与双语 `CHANGELOG` 后才公开 Release；随后用已公开的版本、附件地址和校验值更新 Scoop 与 Homebrew。

## 维护者实盘验收

离线回归和发布包检查不代表真实学校预约成功。预约行为以真实学校响应为准。创建或取消预约须按授权执行。真实开抢验收记录验证码就绪、提交时刻、学校确认和故障恢复。 [实战证据](agents/domain.md#实战证据)

## OCR 选型与离线比较

当前继续使用锁定的 `ddddocr` 默认模型。2026-11-12 对 423 张去重历史图片（来自旧项目 1,037 张源图）做了本地离线对比：在 14 张文件名候选标签和 81 张独立 AI 视觉复核（剔除 10 张歧义图后剩 71 张清晰样本）上，现用默认模型匹配率分别为 `11/14` 和 `49/71`，RapidOCR 英文 PP-OCRv5 mobile 分别为 `8/14` 和 `33/71`，本机热推理均值分别为约 4.17 毫秒和 16.79 毫秒。

上述标签并非可靠人工真值，学校拒单也不能仅据此归因于 OCR，因此现有证据不支持直接替换默认模型；待补充可靠人工真值后再评估（当时本地对比的结论已归档于上文，不依赖被 Git 忽略的 `state/` 临时目录）。
