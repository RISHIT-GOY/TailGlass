"""Windows-native filesystem utilities: 64-bit SetEndOfFile truncation, disk metrics, safe paths."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import stat
from ctypes import wintypes
from pathlib import Path
from typing import Any

IS_WINDOWS = os.name == "nt"

# Win32 constants
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_READONLY = 0x00000001
FILE_FLAG_RANDOM_ACCESS = 0x10000000
FILE_BEGIN = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_INVALID_WIN_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')


if IS_WINDOWS:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.SetFilePointerEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int64,
        ctypes.POINTER(ctypes.c_int64),
        wintypes.DWORD,
    ]
    _kernel32.SetFilePointerEx.restype = wintypes.BOOL

    _kernel32.GetFileSizeEx.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_int64),
    ]
    _kernel32.GetFileSizeEx.restype = wintypes.BOOL

    _kernel32.SetEndOfFile.argtypes = [wintypes.HANDLE]
    _kernel32.SetEndOfFile.restype = wintypes.BOOL

    _kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    _kernel32.FlushFileBuffers.restype = wintypes.BOOL

    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL

    _kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.WriteFile.restype = wintypes.BOOL

    _kernel32.GetDiskFreeSpaceExW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
    ]
    _kernel32.GetDiskFreeSpaceExW.restype = wintypes.BOOL

    _kernel32.GetDiskFreeSpaceW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.GetDiskFreeSpaceW.restype = wintypes.BOOL

    _kernel32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    _kernel32.GetVolumeInformationW.restype = wintypes.BOOL

    _kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetFileAttributesW.restype = wintypes.DWORD

    _kernel32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _kernel32.SetFileAttributesW.restype = wintypes.BOOL

    def _raise_win_error(prefix: str) -> None:
        code = ctypes.get_last_error()
        raise OSError(code, f"{prefix}: {ctypes.FormatError(code)}")


def _ensure_existing_ancestor(path: str | os.PathLike[str]) -> str:
    p = Path(path).resolve()
    while not p.exists():
        parent = p.parent
        if parent == p:
            break
        p = parent
    return str(p)


def get_volume_root(path: str | os.PathLike[str]) -> str:
    resolved = os.path.abspath(str(path))
    drive, _ = os.path.splitdrive(resolved)
    if drive:
        return drive + os.sep
    return os.sep


def same_volume(path_a: str | os.PathLike[str], path_b: str | os.PathLike[str]) -> bool:
    return os.path.normcase(get_volume_root(path_a)) == os.path.normcase(get_volume_root(path_b))


def get_disk_space(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Return total/free/used bytes, filesystem name, and cluster size for a path."""
    probe = _ensure_existing_ancestor(path)
    root = get_volume_root(probe)
    if IS_WINDOWS:
        free_avail = ctypes.c_uint64(0)
        total_bytes = ctypes.c_uint64(0)
        total_free = ctypes.c_uint64(0)
        ok = _kernel32.GetDiskFreeSpaceExW(
            probe,
            ctypes.byref(free_avail),
            ctypes.byref(total_bytes),
            ctypes.byref(total_free),
        )
        if ok:
            total = int(total_bytes.value)
            free = int(free_avail.value)
        else:
            usage = shutil.disk_usage(probe)
            total, free = usage.total, usage.free

        sectors_per_cluster = wintypes.DWORD(0)
        bytes_per_sector = wintypes.DWORD(0)
        num_free_clusters = wintypes.DWORD(0)
        total_clusters = wintypes.DWORD(0)
        cluster_size = 4096
        if _kernel32.GetDiskFreeSpaceW(
            root,
            ctypes.byref(sectors_per_cluster),
            ctypes.byref(bytes_per_sector),
            ctypes.byref(num_free_clusters),
            ctypes.byref(total_clusters),
        ):
            calc = int(sectors_per_cluster.value) * int(bytes_per_sector.value)
            if calc > 0:
                cluster_size = calc

        fs_buf = ctypes.create_unicode_buffer(64)
        vol_buf = ctypes.create_unicode_buffer(256)
        fs_name = "Unknown"
        if _kernel32.GetVolumeInformationW(
            root,
            vol_buf,
            len(vol_buf),
            None,
            None,
            None,
            fs_buf,
            len(fs_buf),
        ):
            fs_name = fs_buf.value or "Unknown"

        return {
            "root": root,
            "label": vol_buf.value or root,
            "fs_name": fs_name,
            "cluster_size": cluster_size,
            "total": total,
            "free": free,
            "used": max(0, total - free),
        }

    usage = shutil.disk_usage(probe)
    return {
        "root": root,
        "label": root,
        "fs_name": "POSIX",
        "cluster_size": 4096,
        "total": usage.total,
        "free": usage.free,
        "used": usage.used,
    }


