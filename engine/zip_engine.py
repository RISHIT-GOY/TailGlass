"""Pure-Python ZIP & ZIP64 parser, streaming reverse-tail extractor, and standalone ZIP rebuilder."""

from __future__ import annotations

import base64
import bz2
import calendar
import lzma
import os
import stat
import struct
import zlib
from typing import Any, Callable

try:
    from compression import zstd as _zstd  # Python 3.14+ stdlib
except ImportError:  # pragma: no cover
    _zstd = None

from .archive_io import ArchiveError, UnsupportedArchiveError, VirtualArchiveFile
from .win_fs import sanitize_rel_path

EOCD_SIG = b"PK\x05\x06"
ZIP64_LOCATOR_SIG = b"PK\x06\x07"
ZIP64_EOCD_SIG = b"PK\x06\x06"
CD_HEADER_SIG = b"PK\x01\x02"
LOCAL_HEADER_SIG = b"PK\x03\x04"

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB streaming chunks

METHOD_NAMES = {
    0: "Stored",
    8: "Deflate",
    12: "BZip2",
    14: "LZMA",
    93: "Zstandard",
}


class IntegrityError(ArchiveError):
    """Raised when CRC32 or uncompressed length verification fails."""


class PausedSignal(Exception):
    """Raised internally to cleanly abort mid-entry without marking it done."""


def _dos_to_unix(mod_time: int, mod_date: int) -> float | None:
    try:
        year = ((mod_date >> 9) & 0x7F) + 1980
        month = (mod_date >> 5) & 0x0F
        day = mod_date & 0x1F
        hour = (mod_time >> 11) & 0x1F
        minute = (mod_time >> 5) & 0x3F
        second = (mod_time & 0x1F) * 2
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None
        return float(calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)))
    except Exception:
        return None


def _parse_zip64_extra(
    extra: bytes,
    uncomp_size: int,
    comp_size: int,
    header_offset: int,
    disk_start: int,
) -> tuple[int, int, int, int]:
    """Parse ZIP64 Extended Information Extra Field (0x0001) per APPNOTE 4.5.3."""
    pos = 0
    end = len(extra)
    while pos + 4 <= end:
        field_id, field_size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if pos + field_size > end:
            break
        if field_id == 0x0001:
            sub = extra[pos : pos + field_size]
            sp = 0
            if uncomp_size == 0xFFFFFFFF and sp + 8 <= len(sub):
                uncomp_size = struct.unpack_from("<Q", sub, sp)[0]
                sp += 8
            if comp_size == 0xFFFFFFFF and sp + 8 <= len(sub):
                comp_size = struct.unpack_from("<Q", sub, sp)[0]
                sp += 8
            if header_offset == 0xFFFFFFFF and sp + 8 <= len(sub):
                header_offset = struct.unpack_from("<Q", sub, sp)[0]
                sp += 8
            if disk_start == 0xFFFF and sp + 4 <= len(sub):
                disk_start = struct.unpack_from("<I", sub, sp)[0]
                sp += 4
            break
        pos += field_size
    return uncomp_size, comp_size, header_offset, disk_start


def _strip_zip64_extra(extra: bytes) -> bytes:
    """Remove any existing 0x0001 ZIP64 extra field blocks before regenerating one."""
    out = bytearray()
    pos = 0
    end = len(extra)
    while pos + 4 <= end:
        field_id, field_size = struct.unpack_from("<HH", extra, pos)
        block_end = pos + 4 + field_size
        if block_end > end:
            break
        if field_id != 0x0001:
            out.extend(extra[pos:block_end])
        pos = block_end
    return bytes(out)


