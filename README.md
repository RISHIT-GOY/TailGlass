<div align="center">

<img src="assets/tailglass-logo.png" alt="TailGlass Logo" width="116" height="116" />

# TailGlass

**A lightweight Windows liquid-glass archive extractor that eliminates the 2× disk-space problem using crash-safe reverse tail truncation.**

![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4?style=flat-square&logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/python-3.14%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Bundle](https://img.shields.io/badge/portable%20exe-13.5%20MB-22d3ee?style=flat-square)
![Tests](https://img.shields.io/badge/unit%20tests-13%20passing-10b981?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-8b5cf6?style=flat-square)

[Quick Start](#quick-start) · [Screenshots](#screenshots) · [How It Works](#how-it-works) · [Benchmarks](#benchmarks) · [Architecture](docs/ARCHITECTURE.md)

</div>

---

## Why TailGlass?

Standard extractors (7-Zip, WinRAR, Windows Explorer, `unzip`) keep the source archive completely intact until the final file finishes — so extracting a **100 GB game archive** requires **~200 GB of free space** temporarily.

**TailGlass peels archives from the end backward.** After each entry is streamed, verified (CRC32 + exact uncompressed size), and committed via a crash-safe checkpoint, TailGlass physically shrinks the tail of the archive using **Win32 `SetFilePointerEx` + `SetEndOfFile`** — immediately returning freed disk blocks to the OS without relying on fragile sparse-file hole punching.

| Metric | Standard Extractor | TailGlass (Reverse-Tail) |
| :--- | :--- | :--- |
| **100 GB archive → 100 GB files** | ~200 GB peak total | **~100 GB + largest single file** |
| **Filesystem compatibility** | Any | **NTFS, exFAT, FAT32** *(no sparse-file quirk)* |
| **Crash / power-loss safety** | Archive untouched | **Two-file fsynced journal + atomic `.tgpart`** |
| **Mid-extraction recovery** | Restart from 0% | **Resume anytime or Rebuild Valid ZIP** |
| **Desktop bundle size** | — | **13.5 MB** *(uses OS WebView2, zero Electron bloat)* |

---

## Screenshots

<p align="center">
  <img src="docs/screenshots/obsidian-drop.png" alt="TailGlass Drop Portal — Obsidian Tide" width="49%" />
  <img src="docs/screenshots/obsidian-planner.png" alt="TailGlass Pre-Flight Planner — Obsidian Tide" width="49%" />
</p>
<p align="center">
  <img src="docs/screenshots/obsidian-extract.png" alt="TailGlass Live Reverse-Tail Extraction" width="49%" />
  <img src="docs/screenshots/glacier-planner.png" alt="TailGlass Pre-Flight Planner — Glacier Prism Light Theme" width="49%" />
</p>

> *Top:* Drop Portal & Pre-Flight Planner (**Obsidian Tide**). *Bottom:* Live dual opposing progress bar & **Glacier Prism** light frosted theme (a third **Amber Dusk** theme is also built in). Screenshots rendered directly from `ui/` using representative mock archive data.

---

## Key Features

- **True Reverse Tail Truncation** — Direct 64-bit `kernel32.dll` bindings (`SetFilePointerEx`, `SetEndOfFile`, `FlushFileBuffers`) handle archives far beyond 4 GB.
- **Pre-Flight Disk Space Planner** — Simulates batch tail truncation against your drive's real cluster size, compares Standard vs. TailGlass headroom side by side, plots the melt curve, highlights the largest bottleneck entry, and lets you adjust the safety reserve (`256 MB`–`8 GB`).
- **Crash-Safe Two-File Journal** — Writes an immutable `*.tailglass.manifest.json` once and updates a tiny ~300 B `*.tailglass.state.json` checkpoint atomically before every truncation — zero O(N) rewrites on 100,000+ file archives.
- **Standalone ZIP Rebuild** — Changed your mind mid-extraction? Rebuilds a valid standalone ZIP (with ZIP64 when needed) from the remaining unextracted entries at the current tail, verified against Python's `zipfile.ZipFile.testzip()`.
- **Multi-Volume Split Support** — Treats raw splits (`.zip.001`, `.zip.002`, …, `.tar.001`) as a single virtual byte stream and closes/deletes consumed tail parts immediately.
- **Hardened & Local-Only** — Blocks Zip Slip (`../`), absolute/drive paths, null bytes, and Windows reserved device names (`CON`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`). Zero network calls, zero telemetry.
- **Liquid-Glass Desktop UI** — Frameless WebView2 window with fluid `<canvas>` backdrop, SVG optical refraction filters (`feTurbulence` + `feDisplacementMap`), heavy multi-layer `backdrop-filter` blur, cursor-tracking specular sheen, activity journal drawer, and accessible keyboard controls.

---

## Supported Formats

| Format | Supported | Notes |
| :--- | :---: | :--- |
| **ZIP & ZIP64** (`Stored`, `Deflate`, `BZip2`, `LZMA`, `Zstandard`) | Yes | Uses Python 3.14 stdlib `compression.zstd`; handles bit-3 data descriptors & mismatched LFH/CD extra fields |
| **Raw split archives** (`.zip.001`, `.tar.001`, …) | Yes | Consumed tail volumes are deleted immediately |
| **Uncompressed TAR** (`ustar`, GNU LongName, POSIX PAX) | Yes | O(N) forward header scan, reverse-tail extraction |
| **Solid / stream formats** (`.7z`, `.rar`, `.tar.gz`, `.tar.xz`, `.tar.zst`) | No | Trailing bytes depend on state from byte 0; cleanly rejected during preflight |
| **Encrypted ZIP entries** | No | Detected and rejected cleanly before modifying any byte |
| **Native WinZip multi-disk splits** (`.z01`/`.zip`) | No | Use raw `.zip.001` splits instead |

> **Important:** In-place extraction **consumes and deletes the source archive**. If you need to keep the original compressed file, use a standard extractor. Also note that peak extra space cannot drop below the size of the single largest file inside the archive.

---

## Benchmarks

Measured via [`scripts/benchmark.py`](scripts/benchmark.py) on Windows 10 NTFS (Python 3.14.6, synthetic 20 × 8 MB archives, `safety_buffer=0` to isolate algorithmic peak overhead):

| Scenario | Archive | Unpacked | Std Extra Space | TailGlass Peak Extra | Extra Saved | Std Time | TailGlass Time | TailGlass Speed |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stored 20 × 8 MB (160 MB) | 160.0 MB | 160.0 MB | 160.0 MB | **8.00 MB** | **95.0%** | 0.33s | 1.89s | 85 MB/s |
| Deflate 20 × 8 MB (160 MB) | 80.7 MB | 160.0 MB | 160.0 MB | **83.4 MB** | **47.9%** | 0.65s | 1.16s | 138 MB/s |

**Why is TailGlass slightly slower than raw `zipfile`?** After every 8 MB+ entry (or 16 MB / 64-file batch), TailGlass intentionally flushes the destination file, writes + `os.fsync()`s the checkpoint, and calls Win32 `SetEndOfFile()` + `FlushFileBuffers()`. That durability trade-off guarantees a crash or power cut never discards unverified data. For the Deflate case above, peak *total* disk footprint stays right around **164 MB** instead of **241 MB** (saving ~100% of the source archive size on top of the final unpacked output).

Reproduce locally anytime:

```powershell
python scripts/benchmark.py
```

---

## Quick Start

### Option 1 — Portable Executable (No Python Required)
1. Download `TailGlass.exe` from the **Releases** tab (or build it yourself below).
2. Double-click `TailGlass.exe`, or pass an archive path directly:
   ```powershell
   .\TailGlass.exe "D:\Downloads\Game.zip"
   ```
3. Drag and drop any supported archive onto the window, review the pre-flight space plan, and click **Extract In-Place**.

*Requirement:* Windows 10/11 with the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/) (preinstalled on most Windows 10/11 systems).

### Option 2 — Run From Source
```powershell
git clone https://github.com/RISHIT_GOY/TailGlass.git
cd TailGlass
python -m venv .venv
.\.venv\Scripts\activate
python -m pip install -r requirements.txt
python app.py
```

You can also launch without a console window using [`TailGlass.bat`](TailGlass.bat).

### Option 3 — Build the Standalone `.exe`
```powershell
python -m pip install -r requirements-dev.txt
.\build_exe.bat
# Verify the compiled executable end-to-end:
.\dist\TailGlass.exe --self-test selftest.json
```

---

## Project Structure

```text
TailGlass/
├── app.py                     # pywebview desktop host, drag-and-drop hook & --self-test mode
├── TailGlass.spec             # PyInstaller single-file build specification
├── build_exe.bat              # One-click executable builder
├── TailGlass.bat              # Console-free source launcher
├── pyproject.toml             # PEP 621 metadata & Ruff configuration
├── requirements.txt           # Runtime dependency (pywebview)
├── requirements-dev.txt       # Dev/build dependencies (pyinstaller, pillow, ruff)
├── engine/
│   ├── __version__.py         # Single source of truth for version metadata
│   ├── win_fs.py              # Win32 64-bit SetEndOfFile, disk metrics & Zip Slip sanitizer
│   ├── archive_io.py          # Format sniffing & VirtualArchiveFile split-volume mapper
│   ├── journal.py             # Two-file crash-safe manifest + ~300 B checkpoint
│   ├── zip_engine.py          # Pure-Python ZIP/ZIP64 parser, extractor & standalone rebuilder
│   ├── tar_engine.py          # ustar / GNU LongName / POSIX PAX reverse-tail engine
│   ├── planner.py             # Exact batch-truncation peak-space simulator & curve sampler
│   └── worker.py              # Background thread controller, EMA throughput & pause/resume
├── ui/
│   ├── index.html             # Semantic markup & SVG optical refraction filter defs
│   ├── styles.css             # Heavy glassmorphism tokens, 3 themes & responsive layout
│   └── app.js                 # Ambient fluid canvas, melt curve renderer & live bridge
├── assets/
│   ├── generate_icon.py       # Anti-aliased Bezier icon & logo generator
│   ├── tailglass.ico          # Multi-resolution Windows app icon (16–256 px)
│   └── tailglass-logo.png     # 256×256 README/brand logo
├── scripts/
│   └── benchmark.py           # Reproducible space & throughput benchmark
├── tests/
│   └── test_engine.py         # 13 unit tests covering codecs, recovery & security invariants
├── docs/
│   ├── ARCHITECTURE.md        # System diagrams, commit protocol & module deep dive
│   └── screenshots/           # Rendered UI captures
└── .github/
    ├── workflows/ci.yml       # Windows CI: compile, ruff, unittest, build & EXE self-test
    ├── workflows/release.yml  # Tag-triggered EXE + SHA-256 GitHub Release automation
    ├── ISSUE_TEMPLATE/        # Bug report & feature request forms
    └── pull_request_template.md
```

---

## Testing & Verification

```powershell
python -m compileall -q app.py engine tests scripts assets
python -m unittest discover -s tests -v
```

All **13 unit tests** cover:
- Win32 monotonic `SetEndOfFile` tail truncation
- ZIP `Stored`, `Deflate`, `BZip2`, `LZMA`, and `Zstandard` extraction + SHA-256 integrity
- Mismatched Local File Header vs. Central Directory extra field lengths
- ZIP64 EOCD/Locator parsing and bit-3 data descriptors
- Physical mid-extraction truncation, simulated crash, and seamless resume
- Standalone ZIP rebuild on both single and split archives (validated via `zipfile.ZipFile.testzip()`)
- Raw split volume auto-deletion as tail retreats
- CRC32 corruption protection (verifies archive is **never** truncated past corrupted entry)
- Uncompressed TAR with POSIX PAX long names
- Zip Slip (`../`), drive-prefix, null-byte, and Windows reserved device-name rejection
- Unsupported format rejection & read-only archive attribute handling

---

## Roadmap

- Optional Windows Explorer right-click shell integration (*"Extract In-Place with TailGlass"*)
- Non-destructive NTFS sparse hole-punching opt-in for single huge files (>20 GB)
- macOS / Linux `ftruncate` backend validation and cross-platform builds
- Code-signing & winget manifest once public releases ship

---

## Contributing & Security

- See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, safety invariants, and PR guidelines.
- See [`SECURITY.md`](SECURITY.md) for path-hardening details and private vulnerability reporting.
- See [`CHANGELOG.md`](CHANGELOG.md) for release notes.

## License

Released under the [MIT License](LICENSE).
