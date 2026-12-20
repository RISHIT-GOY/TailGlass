"""TailGlass — Lightweight liquid-glass reverse-tail truncation extractor desktop app."""

from __future__ import annotations

import json
import os
import string
import sys
import threading
import time
from pathlib import Path
from typing import Any

import webview
from webview.dom import DOMEventHandler

from engine import __version__
from engine.archive_io import ArchiveError, UnsupportedArchiveError
from engine.journal import load_registered_sessions
from engine.planner import build_plan
from engine.win_fs import get_disk_space
from engine.worker import ExtractionWorker

APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
UI_INDEX = APP_DIR / "ui" / "index.html"


def _set_windows_app_id() -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TailGlass.ReverseTailExtractor")
        except Exception:
            pass


def _list_windows_drives() -> list[dict[str, Any]]:
    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                try:
                    info = get_disk_space(root)
                    if info["total"] > 0:
                        drives.append(info)
                except OSError:
                    continue
    else:
        drives.append(get_disk_space("/"))
    return drives


class TailGlassAPI:
    """Python bridge exposed to the liquid-glass WebView2 frontend."""

    def __init__(self, initial_archive: str | None = None) -> None:
        self._worker = ExtractionWorker()
        self._window: webview.Window | None = None
        self._maximized = False
        self._initial_archive = initial_archive

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def get_version(self) -> str:
        return __version__

    def get_initial_archive(self) -> str | None:
        path = self._initial_archive
        self._initial_archive = None
        return path

    def list_drives(self) -> list[dict[str, Any]]:
        return _list_windows_drives()

    def list_sessions(self) -> list[dict[str, Any]]:
        return load_registered_sessions()

    def pick_archive(self) -> str | None:
        if self._window is None:
            return None
        file_types = (
            "Supported Archives (*.zip;*.tar;*.001;*.0001)",
            "ZIP Archives (*.zip;*.zip.001)",
            "TAR Archives (*.tar;*.tar.001)",
            "All Files (*.*)",
        )
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=file_types,
        )
        if res and len(res) > 0:
            return str(res[0])
        return None

    def pick_session(self) -> str | None:
        if self._window is None:
            return None
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("TailGlass Session (*.tailglass.state.json;*.json)", "All Files (*.*)"),
        )
        if res and len(res) > 0:
            return str(res[0])
        return None

    def pick_folder(self, current_dir: str = "") -> str | None:
        if self._window is None:
            return None
        start_dir = current_dir if current_dir and os.path.isdir(current_dir) else ""
        res = self._window.create_file_dialog(
            webview.FileDialog.FOLDER,
            directory=start_dir,
        )
        if res and len(res) > 0:
            return str(res[0])
        return None

    def inspect_archive(
        self,
        archive_path: str,
        dest_dir: str | None = None,
        safety_buffer: int = 1024 * 1024 * 1024,
    ) -> dict[str, Any]:
        try:
            plan = build_plan(archive_path, dest_dir=dest_dir, safety_buffer=safety_buffer)
            return {"ok": True, "plan": plan}
        except (UnsupportedArchiveError, ArchiveError, ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Unexpected inspection error: {exc}"}

    def start_extraction(
        self,
        archive_path: str,
        dest_dir: str | None = None,
        safety_buffer: int = 1024 * 1024 * 1024,
    ) -> dict[str, Any]:
        return self._worker.start(archive_path, dest_dir=dest_dir, safety_buffer=safety_buffer)

    def pause_extraction(self) -> dict[str, Any]:
        return self._worker.pause()

    def rebuild_zip(self, archive_path: str) -> dict[str, Any]:
        return self._worker.rebuild_zip(archive_path)

    def get_status(self) -> dict[str, Any]:
        return self._worker.get_status()

    def open_folder(self, path: str) -> None:
        if path and os.path.exists(path):
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                import subprocess
                subprocess.Popen(["xdg-open", path])

    def win_minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def win_toggle_maximize(self) -> None:
        if not self._window:
            return
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True

    def win_close(self) -> None:
        if self._worker.is_busy():
            # Gracefully pause and flush checkpoint before exiting!
            self._worker.pause()
            deadline = time.monotonic() + 5.0
            while self._worker.is_busy() and time.monotonic() < deadline:
                time.sleep(0.05)
        if self._window:
            self._window.destroy()


def _bind_drop_handlers(window: webview.Window, api: TailGlassAPI) -> None:
    def on_drop(event: dict[str, Any]) -> None:
        try:
            files = event.get("dataTransfer", {}).get("files", [])
            if not files:
                return
            full_path = files[0].get("pywebviewFullPath") or files[0].get("path")
            if full_path:
                safe_js = json.dumps(str(full_path))
                window.evaluate_js(f"window.__tailglassHandleDrop && window.__tailglassHandleDrop({safe_js})")
        except Exception:
            pass

    def on_loaded() -> None:
        try:
            doc = window.dom.document
            doc.events.dragover += DOMEventHandler(lambda _e: None, prevent_default=True)
            doc.events.drop += DOMEventHandler(on_drop, prevent_default=True)
        except Exception:
            pass

        initial = api.get_initial_archive()
        if initial and os.path.exists(initial):
            safe_js = json.dumps(str(initial))
            threading.Timer(
                0.25,
                lambda: window.evaluate_js(
                    f"window.__tailglassHandleDrop && window.__tailglassHandleDrop({safe_js})"
                ),
            ).start()

    window.events.loaded += on_loaded


def _run_self_test(out_path: str | None = None) -> int:
    """Headless verification mode for the packaged executable."""
    import tempfile
    import zipfile
    from engine.win_fs import NativeTruncatableFile

    report: dict[str, Any] = {
        "version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "ui_exists": UI_INDEX.is_file(),
        "ui_path": str(UI_INDEX),
    }
    try:
        from compression import zstd
        report["zstd_ok"] = zstd.ZstdDecompressor is not None
    except Exception as exc:
        report["zstd_ok"] = False
        report["zstd_error"] = str(exc)

    api = TailGlassAPI()
    report["drives_count"] = len(api.list_drives())
    report["webview_ok"] = hasattr(webview, "create_window")

    with tempfile.TemporaryDirectory(prefix="tg_selftest_") as td:
        arc = Path(td) / "smoke.zip"
        dest = Path(td) / "out"
        payload = b"TailGlass EXE self-test payload!\n" * 2000
        with zipfile.ZipFile(arc, "w", compression=zipfile.ZIP_ZSTANDARD) as zf:
            zf.writestr("check/data.txt", payload)

        plan_res = api.inspect_archive(str(arc), str(dest), 64 * 1024 * 1024)
        report["plan_ok"] = bool(plan_res.get("ok"))

        api.start_extraction(str(arc), str(dest), 64 * 1024 * 1024)
        deadline = time.monotonic() + 10.0
        while api._worker.is_busy() and time.monotonic() < deadline:
            time.sleep(0.02)
        st = api.get_status()
        report["extract_phase"] = st["phase"]
        report["archive_removed"] = not arc.exists()
        extracted = dest / "check" / "data.txt"
        report["payload_match"] = extracted.is_file() and extracted.read_bytes() == payload

        # Direct Win32 SetEndOfFile check
        probe = Path(td) / "trunc.bin"
        probe.write_bytes(b"X" * 4096)
        with NativeTruncatableFile(probe, writable=True) as f:
            report["truncate_size"] = f.truncate(128)

    ok = all([
        report["ui_exists"],
        report.get("zstd_ok"),
        report["webview_ok"],
        report["plan_ok"],
        report["extract_phase"] == "completed",
        report["archive_removed"],
        report["payload_match"],
        report["truncate_size"] == 128,
        report["drives_count"] >= 1,
    ])
    report["ok"] = ok

    if out_path:
        Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if ok else 1


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--self-test":
        out = sys.argv[2] if len(sys.argv) >= 3 else None
        sys.exit(_run_self_test(out))

    _set_windows_app_id()
    initial_arg = sys.argv[1] if len(sys.argv) > 1 and os.path.exists(sys.argv[1]) else None
    api = TailGlassAPI(initial_archive=initial_arg)

    icon_path = APP_DIR / "assets" / "tailglass.ico"
    window = webview.create_window(
        title="TailGlass",
        url=str(UI_INDEX),
        js_api=api,
        width=1060,
        height=700,
        min_size=(900, 620),
        frameless=True,
        easy_drag=False,
        shadow=True,
        background_color="#060a14",
        resizable=True,
        text_select=False,
    )
    if window is None:
        raise RuntimeError("Failed to create TailGlass window.")

    api.attach_window(window)
    _bind_drop_handlers(window, api)
    webview.start(
        debug=False,
        gui="edgechromium",
        icon=str(icon_path) if icon_path.is_file() else None,
    )


if __name__ == "__main__":
    main()
