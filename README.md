# qBitdebrid (security-patched fork)

> [!WARNING]
> **This fork is 100% vibecoded.** An AI (Claude) wrote every change in this fork. An AI also wrote this description, `PATCHES.md`, and the commit messages. No human wrote or reviewed the code line by line. The upstream project also says that it was built with AI-assisted coding.
>
> The patches were tested only with unit tests and a startup test that used **fake** qBittorrent and TorBox clients. They were **not** tested with a real TorBox account or a real qBittorrent instance. Use at your own risk, and read the code first.
>
> This fork is not from the original developer. Original project: [akhil-rana/qbitdebrid](https://github.com/akhil-rana/qbitdebrid).

## Quick setup

### What you need

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows/macOS), or Docker with the Compose plugin (Linux). On Windows, select **Per-user installation** and **WSL 2**. If Docker says that WSL is not installed, run `wsl --install --no-distribution` in PowerShell as administrator, then restart.
- qBittorrent with the Web UI turned on: **Tools > Options > Web UI**, check **Web User Interface**, set a username and a password. Do not use a single quote (`'`) in the password.
- Your TorBox API key (torbox.app > Settings > API).

### First install

1. Download the newest version: [Releases page](../../releases), or the newest code as a zip: [main.zip](../../archive/refs/heads/main.zip).
2. Extract it to a folder that you keep, for example `C:\Tools\qbitdebrid`.
3. Start Docker Desktop (wait for **Engine running**) and qBittorrent.
4. Run the setup:
   - **Windows:** double-click `setup.bat`. If Windows shows "Windows protected your PC", click **More info > Run anyway**.
   - **Linux/macOS:** run `./setup.sh`.
5. Answer the questions. At the end, look for two `[OK]` lines: the proxy runs, and qBitdebrid logged in to qBittorrent.

### What the `.env` file is, and why you keep it

The setup writes your answers to a file named `.env` in the qbitdebrid folder. It holds your TorBox API key, your qBittorrent login, your mode and tags, and the `PROXY_SECRET`.

The `PROXY_SECRET` is the important part. Each TorBox torrent in qBittorrent has the secret inside its download link. If you lose `.env`, the setup makes a new secret, and **every torrent that is already on TorBox stops downloading**. So, when you update, keep the same `.env`.

`.env` contains your API key and password. Do not share it or upload it anywhere.

### Update to a new version

**Windows:** double-click `update.bat` in your qbitdebrid folder. It gets the newest version from GitHub, copies it into the folder, keeps your `.env`, and rebuilds. If you already have the newest version, it tells you so.

**If your folder has no `update.bat` yet** (you installed before it existed): open PowerShell in your qbitdebrid folder (in File Explorer, click the address bar, type `powershell`, press Enter) and run this one time:

```
iwr https://raw.githubusercontent.com/Yousafzoya/qbitdebrid/main/update.ps1 -OutFile update.ps1 -UseBasicParsing; powershell -ExecutionPolicy Bypass -File .\update.ps1
```

After that, `update.bat` is in the folder for next time.

**Linux/macOS:** download the new zip, copy its files over your folder (keep `.env`), and run `./setup.sh`.

### Change your settings (mode, tags, password)

Run the setup again and type `n` at "Keep it and only rebuild?". Press **Enter** to keep any current answer, including your API key and password. Your `PROXY_SECRET` always stays the same.

### Stop, start, or remove

- **Stop or start:** in Docker Desktop, go to **Containers** and click Stop or Start next to `qbitdebrid`. Torrents that are on TorBox pause while it is stopped.
- **See what it does:** `docker logs -f qbitdebrid` (press Ctrl+C to stop watching).
- **Remove fully:** first change your TorBox torrents back to normal (add the keep tag), then run `docker compose down -v` in the qbitdebrid folder and delete the folder.

### Modes

The setup asks which mode you want. You can change it later: run the setup again and answer `n` to "Keep it and only rebuild?". Press Enter to keep your current API key and password.

| Mode | What goes through TorBox | How to keep a torrent off TorBox |
|---|---|---|
| **opt-in** (default) | Only torrents with the send tag (default `qbitdebrid`) | Do nothing |
| **opt-out** | Every **new**, unfinished, public torrent | Give it the keep tag (default `normal`) in the Add Torrent window |

In both modes:
- The keep tag always wins over the send tag.
- The send tag works on any torrent, including torrents that you added before qBitdebrid started.
- In opt-out mode, qBitdebrid skips torrents that were added before it started, complete torrents, and private-tracker torrents, unless they have the send tag. This keeps it from sweeping up your existing and seeding torrents.
- In opt-out mode, qBitdebrid checks a new torrent within about 3 seconds, so set the keep tag in the Add Torrent window, not afterwards.

### Download modes

| Mode | How files get to your PC | Speed |
|---|---|---|
| **direct** (default) | qbitdebrid downloads the files itself from TorBox, with several connections, straight into qBittorrent's download folder. Then qBittorrent checks them and shows the torrent complete. | Close to your full TorBox speed |
| **webseed** | qBittorrent downloads from qbitdebrid as web seeds. | qBittorrent uses at most 3 web seed connections per torrent, so usually much slower |

Direct mode needs `HOST_DOWNLOADS_DIR`: the folder on your PC that **contains** qBittorrent's download folders (for example `C:\Users\me\Downloads`). The setup asks for it, and Docker gets read/write access to that folder. If a torrent's folder is outside it, qbitdebrid uses web-seed mode for that torrent.

