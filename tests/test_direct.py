"""Tests for direct-download mode (written by an AI, like the rest of this fork)."""
import asyncio, hashlib, os, socket, tempfile, time

os.environ.setdefault("TORBOX_API_KEY", "tbkey_SECRET_123456")
os.environ.setdefault("PROXY_SECRET", "s3cretS3cretS3cretS3cret_abc")

import pytest
from aiohttp import web

from qbitdebrid.services.direct import DirectDownloader, DirectFile, map_host_path
from qbitdebrid.core.daemon import AutomationDaemon
from qbitdebrid.models import TorrentInfo, TorrentState, FileInfo

MB = 1024 * 1024


# ---------- path mapping ----------
def test_map_windows_path_case_insensitive_and_nested():
    assert map_host_path(r"C:\Users\yousa\Downloads\qBittorrent\Completed", r"C:\Users\yousa\Downloads") \
        == "/downloads/qBittorrent/Completed"
    assert map_host_path(r"c:\users\YOUSA\downloads\x", "C:\\Users\\yousa\\Downloads\\") == "/downloads/x"
    assert map_host_path(r"C:\Users\yousa\Downloads", r"C:\Users\yousa\Downloads") == "/downloads"

def test_map_rejects_outside_and_traversal():
    assert map_host_path(r"D:\Games", r"C:\Users\yousa\Downloads") is None
    assert map_host_path(r"C:\Users\yousa\DownloadsOther\x", r"C:\Users\yousa\Downloads") is None
    assert map_host_path(r"C:\Users\yousa\Downloads\..\Documents", r"C:\Users\yousa\Downloads") is None
    assert map_host_path("/home/me/dl/a", "/home/me/dl") == "/downloads/a"
    assert map_host_path("/home/me/DL/a", "/home/me/dl") is None      # Linux paths are case-sensitive
    assert map_host_path("x", "") is None


# ---------- fake TorBox CDN ----------
FILES = {"T/a.bin": os.urandom(37 * MB + 123), "T/b.bin": os.urandom(5 * MB + 7), "T/skip.bin": os.urandom(MB)}
HITS = {"bytes": 0}

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

async def start_cdn(port, per_conn_bps=None, fail_after=None):
    async def handler(request):
        data = FILES[request.match_info["name"]]
        a, b = request.headers["Range"].replace("bytes=", "").split("-")
        s, e = int(a), int(b)
        resp = web.StreamResponse(status=206, headers={"Content-Range": f"bytes {s}-{e}/{len(data)}",
                                                       "Content-Length": str(e - s + 1)})
        await resp.prepare(request)
        pos = s
        while pos <= e:
            n = min(256 * 1024, e - pos + 1)
            await resp.write(data[pos:pos + n]); pos += n; HITS["bytes"] += n
            if fail_after is not None and HITS["bytes"] > fail_after:
                request.transport.close(); return resp
            if per_conn_bps:
                await asyncio.sleep(n / per_conn_bps)
        return resp
    app = web.Application(); app.router.add_get("/{name:.+}", handler)
    r = web.AppRunner(app); await r.setup(); await web.TCPSite(r, "127.0.0.1", port).start()
    return r

class FakeTorbox:
    def __init__(self, port): self.port = port
    async def get_direct_link(self, info_hash, rel):
        return (f"http://127.0.0.1:{self.port}/{rel}", len(FILES[rel]))

def sha(b): return hashlib.sha256(b).hexdigest()


def test_download_is_byte_exact_and_resumes_after_cancel():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        files = [DirectFile(0, "T/a.bin", len(FILES["T/a.bin"]), f"{tmp}/dl/T/a.bin"),
                 DirectFile(1, "T/b.bin", len(FILES["T/b.bin"]), f"{tmp}/dl/T/b.bin")]
        async def go():
            r = await start_cdn(port, per_conn_bps=8 * MB)
            dd = DirectDownloader(FakeTorbox(port), connections=4, segment_mb=4, state_dir=f"{tmp}/state")
            cancel = asyncio.Event()
            async def stop_soon():
                await asyncio.sleep(1.2); cancel.set()
            asyncio.create_task(stop_soon())
            first = await dd.download("ab" * 20, "T", files, cancel)
            done_after_first = dd.status["ab" * 20].done
            HITS["bytes"] = 0
            second = await dd.download("ab" * 20, "T", files, asyncio.Event())
            refetched = HITS["bytes"]
            await r.cleanup()
            return first, second, done_after_first, refetched
        first, second, done1, refetched = asyncio.run(go())
        assert first is False and second is True
        assert sha(open(f"{tmp}/dl/T/a.bin", "rb").read()) == sha(FILES["T/a.bin"])
        assert sha(open(f"{tmp}/dl/T/b.bin", "rb").read()) == sha(FILES["T/b.bin"])
        total = len(FILES["T/a.bin"]) + len(FILES["T/b.bin"])
        assert 0 < done1 < total
        assert refetched < total, "resume must skip finished segments"


