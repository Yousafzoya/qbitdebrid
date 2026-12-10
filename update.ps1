# qBitdebrid (patched fork) - Windows updater
# Written by an AI (Claude). Read it before you run it.
#
# What it does:
#   1. Asks GitHub for the newest version of Yousafzoya/qbitdebrid (branch main).
#   2. If it is newer than what this folder has, downloads that exact version
#      and copies it into THIS folder. Your .env file is never touched.
#   3. Runs setup.ps1 -Rebuild, which rebuilds and restarts the container
#      with your current settings.
#
# Run it with update.bat, or:  powershell -ExecutionPolicy Bypass -File update.ps1

$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

$Repo   = "Yousafzoya/qbitdebrid"
$Branch = "main"

function Say($text, $color = "White") { Write-Host $text -ForegroundColor $color }
function Fail($text) { Say "`nERROR: $text" Red; Read-Host "Press Enter to close" | Out-Null; exit 1 }

# Older Windows PowerShell versions do not use TLS 1.2 by default; GitHub requires it.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

Say "`n=== qBitdebrid updater ===" Cyan

if (-not (Test-Path (Join-Path $PSScriptRoot "docker-compose.yml"))) {
    Fail "This is not a qbitdebrid folder. Put update.ps1 in the folder that has setup.bat and docker-compose.yml."
}

# 1. Newest version on GitHub
$versionFile = Join-Path $PSScriptRoot ".version"
$current = if (Test-Path $versionFile) { (Get-Content $versionFile -Raw).Trim() } else { "" }
try {
    $latest = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/commits/$Branch" `
        -Headers @{ "User-Agent" = "qbitdebrid-updater"; "Accept" = "application/vnd.github+json" } -TimeoutSec 20
} catch {
    Fail "Could not reach GitHub. Check your internet connection. ($($_.Exception.Message))"
}
$sha = [string]$latest.sha
if ($sha -notmatch '^[0-9a-f]{40}$') { Fail "GitHub sent an unexpected answer." }
$short = $sha.Substring(0, 7)
$title = ([string]$latest.commit.message -split "`n")[0]

if ($current -eq $sha) {
    Say "[OK] You already have the newest version ($short)." Green
    $ans = Read-Host "Rebuild and restart anyway? (y/n) [n]"
    if ($ans -notmatch '^[Yy]') { exit 0 }
} else {
    $from = if ($current) { $current.Substring(0, [Math]::Min(7, $current.Length)) } else { "unknown" }
    Say "Updating from $from to $short" Cyan
    Say "Newest change: $title" Gray

    # 2. Download that exact version and copy it over this folder
    $tmp = Join-Path $env:TEMP ("qbitdebrid-update-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $zip = Join-Path $tmp "qbitdebrid.zip"
        try {
            Invoke-WebRequest -Uri "https://github.com/$Repo/archive/$sha.zip" -OutFile $zip -UseBasicParsing -TimeoutSec 120
        } catch {
            Fail "The download failed. ($($_.Exception.Message))"
        }
        try {
            Expand-Archive -Path $zip -DestinationPath $tmp -Force
        } catch {
            Fail "Could not extract the download. ($($_.Exception.Message))"
        }
        $inner = Get-ChildItem -Path $tmp -Directory | Select-Object -First 1
        if (-not $inner -or -not (Test-Path (Join-Path $inner.FullName "docker-compose.yml"))) {
            Fail "The download does not look like qbitdebrid. Nothing was changed."
        }

        # robocopy merges folders reliably. /XF .env keeps your settings, even if a
        # future zip ever contained one. Exit codes below 8 mean success.
        robocopy $inner.FullName $PSScriptRoot /E /XF .env .version /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { Fail "Copying the new files failed (robocopy code $LASTEXITCODE)." }

        [IO.File]::WriteAllText($versionFile, $sha)
        Say "[OK] Files updated to $short. Your .env was not changed." Green
    } finally {
        Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 3. Rebuild with the current settings (the NEW setup.ps1, just copied in)
if (-not (Test-Path (Join-Path $PSScriptRoot ".env"))) {
    Say "`nNo .env file yet, so the setup will ask its questions." Yellow
}
& (Join-Path $PSScriptRoot "setup.ps1") -Rebuild
