"""Background extraction worker with adaptive batch tail truncation, pause/resume, and ZIP rebuild."""

from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from .archive_io import VirtualArchiveFile, detect_archive_volumes
from .journal import (
    delete_journal,
    find_existing_session,
    journal_paths_for,
    save_checkpoint,
    save_manifest_and_initial_state,
)
from .tar_engine import extract_tar_entry, parse_tar_directory
from .win_fs import format_bytes, get_disk_space, same_volume
from .zip_engine import PausedSignal, extract_zip_entry, parse_zip_directory, rebuild_valid_zip

BATCH_FREED_THRESHOLD = 16 * 1024 * 1024  # 16 MB
BATCH_FILE_THRESHOLD = 64
IMMEDIATE_TRUNCATE_ENTRY_SIZE = 8 * 1024 * 1024  # 8 MB


class ExtractionWorker:
    """Thread-safe controller driving reverse-tail truncation extraction sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pause_event = threading.Event()
        self._logs: deque[dict[str, Any]] = deque(maxlen=120)
        self._state: dict[str, Any] = self._idle_snapshot()

    def _idle_snapshot(self) -> dict[str, Any]:
        return {
            "phase": "idle",  # idle | preparing | running | pausing | paused | rebuilding | completed | error
            "archive_name": "",
            "primary_archive": "",
            "dest_dir": "",
            "format": "",
            "progress_pct": 0.0,
            "current_file": "",
            "extracted_files": 0,
            "total_files": 0,
            "extracted_bytes": 0,
            "total_uncompressed": 0,
            "original_archive_size": 0,
            "archive_remaining_bytes": 0,
            "freed_bytes": 0,
            "volumes_deleted": 0,
            "volume_count": 0,
            "speed_bps": 0.0,
            "eta_sec": None,
            "elapsed_sec": 0.0,
            "dest_free_bytes": 0,
            "can_rebuild_zip": False,
            "error": "",
            "message": "",
            "manifest_path": "",
            "state_path": "",
            "logs": [],
        }

    def _log(self, level: str, text: str) -> None:
        with self._lock:
            self._logs.append({
                "ts": time.strftime("%H:%M:%S"),
                "level": level,
                "text": text,
            })

    def _update(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap["logs"] = list(self._logs)
            return snap

    def is_busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(
        self,
        archive_path: str,
        dest_dir: str | None = None,
        safety_buffer: int = 1024 * 1024 * 1024,
        allow_tight: bool = False,
    ) -> dict[str, Any]:
        if self.is_busy():
            return {"ok": False, "error": "An extraction is already running."}

        self._pause_event.clear()
        with self._lock:
            self._logs.clear()
            self._state = self._idle_snapshot()
            self._state["phase"] = "preparing"
            self._state["primary_archive"] = str(Path(archive_path).resolve())
            self._state["archive_name"] = Path(archive_path).name

        self._thread = threading.Thread(
            target=self._run,
            args=(str(Path(archive_path).resolve()), dest_dir, int(safety_buffer), bool(allow_tight)),
            daemon=True,
        )
        self._thread.start()
        return {"ok": True}

    def pause(self) -> dict[str, Any]:
        if not self.is_busy():
            return {"ok": False, "error": "No extraction is currently running."}
        self._pause_event.set()
        self._update(phase="pausing", message="Finishing safe boundary & flushing journal...")
        self._log("info", "Pause requested — stopping at safe checkpoint.")
        return {"ok": True}

    def rebuild_zip(self, archive_path: str) -> dict[str, Any]:
        if self.is_busy():
            return {"ok": False, "error": "Pause extraction first before rebuilding the ZIP."}
        existing = find_existing_session(str(Path(archive_path).resolve()))
        if existing is None:
            return {"ok": False, "error": "No paused session found for this archive."}
        manifest, state, manifest_path, state_path = existing
        if manifest["format"] != "zip":
            return {"ok": False, "error": "Archive rebuild is only supported for ZIP sessions."}

        self._update(phase="rebuilding", message="Rebuilding standalone ZIP Central Directory...")
        self._log("info", "Rebuilding standalone ZIP from remaining unextracted entries...")
        try:
            with VirtualArchiveFile.from_manifest_volumes(
                manifest["volumes"], writable=True, clear_ro=True
            ) as vfile:
                res = rebuild_valid_zip(vfile, manifest, state)
            delete_journal(manifest_path, state_path)
            msg = (
                f"Rebuilt valid standalone ZIP with {res['rebuilt_entries']} remaining entries "
                f"({format_bytes(res['final_size'])})."
            )
            self._log("ok", msg)
            self._update(
                phase="idle",
                can_rebuild_zip=False,
                archive_remaining_bytes=res["final_size"],
                message=msg,
                error="",
            )
            return {"ok": True, **res, "message": msg}
        except Exception as exc:
            err = f"Could not rebuild ZIP: {exc}"
            self._log("err", err)
            self._update(phase="paused", error=err, message=err)
            return {"ok": False, "error": err}

    def _run(
        self,
        archive_path: str,
        dest_dir: str | None,
        safety_buffer: int,
        allow_tight: bool,
    ) -> None:
        vfile: VirtualArchiveFile | None = None
        manifest_path: Path | None = None
        state_path: Path | None = None
        manifest: dict[str, Any] | None = None
        state: dict[str, Any] | None = None

        try:
            existing = find_existing_session(archive_path)
            if existing is not None:
                manifest, state, manifest_path, state_path = existing
                primary = manifest["primary_archive"]
                dest = manifest["dest_dir"]
                self._log("info", f"Resuming {Path(primary).name} from entry #{state['next_index'] + 1}.")
                vfile = VirtualArchiveFile.from_manifest_volumes(
                    manifest["volumes"], writable=True, clear_ro=True
                )
            else:
                fmt, volumes, primary = detect_archive_volumes(archive_path)
                if not dest_dir:
                    name = Path(primary).name
                    if name.lower().endswith((".zip", ".tar")):
                        dest = str(Path(primary).parent / name[:-4])
                    else:
                        dest = str(Path(primary).parent / f"{Path(primary).stem}_extracted")
                else:
                    dest = str(Path(dest_dir).resolve())

                self._log("info", f"Indexing {Path(primary).name} ({fmt.upper()}, {len(volumes)} vol)...")
                with VirtualArchiveFile(volumes, writable=False) as ro_vfile:
                    if fmt == "zip":
                        parsed = parse_zip_directory(ro_vfile, dest_dir=dest)
                    else:
                        parsed = parse_tar_directory(ro_vfile, dest_dir=dest)

                est_manifest = max(4096, len(parsed["entries"]) * 320)
                manifest_path, state_path = journal_paths_for(primary, dest, est_manifest)

                total_size = sum(v.original_size for v in volumes)
                manifest = {
                    "format": fmt,
                    "is_zip64": bool(parsed.get("is_zip64", False)),
                    "primary_archive": primary,
                    "dest_dir": dest,
                    "safety_buffer": safety_buffer,
                    "volumes": [{"path": v.path, "start": v.start, "size": v.original_size} for v in volumes],
                    "original_total_size": total_size,
                    "cd_offset": int(parsed["cd_offset"]),
                    "archive_comment_b64": parsed.get("archive_comment_b64", ""),
                    "methods_used": parsed.get("methods_used", {}),
                    "entries": parsed["entries"],
                }

                # Write immutable manifest + initial checkpoint BEFORE touching a single byte!
                state = save_manifest_and_initial_state(
                    manifest_path, state_path, manifest, initial_truncated_to=total_size
                )
                self._log("ok", f"Journal saved ({len(manifest['entries'])} entries sorted tail-first).")

                vfile = VirtualArchiveFile.from_manifest_volumes(
                    manifest["volumes"], writable=True, clear_ro=True
                )

                # Reclaim Central Directory / trailing zero padding immediately on start!
                cd_offset = int(manifest["cd_offset"])
                if cd_offset < total_size:
                    tr = vfile.truncate(cd_offset)
                    state["truncated_to"] = cd_offset
                    state["freed_bytes"] += tr["bytes_freed"]
                    state["volumes_deleted"] += len(tr["volumes_deleted"])
                    save_checkpoint(state_path, state)
                    if tr["bytes_freed"] > 0:
                        self._log("ok", f"Trimmed trailing directory: freed {format_bytes(tr['bytes_freed'])}.")

            Path(dest).mkdir(parents=True, exist_ok=True)
            entries = manifest["entries"]
            total_entries = len(entries)
            total_uncomp = sum(int(e["uncompressed_size"]) for e in entries)
            orig_size = int(manifest["original_total_size"])
            is_same_vol = same_volume(primary, dest)
            fmt = manifest["format"]
            extractor = extract_zip_entry if fmt == "zip" else extract_tar_entry
            base_elapsed = float(state.get("elapsed_sec", 0.0))
            run_start = time.monotonic()
            last_ui_tick = 0.0

            # Track rolling throughput (EMA)
            window_bytes = 0
            window_start = run_start
            speed_ema = 0.0
            live_extracted_bytes = int(state["extracted_bytes"])

            # If resuming after a crash where checkpoint advanced past truncation, catch up immediately
            next_idx = int(state["next_index"])
            if next_idx > 0 and next_idx <= total_entries:
                safe_target = int(entries[next_idx - 1]["header_offset"])
                if safe_target < int(state["truncated_to"]):
                    tr = vfile.truncate(safe_target)
                    state["truncated_to"] = safe_target
                    state["freed_bytes"] += tr["bytes_freed"]
                    state["volumes_deleted"] += len(tr["volumes_deleted"])
                    save_checkpoint(state_path, state)
                    self._log("info", f"Recovered tail truncation: freed {format_bytes(tr['bytes_freed'])}.")

            self._update(
                phase="running",
                archive_name=Path(primary).name,
                primary_archive=primary,
                dest_dir=dest,
                format=fmt,
                total_files=total_entries,
                total_uncompressed=total_uncomp,
                original_archive_size=orig_size,
                volume_count=len(manifest["volumes"]),
                archive_remaining_bytes=vfile.current_physical_size(),
                extracted_files=int(state["extracted_files"]),
                extracted_bytes=live_extracted_bytes,
                freed_bytes=int(state["freed_bytes"]),
                volumes_deleted=int(state["volumes_deleted"]),
                manifest_path=str(manifest_path),
                state_path=str(state_path),
                can_rebuild_zip=(fmt == "zip"),
                message="Extracting from tail & reclaiming disk space...",
            )

            def push_ui(current_name: str, force: bool = False) -> None:
                nonlocal last_ui_tick, window_bytes, window_start, speed_ema
                now = time.monotonic()
                if not force and (now - last_ui_tick) < 0.08:
                    return
                dt_win = now - window_start
                if dt_win >= 0.45:
                    inst = window_bytes / dt_win
                    speed_ema = inst if speed_ema == 0.0 else (0.35 * inst + 0.65 * speed_ema)
                    window_bytes = 0
                    window_start = now
                last_ui_tick = now
                elapsed = base_elapsed + (now - run_start)
                pct = (live_extracted_bytes / total_uncomp * 100.0) if total_uncomp > 0 else (
                    int(state["next_index"]) / max(1, total_entries) * 100.0
                )
                rem_bytes = max(0, total_uncomp - live_extracted_bytes)
                eta = (rem_bytes / speed_ema) if speed_ema > 1024 else None
                self._update(
                    progress_pct=round(min(100.0, pct), 2),
                    current_file=current_name,
                    extracted_files=int(state["extracted_files"]),
                    extracted_bytes=live_extracted_bytes,
                    archive_remaining_bytes=vfile.current_physical_size() if vfile else 0,
                    freed_bytes=int(state["freed_bytes"]),
                    volumes_deleted=int(state["volumes_deleted"]),
                    speed_bps=speed_ema,
                    eta_sec=eta,
                    elapsed_sec=elapsed,
                    dest_free_bytes=get_disk_space(dest)["free"],
                )

            def on_bytes(n_bytes: int) -> None:
                nonlocal live_extracted_bytes, window_bytes
                live_extracted_bytes += n_bytes
                window_bytes += n_bytes
                push_ui(current_entry_name)

            pending_count = 0
            pending_freed = 0
            pending_tail = int(state["truncated_to"])
            current_entry_name = ""

            def flush_tail_batch(force_log: bool = False) -> None:
                nonlocal pending_count, pending_freed
                if pending_tail < int(state["truncated_to"]):
                    # ALWAYS fsync checkpoint BEFORE shrinking the archive tail!
                    state["elapsed_sec"] = base_elapsed + (time.monotonic() - run_start)
                    state["status"] = "running"
                    save_checkpoint(state_path, state)

                    tr = vfile.truncate(pending_tail)
                    state["truncated_to"] = pending_tail
                    state["freed_bytes"] += tr["bytes_freed"]
                    state["volumes_deleted"] += len(tr["volumes_deleted"])
                    save_checkpoint(state_path, state)

                    for vp in tr["volumes_deleted"]:
                        self._log("ok", f"Deleted consumed volume {Path(vp).name}.")
                    if force_log and tr["bytes_freed"] >= 64 * 1024 * 1024:
                        self._log("info", f"Truncated tail: freed {format_bytes(tr['bytes_freed'])}.")
                elif pending_count > 0:
                    state["elapsed_sec"] = base_elapsed + (time.monotonic() - run_start)
                    save_checkpoint(state_path, state)

                pending_count = 0
                pending_freed = 0

            def should_pause() -> bool:
                return self._pause_event.is_set()

            while next_idx < total_entries:
                if self._pause_event.is_set():
                    flush_tail_batch()
                    state["status"] = "paused"
                    save_checkpoint(state_path, state)
                    push_ui("", force=True)
                    self._update(
                        phase="paused",
                        can_rebuild_zip=(fmt == "zip"),
                        message="Paused safely at verified checkpoint.",
                    )
                    self._log("info", "Extraction paused safely.")
                    return

                entry = entries[next_idx]
                current_entry_name = entry["name"]
                entry_u_size = int(entry["uncompressed_size"])

                # Guardrail: flush tail early if free space approaches safety buffer
                if not allow_tight and is_same_vol and pending_freed > 0:
                    if get_disk_space(dest)["free"] < safety_buffer * 2:
                        flush_tail_batch()

                # Remember exact byte count before extraction in case pause happens mid-file
                entry_bytes_before = live_extracted_bytes
                try:
                    extractor(
                        vfile,
                        entry,
                        dest,
                        current_ceiling=int(state["truncated_to"]),
                        should_pause=should_pause,
                        on_bytes=on_bytes,
                    )
                except PausedSignal:
                    # Roll back in-memory live byte counter for aborted partial file
                    live_extracted_bytes = entry_bytes_before
                    flush_tail_batch()
                    state["status"] = "paused"
                    save_checkpoint(state_path, state)
                    push_ui("", force=True)
                    self._update(
                        phase="paused",
                        can_rebuild_zip=(fmt == "zip"),
                        message="Paused mid-file cleanly — partial file discarded, archive intact.",
                    )
                    self._log("info", f"Paused mid-entry on {current_entry_name}; nothing lost.")
                    return

                # Entry is fully written, verified (CRC32/size), flushed, and moved into place!
                next_idx += 1
                state["next_index"] = next_idx
                state["extracted_files"] = int(state["extracted_files"]) + (0 if entry.get("is_dir") else 1)
                state["extracted_bytes"] = int(state["extracted_bytes"]) + entry_u_size
                live_extracted_bytes = int(state["extracted_bytes"])

                new_tail = int(entry["header_offset"])
                pending_freed += max(0, pending_tail - new_tail)
                pending_tail = min(pending_tail, new_tail)
                pending_count += 1

                need_flush = (
                    pending_freed >= BATCH_FREED_THRESHOLD
                    or pending_count >= BATCH_FILE_THRESHOLD
                    or entry_u_size >= IMMEDIATE_TRUNCATE_ENTRY_SIZE
                    or next_idx == total_entries
                )
                if need_flush:
                    flush_tail_batch(force_log=(entry_u_size >= 256 * 1024 * 1024))
                    push_ui(current_entry_name, force=True)
                else:
                    push_ui(current_entry_name)

            # All entries extracted & verified — remove remaining stub/empty archive files!
            final_tr = vfile.truncate(0)
            state["truncated_to"] = 0
            state["freed_bytes"] += final_tr["bytes_freed"]
            state["volumes_deleted"] += len(final_tr["volumes_deleted"])
            vfile.close()
            vfile = None
            delete_journal(manifest_path, state_path)

            elapsed_final = base_elapsed + (time.monotonic() - run_start)
            self._log("ok", f"Done! Extracted {state['extracted_files']} files and reclaimed {format_bytes(orig_size)}.")
            self._update(
                phase="completed",
                progress_pct=100.0,
                current_file="",
                extracted_files=int(state["extracted_files"]),
                extracted_bytes=int(state["extracted_bytes"]),
                archive_remaining_bytes=0,
                freed_bytes=orig_size,
                volumes_deleted=int(state["volumes_deleted"]),
                elapsed_sec=elapsed_final,
                eta_sec=0,
                dest_free_bytes=get_disk_space(dest)["free"],
                can_rebuild_zip=False,
                message=f"Complete — reclaimed {format_bytes(orig_size)} with zero leftover archive.",
            )

        except Exception as exc:
            err = str(exc)
            self._log("err", f"Stopped safely: {err}")
            if state is not None and state_path is not None:
                try:
                    state["status"] = "paused"
                    save_checkpoint(state_path, state)
                except Exception:
                    pass
            self._update(
                phase="error",
                error=err,
                message="Stopped safely — archive tail was NOT truncated past unverified entries.",
                can_rebuild_zip=bool(manifest and manifest.get("format") == "zip"),
            )
        finally:
            if vfile is not None:
                vfile.close()
