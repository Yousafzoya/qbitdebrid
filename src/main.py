import os
import asyncio
import uvicorn

from qbitdebrid.config import get_settings
from qbitdebrid.logging import configure_logging, get_logger
from qbitdebrid.clients.torbox import TorBoxClient
from qbitdebrid.clients.qbit import QBitController
from qbitdebrid.core.daemon import AutomationDaemon
from qbitdebrid.services.direct import DirectDownloader
from qbitdebrid.api.proxy import ProxyServer

logger = get_logger(__name__)


async def main():
    settings = get_settings()
    
    # Print non-sensitive active environment variables
    print("\n\033[94m====================================================\033[0m")
    print("\033[94m           ACTIVE PROXY ENVIRONMENT CONFIG          \033[0m")
    print("\033[94m====================================================\033[0m")
    print(f"  -> PROXY_HOST:                 \033[92m{settings.proxy_host}\033[0m")
    print(f"  -> PROXY_PUBLIC_HOST:          \033[92m{settings.proxy_public_host}\033[0m")
    print(f"  -> PROXY_PORT:                 \033[92m{settings.proxy_port}\033[0m")
    print(f"  -> PROXY_MAX_CONNECTIONS:      \033[92m{settings.proxy_max_connections}\033[0m")
    print(f"  -> PROXY_CHUNK_SIZE:           \033[92m{settings.proxy_chunk_size} bytes ({settings.proxy_chunk_size // 1024} KB)\033[0m")
    print(f"  -> PROXY_PREFETCH_BUFFER_MB:   \033[92m{settings.proxy_prefetch_buffer_mb} MB\033[0m")
    print(f"  -> PROXY_PARALLEL_SEGMENTS:    \033[92m{settings.proxy_parallel_segments} x {settings.proxy_segment_mb} MB\033[0m")
    print(f"  -> PROCESS_MODE:               \033[92m{settings.process_mode}\033[0m")
    print(f"  -> DOWNLOAD_MODE:              \033[92m{settings.download_mode} ({settings.direct_connections} connections)\033[0m")
    print(f"  -> TORRENT_PROCESS_TAG:        \033[92m{settings.torrent_process_tag}\033[0m")
    print(f"  -> TORRENT_EXCLUDE_TAG:        \033[92m{settings.torrent_exclude_tag}\033[0m")
    print(f"  -> LOG_LEVEL:                  \033[92m{settings.log_level}\033[0m")
    print("\033[94m====================================================\033[0m\n")

    configure_logging(
        settings.log_level,
        settings.log_format,
        secrets=[settings.torbox_api_key, settings.proxy_secret, settings.qbit_password or ""],
    )

    logger.info("starting_torqproxy", version="0.1.0")

    qbit = QBitController(
        host=settings.qbit_host,
        port=settings.qbit_port,
        username=settings.qbit_username,
        password=settings.qbit_password,
    )

    if not await qbit.connect():
        logger.warning("failed_to_connect_qbittorrent_initial_startup_monitoring_in_background")

    # One maximum for all connections to TorBox's download servers (direct + web seeds).
    torbox_limit = asyncio.Semaphore(max(1, settings.max_torbox_connections))

    async with TorBoxClient(settings.torbox_api_key) as torbox:
        daemon = AutomationDaemon(
            torbox,
            qbit,
            proxy_host=settings.proxy_public_host,
            proxy_port=settings.proxy_port,
            proxy_secret=settings.proxy_secret,
            poll_interval=settings.qbit_poll_interval,
            process_tag=settings.torrent_process_tag,
            exclude_tag=settings.torrent_exclude_tag,
            process_mode=settings.process_mode,
            originals_dir=settings.originals_dir,
            web_seeds=settings.web_seeds_per_torrent,
            direct=(DirectDownloader(torbox, connections=settings.direct_connections,
                                     segment_mb=settings.proxy_segment_mb,
                                     state_dir=settings.direct_state_dir,
                                     connection_limit=torbox_limit)
                    if settings.download_mode == "direct" else None),
            host_downloads_dir=settings.host_downloads_dir,
        )
        if settings.download_mode == "direct":
            mounted = os.path.isdir("/downloads")
            logger.info("download_mode_direct", host_downloads_dir=settings.host_downloads_dir or "(not set)",
                        mounted=mounted)
            if not settings.host_downloads_dir or not mounted:
                logger.warning("direct_mode_inactive_using_webseed",
                               reason="HOST_DOWNLOADS_DIR is not set or /downloads is not mounted")

        proxy = ProxyServer(settings, daemon, connection_limit=torbox_limit)

        daemon_task = asyncio.create_task(daemon.start())

        is_debug = settings.log_level.upper() == "DEBUG"
        
        config = uvicorn.Config(
            proxy.app,
            host=settings.proxy_host,
            port=settings.proxy_port,
            log_level=settings.log_level.lower(),
            access_log=is_debug,
            server_header=False,
            timeout_graceful_shutdown=3,
        )
        server = uvicorn.Server(config)

        try:
            logger.info(
                "server_starting",
                host=settings.proxy_host,
                port=settings.proxy_port,
            )
            await server.serve()
        except KeyboardInterrupt:
            logger.info("shutdown_requested")
        finally:
            await daemon.stop()
            daemon_task.cancel()
            try:
                await asyncio.wait_for(daemon_task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            except Exception as e:
                logger.error("daemon_shutdown_error", error=str(e))


if __name__ == "__main__":
    asyncio.run(main())
