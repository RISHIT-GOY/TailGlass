"""Two-file crash-safe journaling: immutable manifest + tiny ~300B rolling checkpoint."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Any

from .win_fs import atomic_write_json, get_disk_space, read_json

JOURNAL_VERSION = 1
MANIFEST_SUFFIX = ".tailglass.manifest.json"
STATE_SUFFIX = ".tailglass.state.json"


def _app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = Path(base) / "TailGlass"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sessions_index_path() -> Path:
    return _app_data_dir() / "sessions.json"


def journal_paths_for(primary_archive: str, dest_dir: str, est_manifest_bytes: int = 0) -> tuple[Path, Path]:
    """
    Place sidecar manifest & checkpoint beside the archive when space permits,
    otherwise fall back cleanly to dest_dir (or app data dir if dest is tight).
    """
    p = Path(primary_archive).resolve()
    sidecar_manifest = Path(str(p) + MANIFEST_SUFFIX)
    sidecar_state = Path(str(p) + STATE_SUFFIX)

    if sidecar_manifest.is_file() or sidecar_state.is_file():
        return sidecar_manifest, sidecar_state

    # Check if source folder has headroom for the journal + safety margin
    src_free = get_disk_space(p.parent)["free"]
    needed = max(4 * 1024 * 1024, est_manifest_bytes * 2)
    if src_free >= needed:
        return sidecar_manifest, sidecar_state

    digest = hashlib.sha256(os.path.normcase(str(p)).encode("utf-8")).hexdigest()[:12]
    dest_path = Path(dest_dir).resolve()
    dest_free = get_disk_space(dest_path)["free"]
    if dest_free >= needed:
        return (
            dest_path / f".tailglass-{digest}.manifest.json",
            dest_path / f".tailglass-{digest}.state.json",
        )

    app_dir = _app_data_dir() / "journals"
    app_dir.mkdir(parents=True, exist_ok=True)
    return (
        app_dir / f"{digest}.manifest.json",
        app_dir / f"{digest}.state.json",
    )


def find_existing_session(archive_path: str) -> tuple[dict[str, Any], dict[str, Any], Path, Path] | None:
    """Locate an existing resumable session for a dropped archive (or state file)."""
    p = Path(archive_path).resolve()

    # User directly dropped a .tailglass.state.json or .tailglass.manifest.json
    if p.name.endswith(STATE_SUFFIX):
        state_path = p
        if not state_path.is_file():
            return None
        state = read_json(state_path)
        manifest_path = Path(state["manifest_path"])
        if manifest_path.is_file():
            return read_json(manifest_path), state, manifest_path, state_path
        return None

    if p.name.endswith(MANIFEST_SUFFIX):
        manifest_path = p
        state_path = Path(str(p).removesuffix(MANIFEST_SUFFIX) + STATE_SUFFIX)
        if manifest_path.is_file() and state_path.is_file():
            return read_json(manifest_path), read_json(state_path), manifest_path, state_path
        return None

    # Check sidecar beside archive
    sidecar_manifest = Path(str(p) + MANIFEST_SUFFIX)
    sidecar_state = Path(str(p) + STATE_SUFFIX)
    if sidecar_manifest.is_file() and sidecar_state.is_file():
        return read_json(sidecar_manifest), read_json(sidecar_state), sidecar_manifest, sidecar_state

    # Check registered fallback sessions
    for rec in load_registered_sessions():
        if os.path.normcase(rec.get("primary_archive", "")) == os.path.normcase(str(p)):
            mp = Path(rec["manifest_path"])
            sp = Path(rec["state_path"])
            if mp.is_file() and sp.is_file():
                return read_json(mp), read_json(sp), mp, sp

    return None


def load_registered_sessions() -> list[dict[str, Any]]:
    idx_path = _sessions_index_path()
    if not idx_path.is_file():
        return []
    try:
        data = read_json(idx_path)
        sessions = data.get("sessions", [])
        # Filter out stale entries whose files no longer exist
        alive = [
            s for s in sessions
            if os.path.isfile(s.get("manifest_path", "")) and os.path.isfile(s.get("state_path", ""))
        ]
        if len(alive) != len(sessions):
            atomic_write_json(idx_path, {"sessions": alive})
        return alive
    except Exception:
        return []


def register_session(
    primary_archive: str,
    dest_dir: str,
    fmt: str,
    manifest_path: Path,
    state_path: Path,
    total_size: int,
    total_entries: int,
) -> None:
    sessions = [
        s for s in load_registered_sessions()
        if os.path.normcase(s.get("state_path", "")) != os.path.normcase(str(state_path))
    ]
    sessions.insert(0, {
        "primary_archive": str(primary_archive),
        "archive_name": Path(primary_archive).name,
        "dest_dir": str(dest_dir),
        "format": fmt,
        "manifest_path": str(manifest_path),
        "state_path": str(state_path),
        "total_size": total_size,
        "total_entries": total_entries,
        "updated_at": time.time(),
    })
    atomic_write_json(_sessions_index_path(), {"sessions": sessions[:20]})


def unregister_session(state_path: Path) -> None:
    sessions = [
        s for s in load_registered_sessions()
        if os.path.normcase(s.get("state_path", "")) != os.path.normcase(str(state_path))
    ]
    atomic_write_json(_sessions_index_path(), {"sessions": sessions})


def save_manifest_and_initial_state(
    manifest_path: Path,
    state_path: Path,
    manifest: dict[str, Any],
    initial_truncated_to: int,
) -> dict[str, Any]:
    manifest["version"] = JOURNAL_VERSION
    atomic_write_json(manifest_path, manifest)

    state = {
        "version": JOURNAL_VERSION,
        "manifest_path": str(manifest_path),
        "primary_archive": manifest["primary_archive"],
        "next_index": 0,
        "truncated_to": int(initial_truncated_to),
        "extracted_files": 0,
        "extracted_bytes": 0,
        "freed_bytes": 0,
        "volumes_deleted": 0,
        "elapsed_sec": 0.0,
        "status": "running",
        "updated_at": time.time(),
    }
    atomic_write_json(state_path, state)
    register_session(
        manifest["primary_archive"],
        manifest["dest_dir"],
        manifest["format"],
        manifest_path,
        state_path,
        manifest["original_total_size"],
        len(manifest["entries"]),
    )
    return state


def save_checkpoint(state_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = time.time()
    atomic_write_json(state_path, state)


def delete_journal(manifest_path: Path, state_path: Path) -> None:
    for p in (manifest_path, state_path):
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass
    unregister_session(state_path)
