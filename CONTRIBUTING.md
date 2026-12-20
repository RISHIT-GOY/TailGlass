# Contributing to TailGlass

Thank you for your interest in contributing! TailGlass is intentionally small, zero-bloat, and dependency-light.

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\activate
python -m pip install -r requirements-dev.txt
```

## Running Tests & Verification

```powershell
# Compile check
python -m py_compile app.py engine/*.py scripts/*.py

# Full unit test suite
python -m unittest discover -s tests -v

# Reproducible throughput & peak-space benchmark
python scripts\benchmark.py

# Lint (optional, via ruff)
ruff check .
```

## Building the Windows Executable

```powershell
.\build_exe.bat
.\dist\TailGlass.exe --self-test selftest.json
```

## Core Safety Invariants (Please Do Not Break)

Because TailGlass **destructively consumes** the source archive during extraction, every pull request touching `engine/` must preserve these guarantees:

1. **Journal before truncation:** The immutable manifest and initial checkpoint must be fsynced before any byte is removed from the archive.
2. **Verify before commit:** Entries stream to a temporary `.tgpart` file, pass exact size (and CRC32 for ZIP) checks, and atomically replace the destination path *before* advancing `next_index`.
3. **Checkpoint before `SetEndOfFile`:** Always fsync the updated checkpoint before physically truncating the tail.
4. **Preflight path safety:** Every archive entry path must pass `sanitize_rel_path()` before extraction starts.
5. **No silent fallbacks on unsupported formats:** Reject solid/single-stream archives (`.7z`, `.rar`, `.tar.gz`, etc.) and encrypted entries cleanly during preflight.

## Pull Requests

- Keep changes focused and add unit tests in `tests/test_engine.py` for any engine behavior change.
- For UI changes (`ui/`), verify contrast and layout at `1060×700` across *Obsidian Tide*, *Glacier Prism*, and *Amber Dusk*.
- Never commit build artifacts (`dist/`, `build/`, `*.exe`, `.venv/`).
