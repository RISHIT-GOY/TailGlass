# TailGlass Architecture

TailGlass is designed around a single core invariant: **never discard a byte of the source archive until the extracted output has been verified, atomically committed, and journaled to disk.**

---

## High-Level System Overview

```mermaid
flowchart LR
  subgraph UI["WebView2 Frontend (ui/)"]
    HTML["index.html + styles.css<br/>(Liquid Glass + SVG Refraction)"]
    JS["app.js<br/>(State Machine & Live Telemetry)"]
  end

  subgraph Bridge["Desktop Host (app.py)"]
    API["TailGlassAPI<br/>(pywebview JS Bridge)"]
  end

  subgraph Engine["Extraction Engine (engine/)"]
    PLAN["planner.py<br/>(Peak-Space Simulator)"]
    WORK["worker.py<br/>(Batch Scheduler & EMA Speed)"]
    JRN["journal.py<br/>(Manifest + Checkpoint)"]
    ZIP["zip_engine.py<br/>(ZIP/ZIP64 Parser & Rebuilder)"]
    TAR["tar_engine.py<br/>(ustar/GNU/PAX Scanner)"]
    VIO["archive_io.py<br/>(VirtualArchiveFile Split Mapper)"]
    WIN["win_fs.py<br/>(Win32 SetEndOfFile & Path Safety)"]
  end

  HTML <--> JS
  JS <-->|"pywebview bridge"| API
  API --> PLAN
  API --> WORK
  PLAN --> ZIP & TAR & VIO & WIN
  WORK --> ZIP & TAR & JRN & VIO & WIN
  ZIP & TAR --> VIO
  VIO --> WIN
```

---

## Why Reverse Tail Truncation?

Filesystems universally support **shortening a file from its end** (`SetEndOfFile` on Windows, `ftruncate` on POSIX) across **NTFS, exFAT, FAT32, APFS, and ext4**.

In contrast, **mid-file hole punching** (`FSCTL_SET_ZERO_DATA` on NTFS or `fallocate(FALLOC_FL_PUNCH_HOLE)` on Linux) requires sparse-file support, fails on exFAT/FAT32, and can fragment or silently allocate zeros on certain configurations.

Reverse tail truncation avoids sparse-file quirks altogether:

```
Standard Archive Layout (ZIP / ZIP64):
[Entry 0 @ off=0][Entry 1][Entry 2] ... [Entry N-1][Central Directory][EOCD]
                                                                       ▲
  1. Parse Central Directory & save immutable manifest ────────────────┘
  2. Truncate trailing Central Directory immediately (safe_end = cd_offset)
  3. Extract Entry N-1 ──► verify CRC32/size ──► checkpoint ──► SetEndOfFile(entry[N-1].header_offset)
  4. Extract Entry N-2 ──► verify CRC32/size ──► checkpoint ──► SetEndOfFile(entry[N-2].header_offset)
  ...
  k. Repeat down to byte 0, then unlink empty archive & delete journal.
```

For raw split sets (`game.zip.001`, `game.zip.002`, …), `VirtualArchiveFile` maps a single contiguous logical offset space across all ordered parts. Whenever `new_logical_tail <= volume.start_offset`, that trailing volume handle is closed and the file is immediately removed with `os.remove()`.

---

## Crash-Safe Commit Protocol

To guarantee resumability across power loss, crashes, or user cancellation without rewriting massive JSON arrays on every file, TailGlass uses a **two-file journal**:

1. **`*.tailglass.manifest.json`** *(immutable, written once before any truncation)*
   Stores archive metadata, ordered split volumes, archive comment, and every entry sorted **descending by `header_offset`**.
2. **`*.tailglass.state.json`** *(~300 bytes, replaced atomically per flush)*
   Stores `next_index`, `truncated_to`, cumulative counters, and elapsed duration. Rewriting ~300 bytes avoids O(N) churn even on 100,000+ file archives.

```mermaid
sequenceDiagram
  participant W as ExtractionWorker
  participant FS as Destination Disk
  participant J as State Checkpoint (~300 B)
  participant A as Archive (Win32 Handle)

  W->>FS: Stream entry i to ".name.pid.tgpart" (4 MB chunks)
  FS-->>W: Exact uncompressed bytes + running CRC32
  Note over W: Verify written == expected_size AND crc32 == expected_crc
  W->>FS: flush() + os.replace(tgpart -> target)
  W->>J: atomic_write_json(next_index = i+1) + os.fsync()
  Note over W,A: Batch flushed when >=16 MB freed, >=64 files, entry >=8 MB, pause, or tight disk
  W->>A: SetFilePointerEx(entry.header_offset) + SetEndOfFile() + FlushFileBuffers()
  W->>J: atomic_write_json(truncated_to = entry.header_offset) + os.fsync()
```

### Failure Recovery Matrix

