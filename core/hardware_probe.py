from __future__ import annotations

import ctypes
import functools
import logging
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.config import StudioConfig

logger = logging.getLogger("muse_studio.hardware")


if sys.platform == "win32":

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]


@dataclass
class FeatureReadiness:
    code: str  # "[01]" .. "[15]"
    name: str
    status: str  # READY | FALLBACK | LIMITED
    detail: str


@dataclass
class HardwareReport:
    cpu_threads: int
    ram_total_gb: float
    disk_free_gb: float
    gpu_name: str
    vram_mb: int
    has_nvidia: bool
    has_nvenc: bool
    has_vulkan: bool
    has_realesrgan_bin: bool
    has_rife_bin: bool
    has_local_lipsync_bin: bool
    has_cloud_llm_key: bool
    has_cloud_lipsync_key: bool
    tier: str  # FULL_STUDIO | MID_GPU | BASIC_CPU
    tier_label: str
    features: list[FeatureReadiness] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_warnings(self) -> bool:
        return len(self.warnings) > 0


@functools.lru_cache(maxsize=2)
def _measure_ram_gb() -> float:
    if sys.platform == "win32":
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return round(stat.ullTotalPhys / (1024**3), 1)
    elif sys.platform == "darwin":
        sysctl_bin = "/usr/sbin/sysctl" if Path("/usr/sbin/sysctl").exists() else "sysctl"
        try:
            proc = subprocess.run(
                [sysctl_bin, "-n", "hw.memsize"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0:
                mem_bytes = int(proc.stdout.decode("utf-8", errors="replace").strip())
                if mem_bytes > 0:
                    return round(mem_bytes / (1024**3), 1)
        except Exception:
            pass
    return 8.0


def _check_vulkan_available() -> bool:
    if sys.platform == "darwin":
        # Apple Metal is natively supported on all modern macOS systems; check MoltenVK or Metal
        return True
    if sys.platform != "win32":
        return shutil.which("vulkaninfo") is not None
    try:
        ctypes.WinDLL("vulkan-1.dll")
        return True
    except OSError:
        return False


@functools.lru_cache(maxsize=4)
def _probe_macos_gpu(ram_gb: float) -> tuple[str, int, bool]:
    """
    Detect Apple Silicon (M1 / M2 / M3 / M4 Unified Memory Metal GPU) or Intel/AMD Radeon Mac GPU.
    Returns `(gpu_name, vram_mb, is_apple_silicon_or_pro_gpu)`.
    """
    if sys.platform != "darwin":
        return "", 0, False
    cpu_brand = ""
    sysctl_bin = "/usr/sbin/sysctl" if Path("/usr/sbin/sysctl").exists() else "sysctl"
    try:
        p_cpu = subprocess.run(
            [sysctl_bin, "-n", "machdep.cpu.brand_string"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
        if p_cpu.returncode == 0:
            cpu_brand = p_cpu.stdout.decode("utf-8", errors="replace").strip()
    except Exception:
        pass

    gpu_model = ""
    vram_mb = 0
    sp_bin = "/usr/sbin/system_profiler" if Path("/usr/sbin/system_profiler").exists() else "system_profiler"
    try:
        p_gpu = subprocess.run(
            [sp_bin, "SPDisplaysDataType"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
            check=False,
        )
        if p_gpu.returncode == 0:
            for ln in p_gpu.stdout.decode("utf-8", errors="replace").splitlines():
                s = ln.strip()
                if s.startswith("Chipset Model:") and not gpu_model:
                    gpu_model = s.split(":", 1)[1].strip()
                elif "VRAM" in s and ":" in s and vram_mb == 0:
                    val_part = s.split(":", 1)[1].strip().upper()
                    digits = "".join(ch for ch in val_part if ch.isdigit())
                    if digits:
                        num = int(digits)
                        vram_mb = num * 1024 if "GB" in val_part else num
    except Exception:
        pass

    name = gpu_model or cpu_brand or "Apple Metal GPU"
    is_apple_silicon = "apple m" in name.lower() or "apple m" in cpu_brand.lower()
    if is_apple_silicon and vram_mb == 0:
        # Apple Silicon Unified Memory allows ~75% Metal GPU working set allocation
        vram_mb = int(round(ram_gb * 1024 * 0.75))
    return name, vram_mb, (is_apple_silicon or vram_mb >= 4096)


def macos_videotoolbox_encoder_args(
    quality: int = 68,
    bitrate: str = "8M",
    arch: str | None = None,
) -> list[str]:
    """
    Return architecture-safe FFmpeg `h264_videotoolbox` arguments:
      - Apple Silicon (`arm64`): supports hardware constant-quality `-q:v`.
      - Intel Mac (`x86_64`): `-q:v` fails with `EINVAL (-22)` on Intel GVA/software VT;
        must use target bitrate `-b:v`.
    """
    machine = (arch or platform.machine()).lower()
    if machine in ("arm64", "aarch64"):
        return ["-c:v", "h264_videotoolbox", "-q:v", str(int(quality)), "-allow_sw", "1"]
    return ["-c:v", "h264_videotoolbox", "-b:v", bitrate, "-allow_sw", "1"]


@functools.lru_cache(maxsize=8)
def _probe_ffmpeg_videotoolbox(ffmpeg_exe: str | None) -> bool:
    if not ffmpeg_exe or sys.platform != "darwin":
        return False
    try:
        vt_args = macos_videotoolbox_encoder_args(quality=68, bitrate="8M")
        proc = subprocess.run(
            [
                ffmpeg_exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=320x180:d=0.1",
                "-frames:v",
                "2",
                *vt_args,
                "-pix_fmt",
                "yuv420p",
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


@functools.lru_cache(maxsize=2)
def _probe_nvidia_gpu() -> tuple[str, int]:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi and sys.platform == "win32":
        cand = Path(r"C:\Windows\System32\nvidia-smi.exe")
        if cand.exists():
            nvidia_smi = str(cand)
    if not nvidia_smi:
        return "", 0

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
            creationflags=creationflags,
            check=False,
        )
        if proc.returncode == 0:
            line = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()
            if line:
                parts = [p.strip() for p in line[0].split(",")]
                if len(parts) >= 2:
                    return parts[0], int(float(parts[1]))
    except Exception:
        pass
    return "", 0


@functools.lru_cache(maxsize=2)
def _probe_fallback_win32_gpu() -> tuple[str, int]:
    if sys.platform != "win32":
        return "Generic Display Adapter", 0
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | "
                "Where-Object { $_.Name -notmatch 'Virtual|MuMu|Remote|Basic' } | "
                "Select-Object -First 1 -ExpandProperty Name",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
            creationflags=creationflags,
            check=False,
        )
        name = proc.stdout.decode("utf-8", errors="replace").strip()
        if name:
            return name, 0
    except Exception:
        pass
    return "Integrated / Unknown GPU", 0


@functools.lru_cache(maxsize=8)
def _probe_ffmpeg_nvenc(ffmpeg_exe: str | None, has_nvidia: bool) -> bool:
    if not ffmpeg_exe or not has_nvidia:
        return False
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        # Test a tiny 1-frame 64x64 null encode to prove h264_nvenc actually initializes on this driver
        proc = subprocess.run(
            [
                ffmpeg_exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=128x128:d=0.1",
                "-frames:v",
                "1",
                "-c:v",
                "h264_nvenc",
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
            creationflags=creationflags,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def evaluate_hardware_capabilities(
    config: "StudioConfig",
    *,
    override_specs: dict | None = None,
) -> HardwareReport:
    """
    Measure host CPU, RAM, Disk, GPU VRAM, Vulkan, NVENC, and optional AI binaries,
    producing an honest 15-feature readiness matrix and upfront Vietnamese warnings
    whenever the machine lacks hardware or optional packs for specific features.
    """
    if override_specs is not None:
        cpu_threads = int(override_specs.get("cpu_threads", 4))
        ram_gb = float(override_specs.get("ram_total_gb", 8.0))
        disk_gb = float(override_specs.get("disk_free_gb", 20.0))
        gpu_name = str(override_specs.get("gpu_name", "Intel UHD Graphics"))
        vram_mb = int(override_specs.get("vram_mb", 0))
        has_nvidia = bool(override_specs.get("has_nvidia", False))
        has_nvenc = bool(override_specs.get("has_nvenc", False))
        has_vulkan = bool(override_specs.get("has_vulkan", False))
    else:
        cpu_threads = os.cpu_count() or 4
        ram_gb = _measure_ram_gb()
        try:
            disk_gb = round(shutil.disk_usage(config.storage_path).free / (1024**3), 1)
        except Exception:
            disk_gb = 20.0

        ff_resolved = (
            config.resolve_executable(config.video.ffmpeg_bin, "ffmpeg")
            if hasattr(config, "resolve_executable")
            else None
        )
        ff_cfg = config.resolve_path(config.video.ffmpeg_bin)
        ff_bin = str(ff_resolved) if ff_resolved else (str(ff_cfg) if ff_cfg.exists() else shutil.which("ffmpeg"))

        if sys.platform == "darwin":
            gpu_name, vram_mb, has_nvidia = _probe_macos_gpu(ram_gb)
            has_nvenc = _probe_ffmpeg_videotoolbox(ff_bin)
            has_vulkan = _check_vulkan_available()
        else:
            gpu_name, vram_mb = _probe_nvidia_gpu()
            has_nvidia = bool(gpu_name)
            if not has_nvidia:
                gpu_name, vram_mb = _probe_fallback_win32_gpu()
            has_nvenc = _probe_ffmpeg_nvenc(ff_bin, has_nvidia)
            has_vulkan = _check_vulkan_available()

    exe_ext = ".exe" if sys.platform == "win32" else ""
    realesrgan_bin = config.bin_path / f"realesrgan-ncnn-vulkan{exe_ext}"
    rife_bin = config.bin_path / f"rife-ncnn-vulkan{exe_ext}"
    lipsync_cli = config.bin_path / "lipsync" / f"run_lipsync{exe_ext}"
    lipsync_py = config.bin_path / "lipsync" / "infer.py"

    has_realesrgan = realesrgan_bin.exists()
    has_rife = rife_bin.exists()
    has_local_lipsync = lipsync_cli.exists() or lipsync_py.exists()
    has_llm_key = bool(getattr(config.ai, "llm_api_key", "").strip())
    has_lipsync_key = bool(getattr(config.ai, "lipsync_api_key", "").strip())

    # Classify overall hardware tier
    if has_nvidia and vram_mb >= 5800 and ram_gb >= 15.0:
        tier = "FULL_STUDIO"
        tier_label = f"CẤU HÌNH TỐI ĐA ({gpu_name} {vram_mb // 1024}GB • RAM {ram_gb:.0f}GB)"
    elif has_vulkan and (vram_mb >= 3800 or has_nvidia) and ram_gb >= 11.5:
        tier = "MID_GPU"
        tier_label = f"MÁY TẦM TRUNG CÓ CARD RỜI ({gpu_name} • RAM {ram_gb:.0f}GB)"
    else:
        tier = "BASIC_CPU"
        tier_label = f"MÁY PHỔ THÔNG / VĂN PHÒNG ({gpu_name} • RAM {ram_gb:.0f}GB)"

    warnings: list[str] = []
    features: list[FeatureReadiness] = []

    # Check RAM & Disk baseline
    if ram_gb < 8.0:
        warnings.append(
            f"RAM hệ thống thấp ({ram_gb:.1f} GB < 8 GB): Nên hạ Số luồng song song xuống 1 luồng để tránh tràn bộ nhớ khi mở trình duyệt Patchright."
        )
    if disk_gb < 5.0:
        warnings.append(
            f"Ổ cứng còn trống ít ({disk_gb:.1f} GB < 5 GB): Ghép video dài hoặc nâng nét 4K/60fps có thể bị đầy ổ đĩa."
        )

    # [01] Video Agent
    if has_llm_key:
        features.append(FeatureReadiness("[01]", "Trợ Lý Đạo Diễn AI (Tự viết kịch bản phân cảnh)", "READY", "Đã kết nối khóa API AI thông minh + Bộ khung kịch bản nội bộ."))
    else:
        features.append(FeatureReadiness("[01]", "Trợ Lý Đạo Diễn AI (Tự viết kịch bản phân cảnh)", "READY", "Chạy bộ dựng kịch bản thương mại có sẵn (có thể gắn thêm khóa Gemini/DeepSeek nếu muốn viết sâu hơn)."))

    # [02]..[13] Core Studio Features
    core_ready_specs = [
        ("[02]", "Điều Khiển Góc Máy & Ống Kính Điện Ảnh", "Sẵn sàng 100% trên mọi cấu hình."),
        ("[03]", "Kho Nguyên Liệu Đồng Nhất (@Nhân vật + #Sản phẩm + $Bối cảnh)", "Sẵn sàng đồng bộ tự động xuyên suốt mọi tài khoản."),
        ("[04]", "Thuyết Minh Giọng Đọc AI Đa Ngôn Ngữ + Khớp Thời Lượng", "Tích hợp sẵn giọng đọc tự nhiên tiếng Việt, Anh, Trung, Nhật."),
        ("[05]", "Đóng Phụ Đề Nổi Karaoke Tự Động (.ass & .srt)", "Sẵn sàng đóng phụ đề nhảy từng chữ lên video."),
        ("[06]", "Xoay Khung Ngang 16:9 ↔ Dọc 9:16 Tự Bắt Khuôn Mặt + Đóng Logo", "Tự động bám theo khuôn mặt nhân vật & đóng dấu thương hiệu."),
        ("[07]", "Tiếng Động Môi Trường & Nhạc Nền Tự Giảm Âm Khi Có Thoại", "Kho âm thanh nội bộ + bộ trộn tự làm nhỏ nhạc nền sẵn sàng."),
        ("[08]", "Tự Cắt Đuôi Nhòe Cuối Cảnh & Đổi Thứ Tự Phân Cảnh", "Tự động lọc bỏ khung hình đơ/mờ ở cuối mỗi đoạn video."),
        ("[09]", "Xem Trước Ảnh Phác Thảo & Khóa Khung Hình Đầu–Cuối", "Sẵn sàng tạo ảnh xem trước và khóa đầu–cuối cho Hình ảnh → Video."),
        ("[11]", "Kho 12 Khuôn Mẫu Video Thương Mại Dựng Sẵn", "Sẵn sàng nạp kịch bản bán hàng / phim ngắn chỉ với 1 cú nhấp."),
        ("[12]", "Đan Xen Cảnh Quay Phụ Minh Họa Trên Nền Giọng Đọc", "Sẵn sàng lồng cảnh cận sản phẩm mà vẫn giữ liền mạch lời thoại."),
        ("[13]", "Xuất Thẳng Dự Án Tách Lớp Sang Phần Mềm CapCut Máy Tính", "Sẵn sàng xuất riêng từng lớp Video, Giọng đọc, Nhạc nền và Phụ đề."),
    ]
    for code, fname, desc in core_ready_specs:
        features.append(FeatureReadiness(code, fname, "READY", desc))

    # [10] Multi-Take Parallel A/B QA
    if ram_gb < 8.0 or cpu_threads < 4:
        features.append(
            FeatureReadiness(
                "[10]",
                "Quay Nhiều Lần Song Song & Tự Chọn Bản Nét Nhất",
                "FALLBACK",
                "Máy ít bộ nhớ RAM/CPU: các bản quay thử sẽ chạy nối tiếp nhau để giữ máy mượt.",
            )
        )
    else:
        features.append(
            FeatureReadiness(
                "[10]",
                "Quay Nhiều Lần Song Song & Tự Chọn Bản Nét Nhất",
                "READY",
                f"Đủ bộ nhớ RAM ({ram_gb:.0f}GB) & {cpu_threads} luồng xử lý để quay nhiều bản và tự chấm độ nét.",
            )
        )

    # Sort features by code so far before appending [14] and [15]
    features.sort(key=lambda f: f.code)

    # [14] 2K/4K Upscale & 60fps Interpolation
    if has_vulkan and (has_nvidia or vram_mb >= 3800):
        if has_realesrgan and has_rife:
            features.append(
                FeatureReadiness(
                    "[14]",
                    "Nâng Nét 2K/4K & Làm Mượt 60fps (GPU Vulkan)",
                    "READY",
                    f"Đã có đủ GPU {gpu_name} + bộ nhân Real-ESRGAN & RIFE Vulkan.",
                )
            )
        else:
            enc_note = "NVENC GPU" if has_nvenc else "CPU"
            features.append(
                FeatureReadiness(
                    "[14]",
                    "Nâng Nét 2K/4K & Làm Mượt 60fps",
                    "FALLBACK",
                    f"GPU {gpu_name} đạt chuẩn! Hiện dùng bộ nâng nét FFmpeg Lanczos+CAS & 60fps ({enc_note}); bấm 'Tải Gói AI Vulkan' trong Cài đặt để bật AI Super-Resolution.",
                )
            )
    else:
        warnings.append(
            f"Thiếu GPU rời mạnh cho mục [14] ({gpu_name}): Nâng nét 4K & bù khung 60fps bằng AI Vulkan sẽ rất chậm hoặc không khả dụng — hệ thống tự chuyển sang nâng nét nhẹ bằng FFmpeg CPU."
        )
        features.append(
            FeatureReadiness(
                "[14]",
                "Nâng Nét 2K/4K & Làm Mượt 60fps",
                "LIMITED",
                "Không phát hiện card đồ họa rời đủ VRAM -> chỉ dùng chế độ làm nét FFmpeg Lanczos tiêu chuẩn trên CPU.",
            )
        )

    # [15] Talking Avatar Lip-Sync
    if has_nvidia and vram_mb >= 5800:
        if has_local_lipsync:
            features.append(
                FeatureReadiness(
                    "[15]",
                    "Nhép Khẩu Hình Nhân Vật (AI Lip-Sync)",
                    "READY",
                    f"Card {gpu_name} ({vram_mb // 1024}GB VRAM) + nhân Lip-Sync Offline sẵn sàng 100%.",
                )
            )
        elif has_lipsync_key:
            features.append(
                FeatureReadiness(
                    "[15]",
                    "Nhép Khẩu Hình Nhân Vật (AI Lip-Sync)",
                    "READY",
                    f"Đang kết nối cổng Cloud Lip-Sync API (Card {gpu_name} cũng đủ chuẩn cài nhân Offline vào bin/lipsync).",
                )
            )
        else:
            features.append(
                FeatureReadiness(
                    "[15]",
                    "Nhép Khẩu Hình Nhân Vật (AI Lip-Sync)",
                    "FALLBACK",
                    f"Card {gpu_name} ({vram_mb // 1024}GB) ĐỦ CHUẨN chạy Offline, nhưng chưa chép model vào bin/lipsync hoặc điền API Key -> tạm dùng chế độ ghép khớp tiếng + chuyển động Ken Burns.",
                )
            )
    else:
        if has_lipsync_key:
            features.append(
                FeatureReadiness(
                    "[15]",
                    "Nhép Khẩu Hình Nhân Vật (AI Lip-Sync)",
                    "FALLBACK",
                    "Máy không có card NVIDIA RTX ≥ 6GB VRAM -> tự động chuyển nhép môi qua Cloud Lip-Sync API.",
                )
            )
        else:
            warnings.append(
                f"Không đủ card NVIDIA RTX ≥ 6GB VRAM cho mục [15] Nhép môi Offline (máy hiện tại: {gpu_name}, VRAM {vram_mb}MB) và chưa điền Cloud Lip-Sync API Key -> tính năng nhép khẩu hình AI sẽ tắt, chỉ lồng tiếng thuyết minh thường."
            )
            features.append(
                FeatureReadiness(
                    "[15]",
                    "Nhép Khẩu Hình Nhân Vật (AI Lip-Sync)",
                    "LIMITED",
                    "Thiếu card NVIDIA RTX ≥ 6GB VRAM và chưa có Cloud Lip-Sync API Key -> không thể nhép môi AI.",
                )
            )

    return HardwareReport(
        cpu_threads=cpu_threads,
        ram_total_gb=ram_gb,
        disk_free_gb=disk_gb,
        gpu_name=gpu_name,
        vram_mb=vram_mb,
        has_nvidia=has_nvidia,
        has_nvenc=has_nvenc,
        has_vulkan=has_vulkan,
        has_realesrgan_bin=has_realesrgan,
        has_rife_bin=has_rife,
        has_local_lipsync_bin=has_local_lipsync,
        has_cloud_llm_key=has_llm_key,
        has_cloud_lipsync_key=has_lipsync_key,
        tier=tier,
        tier_label=tier_label,
        features=features,
        warnings=warnings,
    )
