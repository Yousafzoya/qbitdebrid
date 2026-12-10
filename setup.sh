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

existing_secret=""; skip=0
if [[ -f .env ]]; then
  existing_secret=$(grep -E '^PROXY_SECRET=' .env | head -1 | cut -d= -f2- | tr -d "'\"" || true)
  read -rp "A .env file already exists. Keep it and only rebuild? (y/n) [y] " a
  [[ "${a:-y}" =~ ^[Yy] ]] && skip=1
fi

if [[ $skip -eq 0 ]]; then
  say "\nYou find your TorBox API key at https://torbox.app/settings (API section)."
  key=""; while [[ -z "$key" ]]; do read -rsp "TorBox API key (hidden): " key; echo; done
  say "\nqBittorrent: turn on Tools > Options > Web UI first. Use a username and password."
  read -rp "qBittorrent WebUI port [8080]: " port; port=${port:-8080}
  [[ "$port" =~ ^[0-9]+$ ]] || fail "The port must be a number."
  read -rp "qBittorrent WebUI username [admin]: " user; user=${user:-admin}
  read -rsp "qBittorrent WebUI password (hidden): " pass; echo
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
  mv .env.new .env && chmod 600 .env
  say "[OK] Wrote .env"
fi

[[ $DRY -eq 1 ]] && { say "Dry run: .env written, Docker skipped."; exit 0; }

say "\nBuilding and starting the container. The first build takes a few minutes..."
docker compose up -d --build

for _ in $(seq 30); do
  curl -fs http://127.0.0.1:8593/health >/dev/null 2>&1 && ok=1 && break; sleep 2
done
[[ "${ok:-0}" -eq 1 ]] || fail "The proxy did not start. Run 'docker logs qbitdebrid' to see why."
say "[OK] Proxy is running on http://127.0.0.1:8593"

sleep 3
if docker logs qbitdebrid 2>&1 | grep -q qbit_connected; then say "[OK] qBitdebrid logged in to qBittorrent."
else say "[!] qBitdebrid could not log in to qBittorrent yet. Check that Web UI is on and the login is correct, then run setup again."; fi

say "\n=== How to use it ===
1. In qBittorrent, add a torrent.
2. Give it the tag:  qbitdebrid
3. qBitdebrid stops it, sends it to TorBox, and swaps it for a TorBox download.
   Torrents without the tag are never touched.

Stop:  docker compose down
Logs:  docker logs -f qbitdebrid\n"
