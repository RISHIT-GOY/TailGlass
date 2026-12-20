"""Comprehensive test suite for TailGlass reverse tail truncation engine."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import stat
import struct
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from engine.archive_io import UnsupportedArchiveError, VirtualArchiveFile, detect_archive_volumes
from engine.journal import find_existing_session, journal_paths_for, save_manifest_and_initial_state
from engine.planner import build_plan
from engine.win_fs import NativeTruncatableFile, sanitize_rel_path
from engine.worker import ExtractionWorker
from engine.zip_engine import extract_zip_entry, parse_zip_directory


def _wait_worker(worker: ExtractionWorker, timeout: float = 15.0) -> dict:
    import time
    end = time.monotonic() + timeout
    while worker.is_busy() and time.monotonic() < end:
        time.sleep(0.02)
    return worker.get_status()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TailGlassEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tailglass_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_win32_truncate_monotonically_shrinks_file(self) -> None:
        p = self.tmp / "shrink.bin"
        p.write_bytes(b"A" * (5 * 1024 * 1024))
        sizes = []
        with NativeTruncatableFile(p, writable=True) as f:
            for target in (4 * 1024 * 1024, 2 * 1024 * 1024 + 123, 512, 0):
                sizes.append(f.truncate(target))
        self.assertEqual(sizes, [4 * 1024 * 1024, 2 * 1024 * 1024 + 123, 512, 0])
        self.assertEqual(p.stat().st_size, 0)

    def test_zip_all_compression_methods(self) -> None:
        arc = self.tmp / "codecs.zip"
        dest = self.tmp / "out_codecs"
        payloads: dict[str, bytes] = {
            "empty.txt": b"",
            "dirs/sub/stored.bin": os.urandom(300_000),
            "deflated.txt": (b"The quick brown fox jumps over the lazy dog!\n" * 4000),
            "bzip2.log": (b"TailGlass reverse-tail truncation test line 123456\n" * 3500),
            "lzma_data.txt": (b"LZMA compression check payload ABCDEFGHIJ\n" * 3000),
            "zstd_data.txt": (b"Zstandard Python 3.14 native payload!\n" * 3500),
            "unicode_日本語/résumé.txt": "Héllo Wörld — 液体ガラス".encode("utf-8"),
        }
        methods = {
            "empty.txt": zipfile.ZIP_STORED,
            "dirs/sub/stored.bin": zipfile.ZIP_STORED,
            "deflated.txt": zipfile.ZIP_DEFLATED,
            "bzip2.log": zipfile.ZIP_BZIP2,
            "lzma_data.txt": zipfile.ZIP_LZMA,
            "zstd_data.txt": zipfile.ZIP_ZSTANDARD,
            "unicode_日本語/résumé.txt": zipfile.ZIP_DEFLATED,
        }
        with zipfile.ZipFile(arc, "w") as zf:
            for name, data in payloads.items():
                zf.writestr(name, data, compress_type=methods[name])

        plan = build_plan(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertEqual(plan["format"], "zip")
        self.assertEqual(plan["total_entries"], len(payloads))
        self.assertTrue(plan["can_fit"])

        worker = ExtractionWorker()
        res = worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertTrue(res["ok"])
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertFalse(arc.exists(), "Source archive should be consumed and deleted.")
        self.assertIsNone(find_existing_session(str(arc)))

        for name, expected in payloads.items():
            actual = (dest / name).read_bytes()
            self.assertEqual(_sha256_bytes(actual), _sha256_bytes(expected), f"Mismatch in {name}")

    def test_zip_differing_local_and_cd_extra_lengths(self) -> None:
        """Classic ZIP gotcha: Local Header extra length != Central Directory extra length."""
        arc = self.tmp / "extra_diff.zip"
        dest = self.tmp / "out_extra"
        body = b"Hello reverse tail truncation!" * 200
        comp = zlib.compress(body)[2:-4]
        crc = zlib.crc32(body) & 0xFFFFFFFF
        fname = b"nested/file.txt"
        local_extra = b"\xAA\xBB\x04\x001234"  # 8 bytes in LFH
        cd_extra = b""  # 0 bytes in CD

        lfh = struct.pack(
            "<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 8, 0, 0x5421, crc, len(comp), len(body), len(fname), len(local_extra)
        ) + fname + local_extra
        cd_offset = len(lfh) + len(comp)
        cd = struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02", 20, 20, 0, 8, 0, 0x5421, crc, len(comp), len(body),
            len(fname), len(cd_extra), 0, 0, 0, 0, 0,
        ) + fname + cd_extra
        eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(cd), cd_offset, 0)
        arc.write_bytes(lfh + comp + cd + eocd)

        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertEqual((dest / "nested" / "file.txt").read_bytes(), body)

    def test_physical_truncation_order_and_crash_resume(self) -> None:
        """Manually extract 2 tail entries, truncate, simulate crash, then resume to completion."""
        arc = self.tmp / "resume.zip"
        dest = self.tmp / "out_resume"
        files = {f"part_{i}.bin": bytes([65 + i]) * 1_500_000 for i in range(5)}
        with zipfile.ZipFile(arc, "w", compression=zipfile.ZIP_STORED) as zf:
            for k, v in files.items():
                zf.writestr(k, v)

        orig_size = arc.stat().st_size
        fmt, vols, primary = detect_archive_volumes(arc)
        with VirtualArchiveFile(vols, writable=False) as ro:
            parsed = parse_zip_directory(ro, dest_dir=str(dest))

        mp, sp = journal_paths_for(primary, str(dest))
        manifest = {
            "format": fmt,
            "is_zip64": parsed["is_zip64"],
            "primary_archive": primary,
            "dest_dir": str(dest),
            "safety_buffer": 64 * 1024 * 1024,
            "volumes": [{"path": v.path, "start": v.start, "size": v.original_size} for v in vols],
            "original_total_size": orig_size,
            "cd_offset": parsed["cd_offset"],
            "archive_comment_b64": parsed["archive_comment_b64"],
            "methods_used": parsed["methods_used"],
            "entries": parsed["entries"],
        }
        state = save_manifest_and_initial_state(mp, sp, manifest, initial_truncated_to=orig_size)

        # Extract the 2 tail-most entries and truncate
        with VirtualArchiveFile(vols, writable=True) as rw:
            rw.truncate(parsed["cd_offset"])
            state["truncated_to"] = parsed["cd_offset"]
            for i in range(2):
                e = manifest["entries"][i]
                written = extract_zip_entry(rw, e, str(dest), state["truncated_to"], lambda: False, lambda _n: None)
                state["next_index"] = i + 1
                state["extracted_files"] += 1
                state["extracted_bytes"] += written
                tr = rw.truncate(e["header_offset"])
                state["truncated_to"] = e["header_offset"]
                state["freed_bytes"] += tr["bytes_freed"]
                from engine.journal import save_checkpoint
                save_checkpoint(sp, state)

        mid_size = arc.stat().st_size
        self.assertLess(mid_size, orig_size * 0.7, "Physical file on disk MUST have shrunk after 2 entries.")

        # Verify planner detects resumable session cleanly
        plan = build_plan(str(arc))
        self.assertEqual(plan["mode"], "resume")
        self.assertEqual(plan["remaining_entries"], 3)
        self.assertTrue(plan["can_rebuild_zip"])

        # Resume using worker
        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertFalse(arc.exists())
        for k, v in files.items():
            self.assertEqual((dest / k).read_bytes(), v)

    def test_rebuild_valid_zip_from_paused_session(self) -> None:
        arc = self.tmp / "partial.zip"
        dest = self.tmp / "out_partial"
        files = {f"chunk_{i}.txt": (f"Content for chunk {i}!\n" * 8000).encode() for i in range(5)}
        with zipfile.ZipFile(arc, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.comment = b"tailglass-comment"
            for k, v in files.items():
                zf.writestr(k, v)

        fmt, vols, primary = detect_archive_volumes(arc)
        with VirtualArchiveFile(vols, writable=False) as ro:
            parsed = parse_zip_directory(ro, dest_dir=str(dest))

        mp, sp = journal_paths_for(primary, str(dest))
        manifest = {
            "format": fmt,
            "is_zip64": parsed["is_zip64"],
            "primary_archive": primary,
            "dest_dir": str(dest),
            "safety_buffer": 64 * 1024 * 1024,
            "volumes": [{"path": v.path, "start": v.start, "size": v.original_size} for v in vols],
            "original_total_size": arc.stat().st_size,
            "cd_offset": parsed["cd_offset"],
            "archive_comment_b64": parsed["archive_comment_b64"],
            "methods_used": parsed["methods_used"],
            "entries": parsed["entries"],
        }
        state = save_manifest_and_initial_state(mp, sp, manifest, initial_truncated_to=arc.stat().st_size)

        extracted_names = set()
        with VirtualArchiveFile(vols, writable=True) as rw:
            rw.truncate(parsed["cd_offset"])
            state["truncated_to"] = parsed["cd_offset"]
            for i in range(2):
                e = manifest["entries"][i]
                extract_zip_entry(rw, e, str(dest), state["truncated_to"], lambda: False, lambda _n: None)
                extracted_names.add(e["name"])
                state["next_index"] = i + 1
                rw.truncate(e["header_offset"])
                state["truncated_to"] = e["header_offset"]
                from engine.journal import save_checkpoint
                save_checkpoint(sp, state)

        # Now rebuild the remaining 3 entries into a valid standalone ZIP!
        worker = ExtractionWorker()
        res = worker.rebuild_zip(str(arc))
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(res["rebuilt_entries"], 3)
        self.assertIsNone(find_existing_session(str(arc)))

        # Validate using Python's standard zipfile library!
        with zipfile.ZipFile(arc, "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(zf.comment, b"tailglass-comment")
            rem_names = set(zf.namelist())
            self.assertEqual(rem_names, set(files.keys()) - extracted_names)
            for name in rem_names:
                self.assertEqual(zf.read(name), files[name])

    def test_split_raw_zip_volumes_deleted_as_tail_shrinks(self) -> None:
        base_zip = self.tmp / "big_src.zip"
        dest = self.tmp / "out_split"
        files = {f"asset_{i}.pak": os.urandom(600_000) for i in range(6)}
        with zipfile.ZipFile(base_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            for k, v in files.items():
                zf.writestr(k, v)

        raw = base_zip.read_bytes()
        base_zip.unlink()

        part_size = 1_000_000
        parts = []
        for idx, start in enumerate(range(0, len(raw), part_size), start=1):
            vp = self.tmp / f"game.zip.{idx:03d}"
            vp.write_bytes(raw[start : start + part_size])
            parts.append(vp)
        self.assertGreaterEqual(len(parts), 3)

        plan = build_plan(str(parts[0]), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertEqual(plan["volume_count"], len(parts))

        worker = ExtractionWorker()
        worker.start(str(parts[0]), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertEqual(st["volumes_deleted"], len(parts))
        for vp in parts:
            self.assertFalse(vp.exists(), f"Split volume {vp.name} should be deleted.")
        for k, v in files.items():
            self.assertEqual((dest / k).read_bytes(), v)

    def test_corrupted_crc_does_not_truncate_archive(self) -> None:
        arc = self.tmp / "corrupt.zip"
        dest = self.tmp / "out_corrupt"
        with zipfile.ZipFile(arc, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("good.txt", b"first good file")
            zf.writestr("bad.txt", b"corrupt me please!")

        # Flip one byte inside "bad.txt" payload while preserving headers & EOCD
        data = bytearray(arc.read_bytes())
        target_pos = data.find(b"corrupt me")
        self.assertGreater(target_pos, 0)
        data[target_pos] ^= 0xFF
        arc.write_bytes(bytes(data))

        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "error")
        self.assertIn("CRC32", st["error"])
        # Critical safety invariant: bad.txt bytes MUST NOT be wiped past header_offset!
        self.assertTrue(arc.exists())
        self.assertGreater(arc.stat().st_size, 10)
        # First good file should NOT have been lost, and no .tgpart left around
        self.assertEqual(list(dest.rglob("*.tgpart")), [])

    def test_tar_with_pax_long_names_reverse_tail(self) -> None:
        arc = self.tmp / "bundle.tar"
        dest = self.tmp / "out_tar"
        long_path = "assets/" + ("very_long_segment_" * 7) + "texture.bin"
        files = {
            "readme.txt": b"Tar reverse tail extraction works!",
            long_path: os.urandom(250_000),
            "sub/small.cfg": b"key=value\n",
        }
        with tarfile.open(arc, "w", format=tarfile.PAX_FORMAT) as tf:
            for name, content in files.items():
                ti = tarfile.TarInfo(name=name)
                ti.size = len(content)
                tf.addfile(ti, io.BytesIO(content))

        plan = build_plan(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertEqual(plan["format"], "tar")
        self.assertEqual(plan["total_entries"], 3)

        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertFalse(arc.exists())
        for name, expected in files.items():
            self.assertEqual((dest / name).read_bytes(), expected)

    def test_zip_slip_and_reserved_windows_names_blocked(self) -> None:
        dest = self.tmp / "safe_root"
        dest.mkdir()
        for bad in ("../evil.txt", "a/../../escape.txt", "C:/Windows/win.ini", "/etc/passwd", "CON", "folder/NUL.txt", "bad\x00name"):
            with self.assertRaises(ValueError, msg=f"Should block unsafe path: {bad!r}"):
                sanitize_rel_path(bad, dest)

        # Preflight rejects archive containing traversal without modifying it
        evil_zip = self.tmp / "evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../escape.txt", b"nope")
        with self.assertRaises(ValueError):
            build_plan(str(evil_zip), str(dest))
        self.assertTrue(evil_zip.exists())

    def test_unsupported_formats_rejected_cleanly(self) -> None:
        for fname in ("game.7z", "game.rar", "backup.tar.gz", "data.tar.zst", "split.z01"):
            p = self.tmp / fname
            p.write_bytes(b"placeholder")
            with self.assertRaises(UnsupportedArchiveError):
                detect_archive_volumes(p)

    def test_read_only_archive_handled_cleanly(self) -> None:
        arc = self.tmp / "ro.zip"
        dest = self.tmp / "out_ro"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("hello.txt", b"readonly-ok")
        os.chmod(arc, stat.S_IREAD)
        plan = build_plan(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertTrue(plan["read_only_warning"])

        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertEqual((dest / "hello.txt").read_bytes(), b"readonly-ok")

    def test_zip64_eocd_and_data_descriptor_flag(self) -> None:
        """Verify ZIP64 EOCD/Locator parsing + bit-3 data-descriptor streaming entry."""
        arc = self.tmp / "z64.zip"
        dest = self.tmp / "out_z64"
        body = b"ZIP64 streaming reverse-tail test!\n" * 500
        comp = zlib.compress(body)[2:-4]
        crc = zlib.crc32(body) & 0xFFFFFFFF
        fname = b"big/entry.dat"

        # Local header with bit 3 set (zeroed CRC/sizes) + trailing data descriptor
        lfh = struct.pack(
            "<4sHHHHHIIIHH", b"PK\x03\x04", 45, 0x0008, 8, 0, 0x5421, 0, 0, 0, len(fname), 0
        ) + fname
        dd = struct.pack("<4sIQQ", b"PK\x07\x08", crc, len(comp), len(body))
        cd_offset = len(lfh) + len(comp) + len(dd)

        # CD entry using 0xFFFFFFFF sentinels + ZIP64 extra field (0x0001)
        z64_extra = struct.pack("<HHQQ", 0x0001, 16, len(body), len(comp))
        cd = struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02", 45, 45, 0x0008, 8, 0, 0x5421, crc, 0xFFFFFFFF, 0xFFFFFFFF,
            len(fname), len(z64_extra), 0, 0, 0, 0, 0,
        ) + fname + z64_extra
        cd_size = len(cd)
        z64_eocd_off = cd_offset + cd_size
        z64_eocd = struct.pack(
            "<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, cd_size, cd_offset
        )
        z64_loc = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_off, 1)
        eocd = struct.pack(
            "<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0
        )
        arc.write_bytes(lfh + comp + dd + cd + z64_eocd + z64_loc + eocd)

        plan = build_plan(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        self.assertTrue(plan["is_zip64"])
        self.assertEqual(plan["total_entries"], 1)

        worker = ExtractionWorker()
        worker.start(str(arc), str(dest), safety_buffer=64 * 1024 * 1024)
        st = _wait_worker(worker)
        self.assertEqual(st["phase"], "completed", st.get("error"))
        self.assertEqual((dest / "big" / "entry.dat").read_bytes(), body)
        self.assertFalse(arc.exists())

    def test_split_archive_rebuild_valid_zip(self) -> None:
        """Rebuild valid ZIP on a paused multi-volume split archive where tail part was deleted."""
        base_zip = self.tmp / "src_rb.zip"
        dest = self.tmp / "out_rb_split"
        files = {f"f_{i}.bin": os.urandom(500_000) for i in range(6)}
        with zipfile.ZipFile(base_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            for k, v in files.items():
                zf.writestr(k, v)
        raw = base_zip.read_bytes()
        base_zip.unlink()

        part_size = 900_000
        parts = []
        for idx, start in enumerate(range(0, len(raw), part_size), start=1):
            vp = self.tmp / f"split.zip.{idx:03d}"
            vp.write_bytes(raw[start : start + part_size])
            parts.append(vp)

        fmt, vols, primary = detect_archive_volumes(parts[0])
        with VirtualArchiveFile(vols, writable=False) as ro:
            parsed = parse_zip_directory(ro, dest_dir=str(dest))

        mp, sp = journal_paths_for(primary, str(dest))
        manifest = {
            "format": fmt,
            "is_zip64": parsed["is_zip64"],
            "primary_archive": primary,
            "dest_dir": str(dest),
            "safety_buffer": 64 * 1024 * 1024,
            "volumes": [{"path": v.path, "start": v.start, "size": v.original_size} for v in vols],
            "original_total_size": len(raw),
            "cd_offset": parsed["cd_offset"],
            "archive_comment_b64": parsed["archive_comment_b64"],
            "methods_used": parsed["methods_used"],
            "entries": parsed["entries"],
        }
        state = save_manifest_and_initial_state(mp, sp, manifest, initial_truncated_to=len(raw))
        extracted = set()
        with VirtualArchiveFile(vols, writable=True) as rw:
            rw.truncate(parsed["cd_offset"])
            state["truncated_to"] = parsed["cd_offset"]
            for i in range(3):
                e = manifest["entries"][i]
                extract_zip_entry(rw, e, str(dest), state["truncated_to"], lambda: False, lambda _n: None)
                extracted.add(e["name"])
                state["next_index"] = i + 1
                rw.truncate(e["header_offset"])
                state["truncated_to"] = e["header_offset"]
                from engine.journal import save_checkpoint
                save_checkpoint(sp, state)

        # Trailing split volumes should already be deleted
        self.assertFalse(parts[-1].exists())

        worker = ExtractionWorker()
        res = worker.rebuild_zip(str(parts[0]))
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(res["rebuilt_entries"], 3)

        # Re-combine living split parts and verify with Python zipfile.testzip()
        combined = b"".join(p.read_bytes() for p in parts if p.exists())
        with zipfile.ZipFile(io.BytesIO(combined), "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(set(zf.namelist()), set(files.keys()) - extracted)
            for name in zf.namelist():
                self.assertEqual(zf.read(name), files[name])


if __name__ == "__main__":
    unittest.main()
