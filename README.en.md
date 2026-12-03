# SEU Lecture Reservation Console

[中文](README.md) · [Documentation index](docs/README.md)

Manage university accounts from a Chinese-language web console. The client filters lectures, checks schedule conflicts, and books eligible activities automatically; SMS verification is completed in the console dialog.

By default it starts in **local mode** (binds only `127.0.0.1` and prints a clickable tokenized launch URL in the terminal so you enter the dashboard without a password). Remote deployments can switch to **server mode** with mandatory administrator login (trusted LAN or VPN only). University passwords and cookies are stored locally in plaintext; requests to the university use certificate-verified HTTPS.

![Lecture reservation console](docs/images/appearance-redacted.png)

## Install and start

Choose one of the installation options below for Windows, macOS, or Linux. Release bundles include the Python runtime. For a Linux x86-64 server, follow the guide to install the console and start it automatically at boot. [Linux server deployment](docs/web.md#systemd-常驻)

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

### Running & Data Directory

After installing with a package manager or the install script, run `seu-reserve` in a terminal. If the command is missing, use the full path printed by the installer or add the directory it specifies to `PATH`.

For a portable bundle, open a terminal in the extracted folder. Run `.\seu-reserve.exe` in Windows PowerShell or `./seu-reserve` on macOS and Linux. In local mode, add `--open` to open your browser automatically.

On first run, a default `config.json` is created in the data directory. Click the printed terminal link (for example `http://127.0.0.1:8080/?token=...`) to enter the console directly. To enable remote listening and administrator sign-in, switch to server mode in `config.json` (see [Web configuration](docs/web.md#配置与启动)).

All configuration and state (`config.json`, `accounts.sqlite3`, `manager.lock`, `accounts/`) live in one **data directory**.

1. **Portable mode** uses the `data/` folder next to the executable. Portable archives include this folder. If the program cannot use it, startup fails with `invalid_data_directory`.
2. **Installed mode** uses `~/.seu-reserve` in the current user's home directory. Scoop, Homebrew, and the one-line installers use this layout by default. [Data directory guide](docs/web.md#数据目录选址)

> [!NOTE]
> This version uses `config.json` and the layout above, and is **not compatible with legacy `.env` files or legacy `state/` directories** (no automatic migration is performed).

## Use

1. Open the launch link. In server mode, sign in as an administrator.
2. Add a university account, choose lecture categories and campuses, then save. On-site bookings require a selected campus.
3. Click Start and complete SMS verification if prompted.
4. Check that the Run Log shows successful activity queries. Bookings continue after you close the browser until you stop the task or exit the program.

[Web console and updates](docs/web.md) · [Email and troubleshooting](docs/usage.md) · [Documentation index](docs/README.md)

## Development and validation

[Developer guide](docs/development.md) · [Glossary](GLOSSARY.md) · [Live validation status](docs/acceptance/validation-status.md)

Detailed guides are maintained in Chinese.
