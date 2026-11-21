# SEU Lecture Reservation Console

[中文](README.md) · [Documentation index](docs/README.md)

Manage several university accounts from one Chinese-language console. The client filters lectures, checks schedule conflicts and books eligible activities automatically. The CLI operates the same managed accounts; SMS verification requires your input.

**Use only on a trusted LAN or VPN.** The console uses plain HTTP, and university passwords and cookies are stored locally in plaintext. Requests to the university use certificate-verified HTTPS. Protect the configuration and data directory.

## Install and start

Use Python 3.12 and uv on Windows or Linux. For continuous Linux operation, see the [systemd guide](docs/web.md#systemd-常驻).

1. Clone the project and install locked dependencies:

   ```bash
   git clone https://github.com/MuZiJin701/seu-lecture-reserve-http.git
   cd seu-lecture-reserve-http
   uv sync --locked
   ```

2. Copy [.env.example](.env.example) to `.env` and configure a console administrator:

   ```dotenv
   SEU_WEB_ADMINS='{"admin":"replace-with-your-own-password"}'
   ```

3. Start the console:

   ```bash
   uv run --locked seu-reserve-web
   ```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) locally. For a server, use its reachable trusted-network IP. `0.0.0.0` is a bind address, not a browser destination.

## Use

Follow four steps to start automatic booking:

1. **Sign in and add an account**: Open the console, sign in with the administrator account from `.env`, and add a university account (display name, student ID, and password).
2. **Choose filters and save**: Select lecture categories, online/offline options, allowed offline campuses, and an optional recipient email, then save. **No selected campus means no offline bookings**, and an empty email disables notifications.
3. **Start and finish SMS verification**: Click Start. When the SMS dialog appears, request the code and enter the six digits.
4. **Leave it running**: Once the run log shows normal activity queries, the account is ready. Closing the browser or signing out keeps tasks running; click Stop to end a task. Stopping or deleting a local account does **not** cancel university reservations.

Key behavior to know:

- **Automatic pre-opening warmup**: Scheduling uses the host clock (check NTP sync before opening). When a future opening is known, sessions periodically keep their connections warm before T−30 s; at T−10 s the client enters fast opening, fetches a fresh captcha, refreshes your reservations, and prewarms the submission connection so it can submit right at opening time. See the [query strategy](docs/thread-query-strategy.md) for the full timeline.
- **How success is confirmed**: A submission succeeds only when the reply contains both `code=0` and `datas=1` (accepting string equivalents). Rejections and uncertain replies are logged and retried on later rounds; if a failure happens before the request is sent (connection setup), the unused captcha is kept and reused on the next round.
- **Reference goal**: The progress indicator tracks 8 valid formal lectures (at least 1 each in mental health, law, and art; attendance is not required; salons do not count). **Booking continues after the goal is reached**, and official credit is decided by the university.

The single-page console has a fixed account sidebar (scrollable, selected account highlighted) and five fixed-height panels: **Configuration, Run Log, Activities, My Activities, and Interface Responses** (each scrolls internally while the page also scrolls). The two activity panels are read-only; the response panel keeps expanded replies open during 2-second refreshes and redacts credentials and session tickets.

On mobile, the account status bar links directly to the Run Log, Activities, My Activities, and Interface Responses.

| What you need | Read |
| --- | --- |
| Account operations, SMS, backups, upgrades and deployment | [Web guide](docs/web.md) |
| CLI commands, email and troubleshooting | [Usage guide](docs/usage.md) |
| Opening timeline, keepalive, prewarming and recovery | [Query strategy](docs/thread-query-strategy.md) |
| Selection, counting, conflicts and success conditions | [Product rules](docs/requirements.md) |

Stop and back up before upgrading an older state format. The [version 3 upgrade instructions](docs/web.md#更新已有部署) apply to incompatible old data; ordinary updates do not require clearing accounts again.

## Live results and development

Two accounts made four successful first-attempt submissions on November 15 (`a23f139`) and two on November 16 (`5e4c82e`). On November 19, both sessions on `5e4c82e` timed out during prewarming. The only submission attempt stopped at the TLS handshake, before the request was sent. [Server opening records](docs/acceptance/server-opening-runs.md)

A November 21 read-only comparison against the school service verified connection reuse after keepalive and reuse of the same captcha after an unsent request. The current implementation still needs a peak-time opening test with a real reservation receipt. [Validation status](docs/acceptance/2026-11-05-prep-history-goal.md)

See [development checks](docs/usage.md#开发检查与真实学校测试), the [glossary](GLOSSARY.md) and the [documentation index](docs/README.md) for design decisions and historical runs. Retired designs remain in Git history. Detailed guides are maintained in Chinese.
