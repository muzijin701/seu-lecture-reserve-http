#!/usr/bin/env pwsh
$ErrorActionPreference = "Stop"

$Repo = if ($env:SEU_RESERVE_REPO) { $env:SEU_RESERVE_REPO } else { "MuZiJin701/seu-lecture-reserve-http" }
$InstallDir = if ($env:SEU_RESERVE_INSTALL_DIR) { $env:SEU_RESERVE_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA "Programs\seu-reserve" }
$LocalArchive = $env:SEU_RESERVE_ARCHIVE
$NoModifyPath = $env:SEU_RESERVE_NO_MODIFY_PATH -eq "1"

$archRaw = $env:PROCESSOR_ARCHITECTURE
if ($archRaw -eq "ARM64") {
    $Arch = "arm64"
} else {
    $Arch = "x86_64"
}

$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("seu-reserve-install-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null

try {
    if ($LocalArchive) {
        $ArchivePath = (Resolve-Path $LocalArchive).Path
    } else {
        $ReleaseApi = "https://api.github.com/repos/$Repo/releases/latest"
        Write-Host "Fetching latest release metadata from $Repo..."
        $Release = Invoke-RestMethod -Uri $ReleaseApi -Headers @{ "User-Agent" = "seu-reserve-installer" }
        $Pattern = "windows-$Arch\.zip$"
        $Asset = $Release.assets | Where-Object { $_.name -match $Pattern } | Select-Object -First 1
        if (-not $Asset) {
            throw "No Windows release asset matching '$Pattern' found in latest release of $Repo."
        }
        $SumsAsset = $Release.assets | Where-Object { $_.name -eq "SHA256SUMS.txt" } | Select-Object -First 1
        if (-not $SumsAsset) {
            throw "No SHA256SUMS.txt asset found in latest release of $Repo."
        }

        $ArchivePath = Join-Path $TempDir $Asset.name
        $SumsPath = Join-Path $TempDir "SHA256SUMS.txt"
        Write-Host "Downloading $($Asset.name)..."
        Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ArchivePath
        Invoke-WebRequest -Uri $SumsAsset.browser_download_url -OutFile $SumsPath

        $ExpectedHash = $null
        foreach ($line in (Get-Content -Path $SumsPath -Encoding UTF8)) {
            if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$') {
                if ($Matches[2] -eq $Asset.name) {
                    $ExpectedHash = $Matches[1].ToLowerInvariant()
                    break
                }
            }
        }
        if (-not $ExpectedHash) {
            throw "Checksum entry for '$($Asset.name)' not found in SHA256SUMS.txt."
        }
        $ActualHash = (Get-FileHash -Algorithm SHA256 -Path $ArchivePath).Hash.ToLowerInvariant()
        if ($ActualHash -ne $ExpectedHash) {
            throw "SHA256 verification failed for $($Asset.name): expected $ExpectedHash, got $ActualHash."
        }
        Write-Host "Verified SHA256 checksum."
    }

    $ExtractDir = Join-Path $TempDir "unpacked"
    New-Item -ItemType Directory -Force -Path $ExtractDir | Out-Null
    Write-Host "Extracting archive..."
    Expand-Archive -Path $ArchivePath -DestinationPath $ExtractDir -Force

    if (-not (Test-Path (Join-Path $ExtractDir "seu-reserve.exe"))) {
        throw "Archive verification failed: seu-reserve.exe not found in extracted package."
    }

    # Installed binaries use ~/.seu-reserve instead of portable data/ next to the executable.
    $BundledDataDir = Join-Path $ExtractDir "data"
    if (Test-Path $BundledDataDir) {
        Remove-Item -Path $BundledDataDir -Recurse -Force
    }

    $DataInExtract = Join-Path $ExtractDir "data"
    if (Test-Path $DataInExtract) {
        Remove-Item -Path $DataInExtract -Recurse -Force
    }

    $ParentDir = Split-Path -Parent $InstallDir
    if ($ParentDir) {
        New-Item -ItemType Directory -Force -Path $ParentDir | Out-Null
    }
    $BackupDir = $null
    $AllowedEntries = @("seu-reserve.exe", "seu-reserve", "_internal", ".seu-reserve-install")
    if (Test-Path $InstallDir) {
        if (-not (Test-Path $InstallDir -PathType Container)) {
            throw "Install path '$InstallDir' exists and is not a directory."
        }
        foreach ($item in (Get-ChildItem -Force -Path $InstallDir)) {
            if ($AllowedEntries -notcontains $item.Name.ToLowerInvariant()) {
                throw "Refusing to overwrite non-empty directory '$InstallDir' containing unrelated entry '$($item.Name)'. Use a dedicated subdirectory such as '$env:LOCALAPPDATA\Programs\seu-reserve'."
            }
        }
        $BackupDir = "$InstallDir.bak-$([Guid]::NewGuid().ToString('N').Substring(0, 8))"
        try {
            Move-Item -Path $InstallDir -Destination $BackupDir -ErrorAction Stop
        } catch {
            throw "Failed to move existing installation '$InstallDir' (is seu-reserve still running? Stop it and retry): $($_.Exception.Message)"
        }
    }

    Write-Host "Installing to $InstallDir..."
    try {
        New-Item -ItemType Directory -Force -Path $InstallDir -ErrorAction Stop | Out-Null
        Get-ChildItem -Force -Path $ExtractDir | Copy-Item -Destination $InstallDir -Recurse -Force -ErrorAction Stop
        if ($BackupDir -and (Test-Path $BackupDir)) {
            Remove-Item -Path $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    } catch {
        Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
        if ($BackupDir -and (Test-Path $BackupDir)) {
            Move-Item -Path $BackupDir -Destination $InstallDir -ErrorAction SilentlyContinue
        }
        throw
    }
    $MarkerPath = Join-Path $InstallDir ".seu-reserve-install"
    if (-not (Test-Path $MarkerPath)) {
        Set-Content -Path $MarkerPath -Value "seu-reserve" -Encoding UTF8
    }

    if (-not $NoModifyPath) {
        $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
        $Entries = @()
        if ($UserPath) {
            $Entries = $UserPath -split ";" | Where-Object { $_ -ne "" }
        }
        $AlreadyInPath = $Entries | Where-Object { $_.TrimEnd("\") -ieq $InstallDir.TrimEnd("\") }
        if (-not $AlreadyInPath) {
            $NewPath = ($Entries + $InstallDir) -join ";"
            [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
            Write-Host "Added $InstallDir to User PATH. Restart your terminal to pick up PATH changes."
        }
    }

    $ExePath = Join-Path $InstallDir "seu-reserve.exe"
    if (-not (Test-Path $ExePath)) {
        throw "Installation verification failed: $ExePath not found."
    }

    Write-Host "Installed seu-reserve successfully!"
    Write-Host "Run: `"$ExePath`" --version"
} finally {
    if (Test-Path $TempDir) {
        Remove-Item -Path $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