def parse_zip_directory(vfile: VirtualArchiveFile, dest_dir: str | None = None) -> dict[str, Any]:
    """
    Parse EOCD / ZIP64 EOCD / Central Directory into a reverse-sorted manifest dict
    ready for preflight planning and crash-safe journaling.
    """
    total = vfile.original_total_size
    if total < 22:
        raise ArchiveError("File is too small to be a valid ZIP archive.")

    tail_len = min(total, 65557)
    tail_start = total - tail_len
    tail = vfile.read_at(tail_start, tail_len)

    eocd_rel = tail.rfind(EOCD_SIG)
    while eocd_rel != -1:
        if eocd_rel + 22 <= len(tail):
            comment_len = struct.unpack_from("<H", tail, eocd_rel + 20)[0]
            if eocd_rel + 22 + comment_len == len(tail):
                break
        eocd_rel = tail.rfind(EOCD_SIG, 0, eocd_rel)

    if eocd_rel == -1:
        raise ArchiveError("ZIP End of Central Directory (EOCD) record not found. Archive may be incomplete or corrupted.")

    eocd_offset = tail_start + eocd_rel
    (
        _sig,
        disk_no,
        cd_disk,
        disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        comment_len,
    ) = struct.unpack_from("<4sHHHHIIH", tail, eocd_rel)

    archive_comment = tail[eocd_rel + 22 : eocd_rel + 22 + comment_len]
    is_zip64 = False

    # Check for ZIP64 locator immediately preceding EOCD
    if eocd_offset >= 20:
        loc_raw = vfile.read_at(eocd_offset - 20, 20)
        if loc_raw.startswith(ZIP64_LOCATOR_SIG):
            _lsig, z64_disk, z64_offset, total_disks = struct.unpack_from("<4sIQI", loc_raw, 0)
            if total_disks > 1 or z64_disk > 0:
                raise UnsupportedArchiveError(
                    "Native multi-disk WinZip archives aren't supported. Raw split archives (.zip.001) are supported."
                )
            z64_hdr = vfile.read_at(z64_offset, 56)
            if not z64_hdr.startswith(ZIP64_EOCD_SIG):
                raise ArchiveError("Invalid ZIP64 End of Central Directory record.")
            (
                _zsig,
                _zsize,
                _vmade,
                _vneed,
                z_disk_no,
                z_cd_disk,
                z_disk_entries,
                z_total_entries,
                z_cd_size,
                z_cd_offset,
            ) = struct.unpack_from("<4sQHHIIQQQQ", z64_hdr, 0)
            if z_disk_no != 0 or z_cd_disk != 0:
                raise UnsupportedArchiveError("Native multi-disk WinZip64 archives aren't supported.")
            total_entries = z_total_entries
            cd_size = z_cd_size
            cd_offset = z_cd_offset
            is_zip64 = True

    if disk_no != 0 or cd_disk != 0:
        raise UnsupportedArchiveError(
            "Native multi-disk WinZip (.z01/.zip) archives aren't supported. Raw split archives (.zip.001) are supported."
        )

    if cd_offset + cd_size > eocd_offset:
        raise ArchiveError("Corrupted ZIP: Central Directory extends past end of archive.")

    cd_bytes = vfile.read_at(cd_offset, cd_size)
    entries: list[dict[str, Any]] = []
    methods_used: dict[str, int] = {}
    pos = 0
    for idx in range(total_entries):
        if pos + 46 > len(cd_bytes) or cd_bytes[pos : pos + 4] != CD_HEADER_SIG:
            raise ArchiveError(f"Corrupted ZIP Central Directory at entry index {idx}.")

        (
            _sig,
            version_made,
            version_needed,
            flags,
            method,
            mod_time,
            mod_date,
            crc32,
            comp_size,
            uncomp_size,
            fname_len,
            extra_len,
            fcomment_len,
            disk_start,
            internal_attr,
            external_attr,
            header_offset,
        ) = struct.unpack_from("<4sHHHHHHIIIHHHHHII", cd_bytes, pos)
        pos += 46

        if pos + fname_len + extra_len + fcomment_len > len(cd_bytes):
            raise ArchiveError(f"Truncated ZIP Central Directory entry at index {idx}.")

        fname_raw = cd_bytes[pos : pos + fname_len]
        pos += fname_len
        extra_raw = cd_bytes[pos : pos + extra_len]
        pos += extra_len
        comment_raw = cd_bytes[pos : pos + fcomment_len]
        pos += fcomment_len

        uncomp_size, comp_size, header_offset, disk_start = _parse_zip64_extra(
            extra_raw, uncomp_size, comp_size, header_offset, disk_start
        )
        if disk_start != 0:
            raise UnsupportedArchiveError("Native multi-disk ZIP entries aren't supported.")

        encoding = "utf-8" if (flags & 0x0800) else "cp437"
        raw_name = fname_raw.decode(encoding, errors="replace")

        if flags & 0x0001:
            raise UnsupportedArchiveError(
                f"Encrypted entry detected ({raw_name}). Encrypted ZIPs aren't supported for in-place reverse-tail extraction."
            )
        if method == 93 and _zstd is None:
            raise UnsupportedArchiveError(
                f"Zstandard entry ({raw_name}) requires Python 3.14+ compression.zstd module."
            )
        if method not in METHOD_NAMES:
            raise UnsupportedArchiveError(
                f"Unsupported ZIP compression method ({method}) in entry {raw_name}. "
                "Supported: Stored, Deflate, BZip2, LZMA, Zstandard."
            )

        is_dir = raw_name.endswith("/") or raw_name.endswith("\\")
        unix_mode = (external_attr >> 16) & 0xFFFF
        is_symlink = stat.S_ISLNK(unix_mode) if unix_mode else False
        if not is_dir and uncomp_size == 0 and (external_attr & 0x10):
            is_dir = True

        # Validate path safety upfront before ANY byte of the archive is modified
        if dest_dir is not None:
            clean_name, _ = sanitize_rel_path(raw_name, dest_dir)
        else:
            clean_name = raw_name.replace("\\", "/").strip("/")

        if not clean_name and is_dir:
            continue

        mname = METHOD_NAMES[method]
        methods_used[mname] = methods_used.get(mname, 0) + 1

        entries.append({
            "id": idx,
            "name": clean_name,
            "raw_name": raw_name,
            "header_offset": int(header_offset),
            "compressed_size": int(comp_size),
            "uncompressed_size": int(uncomp_size),
            "crc32": int(crc32),
            "method": int(method),
            "flags": int(flags),
            "version_made": int(version_made),
            "version_needed": int(version_needed),
            "mod_time": int(mod_time),
            "mod_date": int(mod_date),
            "mtime_unix": _dos_to_unix(mod_time, mod_date),
            "internal_attr": int(internal_attr),
            "external_attr": int(external_attr),
            "is_dir": bool(is_dir),
            "is_symlink": bool(is_symlink),
            "encoding": encoding,
            "extra_b64": base64.b64encode(extra_raw).decode("ascii") if extra_raw else "",
            "comment_b64": base64.b64encode(comment_raw).decode("ascii") if comment_raw else "",
        })

    # CRITICAL: Sort descending by local header offset so we ALWAYS peel from the tail!
    entries.sort(key=lambda e: e["header_offset"], reverse=True)

    # Verify strictly non-overlapping offsets against cd_offset ceiling
    ceiling = cd_offset
    for e in entries:
        off = e["header_offset"]
        if off < 0 or off >= ceiling:
            raise ArchiveError(
                f"Malformed ZIP: overlapping or out-of-order local header at {off} for {e['name']}."
            )
        if off + 30 + e["compressed_size"] > ceiling:
            raise ArchiveError(
                f"Malformed ZIP: entry {e['name']} extends past offset ceiling {ceiling}."
            )
        ceiling = off

    # Note: ZIP archives with a self-extracting SFX stub at byte 0 still have header_offset > 0;
    # truncating to entry[-1].header_offset leaves only the SFX stub, which we delete at completion.
    return {
        "format": "zip",
        "is_zip64": is_zip64,
        "cd_offset": int(cd_offset),
        "cd_size": int(cd_size),
        "eocd_offset": int(eocd_offset),
        "archive_comment_b64": base64.b64encode(archive_comment).decode("ascii") if archive_comment else "",
        "methods_used": methods_used,
        "entries": entries,
    }


