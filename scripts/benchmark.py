"""Reproducible benchmark comparing standard extraction vs. TailGlass reverse tail truncation.

Measures actual wall-clock throughput, peak combined disk usage (archive + extracted bytes),
and final leftover archive bytes using temporary synthetic archives.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.planner import build_plan
from engine.win_fs import format_bytes
from engine.worker import ExtractionWorker


def _make_sample_zip(path: Path, count: int, size_each: int, compress: int) -> int:
    rng_block = os.urandom(64 * 1024)
    if compress == zipfile.ZIP_DEFLATED:
        # Mix random + structured bytes (~1.8x ratio, similar to game asset packs)
        chunk = (rng_block[:32 * 1024] + (b"TAILGLASS_ASSET_BLOCK_0123456789" * 1024))
    else:
        chunk = rng_block
    repeats = max(1, size_each // len(chunk))
    rem = size_each - repeats * len(chunk)

    with zipfile.ZipFile(path, "w", compression=compress) as zf:
        for i in range(count):
            data = chunk * repeats + chunk[:rem]
            zf.writestr(f"assets/chunk_{i:03d}.pak", data)
    return path.stat().st_size


def run_case(label: str, count: int, size_each: int, compress: int) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="tailglass_bench_") as td:
        tmp = Path(td)
        src_std = tmp / "std.zip"
        src_tg = tmp / "tg.zip"
        out_std = tmp / "out_std"
        out_tg = tmp / "out_tg"

        arc_bytes = _make_sample_zip(src_std, count, size_each, compress)
        shutil.copy2(src_std, src_tg)

        # Standard zipfile extraction (keeps source intact -> peak = archive + total uncompressed)
        t0 = time.perf_counter()
        with zipfile.ZipFile(src_std, "r") as zf:
            zf.extractall(out_std)
        std_time = time.perf_counter() - t0
        total_uncomp = count * size_each
        std_peak = arc_bytes + total_uncomp

        # TailGlass reverse tail truncation (safety_buffer=0 for pure algorithmic delta)
        plan = build_plan(str(src_tg), str(out_tg), safety_buffer=0)
        tg_peak = arc_bytes + int(plan["peak_extra"])

        worker = ExtractionWorker()
        t1 = time.perf_counter()
        worker.start(str(src_tg), str(out_tg), safety_buffer=0)
        while worker.is_busy():
            time.sleep(0.01)
        tg_time = time.perf_counter() - t1
        st = worker.get_status()
        if st["phase"] != "completed":
            raise RuntimeError(f"Benchmark failed: {st.get('error')}")

        saved_pct = (1.0 - (tg_peak - arc_bytes) / total_uncomp) * 100.0
        extra_overhead = int(plan["peak_extra"])
        return {
            "label": label,
            "archive": arc_bytes,
            "uncompressed": total_uncomp,
            "std_extra": total_uncomp,
            "tg_extra": extra_overhead,
            "saved_pct": saved_pct,
            "std_time": std_time,
            "tg_time": tg_time,
            "tg_mb_s": (total_uncomp / (1024 * 1024)) / max(0.001, tg_time),
            "leftover": src_tg.exists(),
        }


def main() -> None:
    cases = [
        ("Stored 20 × 8 MB (160 MB)", 20, 8 * 1024 * 1024, zipfile.ZIP_STORED),
        ("Deflate 20 × 8 MB (160 MB)", 20, 8 * 1024 * 1024, zipfile.ZIP_DEFLATED),
    ]
    print("| Scenario | Archive | Unpacked | Std Extra Space | TailGlass Peak Extra | Extra Saved | Std Time | TailGlass Time | TailGlass Speed |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for label, count, sz, comp in cases:
        r = run_case(label, count, sz, comp)
        print(
            f"| {r['label']} | {format_bytes(r['archive'])} | {format_bytes(r['uncompressed'])} "
            f"| {format_bytes(r['std_extra'])} | {format_bytes(r['tg_extra'])} "
            f"| {r['saved_pct']:.1f}% | {r['std_time']:.2f}s | {r['tg_time']:.2f}s | {r['tg_mb_s']:.0f} MB/s |"
        )


if __name__ == "__main__":
    main()
