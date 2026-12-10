from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from contextlib import asynccontextmanager
import hmac
import html
import re

from qbitdebrid.config import Settings
from qbitdebrid.core.daemon import AutomationDaemon
from qbitdebrid.services.streaming import StreamingService
from qbitdebrid.logging import get_logger

logger = get_logger(__name__)

# v1 info hashes are 40 hex chars; v2 (truncated by qBittorrent) also fits here.
_HASH_RE = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")


class ProxyServer:
    def __init__(self, settings: Settings, daemon: AutomationDaemon, connection_limit=None):
        self.settings = settings
        self.daemon = daemon
        self.streaming_service = StreamingService(
            chunk_size=settings.proxy_chunk_size,
            prefetch_mb=settings.proxy_prefetch_buffer_mb,
            max_connections=settings.proxy_max_connections,
            parallel_segments=settings.proxy_parallel_segments,
            segment_mb=settings.proxy_segment_mb,
            connection_limit=connection_limit,
        )
        
        @asynccontextmanager
        async def lifespan(app: FastAPI):
            # Startup
            yield
            # Shutdown
            import asyncio
            try:
                await asyncio.wait_for(self.streaming_service.close(), timeout=3.0)
            except asyncio.TimeoutError:
                logger.warning("streaming_service_shutdown_timeout_forcing_exit")
            except Exception as e:
                logger.error("streaming_service_shutdown_error", error=str(e))
            
        self.app = FastAPI(lifespan=lifespan)
        self._setup_routes()

    def _setup_routes(self):
        @self.app.get("/health")
        async def health_check():
            return {"status": "ok"}

        @self.app.get("/status", response_class=HTMLResponse)
        async def status_page():
            """Progress of direct downloads. Port is bound to this PC only."""
            rows = []
            direct = getattr(self.daemon, "direct", None)
            for st in (direct.status.values() if direct else []):
                pct = 100 * st.done / max(1, st.total)
                rows.append(
                    f"<tr><td>{html.escape(st.name)}</td><td>{st.phase}</td><td>{pct:.1f}%</td>"
                    f"<td>{st.done / 1048576 / 1024:.2f} / {st.total / 1048576 / 1024:.2f} GiB</td>"
                    f"<td>{st.speed / 1048576:.1f} MiB/s</td><td>{html.escape(st.error)}</td></tr>")
            body = "".join(rows) or "<tr><td colspan=6>No direct downloads yet.</td></tr>"
            return ("<html><head><meta http-equiv='refresh' content='2'><title>qbitdebrid</title>"
                    "<style>body{font-family:sans-serif;background:#1e1e1e;color:#ddd}td,th{padding:6px 12px;"
                    "border-bottom:1px solid #444;text-align:left}</style></head><body><h2>qbitdebrid direct downloads</h2>"
                    "<table><tr><th>Torrent</th><th>Phase</th><th>Progress</th><th>Size</th><th>Speed</th><th>Error</th></tr>"
                    f"{body}</table></body></html>")

        async def stream_file(
            secret: str,
            info_hash: str,
            file_path: str,
            request: Request,
        ):
            # Reject anything without the shared secret before touching TorBox.
            if not hmac.compare_digest(secret.encode(), self.settings.proxy_secret.encode()):
                raise HTTPException(status_code=403, detail="Forbidden")
            if not _HASH_RE.fullmatch(info_hash):
                raise HTTPException(status_code=400, detail="Invalid info hash")
            try:
                range_header = request.headers.get("range")
                logger.debug(
                    "proxy_request",
                    info_hash=info_hash,
                    file_path=file_path,
                    range=range_header or "bytes=0-",
                )

                # Fetch the direct unzipped link dynamically based on the file_path
                file_info = await self.daemon.torbox_client.get_direct_link(info_hash, file_path)

                if not file_info:
                    raise HTTPException(status_code=404, detail="Direct file link not found on TorBox")

                file_url, true_file_size = file_info

                if not range_header:
                    if request.method == "HEAD":
                        return StreamingResponse(
                            content=iter([]), 
                            status_code=200, 
                            headers={"Accept-Ranges": "bytes", "Content-Length": str(true_file_size)}
                        )
                    range_header = "bytes=0-"

                # Stream directly from the exact file URL, passing the range exactly as the client requested
                status, headers, stream = await self.streaming_service.stream_range(
                    file_url,
                    range_header,
                    request,
                    true_file_size,
                )

                response_headers = {
                    k: v
                    for k, v in headers.items()
                    if k.lower() in ["content-type", "content-length", "content-range", "connection", "keep-alive"]
                }
                response_headers["Server"] = "qbitdebrid"

                return StreamingResponse(
                    stream,
                    status_code=status,
                    headers=response_headers,
                    media_type="application/octet-stream",
                )

            except HTTPException:
                raise
            except Exception as e:
                logger.error("proxy_error", info_hash=info_hash, error=str(e))
                # Generic message: exception text can contain the signed CDN URL.
                raise HTTPException(status_code=500, detail="Proxy error")

        # PATCH: /proxy/ plus /proxy2/ ... /proxy32/ all serve the same files. Each is a
        # separate web seed URL to qBittorrent, which opens one connection per URL.
        for prefix in ["/proxy"] + [f"/proxy{n}" for n in range(2, 33)]:
            self.app.add_api_route(prefix + "/{secret}/{info_hash}/{file_path:path}",
                                   stream_file, methods=["GET", "HEAD"])