| Crash Point | On-Disk State | Recovery on Resume |
| :--- | :--- | :--- |
| While writing `.tgpart` | `next_index` unchanged; archive untouched past `i` | Re-extracts entry `i` cleanly from intact archive |
| After `os.replace`, before checkpoint | Target file complete; `next_index` still `i` | Re-extracts and overwrites entry `i` idempotently |
| After checkpoint, before `SetEndOfFile` | `next_index = i+1`; `truncated_to > entry[i].header_offset` | Worker detects lag on startup and immediately truncates to `entry[i].header_offset` |
| CRC32 or size mismatch | `.tgpart` deleted; `next_index` unchanged | Worker halts in `error` state; archive tail is **never** truncated past the bad entry |

---

## Key Engine Modules

### `engine/win_fs.py`
- Direct `ctypes` bindings to `kernel32.dll` (`CreateFileW`, `SetFilePointerEx`, `GetFileSizeEx`, `SetEndOfFile`, `FlushFileBuffers`, `ReadFile`, `WriteFile`, `GetDiskFreeSpaceExW`, `GetDiskFreeSpaceW`, `GetVolumeInformationW`).
- Uses 64-bit `c_int64` offsets throughout for archives well beyond 4 GB.
- Enforces `sanitize_rel_path()` before extraction: blocks `..` traversal, drive-letter/UNC/absolute paths, null bytes, invalid Windows characters, trailing dots/spaces, and reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), followed by canonical `os.path.realpath()` prefix verification.

### `engine/zip_engine.py`
- Pure-Python parser reading EOCD, ZIP64 EOCD Locator (`PK\x06\x07`), ZIP64 EOCD Record (`PK\x06\x06`), and Central Directory (`PK\x01\x02`), including `0x0001` ZIP64 extra fields.
- Always reads the **Local File Header** (`PK\x03\x04`) at extraction time to compute `data_offset = header_offset + 30 + lfname_len + lextra_len` rather than assuming CD extra length matches LFH extra length.
- Supports `Stored` (0), `Deflate` (8), `BZip2` (12), `LZMA` (14, decoding APPNOTE §5.8.8 LZMA1 header directly via `lzma.FORMAT_RAW`), and `Zstandard` (93, via Python 3.14 `compression.zstd`).
- **`rebuild_valid_zip()`:** Reverses remaining entries (`entries[next_index:]`) back into ascending offset order, regenerates fresh Central Directory headers (stripping stale `0x0001` blocks and emitting new ZIP64 records as needed), appends EOCD + original archive comment at `truncated_to`, flushes, and deletes the journal — producing a valid standalone ZIP verified by Python's `zipfile.ZipFile.testzip()`.

### `engine/tar_engine.py`
- Scans 512-byte headers forward skipping payloads via offset jumps (`O(num_files)`), tracking preceding POSIX PAX (`x`) and GNU LongName (`L`) extension header start offsets as `entry.header_offset` so reverse truncation cleanly removes metadata together with payload blocks.

### `engine/planner.py`
- Simulates the exact batch-truncation algorithm (`>=16 MB` freed, `>=64` files, or single entry `>=8 MB`) accounting for filesystem cluster rounding (`ceil(size / cluster_size) * cluster_size`), estimated manifest size, same-drive vs. cross-drive behavior, and configurable safety reserve buffer.
- Samples a ~72-point curve powering the SVG melt-curve visualization in the UI.

### `engine/worker.py`
- Runs on a background daemon thread with a thread-safe snapshot dict (`get_status()`), exponential moving average throughput, ETA estimation, ring-buffered activity log (last 120 events), and safe pause/resume/rebuild transitions.

---

## Packaging Design

- `app.py` uses `pywebview 6.2.1` + the OS-installed **Microsoft Edge WebView2 Runtime** instead of bundling Chromium/Electron, producing a **13.52 MB** single-file executable (`dist/TailGlass.exe`).
- `sys._MEIPASS` resolution guarantees `ui/` and `assets/` load cleanly both from source and inside the frozen PyInstaller archive.
- `--self-test <report.json>` executes a headless end-to-end verification inside the compiled `.exe` (bundling check, `compression.zstd`, `pywebview`, drive detection, real ZIP reverse-tail extraction, and direct Win32 `SetEndOfFile` truncation).

---

## Fundamental Format Limitations

- **Single huge file inside a ZIP:** Peak extra space cannot drop below the uncompressed size of the largest single entry (plus safety buffer), because that entry cannot be truncated until its final byte is verified.
- **Solid/stream archives (`.7z`, `.rar`, `.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`):** Trailing bytes depend sequentially on decompression state starting at byte 0; these are rejected cleanly during preflight before modifying any file.
- **Native WinZip multi-disk splits (`.z01`/`.zip`):** Not yet supported; raw byte splits (`.zip.001`/`.zip.002`) are fully supported.
