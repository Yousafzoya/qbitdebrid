import asyncio, logging, os, sys, io

os.environ.setdefault("TORBOX_API_KEY", "tbkey_SECRET_123456")
os.environ.setdefault("PROXY_SECRET", "s3cretS3cretS3cretS3cret_abc")

import pytest

from qbitdebrid.config import Settings
from qbitdebrid.clients.torbox import match_file
from qbitdebrid.core.daemon import AutomationDaemon
from qbitdebrid.models import TorrentInfo, TorrentState
import qbitdebrid.utils.bencode as bencode


# ---------- config ----------
def test_empty_tag_rejected():
    with pytest.raises(Exception):
        Settings(torbox_api_key="x", proxy_secret="a" * 30, torrent_process_tag="  ")

def test_short_secret_rejected():
    with pytest.raises(Exception):
        Settings(torbox_api_key="x", proxy_secret="short")

def test_secret_required():
    env = os.environ.pop("PROXY_SECRET")
    try:
        with pytest.raises(Exception):
            Settings(torbox_api_key="x", _env_file=None)
    finally:
        os.environ["PROXY_SECRET"] = env

def test_tag_default_is_qbitdebrid():
    assert Settings(torbox_api_key="x", proxy_secret="a" * 30, _env_file=None).torrent_process_tag == "qbitdebrid"


# ---------- file matching ----------
FILES = [
    {"id": 0, "name": "Game/fg-01.bin", "size": 10},
    {"id": 1, "name": "Game/fg-selective-01.bin", "size": 20},
    {"id": 2, "name": "Game/setup.exe", "size": 30},
]

def test_exact_match_beats_substring():
    assert match_file(FILES, "Game/fg-01.bin")["id"] == 0
    assert match_file(FILES, "Game/fg-selective-01.bin")["id"] == 1

def test_url_encoded_path():
    assert match_file([{"id": 9, "name": "My Game/a b.bin", "size": 1}], "My%20Game/a%20b.bin")["id"] == 9

def test_suffix_match_when_torbox_omits_root():
    files = [{"id": 5, "name": "setup.exe", "size": 1}]
    assert match_file(files, "Game/setup.exe")["id"] == 5

def test_old_bug_partial_name_no_longer_matches():
    # old code: "fg-01.bin" in "xfg-01.bin" -> wrong file
    assert match_file([{"id": 3, "name": "Game/xfg-01.bin", "size": 1}], "Game/fg-01.bin") is None

def test_ambiguous_refused():
    files = [{"id": 1, "name": "A/setup.exe"}, {"id": 2, "name": "B/setup.exe"}]
    assert match_file(files, "setup.exe") is None


# ---------- proxy secret ----------
class FakeTorbox:
    calls = 0
    async def get_direct_link(self, h, p):
        FakeTorbox.calls += 1
        return None  # -> 404 after auth passes

class FakeDaemon:
    torbox_client = FakeTorbox()

SEC = "s3cretS3cretS3cretS3cret_abc"

def run_requests(paths):
    import httpx
    from qbitdebrid.api.proxy import ProxyServer
    async def go():
        s = Settings(torbox_api_key="x", proxy_secret=SEC, _env_file=None)
        app = ProxyServer(s, FakeDaemon()).app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return [(await c.get(p)).status_code for p in paths]
    return asyncio.run(go())

H = "a" * 40

def test_proxy_requires_secret():
    FakeTorbox.calls = 0
    codes = run_requests([f"/proxy/{H}/Game/file.bin", f"/proxy/wrongsecretwrongsecretwrong/{H}/f.bin"])
    assert codes[0] in (403, 404) and codes[1] == 403
    assert FakeTorbox.calls == 0, "TorBox must not be touched without the secret"
    assert run_requests([f"/proxy/{SEC}/{H}/f.bin"]) == [404] and FakeTorbox.calls == 1

def test_proxy_rejects_bad_hash():
    assert run_requests([f"/proxy/{SEC}/not-a-hash/f.bin"]) == [400]


