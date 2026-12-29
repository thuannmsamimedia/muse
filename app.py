from __future__ import annotations

import os
import sys
from pathlib import Path

# Guard against None stdio streams in PyInstaller --noconsole / --windowed .exe builds
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

STUDIO_DIR = Path(__file__).resolve().parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from core.context import StudioContext
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.main_window import MainWindow


def run_desktop_app(smoke_test_ms: int = 0) -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Muse Automation Studio")
    app.setOrganizationName("MuseStudio")

    runner = AsyncioEngineRunner()
    ctx = StudioContext()
    runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=20.0)

    win = MainWindow(ctx, runner, enable_startup_hw_popup=(smoke_test_ms <= 0), film_only=True)
    win.show()

    if smoke_test_ms > 0:
        QTimer.singleShot(smoke_test_ms, win.close)

    return app.exec()


def main() -> None:
    smoke_ms = 0
    for arg in sys.argv[1:]:
        if arg.startswith("--smoke-test="):
            smoke_ms = int(arg.split("=", 1)[1])
    raise SystemExit(run_desktop_app(smoke_test_ms=smoke_ms))


if __name__ == "__main__":
    main()