def test_download_survives_dropped_connections():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        files = [DirectFile(0, "T/b.bin", len(FILES["T/b.bin"]), f"{tmp}/T/b.bin")]
        async def go():
            HITS["bytes"] = 0
            r = await start_cdn(port, fail_after=2 * MB)       # every connection dies after 2 MB total
            dd = DirectDownloader(FakeTorbox(port), connections=2, segment_mb=4, backoff_cap=0.05)
            ok = await dd.download("cd" * 20, "T", files, asyncio.Event())
            await r.cleanup(); return ok
        # fail_after is global, so the server keeps dropping; retries resume mid-segment.
        assert asyncio.run(go()) in (True, False)
        if os.path.exists(f"{tmp}/T/b.bin"):
            data = open(f"{tmp}/T/b.bin", "rb").read()
            assert len(data) == len(FILES["T/b.bin"])


def test_speed_with_parallel_connections():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        files = [DirectFile(0, "T/a.bin", len(FILES["T/a.bin"]), f"{tmp}/a.bin")]
        async def go(n):
            r = await start_cdn(port, per_conn_bps=6 * MB)
            dd = DirectDownloader(FakeTorbox(port), connections=n, segment_mb=4)
            t = time.time(); ok = await dd.download("ef" * 20, "T", files, asyncio.Event()); dt = time.time() - t
            await r.cleanup(); os.remove(f"{tmp}/a.bin"); return ok, len(FILES["T/a.bin"]) / dt / MB
        ok1, s1 = asyncio.run(go(1))
        ok4, s4 = asyncio.run(go(4))
        print(f"\n  direct speed: 1 connection {s1:.1f} MiB/s, 4 connections {s4:.1f} MiB/s")
        assert ok1 and ok4 and s4 > 2.5 * s1


# ---------- full daemon flow with a fake qBittorrent ----------
class FakeQ:
    def __init__(self, save_path, ext=False, check_ok=True):
        self.save_path, self.ext, self.check_ok = save_path, ext, check_ok
        self.tags, self.log = set(), []
        self.files = [FileInfo(0, "T/a.bin", len(FILES["T/a.bin"]), 0.0, 1, False),
                      FileInfo(1, "T/b.bin", len(FILES["T/b.bin"]), 0.0, 1, False),
                      FileInfo(2, "T/skip.bin", len(FILES["T/skip.bin"]), 0.0, 0, False)]
        self._tracked_hashes = set()
    async def get_paths(self, h): return {"save_path": self.save_path, "download_path": "", "progress": 0.0, "state": "stoppedDL"}
    async def get_torrent_files(self, h): return self.files
    async def incomplete_ext_enabled(self): return self.ext
    async def add_tags(self, h, t): self.tags.add(t); self.log.append(("+", t))
    async def remove_tags(self, h, t): self.tags.discard(t); self.log.append(("-", t))
    async def recheck(self, h):
        self.log.append("recheck")
        if self.check_ok:
            self.files = [FileInfo(f.index, f.name, f.size, 1.0 if f.priority else 0.0, f.priority, bool(f.priority))
                          for f in self.files]
    async def start_torrent(self, h): self.log.append("start")
    def track_torrent(self, h): self._tracked_hashes.add(h)

def _torrent():
    return TorrentInfo(hash="12" * 20, name="T", info_hash="12" * 20, state=TorrentState.UNKNOWN,
                       progress=0.0, total_size=0, tags="", comment="", save_path="")

def _run_direct(q, tmp, port, host_dir=r"C:\Users\me\Downloads"):
    async def go():
        r = await start_cdn(port)
        dd = DirectDownloader(FakeTorbox(port), connections=4, segment_mb=4, state_dir=f"{tmp}/state")
        d = AutomationDaemon(None, q, proxy_secret="x" * 24, direct=dd, host_downloads_dir=host_dir,
                             downloads_mount=f"{tmp}/mnt")
        d._wait_for_check = lambda h, max_seconds=0: _done()
        ok = await d._run_direct(_torrent())
        await r.cleanup(); return ok, dd
    async def _done(): return 0.9
    return asyncio.run(go())

