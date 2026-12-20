# Security Policy

## Reporting a Vulnerability

If you discover a security issue (such as a path traversal bypass, symlink escape, archive parsing crash, or data-loss race condition), please **do not** open a public issue with exploit details.

Instead, report it privately via **GitHub Security Advisories** (*Security → Advisories → Report a vulnerability* in this repository) with:

- A minimal reproduction archive or script
- Your Windows version and Python/TailGlass version
- Expected vs. actual behavior

## Security & Safety Design

TailGlass enforces the following hardening measures during preflight and extraction:

- **Zip Slip & Traversal Protection:** `engine.win_fs.sanitize_rel_path()` rejects `..` segments, absolute paths, drive-letter prefixes (`C:`), null bytes, invalid Windows characters, and reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), and verifies canonical `os.path.realpath()` containment inside the destination directory.
- **Data Integrity Guard:** ZIP entries are verified against both uncompressed byte count and CRC32 before `SetEndOfFile` ever shrinks the archive tail.
- **Offline / Local-Only:** TailGlass makes zero network requests, collects no telemetry, and runs entirely locally.
- **Binary Trust:** Official executables should be built from source via `build_exe.bat` or verified from GitHub Releases produced by `.github/workflows/release.yml`.

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `1.0.x` | Yes |