# ---------- daemon: stop first, strip trackers, secret in URL ----------
TORRENT = bencode.encode({
    b"announce": b"udp://tracker.example:1337/announce",
    b"announce-list": [[b"udp://tracker.example:1337/announce"]],
    b"info": {b"name": b"Game", b"piece length": 16384, b"pieces": b"\x00" * 20, b"length": 5},
})

class FakeQbit:
    def __init__(self):
        self.log = []
        self.added = None
        self._tracked_hashes = set()
        t = TorrentInfo(hash=H, name="Game", info_hash=H, state=TorrentState.UNKNOWN,
                        progress=0, total_size=5, tags="qbitdebrid", comment="", save_path="/dl")
        self.t = t
    async def stop_torrent(self, h): self.log.append("stop"); return False
    async def export_torrent(self, h): self.log.append("export"); return TORRENT
    async def get_torrents(self): return [self.t]
    async def get_torrent_files(self, h): return []
    async def add_raw_torrent(self, data, **kw): self.log.append("add"); self.added = (data, kw); return True
    async def delete_torrent(self, h): self.log.append("delete"); return True
    def track_torrent(self, h): self._tracked_hashes.add(h)

class FakeTB:
    def __init__(self, log): self.log = log
    async def create_torrent(self, h, data): self.log.append("torbox_upload"); return 1
    async def wait_for_dashboard_sync(self, h): return {"ok": True}

def test_daemon_stops_before_upload_and_strips_trackers():
    q = FakeQbit()
    d = AutomationDaemon(FakeTB(q.log), q, proxy_host="127.0.0.1", proxy_port=8593,
                         process_tag="qbitdebrid", proxy_secret="SECRETSECRETSECRETSECRET")
    async def run():
        await d._process_new_torrent(q.t)
        for _ in range(20):
            await asyncio.sleep(0)
    asyncio.run(run())
    assert q.log.index("stop") < q.log.index("export") < q.log.index("torbox_upload"), q.log
    data, kw = q.added
    dec = bencode.decode(data)
    assert b"announce" not in dec and b"announce-list" not in dec
    assert dec[b"info"][b"private"] == 1
    assert dec[b"url-list"] == f"http://127.0.0.1:8593/proxy/SECRETSECRETSECRETSECRET/{H}/".encode()
    assert kw["stop_condition"] is None  # user had it running -> keep running after swap

def test_untagged_torrent_untouched():
    q = FakeQbit(); q.t.tags = ""
    d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", proxy_secret="x" * 24)
    asyncio.run(d._process_new_torrent(q.t))
    assert q.log == []

def test_daemon_refuses_empty_tag():
    with pytest.raises(ValueError):
        AutomationDaemon(None, None, process_tag="", proxy_secret="x" * 24)


# ---------- log redaction ----------
def test_secrets_redacted_from_third_party_logs():
    from qbitdebrid.logging import configure_logging
    root = logging.getLogger()
    for h in list(root.handlers): root.removeHandler(h)
    buf = io.StringIO()
    root.addHandler(logging.StreamHandler(buf))
    configure_logging("DEBUG", "console", secrets=["tbkey_SECRET_123456"])
    logging.getLogger("httpx").debug("HTTP Request: GET https://api.torbox.app/v1/api/torrents/requestdl?token=%s", "tbkey_SECRET_123456")
    out = buf.getvalue()
    assert "tbkey_SECRET_123456" not in out and "REDACTED" in out


# ---------- opt-out mode, exclude tag, magnets, private torrents ----------
import time as _time

def _daemon(q, mode="opt-out", **kw):
    return AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", exclude_tag="notorbox",
                            process_mode=mode, proxy_secret="x" * 24, **kw)

def _run(d, t):
    async def go():
        await d._process_new_torrent(t)
        for _ in range(20):
            await asyncio.sleep(0)
    asyncio.run(go())

def _fresh(q, **kw):
    q.t.tags = kw.get("tags", "")
    q.t.added_on = kw.get("added_on", int(_time.time()))
    q.t.progress = kw.get("progress", 0.0)
    q.t.has_metadata = kw.get("has_metadata", True)
    return q.t

def test_optout_new_untagged_torrent_is_processed():
    q = FakeQbit(); d = _daemon(q); _run(d, _fresh(q))
    assert "stop" in q.log and "torbox_upload" in q.log

