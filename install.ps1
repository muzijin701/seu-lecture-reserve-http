#!/usr/bin/env pwsh
$ErrorActionPreference = "Stop"

$Repo = if ($env:SEU_RESERVE_REPO) { $env:SEU_RESERVE_REPO } else { "muzijin701/seu-lecture-reserve-http" }
$InstallDir = if ($env:SEU_RESERVE_INSTALL_DIR) { $env:SEU_RESERVE_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA "Programs\seu-reserve" }
$LocalArchive = $env:SEU_RESERVE_ARCHIVE
$NoModifyPath = $env:SEU_RESERVE_NO_MODIFY_PATH -eq "1"

$archRaw = $env:PROCESSOR_ARCHITECTURE
$osArch = $null
try {
    $osArch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
} catch {
    $osArch = $archRaw
}
if ($osArch -ieq "Arm64" -or $archRaw -ieq "ARM64") {
    $Arch = "arm64"
} elseif ($osArch -ieq "X64" -or $archRaw -ieq "AMD64" -or $archRaw -ieq "x86_64") {
    $Arch = "x86_64"
} else {
    throw "Unsupported Windows architecture '$osArch' ('$archRaw')."
}

$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("seu-reserve-install-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null

try {
    if ($LocalArchive) {
        $ArchivePath = (Resolve-Path -LiteralPath $LocalArchive).Path
    } else {
        $ReleaseApi = "https://api.github.com/repos/$Repo/releases/latest"
        Write-Host "Fetching latest release metadata from $Repo..."
        $Release = Invoke-RestMethod -Uri $ReleaseApi -Headers @{ "User-Agent" = "seu-reserve-installer" }
        $Pattern = "windows-$Arch\.zip$"
        $Asset = $Release.assets | Where-Object { $_.name -match $Pattern } | Select-Object -First 1
        if (-not $Asset -and $Arch -eq "arm64") {
            # Windows 11 ARM64 (OS build >= 22000) supports x64 emulation.
            $SupportsX64Emulation = [System.Environment]::OSVersion.Version.Build -ge 22000
            if ($SupportsX64Emulation) {
                $FallbackPattern = "windows-x86_64\.zip$"
                $Asset = $Release.assets | Where-Object { $_.name -match $FallbackPattern } | Select-Object -First 1
                if ($Asset) {
                    Write-Host "Notice: No native windows-arm64.zip release asset found; falling back to $($Asset.name) via Windows x64 emulation."
                }
            }
            if (-not $Asset) {
                throw "No compatible Windows ARM64 release asset found in latest release of $Repo (x64 emulation supported: $SupportsX64Emulation)."
            }
        }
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
        foreach ($line in (Get-Content -LiteralPath $SumsPath -Encoding UTF8)) {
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
        $ActualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ArchivePath).Hash.ToLowerInvariant()
        if ($ActualHash -ne $ExpectedHash) {
            throw "SHA256 verification failed for $($Asset.name): expected $ExpectedHash, got $ActualHash."
        }
        Write-Host "Verified SHA256 checksum."
    }

    $ExtractDir = Join-Path $TempDir "unpacked"
    New-Item -ItemType Directory -Force -Path $ExtractDir | Out-Null
    Write-Host "Extracting archive..."
    Expand-Archive -LiteralPath $ArchivePath -DestinationPath $ExtractDir -Force

    if (-not (Test-Path -LiteralPath (Join-Path $ExtractDir "seu-reserve.exe") -PathType Leaf)) {
        throw "Archive verification failed: seu-reserve.exe not found in extracted package."
    }

    $Target = [System.IO.DirectoryInfo]($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir))
    if (-not $Target.Parent) {
        throw "Use a dedicated installation subdirectory instead of the root directory."
    }
    New-Item -ItemType Directory -Force -Path $Target.Parent.FullName | Out-Null
    $InstallDir = Join-Path $Target.Parent.FullName $Target.Name
    $BackupDir = $null
    $AllowedEntries = @("seu-reserve.exe", "seu-reserve", "_internal", "LICENSE", ".seu-reserve-install")
    if (Test-Path -LiteralPath $InstallDir) {
        $Existing = Get-Item -LiteralPath $InstallDir -Force
        if (-not $Existing.PSIsContainer -or ($Existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "Install path '$InstallDir' must be a directory that is not a link."
        }
        foreach ($item in (Get-ChildItem -Force -LiteralPath $InstallDir)) {
            if ($AllowedEntries -notcontains $item.Name) {
                throw "Refusing to overwrite non-empty directory '$InstallDir' containing unrelated entry '$($item.Name)'. Use a dedicated subdirectory such as '$env:LOCALAPPDATA\Programs\seu-reserve'."
            }
        }
        $BackupDir = "$InstallDir.bak-$([Guid]::NewGuid().ToString('N').Substring(0, 8))"
        try {
            [System.IO.Directory]::Move($InstallDir, $BackupDir)
        } catch {
            throw "Failed to move existing installation '$InstallDir' (is seu-reserve still running? Stop it and retry): $($_.Exception.Message)"
        }
    }

    Write-Host "Installing to $InstallDir..."
    $CreatedInstallDir = $false
    try {
        New-Item -ItemType Directory -Path $InstallDir | Out-Null
        $CreatedInstallDir = $true
        foreach ($item in (Get-ChildItem -Force -LiteralPath $ExtractDir)) {
            Copy-Item -LiteralPath $item.FullName -Destination $InstallDir -Recurse -Force
        }
        $MarkerPath = Join-Path $InstallDir ".seu-reserve-install"
        if (-not (Test-Path -LiteralPath $MarkerPath)) {
            Set-Content -LiteralPath $MarkerPath -Value "seu-reserve" -Encoding UTF8
        }
        $ExePath = Join-Path $InstallDir "seu-reserve.exe"
        if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
            throw "Installation verification failed: $ExePath not found."
        }
    } catch {
        try {
            if ($CreatedInstallDir) {
                Remove-Item -LiteralPath $InstallDir -Recurse -Force
            }
            if ($BackupDir) {
                [System.IO.Directory]::Move($BackupDir, $InstallDir)
            }
        } catch {
            throw "Installation rollback failed for '$InstallDir' (backup: '$BackupDir'): $($_.Exception.Message)"
        }
        throw
    }
    if ($BackupDir) {
        Remove-Item -LiteralPath $BackupDir -Recurse -Force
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

    $UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
    $DataDir = Join-Path $UserHome ".seu-reserve"
    Write-Host "Installed seu-reserve successfully!"
    Write-Host "Program directory: $InstallDir"
    Write-Host "Data directory:    $DataDir"
    Write-Host "Run:               `"$ExePath`" --version"
} finally {
    if (Test-Path -LiteralPath $TempDir) {
        Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
