# SEU Humanities & Science Literacy Lecture Console (`seu-reserve`)

[中文](README.md) · [Detailed documentation](docs/README.en.md)

Automated reservation console for Southeast University Humanities and Science Literacy Lectures. Manage multiple campus accounts in a local web UI, filter lectures, avoid schedule conflicts, and book automatically.

![Lecture reservation console](docs/images/appearance-redacted.png)

## Supported platforms

Windows x86-64, macOS on Apple silicon (ARM64), and Linux x86-64. The release bundle includes Python.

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

### 2. Manual download (portable mode)

Choose the archive for your platform on [GitHub Releases](https://github.com/muzijin701/seu-lecture-reserve-http/releases/latest). Extract it into a new folder and keep the included `data/` folder.

| Platform | Filename ending | Run after extraction |
| --- | --- | --- |
| Windows x86-64 | `windows-x86_64.zip` | `.\seu-reserve.exe` |
| macOS Apple silicon | `macos-arm64.tar.gz` | `./seu-reserve` |
| Linux x86-64 | `linux-x86_64.tar.gz` | `./seu-reserve` |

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

1. Run `seu-reserve`. For the portable bundle, open a terminal in the extracted folder and run `.\seu-reserve.exe` on Windows or `./seu-reserve` on macOS or Linux.
2. Open the link printed in the terminal (or pass `--open` to open it automatically). Add a university account and pick your lecture categories. Select a campus to book in-person events.
3. Save, then select Start. Complete SMS verification if prompted, and check the Run Log for successful activity queries. Closing the browser does not stop a task; select Stop or exit the program to end it.

## Data and upgrades

- Portable mode uses `data/` next to the program. Installing via a package manager or script uses `~/.seu-reserve`.
- Stop the program and back up the entire data folder before updating. Use the original install method, or extract a new portable bundle and copy your old `data/` into it. Legacy `.env` and `state/` formats are incompatible and are not migrated automatically.
- The data folder contains plaintext university passwords and cookies. Do not share it. See [backup and upgrades](docs/web.en.md#local-data-and-recovery).
- **Uninstall and cleanup**: Stop the program first. Run `scoop uninstall muzijin701/seu-reserve` or `brew uninstall seu-reserve` for package-manager installs; delete `%LOCALAPPDATA%\Programs\seu-reserve` (Windows) or `~/.local/share/seu-reserve` and `~/.local/bin/seu-reserve` (macOS / Linux) for script installs; or delete the extracted folder for portable copies. Delete `~/.seu-reserve` as well if you want to remove saved accounts and settings.

## FAQ

- **Command not found or console won't open?** Open a fresh terminal or use the full path printed by the installer. Use the link printed by the program. See [troubleshooting](docs/user-guide.en.md#troubleshooting).
- **Need remote access or autostart?** The console listens on this computer only by default. Configure [server mode](docs/web.en.md#server-mode) with admin sign-in for remote access, and expose it only on a trusted LAN or VPN. Linux supports [systemd](docs/web.en.md#systemd-service).

[User guide](docs/user-guide.en.md) · [Web console and deployment](docs/web.en.md) · [Development and packaging](docs/development.en.md) · [Validation status](docs/acceptance/validation-status.en.md) · [Changelog](CHANGELOG.en.md) · [License](LICENSE)
