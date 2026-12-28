from __future__ import annotations

import argparse
import os
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
APP_BUNDLE = DIST_DIR / "MuseStudio.app"

SINGBOX_VERSION = "1.10.7"


def scrub_customer_storage(storage_dir: Path) -> None:
    """Ensure macOS customer distribution ships with empty directories and zero personal keys/DB."""
    if storage_dir.exists():
        shutil.rmtree(storage_dir)
    for sub in ("profiles", "characters", "outputs", "sfx", "custom_skills", "hma_ovpn"):
        (storage_dir / sub).mkdir(parents=True, exist_ok=True)


def generate_macos_icns(dest_icns: Path) -> Path:
    """
    Synthesize a valid Retina Apple `.icns` icon file (`ic07` 128px, `ic08` 256px, `ic09` 512px PNG chunks)
    purely in Python + OpenCV (works on macOS, Linux, and Windows without Xcode `iconutil`).
    """
    dest_icns.parent.mkdir(parents=True, exist_ok=True)
    canvas = np.zeros((512, 512, 4), dtype=np.uint8)

    # Rounded gradient squircle background (Indigo #6366F1 -> Cyan #06B6D4)
    yy, xx = np.mgrid[0:512, 0:512].astype(np.float32)
    t = np.clip((xx + yy) / 1024.0, 0.0, 1.0)
    b_ch = (241 * (1.0 - t) + 212 * t).astype(np.uint8)
    g_ch = (102 * (1.0 - t) + 182 * t).astype(np.uint8)
    r_ch = (99 * (1.0 - t) + 6 * t).astype(np.uint8)

    mask = np.zeros((512, 512), dtype=np.uint8)
    margin, rad = 28, 108
    cv2.rectangle(mask, (margin + rad, margin), (512 - margin - rad, 512 - margin), 255, -1)
    cv2.rectangle(mask, (margin, margin + rad), (512 - margin, 512 - margin - rad), 255, -1)
    for cx, cy in (
        (margin + rad, margin + rad),
        (512 - margin - rad, margin + rad),
        (margin + rad, 512 - margin - rad),
        (512 - margin - rad, 512 - margin - rad),
    ):
        cv2.circle(mask, (cx, cy), rad, 255, -1, lineType=cv2.LINE_AA)

    canvas[:, :, 0] = b_ch
    canvas[:, :, 1] = g_ch
    canvas[:, :, 2] = r_ch
    canvas[:, :, 3] = mask

    # Crisp white cinema play prism in center
    tri = np.array([[196, 156], [196, 356], [362, 256]], dtype=np.int32)
    cv2.fillConvexPoly(canvas, tri, (255, 255, 255, 255), lineType=cv2.LINE_AA)

    chunks: list[bytes] = []
    for ostype, px in ((b"ic07", 128), (b"ic08", 256), (b"ic09", 512)):
        scaled = cv2.resize(canvas, (px, px), interpolation=cv2.INTER_AREA) if px != 512 else canvas
        ok, png_buf = cv2.imencode(".png", scaled)
        if not ok:
            raise RuntimeError("Failed to encode PNG chunk for macOS .icns")
        png_bytes = png_buf.tobytes()
        chunks.append(ostype + struct.pack(">I", 8 + len(png_bytes)) + png_bytes)

    body = b"".join(chunks)
    icns_bytes = b"icns" + struct.pack(">I", 8 + len(body)) + body
    dest_icns.write_bytes(icns_bytes)
    return dest_icns


