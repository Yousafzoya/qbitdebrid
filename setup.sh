#!/usr/bin/env bash
# qBitdebrid (patched fork) - Linux/macOS setup
# Written by an AI (Claude). Read it before you run it.
# Same steps as setup.ps1. --dry-run writes .env only and skips Docker.
set -euo pipefail
cd "$(dirname "$0")"

DRY=0; [[ "${1:-}" == "--dry-run" ]] && DRY=1
say()  { printf '%b\n' "$*"; }
fail() { say "\nERROR: $*"; exit 1; }

fmt() {  # Docker Compose reads single-quoted values literally (single quotes are refused earlier)
  local v="$1"
  if [[ "$v" =~ ^[A-Za-z0-9._@:/+-]*$ ]]; then printf '%s' "$v"; else printf "'%s'" "$v"; fi
}
setv() {  # setv FILE KEY VALUE
  local f="$1" k="$2" line; line="$k=$(fmt "$3")"
  if grep -q "^$k=" "$f"; then
    awk -v k="$k" -v l="$line" 'index($0, k"=")==1 {print l; next} {print}' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
  else echo "$line" >> "$f"; fi
}

say "\n=== qBitdebrid (patched fork) setup ==="
say "This fork was written by an AI and was not tested with a real TorBox account."
say "Test it with one small torrent first.\n"

if [[ $DRY -eq 0 ]]; then
  command -v docker >/dev/null || fail "Docker is not installed."
  docker info >/dev/null 2>&1 || fail "Docker is not running (or your user cannot use it)."
  docker compose version >/dev/null 2>&1 || fail "The Docker Compose plugin is missing."
  say "[OK] Docker is running."
fi

getv() { [[ -f .env ]] && grep -E "^$1=" .env | head -1 | cut -d= -f2- | sed "s/^'//; s/'$//" || true; }
existing_secret=""; skip=0
if [[ -f .env ]]; then
  existing_secret=$(getv PROXY_SECRET)
  read -rp "A .env file already exists. Keep it and only rebuild? (y/n) [y] " a
  [[ "${a:-y}" =~ ^[Yy] ]] && skip=1
fi

