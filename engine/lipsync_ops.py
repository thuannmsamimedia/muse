from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from core.config import StudioConfig
from core.hardware_probe import evaluate_hardware_capabilities

logger = logging.getLogger("muse_studio.lipsync")


@dataclass
class LipSyncResult:
    output_path: Path
    tier_used: str  # local_rtx_cli | cloud_api | audio_mux_fallback
    warning: str = ""


class LipSyncEngine:
    """
    Feature [15]: Hardware-Aware 3-Tier Talking Avatar Lip-Sync.
      1. Local RTX GPU CLI (`bin/lipsync/run_lipsync.exe` or `bin/lipsync/infer.py`) when NVIDIA >= 6GB VRAM.
      2. Cloud Lip-Sync API (`fal.ai` / custom endpoint) when `ai.lipsync_api_key` is configured.
      3. Graceful Audio-Synced Mux Fallback (never crashes batch; attaches warning for non-RTX/unconfigured hosts).
    """

    def __init__(self, config: StudioConfig) -> None:
        self.config = config

    def _resolve_ffmpeg(self) -> str:
        if hasattr(self.config, "resolve_executable"):
            hit = self.config.resolve_executable(self.config.video.ffmpeg_bin, "ffmpeg")
            if hit is not None:
                return str(hit)
        cand = self.config.resolve_path(self.config.video.ffmpeg_bin)
        if cand.exists():
            return str(cand)
        return shutil.which("ffmpeg") or "ffmpeg"

    async def apply_lipsync(
        self,
        video_path: str | Path,
        audio_path: str | Path,
        output_path: str | Path | None = None,
    ) -> LipSyncResult:
        v_src = Path(video_path)
        a_src = Path(audio_path)
        if not v_src.exists() or not a_src.exists():
            raise FileNotFoundError(f"Lip-Sync requires existing video ({v_src}) and audio ({a_src})")

        dest = Path(output_path) if output_path else v_src.with_name(f"{v_src.stem}_lipsync.mp4")
        dest.parent.mkdir(parents=True, exist_ok=True)

        hw = evaluate_hardware_capabilities(self.config)
        pref = (self.config.ai.lipsync_provider or "auto").strip().lower()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        # Tier 1: Local GPU CLI
        bin_name = "run_lipsync.exe" if sys.platform == "win32" else "run_lipsync"
        local_exe = self.config.bin_path / "lipsync" / bin_name
        if pref in ("auto", "local_cli") and hw.has_nvidia and hw.vram_mb >= 5800 and local_exe.exists():
            proc = await asyncio.create_subprocess_exec(
                str(local_exe),
                "--face",
                str(v_src),
                "--audio",
                str(a_src),
                "--outfile",
                str(dest),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags,
            )
            await proc.communicate()
            if proc.returncode == 0 and dest.exists():
                return LipSyncResult(output_path=dest, tier_used="local_rtx_cli")

        # Tier 2: Cloud Lip-Sync REST API
        api_key = self.config.ai.lipsync_api_key.strip()
        api_url = self.config.ai.lipsync_api_url.strip()
        if pref in ("auto", "fal_api") and api_key and api_url:
            try:
                async with httpx.AsyncClient(timeout=180.0) as client:
                    # Standard webhook/sync JSON contract accepting multipart or URL
                    files = {
                        "video": (v_src.name, v_src.read_bytes(), "video/mp4"),
                        "audio": (a_src.name, a_src.read_bytes(), "audio/mpeg"),
                    }
                    resp = await client.post(
                        api_url,
                        headers={"Authorization": f"Key {api_key}"},
                        files=files,
                    )
                    if resp.status_code == 200:
                        ct = resp.headers.get("content-type", "")
                        if "video" in ct:
                            dest.write_bytes(resp.content)
                            return LipSyncResult(output_path=dest, tier_used="cloud_api")
                        data = resp.json()
                        dl_url = data.get("video", {}).get("url") or data.get("output_url")
                        if dl_url:
                            v_resp = await client.get(dl_url)
                            v_resp.raise_for_status()
                            dest.write_bytes(v_resp.content)
                            return LipSyncResult(output_path=dest, tier_used="cloud_api")
            except Exception as exc:
                logger.warning("Cloud Lip-Sync API failed, falling back to audio-synced mux: %s", exc)

        # Tier 3: Audio-Synced Mux Fallback + Honest Hardware/Config Warning
        warn = (
            "Chưa cài gói model vào bin/lipsync (hoặc máy thiếu RTX ≥ 6GB / Cloud Lip-Sync Key) -> Đã lồng khớp âm thanh thoại vào cảnh."
        )
        ffmpeg_exe = self._resolve_ffmpeg()
        cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-stream_loop",
            "-1",
            "-i",
            str(v_src),
            "-i",
            str(a_src),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(dest),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        _, err_b = await proc.communicate()
        if proc.returncode != 0 or not dest.exists():
            raise RuntimeError(f"Lip-Sync fallback mux failed: {err_b.decode(errors='replace')[-300:]}")
        return LipSyncResult(output_path=dest, tier_used="audio_mux_fallback", warning=warn)
