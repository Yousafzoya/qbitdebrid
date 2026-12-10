import aiohttp
import asyncio
import time
from collections import deque
from typing import AsyncIterator, Optional, Tuple, Dict, Any
from dataclasses import dataclass
from qbitdebrid.logging import get_logger

logger = get_logger(__name__)


class _RangeNotHonored(Exception):
    """The server sent the whole file instead of the requested part."""


@dataclass
class ActiveStream:
    url: str
    start_byte: int
    queue: asyncio.Queue
    worker_task: asyncio.Task
    is_eof: bool = False
    last_accessed: float = 0.0
    bytes_produced: int = 0
    total_requested_length: Optional[int] = None
    excess_bytes: bytes = b""
    is_reading: bool = False


class _Segment:
    """One aligned part of a file in the shared cache. Readers wait on `cond` and get
    bytes as soon as they arrive, while the fetch task is still running."""
    __slots__ = ("buf", "done", "error", "cond", "task", "last_used", "readers")

    def __init__(self):
        self.buf = bytearray()
        self.done = False
        self.error: Optional[BaseException] = None
        self.cond = asyncio.Condition()
        self.task: Optional[asyncio.Task] = None
        self.last_used = time.time()
        self.readers = 0


class StreamingService:
    def __init__(
        self,
        chunk_size: int = 524288,
        prefetch_mb: int = 512,
        max_connections: int = 16,
        parallel_segments: int = 4,
        segment_mb: int = 16,
        connection_limit: Optional[asyncio.Semaphore] = None,
    ):
        # PATCH: parallel segment download. One TorBox connection gave about 5-6 MiB/s;
        # qBittorrent saw fast bursts from the buffer, then drops to that rate.
        self.parallel_segments = max(1, int(parallel_segments))
        self.segment_size = max(1, int(segment_mb)) * 1024 * 1024
        self.chunk_size = chunk_size
        self.prefetch_mb = prefetch_mb
        self.max_connections = max_connections
        
        connector = aiohttp.TCPConnector(
            limit=200, 
            ttl_dns_cache=300, 
            use_dns_cache=True,
            force_close=False,
            enable_cleanup_closed=True
        )
        
        user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        self.session = aiohttp.ClientSession(
            connector=connector,
            headers={"User-Agent": user_agent}
        )
        
        # Shared segment cache: every connection from qBittorrent (one per web seed URL)
        # reads from the same parts, so several connections never download twice.
        self._segments: Dict[str, Dict[int, _Segment]] = {}
        # Shared with direct mode when given, so both together stay under one maximum.
        self._fetch_sem = connection_limit or asyncio.Semaphore(max(2, self.parallel_segments * 2))
        self._ranges_ok = True

        self._file_sizes: Dict[str, int] = {}
        self._active_streams: Dict[str, ActiveStream] = {}
        
        self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def close(self):
        """Explicitly cleans up background tasks and TCP connections on shutdown."""
        if hasattr(self, "_cleanup_task"):
            self._cleanup_task.cancel()
            
        tasks_to_await = []
        for segs in self._segments.values():
            for s in segs.values():
                if s.task and not s.task.done():
                    s.task.cancel()
                    tasks_to_await.append(s.task)
        self._segments.clear()
        for stream_id, stream in list(self._active_streams.items()):
            if stream.worker_task and not stream.worker_task.done():
                stream.worker_task.cancel()
                tasks_to_await.append(stream.worker_task)
                
        if tasks_to_await:
            await asyncio.gather(*tasks_to_await, return_exceptions=True)
            
        self._active_streams.clear()
            
        if hasattr(self, "session") and self.session and not self.session.closed:
            await self.session.close()

    async def _cleanup_loop(self):
        while True:
            await asyncio.sleep(5)
            now = time.time()
            to_delete = []
            for stream_id, stream in self._active_streams.items():
                if now - stream.last_accessed > 10:  # Terminate idle streams after 10s to free RAM aggressively
                    stream.worker_task.cancel()
                    to_delete.append(stream_id)
            for sid in to_delete:
                del self._active_streams[sid]
            for url, segs in list(self._segments.items()):
                if segs and all(now - s.last_used > 60 and s.readers == 0 for s in segs.values()):
                    for s in segs.values():
                        if s.task and not s.task.done():
                            s.task.cancel()
                    del self._segments[url]

    async def _prefetch_worker(self, stream_id: str, url: str, headers: dict, queue: asyncio.Queue, stream: ActiveStream, file_size: int):
        """Downloads continuously from the provider and pushes chunks into the bounded memory queue."""
        logger.debug("prefetch_worker_starting", stream_id=stream_id, range=headers.get("Range"))
            
        current_offset = stream.start_byte
        # Enforce a strict 15-second read timeout. If Cloudflare stalls without closing the TCP socket,
        # this forces a TimeoutError, instantly triggering our auto-resume loop to reconnect and fix the stall!
        timeout = aiohttp.ClientTimeout(total=None, connect=10.0, sock_read=15.0)
        
        try:
            if self.parallel_segments > 1 and file_size:
                try:
                    await self._parallel_fetch(url, headers, queue, current_offset, file_size, timeout)
                    return
                except _RangeNotHonored:
                    # Nothing was queued yet: fall back to the single-connection mode below.
                    logger.warning("parallel_disabled_server_ignores_ranges")

            connector = aiohttp.TCPConnector(limit=self.max_connections)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                
                # Auto-Resume Connection Loop
                while current_offset < file_size and not self.session.closed:
                    worker_headers = headers.copy()
                    worker_headers["Range"] = f"bytes={current_offset}-"
                    
                    try:
                        async with session.get(url, headers=worker_headers, allow_redirects=True) as resp:
                            if resp.status not in (200, 206):
                                logger.error("prefetch_bad_status", status=resp.status)
                                await queue.put(Exception(f"Bad status: {resp.status}"))
                                return

                            while not resp.content.at_eof() and not self.session.closed:
                                buffer = bytearray()
                                while len(buffer) < self.chunk_size and not resp.content.at_eof() and not self.session.closed:
                                    data = await resp.content.read(self.chunk_size - len(buffer))
                                    if not data:
                                        break
                                    buffer.extend(data)
                                    
                                if buffer:
                                    chunk = bytes(buffer)
                                    await queue.put(chunk)
                                    current_offset += len(chunk)
                                else:
                                    break
                                    
                    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                        logger.warning("prefetch_connection_lost_reconnecting", offset=current_offset, error=str(e))
                        await asyncio.sleep(0.5)
                        continue  # Safe retry and resume
                        
                    if current_offset < file_size:
                        logger.warning("prefetch_connection_closed_by_cdn_resuming", offset=current_offset)
                        await asyncio.sleep(0.2)
                        continue
                    else:
                        break
                            
        except Exception as e:
            if not isinstance(e, asyncio.CancelledError):
                logger.debug("prefetch_worker_interrupted", error=str(e))
            await queue.put(e) # Pass exception to client
        finally:
            stream.is_eof = True
            await queue.put(None) # Signal EOF to client
            logger.debug("prefetch_worker_finished", stream_id=stream_id)

    async def _parallel_fetch(self, url: str, headers: dict, queue: asyncio.Queue,
                              offset: int, file_size: int, timeout: aiohttp.ClientTimeout) -> None:
        """Downloads the next N segments at the same time. Data of the FIRST segment goes
        to qBittorrent as it arrives (no wait for the whole segment), so qBittorrent never
        sees a long silence and never drops the web seed. Later segments fill in the
        background. A dropped connection resumes from the last byte it received."""
        base_headers = {k: v for k, v in headers.items() if k.lower() != "range"}
        connector = aiohttp.TCPConnector(limit=self.parallel_segments + 2)

        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:

            async def fetch_into(start: int, end: int, out: asyncio.Queue) -> None:
                pos = start
                for attempt in range(6):
                    try:
                        h = dict(base_headers)
                        h["Range"] = f"bytes={pos}-{end}"
                        async with session.get(url, headers=h, allow_redirects=True) as resp:
                            if resp.status == 200:
                                await out.put(_RangeNotHonored())
                                return
                            if resp.status != 206:
                                raise aiohttp.ClientResponseError(resp.request_info, resp.history,
                                                                  status=resp.status, message="bad status")
                            async for data in resp.content.iter_chunked(512 * 1024):
                                if pos + len(data) > end + 1:
                                    data = data[:end + 1 - pos]
                                if data:
                                    await out.put(data)
                                    pos += len(data)
                                if pos > end:
                                    break
                        if pos > end:
                            await out.put(None)        # segment complete
                            return
                        raise aiohttp.ClientPayloadError(f"short segment at {pos}")
                    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                        logger.warning("segment_retry", start=start, resume_at=pos, attempt=attempt + 1, error=str(e))
                        await asyncio.sleep(0.5 * (attempt + 1))
                await out.put(RuntimeError(f"segment {start}-{end} failed after retries"))

            pending: deque = deque()   # (task, per-segment queue), in file order
            first_offset = offset
            next_start = offset
            try:
                while offset < file_size:
                    while len(pending) < self.parallel_segments and next_start < file_size:
                        end = min(next_start + self.segment_size, file_size) - 1
                        q: asyncio.Queue = asyncio.Queue()   # holds at most one segment
                        pending.append((asyncio.create_task(fetch_into(next_start, end, q)), q))
                        next_start = end + 1
                    _, head_q = pending[0]
                    item = await head_q.get()
                    if item is None:
                        pending.popleft()
                        continue
                    if isinstance(item, _RangeNotHonored):
                        if offset == first_offset:
                            raise item
                        raise RuntimeError("server stopped honoring ranges mid-stream")
                    if isinstance(item, BaseException):
                        raise item
                    await queue.put(item)   # waits while qBittorrent is behind (bounded buffer)
                    offset += len(item)
            finally:
                for t, _ in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*(t for t, _ in pending), return_exceptions=True)

    # ---------------- shared segment cache ----------------

    async def _fetch_segment(self, url: str, file_size: int, idx: int, seg: _Segment) -> None:
        start = idx * self.segment_size
        end = min(start + self.segment_size, file_size) - 1
        timeout = aiohttp.ClientTimeout(total=None, connect=10.0, sock_read=15.0)
        try:
            async with self._fetch_sem:
                for attempt in range(8):
                    pos = start + len(seg.buf)
                    try:
                        async with self.session.get(url, headers={"Range": f"bytes={pos}-{end}"},
                                                    timeout=timeout, allow_redirects=True) as resp:
                            if resp.status == 200:
                                self._ranges_ok = False
                                raise _RangeNotHonored()
                            if resp.status != 206:
                                raise aiohttp.ClientResponseError(resp.request_info, resp.history,
                                                                  status=resp.status, message="bad status")
                            async for data in resp.content.iter_chunked(256 * 1024):
                                room = end + 1 - (start + len(seg.buf))
                                if room <= 0:
                                    break
                                async with seg.cond:
                                    seg.buf.extend(data[:room])
                                    seg.cond.notify_all()
                        if start + len(seg.buf) > end:
                            break
                        raise aiohttp.ClientPayloadError(f"short segment at {start + len(seg.buf)}")
                    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                        logger.warning("segment_retry", idx=idx, resume_at=start + len(seg.buf),
                                       attempt=attempt + 1, error=str(e))
                        await asyncio.sleep(min(30, 2 ** attempt))
                else:
                    raise RuntimeError(f"segment {idx} failed after retries")
        except asyncio.CancelledError:
            seg.error = seg.error or RuntimeError("segment cancelled")
            raise
        except BaseException as e:
            seg.error = e
        finally:
            async with seg.cond:
                seg.done = True
                seg.cond.notify_all()

    def _ensure_segments(self, url: str, file_size: int, first_idx: int) -> Dict[int, _Segment]:
        segs = self._segments.setdefault(url, {})
        last_idx = (file_size - 1) // self.segment_size
        for i in range(first_idx, min(first_idx + self.parallel_segments, last_idx + 1)):
            s = segs.get(i)
            if s is None or (s.done and s.error is not None and s.readers == 0):
                s = _Segment()
                segs[i] = s
                s.task = asyncio.create_task(self._fetch_segment(url, file_size, i, s))
        # Never evict the parts this reader is about to use.
        self._evict(protect=(url, first_idx, first_idx + self.parallel_segments))
        return segs

    def _evict(self, protect: Optional[Tuple[str, int, int]] = None) -> None:
        cap = self.prefetch_mb * 1024 * 1024
        all_segs = [(url, i, s) for url, segs in self._segments.items() for i, s in segs.items()]
        total = sum(len(s.buf) for _, _, s in all_segs)
        if total <= cap:
            return
        for url, i, s in sorted(all_segs, key=lambda x: x[2].last_used):
            if total <= cap:
                break
            if protect and url == protect[0] and protect[1] <= i < protect[2]:
                continue
            if s.done and s.readers == 0:
                total -= len(s.buf)
                del self._segments[url][i]

    async def _cached_body(self, url: str, file_size: int, start: int, end: int, request: Any) -> AsyncIterator[bytes]:
        pos = start
        while pos <= end:
            if await request.is_disconnected():
                return
            idx = pos // self.segment_size
            segs = self._ensure_segments(url, file_size, idx)
            seg = segs[idx]
            seg.readers += 1
            try:
                off = pos - idx * self.segment_size
                async with seg.cond:
                    await seg.cond.wait_for(lambda: len(seg.buf) > off or seg.done)
                seg.last_used = time.time()
                if len(seg.buf) <= off:
                    raise seg.error or RuntimeError("segment ended early")
                stop = min(len(seg.buf), end - idx * self.segment_size + 1)
                data = bytes(seg.buf[off:stop])
            finally:
                seg.readers -= 1
            yield data
            pos += len(data)

    async def stream_range(
        self,
        url: str,
        range_header: str,
        request: Any,
        file_size: int,
        headers: Optional[dict[str, str]] = None,
    ) -> Tuple[int, dict[str, str], AsyncIterator[bytes]]:
        if headers is None:
            headers = {}

        if self.parallel_segments > 1 and file_size and self._ranges_ok and not headers:
            req_start, req_end = 0, file_size - 1
            try:
                a, _, b = range_header.replace("bytes=", "").partition("-")
                req_start = int(a) if a else 0
                req_end = min(int(b), file_size - 1) if b else file_size - 1
            except Exception:
                pass
            response_headers = {
                "Accept-Ranges": "bytes",
                "Connection": "keep-alive",
                "Content-Length": str(req_end - req_start + 1),
                "Content-Range": f"bytes {req_start}-{req_end}/{file_size}",
            }
            return 206, response_headers, self._cached_body(url, file_size, req_start, req_end, request)

        # 1. Parse the requested range
        req_start = 0
        req_end = None
        try:
            range_part = range_header.replace("bytes=", "")
            parts = range_part.split("-")
            req_start = int(parts[0]) if parts[0] else 0
            req_end = int(parts[1]) if len(parts) > 1 and parts[1] else None
        except Exception:
            pass

        # 2. Cap req_end to avoid Content-Length mismatch
        if file_size and req_end and req_end >= file_size:
            req_end = file_size - 1

        content_length = None
        if file_size:
            content_length = (req_end - req_start + 1) if req_end is not None else (file_size - req_start)

        # 3. Check for an active stream starting at this byte
        stream_id = f"{url}_{req_start}"
        
        if stream_id in self._active_streams and not self._active_streams[stream_id].is_reading:
            stream = self._active_streams[stream_id]
            stream.last_accessed = time.time()
            stream.total_requested_length = content_length
            logger.debug("resuming_active_stream", stream_id=stream_id)
        else:
            # 4. Create a new prefetch worker
            prefetch_headers = headers.copy()
            prefetch_headers["Range"] = f"bytes={req_start}-"
            
            # Enforce a strict global RAM limit by dynamically splitting the buffer across all active HTTP streams
            active_stream_count = len(self._active_streams) + 1
            dynamic_prefetch_bytes = (self.prefetch_mb * 1024 * 1024) // active_stream_count
            max_queue_chunks = max(2, dynamic_prefetch_bytes // self.chunk_size)
            
            queue = asyncio.Queue(maxsize=max_queue_chunks)
            stream = ActiveStream(
                url=url,
                start_byte=req_start,
                queue=queue,
                worker_task=None,
                total_requested_length=content_length
            )
            
            worker_task = asyncio.create_task(self._prefetch_worker(stream_id, url, prefetch_headers, queue, stream, file_size))
            stream.worker_task = worker_task
            self._active_streams[stream_id] = stream

        # 5. Construct response headers
        response_headers = {
            "Accept-Ranges": "bytes",
            "Connection": "keep-alive"
        }
        if content_length:
            response_headers["Content-Length"] = str(content_length)
        if file_size:
            response_headers["Content-Range"] = f"bytes {req_start}-{req_end if req_end is not None else file_size-1}/{file_size}"
        else:
            response_headers["Content-Range"] = f"bytes {req_start}-{req_end if req_end is not None else ''}/*"

        # 6. Build the non-blocking consumer generator
        async def stream_body() -> AsyncIterator[bytes]:
            bytes_sent = 0
            target_bytes = stream.total_requested_length
            stream.is_reading = True
            
            try:
                while True:
                    # Explicitly check if qBittorrent slammed the socket closed before yielding
                    if await request.is_disconnected():
                        logger.debug("client_disconnected_aborting_stream", stream_id=stream_id)
                        stream.worker_task.cancel()
                        if stream_id in self._active_streams:
                            del self._active_streams[stream_id]
                        break

                    if target_bytes and bytes_sent >= target_bytes:
                        next_byte = stream.start_byte + stream.bytes_produced
                        next_stream_id = f"{url}_{next_byte}"
                        self._active_streams[next_stream_id] = stream
                        if stream_id in self._active_streams:
                            del self._active_streams[stream_id]
                        logger.debug("stream_paused_and_handed_over", next_stream_id=next_stream_id)
                        break

                    if stream.excess_bytes:
                        chunk = stream.excess_bytes
                        stream.excess_bytes = b""
                    else:
                        chunk = await stream.queue.get()
                        stream.last_accessed = time.time()
                    
                    if chunk is None:
                        break
                    if isinstance(chunk, Exception):
                        raise chunk
                        
                    if target_bytes and (bytes_sent + len(chunk)) > target_bytes:
                        excess = (bytes_sent + len(chunk)) - target_bytes
                        valid_chunk = chunk[:-excess]
                        
                        stream.excess_bytes = chunk[-excess:]
                        
                        yield valid_chunk
                        bytes_sent += len(valid_chunk)
                        stream.bytes_produced += len(valid_chunk)
                        
                        next_byte = stream.start_byte + stream.bytes_produced
                        next_stream_id = f"{url}_{next_byte}"
                        self._active_streams[next_stream_id] = stream
                        if stream_id in self._active_streams:
                            del self._active_streams[stream_id]
                        logger.debug("stream_paused_and_handed_over_on_chunk_boundary", next_stream_id=next_stream_id)
                        break
                    else:
                        yield chunk
                        bytes_sent += len(chunk)
                        stream.bytes_produced += len(chunk)
                        
            except asyncio.CancelledError:
                stream.worker_task.cancel()
                if stream_id in self._active_streams:
                    del self._active_streams[stream_id]
                raise
            finally:
                stream.is_reading = False

        return 206, response_headers, stream_body()