def ensure_macos_binaries(bin_dir: Path) -> None:
    """Bundle static/Homebrew macOS `ffmpeg` and `sing-box` into `bin/` before PyInstaller runs."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform != "darwin":
        return

    arch = platform.machine().lower()
    sb_arch = "arm64" if arch in ("arm64", "aarch64") else "amd64"

    # 1. FFmpeg (prefer 100% static self-contained imageio_ffmpeg wheel binary so customer Macs need zero Homebrew!)
    target_ff = bin_dir / "ffmpeg"
    if not target_ff.is_file():
        try:
            import imageio_ffmpeg

            static_ff = Path(imageio_ffmpeg.get_ffmpeg_exe())
            if static_ff.is_file():
                shutil.copy2(static_ff, target_ff)
                target_ff.chmod(0o755)
                print(f"[macOS Build] Bundled portable static FFmpeg from imageio_ffmpeg ({static_ff.name})")
        except Exception as exc:
            print(f"[macOS Build] imageio_ffmpeg lookup note: {exc}")

    if not target_ff.is_file():
        for cand in (
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
            Path(shutil.which("ffmpeg") or ""),
        ):
            if cand.is_file():
                shutil.copy2(cand, target_ff)
                target_ff.chmod(0o755)
                print(f"[macOS Build] Staged local FFmpeg from {cand}")
                break

    if not target_ff.is_file():
        ff_zip = bin_dir / "_ffmpeg_mac.zip"
        try:
            print("[macOS Build] Downloading static macOS FFmpeg binary...")
            req = urllib.request.Request(
                "https://evermeet.cx/ffmpeg/getrelease/zip",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
                ff_zip.write_bytes(resp.read())
            with zipfile.ZipFile(ff_zip, "r") as zf:
                zf.extractall(bin_dir)
            if target_ff.is_file():
                target_ff.chmod(0o755)
                print("[macOS Build] Downloaded static FFmpeg successfully.")
        except Exception as exc:
            print(f"[macOS Build] Note: auto-download FFmpeg skipped ({exc}); brew ffmpeg will be used if present.")
        finally:
            ff_zip.unlink(missing_ok=True)

    # 2. sing-box
    target_sb = bin_dir / "sing-box"
    if not target_sb.is_file():
        for cand in (
            Path("/opt/homebrew/bin/sing-box"),
            Path("/usr/local/bin/sing-box"),
            Path(shutil.which("sing-box") or ""),
        ):
            if cand.is_file():
                shutil.copy2(cand, target_sb)
                target_sb.chmod(0o755)
                print(f"[macOS Build] Staged local sing-box from {cand}")
                break

    if not target_sb.is_file():
        sb_tgz = bin_dir / "_singbox_mac.tar.gz"
        sb_url = (
            f"https://github.com/SagerNet/sing-box/releases/download/v{SINGBOX_VERSION}/"
            f"sing-box-{SINGBOX_VERSION}-darwin-{sb_arch}.tar.gz"
        )
        try:
            print(f"[macOS Build] Downloading sing-box darwin-{sb_arch} from {sb_url}...")
            req = urllib.request.Request(sb_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
                sb_tgz.write_bytes(resp.read())
            with tarfile.open(sb_tgz, "r:gz") as tf:
                for member in tf.getmembers():
                    if member.isfile() and member.name.endswith("/sing-box"):
                        extracted = tf.extractfile(member)
                        if extracted is not None:
                            target_sb.write_bytes(extracted.read())
                            target_sb.chmod(0o755)
                            print(f"[macOS Build] Bundled sing-box ({sb_arch}) successfully.")
                            break
        except Exception as exc:
            print(f"[macOS Build] Note: auto-download sing-box skipped ({exc}).")
        finally:
            sb_tgz.unlink(missing_ok=True)


def patch_info_plist(app_bundle: Path) -> None:
    plist_path = app_bundle / "Contents" / "Info.plist"
    if not plist_path.is_file():
        return
    with plist_path.open("rb") as fh:
        pl = plistlib.load(fh)
    pl["CFBundleDisplayName"] = "Muse Studio Pro"
    pl["CFBundleName"] = "Muse Studio Pro"
    pl["CFBundleIdentifier"] = "com.musestudio.pro"
    pl["CFBundleShortVersionString"] = "2.0.0"
    pl["CFBundleVersion"] = "2.0.0"
    pl["NSHighResolutionCapable"] = True
    pl["LSMinimumSystemVersion"] = "12.0"
    pl["NSAppTransportSecurity"] = {"NSAllowsArbitraryLoads": True}
    with plist_path.open("wb") as fh:
        plistlib.dump(pl, fh)


def create_macos_dmg(app_bundle: Path) -> Path:
    arch = platform.machine().lower()
    arch_tag = "AppleSilicon-arm64" if arch in ("arm64", "aarch64") else f"Intel-{arch}"
    dmg_path = DIST_DIR / f"MuseStudio-macOS-{arch_tag}.dmg"
    staging = BUILD_DIR / "_dmg_staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)

    staged_app = staging / "MuseStudio.app"
    shutil.copytree(app_bundle, staged_app, symlinks=True)
    os.symlink("/Applications", staging / "Applications")

    unquarantine_helper = staging / "Mo_Khoa_Gatekeeper_Lan_Dau.command"
    unquarantine_helper.write_bytes(
        (
            "#!/bin/bash\n"
            'echo "=== Đang mở khóa quyền chạy MuseStudio.app trên macOS ==="\n'
            'if [ -d "/Applications/MuseStudio.app" ]; then\n'
            '  xattr -cr "/Applications/MuseStudio.app"\n'
            '  codesign --force --deep --sign - "/Applications/MuseStudio.app" 2>/dev/null || true\n'
            '  echo "✅ Đã mở khóa /Applications/MuseStudio.app thành công! Đang khởi chạy..."\n'
            '  open "/Applications/MuseStudio.app"\n'
            "else\n"
            '  echo "⚠️ Hãy kéo biểu tượng MuseStudio.app thả vào thư mục Applications trước rồi bấm lại file này!"\n'
            "fi\n"
            'read -p "Nhấn Enter để đóng cửa sổ..."\n'
        ).encode("utf-8")
    )
    unquarantine_helper.chmod(0o755)

    if dmg_path.exists():
        dmg_path.unlink()

    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            "Muse Studio Pro",
            "-srcfolder",
            str(staging),
            "-ov",
            "-format",
            "UDZO",
            str(dmg_path),
        ],
        check=True,
    )
    shutil.rmtree(staging, ignore_errors=True)
    print(f"[macOS Build] Packaged DMG installer -> {dmg_path} ({dmg_path.stat().st_size:,} bytes)")
    return dmg_path


def build(clean: bool = False, build_dmg: bool = True, smoke_test: bool = True) -> None:
    if sys.platform != "darwin":
        raise RuntimeError(
            "build_macos_app.py phải được chạy trên máy macOS (hoặc GitHub Actions macos-14) để biên dịch Mach-O .app/.dmg!"
        )

    icns_file = generate_macos_icns(BUILD_DIR / "MuseStudio.icns")
    ensure_macos_binaries(ROOT / "bin")
    scrub_customer_storage(ROOT / "storage")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        *(["--clean"] if clean else []),
        "--onedir",
        "--windowed",
        "--name",
        "MuseStudio",
        "--osx-bundle-identifier",
        "com.musestudio.pro",
        "--icon",
        str(icns_file),
        "--collect-binaries",
        "curl_cffi",
        "--collect-data",
        "cv2",
        "--collect-data",
        "edge_tts",
        "--collect-data",
        "patchright",
        "--hidden-import",
        "PySide6.QtSvg",
        "--hidden-import",
        "PySide6.QtMultimedia",
        "--hidden-import",
        "PySide6.QtMultimediaWidgets",
        "--exclude-module",
        "PySide6.QtWebEngineCore",
        "--exclude-module",
        "PySide6.QtWebEngineWidgets",
        "--exclude-module",
        "PySide6.QtPdf",
        "--exclude-module",
        "PySide6.QtPdfWidgets",
        "--exclude-module",
        "PySide6.QtQml",
        "--exclude-module",
        "PySide6.QtQuick",
        "--exclude-module",
        "PySide6.Qt3DCore",
        "--exclude-module",
        "nicegui",
        "--exclude-module",
        "fastapi",
        "--exclude-module",
        "uvicorn",
        "--exclude-module",
        "starlette",
        "--exclude-module",
        "pytest",
        str(ROOT / "app.py"),
    ]
    print("[macOS Build] Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    if not APP_BUNDLE.is_dir():
        raise RuntimeError(f"Expected macOS app bundle not found at {APP_BUNDLE}")

    macos_dir = APP_BUNDLE / "Contents" / "MacOS"
    res_dir = APP_BUNDLE / "Contents" / "Resources"
    for target_root in (macos_dir, res_dir):
        shutil.copy2(ROOT / "config.yaml", target_root / "config.yaml")
        t_bin = target_root / "bin"
        t_bin.mkdir(parents=True, exist_ok=True)
        for bname in ("ffmpeg", "sing-box"):
            src_b = ROOT / "bin" / bname
            if src_b.is_file():
                dst_b = t_bin / bname
                shutil.copy2(src_b, dst_b)
                dst_b.chmod(0o755)
        scrub_customer_storage(target_root / "storage")

    patch_info_plist(APP_BUNDLE)
    repair_macos_openssl_dylibs(APP_BUNDLE)

    # Strip xattrs and perform mandatory Apple Silicon ad-hoc codesign
    subprocess.run(["xattr", "-cr", str(APP_BUNDLE)], check=False)
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(APP_BUNDLE)], check=True)
    print(f"[macOS Build] Signed app bundle -> {APP_BUNDLE}")

    if smoke_test:
        app_bin = macos_dir / "MuseStudio"
        support_dir = Path.home() / "Library" / "Application Support" / "MuseStudio"
        had_existing_support = support_dir.exists()
        res = subprocess.run([str(app_bin), "--smoke-test=1500"], check=False)
        print(f"[macOS Build] Smoke-test exit code: {res.returncode}")
        if not had_existing_support and support_dir.exists():
            shutil.rmtree(support_dir, ignore_errors=True)
        scrub_customer_storage(macos_dir / "storage")
        scrub_customer_storage(res_dir / "storage")
        if res.returncode != 0:
            raise RuntimeError(f"Frozen MuseStudio.app smoke-test failed with exit code {res.returncode}")

    if build_dmg:
        create_macos_dmg(APP_BUNDLE)


def repair_macos_openssl_dylibs(app_bundle: Path) -> None:
    """
    If cryptography was compiled dynamically against Homebrew OpenSSL 3.2+ (`_SSL_get0_group_name`),
    ensure `Contents/Frameworks/libssl.3.dylib` and `libcrypto.3.dylib` carry the matching OpenSSL 3.x
    symbols with self-contained `@loader_path` install names rather than Python's older OpenSSL 3.0 dylib.
    """
    fw_dir = app_bundle / "Contents" / "Frameworks"
    bundled_ssl = fw_dir / "libssl.3.dylib"
    rust_so = fw_dir / "cryptography" / "hazmat" / "bindings" / "_rust.abi3.so"
    if not bundled_ssl.is_file() or not rust_so.is_file():
        return

    nm_rust = subprocess.run(["nm", "-u", str(rust_so)], capture_output=True, text=True, check=False)
    if "_SSL_get0_group_name" not in nm_rust.stdout:
        return
    nm_ssl = subprocess.run(["nm", "-gU", str(bundled_ssl)], capture_output=True, text=True, check=False)
    if "_SSL_get0_group_name" in nm_ssl.stdout:
        return

    for brew_prefix in (Path("/usr/local/opt/openssl@3/lib"), Path("/opt/homebrew/opt/openssl@3/lib")):
        src_ssl = brew_prefix / "libssl.3.dylib"
        src_crypto = brew_prefix / "libcrypto.3.dylib"
        if src_ssl.is_file() and src_crypto.is_file():
            dst_crypto = fw_dir / "libcrypto.3.dylib"
            shutil.copy2(src_crypto, dst_crypto)
            shutil.copy2(src_ssl, bundled_ssl)
            dst_crypto.chmod(0o755)
            bundled_ssl.chmod(0o755)
            subprocess.run(["install_name_tool", "-id", "@rpath/libcrypto.3.dylib", str(dst_crypto)], check=False)
            subprocess.run(["install_name_tool", "-id", "@rpath/libssl.3.dylib", str(bundled_ssl)], check=False)
            otool = subprocess.run(["otool", "-L", str(bundled_ssl)], capture_output=True, text=True, check=False)
            for line in otool.stdout.splitlines()[1:]:
                dep = line.strip().split(" (", 1)[0].strip()
                if dep.endswith("libcrypto.3.dylib") and not dep.startswith("@"):
                    subprocess.run(
                        ["install_name_tool", "-change", dep, "@loader_path/libcrypto.3.dylib", str(bundled_ssl)],
                        check=False,
                    )
            print(f"[macOS Build] Repaired OpenSSL 3 dylibs inside {fw_dir} from {brew_prefix}")
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="Build MuseStudio.app and .dmg on macOS")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--no-dmg", action="store_true")
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args()
    build(clean=args.clean, build_dmg=not args.no_dmg, smoke_test=not args.skip_smoke)


if __name__ == "__main__":
    main()
