"""Archive format detection and VirtualArchiveFile abstraction for single & split archives."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .win_fs import NativeTruncatableFile

_SPLIT_RE = re.compile(r"^(.*)\.(\d{3,4})$")
_UNSUPPORTED_STREAM_RE = re.compile(
    r"\.(tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz|tar\.zst|tzst|gz|bz2|xz|zst|7z|rar|cab|iso|wim|z\d{2})$",
    re.IGNORECASE,
)


class ArchiveError(Exception):
    """Base exception for archive inspection and extraction errors."""


class UnsupportedArchiveError(ArchiveError):
    """Raised when an archive format cannot be reverse-tail-truncated."""


@dataclass
class VolumeInfo:
    path: str
    start: int
    original_size: int


def detect_archive_volumes(input_path: str | os.PathLike[str]) -> tuple[str, list[VolumeInfo], str]:
    """
    Detect format and ordered split volume list.
    Returns (fmt, volumes, primary_path) where fmt is 'zip' or 'tar'.
    """
    p = Path(input_path).resolve()
    name = p.name
    lower = name.lower()

    # Handle raw split sets like game.zip.001, game.tar.001, or game.001
    m = _SPLIT_RE.match(name)
    if m:
        base_name, digits = m.group(1), m.group(2)
        width = len(digits)
        base_lower = base_name.lower()

        if _UNSUPPORTED_STREAM_RE.search(base_lower):
            raise UnsupportedArchiveError(
                f"Split {Path(base_name).suffix.upper()} archives use solid/stream compression, "
                "which can't be reverse-tail-truncated without losing earlier dictionary state. "
                "Use standard ZIP, raw-split ZIP (.zip.001), or uncompressed TAR."
            )

        volumes: list[VolumeInfo] = []
        idx = 1
        offset = 0
        while True:
            vol_path = p.parent / f"{base_name}.{idx:0{width}d}"
            if not vol_path.is_file():
                break
            sz = vol_path.stat().st_size
            volumes.append(VolumeInfo(path=str(vol_path), start=offset, original_size=sz))
            offset += sz
            idx += 1

        if not volumes:
            raise ArchiveError(f"Could not find first split volume: {base_name}.{'1'.zfill(width)}")

        # Warn if user selected a volume higher than the contiguous run from .001
        sel_num = int(digits)
        if sel_num > len(volumes):
            raise ArchiveError(
                f"Missing split volume {base_name}.{len(volumes) + 1:0{width}d} before {name}."
            )

        fmt = _sniff_format_from_volumes(volumes, base_lower)
        return fmt, volumes, volumes[0].path

    if _UNSUPPORTED_STREAM_RE.search(lower):
        ext = _UNSUPPORTED_STREAM_RE.search(lower).group(0).upper()
        if ext in (".7Z", ".RAR"):
            reason = (
                f"{ext} files frequently use solid compression blocks and proprietary headers "
                "that cannot be safely tail-truncated without external decoders."
            )
        elif ext.startswith(".Z") and len(ext) == 4:
            reason = (
                "Native multi-disk WinZip (.z01/.zip) splits aren't supported yet; "
                "raw splits (.zip.001, .zip.002) are fully supported."
            )
        else:
            reason = (
                f"{ext} is a single forward compression stream — bytes near the end depend on "
                "decompression state starting at byte 0, so reverse tail truncation isn't possible."
            )
        raise UnsupportedArchiveError(
            f"{reason} Supported formats: .zip (ZIP64, Stored/Deflate/BZip2/LZMA/Zstd), "
            ".zip.001 raw splits, and uncompressed .tar."
        )

    if not p.is_file():
        raise ArchiveError(f"Archive not found: {p}")

    sz = p.stat().st_size
    vol = VolumeInfo(path=str(p), start=0, original_size=sz)
    fmt = _sniff_format_from_volumes([vol], lower)
    return fmt, [vol], str(p)


def _sniff_format_from_volumes(volumes: list[VolumeInfo], name_lower: str) -> str:
    if name_lower.endswith(".zip"):
        return "zip"
    if name_lower.endswith(".tar"):
        return "tar"

    # Sniff signature from first volume
    first = volumes[0]
    with open(first.path, "rb") as f:
        head = f.read(512)
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"

    # Check tail of last volume for ZIP EOCD
    last = volumes[-1]
    if last.original_size >= 22:
        with open(last.path, "rb") as f:
            read_len = min(last.original_size, 65557)
            f.seek(last.original_size - read_len)
            tail = f.read(read_len)
        if tail.rfind(b"PK\x05\x06") != -1:
            return "zip"

    raise UnsupportedArchiveError(
        "Unrecognized archive format. TailGlass supports .zip (including ZIP64), "
        "raw split .zip.001/.tar.001 sets, and uncompressed .tar archives."
    )


class VirtualArchiveFile:
    """Presents one or more raw split volume files as a single truncatable logical byte stream."""

    def __init__(
        self,
        volumes: list[VolumeInfo],
        writable: bool = False,
        clear_ro: bool = False,
    ):
        self.volumes = [VolumeInfo(v.path, v.start, v.original_size) for v in volumes]
        self.writable = writable
        self.clear_ro = clear_ro
        self.original_total_size = sum(v.original_size for v in self.volumes)
        self._handles: dict[int, NativeTruncatableFile] = {}
        self._deleted: set[int] = set()
        self._closed = False

    @classmethod
    def from_manifest_volumes(
        cls,
        raw_volumes: list[dict[str, Any]],
        writable: bool = False,
        clear_ro: bool = False,
    ) -> "VirtualArchiveFile":
        vols = [
            VolumeInfo(path=v["path"], start=int(v["start"]), original_size=int(v["size"]))
            for v in raw_volumes
        ]
        obj = cls(vols, writable=writable, clear_ro=clear_ro)
        # Mark volumes already deleted before a crash/resume
        for idx, v in enumerate(obj.volumes):
            if not os.path.isfile(v.path):
                obj._deleted.add(idx)
        return obj

    def to_manifest_list(self) -> list[dict[str, Any]]:
        return [
            {"path": v.path, "start": v.start, "size": v.original_size}
            for v in self.volumes
        ]

    def current_physical_size(self) -> int:
        total = 0
        for idx, v in enumerate(self.volumes):
            if idx in self._deleted:
                continue
            if idx in self._handles:
                total += self._handles[idx].size()
            elif os.path.isfile(v.path):
                try:
                    total += os.path.getsize(v.path)
                except OSError:
                    pass
        return total

    def remaining_volume_count(self) -> int:
        cnt = 0
        for idx, v in enumerate(self.volumes):
            if idx not in self._deleted and (idx in self._handles or os.path.isfile(v.path)):
                cnt += 1
        return cnt

    def _get_handle(self, idx: int) -> NativeTruncatableFile:
        if idx in self._deleted:
            raise ArchiveError(f"Volume already deleted: {self.volumes[idx].path}")
        if idx not in self._handles:
            self._handles[idx] = NativeTruncatableFile(
                self.volumes[idx].path,
                writable=self.writable,
                clear_ro=self.clear_ro,
            )
        return self._handles[idx]

    def _find_volume_index(self, logical_offset: int) -> int:
        # Linear scan is instant (split archives have tens/hundreds of parts)
        lo, hi = 0, len(self.volumes) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            v = self.volumes[mid]
            end = v.start + v.original_size
            if logical_offset < v.start:
                hi = mid - 1
            elif logical_offset >= end:
                lo = mid + 1
            else:
                return mid
        raise ArchiveError(
            f"Logical offset {logical_offset} out of range (total {self.original_total_size})."
        )

    def read_at(self, logical_offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if self._closed:
            raise RuntimeError("VirtualArchiveFile is closed.")
        if logical_offset < 0 or logical_offset + length > self.original_total_size:
            raise ArchiveError(
                f"Read out of bounds: offset={logical_offset}, length={length}, "
                f"total={self.original_total_size}"
            )

        out: list[bytes] = []
        pos = logical_offset
        rem = length
        idx = self._find_volume_index(pos)
        while rem > 0:
            if idx >= len(self.volumes):
                raise ArchiveError("Unexpected EOF across split volumes.")
            v = self.volumes[idx]
            local_off = pos - v.start
            avail = v.original_size - local_off
            if avail <= 0:
                idx += 1
                continue
            take = min(rem, avail)
            data = self._get_handle(idx).read_at(local_off, take)
            if len(data) != take:
                raise ArchiveError(
                    f"Short read in {os.path.basename(v.path)} at offset {local_off} "
                    f"(expected {take}, got {len(data)}). Archive may be truncated or corrupted."
                )
            out.append(data)
            pos += take
            rem -= take
            idx += 1
        return b"".join(out)

    def write_at(self, logical_offset: int, data: bytes) -> None:
        """Write bytes at logical_offset (used only when rebuilding a paused standalone ZIP)."""
        if not self.writable:
            raise PermissionError("VirtualArchiveFile opened read-only.")
        if not data:
            return
        pos = logical_offset
        view = memoryview(data)
        sent = 0
        total = len(data)
        while sent < total:
            # Find target volume; if writing past original total, append to last living volume
            if pos >= self.original_total_size:
                living = [i for i in range(len(self.volumes)) if i not in self._deleted]
                if not living:
                    raise ArchiveError("No remaining volume available to write.")
                idx = living[-1]
                v = self.volumes[idx]
                local_off = pos - v.start
                chunk = bytes(view[sent:])
                self._get_handle(idx).write_at(local_off, chunk)
                v.original_size = max(v.original_size, local_off + len(chunk))
                self.original_total_size = max(self.original_total_size, pos + len(chunk))
                sent += len(chunk)
                pos += len(chunk)
            else:
                idx = self._find_volume_index(pos)
                v = self.volumes[idx]
                local_off = pos - v.start
                take = min(total - sent, v.original_size - local_off)
                if take <= 0:
                    pos = v.start + v.original_size
                    continue
                self._get_handle(idx).write_at(local_off, bytes(view[sent : sent + take]))
                sent += take
                pos += take

    def truncate(self, new_logical_size: int) -> dict[str, Any]:
        """
        Reverse tail truncation across single or split volumes:
        - Volumes with start >= new_logical_size are closed and deleted immediately.
        - Straddling volume is truncated in place using Win32 SetEndOfFile.
        """
        if not self.writable:
            raise PermissionError("VirtualArchiveFile opened read-only.")
        if new_logical_size < 0:
            raise ValueError(f"Negative truncate size: {new_logical_size}")

        before = self.current_physical_size()
        deleted_paths: list[str] = []

        for idx in range(len(self.volumes) - 1, -1, -1):
            if idx in self._deleted:
                continue
            v = self.volumes[idx]
            if new_logical_size == 0 or v.start >= new_logical_size:
                # Entire volume is past the new tail — close and delete it
                h = self._handles.pop(idx, None)
                if h is not None:
                    h.close()
                if os.path.isfile(v.path):
                    os.remove(v.path)
                    deleted_paths.append(v.path)
                self._deleted.add(idx)
            else:
                vol_target = new_logical_size - v.start
                h = self._get_handle(idx)
                cur = h.size()
                if vol_target < cur:
                    h.truncate(vol_target)
                # Volumes strictly before this one remain untouched
                break

        after = self.current_physical_size()
        return {
            "logical_size": new_logical_size,
            "physical_size": after,
            "bytes_freed": max(0, before - after),
            "volumes_deleted": deleted_paths,
        }

    def flush(self) -> None:
        for h in self._handles.values():
            h.flush()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for h in self._handles.values():
            h.close()
        self._handles.clear()

    def __enter__(self) -> "VirtualArchiveFile":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
