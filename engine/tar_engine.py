"""Uncompressed TAR parser (ustar/GNU/PAX) and streaming reverse-tail extractor."""

from __future__ import annotations

import os
import stat
from typing import Any, Callable

from .archive_io import ArchiveError, VirtualArchiveFile
from .win_fs import sanitize_rel_path

BLOCK = 512
CHUNK_SIZE = 4 * 1024 * 1024


def _parse_tar_int(field: bytes) -> int:
    field = field.strip(b"\x00 ")
    if not field:
        return 0
    # GNU base-256 encoding
    if field[0] & 0x80:
        val = field[0] & 0x7F
        for b in field[1:]:
            val = (val << 8) | b
        return val
    try:
        return int(field, 8)
    except ValueError:
        raise ArchiveError(f"Invalid octal number in TAR header: {field!r}")


def _verify_tar_checksum(hdr: bytes) -> bool:
    stored = _parse_tar_int(hdr[148:156])
    unsigned_sum = sum(hdr[:148]) + 8 * 32 + sum(hdr[156:512])
    return stored == unsigned_sum


def _parse_pax_records(data: bytes) -> dict[str, str]:
    records: dict[str, str] = {}
    pos = 0
    n = len(data)
    while pos < n:
        sp = data.find(b" ", pos)
        if sp == -1:
            break
        try:
            rec_len = int(data[pos:sp])
        except ValueError:
            break
        rec_end = pos + rec_len
        if rec_end > n:
            break
        line = data[sp + 1 : rec_end].rstrip(b"\n")
        eq = line.find(b"=")
        if eq != -1:
            key = line[:eq].decode("utf-8", errors="replace")
            val = line[eq + 1 :].decode("utf-8", errors="replace")
            records[key] = val
        pos = rec_end
    return records


