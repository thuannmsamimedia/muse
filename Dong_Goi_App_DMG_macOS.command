#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "============================================================"
echo "   MUSE STUDIO PRO — DONG GOI MUSESTUDIO.APP & .DMG (MACOS)"
echo "============================================================"

xattr -cr . 2>/dev/null || true

find_python311_plus() {
  for cand in /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 /usr/local/bin/python3.12 /usr/local/bin/python3.11 /usr/local/bin/python3 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      ver=$("$cand" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "0.0")
      maj=$(echo "$ver" | cut -d. -f1)
      min=$(echo "$ver" | cut -d. -f2)
      if [ "$maj" -ge 3 ] && [ "$min" -ge 11 ]; then
        echo "$cand"
        return 0
      fi
    fi
  done
  return 1
}

PY_BIN=$(find_python311_plus || true)
if [ -z "$PY_BIN" ]; then
  if command -v brew >/dev/null 2>&1; then
    echo "[+] Dang cai dat Python 3.12 & FFmpeg qua Homebrew..."
    brew install python@3.12 ffmpeg
    PY_BIN=$(find_python311_plus)
  else
    echo "[!] Can cai Python 3.11+ hoac Homebrew truoc khi dong goi .app/.dmg!"
    open "https://www.python.org/downloads/macos/"
    read -p "Nhan Enter de dong..."
    exit 1
  fi
fi

if [ ! -d ".venv_mac" ]; then
  "$PY_BIN" -m venv .venv_mac
fi
.venv_mac/bin/python -m pip install --upgrade pip
.venv_mac/bin/python -m pip install -r requirements.txt

.venv_mac/bin/python build_macos_app.py --clean

echo ""
echo "✅ HOAN TAT! Da xuat MuseStudio.app va bo cai .dmg tai thu muc dist/"
open dist
read -p "Nhan Enter de dong cua so..."
