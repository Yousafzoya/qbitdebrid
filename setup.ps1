# qBitdebrid (patched fork) - Windows setup
# Written by an AI (Claude). Read it before you run it.
#
# What it does:
#   1. Checks that Docker Desktop is running.
#   2. Asks for your TorBox API key and qBittorrent WebUI login.
#   3. Makes a random PROXY_SECRET and writes .env (keeps an existing secret).
#   4. Builds and starts the container from THIS folder (not Docker Hub).
#   5. Checks that the proxy answers and that it can log in to qBittorrent.
#
# Run it with setup.bat, or:  powershell -ExecutionPolicy Bypass -File setup.ps1
# -DryRun writes .env only and skips Docker.
# -Rebuild keeps an existing .env without asking (used by update.ps1).

param([switch]$DryRun, [switch]$Rebuild)

# "Continue", not "Stop": in Windows PowerShell 5.1, "Stop" turns any stderr output
# from docker (progress text, Python logs) into a fatal error. Every step below
# checks its own result instead.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

function Say($text, $color = "White") { Write-Host $text -ForegroundColor $color }
function Fail($text) { Say "`nERROR: $text" Red; if (-not $DryRun) { Read-Host "Press Enter to close" | Out-Null }; exit 1 }

function Read-Secret($prompt) {
    $sec = Read-Host -Prompt $prompt -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

function Read-Default($prompt, $default) {
    $v = Read-Host -Prompt "$prompt [$default]"
    if ([string]::IsNullOrWhiteSpace($v)) { return $default } else { return $v.Trim() }
}

function New-ProxySecret {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes); $rng.Dispose()
    return ([Convert]::ToBase64String($bytes)).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

# Docker Compose reads single-quoted values literally, so quote anything unusual.
function Format-EnvValue($v) {
    if ($v -match "'") { Fail "Values cannot contain a single quote ('). Change that password in qBittorrent, then run setup again." }
    if ($v -match '^[A-Za-z0-9._@:/+-]*$') { return $v }
    return "'$v'"
}

function Get-EnvValue($lines, $key) {
    foreach ($l in $lines) { if ($l -match "^$key=(.*)$") { return $Matches[1].Trim("'", '"') } }
    return $null
}

function Set-EnvValue([System.Collections.Generic.List[string]]$lines, $key, $value) {
    $line = "$key=" + (Format-EnvValue $value)
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^$key=") { $lines[$i] = $line; return }
    }
    $lines.Add($line)
}

Say "`n=== qBitdebrid (patched fork) setup ===" Cyan
Say "This fork was written by an AI and was not tested with a real TorBox account." Yellow
Say "Test it with one small torrent first.`n" Yellow

# 1. Docker
if (-not $DryRun) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail "Docker is not installed. Install Docker Desktop from https://www.docker.com/products/docker-desktop/ , start it, then run setup again."
    }
    docker info *> $null
    if ($LASTEXITCODE -ne 0) { Fail "Docker Desktop is not running. Start Docker Desktop, wait until it says 'Engine running', then run setup again." }
    Say "[OK] Docker is running." Green
}

# 2. Existing .env?
$envPath = Join-Path $PSScriptRoot ".env"
$existingSecret = $null
$old = $null
if (Test-Path $envPath) {
    $old = Get-Content $envPath
    $existingSecret = Get-EnvValue $old "PROXY_SECRET"
    if ($Rebuild) {
        $skipConfig = $true
        Say "[OK] Using your existing settings (.env)." Green
    } else {
        $ans = Read-Default "A .env file already exists. Keep it and only rebuild? (y/n)" "y"
        if ($ans -match '^[Yy]') { $skipConfig = $true }
    }
}