def test_optout_exclude_tag_skips():
    q = FakeQbit(); d = _daemon(q); _run(d, _fresh(q, tags="notorbox"))
    assert q.log == [] and H not in q._tracked_hashes

def test_exclude_tag_wins_over_process_tag_in_both_modes():
    for mode in ("opt-in", "opt-out"):
        q = FakeQbit(); d = _daemon(q, mode); _run(d, _fresh(q, tags="qbitdebrid, notorbox"))
        assert q.log == [], mode

def test_optout_ignores_torrents_older_than_startup():
    q = FakeQbit(); d = _daemon(q); _run(d, _fresh(q, added_on=int(_time.time()) - 3600))
    assert q.log == []

def test_optout_old_torrent_still_works_with_explicit_tag():
    q = FakeQbit(); d = _daemon(q); _run(d, _fresh(q, tags="qbitdebrid", added_on=1))
    assert "torbox_upload" in q.log

def test_optout_ignores_complete_torrents():
    q = FakeQbit(); d = _daemon(q); _run(d, _fresh(q, progress=1.0))
    assert q.log == []

def test_optin_untagged_new_torrent_ignored():
    q = FakeQbit(); d = _daemon(q, "opt-in"); _run(d, _fresh(q))
    assert q.log == []

def test_exclude_tag_removed_later_is_picked_up():
    q = FakeQbit(); d = _daemon(q)
    _run(d, _fresh(q, tags="notorbox")); assert q.log == []
    q.t.tags = ""; _run(d, q.t); assert "torbox_upload" in q.log

def test_magnet_waits_for_metadata_instead_of_stopping():
    q = FakeQbit(); d = _daemon(q, "opt-in")
    _run(d, _fresh(q, tags="qbitdebrid", has_metadata=False))
    assert q.log == [] and H not in q._tracked_hashes, "must not stop a magnet before metadata"
    q.t.has_metadata = True; _run(d, q.t)
    assert q.log.index("stop") < q.log.index("export") < q.log.index("torbox_upload")

PRIVATE = bencode.encode({b"announce": b"https://private.example/announce",
    b"info": {b"name": b"Game", b"piece length": 16384, b"pieces": b"\x00" * 20, b"length": 5, b"private": 1}})

class PrivQbit(FakeQbit):
    async def export_torrent(self, h): self.log.append("export"); return PRIVATE
    async def start_torrent(self, h): self.log.append("start")

def test_optout_skips_private_torrent_and_restarts_it():
    q = PrivQbit(); d = _daemon(q); _run(d, _fresh(q))
    assert "torbox_upload" not in q.log and q.log[-1] == "start"

def test_private_torrent_with_explicit_tag_is_processed():
    q = PrivQbit(); d = _daemon(q); _run(d, _fresh(q, tags="qbitdebrid"))
    assert "torbox_upload" in q.log

def test_config_mode_and_tags():
    with pytest.raises(Exception):
        Settings(torbox_api_key="x", proxy_secret="a" * 30, process_mode="all", _env_file=None)
    with pytest.raises(Exception):
        Settings(torbox_api_key="x", proxy_secret="a" * 30, torrent_exclude_tag="qbitdebrid", _env_file=None)
    s = Settings(torbox_api_key="x", proxy_secret="a" * 30, _env_file=None)
    assert (s.process_mode, s.torrent_exclude_tag) == ("opt-in", "normal")


class StoppedQbit(FakeQbit):
    async def stop_torrent(self, h): self.log.append("stop"); return True   # already stopped

def test_fresh_magnet_stopped_by_metadata_condition_still_starts_after_swap():
    q = StoppedQbit(); d = _daemon(q); _run(d, _fresh(q, progress=0.0))
    assert q.added[1]["stop_condition"] is None

def test_user_paused_partial_torrent_stays_paused_after_swap():
    q = StoppedQbit(); d = _daemon(q, "opt-in"); _run(d, _fresh(q, tags="qbitdebrid", progress=0.4))
    assert q.added[1]["stop_condition"] == "FilesChecked"