if [[ $skip -eq 0 ]]; then
  say "\nYou find your TorBox API key at https://torbox.app/settings (API section)."
  old_key=$(getv TORBOX_API_KEY); old_pass=$(getv QBIT_PASSWORD)
  def_port=$(getv QBIT_PORT); def_port=${def_port:-8080}
  def_user=$(getv QBIT_USERNAME); def_user=${def_user:-admin}
  def_mode=$(getv PROCESS_MODE); def_mode=${def_mode:-opt-in}
  def_in=$(getv TORRENT_PROCESS_TAG); def_in=${def_in:-qbitdebrid}
  def_out=$(getv TORRENT_EXCLUDE_TAG); def_out=${def_out:-normal}
  key=""
  while [[ -z "$key" ]]; do
    if [[ -n "$old_key" ]]; then read -rsp "TorBox API key (hidden, Enter = keep current): " key; echo; key=${key:-$old_key}
    else read -rsp "TorBox API key (hidden): " key; echo; fi
  done
  say "\nqBittorrent: turn on Tools > Options > Web UI first. Use a username and password."
  read -rp "qBittorrent WebUI port [$def_port]: " port; port=${port:-$def_port}
  [[ "$port" =~ ^[0-9]+$ ]] || fail "The port must be a number."
  read -rp "qBittorrent WebUI username [$def_user]: " user; user=${user:-$def_user}
  if [[ -n "$old_pass" ]]; then read -rsp "qBittorrent WebUI password (hidden, Enter = keep current): " pass; echo; pass=${pass:-$old_pass}
  else read -rsp "qBittorrent WebUI password (hidden): " pass; echo; fi
  say "\nHow should torrents get to TorBox?
  opt-in : only torrents with the TorBox tag go through TorBox.
  opt-out: every NEW torrent goes through TorBox, unless it has the normal tag.
           (Older, complete, and private-tracker torrents are skipped unless you tag them.)"
  mode=""
  while [[ "$mode" != "opt-in" && "$mode" != "opt-out" ]]; do
    read -rp "Mode (opt-in / opt-out) [$def_mode]: " mode; mode=$(echo "${mode:-$def_mode}" | tr 'A-Z' 'a-z')
    [[ "$mode" == "in" ]] && mode=opt-in; [[ "$mode" == "out" ]] && mode=opt-out
  done
  read -rp "Tag that SENDS a torrent through TorBox [$def_in]: " tag_in; tag_in=${tag_in:-$def_in}
  read -rp "Tag that KEEPS a torrent off TorBox [$def_out]: " tag_out; tag_out=${tag_out:-$def_out}
  for t in "$tag_in" "$tag_out"; do [[ "$t" =~ ^[A-Za-z0-9._-]+$ ]] || fail "Tags can contain only letters, digits, '.', '_' and '-'. '$t' is not valid."; done
  [[ "$tag_in" != "$tag_out" ]] || fail "The two tags must be different."
  def_dl=$(getv DOWNLOAD_MODE); def_dl=${def_dl:-direct}
  def_dir=$(getv HOST_DOWNLOADS_DIR); def_dir=${def_dir:-$HOME/Downloads}
  say "\nHow should files come from TorBox?
  direct : qbitdebrid downloads the files itself into your download folder (fastest).
  webseed: qBittorrent downloads them from qbitdebrid (slower, max 3 connections)."
  dl_mode=""
  while [[ "$dl_mode" != "direct" && "$dl_mode" != "webseed" ]]; do
    read -rp "Download mode (direct / webseed) [$def_dl]: " dl_mode; dl_mode=$(echo "${dl_mode:-$def_dl}" | tr 'A-Z' 'a-z')
  done
  dl_dir=""
  if [[ "$dl_mode" == "direct" ]]; then
    say "Direct mode needs the folder that CONTAINS qBittorrent's download folders. Docker gets read/write access to it."
    while [[ -z "$dl_dir" ]]; do
      read -rp "Download folder [$def_dir]: " dl_dir; dl_dir=${dl_dir:-$def_dir}; dl_dir=${dl_dir%/}
      [[ -d "$dl_dir" ]] || { say "That folder does not exist."; dl_dir=""; }
    done
  fi
  for v in "$key" "$user" "$pass"; do
    [[ "$v" == *"'"* ]] && fail "Values cannot contain a single quote ('). Change that password in qBittorrent, then run setup again."
  done

  if [[ ${#existing_secret} -ge 24 ]]; then secret="$existing_secret"; say "[OK] Kept your existing PROXY_SECRET."
  else secret=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))" 2>/dev/null || head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'); fi

  cp .env.example .env.new
  setv .env.new TORBOX_API_KEY "$key"
  setv .env.new QBIT_HOST "host.docker.internal"
  setv .env.new QBIT_PORT "$port"
  setv .env.new QBIT_USERNAME "$user"
  setv .env.new QBIT_PASSWORD "$pass"
  setv .env.new PROXY_SECRET "$secret"
  setv .env.new PROCESS_MODE "$mode"
  setv .env.new TORRENT_PROCESS_TAG "$tag_in"
  setv .env.new TORRENT_EXCLUDE_TAG "$tag_out"
  setv .env.new DOWNLOAD_MODE "$dl_mode"
  setv .env.new HOST_DOWNLOADS_DIR "$dl_dir"
  mv .env.new .env && chmod 600 .env
  say "[OK] Wrote .env"
fi

[[ $DRY -eq 1 ]] && { say "Dry run: .env written, Docker skipped."; exit 0; }

say "\nBuilding and starting the container. The first build takes a few minutes..."
# Remove a qbitdebrid container left by an older folder. It holds no data; all settings are in .env.
docker rm -f qbitdebrid >/dev/null 2>&1 || true
docker compose up -d --build

for _ in $(seq 30); do
  curl -fs http://127.0.0.1:8593/health >/dev/null 2>&1 && ok=1 && break; sleep 2
done
[[ "${ok:-0}" -eq 1 ]] || fail "The proxy did not start. Run 'docker logs qbitdebrid' to see why."
say "[OK] Proxy is running on http://127.0.0.1:8593"

sleep 3
if docker logs qbitdebrid 2>&1 | grep -q qbit_connected; then say "[OK] qBitdebrid logged in to qBittorrent."
else say "[!] qBitdebrid could not log in to qBittorrent yet. Check that Web UI is on and the login is correct, then run setup again."; fi

f_mode=$(getv PROCESS_MODE); f_in=$(getv TORRENT_PROCESS_TAG); f_out=$(getv TORRENT_EXCLUDE_TAG)
say "\n=== How to use it (mode: ${f_mode:-opt-in}) ==="
if [[ "$f_mode" == "opt-out" ]]; then
  say "Every NEW torrent goes through TorBox automatically.
To keep a torrent off TorBox, give it the tag '$f_out' in the Add Torrent window.
To change a TorBox torrent back to normal, add the tag '$f_out' to it.
Older, complete, and private-tracker torrents: tag them '$f_in' to send them through TorBox."
else
  say "Only torrents with the tag '$f_in' go through TorBox. Torrents without the tag are never touched."
fi
say "Magnet links: set 'Stop condition' to 'Metadata received' in the Add Torrent window.

Stop:  docker compose down
Logs:  docker logs -f qbitdebrid\n"
