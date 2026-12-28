"""Start the whole system with `python main.py`. The first run creates the venv and installs dependencies."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / (".venv" if sys.platform == "win32" else ".venv_mac")
PYTHON = VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
# Written only after a successful install, so an interrupted first run is retried.
MARKER = VENV / ".deps_installed"


def setup() -> None:
    requirements = ROOT / "requirements.txt"
    if MARKER.is_file() and MARKER.stat().st_mtime >= requirements.stat().st_mtime:
        return
    if not PYTHON.is_file():
        print("Dang tao moi truong Python...", flush=True)
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
    print("Dang cai thu vien, lan dau co the mat vai phut...", flush=True)
    subprocess.check_call([str(PYTHON), "-m", "pip", "install", "-r", str(requirements)])
    MARKER.touch()


def main() -> None:
    try:
        setup()
        # Run again with the project's own interpreter, where the dependencies are installed.
        if Path(sys.prefix).resolve() != VENV.resolve():
            raise SystemExit(subprocess.call([str(PYTHON), str(ROOT / "main.py"), *sys.argv[1:]]))

        from app import main as run_app

        run_app()
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
