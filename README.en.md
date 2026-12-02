# SEU Lecture Reservation Console

[中文](README.md) · [Documentation index](docs/README.md)

Manage university accounts from a Chinese-language web console. The client filters lectures, checks schedule conflicts, and books eligible activities automatically; SMS verification is completed in the console dialog.

By default it starts in **local mode** (binds only `127.0.0.1` and prints a clickable tokenized launch URL in the terminal so you enter the dashboard without a password). Remote deployments can switch to **server mode** with mandatory administrator login (trusted LAN or VPN only). University passwords and cookies are stored locally in plaintext; requests to the university use certificate-verified HTTPS.

## Install and start

Standalone bundles run on Windows, macOS, and Linux with no separate Python or uv setup required (global `uv tool` installation is not supported). For continuous Linux server deployment, see the [systemd guide](docs/web.md#systemd-常驻).

### 1. Package Managers (Recommended)

- **Windows (Scoop)** (separates program files from user data in `~/.seu-reserve`):
  ```powershell
  scoop bucket add muzijin701 https://github.com/muzijin701/scoop-bucket
  scoop install muzijin701/seu-reserve
  ```
- **macOS / Linux (Homebrew)**:
  ```sh
  brew tap muzijin701/tap
  brew install seu-reserve
  ```

### 2. One-Line Install Scripts

- **Windows (PowerShell)**:
  ```powershell
  irm https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.ps1 | iex
  ```
- **macOS / Linux**:
  ```sh
  curl -fsSL https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.sh | sh
  ```

### 3. Portable Archives (GitHub Releases)

Download the archive for your platform (`windows-x86_64`, `linux-x86_64`, `macos-arm64`) from [Releases](https://github.com/MuZiJin701/seu-lecture-reserve-http/releases) and extract it. Each archive ships with an empty `data/` folder so it uses the **portable directory** out of the box.

### 4. From Source (Development / Linux `systemd`)

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/MuZiJin701/seu-lecture-reserve-http.git
cd seu-lecture-reserve-http
uv sync --locked
uv run --locked seu-reserve
```

### Running & Data Directory

Start the console:

```bash
seu-reserve
# Optional: automatically open the launch link in your default browser
seu-reserve --open
```

On first run, a default `config.json` is created in the data directory. Click the printed terminal link (for example `http://127.0.0.1:8080/?token=...`) to enter the console directly. To enable remote listening and administrator sign-in, switch to server mode in `config.json` (see [Web configuration](docs/web.md#配置与启动)).

All configuration and state (`config.json`, `accounts.sqlite3`, `manager.lock`, `accounts/`) live in one **data directory**, resolved automatically in this order (no CLI directory override is provided):

1. **Portable directory (highest priority)**: a writable `data/` folder next to the program (bundled in portable GitHub Release archives, or `<repo>/data/` when created manually from source).
2. **User home directory**: `~/.seu-reserve` (default for Scoop, Homebrew, and one-line installers, which separate program files from data by removing `data/` during installation; fails directly if neither tier is writable, with no OS-standard fallback).

> [!NOTE]
> This version uses `config.json` and the layout above, and is **not compatible with legacy `.env` files or legacy `state/` directories** (no automatic migration is performed).

## Use

Follow four steps to start automatic booking:

1. **Open the launch link** (or sign in as an administrator in server mode) and add a university account (display name, student ID, and password).
2. **Choose filters and save**: Select lecture categories, online/offline options, allowed offline campuses, and an optional recipient email, then save. **No selected campus means no offline bookings**, and an empty email disables notifications. Global SMTP settings and fallback gateway IP can be edited in the sidebar's System Settings dialog (synced to `config.json`).
3. **Start and finish SMS verification**: Click Start. When the SMS dialog appears, request the code and enter the six digits.
4. **Leave it running**: Once the run log shows normal activity queries, the account is ready. Closing the browser tab (or signing out in server mode) keeps tasks running until you stop the task or press `Ctrl+C` to exit the process. Stopping or deleting a local account does **not** cancel university reservations.

Key behavior to know:

- **Automatic pre-opening warmup**: Scheduling uses the host clock (check NTP sync before opening). When a near-term opening is known, sessions keep their connections warm at jittered intervals from 30 minutes to 30 seconds before opening; at T−10 s the client enters fast opening, fetches a fresh captcha, refreshes your reservations, and prewarms the submission connection so it can submit right at opening time. See the [query strategy](docs/thread-query-strategy.md) for the full timeline.
- **How success is confirmed**: A submission succeeds only when the reply contains both `code=0` and `datas=1` (accepting string equivalents). Rejections and uncertain replies are logged and retried on later rounds; if a failure happens before the request is sent (connection setup), the unused captcha is kept and reused on the next round.
- **Reference goal**: The progress indicator tracks 8 valid formal lectures (at least 1 each in mental health, law, and art; attendance is not required; salons do not count). **Booking continues after the goal is reached**, and official credit is decided by the university.

The single-page console has a fixed account sidebar (scrollable, selected account highlighted) and five fixed-height panels: **Configuration, Run Log, Activities, My Activities, and Interface Responses** (each scrolls internally while the page also scrolls). The two activity panels are read-only; the response panel keeps expanded replies open during 2-second refreshes and redacts credentials and session tickets.

On mobile, the account status bar links directly to the Run Log, Activities, My Activities, and Interface Responses.

| What you need | Read |
| --- | --- |
| Account operations, SMS, backups, upgrades and deployment | [Web guide](docs/web.md) |
| Configuration, email and troubleshooting | [Usage guide](docs/usage.md) |
| Opening timeline, keepalive, prewarming and recovery | [Query strategy](docs/thread-query-strategy.md) |
| Selection, counting, conflicts and success conditions | [Product rules](docs/requirements.md) |

Stop and back up before upgrading an older state format. The [version 3 upgrade instructions](docs/web.md#更新已有部署) apply to incompatible old data; ordinary updates do not require clearing accounts again.

## Live results and development

Two accounts made four successful first-attempt submissions on November 15 (`a23f139`) and two on November 16 (`5e4c82e`). On November 19, both sessions on `5e4c82e` timed out during prewarming. The only submission attempt stopped at the TLS handshake, before the request was sent. [Opening run records](docs/acceptance/opening-runs.md)

On November 24 (`f616985`), a single-account live opening booked two online lectures on first attempt with full connection reuse across keepalive, prewarming, captcha refill, and both submissions (zero cold handshakes). A December 1 live run then verified the 30-minute-to-30-second jittered keepalive window, fast initial-snapshot polling, and the `T+50ms` opening fallback (first submission at `T+0.089s` passed the server's opening check with zero cold handshakes), leading to explicit task stop on violation-restriction replies and `rate_limited` logging without backoff (see [ADR-0021](docs/adr/0021-submission-restriction-and-rate-limit.md)). Successful `T+50ms` receipts, multi-account peak congestion, and failure paths still await future live verification. [Validation status](docs/acceptance/validation-status.md)

See [development checks](docs/usage.md#开发检查与真实学校测试), the [glossary](GLOSSARY.md) and the [documentation index](docs/README.md) for design decisions and historical runs. Retired designs remain in Git history. Detailed guides are maintained in Chinese.
