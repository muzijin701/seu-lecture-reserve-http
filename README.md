# 东南大学素养讲座预约控制台

[English](README.en.md) · [文档导航](docs/README.md)

用中文网页管理多个学校账号，自动筛选讲座、检查时间冲突并预约；需要短信认证时在网页弹框中完成。

默认以**本机模式**启动（仅监听 `127.0.0.1`，终端输出带一次性令牌的启动链接，点击免密码直进控制台）；远程部署可配置为**服务器模式**（强制管理员登录，仅用于可信局域网或 VPN）。学校密码和 Cookie 明文保存在本地数据目录，访问学校使用校验证书的 HTTPS。

## 安装与启动

支持 Windows、macOS 与 Linux，推荐通过包管理器或一键脚本安装（不需要提前安装 Python 或 uv；不支持 `uv tool` 全局安装）。Linux 服务器常驻见 [systemd 部署](docs/web.md#systemd-常驻)。

### 1. 包管理器（推荐）

- **Windows (Scoop)**（程序与数据目录分离，数据统一存入 `~/.seu-reserve`）：
  ```powershell
  scoop bucket add muzijin701 https://github.com/muzijin701/scoop-bucket
  scoop install muzijin701/seu-reserve
  ```
- **macOS / Linux (Homebrew)**：
  ```sh
  brew tap muzijin701/tap
  brew install seu-reserve
  ```

### 2. 一键安装脚本

- **Windows (PowerShell)**：
  ```powershell
  irm https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.ps1 | iex
  ```
- **macOS / Linux**：
  ```sh
  curl -fsSL https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.sh | sh
  ```

### 3. GitHub Releases 便携压缩包

从 [Releases](https://github.com/MuZiJin701/seu-lecture-reserve-http/releases) 下载对应平台压缩包（`windows-x86_64`、`linux-x86_64`、`macos-arm64`）并解压即可运行。压缩包内置空 `data/` 目录，默认直接命中**便携目录**，可整包随拷随走。

### 4. 源码运行（开发／Linux `systemd`）

准备 Python 3.12 和 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/MuZiJin701/seu-lecture-reserve-http.git
cd seu-lecture-reserve-http
uv sync --locked
uv run --locked seu-reserve
```

### 启动与目录说明

安装或同步完成后直接运行：

```bash
seu-reserve
# 可选：自动在默认浏览器中打开启动链接
seu-reserve --open
```

首次启动会在数据目录自动生成 `config.json`。终端会输出本机访问链接（例如 `http://127.0.0.1:8080/?token=...`），点击链接即可直接进入主界面；需要远程访问与管理员登录时，在 `config.json` 中切换为服务器模式并配置管理员账号（见 [Web 操作与部署](docs/web.md#配置与启动)）。

所有配置和本地数据（`config.json`、`accounts.sqlite3`、`manager.lock`、`accounts/`）统一存放在同一个**数据目录**内，按以下顺序自动选址（不提供命令行指定目录参数）：

1. **便携目录（最高优先）**：程序旁边存在可写的 `data/` 目录（仅 GitHub Releases 便携压缩包自带此目录，或源码运行时在仓库根目录手动创建 `data/`）。
2. **用户目录**：`~/.seu-reserve`（Scoop、Homebrew、一键安装脚本均默认分离程序目录与数据目录，移除安装目录内的 `data/` 并统一使用 `~/.seu-reserve`；两级均不可写时直接报错停止，不再回落系统标准目录）。

> [!NOTE]
> 本版本统一使用 `config.json` 与上述数据目录结构，**不兼容旧的 `.env` 配置文件及旧 `state/` 目录**，也不做自动迁移。

## 使用

按下面四步即可挂机自动预约：

1. **点击启动链接进入控制台**（服务器模式请用管理员账号登录），点击新增学校账号，填好显示名称、一卡通号和学校密码。
2. **勾选筛选条件**：选择想约的讲座类别、线上／线下以及允许的线下校区，按需填写收信邮箱后保存。**不选校区就不会预约线下场次**，收信邮箱留空则不发邮件；公共发信邮箱（SMTP）与备用网关 IP 可在左侧栏「系统设置」中配置并自动同步到 `config.json`。
3. **启动并完成短信认证**：点击“启动预约”。页面弹出短信认证框时，点击发送短信并输入六位验证码。
4. **挂机等待自动开抢**：看到运行记录正常查出活动即已就绪。关闭网页（服务器模式下或退出登录）后任务仍在后台运行，直到按 `Ctrl+C` 结束进程或点击“停止”。停止或删除本地账号**不会**取消学校已有预约。

日常使用需了解的几点：

- **开抢前会自动热身**：排程以运行程序的机器时钟为准（开抢前请先校时）。有近场待抢活动时，开放前 30 分钟至 30 秒内后台会随机轻触接口保持连接不断开；开放前 10 秒进入快抢期，自动取新验证码、刷新已约清单并预热提交连接；到点立刻尝试提交。详细时间线见[预约查询策略](docs/thread-query-strategy.md)。
- **预约成功怎么判定**：只有学校返回 `code=0` 且 `datas=1`（含对应字符串）才确认成功。失败或回执不明会记入记录并在下一轮继续；如果还没发到学校就建连失败，会保留刚取好的验证码直接复用。
- **参考目标与继续运行**：参考目标是 8 场有效正式讲座（心理健康、法律、艺术各至少 1 场，不要求打卡，沙龙不计数）。**达标后任务仍会继续预约**，最终学分以学校认定为准。

管理台为单页界面：左侧固定显示账号侧栏（可上下滚动，选中账号高亮），右侧固定显示**配置、运行记录、活动、我的活动、接口响应**五个区域（各区域内部滚动，页面整体也可滚动）。活动与我的活动只读；接口响应区域可展开查看四个学校接口的最近完整返回，自动刷新不会关闭已展开内容，凭据与会话票据自动脱敏。

手机端在账号状态栏提供直达运行记录、活动、我的活动和接口响应的链接。

| 你想做什么 | 看这里 |
| --- | --- |
| 添加账号、处理短信、备份、升级或部署 | [Web 操作与部署](docs/web.md) |
| 修改配置、设置邮箱或处理报错 | [使用指南](docs/usage.md) |
| 看懂开抢时间线、连接保活、预热和失败恢复 | [预约查询策略](docs/thread-query-strategy.md) |
| 核对筛选、计数、冲突和成功条件 | [业务规则](docs/requirements.md) |

从旧状态格式升级前先停服、备份。[状态版本 3 的升级说明](docs/web.md#更新已有部署)只要求处理不兼容的旧数据，普通更新无需反复清空账号。

## 实战状态与开发

11 月 15 日（`a23f139`）两个账号共四笔首发成功，11 月 16 日（`5e4c82e`）两个账号共两笔首发成功。11 月 19 日同一版本开抢时，两路预热均超时，唯一一次提交因 TLS 握手超时未发出。[实战开抢记录](docs/acceptance/opening-runs.md)

11 月 24 日（`f616985`）单账号实盘连约两场线上讲座首发全中，保活、预热、补码与提交全程复用连接、零冷建连；12 月 1 日实盘进一步验证了 `T−30 分钟` 至 `T−30 秒` 随机保活、首份快照短轮查与 `T+50ms` 本机开放兜底（`T+0.089s` 首发通过开放检查、全程零冷建连），并据此补齐违约禁约停机与提交限流归类（见 [ADR-0021](docs/adr/0021-submission-restriction-and-rate-limit.md)）。`T+50ms` 成功回执、多账号高峰与故障路径仍待后续实盘验证。[当前验证状态](docs/acceptance/validation-status.md)

开发检查见[使用指南](docs/usage.md#开发检查与真实学校测试)，名词见[术语表](GLOSSARY.md)，设计取舍和历史实战从[文档导航](docs/README.md)进入。旧方案通过 Git 追溯。