def _make_lzma_decompressor(vfile: VirtualArchiveFile, data_offset: int, comp_size: int) -> tuple[lzma.LZMADecompressor, int, int]:
    """Parse ZIP-spec LZMA1 header (version + prop_len + properties) and return raw decompressor."""
    if comp_size < 9:
        raise ArchiveError("Truncated LZMA entry header.")
    hdr = vfile.read_at(data_offset, 4)
    _ver_maj, _ver_min, prop_size = struct.unpack_from("<BBH", hdr, 0)
    if prop_size < 5 or 4 + prop_size > comp_size:
        raise ArchiveError(f"Unsupported LZMA property header size: {prop_size}")
    props = vfile.read_at(data_offset + 4, prop_size)
    p = props[0]
    if p >= 225:
        raise ArchiveError("Invalid LZMA1 property byte.")
    lc = p % 9
    p //= 9
    lp = p % 5
    pb = p // 5
    dict_size = struct.unpack_from("<I", props, 1)[0]
    filt = {
        "id": lzma.FILTER_LZMA1,
        "lc": lc,
        "lp": lp,
        "pb": pb,
        "dict_size": max(4096, dict_size),
    }
    return lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[filt]), data_offset + 4 + prop_size, comp_size - 4 - prop_size


def extract_zip_entry(
    vfile: VirtualArchiveFile,
    entry: dict[str, Any],
    dest_dir: str,
    current_ceiling: int,
    should_pause: Callable[[], bool],
    on_bytes: Callable[[int], None],
) -> int:
    """
    Stream-extract a single ZIP entry to dest_dir via atomic .tgpart temp file.
    Verifies local header, uncompressed size, and CRC32 BEFORE returning.
    Returns uncompressed bytes written.
    """
    _, target_path = sanitize_rel_path(entry["raw_name"], dest_dir)

    if entry["is_dir"]:
        target_path.mkdir(parents=True, exist_ok=True)
        return 0

    # Ensure parent folder exists (handle edge case where file name appeared before dir entry)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    # Read actual Local File Header to get exact data_offset (may differ from CD extra length!)
    header_offset = int(entry["header_offset"])
    if header_offset + 30 > current_ceiling:
        raise ArchiveError(f"Local header offset {header_offset} exceeds safe tail ceiling {current_ceiling}.")
    lfh = vfile.read_at(header_offset, 30)
    if not lfh.startswith(LOCAL_HEADER_SIG):
        raise ArchiveError(f"Invalid Local File Header signature at offset {header_offset} for {entry['name']}.")

    _lsig, _lver, _lflags, _lmethod, _ltime, _ldate, _lcrc, _lcomp, _luncomp, lfname_len, lextra_len = struct.unpack_from(
        "<4sHHHHHIIIHH", lfh, 0
    )
    data_offset = header_offset + 30 + lfname_len + lextra_len
    comp_size = int(entry["compressed_size"])
    expected_size = int(entry["uncompressed_size"])
    expected_crc = int(entry["crc32"])
    method = int(entry["method"])

    if data_offset + comp_size > current_ceiling:
        raise ArchiveError(f"Compressed stream for {entry['name']} exceeds safe tail ceiling {current_ceiling}.")

    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.tgpart")
    crc = 0
    written = 0

    try:
        with open(tmp_path, "wb") as out_f:
            read_pos = data_offset
            rem_comp = comp_size

            if method == 0:
                while rem_comp > 0:
                    if should_pause():
                        raise PausedSignal()
                    take = min(rem_comp, CHUNK_SIZE)
                    chunk = vfile.read_at(read_pos, take)
                    out_f.write(chunk)
                    crc = zlib.crc32(chunk, crc)
                    written += len(chunk)
                    read_pos += take
                    rem_comp -= take
                    on_bytes(len(chunk))
            else:
                if method == 8:
                    decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                elif method == 12:
                    decomp = bz2.BZ2Decompressor()
                elif method == 14:
                    decomp, read_pos, rem_comp = _make_lzma_decompressor(vfile, data_offset, comp_size)
                elif method == 93:
                    decomp = _zstd.ZstdDecompressor()
                else:
                    raise UnsupportedArchiveError(f"Unsupported compression method: {method}")

                while rem_comp > 0:
                    if should_pause():
                        raise PausedSignal()
                    take = min(rem_comp, CHUNK_SIZE)
                    comp_chunk = vfile.read_at(read_pos, take)
                    read_pos += take
                    rem_comp -= take

                    if method == 8:
                        data = decomp.decompress(comp_chunk)
                        if data:
                            out_f.write(data)
                            crc = zlib.crc32(data, crc)
                            written += len(data)
                            on_bytes(len(data))
                    elif method in (12, 14):
                        data = decomp.decompress(comp_chunk)
                        if data:
                            # Raw LZMA without EOS can emit trailing bytes past expected_size
                            if method == 14 and written + len(data) > expected_size:
                                data = data[: max(0, expected_size - written)]
                            if data:
                                out_f.write(data)
                                crc = zlib.crc32(data, crc)
                                written += len(data)
                                on_bytes(len(data))
                        if decomp.eof:
                            break
                    elif method == 93:
                        data = decomp.decompress(comp_chunk)
                        if data:
                            out_f.write(data)
                            crc = zlib.crc32(data, crc)
                            written += len(data)
                            on_bytes(len(data))
                        if getattr(decomp, "eof", False):
                            break

                if method == 8:
                    tail = decomp.flush()
                    if tail:
                        out_f.write(tail)
                        crc = zlib.crc32(tail, crc)
                        written += len(tail)
                        on_bytes(len(tail))

            out_f.flush()

        # Verify integrity strictly BEFORE any archive truncation!
        crc &= 0xFFFFFFFF
        if written != expected_size:
            raise IntegrityError(
                f"Size mismatch for {entry['name']}: expected {expected_size} bytes, got {written}. "
                "Archive was NOT truncated past this entry."
            )
        if crc != expected_crc:
            raise IntegrityError(
                f"CRC32 checksum failed for {entry['name']}: expected {expected_crc:08x}, got {crc:08x}. "
                "Archive was NOT truncated past this entry."
            )

        # Overwrite safely if destination already exists (clear read-only bit if needed)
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


