# Web Console & Linux Deployment

[简体中文](web.md) · [Documentation index](README.en.md) · [README](../README.en.md) · [Configuration and troubleshooting](user-guide.en.md)

## Setup and launch

See [README](../README.en.md#install) for installation and launch commands.

### Local mode

First launch defaults to local mode and creates `config.json` in your data directory. Open the URL with a random token printed in the terminal to enter the console, or run `seu-reserve --open` to open the browser automatically. If port `8080` is busy, use the free port shown in the terminal.

### Server mode

1. Find `config.json` from the terminal output, stop the app, and open the file.
2. Update the four fields below and keep all other settings. Replace the example password with your chosen admin password. You can also run `seu-reserve --hash-password`, store the resulting hash under `admins`, and sign in with the original password.

   ```json
   {
     "mode": "server",
     "host": "0.0.0.0",
     "port": 8080,
     "admins": {
       "admin": "replace-with-your-admin-password"
     }
   }
   ```

3. Restart the app. With `0.0.0.0` it listens on all interfaces. Set `host` to a specific LAN or VPN address to listen on that interface. In your browser, open the server's actual address (for example, `http://192.168.1.50:8080`) and sign in with an account from `admins`. The console uses HTTP, so expose it only on a trusted LAN or VPN.

Admin and university accounts serve separate roles. In server mode, all admins share the same university accounts. Restart the service after adding or removing an admin or changing an admin password. Sign-in sessions last 12 hours, and reservation tasks continue after sign-out.

### Data directory location

The app stores all persistent data in one **data directory**, including `config.json`, `accounts.sqlite3`, `manager.lock`, and `accounts/`. Inspect active paths anytime with `seu-reserve --paths` (or `seu-reserve --data-dir <path> --paths`).

1. **Default directory**: Unpacked bundles, script installs, Scoop/Homebrew installs, and source launches all default to `~/.seu-reserve/`. A `data/` folder beside the executable is no longer used.
2. **Per-run override**: Pass `--data-dir <path>` to isolate testing data or run multiple independent instances (no parallel environment variable is provided). Relative paths resolve from the current working directory.
3. **Validation and permissions**: On normal startup, the target path must be a writable regular directory or have a writable regular parent. Symlinks and Windows reparse points are rejected with `invalid_data_directory` without falling back to `~/.seu-reserve/`. On macOS/Linux, app-owned sensitive directories and files use `0700`/`0600` and are tightened on startup; on Windows, home-directory isolation protects the default location and a permission reminder is printed on startup when `--data-dir` points outside your home directory.
4. **Single service per data directory**: An OS-level file lock (`manager.lock`) permits one management service per data directory and prompts you to use the running instance on duplicate launch. Separate `--data-dir` paths run independently.

Legacy `.env` files, legacy `state/` folders, `--config`, `--server`, `--host`, and `--port` flags are unsupported.

## Managing accounts

### First time

1. **Add an account** after entering the console. Enter a display name, campus card ID, and university password.
2. **Set filters**: Select lecture categories, online/in-person preference, and allowed campuses (**in-person events are not booked unless a campus is selected**).
3. **Set up email if needed**. Enter a recipient email to receive notifications, or leave it blank to disable them. Configure shared SMTP under **System Settings** in the sidebar or in `config.json`. [Email alerts](user-guide.en.md#email-alerts)
4. **Save and start**: Click **Save**, then **Start** (saving does not auto-start).
5. **Complete SMS verification and check readiness**. If prompted, select **Send SMS** or **Resend SMS**, enter the six-digit code, and submit it. The dialog closes after successful verification, and other accounts can continue. When activity queries succeed in the **Run Log**, the task is ready.

### Everyday use

- After switching accounts, use **Configuration** to edit settings and **Run Log** to check progress. To update the university password, click **Change**, enter the new password, and save.
- Tasks continue after you close the browser or sign out. To end a task, click **Stop** on the account. Existing university bookings are retained when you stop or delete the account.
- **Activities** and **My Activities** show the latest query results. Check **Run Log** for submission results and expand **API Responses** for troubleshooting.
- If settings conflict, reload the configuration before editing again. Run a single task per account. If you see `state_in_use`, stop the process currently using that account's state.

Restarting the service resumes accounts that were running. [Configuration and troubleshooting](user-guide.en.md)

## systemd service

These steps apply to Linux (x86-64 or ARM64) servers using systemd. After installing, complete both steps as the same regular user with `sudo` access. Replace `~/.local/share/seu-reserve/seu-reserve` with the actual absolute path to your executable. [Installation](../README.en.md#install)

### 1. Initialize and verify login

Run `"$HOME/.local/share/seu-reserve/seu-reserve"` in the foreground. Once `config.json` is created, press `Ctrl+C`, configure `~/.seu-reserve/config.json` for [server mode](#server-mode), run again to verify login, then stop it.

### 2. Enable autostart

These commands install the system service and run the app as your regular user.

```sh
sudo tee /etc/systemd/system/seu-reserve.service >/dev/null <<EOF
[Unit]
Description=SEU lecture HTTP console
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=3

[Service]
Type=simple
User=$(id -un)
ExecStart="${HOME}/.local/share/seu-reserve/seu-reserve"
Restart=on-failure
RestartSec=5
KillMode=mixed
TimeoutStopSec=150
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now seu-reserve.service
sudo systemctl status seu-reserve.service
```

Sign in again to verify the accounts and the Run Log. Check that the server clock is synced before opening time. [Opening-time checklist](user-guide.en.md#opening-time-checklist)

### Logs, stop, and start

```sh
sudo systemctl status seu-reserve.service
sudo journalctl -u seu-reserve.service -n 100
sudo systemctl stop seu-reserve.service
sudo systemctl start seu-reserve.service
```

If startup fails, check the admin configuration, port, and data directory in use. Review logs for personal information and redact it before sharing.

## Local data and recovery

Configuration and accounts live in the [data directory](#data-directory-location). Stop the service before backing up or restoring, and copy the entire folder. Keep backups private as they contain credentials.

### Updating an existing deployment

1. Stop the service and back up the full data directory.
2. Update using your original install method ([README](../README.en.md#install)) — or extract the new release bundle for unpacked copies — and verify the version with `--version` / `-v`.
3. Start the app and sign in to verify accounts and the Run Log. Valid legacy `version: 1` `config.json` files are automatically upgraded in place to `version: 2` on first normal startup (without creating a backup file). For systemd deployments, run `sudo systemctl start seu-reserve.service`.

Routine updates preserve account data. If an old format produces `state_invalid` or you need to restore data, keep a backup and follow the recovery checks. [Troubleshooting](user-guide.en.md#troubleshooting)

#### Manual migration from legacy portable `data/`

The app no longer reads, scans, moves, or deletes a `data/` folder beside the binary. If your previous deployment stored data inside a legacy portable `data/` folder (next to an older unpacked binary or inside a source checkout):

1. Stop the older program and back up the full `data/` folder (`config.json`, `accounts.sqlite3`, and `accounts/` can all be reused).
2. If `~/.seu-reserve/` already contains data, back it up separately first so nothing is overwritten.
3. Copy the files you want to keep from the old `data/` folder into `~/.seu-reserve/` (or into a custom directory passed via `--data-dir`).
4. Start the new `seu-reserve`, confirm `config.json` upgrades and your accounts/Run Log appear normally, and then decide whether to delete the old program folder.

When switching a legacy source deployment to a release bundle under systemd, install as the same user, migrate data into `~/.seu-reserve/`, update the [systemd service](#systemd-service), and disable autostart for any differently named old service.
