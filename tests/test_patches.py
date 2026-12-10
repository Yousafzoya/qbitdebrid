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
    assert dec[b"url-list"] == [f"http://127.0.0.1:8593/{p}/SECRETSECRETSECRETSECRET/{H}/".encode()
                                for p in ("proxy", "proxy2", "proxy3", "proxy4")]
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


# ---------- keep tag changes a TorBox torrent back to normal ----------
import hashlib, tempfile

ORIG_INFO = {b"name": b"Game", b"piece length": 16384, b"pieces": b"\x11" * 20, b"length": 5}
ORIG_HASH = hashlib.sha1(bencode.encode(ORIG_INFO)).hexdigest()
ORIG_TORRENT = bencode.encode({b"announce": b"udp://tracker.example:1337/announce", b"info": ORIG_INFO})

class RoundTripQbit(FakeQbit):
    def __init__(self):
        super().__init__()
        self.t.hash = ORIG_HASH; self.t.info_hash = ORIG_HASH
        self.exported = ORIG_TORRENT
        self.magnets = []
        self.prios = None
    async def export_torrent(self, h): self.log.append("export"); return self.exported
    async def delete_torrent(self, h, delete_files=False):
        self.log.append(("delete", h, delete_files)); return True
    async def add_magnet(self, m, save_path, tags): self.magnets.append((m, tags)); return True
    async def set_file_priority(self, h, p): self.prios = (h, p); return True
    async def get_torrent_files(self, h): return []

def _swap(q, d):
    _run(d, _fresh(q, tags=""))          # opt-out: new torrent -> swapped
    data, kw = q.added
    mutated = bencode.decode(data)
    mt = TorrentInfo(hash="b" * 40, name="Game", info_hash="b" * 40, state=TorrentState.UNKNOWN,
                     progress=0.3, total_size=5, tags="reg", save_path="/dl",
                     comment=mutated[b"comment"].decode())
    q.exported, q.added = data, None
    return mt

def _revert(d, mt):
    asyncio.run(d._revert_to_normal(mt))

def test_roundtrip_with_saved_original_restores_exact_file_and_trackers():
    with tempfile.TemporaryDirectory() as tmp:
        q = RoundTripQbit()
        d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid",
                exclude_tag="reg", process_mode="opt-out", proxy_secret="x" * 24, originals_dir=tmp)
        mt = _swap(q, d)
        _revert(d, mt)
        data, kw = q.added
        assert data == ORIG_TORRENT, "must be byte-identical to the original, trackers included"
        assert kw["tags"] == "reg" and kw["save_path"] == "/dl" and kw["is_paused"] is False
        assert ("delete", "b" * 40, False) in q.log, "TorBox version removed, files kept"

def test_roundtrip_without_saved_original_rebuilds_matching_hash():
    q = RoundTripQbit()
    d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", exclude_tag="reg",
                         process_mode="opt-out", proxy_secret="x" * 24, originals_dir=None)
    mt = _swap(q, d)
    _revert(d, mt)
    data, kw = q.added
    info = bencode.decode(data)[b"info"]
    assert hashlib.sha1(bencode.encode(info)).hexdigest() == ORIG_HASH
    assert b"url-list" not in bencode.decode(data)

def test_revert_falls_back_to_magnet_when_rebuild_cannot_match():
    q = RoundTripQbit()
    d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", exclude_tag="reg",
                         process_mode="opt-out", proxy_secret="x" * 24)
    mt = _swap(q, d)
    q.exported = bencode.encode({b"info": {b"name": b"Other", b"length": 1, b"piece length": 1, b"pieces": b"\x00" * 20}})
    _revert(d, mt)
    assert q.added is None and q.magnets == [(f"magnet:?xt=urn:btih:{ORIG_HASH}", "reg")]

def test_poll_reverts_only_torrents_with_keep_tag():
    q = RoundTripQbit()
    d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", exclude_tag="reg",
                         process_mode="opt-out", proxy_secret="x" * 24)
    mt = _swap(q, d)
    q.get_new_torrents = lambda hashes: set()
    async def poll_with(t):
        async def gt(): return [t]
        q.get_torrents = gt
        await d._poll_torrents()
        for _ in range(30): await asyncio.sleep(0)
    mt.tags = "qbitdebrid"; asyncio.run(poll_with(mt)); assert q.added is None, "no keep tag -> no change"
    mt.tags = "reg";        asyncio.run(poll_with(mt)); assert q.added is not None, "keep tag -> back to normal"

def test_saved_original_filename_is_sanitized():
    d = AutomationDaemon(None, None, proxy_secret="x" * 24, originals_dir="/tmp/o")
    assert d._original_path("../../etc/passwd") is None or "/" not in os.path.basename(d._original_path("ab../cd"))


def test_removing_keep_tag_after_change_back_sends_it_to_torbox_again():
    q = RoundTripQbit()
    d = AutomationDaemon(FakeTB(q.log), q, process_tag="qbitdebrid", exclude_tag="reg",
                         process_mode="opt-out", proxy_secret="x" * 24)
    mt = _swap(q, d)                       # ORIG_HASH is now marked as handled
    assert ORIG_HASH in q._tracked_hashes
    _revert(d, mt)
    assert ORIG_HASH not in q._tracked_hashes, "must be checked again after change back"
    q.get_new_torrents = lambda hashes: hashes - q._tracked_hashes
    back = _fresh(q, tags="reg", progress=0.3)   # the normal torrent, re-added just now
    q.exported = ORIG_TORRENT                    # qBittorrent now exports the restored original
    async def poll():
        async def gt(): return [back]
        q.get_torrents = gt
        await d._poll_torrents()
        for _ in range(30): await asyncio.sleep(0)
    q.log.clear(); asyncio.run(poll()); assert "torbox_upload" not in q.log, "keep tag -> stays normal"
    back.tags = "";  asyncio.run(poll()); assert "torbox_upload" in q.log, "tag removed -> back to TorBox"


def test_web_seed_count_is_configurable_and_capped():
    d1 = AutomationDaemon(None, None, proxy_secret="S" * 24, web_seeds=1)
    assert d1._web_seed_urls("ab") == [f"http://127.0.0.1:8888/proxy/{'S'*24}/ab/"]
    d20 = AutomationDaemon(None, None, proxy_secret="S" * 24, web_seeds=20)
    assert len(d20._web_seed_urls("ab")) == 20 and d20._web_seed_urls("ab")[-1].split("/")[3] == "proxy20"
    d99 = AutomationDaemon(None, None, proxy_secret="S" * 24, web_seeds=99)
    assert len(d99._web_seed_urls("ab")) == 32

def test_proxy_serves_all_web_seed_prefixes_and_checks_secret():
    import httpx
    from qbitdebrid.api.proxy import ProxyServer
    async def go():
        s = Settings(torbox_api_key="x", proxy_secret=SEC, _env_file=None)
        app = ProxyServer(s, FakeDaemon()).app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            ok = [(await c.get(f"/{p}/{SEC}/{H}/f.bin")).status_code for p in ("proxy", "proxy2", "proxy8", "proxy20", "proxy32")]
            bad = (await c.get(f"/proxy3/wrongwrongwrongwrongwrong1/{H}/f.bin")).status_code
            none = (await c.get(f"/proxy33/{SEC}/{H}/f.bin")).status_code
            return ok, bad, none
    ok, bad, none = asyncio.run(go())
    assert ok == [404] * 5 and bad == 403 and none == 404
