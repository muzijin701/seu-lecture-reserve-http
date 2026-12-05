# Web Console & Linux Deployment

[简体中文](web.md) · [Documentation index](README.md) · [README](../README.en.md) · [Configuration and troubleshooting](usage.en.md)

## Setup and launch

See [README](../README.en.md#install) for installation and launch commands.

### Local mode

First launch defaults to local mode and creates `config.json` in your data directory. Open the tokenized URL printed in the terminal (or pass `seu-reserve --open`). If port `8080` is busy, the app automatically picks a free port.

### Server mode

1. Find `config.json` from the terminal output, stop the app, and open the file.
2. Update the four fields below while keeping other settings. You can also generate a password hash with `seu-reserve --hash-password` and put it under `admins`:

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

3. Restart the app and open your server's IP (for example, `http://192.168.1.50:8080`) in a browser. Because the console uses HTTP, expose it only on a trusted LAN or VPN.

Admin accounts are separate from university accounts. All admins share the same university accounts; restart the service after changing `admins`. Signing out does not stop running reservation tasks.

### Data directory location

All persistent data (`config.json`, `accounts.sqlite3`, `manager.lock`, `accounts/`) lives in one **data directory**:

1. **Portable mode**: uses `data/` next to the executable. If `data/` exists, portable mode is locked; symlinks, Windows junctions, or unwritable directories fail startup with `invalid_data_directory`.
2. **Installed mode**: uses `~/.seu-reserve` when no `data/` folder exists beside the program (default for Scoop, Homebrew, and one-line scripts).

Legacy `.env` files and `state/` folders are not supported.

## Managing accounts

### First time

1. **Add an account**: Click Add Account and enter a display name, campus card ID, and password.
2. **Set filters**: Select lecture categories, online/in-person preference, and allowed campuses (**in-person events are not booked unless a campus is selected**).
3. **Optional email**: Enter a recipient email if you want notifications (also configure shared SMTP in **System Settings**; see [Email alerts](usage.en.md#email-alerts)).
4. **Save and start**: Click **Save**, then **Start** (saving does not auto-start).
5. **Complete SMS verification**: If prompted, send and enter the 6-digit code, then confirm activity queries succeed in the **Run Log**.

### Everyday use

- Closing the browser or signing out does not stop tasks. Click **Stop** on an account to end it. Stopping or deleting an account does not cancel existing bookings on the university site.
- Restarting the service automatically resumes accounts that were running. See [Configuration and troubleshooting](usage.en.md) if errors occur.

## systemd service

For Linux x86-64 servers using systemd. After installing per [README](../README.en.md#install), run as the same `sudo`-enabled user (replace the binary path if you installed elsewhere):

### 1. Initialize and verify login

Run `"$HOME/.local/share/seu-reserve/seu-reserve"` in the foreground. Once `config.json` is created, press `Ctrl+C`, configure `~/.seu-reserve/config.json` for [server mode](#server-mode), run again to verify login, then stop it.

### 2. Enable autostart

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

Log in again to verify accounts and Run Log, and check that the server clock is synced ([opening-time checklist](usage.en.md#opening-time-checklist)).

### Logs, stop, and start

```sh
sudo systemctl status seu-reserve.service
sudo journalctl -u seu-reserve.service -n 100
sudo systemctl stop seu-reserve.service
sudo systemctl start seu-reserve.service
```

## Local data and recovery

Configuration and accounts live in the [data directory](#data-directory-location). Stop the service before backing up or restoring, and copy the entire folder. Keep backups private as they contain credentials.

### Updating an existing deployment

1. Stop the service and back up the full data directory.
2. Update using your original install method ([README](../README.en.md#install)) and check `--version`. For portable mode, copy your backed-up `data/` beside the new binary.
3. Start the service (or `sudo systemctl start seu-reserve.service`) and confirm accounts and Run Log look normal.
