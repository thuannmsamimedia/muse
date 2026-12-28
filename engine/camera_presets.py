from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

SHOT_SIZE_PRESETS: dict[str, str] = {
    "auto": "",
    "extreme_closeup": "extreme close-up macro shot focusing on fine facial and surface texture",
    "closeup": "intimate portrait close-up shot, expressive eyes and crisp facial detail",
    "medium": "medium waist-up cinematic shot, balanced subject and environment framing",
    "three_quarter": "three-quarter American cowboy shot showing posture and outfit",
    "wide": "wide establishing shot showcasing full subject inside grand environment",
    "overhead": "high-angle overhead bird's-eye perspective looking down",
}

CAMERA_MOTION_PRESETS: dict[str, str] = {
    "auto": "",
    "static_tripod": "locked-off static tripod camera, ultra-stable composition",
    "dolly_in": "smooth slow motorized dolly-in toward subject building tension",
    "pull_back": "cinematic dolly pull-back revealing surrounding environment",
    "orbit_360": "smooth circular 360-degree gimbal orbit around subject",
    "tracking_follow": "low-angle Steadicam tracking shot following subject movement",
    "crane_up": "sweeping crane jib rising upward for dramatic reveal",
    "whip_pan": "dynamic kinetic whip-pan camera transition with natural motion streak",
    "fpv_drone": "agile FPV drone fly-through gliding smoothly through space",
    "handheld": "organic subtle handheld documentary camera movement",
}

LENS_PRESETS: dict[str, str] = {
    "auto": "",
    "anamorphic_35mm": "shot on 35mm anamorphic cinema lens, oval bokeh, subtle horizontal flare",
    "portrait_85mm": "85mm f/1.4 prime lens, creamy shallow depth-of-field background separation",
    "ultrawide_16mm": "16mm ultra-wide rectilinear cinema lens, deep dramatic perspective",
    "macro_probe": "24mm Laowa macro probe lens, razor-sharp foreground detail",
    "vintage_cooke": "vintage Cooke Panchro cinema glass, warm organic halation",
}

LIGHTING_PRESETS: dict[str, str] = {
    "auto": "",
    "golden_hour": "warm golden-hour sunlight with soft volumetric rim light",
    "cyberpunk_neon": "wet reflective streets bathed in contrasting teal and amber neon lights",
    "studio_commercial": "clean three-point softbox commercial studio lighting, crisp specular highlights",
    "moody_noir": "dramatic high-contrast chiaroscuro low-key cinema lighting",
    "daylight_airy": "bright natural diffused daylight, airy editorial color palette",
}

SHOT_SIZE_LABELS: dict[str, str] = {
    "auto": "Cỡ cảnh: Tự động",
    "extreme_closeup": "Cỡ cảnh: Đặc tả siêu cận",
    "closeup": "Cỡ cảnh: Cận cảnh gương mặt",
    "medium": "Cỡ cảnh: Trung cảnh (Nửa người)",
    "three_quarter": "Cỡ cảnh: Góc 3/4 trang phục",
    "wide": "Cỡ cảnh: Toàn cảnh rộng",
    "overhead": "Cỡ cảnh: Góc cao từ trên xuống",
}

CAMERA_MOTION_LABELS: dict[str, str] = {
    "auto": "Máy quay: Tự động",
    "static_tripod": "Máy quay: Chân máy cố định",
    "dolly_in": "Máy quay: Tiến chậm vào chủ thể",
    "pull_back": "Máy quay: Lùi dần mở rộng cảnh",
    "orbit_360": "Máy quay: Xoay vòng 360 độ",
    "tracking_follow": "Máy quay: Đi theo chuyển động",
    "crane_up": "Máy quay: Nâng cao mở toàn cảnh",
    "whip_pan": "Máy quay: Lia nhanh chuyển cảnh",
    "fpv_drone": "Máy quay: Bay lướt xuyên không gian",
    "handheld": "Máy quay: Cầm tay chân thực",
}

LENS_LABELS: dict[str, str] = {
    "auto": "Ống kính: Tự động",
    "anamorphic_35mm": "Ống kính: Điện ảnh màn rộng 35mm",
    "portrait_85mm": "Ống kính: Chân dung xóa phông 85mm",
    "ultrawide_16mm": "Ống kính: Góc siêu rộng 16mm",
    "macro_probe": "Ống kính: Cận cảnh chi tiết sản phẩm",
    "vintage_cooke": "Ống kính: Màu phim cổ điển ấm",
}

LIGHTING_LABELS: dict[str, str] = {
    "auto": "Ánh sáng: Tự động",
    "golden_hour": "Ánh sáng: Nắng chiều hoàng hôn",
    "cyberpunk_neon": "Ánh sáng: Đèn đêm đô thị rực rỡ",
    "studio_commercial": "Ánh sáng: Phòng quay thương mại",
    "moody_noir": "Ánh sáng: Tương phản điện ảnh trầm",
    "daylight_airy": "Ánh sáng: Ban ngày tự nhiên",
}


@dataclass
class CameraPresetConfig:
    shot_size: str = "auto"
    camera_motion: str = "auto"
    lens: str = "auto"
    lighting: str = "auto"

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | dict[str, Any] | None) -> "CameraPresetConfig":
        if not raw:
            return cls()
        data = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(data, dict):
            return cls()
        return cls(
            shot_size=str(data.get("shot_size", "auto")),
            camera_motion=str(data.get("camera_motion", "auto")),
            lens=str(data.get("lens", "auto")),
            lighting=str(data.get("lighting", "auto")),
        )


def apply_camera_preset_to_prompt(base_prompt: str, preset: CameraPresetConfig | dict[str, Any] | str | None) -> str:
    cfg = preset if isinstance(preset, CameraPresetConfig) else CameraPresetConfig.from_json(preset)
    directives = [
        SHOT_SIZE_PRESETS.get(cfg.shot_size, ""),
        CAMERA_MOTION_PRESETS.get(cfg.camera_motion, ""),
        LENS_PRESETS.get(cfg.lens, ""),
        LIGHTING_PRESETS.get(cfg.lighting, ""),
    ]
    active = [d for d in directives if d and d.lower() not in base_prompt.lower()]
    if not active:
        return base_prompt.strip()
    return f"{base_prompt.strip()} [Camera: {', '.join(active)}]"
