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

Sign in → add a university account → choose categories, online/offline settings and campuses → save → start reservations. When the SMS dialog appears, send the SMS and enter its six-digit code.

- **No selected campus means no offline bookings.** Leave the recipient address empty to disable email.
- Closing the browser or signing out leaves the task running. Use Stop to end it. Stopping or deleting a local account does not cancel university reservations.
- The reference goal is eight valid reservations, including mental health, law and art. Attendance is not required for this count; salons do not count. **Booking continues after the goal is reached.** The university decides official credit.
- A submission succeeds only when its receipt contains both `code=0` and `datas=1`, accepting their string equivalents. Rejections and uncertain replies are recorded; the next round continues.
- Scheduling uses the task host's clock; the opening gate also reads the university-provided time and started flag, with a host T+90 ms fallback. Preparation starts at T−9 seconds. Input threads maintain their results; the main thread does not discard them based on age. See the [query strategy](docs/thread-query-strategy.md) for HEAD prewarming, three-attempt budgets and authentication recovery.

The single page has a fixed account sidebar plus five fixed-size areas: configuration, run log, activities, my activities and interface responses. Account cards scroll inside the sidebar and the selected account is highlighted; each main area scrolls internally, while the page itself also scrolls to fit the larger areas. The two activity views are read-only. The response area keeps an expanded response open while the page refreshes every two seconds and shows the latest complete business response from each of four endpoints, with credentials and session tickets redacted.

| What you need | Read |
| --- | --- |
| Account operations, SMS, backups, upgrades and deployment | [Web guide](docs/web.md) |
| CLI commands, email and troubleshooting | [Usage guide](docs/usage.md) |
| Threads, timing, prewarming and recovery | [Query strategy](docs/thread-query-strategy.md) |
| Selection, counting, conflicts and success conditions | [Product rules](docs/requirements.md) |

Stop and back up before upgrading an older state format. The [version 3 upgrade instructions](docs/web.md#更新已有部署) apply to incompatible old data; ordinary updates do not require clearing accounts again.

## Live results and development

The latest complete opening run was [November 8](docs/acceptance/2026-11-08-live-opening.md): both accounts succeeded, with the `SFKSYY` transition and 2 Mbps bandwidth measured. Later that evening the opening gate, reservation judgment and email content were revised; **those changes still await a live-opening acceptance run**. See [validation status](docs/acceptance/2026-11-05-prep-history-goal.md).

See [development checks](docs/usage.md#开发检查与真实学校测试), the [glossary](GLOSSARY.md) and the [documentation index](docs/README.md) for design decisions and historical runs. Retired designs remain in Git history. Detailed guides are maintained in Chinese.