While a direct download runs:
- The torrent stays stopped in qBittorrent and has the tag `tb-downloading`. qBittorrent's progress bar does not move.
- See the progress at **http://127.0.0.1:8593/status**, or with `docker logs -f qbitdebrid` (`direct_progress` lines).
- Files that you unchecked in qBittorrent are skipped.
- If qbitdebrid restarts, the download continues where it stopped.
- Add the keep tag to cancel it: qBittorrent checks what is already downloaded and continues as a normal torrent.

At the end, qBittorrent checks the files. If all selected files pass, the torrent gets the tag `tb-done` and stays stopped (it does not seed). If the check fails, it gets `tb-failed`, and qbitdebrid falls back to web-seed mode for the missing pieces.

**Change a TorBox torrent back to normal:** add the keep tag (default `normal`) to it. qBitdebrid removes the TorBox version (your files stay), adds the original torrent again with its trackers, keeps your file selection, and starts it. qBittorrent then checks the files that are already downloaded and gets the rest from peers. The torrent stays in your TorBox account.
- For torrents swapped by this version or later, qBitdebrid restores the exact original .torrent from a saved copy (Docker volume `qbitdebrid-data`).
- For torrents swapped by an older version, there is no saved copy. qBitdebrid rebuilds the original and checks its hash, but the trackers are gone, so qBittorrent finds peers through DHT. If the rebuild fails, it adds a magnet link with the original hash.
- Removing a tag never changes a torrent back. Only adding the keep tag does.

**Magnet links:** a magnet link has no file list until qBittorrent downloads its metadata from the swarm. qBitdebrid waits for the metadata and then stops the torrent. For the shortest swarm contact, set **Stop condition** to **Metadata received** in the Add Torrent window.

The setup scripts were also written by an AI. `setup.sh` was tested in dry-run mode. `setup.ps1` was reviewed but **not run**. Read them before you run them.

## Problems found and fixed

An AI security review of upstream v0.1.0 (commit `ee5961a`) found the problems below. This fork fixes each one.

### Problem 1: Other peers can see your IP address (high importance)

The upstream README says that a watchdog pauses each new torrent and exports its file. The code does not pause the torrent. qBittorrent continues to download from peers while TorBox prepares the files. This time can be as long as one hour. During that time, peers and trackers see your real IP address. Thus, the claim that you do not need a VPN is false for that period.

**Fix:** The daemon now stops each tagged torrent before it exports the torrent or sends it to TorBox. If TorBox does not finish, the torrent stays stopped.

### Problem 2: The replacement torrent keeps its trackers (high importance)

The tool makes a new `.torrent` file that downloads from TorBox. That file still contains the original `announce` and `announce-list` entries. qBittorrent can send your IP address to those trackers before the tool removes them.

**Fix:** The tool removes all trackers from the new `.torrent` file before qBittorrent gets it.

### Problem 3: The proxy has no password (high importance)

The proxy accepts requests from any device that can connect to port 8593. Each request uses your TorBox account, and the code can add new torrents to your account. The Docker commands in the upstream documentation open port 8593 on all network interfaces. If that port is open to the internet, other people can use your TorBox account.

**Fix:**
- Each web seed link now contains a required secret (`PROXY_SECRET`). The proxy refuses a request without the correct secret (HTTP 403) and does not contact TorBox.
- The proxy can no longer add torrents to your account. It can only serve torrents that are already in your account.
- `docker-compose.yml` now opens the port only on your computer (`127.0.0.1:8593:8593`).

### Problem 4: The tool can change all of your torrents (medium importance)

The tag setting has no default value in the upstream code. The upstream `docker run` example does not set the tag. If you use that example, the tool sends every torrent in qBittorrent to TorBox. This includes the torrents that you already have. The tool then deletes each original torrent and adds a changed copy. It does not delete your files.

**Fix:** The tag now defaults to `qbitdebrid`. If the tag is empty, the tool does not start.

### Problem 5: Debug logs show your API key (low importance)

The tool sends your API key in a web address when it asks TorBox for a download link. If you set `LOG_LEVEL=DEBUG`, the logs show that full address.

**Fix:** The logs replace your API key, the proxy secret, and your qBittorrent password with `***REDACTED***`, also in debug mode.

### Other findings

- **Magnet links stayed stopped forever (bug in this fork's first version).** The first fix for Problem 1 stopped magnet links before qBittorrent had their metadata. A stopped magnet never gets metadata, so the torrent could not be exported.
  **Fix:** qBitdebrid now waits for the metadata, then stops the torrent.
- **The tool probably does not work on Windows.** The upstream tool uses one setting (`PROXY_HOST`) for two jobs: the address that it listens on, and the address in the web seed link. The Docker setup sets this value to `0.0.0.0`. Windows usually does not let programs connect to `0.0.0.0`.
  **Fix:** A new setting, `PROXY_PUBLIC_HOST` (default `127.0.0.1`), sets the address in the web seed link.
- **The Docker Hub image is not verified.** Nobody can confirm that the Docker Hub image (`akhilrana/qbitdebrid`) is the same as the code on GitHub. It also does not contain these fixes.
  **Fix:** Build the image from this repository with `docker compose up -d --build`.
- **The tool can select the wrong file.** The upstream tool selects files with a loose name match. In rare cases, it can send the wrong file. qBittorrent checks each piece, so the wrong data is rejected, not saved. The download then stops.
  **Fix:** The tool uses an exact match first, then a full path-segment match. It refuses an ambiguous match.
- **Error messages can contain a download link.** The upstream proxy sends the full error text in its HTTP responses. That text can contain the signed TorBox download link.
  **Fix:** The proxy now sends a general error message.

New tests are in `tests/test_patches.py`. See `PATCHES.md` for setup.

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

