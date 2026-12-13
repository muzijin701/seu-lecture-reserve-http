# User Guide for Configuration, Email and Troubleshooting

[简体中文](user-guide.md) · [Documentation index](README.en.md) · [Web console and deployment](web.en.md)

Use this guide to edit `config.json`, set up email alerts, understand what happens at opening time, and troubleshoot errors. For installation and first launch, see the [project home](../README.en.md#install). Use the console to add accounts, complete SMS verification, change system settings, and start or stop tasks. [Web console and deployment](web.en.md)

## SMS verification and submission results

When SMS verification is required, send the code and enter the 6-digit OTP in that account's modal in the web console. Device trust does not guarantee skipping SMS.

A booking succeeds only when the response satisfies both `code=0` and `datas=1` (or their string equivalents). The Run Log shows a redacted `msg` for other replies, and the task continues on the next cycle. After a timeout or ambiguous response, the task also continues without sending an extra query to determine whether the submission succeeded. [State and recovery rules](requirements.en.md#state-and-recovery)

## CLI options

| Option | Description |
| --- | --- |
| `--help` / `-h` | Show usage and exit (read-only; creates or modifies nothing) |
| `--version` / `-v` | Show app name and version and exit (read-only) |
| `--paths` | Print program directory, data directory, config, and log paths and exit (read-only; works before first run and even if `config.json` is malformed) |
| `--data-dir <path>` | Use an alternate data directory for this run (default `~/.seu-reserve/`); relative paths resolve from the current working directory; works with normal startup or `--paths` |
| `--open` | Automatically open the launch link in the default browser in local mode |
| `--hash-password` | Generate a `pbkdf2_sha256$` admin password hash locally without reading or writing config |

## Configuration

The app stores all global settings in `config.json` in the **data directory**. On first normal launch, it creates a `version: 2` default local-mode configuration if missing. It validates field types strictly and rejects unknown or duplicate keys. Legacy `.env` files, environment variables for app configuration, and legacy `state/` directories are unsupported.

- **Legacy `version: 1`**: Validated on normal startup against the v1 schema, converted in memory to `version: 2`, validated, and atomically replaced in place (no backup file created).
- **Current `version: 2`**: Validated and loaded without rewriting on startup.
- **Unknown higher version (`> 2`)**: Fails closed without modifying the file and asks you to upgrade to a newer `seu-reserve` release.
- **Read or validation failure**: Leaves the original file untouched and prints the file path, line/column or key name, and recovery steps; fix and retry, or rename it to back it up and restart to regenerate defaults without deleting the entire data directory.

```json
{
  "version": 2,
  "mode": "local",
  "host": "127.0.0.1",
  "port": 8080,
  "vpn_ip": "121.249.14.2",
  "smtp": {
    "host": "",
    "port": 465,
    "username": "",
    "password": "",
    "mail_from": ""
  },
  "admins": {}
}
```

| Field | Description | How to update |
| --- | --- | --- |
| `version` | Independent integer config schema version, currently `2` (decoupled from app version) | Read-only |
| `mode` | `local` (default) or `server` | Edit `config.json`, restart |
| `host` | Listen address (default `127.0.0.1`). `local` allows loopback only; for remote `server` access, set a LAN IP or `0.0.0.0` | Edit `config.json`, restart |
| `port` | Listen port (default `8080`; auto-increments in `local` mode if busy) | Web "System Settings" or `config.json`, restart |
| `vpn_ip` | Fallback gateway IP for initial authentication. Leave it blank to disable it. Certificate verification stays enabled and reservation submissions are never replayed through the gateway | Web "System Settings" (takes effect immediately) or `config.json` |
| `smtp` | Optional shared SMTP settings (`host`, `port`, `username`, `password`, `mail_from`) | Web "System Settings" (hot-reload) or `config.json` |
| `admins` | Admin accounts for `server` mode (plaintext or `pbkdf2_sha256$` hash via `seu-reserve --hash-password`); required in `server` mode | Edit `config.json`, restart |

Manage university accounts, passwords, categories, campuses, and recipient emails in the web console. Registered accounts have no title filter and automatically use device trust, connection keepalive, opening-time preparation for My Activities and captchas, and success notifications. Leave Recipient Email blank to disable emails for an account.

The task state schema is version 3. Upgrades from an incompatible state format require you to stop the service and back up your data before handling the old files. [Upgrade steps](web.en.md#updating-an-existing-deployment)

## Email alerts

1. In **System Settings**, enter your sender email and SMTP authorization code. The app detects QQ, 163, 126, and Gmail servers automatically. For other providers, enter the SMTP server, port, and sender address under **Advanced**.
2. Enter a **Recipient Email** on the university account and save.
3. Click **Test Email** and check your inbox.

To change the authorization code, click **Change**, enter the new code, and save. To stop alerts for an account, clear its Recipient Email. To remove shared SMTP settings, clear all recipient emails, stop the service, set `"smtp": {}` in `config.json`, and restart.

## Opening-time checklist

Check three things before an opening window:

1. **Sync the clock on the host machine**: Ensure NTP / system time is accurate on the computer or server running `seu-reserve` (your browser's device clock does not matter).
2. **Start early and pass SMS**: Start the account ahead of time, complete any SMS prompt, confirm activities appear in the Run Log, and verify categories, online/in-person flags, and campuses.
3. **Never run the same account twice**: Do not run the same university account on another machine or data directory at the same time.

### What the app does automatically at opening time

For a booking window that opens at 19:00, the app follows this timeline.

1. **18:30:00–18:59:30 (30 minutes to 30 seconds before opening)**. The app regularly checks the activity list every 4–6 seconds. When a target is due to open in this window, background requests keep connections alive at random intervals of 25–35 seconds to avoid slow handshakes at opening time.
2. **18:59:30–18:59:50**. The app stops sending new keepalive requests so the connections are free for opening-time preparation.
3. **18:59:50 (10 seconds before opening)**. The fast phase begins. The app refreshes My Activities, fetches a fresh captcha, warms up the submission connection, and checks the activity list more frequently.
4. **From 19:00:00**. The app submits as soon as the opening conditions are met, using the latest successful activity list if a refresh fails. If connection setup fails before a request reaches the university, the unused captcha is saved for the next attempt.
5. **From 19:00:10**. The app reduces its query rate and continues watching until 19:05 or until all targets are booked, then resumes its regular pace. If it has to log in again during the window, it waits for a fresh My Activities snapshot before resuming submissions.

For thread responsibilities, the 10-second per-request timeout, and recovery details, see the [reservation query strategy](thread-query-strategy.en.md).

Restart the service after updating the code so the running process loads the new version. [Current validation status](acceptance/validation-status.en.md)

## Troubleshooting

| Symptom / Code | What to do |
| --- | --- |
| Console won't open | In local mode, open the `?token=...` URL printed in the terminal. If the preferred port is busy, the app tries the next available port. In server mode, use the actual LAN or VPN IP. Check that the service is running and that the port and admin configuration are correct |
| `unknown_configuration_key` | Check the [configuration reference](#configuration) and remove the unknown or misspelled key from `config.json` |
| `unsupported_config_version` | `config.json` uses a newer schema version than this release supports; the file was left untouched — upgrade to a newer `seu-reserve` release |
| `invalid_data_directory` | Ensure the data directory (or `--data-dir` path) is a regular writable directory or has a writable regular parent, and is not a symlink or Windows reparse point |
| `manager_already_running` | Another `seu-reserve` service already owns this data directory; use the running instance, or pass `--data-dir <path>` for an independent instance |
| `local_mode_requires_loopback` | `local` mode only allows `127.0.0.1`, `localhost`, or `::1`; switch to `"mode": "server"` with `admins` for remote access |
| `admin_configuration_invalid` | In `server` mode, `admins` in `config.json` must be non-empty and valid |
| `state_invalid` | Back up the entire data directory. Check for an incompatible format, file corruption, or an account mismatch, then follow the [upgrade steps](web.en.md#updating-an-existing-deployment). Keep the files for recovery |
| `state_in_use` | Stop the process using this account's state first. Leave the lock files in place |
| `configuration_conflict` | The settings or account have changed. Select **Reload Settings** or **Reload Configuration**, then edit and save again |
| `authentication_rejected` | The university rejected the account or password. Check the password and account status, then start the task manually |
| SMS required | Send the code and submit the six digits in that account's verification dialog. Other accounts can continue |
| Occasional `connection_failure` | The app automatically favors IPv4 when the machine lacks a public IPv6 route. If `request_not_sent=true`, the app keeps the original captcha and retries in the next cycle, usually without requiring action |
| Query or captcha fetch timeout | Each request waits up to 10 seconds. Check the Run Log for the failing step. Scheduled queries retry on the next cycle. Opening-time preparation tries up to three times and then waits for the next triggering event |
| Prep timing is early or late | Check system clock accuracy on the host machine and verify the official opening time |
| Booked, but not shown in the activity list yet | The app has recorded the booking locally and uses it to prevent duplicates and time conflicts. Wait for the next sync |
| Bookings or progress are out of date | My Activities refreshes on login, before opening, and after a successful booking. If you canceled or changed a booking on the university site, stop and restart the account task to sync it |
| Missing email alerts | Check the account's recipient email and the SMTP settings in **System Settings** or `config.json`, run **Test Email**, and check spam |

If the direct campus connection fails, the app falls back to the gateway according to its connection rules. You can leave system DNS, routes, and TUN settings as they are.

## State and logs

Per-account files live under `<data>/accounts/<id>/`. Use the **Run Log** in the web console for normal monitoring. Files below contain credentials and personal activity; **redact before sharing**:

| File | Contents |
| --- | --- |
| `config.json` | Global app settings (mode, host/port, fallback gateway, SMTP, admins) |
| `task.json` | Account task state, last 50 run log entries, and confirmed bookings |
| `task.lock` / `manager.lock` | Prevents duplicate account or service instances |
| `runner.log` | Worker stdout/stderr log (rotates atomically to a single `.prev` at 1 MiB during runtime) |
| `diagnostics.jsonl` | Per-account diagnostics and submission replies (rotates atomically to a single `.prev` at 1 MiB during runtime) |
| `device-fingerprint` / `trust-cookies.json` | Private device trust material. Keep cookies private because they are equivalent to login credentials |

For developer-level event fields and live validation records, see [Development and packaging](development.en.md) and [Validation status](acceptance/validation-status.en.md).