if (-not $skipConfig) {
    # Values from an existing .env become the defaults, so a re-run only changes what you type.
    $oldKey  = if ($old) { Get-EnvValue $old "TORBOX_API_KEY" } else { $null }
    $oldPass = if ($old) { Get-EnvValue $old "QBIT_PASSWORD" } else { $null }
    $defPort = if ($old -and (Get-EnvValue $old "QBIT_PORT")) { Get-EnvValue $old "QBIT_PORT" } else { "8080" }
    $defUser = if ($old -and (Get-EnvValue $old "QBIT_USERNAME")) { Get-EnvValue $old "QBIT_USERNAME" } else { "admin" }
    $defMode = if ($old -and (Get-EnvValue $old "PROCESS_MODE")) { Get-EnvValue $old "PROCESS_MODE" } else { "opt-in" }
    $defIn   = if ($old -and (Get-EnvValue $old "TORRENT_PROCESS_TAG")) { Get-EnvValue $old "TORRENT_PROCESS_TAG" } else { "qbitdebrid" }
    $defOut  = if ($old -and (Get-EnvValue $old "TORRENT_EXCLUDE_TAG")) { Get-EnvValue $old "TORRENT_EXCLUDE_TAG" } else { "normal" }
    $defDl   = if ($old -and (Get-EnvValue $old "DOWNLOAD_MODE")) { Get-EnvValue $old "DOWNLOAD_MODE" } else { "direct" }
    $defDir  = if ($old -and (Get-EnvValue $old "HOST_DOWNLOADS_DIR")) { Get-EnvValue $old "HOST_DOWNLOADS_DIR" } else { Join-Path $HOME "Downloads" }

    Say "`nYou find your TorBox API key at https://torbox.app/settings (API section)." Gray
    $apiKey = ""
    while ([string]::IsNullOrWhiteSpace($apiKey)) {
        if ($oldKey) {
            $apiKey = (Read-Secret "TorBox API key (hidden, Enter = keep current)").Trim()
            if (-not $apiKey) { $apiKey = $oldKey }
        } else { $apiKey = (Read-Secret "TorBox API key (hidden)").Trim() }
    }

    Say "`nqBittorrent: turn on Tools > Options > Web UI first. Use a username and password." Gray
    $qbitPort = Read-Default "qBittorrent WebUI port" $defPort
    if ($qbitPort -notmatch '^\d+$') { Fail "The port must be a number." }
    $qbitUser = Read-Default "qBittorrent WebUI username" $defUser
    if ($oldPass) {
        $qbitPass = Read-Secret "qBittorrent WebUI password (hidden, Enter = keep current)"
        if (-not $qbitPass) { $qbitPass = $oldPass }
    } else { $qbitPass = Read-Secret "qBittorrent WebUI password (hidden)" }

    Say "`nHow should torrents get to TorBox?" Gray
    Say "  opt-in : only torrents with the TorBox tag go through TorBox." Gray
    Say "  opt-out: every NEW torrent goes through TorBox, unless it has the normal tag." Gray
    Say "           (Older, complete, and private-tracker torrents are skipped unless you tag them.)" Gray
    $mode = ""
    while ($mode -notin @("opt-in", "opt-out")) {
        $mode = (Read-Default "Mode (opt-in / opt-out)" $defMode).ToLower()
        if ($mode -eq "in") { $mode = "opt-in" } elseif ($mode -eq "out") { $mode = "opt-out" }
    }
    $tagIn  = Read-Default "Tag that SENDS a torrent through TorBox" $defIn
    $tagOut = Read-Default "Tag that KEEPS a torrent off TorBox" $defOut
    foreach ($t in @($tagIn, $tagOut)) {
        if ($t -notmatch '^[A-Za-z0-9._-]+$') { Fail "Tags can contain only letters, digits, '.', '_' and '-'. '$t' is not valid." }
    }
    if ($tagIn -eq $tagOut) { Fail "The two tags must be different." }

    Say "`nHow should files come from TorBox?" Gray
    Say "  direct : qbitdebrid downloads the files itself into your download folder (fastest)." Gray
    Say "  webseed: qBittorrent downloads them from qbitdebrid (slower, max 3 connections)." Gray
    $dlMode = ""
    while ($dlMode -notin @("direct", "webseed")) { $dlMode = (Read-Default "Download mode (direct / webseed)" $defDl).ToLower() }
    $dlDir = ""
    if ($dlMode -eq "direct") {
        Say "`nDirect mode needs the folder that CONTAINS qBittorrent's download folders." Gray
        Say "Docker gets read/write access to this folder." Gray
        while (-not $dlDir) {
            $dlDir = (Read-Default "Download folder" $defDir).TrimEnd('\')
            if (-not (Test-Path -LiteralPath $dlDir -PathType Container)) { Say "That folder does not exist." Yellow; $dlDir = "" }
        }
    }

    $secret = if ($existingSecret -and $existingSecret.Length -ge 24) { $existingSecret } else { New-ProxySecret }
    if ($existingSecret -and $secret -eq $existingSecret) { Say "[OK] Kept your existing PROXY_SECRET (existing torrents keep working)." Green }

    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($l in (Get-Content (Join-Path $PSScriptRoot ".env.example"))) { $lines.Add($l) }
    Set-EnvValue $lines "TORBOX_API_KEY" $apiKey
    Set-EnvValue $lines "QBIT_HOST" "host.docker.internal"
    Set-EnvValue $lines "QBIT_PORT" $qbitPort
    Set-EnvValue $lines "QBIT_USERNAME" $qbitUser
    Set-EnvValue $lines "QBIT_PASSWORD" $qbitPass
    Set-EnvValue $lines "PROXY_SECRET" $secret
    Set-EnvValue $lines "PROCESS_MODE" $mode
    Set-EnvValue $lines "TORRENT_PROCESS_TAG" $tagIn
    Set-EnvValue $lines "TORRENT_EXCLUDE_TAG" $tagOut
    Set-EnvValue $lines "DOWNLOAD_MODE" $dlMode
    Set-EnvValue $lines "HOST_DOWNLOADS_DIR" $dlDir

    # UTF-8 without BOM: a BOM would corrupt the first key name.
    [IO.File]::WriteAllText($envPath, (($lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))
    Say "[OK] Wrote .env" Green
}

if ($DryRun) { Say "Dry run: .env written, Docker skipped." Yellow; exit 0 }

# 3. Build and start
Say "`nBuilding and starting the container. The first build takes a few minutes..." Cyan
# Remove a qbitdebrid container left by an older folder. It holds no data; all settings are in .env.
docker rm -f qbitdebrid *> $null
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { Fail "docker compose failed. Read the messages above." }

# 4. Health check
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8593/health" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch {}
    Start-Sleep -Seconds 2
}
if (-not $ok) { Fail "The proxy did not start. Run 'docker logs qbitdebrid' to see why." }
Say "[OK] Proxy is running on http://127.0.0.1:8593" Green

# 5. qBittorrent login check
Start-Sleep -Seconds 3
$logs = (docker logs qbitdebrid 2>&1) -join "`n"
if ($logs -match "qbit_connected") {
    Say "[OK] qBitdebrid logged in to qBittorrent." Green
} else {
    Say "[!] qBitdebrid could not log in to qBittorrent yet." Yellow
    Say "    - Make sure qBittorrent is open and Web UI is on (Tools > Options > Web UI)." Yellow
    Say "    - Check the port, username, and password, then run setup again." Yellow
    Say "    - qBitdebrid keeps trying in the background." Yellow
}

$final  = Get-Content $envPath
$fMode  = Get-EnvValue $final "PROCESS_MODE";        if (-not $fMode) { $fMode = "opt-in" }
$fIn    = Get-EnvValue $final "TORRENT_PROCESS_TAG"; if (-not $fIn)   { $fIn = "qbitdebrid" }
$fOut   = Get-EnvValue $final "TORRENT_EXCLUDE_TAG"; if (-not $fOut)  { $fOut = "normal" }
Say "`n=== How to use it (mode: $fMode) ===" Cyan
if ($fMode -eq "opt-out") {
    Say "Every NEW torrent goes through TorBox automatically."
    Say "To keep a torrent off TorBox, give it the tag '$fOut' in the Add Torrent window."
    Say "To change a TorBox torrent back to normal, add the tag '$fOut' to it."
    Say "Older torrents: give them the tag '$fIn' to send them through TorBox."
    Say "Complete and private-tracker torrents are skipped unless you tag them '$fIn'."
} else {
    Say "Only torrents with the tag '$fIn' go through TorBox."
    Say "Torrents without the tag are never touched."
    Say "To change a TorBox torrent back to normal, add the tag '$fOut' to it."
}
Say "Magnet links: set 'Stop condition' to 'Metadata received' in the Add Torrent window."
Say "Direct downloads: progress at http://127.0.0.1:8593/status (tags: tb-downloading, tb-done)."
Say "`nStop:     docker compose down"
Say "Logs:     docker logs -f qbitdebrid"
Say "Update:   double-click update.bat (keeps your settings)`n"
Read-Host "Press Enter to close" | Out-Null
