from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    torbox_api_key: str
    torbox_api_base_url: str = "https://api.torbox.app/v1"

    qbit_host: str = "127.0.0.1"
    qbit_port: int = 8080
    qbit_username: str | None = None
    qbit_password: str | None = None
    qbit_poll_interval: int = 3

    # Address the proxy listens on (inside Docker this is usually 0.0.0.0).
    proxy_host: str = "127.0.0.1"
    # Address qBittorrent uses to reach the proxy. Written into the web seed URL.
    # Kept separate from proxy_host because 0.0.0.0 is not a valid target on Windows.
    proxy_public_host: str = "127.0.0.1"
    proxy_port: int = 8593
    # Shared secret embedded in every web seed URL. Requests without it are rejected.
    proxy_secret: str
    proxy_max_connections: int = 16
    proxy_chunk_size: int = 4194304
    proxy_prefetch_buffer_mb: int = 512
    # Parallel connections to TorBox per file, and the size of each part. 1 = old single-connection mode.
    proxy_parallel_segments: int = 6
    proxy_segment_mb: int = 8
    # Web seed URLs per TorBox torrent. qBittorrent opens one connection per URL, so
    # requests overlap instead of waiting for each other. 1 = old behavior.
    web_seeds_per_torrent: int = 4
    # direct:  qbitdebrid downloads the files itself into the download folder (fast),
    #          then qBittorrent checks them. Needs HOST_DOWNLOADS_DIR mounted.
    # webseed: qBittorrent downloads from qbitdebrid as web seeds (max 3 connections).
    download_mode: Literal["direct", "webseed"] = "direct"
    # The folder on your PC that contains qBittorrent's download folders, exactly as
    # qBittorrent shows paths (for example C:\Users\me\Downloads). Mounted at /downloads.
    host_downloads_dir: str = ""
    # Parallel TorBox connections per torrent in direct mode.
    direct_connections: int = 4
    # Hard maximum of simultaneous connections to TorBox's download servers, shared by
    # direct mode and web seeds. Too many connections from one IP get refused.
    max_torbox_connections: int = 8
    # Resume state for direct downloads (inside the Docker volume).
    direct_state_dir: str = "data/direct"
    # opt-in:  only torrents with TORRENT_PROCESS_TAG go through TorBox.
    # opt-out: new, incomplete, public torrents go through TorBox unless they have
    #          TORRENT_EXCLUDE_TAG. Older torrents still need TORRENT_PROCESS_TAG.
    process_mode: Literal["opt-in", "opt-out"] = "opt-in"
    # Only torrents with this tag are touched in opt-in mode. An empty tag is refused at startup.
    torrent_process_tag: str = "qbitdebrid"
    # Torrents with this tag are never touched, in either mode.
    torrent_exclude_tag: str = "normal"
    # Where copies of original .torrent files are kept (a Docker volume in docker-compose.yml).
    originals_dir: str = "data/originals"

    @field_validator("proxy_secret")
    @classmethod
    def _secret_long_enough(cls, v: str) -> str:
        if len(v) < 24:
            raise ValueError("PROXY_SECRET must be at least 24 characters (python -c \"import secrets; print(secrets.token_urlsafe(32))\")")
        if not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("PROXY_SECRET may contain only letters, digits, '-' and '_'")
        return v

    @field_validator("torrent_exclude_tag")
    @classmethod
    def _exclude_tag_required(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("TORRENT_EXCLUDE_TAG must not be empty")
        return v.strip()

    @model_validator(mode="after")
    def _tags_differ(self):
        if self.torrent_process_tag == self.torrent_exclude_tag:
            raise ValueError("TORRENT_PROCESS_TAG and TORRENT_EXCLUDE_TAG must be different")
        return self

    @field_validator("torrent_process_tag")
    @classmethod
    def _tag_required(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("TORRENT_PROCESS_TAG must not be empty; an empty tag would process every torrent in qBittorrent")
        return v.strip()

    log_level: str = "INFO"
    log_format: str = "console"

    class Config:
        env_file = ".env"
        case_sensitive = False
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    import os
    settings = Settings()
    
    overrides = []
    for var in ["PROXY_CHUNK_SIZE", "PROXY_MAX_CONNECTIONS", "PROXY_PREFETCH_BUFFER_MB", "PROXY_HOST", "PROXY_PORT"]:
        if var in os.environ:
            overrides.append(f"{var}={os.environ[var]}")
    if overrides and os.path.exists(".env"):
        print(f"\n\033[93m[WARNING] Terminal environment variables are OVERRIDING your .env file:\033[0m")
        print(f"  -> \033[91m{', '.join(overrides)}\033[0m")
        print(f"  -> To fix and use your .env file values, run this command in your terminal:")
        print(f"     \033[92munset {' '.join(v.split('=')[0] for v in overrides)}\033[0m\n")
        
    return settings
