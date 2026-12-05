# User Guide: Configuration, Email & Troubleshooting

[简体中文](usage.md) · [Documentation index](README.md) · [Web console and deployment](web.en.md)

For installation and first launch, see the [project home](../README.en.md#install). Use this guide to edit `config.json`, set up email alerts, understand the opening-time flow, and troubleshoot errors. Daily account setup and start/stop controls happen in the web console; see [Web console and deployment](web.en.md).

## SMS verification and submission results

When SMS verification is required, send the code and enter the 6-digit OTP in that account's modal in the web console. Device trust does not guarantee skipping SMS.

A booking succeeds only when the response satisfies both `code=0` and `datas=1` (or their string equivalents). Other replies show a redacted `msg` in the Run Log and retry on the next cycle.

## Configuration

Global settings are stored in `config.json` inside your **data directory** (legacy `.env` files and `state/` folders are not supported). A default local-mode `config.json` is created on first launch; unknown keys or duplicate keys are rejected.

```json
{
  "version": 1,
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
| `version` | Config schema version, fixed at `1` | Read-only |
| `mode` | `local` (default) or `server` | Edit `config.json`, restart |
| `host` | Listen address (default `127.0.0.1`). `local` allows loopback only; for remote `server` access, set a LAN IP or `0.0.0.0` | Edit `config.json`, restart |
| `port` | Listen port (default `8080`; auto-increments in `local` mode if busy) | Web "System Settings" or `config.json`, restart |
| `vpn_ip` | Fallback gateway IP for initial login; leave empty to disable | Web "System Settings" (hot-reload) or `config.json` |
| `smtp` | Optional shared SMTP settings (`host`, `port`, `username`, `password`, `mail_from`) | Web "System Settings" (hot-reload) or `config.json` |
| `admins` | Admin accounts for `server` mode (plaintext or `pbkdf2_sha256$` hash via `seu-reserve --hash-password`); required in `server` mode | Edit `config.json`, restart |

University accounts, passwords, categories, campuses, and recipient emails are managed in the web console.

## Email alerts

1. In **System Settings**, enter your sender email and SMTP authorization code (QQ, 163, 126, and Gmail servers are auto-detected; use **Advanced** for other providers).
2. Enter a **Recipient Email** on the university account and save.
3. Click **Test Email** and check your inbox.

To stop alerts for an account, clear its Recipient Email. To remove shared SMTP settings, clear all recipient emails, stop the service, set `"smtp": {}` in `config.json`, and restart.

## Opening-time checklist

Check three things before an opening window:

1. **Sync the clock on the host machine**: Ensure NTP / system time is accurate on the computer or server running `seu-reserve` (your browser's device clock does not matter).
2. **Start early and pass SMS**: Start the account ahead of time, complete any SMS prompt, confirm activities appear in the Run Log, and verify categories, online/in-person flags, and campuses.
3. **Never run the same account twice**: Do not run the same university account on another machine or data directory at the same time.

## Troubleshooting

| Symptom / Code | What to do |
| --- | --- |
| Console won't open | In `local` mode, open the `?token=...` URL printed in the terminal (ports auto-increment if busy). In `server` mode, use the LAN/VPN IP and check `admins` and firewall rules |
| `unknown_configuration_key` | Remove the unknown or misspelled key from `config.json` |
| `local_mode_requires_loopback` | `local` mode only allows `127.0.0.1`, `localhost`, or `::1`; switch to `"mode": "server"` with `admins` for remote access |
| `admin_configuration_invalid` | In `server` mode, `admins` in `config.json` must be non-empty and valid |
| `state_invalid` | Back up the entire data directory first; check for legacy format or corruption instead of deleting files blindly |
| `state_in_use` | Another process is running this account; stop that process first instead of deleting lock files |
| `configuration_conflict` | Settings were updated elsewhere; reload settings in the web UI before editing |
| `authentication_rejected` | University rejected the username or password; verify credentials and start manually |
| SMS required | Send and submit the 6-digit OTP in that account's modal; other accounts are unaffected |
| Occasional `connection_failure` | If `request_not_sent=true`, the request never left the machine and the app retries automatically |
| Query / captcha timeout | Single requests time out after 10s; check the Run Log for the failing step |
| Prep timing is early or late | Check system clock accuracy on the host machine and verify the official opening time |
| Booked, but not shown in list yet | Local state already recorded the booking and will not double-book; wait for the next refresh |
| Missing email alerts | Verify recipient email, SMTP settings, run **Test Email**, and check your spam folder |

## State and logs

Per-account files live under `<data>/accounts/<id>/`. Use the **Run Log** in the web console for normal monitoring. Files below contain credentials and personal activity; **redact before sharing**:

| File | Contents |
| --- | --- |
| `config.json` | Global app settings (mode, host/port, fallback gateway, SMTP, admins) |
| `task.json` | Account task state, last 50 run log entries, and confirmed bookings |
| `task.lock` / `manager.lock` | Prevents duplicate account or service instances |
| `runner.log` | Worker stdout/stderr log (rotates to `.prev` at 1 MiB on startup) |
| `diagnostics.jsonl` | Per-account diagnostics and submission replies (rotates to `.prev` at 2 MiB on startup) |
| `device-fingerprint` / `trust-cookies.json` | Device trust material; cookies are equivalent to login credentials |

For developer-level event schemas and validation records, see [Development](development.md) and [Validation status](acceptance/validation-status.md) (Chinese).
