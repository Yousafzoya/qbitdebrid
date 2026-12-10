# qBitdebrid (security-patched fork)

> [!WARNING]
> **This fork is 100% vibecoded.** An AI (Claude) wrote every change in this fork. An AI also wrote this description, `PATCHES.md`, and the commit messages. No human wrote or reviewed the code line by line. The upstream project also says that it was built with AI-assisted coding.
>
> The patches were tested only with unit tests and a startup test that used **fake** qBittorrent and TorBox clients. They were **not** tested with a real TorBox account or a real qBittorrent instance. Use at your own risk, and read the code first.
>
> This fork is not from the original developer. Original project: [akhil-rana/qbitdebrid](https://github.com/akhil-rana/qbitdebrid).

## What this fork changes

An AI security review of upstream v0.1.0 (commit `ee5961a`) found these problems. This fork fixes them:

1. **Your IP address leaked to peers.** The upstream README says that the daemon pauses new torrents, but the code did not. qBittorrent kept connecting to peers and trackers with your real IP for up to one hour while TorBox prepared the files. **Fix:** the daemon now stops each tagged torrent before it uploads it to TorBox.
2. **The replacement torrent kept its trackers.** The new `.torrent` still had the original `announce` and `announce-list` entries, so it could announce your IP before the trackers were removed. **Fix:** trackers are removed from the new torrent before qBittorrent gets it.
3. **The proxy had no authentication.** Any device that could reach port 8593 could use your TorBox account. **Fix:** web seed URLs now contain a required secret (`PROXY_SECRET`). Requests without it get HTTP 403, and TorBox is not contacted.
4. **The proxy could add torrents to your TorBox account.** A request for an unknown hash added that hash to your account. **Fix:** the proxy can only serve torrents that are already in your account.
5. **An empty tag processed every torrent.** The tag defaulted to empty, and the upstream `docker run` example did not set it. The daemon then uploaded every torrent in qBittorrent to TorBox and replaced it. **Fix:** the tag defaults to `qbitdebrid`, and an empty tag stops the program.
6. **`0.0.0.0` in the web seed URL.** One setting was the listen address and the URL host, so the Docker setup put `0.0.0.0` in the URL. Windows does not accept that address. **Fix:** new `PROXY_PUBLIC_HOST` setting (default `127.0.0.1`) for the URL.
7. **The port was open on all network interfaces.** **Fix:** `docker-compose.yml` publishes `127.0.0.1:8593:8593`.
8. **DEBUG logs showed the API key.** TorBox's download-link request puts the key in the URL, and httpx logs full URLs. **Fix:** the API key, proxy secret, and qBittorrent password are replaced with `***REDACTED***` in all logs.
9. **Loose file matching.** Files were selected by substring, which could pick the wrong file. **Fix:** exact match first, then a full path-segment match, and ambiguous matches are refused.
10. **Error details in HTTP responses.** Error text could contain the signed CDN link. **Fix:** responses now give a generic error.

New tests are in `tests/test_patches.py`. See `PATCHES.md` for setup. **Do not use the Docker Hub image** (`akhilrana/qbitdebrid`); it does not contain these patches. Build from this repository with `docker compose up -d --build`.

---

*The original README follows. Some instructions in it (for example the `docker run` example and the `/proxy/<hash>/` URL format) do not match this fork.*

**qBitdebrid** is an ultra-fast, lightweight local HTTP Web Seed proxy that allows you to download cached TorBox debrid files directly inside **qBittorrent** at gigabit speeds without requiring a VPN. 

By acting as a bridge, it leverages qBittorrent's native **Web Seeds** feature to stream content securely over a single connection, combining the speed of TorBox with the polished torrent management interface of qBittorrent.

---

##  Features

* **Simple Automation:** Just add a torrent with your specific tag. The daemon automatically detects it, verifies cache, deletes it, and replaces it with a mutated version configured to download directly from TorBox CDN instead of the peer-to-peer network.
* **Maximum Speed:** Downloads directly from TorBox's high-speed, multi-threaded CDN pipelines rather than slow, peer-dependent torrent swarms, easily saturating gigabit connections.
* **Completely Isolated:** Automatically strips out all trackers, DHT, and peer exchange, keeping your network traffic 100% private.
* **No VPN Needed:** Since all P2P torrent activity is handled securely on TorBox's servers, you only download direct files from TorBox's CDN. No local VPN is required!
* **Ultra-Lightweight:** Since you connect only to TorBox's fast server instead of hundreds of P2P peers, CPU and memory usage on your system is virtually non-existent.
* **Native Control:** Pause, play, queue, and manage your downloads anytime utilizing the full power, speed limits, and polished features of qBittorrent.

---

## Docker Deployment

The official Docker image is available on Docker Hub as [akhilrana/qbitdebrid](https://hub.docker.com/r/akhilrana/qbitdebrid).

> 💡 **Configuration Note:** For a full explanation of all available configuration variables, please check the [**.env.example**](./.env.example) file.

### Option A: Docker Compose (Recommended)

Create a `docker-compose.yml` file (check [**docker-compose.yml**](./docker-compose.yml) file for reference):

```yaml
services:
  qbitdebrid:
    image: akhilrana/qbitdebrid:latest
    container_name: qbitdebrid
    restart: unless-stopped
    ports:
      - "8593:8593"
    environment:
      - TORBOX_API_KEY=your_api_key_here
      - QBIT_HOST=192.168.1.50 # IP of your qBittorrent instance
      - QBIT_PORT=8080         # Port of your qBittorrent WebUI
      - PROXY_HOST=0.0.0.0     # Bind to all interfaces inside container
      - PROXY_PREFETCH_BUFFER_MB=256
```

Run the container:
```bash
docker compose up -d
```

### Option B: Docker Run Command

```bash
docker run -d \
  --name qbitdebrid \
  -p 8593:8593 \
  -e TORBOX_API_KEY="your_api_key_here" \
  -e QBIT_HOST="192.168.1.50" \
  -e QBIT_PORT="8080" \
  -e PROXY_HOST="0.0.0.0" \
  -e PROXY_PREFETCH_BUFFER_MB="256" \
  akhilrana/qbitdebrid:latest
```

---

## Local Development Setup

If you prefer to run or build the project locally without Docker:

### 1. Set Up Virtual Environment
```bash
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
```

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure Environment
```bash
cp .env.example .env
# Edit .env and input your TORBOX_API_KEY, QBIT_HOST, and QBIT_PORT
```

### 4. Run the Server
```bash
python -m qbitdebrid.main
```

---

## How It Works (The Lifecycle)

qBitdebrid operates seamlessly in the background as an automated bridge:

1. **Torrent Detection:** You add a magnet link or `.torrent` file to qBittorrent using your configured tag (default: `qbitdebrid`).
2. **Metadata Extraction:** The background watchdog immediately detects the torrent, pauses it, and exports its raw binary from qBittorrent's memory (ensuring compatibility with private trackers).
3. **TorBox Handshake:** The daemon uploads this file to TorBox's API and verifies whether the torrent is already cached in TorBox's database.
4. **The Swap (Mutation):** 
   * The daemon deletes the original torrent from qBittorrent.
   * It constructs a new, mutated `.torrent` binary containing no trackers, no DHT, and a single **Web Seed URL** pointing directly to your local proxy (`http://<PROXY_HOST>:8593/proxy/<hash>/<path>`).
   * It injects this mutated torrent back into qBittorrent with the connection count strictly locked to `max_connections=1`.
5. **Streaming Proxy Proxying:** qBittorrent begins "downloading" the file. Under the hood, it sends HTTP range requests to our local proxy. The proxy dynamically resolves the real TorBox CDN download link, prefetches 4MB chunks of the file in memory, and feeds them back to qBittorrent over a single, highly stable TCP pipe. No P2P connections are ever established locally, meaning **no VPN is required!**

---

##  Limitations & Disclaimer

* **Unconventional Use Case:** Using qBittorrent strictly as a direct HTTP download manager is highly unconventional. We strongly prefer and encourage you to seed and actively participate in P2P networks to support the sharing community whenever possible.
* **Flaky Web Seed Implementation:** The HTTP and Web Peer (Web Seed) implementation in `libtorrent` (which powers qBittorrent) is notoriously flaky and unreliable. It can occasionally stall or break, requiring a manual restart of the qBittorrent client to restore the stream connection.
* **No Anonymity Guarantee:** We **do not guarantee anonymity** when running without a VPN. If you choose not to use a VPN, you should completely secure your torrent client (for example, by binding qBittorrent's network interface strictly to a local IP address) to prevent accidental leaks.
* **AI-Assisted Development:** This project was built with the help of AI-assisted coding agents (Not Vibe Coded). It has not been thoroughly tested in all possible environments and edge cases. Though the oscestratation is completely done by me and every single line of code is heavily reviewed. Please use it at your own discretion.

