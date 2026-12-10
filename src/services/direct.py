"""Direct-download mode (added by this fork, written by an AI).

qBittorrent's engine uses at most 3 web seed connections and waits on disk writes,
so the web-seed method stops near 18 MiB/s. In direct mode, qbitdebrid downloads the
files itself from TorBox, with several ranged connections, straight into the files in
the download folder. qBittorrent then checks the files and shows the torrent complete.
"""
import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import aiohttp

from qbitdebrid.logging import get_logger

logger = get_logger(__name__)

MB = 1024 * 1024


def map_host_path(host_path: str, host_root: str, container_root: str = "/downloads") -> Optional[str]:
    """Translates a path as qBittorrent reports it (for example C:\\Users\\me\\Downloads\\x)
    to the same folder inside the container. Returns None if it is not under host_root."""
    if not host_path or not host_root:
        return None

    def norm(p: str) -> str:
        return p.replace("\\", "/").rstrip("/")

    hp, hr = norm(host_path), norm(host_root)
    windows = len(hr) >= 2 and hr[1] == ":"
    a, b = (hp.lower(), hr.lower()) if windows else (hp, hr)
    if a == b:
        rest = ""
    elif a.startswith(b + "/"):
        rest = hp[len(hr) + 1:]
    else:
        return None
    rest = rest.strip("/")
    if ".." in rest.split("/"):
        return None
    return container_root.rstrip("/") + ("/" + rest if rest else "")


@dataclass
class DirectFile:
    index: int
    rel_name: str          # path inside the torrent, as qBittorrent lists it
    size: int
    disk_path: str = ""    # full path inside the container


@dataclass
class DirectStatus:
    name: str
    total: int
    done: int = 0
    started: float = field(default_factory=time.time)
    speed: float = 0.0
    phase: str = "downloading"   # downloading, waiting, checking, done, failed, cancelled
    error: str = ""
    network_error: bool = False  # True when TorBox could not be reached (retry later, no fallback)