def rebuild_valid_zip(
    vfile: VirtualArchiveFile,
    manifest: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    """
    Append a valid Central Directory + EOCD (with ZIP64 when needed) at the current
    truncation boundary so remaining unextracted entries form a 100% valid standalone ZIP.
    """
    next_idx = int(state["next_index"])
    pending = manifest["entries"][next_idx:]
    if not pending:
        raise ArchiveError("No remaining entries left to rebuild into a ZIP.")

    # Pending entries are stored descending; write CD in ascending offset order
    asc = list(reversed(pending))
    cd_offset = int(state["truncated_to"])

    cd_buf = bytearray()
    for e in asc:
        enc = e.get("encoding", "utf-8")
        fname_bytes = e["raw_name"].encode(enc, errors="replace")
        comment_bytes = base64.b64decode(e["comment_b64"]) if e.get("comment_b64") else b""
        base_extra = _strip_zip64_extra(base64.b64decode(e["extra_b64"]) if e.get("extra_b64") else b"")

        uncomp = int(e["uncompressed_size"])
        comp = int(e["compressed_size"])
        off = int(e["header_offset"])

        z64_payload = bytearray()
        c_uncomp = uncomp
        c_comp = comp
        c_off = off
        if uncomp >= 0xFFFFFFFF:
            c_uncomp = 0xFFFFFFFF
            z64_payload.extend(struct.pack("<Q", uncomp))
        if comp >= 0xFFFFFFFF:
            c_comp = 0xFFFFFFFF
            z64_payload.extend(struct.pack("<Q", comp))
        if off >= 0xFFFFFFFF:
            c_off = 0xFFFFFFFF
            z64_payload.extend(struct.pack("<Q", off))

        if z64_payload:
            extra_out = struct.pack("<HH", 0x0001, len(z64_payload)) + bytes(z64_payload) + base_extra
        else:
            extra_out = base_extra

        version_needed = int(e.get("version_needed", 20))
        if z64_payload and version_needed < 45:
            version_needed = 45

        cd_buf.extend(struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            CD_HEADER_SIG,
            int(e.get("version_made", 20)),
            version_needed,
            int(e.get("flags", 0)),
            int(e.get("method", 0)),
            int(e.get("mod_time", 0)),
            int(e.get("mod_date", 0)),
            int(e.get("crc32", 0)) & 0xFFFFFFFF,
            c_comp,
            c_uncomp,
            len(fname_bytes),
            len(extra_out),
            len(comment_bytes),
            0,  # disk start
            int(e.get("internal_attr", 0)),
            int(e.get("external_attr", 0)),
            c_off,
        ))
        cd_buf.extend(fname_bytes)
        cd_buf.extend(extra_out)
        cd_buf.extend(comment_bytes)

    cd_size = len(cd_buf)
    count = len(asc)
    archive_comment = base64.b64decode(manifest["archive_comment_b64"]) if manifest.get("archive_comment_b64") else b""

    needs_z64 = count >= 0xFFFF or cd_size >= 0xFFFFFFFF or cd_offset >= 0xFFFFFFFF
    trailer = bytearray()
    if needs_z64:
        z64_eocd_offset = cd_offset + cd_size
        trailer.extend(struct.pack(
            "<4sQHHIIQQQQ",
            ZIP64_EOCD_SIG,
            44,
            45,
            45,
            0,
            0,
            count,
            count,
            cd_size,
            cd_offset,
        ))
        trailer.extend(struct.pack(
            "<4sIQI",
            ZIP64_LOCATOR_SIG,
            0,
            z64_eocd_offset,
            1,
        ))

    trailer.extend(struct.pack(
        "<4sHHHHIIH",
        EOCD_SIG,
        0,
        0,
        min(count, 0xFFFF),
        min(count, 0xFFFF),
        min(cd_size, 0xFFFFFFFF),
        min(cd_offset, 0xFFFFFFFF),
        len(archive_comment),
    ))
    trailer.extend(archive_comment)

    footer = bytes(cd_buf) + bytes(trailer)
    vfile.write_at(cd_offset, footer)
    final_size = cd_offset + len(footer)
    vfile.truncate(final_size)
    vfile.flush()

    return {
        "rebuilt_entries": count,
        "final_size": final_size,
        "is_zip64": needs_z64,
    }