def _align_512(size: int) -> int:
    return ((size + BLOCK - 1) // BLOCK) * BLOCK


def parse_tar_directory(vfile: VirtualArchiveFile, dest_dir: str | None = None) -> dict[str, Any]:
    """Scan forward skipping payloads (O(num_files)) and build descending-offset manifest."""
    total = vfile.original_total_size
    if total < BLOCK:
        raise ArchiveError("File is too small to be a valid TAR archive.")

    pos = 0
    entries: list[dict[str, Any]] = []
    pax_global: dict[str, str] = {}
    pax_next: dict[str, str] = {}
    gnu_long_name: str | None = None
    ext_start_offset: int | None = None
    entry_id = 0

    while pos + BLOCK <= total:
        hdr = vfile.read_at(pos, BLOCK)
        if hdr == b"\x00" * BLOCK:
            break
        if not _verify_tar_checksum(hdr):
            raise ArchiveError(f"Invalid TAR header checksum at offset {pos}.")

        raw_name = hdr[0:100].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        prefix = hdr[345:500].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        mode = _parse_tar_int(hdr[100:108])
        size = _parse_tar_int(hdr[124:136])
        mtime = _parse_tar_int(hdr[136:148])
        typeflag = hdr[156:157] or b"0"

        data_offset = pos + BLOCK
        padded_size = _align_512(size)
        next_pos = data_offset + padded_size

        if typeflag == b"x":  # POSIX PAX per-file extended header
            if ext_start_offset is None:
                ext_start_offset = pos
            pax_data = vfile.read_at(data_offset, size)
            pax_next.update(_parse_pax_records(pax_data))
            pos = next_pos
            continue

        if typeflag == b"g":  # POSIX PAX global header
            pax_data = vfile.read_at(data_offset, size)
            pax_global.update(_parse_pax_records(pax_data))
            pos = next_pos
            continue

        if typeflag == b"L":  # GNU LongName
            if ext_start_offset is None:
                ext_start_offset = pos
            gnu_long_name = vfile.read_at(data_offset, size).rstrip(b"\x00").decode("utf-8", errors="replace")
            pos = next_pos
            continue

        if typeflag == b"K":  # GNU LongLink (skip metadata)
            if ext_start_offset is None:
                ext_start_offset = pos
            pos = next_pos
            continue

        merged_pax = {**pax_global, **pax_next}
        if "path" in merged_pax:
            full_name = merged_pax["path"]
        elif gnu_long_name is not None:
            full_name = gnu_long_name
        elif prefix:
            full_name = f"{prefix}/{raw_name}"
        else:
            full_name = raw_name

        if "size" in merged_pax:
            size = int(merged_pax["size"])
            padded_size = _align_512(size)
            next_pos = data_offset + padded_size

        if "mtime" in merged_pax:
            try:
                mtime = float(merged_pax["mtime"])
            except ValueError:
                pass

        header_offset = ext_start_offset if ext_start_offset is not None else pos
        pax_next.clear()
        gnu_long_name = None
        ext_start_offset = None

        is_dir = typeflag == b"5" or full_name.endswith("/")
        is_reg = typeflag in (b"0", b"\x00", b"7")

        if dest_dir is not None:
            clean_name, _ = sanitize_rel_path(full_name, dest_dir)
        else:
            clean_name = full_name.replace("\\", "/").strip("/")

        if (is_dir or is_reg) and (clean_name or not is_dir):
            entries.append({
                "id": entry_id,
                "name": clean_name,
                "raw_name": full_name,
                "header_offset": int(header_offset),
                "data_offset": int(data_offset),
                "compressed_size": int(size),
                "uncompressed_size": int(size),
                "crc32": 0,
                "method": 0,
                "mtime_unix": float(mtime),
                "mode": int(mode),
                "is_dir": bool(is_dir),
                "is_symlink": False,
                "tar_type": typeflag.decode("ascii", errors="replace"),
            })
            entry_id += 1

        if next_pos > total:
            raise ArchiveError(f"TAR entry {full_name} extends past end of file.")
        pos = next_pos

    entries.sort(key=lambda e: e["header_offset"], reverse=True)
    return {
        "format": "tar",
        "is_zip64": False,
        "cd_offset": int(pos),
        "cd_size": max(0, total - pos),
        "eocd_offset": int(total),
        "archive_comment_b64": "",
        "methods_used": {"Uncompressed TAR": len(entries)},
        "entries": entries,
    }


def extract_tar_entry(
    vfile: VirtualArchiveFile,
    entry: dict[str, Any],
    dest_dir: str,
    current_ceiling: int,
    should_pause: Callable[[], bool],
    on_bytes: Callable[[int], None],
) -> int:
    from .zip_engine import IntegrityError, PausedSignal

    _, target_path = sanitize_rel_path(entry["raw_name"], dest_dir)
    if entry["is_dir"]:
        target_path.mkdir(parents=True, exist_ok=True)
        return 0

    target_path.parent.mkdir(parents=True, exist_ok=True)
    data_offset = int(entry["data_offset"])
    size = int(entry["uncompressed_size"])
    if data_offset + size > current_ceiling:
        raise ArchiveError(f"TAR data for {entry['name']} exceeds safe ceiling {current_ceiling}.")

    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.tgpart")
    written = 0
    try:
        with open(tmp_path, "wb") as out_f:
            pos = data_offset
            rem = size
            while rem > 0:
                if should_pause():
                    raise PausedSignal()
                take = min(rem, CHUNK_SIZE)
                chunk = vfile.read_at(pos, take)
                out_f.write(chunk)
                written += len(chunk)
                pos += take
                rem -= take
                on_bytes(len(chunk))
            out_f.flush()

        if written != size:
            raise IntegrityError(
                f"TAR entry size mismatch for {entry['name']}: expected {size}, got {written}."
            )

        if target_path.exists():
            try:
                os.chmod(target_path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        os.replace(tmp_path, target_path)

        mtime = entry.get("mtime_unix")
        if mtime is not None:
            try:
                os.utime(target_path, (mtime, mtime))
            except OSError:
                pass
        return written

    except BaseException:
        try:
            if tmp_path.is_file():
                tmp_path.unlink()
        except OSError:
            pass
        raise
