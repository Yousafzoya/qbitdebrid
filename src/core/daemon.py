import asyncio
import hashlib
import os
import time
from typing import Optional

from qbitdebrid.clients.torbox import TorBoxClient
from qbitdebrid.clients.qbit import QBitController
from qbitdebrid.models import TorrentInfo
from qbitdebrid.logging import get_logger
import qbitdebrid.utils.bencode as bencode
from qbitdebrid.services.direct import DirectDownloader, DirectFile, map_host_path

logger = get_logger(__name__)


class AutomationDaemon:
    def __init__(
        self,
        torbox_client: TorBoxClient,
        qbit_controller: QBitController,
        proxy_host: str = "127.0.0.1",
        proxy_port: int = 8888,
        poll_interval: int = 3,
        process_tag: str = "qbitdebrid",
        proxy_secret: str = "",
        exclude_tag: str = "normal",
        process_mode: str = "opt-in",
        originals_dir: Optional[str] = None,
        web_seeds: int = 4,
        direct: Optional[DirectDownloader] = None,
        host_downloads_dir: str = "",
        downloads_mount: str = "/downloads",
    ):
        # Direct-download mode (None = web-seed mode only).
        self.direct = direct
        self.host_downloads_dir = host_downloads_dir
        self.downloads_mount = downloads_mount
        self._direct_cancel: dict[str, asyncio.Event] = {}
        self.direct_retry_base = 60.0   # seconds; first wait after TorBox was unreachable
        self.web_seeds = max(1, min(32, int(web_seeds)))
        # Copies of original .torrent files, used to change a torrent back to normal.
        self.originals_dir = originals_dir
        self._reverting: set[str] = set()
        if process_mode not in ("opt-in", "opt-out"):
            raise ValueError("process_mode must be 'opt-in' or 'opt-out'")
        if not exclude_tag or exclude_tag == process_tag:
            raise ValueError("exclude_tag is required and must differ from process_tag")
        self.exclude_tag = exclude_tag
        self.process_mode = process_mode
        # opt-out mode only takes torrents added after this moment (small grace for clock skew).
        self._started_at = time.time() - 5
        self._waiting_for_metadata: set[str] = set()
        if not process_tag:
            raise ValueError("process_tag is required")
        if not proxy_secret:
            raise ValueError("proxy_secret is required")
        self.proxy_secret = proxy_secret
        self.torbox_client = torbox_client
        self.qbit_controller = qbit_controller
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.poll_interval = poll_interval
        self.process_tag = process_tag

        self._running = False
        self._known_torrents: dict[str, TorrentInfo] = {}

    async def start(self) -> None:
        self._running = True
        logger.info("daemon_started")

        try:
            while self._running:
                try:
                    await self._poll_torrents()
                    await asyncio.sleep(self.poll_interval)
                except Exception as e:
                    logger.error("daemon_poll_error", error=str(e))
                    await asyncio.sleep(self.poll_interval)
        except asyncio.CancelledError:
            logger.info("daemon_cancelled")
        finally:
            self._running = False
            logger.info("daemon_stopped")

    async def stop(self) -> None:
        self._running = False

    async def _poll_torrents(self) -> None:
        try:
            current_torrents = await self.qbit_controller.get_torrents()
            current_hashes = {t.hash for t in current_torrents}

            new_hashes = self.qbit_controller.get_new_torrents(current_hashes)

            if new_hashes:
                # Debug, not info: skipped torrents stay unhandled on purpose and are
                # checked again every poll, so this would repeat every few seconds.
                logger.debug("unhandled_torrents_checked", count=len(new_hashes))

                for new_hash in new_hashes:
                    torrent = next(
                        (t for t in current_torrents if t.hash == new_hash), None
                    )
                    if torrent:
                        await self._process_new_torrent(torrent)

            # The keep tag cancels a running direct download.
            for t in current_torrents:
                ev = self._direct_cancel.get(t.hash)
                if ev and not ev.is_set() and self.exclude_tag in self._tags(t):
                    logger.info("direct_download_cancel_requested", name=t.name)
                    ev.set()

            # PATCH: the keep tag on a TorBox torrent changes it back to a normal torrent.
            for t in current_torrents:
                if (t.hash not in self._reverting and self._is_mutated(t)
                        and self.exclude_tag in self._tags(t)):
                    self._reverting.add(t.hash)
                    asyncio.create_task(self._revert_to_normal(t))

        except Exception as e:
            logger.debug("poll_torrents_error", error=str(e))

    def _web_seed_urls(self, original_hash: str) -> list[str]:
        base = f"http://{self.proxy_host}:{self.proxy_port}"
        prefixes = ["/proxy"] + [f"/proxy{n}" for n in range(2, self.web_seeds + 1)]
        return [f"{base}{p}/{self.proxy_secret}/{original_hash}/" for p in prefixes]

    def _tags(self, torrent: TorrentInfo) -> list[str]:
        return [t.strip() for t in torrent.tags.split(",") if t.strip()]

    def _is_mutated(self, torrent: TorrentInfo) -> bool:
        return bool(torrent.comment and "qbitdebrid_original_hash:" in torrent.comment)

    def _should_process(self, torrent: TorrentInfo) -> bool:
        """Decides if a torrent goes through TorBox. Untracked torrents are asked
        again on every poll, so a tag added later still takes effect."""
        tags = self._tags(torrent)
        if self.exclude_tag in tags:
            return False                      # exclude tag always wins
        if self._is_mutated(torrent):
            return True                       # our own replacement torrent
        if self.process_tag in tags:
            return True                       # explicit opt-in, any age
        if self.process_mode != "opt-out":
            return False
        # opt-out: only new, unfinished torrents. Never sweep up existing or seeding ones.
        if torrent.added_on and torrent.added_on < self._started_at:
            return False
        if torrent.progress >= 1.0:
            return False
        return True

    async def _process_new_torrent(self, torrent: TorrentInfo) -> None:
        tags = self._tags(torrent)
        if "tb-done" in tags and not self._is_mutated(torrent):
            self.qbit_controller.track_torrent(torrent.hash)      # finished by direct mode
            return
        if "tb-downloading" in tags and not self._is_mutated(torrent):
            # A direct download that was running when qbitdebrid stopped.
            self.qbit_controller.track_torrent(torrent.hash)
            if self.exclude_tag in tags or self.direct is None:
                await self._direct_back_to_normal(torrent)
            else:
                logger.info("direct_download_resuming", name=torrent.name)
                asyncio.create_task(self._wait_and_mutate_task(torrent, False))
            return

        if not self._should_process(torrent):
            # Not tracked: the next poll asks again (for example after a tag change).
            logger.debug("ignoring_torrent", name=torrent.name, mode=self.process_mode)
            return

        # PATCH: a magnet link has no .torrent data until qBittorrent fetches its
        # metadata, and a stopped magnet never fetches it. Wait for the metadata,
        # then stop. Tip: add magnets with stop condition "Metadata received".
        if not self._is_mutated(torrent) and not torrent.has_metadata:
            if torrent.hash not in self._waiting_for_metadata:
                self._waiting_for_metadata.add(torrent.hash)
                logger.info("waiting_for_magnet_metadata", name=torrent.name)
            return
        self._waiting_for_metadata.discard(torrent.hash)

        logger.debug("processing_new_torrent", name=torrent.name)

        try:
            # Check if this is an already mutated torrent by looking for our signature in the comment
            is_mutated = self._is_mutated(torrent)
            
            if is_mutated:
                original_hash = None
                prios = {}
                target_state = "downloading"
                
                # Retrieve original_hash, priorities, and state from the comment field
                parts = torrent.comment.split("|")
                for part in parts:
                    if part.startswith("qbitdebrid_original_hash:"):
                        original_hash = part.split(":")[1].strip()
                    elif part.startswith("prios:"):
                        prios_str = part.split("prios:")[1].strip()
                        if prios_str:
                            try:
                                prios = {int(p.split("=")[0]): int(p.split("=")[1]) for p in prios_str.split(",")}
                            except Exception as e:
                                logger.error("failed_to_parse_priorities", error=str(e))
                    elif part.startswith("state:"):
                        target_state = part.split(":")[1].strip()
                    
                # Backward compatibility: Check tags if not in comment (for older mutated torrents)
                if not original_hash:
                    for tag in torrent.tags.split(","):
                        if tag.strip().startswith("original_hash:"):
                            original_hash = tag.strip().split(":")[1]
                            break
                        
                if not original_hash:
                    logger.error("mutated_torrent_missing_original_hash", name=torrent.name)
                    # Track it so we don't endlessly spam the logs trying to process a broken torrent
                    self._known_torrents[torrent.hash] = torrent
                    self.qbit_controller.track_torrent(torrent.hash)
                    return
                    
                torrent.info_hash = original_hash
                logger.debug("detected_mutated_torrent", name=torrent.name, original_hash=original_hash)
                
                # Restore original file selection/priorities if they were saved
                if prios:
                    await self.qbit_controller.set_file_priority(torrent.hash, prios)
                    logger.debug("restored_file_priorities", name=torrent.name)
                    
                # Apply isolation protocol (which enables sequential download and removes trackers)
                await self._apply_isolation_protocol(torrent)
                
            else:
                # PATCH: stop the torrent at once so qBittorrent does not talk to
                # peers/trackers with the real IP while TorBox prepares the files.
                # The original code only claimed to do this.
                was_paused = await self.qbit_controller.stop_torrent(torrent.hash)
                # A new torrent with nothing downloaded was stopped by qBittorrent itself
                # (for example stop condition "Metadata received"), not by the user.
                # Start its TorBox replacement so it does not sit there stopped.
                if was_paused and torrent.progress == 0:
                    was_paused = False
                logger.info("queuing_raw_torrent_for_background_mutation", name=torrent.name)
                asyncio.create_task(self._wait_and_mutate_task(torrent, was_paused))
                
        except Exception as e:
            logger.error("process_torrent_error", name=torrent.name, error=str(e))

        # Always add to known torrents so the daemon doesn't poll it again immediately
        self._known_torrents[torrent.hash] = torrent
        self.qbit_controller.track_torrent(torrent.hash)

    # ---------- direct-download mode ----------

    async def _wait_for_check(self, torrent_hash: str, max_seconds: int = 4 * 3600) -> float:
        """Waits until qBittorrent finished checking the files; returns progress (0-1)."""
        await asyncio.sleep(2)
        waited = 0
        while waited < max_seconds:
            p = await self.qbit_controller.get_paths(torrent_hash)
            if p is None:
                return 0.0
            if "check" not in p["state"].lower() and "queued" not in p["state"].lower() and p["state"] != "metaDL":
                return p["progress"]
            await asyncio.sleep(3)
            waited += 3
        return 0.0

    async def _direct_back_to_normal(self, torrent: TorrentInfo) -> None:
        """Ends a direct download and lets qBittorrent continue it as a normal torrent."""
        await self.qbit_controller.remove_tags(torrent.hash, "tb-downloading")
        await self.qbit_controller.recheck(torrent.hash)
        await self._wait_for_check(torrent.hash)
        await self.qbit_controller.start_torrent(torrent.hash)
        if self.direct is not None:
            self.direct.clear_state(torrent.info_hash or torrent.hash)
        logger.info("direct_download_cancelled_back_to_normal", name=torrent.name)

    async def _run_direct(self, torrent: TorrentInfo) -> bool:
        """Returns True if the torrent was handled (finished or cancelled), False to fall back."""
        paths = await self.qbit_controller.get_paths(torrent.hash)
        if not paths:
            return False
        use_temp = bool(paths["download_path"]) and paths["progress"] < 1
        host_base = paths["download_path"] if use_temp else paths["save_path"]
        base = map_host_path(host_base, self.host_downloads_dir, self.downloads_mount)
        if not base or not os.path.isdir(self.downloads_mount):
            logger.warning("direct_unavailable_folder_not_mounted", name=torrent.name, folder=host_base,
                           host_downloads_dir=self.host_downloads_dir or "(not set)")
            return False

        qfiles = await self.qbit_controller.get_torrent_files(torrent.hash)
        ext = await self.qbit_controller.incomplete_ext_enabled()
        files: list[DirectFile] = []
        for f in qfiles:
            if f.priority == 0:
                continue                      # unchecked in qBittorrent: skip
            rel = f.name[:-4] if f.name.endswith(".!qB") else f.name
            plain = os.path.join(base, rel)
            with_ext = plain + ".!qB"
            if os.path.exists(with_ext):
                disk = with_ext
            elif os.path.exists(plain):
                disk = plain
            else:
                disk = with_ext if ext else plain
            files.append(DirectFile(index=f.index, rel_name=rel, size=f.size, disk_path=disk))
        if not files:
            return False

        info_hash = torrent.info_hash or torrent.hash
        cancel = asyncio.Event()
        self._direct_cancel[torrent.hash] = cancel
        await self.qbit_controller.add_tags(torrent.hash, "tb-downloading")
        try:
            for round_no in range(12):
                ok = await self.direct.download(info_hash, torrent.name, files, cancel)
                st = self.direct.status.get(info_hash)
                if ok or cancel.is_set() or not (st and st.network_error):
                    break
                # TorBox's server refused or timed out. Web seeds use the same server, so a
                # fallback would not help: keep the torrent stopped and try again later.
                wait = min(600.0, self.direct_retry_base * (round_no + 1))
                st.phase, st.error = "waiting", f"TorBox unreachable, retry in {int(wait)}s"
                logger.warning("direct_torbox_unreachable_waiting", name=torrent.name, seconds=wait)
                deadline = time.time() + wait
                while not cancel.is_set() and time.time() < deadline:
                    await asyncio.sleep(min(1.0, max(0.0, deadline - time.time())))
        finally:
            self._direct_cancel.pop(torrent.hash, None)

        if cancel.is_set():
            await self._direct_back_to_normal(torrent)
            return True
        st = self.direct.status.get(info_hash)
        if not ok:
            await self.qbit_controller.remove_tags(torrent.hash, "tb-downloading")
            await self.qbit_controller.add_tags(torrent.hash, "tb-failed")
            return False

        if st:
            st.phase = "checking"
        await self.qbit_controller.recheck(torrent.hash)
        progress = await self._wait_for_check(torrent.hash)
        await self.qbit_controller.remove_tags(torrent.hash, "tb-downloading")
        # Judge by the selected files only: unchecked files keep the torrent below 100%.
        after = {f.index: f for f in await self.qbit_controller.get_torrent_files(torrent.hash)}
        selected_ok = all(after.get(f.index) is not None and after[f.index].progress >= 0.9999 for f in files)
        if selected_ok:
            await self.qbit_controller.add_tags(torrent.hash, "tb-done")
            self.direct.clear_state(info_hash)
            if st:
                st.phase = "done"
            logger.info("direct_download_verified", name=torrent.name, progress=round(progress * 100, 1))
            return True
        if st:
            st.phase, st.error = "failed", f"qBittorrent check: {round(progress * 100, 1)}%"
        await self.qbit_controller.add_tags(torrent.hash, "tb-failed")
        logger.error("direct_check_incomplete", name=torrent.name, progress=progress)
        return False

    # ---------- change a TorBox torrent back to a normal torrent ----------

    @staticmethod
    def _original_hash_from_comment(comment: str) -> Optional[str]:
        for part in (comment or "").split("|"):
            if part.startswith("qbitdebrid_original_hash:"):
                return part.split(":", 1)[1].strip().lower() or None
        return None

    def _original_path(self, info_hash: str) -> Optional[str]:
        if not self.originals_dir or not info_hash:
            return None
        safe = "".join(c for c in info_hash.lower() if c in "0123456789abcdef")
        return os.path.join(self.originals_dir, f"{safe}.torrent") if safe else None

    def _save_original(self, info_hash: str, torrent_data: bytes) -> None:
        path = self._original_path(info_hash)
        if not path:
            return
        try:
            os.makedirs(self.originals_dir, exist_ok=True)
            with open(path, "wb") as f:
                f.write(torrent_data)
        except Exception as e:
            logger.warning("original_torrent_not_saved", error=str(e))

    @staticmethod
    def _rebuild_original(mutated_data: bytes, original_hash: str) -> Optional[bytes]:
        """Undo our changes to the info dict (source, private) and keep the result
        only if its SHA-1 equals the original info hash. Trackers cannot be restored."""
        try:
            info = dict(bencode.decode(mutated_data)[b"info"])
        except Exception:
            return None
        info.pop(b"source", None)
        for keep_private in (False, True):
            candidate = dict(info)
            if not keep_private:
                candidate.pop(b"private", None)
            if hashlib.sha1(bencode.encode(candidate)).hexdigest() == original_hash:
                return bencode.encode({b"info": candidate})
        return None

    async def _revert_to_normal(self, torrent: TorrentInfo) -> None:
        name = torrent.name
        try:
            original_hash = self._original_hash_from_comment(torrent.comment)
            if not original_hash:
                logger.error("revert_missing_original_hash", name=name)
                return

            # 1. Saved copy of the original (has its trackers), 2. rebuilt copy, 3. magnet.
            data, source = None, None
            path = self._original_path(original_hash)
            if path and os.path.exists(path):
                with open(path, "rb") as f:
                    data, source = f.read(), "saved_original"
            if data is None:
                current = await self.qbit_controller.export_torrent(torrent.hash)
                if current:
                    data = self._rebuild_original(current, original_hash)
                    source = "rebuilt_without_trackers" if data else None
            magnet = f"magnet:?xt=urn:btih:{original_hash}"

            files = await self.qbit_controller.get_torrent_files(torrent.hash)
            prios = {f.index: f.priority for f in files if f.priority != 1}

            if not await self.qbit_controller.delete_torrent(torrent.hash, delete_files=False):
                logger.error("revert_remove_failed", name=name)
                return

            if data is not None:
                added = await self.qbit_controller.add_raw_torrent(
                    data, save_path=torrent.save_path, tags=torrent.tags, is_paused=False)
            else:
                source = "magnet"
                added = await self.qbit_controller.add_magnet(
                    magnet, save_path=torrent.save_path, tags=torrent.tags)

            if not added:
                # Files are kept. Tell the user exactly what to add back by hand.
                logger.error("revert_add_failed_add_this_magnet_by_hand", name=name, magnet=magnet)
                return

            if prios and data is not None:
                for _ in range(10):
                    await asyncio.sleep(1)
                    if await self.qbit_controller.set_file_priority(original_hash, prios):
                        break

            # The original hash was marked as handled before the swap. Forget it, so the
            # tags control it again: remove the keep tag and it goes back to TorBox.
            self.qbit_controller._tracked_hashes.discard(original_hash)
            self._known_torrents.pop(original_hash, None)
            logger.info("reverted_to_normal_torrent", name=name, source=source)
        except Exception as e:
            logger.error("revert_error", name=name, error=str(e))
        finally:
            self._reverting.discard(torrent.hash)

    async def _wait_and_mutate_task(self, torrent: TorrentInfo, was_paused: bool = False) -> None:
        """Background task to wait for TorBox, capture current state, and mutate seamlessly."""
        try:
            # 1. Export raw .torrent file first so we can upload it to TorBox
            torrent_data = await self.qbit_controller.export_torrent(torrent.hash)
            if not torrent_data:
                logger.error("failed_to_export_torrent_for_torbox", name=torrent.name)
                return

            # Opt-out mode never sends private-tracker torrents to TorBox unless the
            # user tagged them explicitly. Debrid use breaks most private trackers' rules.
            if self.process_mode == "opt-out" and self.process_tag not in self._tags(torrent):
                try:
                    is_private = int(bencode.decode(torrent_data)[b"info"].get(b"private", 0)) == 1
                except Exception:
                    is_private = False
                if is_private:
                    logger.info("skipping_private_torrent", name=torrent.name)
                    if not was_paused:
                        await self.qbit_controller.start_torrent(torrent.hash)
                    return

            self._save_original(torrent.info_hash, torrent_data)
                
            # 2. Add to TorBox dashboard by uploading the raw .torrent
            success = await self.torbox_client.create_torrent(torrent.info_hash, torrent_data)
            if not success:
                logger.error("torbox_create_torrent_failed_aborting_mutation", name=torrent.name)
                return

            # 3. Wait for TorBox dashboard sync before mutating
            sync_info = await self.torbox_client.wait_for_dashboard_sync(torrent.info_hash)
            if sync_info is None:
                # The torrent stays stopped, so nothing leaks while we wait for a retry.
                logger.error("dashboard_sync_timeout_will_retry_later", name=torrent.name)
                # Remove from known_torrents so the daemon natively retries processing this on the next cycle
                self._known_torrents.pop(torrent.hash, None)
                self.qbit_controller._tracked_hashes.discard(torrent.hash)
                return

            # 3b. Direct mode: download the files ourselves. Falls back to web seeds on failure.
            if self.direct is not None:
                if await self._run_direct(torrent):
                    return
                logger.warning("direct_failed_falling_back_to_webseed", name=torrent.name)

            # 4. Capture current state and priorities before mutation
            current_torrents = await self.qbit_controller.get_torrents()
            latest_torrent = next((t for t in current_torrents if t.hash == torrent.hash), None)
            
            if not latest_torrent:
                logger.warning("torrent_deleted_while_waiting_for_torbox", name=torrent.name)
                return
                
            # PATCH: the torrent is now always stopped by us, so its live state says
            # nothing about the user's intent. Use the state captured before we stopped it.
            is_checking = False

            files = await self.qbit_controller.get_torrent_files(latest_torrent.hash)
            prios_str = ",".join(f"{f.index}={f.priority}" for f in files if f.priority != 1)

            # 5. Mutate the already exported torrent_data
            decoded = bencode.decode(torrent_data)
            
            # Make it private to explicitly disable DHT/PEX/LSD
            decoded[b"info"][b"private"] = 1
            decoded[b"info"][b"source"] = f"qbitdebrid_{latest_torrent.hash}".encode("utf-8")
            # PATCH: drop every tracker from the new .torrent. The original kept them,
            # so the swapped torrent announced the real IP before trackers were removed.
            for key in (b"announce", b"announce-list", b"nodes", b"httpseeds"):
                decoded.pop(key, None)
            decoded[b"url-list"] = [u.encode("utf-8") for u in self._web_seed_urls(latest_torrent.hash)]
            
            # Store the original hash, priorities, and play/pause state securely in the torrent comment
            comment_str = f"qbitdebrid_original_hash:{latest_torrent.info_hash}"
            if prios_str:
                comment_str += f"|prios:{prios_str}"
                
            if was_paused:
                state_str = "paused"
            elif is_checking:
                state_str = "checking"
            else:
                state_str = "downloading"
                
            comment_str += f"|state:{state_str}"
            
            decoded[b"comment"] = comment_str.encode("utf-8")
            encoded_data = bencode.encode(decoded)
            
            # 6. Swap torrents without modifying tags
            success = await self.qbit_controller.add_raw_torrent(
                encoded_data, 
                save_path=latest_torrent.save_path, 
                tags=latest_torrent.tags,
                is_paused=False,
                stop_condition="FilesChecked" if was_paused else None
            )
            
            if success:
                # Only delete the original torrent after successfully adding the TorBox mirror!
                await self.qbit_controller.delete_torrent(latest_torrent.hash)
                logger.info("raw_torrent_mutated_and_replaced", name=latest_torrent.name)
                
        except Exception as e:
            logger.error("background_mutate_error", name=torrent.name, error=str(e))

    async def _apply_isolation_protocol(self, torrent: TorrentInfo) -> None:
        logger.debug("applying_isolation_protocol", name=torrent.name)

        try:
            # Enforce sequential download for HTTP stream optimization
            await self.qbit_controller.set_sequential_download(
                torrent.hash, enabled=True
            )
            
            # Remove trackers to force pure Web Seed mode
            await self.qbit_controller.remove_trackers(torrent.hash)
            
            # PATCH: one connection per web seed URL (the original allowed exactly 1).
            await self.qbit_controller.set_max_connections(
                torrent.hash, max_connections=self.web_seeds
            )
            # Torrents swapped by an older version have one web seed: add the others.
            if self.web_seeds > 1 and torrent.info_hash:
                await self.qbit_controller.add_web_seeds(torrent.hash, self._web_seed_urls(torrent.info_hash))

            torrent.isolation_applied = True
            logger.info("isolation_applied", name=torrent.name)

        except Exception as e:
            logger.error("apply_isolation_error", name=torrent.name, error=str(e))