class DirectDownloader:
    def __init__(self, torbox_client, connections: int = 4, segment_mb: int = 8,
                 state_dir: Optional[str] = None, connection_limit: Optional[asyncio.Semaphore] = None,
                 backoff_cap: float = 60.0):
        self.backoff_cap = backoff_cap
        self.limit = connection_limit or asyncio.Semaphore(max(1, int(connections)))
        self.torbox = torbox_client
        self.connections = max(1, int(connections))
        self.segment_size = max(1, int(segment_mb)) * MB
        self.state_dir = state_dir
        self.status: dict[str, DirectStatus] = {}

    # ---------- resume state ----------

    def _state_path(self, info_hash: str) -> Optional[str]:
        if not self.state_dir:
            return None
        safe = "".join(c for c in info_hash.lower() if c in "0123456789abcdef")
        return os.path.join(self.state_dir, f"{safe}.json") if safe else None

    def _load_state(self, info_hash: str) -> dict:
        p = self._state_path(info_hash)
        try:
            if p and os.path.exists(p):
                with open(p) as f:
                    return {k: set(v) for k, v in json.load(f).get("done", {}).items()}
        except Exception as e:
            logger.warning("direct_state_unreadable", error=str(e))
        return {}

    def _save_state(self, info_hash: str, done: dict) -> None:
        p = self._state_path(info_hash)
        if not p:
            return
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"done": {k: sorted(v) for k, v in done.items()}}, f)
            os.replace(tmp, p)
        except Exception as e:
            logger.warning("direct_state_not_saved", error=str(e))

    def clear_state(self, info_hash: str) -> None:
        p = self._state_path(info_hash)
        try:
            if p and os.path.exists(p):
                os.remove(p)
        except Exception:
            pass

    # ---------- download ----------

    async def download(self, info_hash: str, name: str, files: list[DirectFile],
                       cancel: asyncio.Event) -> bool:
        """Downloads all files. Returns True when every byte is on disk."""
        total = sum(f.size for f in files)
        st = DirectStatus(name=name, total=total)
        self.status[info_hash] = st
        done = self._load_state(info_hash)

        # Work list: (file, segment index) that are not finished yet.
        work: asyncio.Queue = asyncio.Queue()
        fds: dict[int, int] = {}
        try:
            for f in files:
                os.makedirs(os.path.dirname(f.disk_path) or ".", exist_ok=True)
                fd = os.open(f.disk_path, os.O_RDWR | os.O_CREAT, 0o644)
                fds[f.index] = fd
                if os.fstat(fd).st_size < f.size:
                    os.ftruncate(fd, f.size)
                n_segs = (f.size + self.segment_size - 1) // self.segment_size
                have = done.setdefault(str(f.index), set())
                for s in range(n_segs):
                    if s in have:
                        st.done += min(self.segment_size, f.size - s * self.segment_size)
                    else:
                        work.put_nowait((f, s))
        except OSError as e:
            for fd in fds.values():
                os.close(fd)
            st.phase, st.error = "failed", f"cannot open files: {e}"
            logger.error("direct_open_failed", name=name, error=str(e))
            return False

        logger.info("direct_download_started", name=name, total_mb=round(total / MB), remaining_segments=work.qsize())
        failed: list[str] = []
        net_errors = [0]
        timeout = aiohttp.ClientTimeout(total=None, connect=10.0, sock_read=20.0)
        last_save = time.time()
        window = [(time.time(), st.done)]

        async def worker(session: aiohttp.ClientSession):
            nonlocal last_save
            while not cancel.is_set() and not failed:
                try:
                    f, s = work.get_nowait()
                except asyncio.QueueEmpty:
                    return
                start = s * self.segment_size
                end = min(start + self.segment_size, f.size) - 1
                written = 0
                for attempt in range(10):
                    if cancel.is_set():
                        return
                    try:
                        async with self.limit:   # shared maximum with web seeds
                            link = await self.torbox.get_direct_link(info_hash, f.rel_name)
                            if not link:
                                raise RuntimeError("TorBox has no link for this file")
                            url = link[0]
                            h = {"Range": f"bytes={start + written}-{end}"}
                            buf = bytearray()
                            try:
                                async with session.get(url, headers=h, timeout=timeout) as resp:
                                    if resp.status != 206:
                                        raise RuntimeError(f"TorBox answered {resp.status} to a range request")
                                    async for data in resp.content.iter_chunked(512 * 1024):
                                        if cancel.is_set():
                                            return
                                        buf.extend(data[:end + 1 - (start + written + len(buf))])
                                        if len(buf) >= 4 * MB:
                                            await asyncio.to_thread(os.pwrite, fds[f.index], bytes(buf), start + written)
                                            written += len(buf); st.done += len(buf); buf.clear()
                            finally:
                                # Keep what arrived before a dropped connection; the retry resumes after it.
                                if buf and not cancel.is_set():
                                    await asyncio.to_thread(os.pwrite, fds[f.index], bytes(buf), start + written)
                                    written += len(buf); st.done += len(buf)
                        if start + written > end:
                            break
                        raise aiohttp.ClientPayloadError(f"short read at {start + written}")
                    except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, OSError) as e:
                        if isinstance(e, (aiohttp.ClientConnectorError, asyncio.TimeoutError,
                                          aiohttp.ServerTimeoutError, aiohttp.ServerDisconnectedError)):
                            net_errors[0] += 1
                        logger.warning("direct_segment_retry", file=f.rel_name, segment=s,
                                       attempt=attempt + 1, error=str(e))
                        await asyncio.sleep(min(self.backoff_cap, 2 ** attempt))
                else:
                    failed.append(f"{f.rel_name} segment {s}")
                    return
                done[str(f.index)].add(s)
                now = time.time()
                window.append((now, st.done))
                while len(window) > 2 and now - window[0][0] > 10:
                    window.pop(0)
                if now - window[0][0] > 0:
                    st.speed = (st.done - window[0][1]) / (now - window[0][0])
                if now - last_save > 5:
                    last_save = now
                    self._save_state(info_hash, done)

        async def reporter():
            while True:
                await asyncio.sleep(10)
                logger.info("direct_progress", name=name, percent=round(100 * st.done / max(1, total), 1),
                            mib_s=round(st.speed / MB, 1))

        rep = asyncio.create_task(reporter())
        try:
            connector = aiohttp.TCPConnector(limit=self.connections + 2)
            async with aiohttp.ClientSession(connector=connector) as session:
                await asyncio.gather(*(worker(session) for _ in range(self.connections)))
        finally:
            rep.cancel()
            self._save_state(info_hash, done)
            for fd in fds.values():
                try:
                    os.fsync(fd)
                except OSError:
                    pass
                os.close(fd)

        if cancel.is_set():
            st.phase = "cancelled"
            return False
        if failed or not work.empty():
            st.network_error = net_errors[0] > 0
            st.phase, st.error = "failed", "; ".join(failed[:3]) or "unfinished"
            logger.error("direct_download_failed", name=name, error=st.error)
            return False
        logger.info("direct_download_finished", name=name,
                    seconds=round(time.time() - st.started), avg_mib_s=round(total / MB / max(1, time.time() - st.started), 1))
        return True
