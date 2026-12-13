# SEU Humanities & Science Literacy Lecture Console (`seu-reserve`)

[中文](README.md) · [Detailed documentation](docs/README.en.md)

Automated reservation console for Southeast University Humanities and Science Literacy Lectures. Manage multiple campus accounts in a local web UI, filter lectures, avoid schedule conflicts, and book automatically.

![Lecture reservation console](docs/images/appearance-redacted.png)

## Supported platforms

Windows x86-64 (Windows 11 ARM64 supported via x64 emulation), macOS on Apple silicon (ARM64), Linux x86-64, and Linux ARM64. The release bundle includes Python.

## Install

### 1. Package manager (recommended)

Windows (Scoop):

```powershell
scoop bucket add muzijin701 https://github.com/muzijin701/scoop-bucket
scoop install muzijin701/seu-reserve
```

macOS or Linux (Homebrew):

```sh
brew tap muzijin701/tap
brew install seu-reserve
```

### 2. Manual download (unpacked bundle)

Choose the **release bundle** for your platform on [GitHub Releases](https://github.com/muzijin701/seu-lecture-reserve-http/releases/latest) and extract it into any folder (shares `~/.seu-reserve/` with installed copies).

| Platform | Filename ending | Run after extraction |
| --- | --- | --- |
| Windows x86-64 | `windows-x86_64.zip` | `.\seu-reserve.exe` |
| macOS Apple silicon | `macos-arm64.tar.gz` | `./seu-reserve` |
| Linux x86-64 | `linux-x86_64.tar.gz` | `./seu-reserve` |
| Linux ARM64 | `linux-arm64.tar.gz` | `./seu-reserve` |

### 3. Install script (without a package manager)

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/muzijin701/seu-lecture-reserve-http/main/install.ps1 | iex
```

macOS or Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/muzijin701/seu-lecture-reserve-http/main/install.sh | sh
```

## First use

1. Run `seu-reserve`. For an unpacked bundle, open a terminal in the extracted folder and run `.\seu-reserve.exe` on Windows or `./seu-reserve` on macOS or Linux.
2. Open the link printed in the terminal (or pass `--open` to open it automatically). Add a university account and pick your lecture categories. Select a campus to book in-person events.
3. Save, then select Start. Complete SMS verification if prompted, and check the Run Log for successful activity queries. Closing the browser does not stop a task; select Stop or exit the program to end it.

Common CLI flags: `--help`/`-h` for usage, `--version`/`-v` for version, `--paths` to print program directory, data directory, config, and log paths without modifying files, and `--data-dir <path>` to pick an isolated data directory for one run (also works with `--paths`).

## Data, migration, and uninstall

- **Single data directory**: Unpacked bundles, script installs, package-manager installs, and source launches all default to `~/.seu-reserve/` (`data/` next to the binary is no longer used). Use `--data-dir <path>` for separate instances or isolated testing.
- **Migrating legacy portable data**: Users already using `~/.seu-reserve/` need no move (`version: 1` `config.json` upgrades atomically in place to `version: 2` on first normal startup). If older data sits in `data/` next to the binary, stop the older app and back up that folder (and back up `~/.seu-reserve/` separately if both exist), copy the files you want to keep into `~/.seu-reserve/`, verify the new version works, and then remove the old folder. See [backup and upgrades](docs/web.en.md#local-data-and-recovery).
- **Privacy and permissions**: The data directory contains plaintext university passwords and cookies; do not share it. macOS/Linux enforce `0700`/`0600` on app-owned sensitive directories and files; Windows relies on user home-directory isolation and warns on startup if `--data-dir` points outside your home directory.
- **Uninstall the program**: Stop the program first. Run `scoop uninstall muzijin701/seu-reserve` or `brew uninstall seu-reserve` for package-manager installs; delete `%LOCALAPPDATA%\Programs\seu-reserve` (Windows) or `~/.local/share/seu-reserve` and `~/.local/bin/seu-reserve` (macOS / Linux) for script installs; or delete the extracted folder for unpacked copies. Uninstalling keeps your data directory intact.
- **Remove personal data**: To erase saved accounts, settings, and logs, delete `~/.seu-reserve/` (plus any custom directory created with `--data-dir`).

## FAQ

- **Command not found or console won't open?** Open a fresh terminal or use the full path printed by the installer. Use the link printed by the program, and run `seu-reserve --paths` to inspect active locations. See [troubleshooting](docs/user-guide.en.md#troubleshooting).
- **Need remote access or autostart?** The console listens on this computer only by default. Configure [server mode](docs/web.en.md#server-mode) with admin sign-in for remote access, and expose it only on a trusted LAN or VPN. Linux supports [systemd](docs/web.en.md#systemd-service).

[User guide](docs/user-guide.en.md) · [Web console and deployment](docs/web.en.md) · [Development and packaging](docs/development.en.md) · [Validation status](docs/acceptance/validation-status.en.md) · [Changelog](CHANGELOG.en.md) · [License](LICENSE)
