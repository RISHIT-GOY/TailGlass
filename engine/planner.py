"""Pre-flight reverse-tail space simulator and planner."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .archive_io import ArchiveError, VirtualArchiveFile, detect_archive_volumes
from .journal import find_existing_session
from .tar_engine import parse_tar_directory
from .win_fs import (
    check_file_locked,
    cluster_round,
    get_disk_space,
    is_read_only,
    same_volume,
)
from .zip_engine import parse_zip_directory


def _simulate_curve(
    entries: list[dict[str, Any]],
    initial_tail: int,
    total_size: int,
    cluster_size: int,
    is_same_vol: bool,
    safety_buffer: int,
) -> dict[str, Any]:
    """Simulate exact byte-by-byte peak disk footprint in reverse-tail order."""
    safe_end = initial_tail
    extracted_total = 0
    freed_total = max(0, total_size - initial_tail)
    delta = -freed_total if is_same_vol else 0
    peak_extra = max(0, delta)
    peak_entry_name = ""
    peak_entry_size = 0

    n = len(entries)
    sample_stride = max(1, n // 72)
    curve: list[dict[str, Any]] = [
        {
            "pct": 0.0,
            "archive_bytes": initial_tail,
            "extracted_bytes": 0,
            "net_delta": delta,
        }
    ]

    total_uncomp = sum(int(e["uncompressed_size"]) for e in entries)
    denom = max(1, total_uncomp if total_uncomp > 0 else max(1, n))
    acc_for_pct = 0

    # Batch truncation mimics the worker (flush at >= 16 MB freed, >= 64 files, or entry >= 8 MB)
    pending_count = 0
    pending_tail = safe_end
    pending_freed = 0

    for i, e in enumerate(entries):
        u_raw = int(e["uncompressed_size"])
        u_disk = cluster_round(u_raw, cluster_size) if not e.get("is_dir") else 0
        h_off = int(e["header_offset"])

        extracted_total += u_disk
        acc_for_pct += u_raw if total_uncomp > 0 else 1

        if is_same_vol:
            delta += u_disk
            if delta > peak_extra:
                peak_extra = delta
                peak_entry_name = e["name"]
                peak_entry_size = u_raw
        else:
            if extracted_total > peak_extra:
                peak_extra = extracted_total
                peak_entry_name = e["name"]
                peak_entry_size = u_raw

        pending_count += 1
        pending_freed += max(0, pending_tail - h_off)
        pending_tail = h_off

        should_flush = (
            pending_freed >= 16 * 1024 * 1024
            or pending_count >= 64
            or u_raw >= 8 * 1024 * 1024
            or i == n - 1
        )
        if should_flush:
            step_freed = max(0, safe_end - pending_tail)
            safe_end = pending_tail
            freed_total += step_freed
            if is_same_vol:
                delta -= step_freed
            pending_count = 0
            pending_freed = 0

        if (i + 1) % sample_stride == 0 or i == n - 1:
            curve.append({
                "pct": round(min(100.0, (acc_for_pct / denom) * 100.0), 1),
                "archive_bytes": safe_end,
                "extracted_bytes": extracted_total,
                "net_delta": delta if is_same_vol else extracted_total,
            })

    # Estimate manifest size (~300 bytes/entry)
    est_manifest = max(4096, n * 320)
    required_tailglass = peak_extra + est_manifest + safety_buffer
    standard_required = total_uncomp + safety_buffer
    saved_bytes = max(0, standard_required - required_tailglass) if is_same_vol else max(0, total_size - est_manifest)

    return {
        "total_uncompressed": total_uncomp,
        "peak_extra": peak_extra,
        "peak_entry_name": peak_entry_name,
        "peak_entry_size": peak_entry_size,
        "est_manifest_bytes": est_manifest,
        "required_tailglass": required_tailglass,
        "standard_required": standard_required,
        "saved_bytes": saved_bytes,
        "curve": curve,
    }


def _default_dest_dir(primary_path: str) -> str:
    p = Path(primary_path).resolve()
    name = p.name
    for suffix in (".zip", ".tar"):
        if name.lower().endswith(suffix):
            return str(p.parent / name[: -len(suffix)])
    return str(p.parent / f"{p.stem}_extracted")


def build_plan(
    archive_path: str,
    dest_dir: str | None = None,
    safety_buffer: int = 1024 * 1024 * 1024,
) -> dict[str, Any]:
    """Build complete pre-flight analysis for either a fresh archive or resumable session."""
    archive_path = str(Path(archive_path).resolve())
    safety_buffer = max(64 * 1024 * 1024, int(safety_buffer))

    # 1. Check for resumable session first
    existing = find_existing_session(archive_path)
    if existing is not None:
        manifest, state, manifest_path, state_path = existing
        primary = manifest["primary_archive"]
        dest = manifest["dest_dir"]
        next_idx = int(state["next_index"])
        remaining_entries = manifest["entries"][next_idx:]

        vfile = VirtualArchiveFile.from_manifest_volumes(manifest["volumes"], writable=False)
        try:
            phys_size = vfile.current_physical_size()
            rem_vols = vfile.remaining_volume_count()
        finally:
            vfile.close()

        src_disk = get_disk_space(Path(primary).parent)
        dest_disk = get_disk_space(dest)
        is_same_vol = same_volume(primary, dest)
        sim = _simulate_curve(
            remaining_entries,
            int(state["truncated_to"]),
            phys_size,
            dest_disk["cluster_size"],
            is_same_vol,
            int(manifest.get("safety_buffer", safety_buffer)),
        )
        can_fit = dest_disk["free"] >= sim["required_tailglass"]

        return {
            "mode": "resume",
            "format": manifest["format"],
            "is_zip64": bool(manifest.get("is_zip64", False)),
            "primary_archive": primary,
            "archive_name": Path(primary).name,
            "dest_dir": dest,
            "manifest_path": str(manifest_path),
            "state_path": str(state_path),
            "volume_count": len(manifest["volumes"]),
            "remaining_volume_count": rem_vols,
            "total_archive_size": int(manifest["original_total_size"]),
            "current_physical_size": phys_size,
            "truncated_to": int(state["truncated_to"]),
            "total_entries": len(manifest["entries"]),
            "completed_entries": next_idx,
            "remaining_entries": len(remaining_entries),
            "extracted_bytes_done": int(state.get("extracted_bytes", 0)),
            "freed_bytes_done": int(state.get("freed_bytes", 0)),
            "methods_used": manifest.get("methods_used", {}),
            "same_volume": is_same_vol,
            "src_disk": src_disk,
            "dest_disk": dest_disk,
            "safety_buffer": int(manifest.get("safety_buffer", safety_buffer)),
            "read_only_warning": any(is_read_only(v["path"]) for v in manifest["volumes"] if os.path.isfile(v["path"])),
            "can_fit": can_fit,
            "can_fit_standard": dest_disk["free"] >= sim["standard_required"],
            "can_rebuild_zip": manifest["format"] == "zip" and len(remaining_entries) > 0,
            "top_files": _top_largest(remaining_entries),
            **sim,
        }

    # 2. Fresh archive inspection
    fmt, volumes, primary = detect_archive_volumes(archive_path)
    dest = str(Path(dest_dir).resolve()) if dest_dir else _default_dest_dir(primary)

    # Check writability / locks on every volume
    ro_any = False
    for v in volumes:
        if is_read_only(v.path):
            ro_any = True
        ok, msg = check_file_locked(v.path)
        if not ok:
            raise ArchiveError(f"{Path(v.path).name}: {msg}")

    with VirtualArchiveFile(volumes, writable=False) as vfile:
        if fmt == "zip":
            parsed = parse_zip_directory(vfile, dest_dir=dest)
        elif fmt == "tar":
            parsed = parse_tar_directory(vfile, dest_dir=dest)
        else:
            raise ArchiveError(f"Unsupported format: {fmt}")

    entries = parsed["entries"]
    total_size = sum(v.original_size for v in volumes)
    src_disk = get_disk_space(Path(primary).parent)
    dest_disk = get_disk_space(dest)
    is_same_vol = same_volume(primary, dest)

    sim = _simulate_curve(
        entries,
        int(parsed["cd_offset"]),
        total_size,
        dest_disk["cluster_size"],
        is_same_vol,
        safety_buffer,
    )
    can_fit = dest_disk["free"] >= sim["required_tailglass"]
    can_fit_standard = dest_disk["free"] >= sim["standard_required"]

    return {
        "mode": "fresh",
        "format": fmt,
        "is_zip64": bool(parsed.get("is_zip64", False)),
        "primary_archive": primary,
        "archive_name": Path(primary).name,
        "dest_dir": dest,
        "volume_count": len(volumes),
        "remaining_volume_count": len(volumes),
        "volumes": [{"path": v.path, "start": v.start, "size": v.original_size} for v in volumes],
        "total_archive_size": total_size,
        "current_physical_size": total_size,
        "cd_offset": int(parsed["cd_offset"]),
        "cd_reclaimable": max(0, total_size - int(parsed["cd_offset"])),
        "total_entries": len(entries),
        "file_count": sum(1 for e in entries if not e.get("is_dir")),
        "dir_count": sum(1 for e in entries if e.get("is_dir")),
        "methods_used": parsed.get("methods_used", {}),
        "same_volume": is_same_vol,
        "src_disk": src_disk,
        "dest_disk": dest_disk,
        "safety_buffer": safety_buffer,
        "read_only_warning": ro_any,
        "can_fit": can_fit,
        "can_fit_standard": can_fit_standard,
        "can_rebuild_zip": False,
        "top_files": _top_largest(entries),
        **sim,
    }


def _top_largest(entries: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    files = [e for e in entries if not e.get("is_dir")]
    files.sort(key=lambda e: int(e["uncompressed_size"]), reverse=True)
    return [
        {
            "name": e["name"],
            "uncompressed_size": int(e["uncompressed_size"]),
            "compressed_size": int(e["compressed_size"]),
        }
        for e in files[:limit]
    ]
