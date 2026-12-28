from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import sys
from typing import Any

import yaml


def get_app_root() -> Path:
    """Resolve bundle/executable folder when frozen by PyInstaller, or source root in dev."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _is_dir_writable(folder: Path) -> bool:
    probe = folder / ".muse_write_probe"
    try:
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_user_data_root() -> Path:
    """
    Resolve writable folder for `config.yaml` and `storage/`:
      - macOS frozen `.app`: `~/Library/Application Support/MuseStudio`
      - Windows frozen `.exe`: `app_root` when writable (Portable / `%LOCALAPPDATA%\\Programs\\MuseStudio`),
        or `%LOCALAPPDATA%\\MuseStudio` if placed inside a read-only `Program Files` directory.
    """
    app_root = get_app_root()
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        support_dir = Path.home() / "Library" / "Application Support" / "MuseStudio"
        support_dir.mkdir(parents=True, exist_ok=True)
        user_cfg = support_dir / "config.yaml"
        if not user_cfg.exists():
            for cand in (
                app_root / "config.yaml",
                app_root.parent / "Resources" / "config.yaml",
            ):
                if cand.is_file():
                    shutil.copy2(cand, user_cfg)
                    break
        return support_dir
    if sys.platform == "win32" and getattr(sys, "frozen", False) and not _is_dir_writable(app_root):
        local_base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        win_support = local_base / "MuseStudio"
        win_support.mkdir(parents=True, exist_ok=True)
        user_cfg = win_support / "config.yaml"
        if not user_cfg.exists() and (app_root / "config.yaml").is_file():
            shutil.copy2(app_root / "config.yaml", user_cfg)
        return win_support
    return app_root


STUDIO_ROOT = get_app_root()
USER_DATA_ROOT = get_user_data_root()
DEFAULT_CONFIG_PATH = USER_DATA_ROOT / "config.yaml"


@dataclass
class AppSettings:
    host: str = "127.0.0.1"
    port: int = 8080
    title: str = "Muse Automation Studio"
    storage_dir: str = "storage"
    output_dir: str = ""
    bin_dir: str = "bin"


@dataclass
class MuseSettings:
    use_mock_muse: bool = True
    base_url: str = "https://muse.ai"
    mail_pickup_url: str = "https://mail.412559.xyz"
    auto_login_on_startup: bool = True
    auto_login_headless: bool = True
    default_style_lock: str = "cinematic lighting, consistent color grading, 24fps film look"
    request_timeout_sec: int = 45
    poll_interval_sec: float = 2.0
    mock_poll_cycles: int = 2
    mock_delay_sec: float = 0.15
    default_credits_per_account: int = 100
    credits_per_job: int = 10
    prefer_pure_noise_protocol: bool = True
    local_api_enabled: bool = True
    local_api_port: int = 8089
    local_api_key: str = "muse-studio-local"


@dataclass
class VpnSettings:
    enabled: bool = True
    provider: str = "singbox"  # any_vpn | hma_app | hma_ovpn | singbox | proxy_only
    require_sg_exit: bool = False
    block_vn_exit: bool = True
    enforce_mandatory_vpn: bool = False
    enforce_real_vpn_in_mock: bool = False
    singbox_bin: str = "bin/sing-box" if sys.platform != "win32" else "bin/sing-box.exe"
    singbox_config_path: str = "storage/singbox_config.json"
    socks_host: str = "127.0.0.1"
    socks_port: int = 18088
    health_check_interval_sec: int = 30
    ip_check_urls: list[str] = field(
        default_factory=lambda: [
            "https://ipwho.is/",
            "https://www.cloudflare.com/cdn-cgi/trace",
            "https://api.ip.sb/geoip",
            "https://ipinfo.io/json",
        ]
    )
    outbound_profile_path: str = ""
    hma_exe_path: str = "/Applications/HMA VPN.app" if sys.platform == "darwin" else r"C:/Program Files/Privax/HMA VPN/Vpn.exe"
    openvpn_bin: str = "/opt/homebrew/sbin/openvpn" if sys.platform == "darwin" else r"C:/Program Files/Privax/HMA VPN/OpenVPN/openvpn.exe"
    hma_ovpn_dir: str = "storage/hma_ovpn"
    hma_ovpn_username: str = ""
    hma_ovpn_password_enc: str = ""
    bind_hma_interface: bool = False
    rotate_ip_on_account_switch: bool = False
    ip_rotation_timeout_sec: int = 90


@dataclass
class SchedulerSettings:
    max_concurrency: int = 12
    account_strategy: str = "round_robin"
    submit_jitter_min_sec: float = 3.0
    submit_jitter_max_sec: float = 10.0
    transient_retry_delays_sec: list[float] = field(default_factory=lambda: [10.0, 30.0, 60.0])
    max_transient_retries: int = 2
    max_watchdog_retries: int = 2
    watchdog_timeout_sec: float = 600.0
    circuit_breaker_threshold: int = 3
    quota_low_threshold_pct: float = 10.0


@dataclass
class VideoSettings:
    ffmpeg_bin: str = "bin/ffmpeg" if sys.platform != "win32" else "bin/ffmpeg.exe"
    chain_tail_frames: int = 20
    default_fps: int = 24
    default_width: int = 1280
    default_height: int = 720
    crossfade_sec: float = 0.35
    smart_anti_glitch_trim: bool = True
    auto_ducking_bgm: bool = True
    burn_karaoke_captions: bool = True
    prefer_nvenc: bool = True
    aspect_mode: str = "16:9"  # 16:9 | 9:16_face | 9:16_blur
    watermark_logo_path: str = ""
    watermark_position: str = "top_right"
    intro_video_path: str = ""
    outro_video_path: str = ""


@dataclass
class AiStudioSettings:
    llm_provider: str = "offline"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""
    tts_provider: str = "edge_tts"
    default_voice: str = "vi-VN-HoaiMyNeural"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    lipsync_provider: str = "auto"
    lipsync_api_key: str = ""
    lipsync_api_url: str = "https://queue.fal.run/fal-ai/latentsync"
    show_hardware_warning_on_startup: bool = True


@dataclass
class TelegramSettings:
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    use_vpn_proxy: bool = False


@dataclass
class StudioConfig:
    app: AppSettings = field(default_factory=AppSettings)
    muse: MuseSettings = field(default_factory=MuseSettings)
    vpn: VpnSettings = field(default_factory=VpnSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)
    video: VideoSettings = field(default_factory=VideoSettings)
    ai: AiStudioSettings = field(default_factory=AiStudioSettings)
    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    config_path: Path = field(default=DEFAULT_CONFIG_PATH)

    @property
    def use_mock_muse(self) -> bool:
        return bool(self.muse.use_mock_muse)

    @use_mock_muse.setter
    def use_mock_muse(self, value: bool) -> None:
        self.muse.use_mock_muse = bool(value)

    def resolve_path(self, raw: str | Path) -> Path:
        p = Path(os.path.expanduser(str(raw)))
        if p.is_absolute():
            return p
        return (self.config_path.parent / p).resolve()

    @property
    def storage_path(self) -> Path:
        return self.resolve_path(self.app.storage_dir)

    @property
    def bin_path(self) -> Path:
        local_bin = self.resolve_path(self.app.bin_dir)
        bundle_bin = STUDIO_ROOT / self.app.bin_dir
        if not local_bin.exists() and bundle_bin.exists():
            return bundle_bin
        return local_bin

    def resolve_executable(self, configured_path: str, base_name: str) -> Path | None:
        """
        Cross-platform executable locator supporting bundled macOS `Contents/MacOS/bin/<name>`,
        `Contents/Resources/bin/<name>`, Apple Silicon Homebrew `/opt/homebrew/bin/<name>`,
        Intel Homebrew `/usr/local/bin/<name>`, Windows `.exe`, and system `PATH`.
        """
        candidates: list[Path] = []
        if configured_path:
            cp = self.resolve_path(configured_path)
            candidates.append(cp)
            if sys.platform != "win32" and cp.suffix.lower() == ".exe":
                candidates.append(cp.with_suffix(""))
            elif sys.platform == "win32" and cp.suffix.lower() != ".exe":
                candidates.append(cp.with_suffix(".exe"))

        names = [f"{base_name}.exe", base_name] if sys.platform == "win32" else [base_name, f"{base_name}.exe"]
        search_dirs = [
            self.resolve_path(self.app.bin_dir),
            STUDIO_ROOT / "bin",
            STUDIO_ROOT.parent / "Resources" / "bin",
        ]
        if sys.platform == "darwin":
            search_dirs.extend([Path("/opt/homebrew/bin"), Path("/opt/homebrew/sbin"), Path("/usr/local/bin"), Path("/usr/local/sbin")])

        for d in search_dirs:
            for nm in names:
                candidates.append(d / nm)

        for cand in candidates:
            if cand.is_file():
                return cand

        which_hit = shutil.which(base_name)
        if which_hit:
            return Path(which_hit)
        return None

    @property
    def db_path(self) -> Path:
        return self.storage_path / "muse_studio.db"

    @property
    def secret_key_path(self) -> Path:
        return self.storage_path / ".secret.key"

    @property
    def profiles_dir(self) -> Path:
        return self.storage_path / "profiles"

    @property
    def characters_dir(self) -> Path:
        return self.storage_path / "characters"

    @property
    def outputs_dir(self) -> Path:
        if self.app.output_dir and self.app.output_dir.strip():
            return self.resolve_path(self.app.output_dir.strip())
        return self.storage_path / "outputs"

    def project_output_dir(self, project_name: str | None = None) -> Path:
        base = self.outputs_dir
        if not project_name or project_name in ("ALL", "Tất cả dự án", "(Chưa có dự án)", "(Chưa có Project)"):
            return base
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name.strip())
        return (base / safe) if safe else base

    @property
    def sfx_dir(self) -> Path:
        return self.storage_path / "sfx"

    @property
    def custom_skills_dir(self) -> Path:
        return self.storage_path / "custom_skills"

    @property
    def hma_ovpn_path(self) -> Path:
        return self.resolve_path(self.vpn.hma_ovpn_dir)

    def ensure_directories(self) -> None:
        for d in (
            self.storage_path,
            self.profiles_dir,
            self.characters_dir,
            self.outputs_dir,
            self.sfx_dir,
            self.custom_skills_dir,
            self.hma_ovpn_path,
        ):
            d.mkdir(parents=True, exist_ok=True)
        try:
            self.resolve_path(self.app.bin_dir).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def to_dict(self) -> dict[str, Any]:
        return {
            "USE_MOCK_MUSE": bool(self.muse.use_mock_muse),
            "app": self.app.__dict__.copy(),
            "muse": self.muse.__dict__.copy(),
            "vpn": self.vpn.__dict__.copy(),
            "scheduler": self.scheduler.__dict__.copy(),
            "video": self.video.__dict__.copy(),
            "ai": self.ai.__dict__.copy(),
            "telegram": self.telegram.__dict__.copy(),
        }

    def save(self, path: Path | None = None) -> Path:
        target = path or self.config_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            yaml.safe_dump(self.to_dict(), fh, sort_keys=False, allow_unicode=True)
        return target


def _merge_dataclass(cls: type[Any], data: dict[str, Any] | None) -> Any:
    if not data:
        return cls()
    valid_fields = {f for f in cls.__dataclass_fields__}
    filtered = {k: v for k, v in data.items() if k in valid_fields}
    return cls(**filtered)


def load_config(path: str | Path | None = None) -> StudioConfig:
    is_default_app_config = path is None
    cfg_path = Path(path).resolve() if path else DEFAULT_CONFIG_PATH
    file_existed = cfg_path.exists()
    raw: dict[str, Any] = {}
    if file_existed:
        with cfg_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if isinstance(loaded, dict):
                raw = loaded
    muse_settings = _merge_dataclass(MuseSettings, raw.get("muse"))
    if "USE_MOCK_MUSE" in raw and isinstance(raw["USE_MOCK_MUSE"], bool):
        muse_record = raw.get("muse") or {}
        if "use_mock_muse" not in muse_record or raw["USE_MOCK_MUSE"] != muse_settings.use_mock_muse:
            muse_settings.use_mock_muse = raw["USE_MOCK_MUSE"]

    vpn_settings = _merge_dataclass(VpnSettings, raw.get("vpn"))
    if is_default_app_config and not file_existed:
        muse_settings.use_mock_muse = False
        vpn_settings.enabled = True
        vpn_settings.provider = "any_vpn"
        vpn_settings.require_sg_exit = False
        vpn_settings.block_vn_exit = True
        vpn_settings.enforce_mandatory_vpn = True

    if vpn_settings.enforce_mandatory_vpn:
        vpn_settings.enabled = True
        vpn_settings.block_vn_exit = True

    cfg = StudioConfig(
        app=_merge_dataclass(AppSettings, raw.get("app")),
        muse=muse_settings,
        vpn=vpn_settings,
        scheduler=_merge_dataclass(SchedulerSettings, raw.get("scheduler")),
        video=_merge_dataclass(VideoSettings, raw.get("video")),
        ai=_merge_dataclass(AiStudioSettings, raw.get("ai")),
        telegram=_merge_dataclass(TelegramSettings, raw.get("telegram")),
        config_path=cfg_path,
    )
    cfg.ensure_directories()
    return cfg
