# Security patches (unofficial)

> This file, like everything else in this fork, was written by an AI (Claude). The code is 100% vibecoded.

This is a patched copy of qBitdebrid v0.1.0 (upstream commit ee5961a). It is not from the original developer.

## What changed

1. **Torrents stop at once.** The daemon now stops each tagged torrent before it uploads it to TorBox. The original code did not, so qBittorrent connected to peers with your real IP for up to one hour.
2. **Trackers are removed from the new torrent.** The original kept the trackers in the replacement `.torrent`, so it could announce your IP before the trackers were deleted.
3. **The proxy needs a secret.** Web seed URLs are now `/proxy/<PROXY_SECRET>/<hash>/<path>`. A request without the correct secret gets 403, and TorBox is not contacted.
4. **The proxy cannot add torrents to your account.** The original added any requested hash to TorBox. Now only torrents that are already in your account can be served.
5. **A tag is required.** `TORRENT_PROCESS_TAG` defaults to `qbitdebrid`, and an empty value stops the program. The original processed every torrent when the tag was empty.
6. **Separate listen and connect addresses.** `PROXY_HOST` is the listen address. `PROXY_PUBLIC_HOST` (default `127.0.0.1`) goes into the web seed URL. The original put `0.0.0.0` in the URL, which Windows does not accept.
7. **The port is open only on this computer.** `docker-compose.yml` publishes `127.0.0.1:8593:8593`.
8. **Secrets are removed from logs.** The API key, proxy secret, and qBittorrent password are replaced with `***REDACTED***` in all logs, including DEBUG.
9. **Exact file matching.** The original selected files with a loose substring match. Now an exact match is used first, then a full path-segment match, and an ambiguous match is refused.
10. **No error details in HTTP responses.** Error text can contain the signed CDN link.

## Setup

1. Copy `.env.example` to `.env`.
2. Set `TORBOX_API_KEY`.
3. Set `PROXY_SECRET`. Generate one with:
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`
4. Build and start the container from this folder: `docker compose up -d --build`
5. Add torrents in qBittorrent with the tag `qbitdebrid`.

Do not use the Docker Hub image. It does not contain these patches.

## Not tested

These patches were tested with unit tests and a startup test that used fake qBittorrent and TorBox clients. They were not tested against a real TorBox account or a real qBittorrent instance.
