# Changelog

All notable changes to **TailGlass** will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-20

### Added
- **Reverse Tail Truncation Engine (`engine/`)** using 64-bit Win32 `SetFilePointerEx`, `SetEndOfFile`, and `FlushFileBuffers` to shrink source archives progressively as verified files are written.
- **ZIP & ZIP64 Support** for `Stored`, `Deflate`, `BZip2`, `LZMA`, and `Zstandard` (via Python 3.14 stdlib `compression.zstd`), including bit-3 data descriptors and mismatched local vs. central-directory extra field lengths.
- **Raw Split Archive Support** (`.zip.001`/`.zip.002`/…, `.tar.001`) with automatic closure and deletion of fully consumed tail volumes.
- **Uncompressed TAR Support** with `ustar`, GNU LongName, and POSIX PAX extended header parsing.
- **Two-File Crash-Safe Journal** (`*.tailglass.manifest.json` + ~300 B `*.tailglass.state.json`) enabling safe pause/resume across crashes and restarts.
- **Standalone ZIP Rebuild** to turn any paused ZIP (single or split) back into a valid standalone archive containing all remaining unextracted entries.
- **Pre-Flight Disk Space Planner** with exact peak-overhead simulation (including NTFS cluster rounding), bottleneck entry detection, and adjustable safety reserve buffer (`256 MB`–`8 GB`).
- **Liquid-Glass & Heavy Glassmorphism Desktop UI** (`pywebview` + Edge WebView2) featuring 3 themes (*Obsidian Tide*, *Glacier Prism*, *Amber Dusk*), optical SVG refraction filters, live dual opposing progress bar, activity journal drawer, and accessible *How It Works* dialog.
- **Single-File Windows Executable Build** (`TailGlass.spec` + `build_exe.bat`) producing a ~13.5 MB portable `TailGlass.exe` with custom multi-resolution icon and headless `--self-test` verification mode.
- **Comprehensive Unit Test Suite** (13 tests covering codecs, ZIP64, split deletion, crash resume, ZIP rebuild, CRC32 safety, TAR PAX, Zip Slip blocking, and read-only handling).
- **GitHub Actions CI & Tag Release Workflows** for automated Windows testing and executable publishing.
