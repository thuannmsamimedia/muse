from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path

from build_macos_app import generate_macos_icns
from core import config as cfg_mod
from core.config import load_config
from core.hardware_probe import HardwareReport, macos_videotoolbox_encoder_args
from core.hma_manager import (
    DARWIN_IP_BOUND_IF,
    IPPROTO_IP,
    apply_interface_pin,
    parse_macos_ifconfig,
    parse_macos_scutil_proxy,
)
from engine.video_ops import VideoOps
from ui_desktop import video_player


def test_parse_macos_ifconfig_detects_active_utun_vpn_and_ignores_ipv6_only_system_utun() -> None:
    sample_ifconfig = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.1.25 netmask 0xffffff00 broadcast 192.168.1.255
utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet6 fe80::aede:48ff:fe00:1122%utun0 prefixlen 64 scopeid 0xf
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420
\tinet 10.5.0.2 --> 10.5.0.2 netmask 0xffff0000
"""
    ads = parse_macos_ifconfig(sample_ifconfig)
    vpn_candidates = [a for a in ads if a.is_up and a.ipv4_addresses and a.is_any_vpn_candidate]
    assert len(vpn_candidates) == 1
    assert vpn_candidates[0].adapter_name == "utun4"
    assert vpn_candidates[0].ipv4_addresses == ["10.5.0.2"]


def test_parse_macos_scutil_proxy_detects_clashx_v2rayu_and_ignores_self_bridge() -> None:
    sample_scutil_socks = """<dictionary> {
  HTTPEnable : 1
  HTTPPort : 7890
  HTTPProxy : 127.0.0.1
  SOCKSEnable : 1
  SOCKSPort : 7891
  SOCKSProxy : 127.0.0.1
}
"""
    assert parse_macos_scutil_proxy(sample_scutil_socks, ignore_local_port=18088) == "socks5://127.0.0.1:7891"

    self_loop_scutil = """<dictionary> {
  SOCKSEnable : 1
  SOCKSPort : 18088
  SOCKSProxy : 127.0.0.1
}
"""
    assert parse_macos_scutil_proxy(self_loop_scutil, ignore_local_port=18088) is None


def test_generate_macos_icns_produces_valid_apple_retina_icon_container(tmp_path: Path) -> None:
    icns_path = generate_macos_icns(tmp_path / "MuseStudio.icns")
    raw = icns_path.read_bytes()
    assert raw[:4] == b"icns"
    total_len = struct.unpack(">I", raw[4:8])[0]
    assert total_len == len(raw)
    assert b"ic07" in raw and b"ic08" in raw and b"ic09" in raw
    assert b"\x89PNG\r\n\x1a\n" in raw


def test_darwin_ip_bound_if_videotoolbox_finder_and_Frozen_app_support_dir(
    tmp_path: Path,
    monkeypatch,
) -> None:
    # 1. Simulate Darwin BSD socket IP_BOUND_IF (25)
    calls: list[tuple[int, int, bytes]] = []

    class DummySock:
        def setsockopt(self, level: int, optname: int, val: bytes) -> None:
            calls.append((level, optname, val))

    monkeypatch.setattr("core.hma_manager.sys.platform", "darwin")
    apply_interface_pin(DummySock(), 14)  # type: ignore[arg-type]
    assert calls == [(IPPROTO_IP, DARWIN_IP_BOUND_IF, struct.pack("I", 14))]

    # 2. Simulate Apple Silicon VideoToolbox hardware H.264 encoder selection on Darwin
    cfg = load_config(tmp_path / "config.yaml")
    cfg.video.prefer_nvenc = True
    monkeypatch.setattr("engine.video_ops.sys.platform", "darwin")
    fake_hw = HardwareReport(
        cpu_threads=10,
        ram_total_gb=16.0,
        disk_free_gb=120.0,
        gpu_name="Apple M3 Pro",
        vram_mb=12288,
        has_nvidia=True,
        has_nvenc=True,
        has_vulkan=True,
        has_realesrgan_bin=False,
        has_rife_bin=False,
        has_local_lipsync_bin=False,
        has_cloud_llm_key=False,
        has_cloud_lipsync_key=False,
        tier="FULL_STUDIO",
        tier_label="Apple M3 Pro",
    )
    monkeypatch.setattr("engine.video_ops.evaluate_hardware_capabilities", lambda _c: fake_hw)
    vops = VideoOps(cfg)
    enc_args = vops._video_encoder_args()
    assert "h264_videotoolbox" in enc_args

    # 3. Simulate Finder `open -R` on macOS
    popen_calls: list[list[str]] = []
    monkeypatch.setattr("ui_desktop.video_player.sys.platform", "darwin")
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **_kw: popen_calls.append(list(cmd)))
    sample_mp4 = tmp_path / "clip.mp4"
    sample_mp4.write_bytes(b"mp4")
    video_player.reveal_in_explorer(sample_mp4)
    assert popen_calls and popen_calls[0][:2] == ["open", "-R"]

    # 4. Simulate frozen `MuseStudio.app` read-only bundle -> writable `~/Library/Application Support/MuseStudio`
    fake_home = tmp_path / "MacHome"
    fake_bundle_macos = tmp_path / "MuseStudio.app" / "Contents" / "MacOS"
    fake_bundle_macos.mkdir(parents=True)
    (fake_bundle_macos / "config.yaml").write_text("USE_MOCK_MUSE: false\n", encoding="utf-8")

    monkeypatch.setattr(cfg_mod.sys, "platform", "darwin")
    monkeypatch.setattr(cfg_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg_mod.sys, "executable", str(fake_bundle_macos / "MuseStudio"))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

    data_root = cfg_mod.get_user_data_root()
    assert data_root == fake_home / "Library" / "Application Support" / "MuseStudio"
    assert (data_root / "config.yaml").is_file()


def test_macos_videotoolbox_intel_vs_apple_silicon_flags_and_libx264_fallback() -> None:
    arm_args = macos_videotoolbox_encoder_args(quality=68, bitrate="8M", arch="arm64")
    assert arm_args == ["-c:v", "h264_videotoolbox", "-q:v", "68", "-allow_sw", "1"]

    intel_args = macos_videotoolbox_encoder_args(quality=68, bitrate="8M", arch="x86_64")
    assert intel_args == ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-allow_sw", "1"]
    assert "-q:v" not in intel_args

    sample_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        "in.mp4",
        "-c:v",
        "h264_videotoolbox",
        "-b:v",
        "8M",
        "-allow_sw",
        "1",
        "-pix_fmt",
        "yuv420p",
        "out.mp4",
    ]
    sw_cmd = VideoOps._replace_hw_encoder_with_libx264(sample_cmd)
    assert sw_cmd == [
        "ffmpeg",
        "-y",
        "-i",
        "in.mp4",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "21",
        "-pix_fmt",
        "yuv420p",
        "out.mp4",
    ]


def test_windows_readonly_program_files_fallback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    # Simulate read-only C:\Program Files\MuseStudio fallback to %LOCALAPPDATA%\MuseStudio
    fake_pf = tmp_path / "ProgramFiles" / "MuseStudio"
    fake_pf.mkdir(parents=True)
    (fake_pf / "config.yaml").write_text("USE_MOCK_MUSE: false\n", encoding="utf-8")
    fake_localappdata = tmp_path / "LocalAppData"

    monkeypatch.setattr(cfg_mod.sys, "platform", "win32")
    monkeypatch.setattr(cfg_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg_mod.sys, "executable", str(fake_pf / "MuseStudio.exe"))
    monkeypatch.setattr(cfg_mod, "_is_dir_writable", lambda _p: False)
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))

    win_data = cfg_mod.get_user_data_root()
    assert win_data == fake_localappdata / "MuseStudio"
    assert (win_data / "config.yaml").is_file()