def is_read_only(path: str | os.PathLike[str]) -> bool:
    p = str(path)
    if IS_WINDOWS:
        attrs = _kernel32.GetFileAttributesW(p)
        if attrs == INVALID_FILE_ATTRIBUTES:
            return False
        return bool(attrs & FILE_ATTRIBUTE_READONLY)
    try:
        return not bool(os.stat(p).st_mode & stat.S_IWUSR)
    except OSError:
        return False


def clear_read_only(path: str | os.PathLike[str]) -> None:
    p = str(path)
    if IS_WINDOWS:
        attrs = _kernel32.GetFileAttributesW(p)
        if attrs != INVALID_FILE_ATTRIBUTES and (attrs & FILE_ATTRIBUTE_READONLY):
            new_attrs = attrs & ~FILE_ATTRIBUTE_READONLY
            if not _kernel32.SetFileAttributesW(p, new_attrs):
                _raise_win_error(f"Could not clear read-only flag on {p}")
    else:
        mode = os.stat(p).st_mode
        os.chmod(p, mode | stat.S_IWUSR)


def check_file_locked(path: str | os.PathLike[str]) -> tuple[bool, str]:
    """Check without modifying bytes whether a file is writable / unlocked."""
    p = str(path)
    if not os.path.isfile(p):
        return False, "File does not exist."
    if is_read_only(p):
        return True, ""  # Read-only flag can be cleared upon explicit start
    if IS_WINDOWS:
        handle = _kernel32.CreateFileW(
            p,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            code = ctypes.get_last_error()
            return False, f"File is locked or access denied ({ctypes.FormatError(code).strip()})."
        _kernel32.CloseHandle(handle)
        return True, ""
    try:
        with open(p, "r+b"):
            return True, ""
    except OSError as exc:
        return False, str(exc)


class NativeTruncatableFile:
    """64-bit random-access file handle with Win32 SetFilePointerEx + SetEndOfFile truncation."""

    def __init__(self, path: str | os.PathLike[str], writable: bool = False, clear_ro: bool = False):
        self.path = str(path)
        self.writable = writable
        self._closed = False
        self._handle: Any = None
        self._pyfile: Any = None

        if writable and clear_ro and is_read_only(self.path):
            clear_read_only(self.path)

        if IS_WINDOWS:
            access = GENERIC_READ | (GENERIC_WRITE if writable else 0)
            share = FILE_SHARE_READ if writable else (FILE_SHARE_READ | 0x00000002)  # allow read/write share when inspecting
            handle = _kernel32.CreateFileW(
                self.path,
                access,
                share,
                None,
                OPEN_EXISTING,
                FILE_FLAG_RANDOM_ACCESS,
                None,
            )
            if handle == INVALID_HANDLE_VALUE or handle is None:
                _raise_win_error(f"Failed to open {self.path}")
            self._handle = handle
        else:
            mode = "r+b" if writable else "rb"
            self._pyfile = open(self.path, mode, buffering=0)

    def size(self) -> int:
        if self._closed:
            return 0
        if IS_WINDOWS:
            li = ctypes.c_int64(0)
            if not _kernel32.GetFileSizeEx(self._handle, ctypes.byref(li)):
                _raise_win_error(f"GetFileSizeEx failed for {self.path}")
            return int(li.value)
        cur = self._pyfile.tell()
        self._pyfile.seek(0, os.SEEK_END)
        s = self._pyfile.tell()
        self._pyfile.seek(cur, os.SEEK_SET)
        return s

    def _seek(self, offset: int) -> None:
        if offset < 0:
            raise ValueError(f"Negative seek offset: {offset}")
        if IS_WINDOWS:
            new_pos = ctypes.c_int64(0)
            if not _kernel32.SetFilePointerEx(
                self._handle,
                ctypes.c_int64(offset),
                ctypes.byref(new_pos),
                FILE_BEGIN,
            ):
                _raise_win_error(f"SetFilePointerEx failed at {offset}")
        else:
            self._pyfile.seek(offset, os.SEEK_SET)

    def read_at(self, offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if self._closed:
            raise RuntimeError(f"File handle closed: {self.path}")
        self._seek(offset)
        if IS_WINDOWS:
            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                to_read = min(remaining, 16 * 1024 * 1024)
                buf = ctypes.create_string_buffer(to_read)
                got = wintypes.DWORD(0)
                if not _kernel32.ReadFile(self._handle, buf, to_read, ctypes.byref(got), None):
                    _raise_win_error(f"ReadFile failed on {self.path} at {offset}")
                if got.value == 0:
                    break
                chunks.append(buf.raw[: got.value])
                remaining -= got.value
            return b"".join(chunks)
        return self._pyfile.read(length)

    def write_at(self, offset: int, data: bytes) -> None:
        if not self.writable:
            raise PermissionError(f"File opened read-only: {self.path}")
        if self._closed:
            raise RuntimeError(f"File handle closed: {self.path}")
        self._seek(offset)
        if IS_WINDOWS:
            view = memoryview(data)
            written_total = 0
            total = len(data)
            while written_total < total:
                chunk = view[written_total : written_total + 16 * 1024 * 1024]
                chunk_bytes = chunk.tobytes() if not isinstance(chunk, bytes) else chunk
                wrote = wintypes.DWORD(0)
                if not _kernel32.WriteFile(
                    self._handle,
                    chunk_bytes,
                    len(chunk_bytes),
                    ctypes.byref(wrote),
                    None,
                ):
                    _raise_win_error(f"WriteFile failed on {self.path}")
                if wrote.value == 0:
                    raise OSError(f"Short write on {self.path}")
                written_total += wrote.value
        else:
            self._pyfile.write(data)

    def truncate(self, new_size: int) -> int:
        """Physically shrink (or resize) the file tail and return verified new size."""
        if not self.writable:
            raise PermissionError(f"File opened read-only: {self.path}")
        if new_size < 0:
            raise ValueError(f"Negative truncate size: {new_size}")
        if self._closed:
            raise RuntimeError(f"File handle closed: {self.path}")
        if IS_WINDOWS:
            self._seek(new_size)
            if not _kernel32.SetEndOfFile(self._handle):
                _raise_win_error(f"SetEndOfFile failed for {self.path} -> {new_size}")
            if not _kernel32.FlushFileBuffers(self._handle):
                _raise_win_error(f"FlushFileBuffers failed for {self.path}")
            return self.size()
        os.ftruncate(self._pyfile.fileno(), new_size)
        os.fsync(self._pyfile.fileno())
        return self.size()

    def flush(self) -> None:
        if self._closed or not self.writable:
            return
        if IS_WINDOWS:
            _kernel32.FlushFileBuffers(self._handle)
        else:
            self._pyfile.flush()
            os.fsync(self._pyfile.fileno())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if IS_WINDOWS:
            if self._handle is not None:
                _kernel32.CloseHandle(self._handle)
                self._handle = None
        else:
            if self._pyfile is not None:
                self._pyfile.close()
                self._pyfile = None

    def __enter__(self) -> "NativeTruncatableFile":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def atomic_write_json(path: str | os.PathLike[str], payload: dict[str, Any]) -> int:
    """Atomically write JSON via temp file + fsync + os.replace; return bytes written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    return len(raw)


def read_json(path: str | os.PathLike[str]) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def sanitize_rel_path(raw_name: str, dest_root: str | os.PathLike[str]) -> tuple[str, Path]:
    """Validate an archive entry path against Zip Slip, traversal, and Windows hazards."""
    if "\x00" in raw_name:
        raise ValueError(f"Null byte in archive entry path: {raw_name!r}")

    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Absolute path blocked for safety: {raw_name!r}")

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    clean_parts: list[str] = []
    for part in parts:
        if part == "..":
            raise ValueError(f"Parent directory traversal blocked: {raw_name!r}")
        if IS_WINDOWS:
            if _INVALID_WIN_CHARS.search(part):
                raise ValueError(f"Invalid Windows filename character in: {raw_name!r}")
            stripped = part.rstrip(" .")
            if not stripped:
                raise ValueError(f"Invalid empty Windows path segment in: {raw_name!r}")
            stem = stripped.split(".")[0].upper()
            if stem in _RESERVED_WIN_NAMES:
                raise ValueError(f"Reserved Windows device name blocked: {raw_name!r}")
            clean_parts.append(stripped)
        else:
            clean_parts.append(part)

    dest_real = os.path.realpath(str(dest_root))
    target_path = Path(dest_real, *clean_parts) if clean_parts else Path(dest_real)
    target_real = os.path.realpath(str(target_path))

    dest_cmp = os.path.normcase(dest_real)
    target_cmp = os.path.normcase(target_real)
    if target_cmp != dest_cmp and not target_cmp.startswith(dest_cmp.rstrip(os.sep) + os.sep):
        raise ValueError(f"Path escape blocked: {raw_name!r}")

    return "/".join(clean_parts), target_path


def cluster_round(byte_count: int, cluster_size: int) -> int:
    if byte_count <= 0:
        return 0
    cs = max(512, cluster_size)
    return ((byte_count + cs - 1) // cs) * cs


def format_bytes(n: int) -> str:
    sign = "-" if n < 0 else ""
    val = float(abs(n))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{sign}{int(val)} B"
            return f"{sign}{val:.2f} {unit}" if val < 10 else f"{sign}{val:.1f} {unit}"
        val /= 1024.0
    return f"{sign}{val:.1f} TB"