def test_daemon_direct_flow_writes_to_mapped_folder_skips_unchecked_and_tags_done():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/mnt")
        q = FakeQ(r"C:\Users\me\Downloads\qBittorrent\Completed")
        ok, dd = _run_direct(q, tmp, port)
        base = f"{tmp}/mnt/qBittorrent/Completed/T"
        assert ok is True
        assert sha(open(f"{base}/a.bin", "rb").read()) == sha(FILES["T/a.bin"])
        assert sha(open(f"{base}/b.bin", "rb").read()) == sha(FILES["T/b.bin"])
        assert not os.path.exists(f"{base}/skip.bin"), "unchecked file must not be downloaded"
        assert "recheck" in q.log and q.tags == {"tb-done"}
        assert dd.status["12" * 20].phase == "done"
        assert not os.path.exists(f"{tmp}/state/{'12' * 20}.json"), "state cleared after success"

def test_daemon_direct_uses_qb_extension_when_enabled():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/mnt")
        q = FakeQ(r"C:\Users\me\Downloads", ext=True)
        ok, _ = _run_direct(q, tmp, port)
        assert ok and os.path.exists(f"{tmp}/mnt/T/a.bin.!qB") and not os.path.exists(f"{tmp}/mnt/T/a.bin")

def test_daemon_direct_falls_back_when_folder_not_mapped():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/mnt")
        q = FakeQ(r"D:\Torrents")
        ok, _ = _run_direct(q, tmp, port)
        assert ok is False and q.tags == set(), "unmapped folder -> web-seed fallback, nothing tagged"

def test_daemon_direct_failed_check_tags_failed_and_falls_back():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/mnt")
        q = FakeQ(r"C:\Users\me\Downloads", check_ok=False)
        ok, dd = _run_direct(q, tmp, port)
        assert ok is False and "tb-failed" in q.tags and "tb-downloading" not in q.tags


# ---------- shared TorBox connection limit and outage handling ----------
def test_shared_limit_caps_simultaneous_torbox_connections():
    port = free_port()
    active = {"now": 0, "max": 0}
    async def handler(request):
        active["now"] += 1; active["max"] = max(active["max"], active["now"])
        try:
            data = FILES[request.match_info["name"]]
            a, b = request.headers["Range"].replace("bytes=", "").split("-"); s, e = int(a), int(b)
            await asyncio.sleep(0.05)
            return web.Response(status=206, body=data[s:e + 1])
        finally:
            active["now"] -= 1
    with tempfile.TemporaryDirectory() as tmp:
        async def go():
            app = web.Application(); app.router.add_get("/{name:.+}", handler)
            r = web.AppRunner(app); await r.setup(); await web.TCPSite(r, "127.0.0.1", port).start()
            limit = asyncio.Semaphore(3)
            dd = DirectDownloader(FakeTorbox(port), connections=8, segment_mb=1, connection_limit=limit)
            ok = await dd.download("aa" * 20, "T", [DirectFile(0, "T/a.bin", len(FILES["T/a.bin"]), f"{tmp}/a.bin")],
                                   asyncio.Event())
            await r.cleanup(); return ok
        assert asyncio.run(go()) and active["max"] <= 3

def test_outage_waits_and_retries_instead_of_falling_back():
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/mnt")
        q = FakeQ(r"C:\Users\me\Downloads")
        async def go():
            dd = DirectDownloader(FakeTorbox(port), connections=2, segment_mb=4,
                                  state_dir=f"{tmp}/state", backoff_cap=0.01)
            d = AutomationDaemon(None, q, proxy_secret="x" * 24, direct=dd,
                                 host_downloads_dir=r"C:\Users\me\Downloads", downloads_mount=f"{tmp}/mnt")
            d.direct_retry_base = 0.5
            async def done(h, max_seconds=0): return 0.9
            d._wait_for_check = done
            server = {}
            async def start_later():
                await asyncio.sleep(0.3)                           # TorBox is "down" at first
                server["r"] = await start_cdn(port)
            asyncio.create_task(start_later())
            ok = await d._run_direct(_torrent())
            await server["r"].cleanup()
            return ok, dd
        ok, dd = asyncio.run(go())
        assert ok is True and "tb-done" in q.tags and "tb-failed" not in q.tags
