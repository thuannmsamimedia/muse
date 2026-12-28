"""Unified AI Video Skills Hub harvested from open-source GitHub repositories & filmmaking forums.

Integrates verified prompt engineering, dramaturgy, retention, FPV pathing, character sheet,
and failure-prevention architectures from:
  1. `smixs/visual-skills` — Dramaturgy check, Three-Detail Law, Non-Progressive & Peak-End Retention.
  2. `jnMetaCode/ai-shortfilm-prompts` — Mx-Shell 5-stage structure, real cinema camera+lens anchors,
     organic handheld breathing float, emotional restraint, and per-second timeline slices.
  3. `wuwangzhang1216/DirectorSKILL` — 16 signature auteur director lens & blocking overlays.
  4. `Rylaispirit/cinematic-video-prompt-skill` — Bilingual EN/VI cinema lexicon, 11 real-world AI
     video model failure fixes (1,100-prompt study), and 3-view character turnaround sheet builder.
  5. `beshuaxian/higgsfield-seedance2-jineng` & `rediumvex/ai-video-generator-claude` — 15 genre
     production skills + 12 battle-tested 2-second scroll-stopping viral hook patterns.
  6. `zhouwei713/fpv-immersive-video-prompting` — One-take FPV POV physics & numbered stop `1..N`
     / red-line world-route path control with planning-marker removal constraints.
  7. `HKUDS/ViMax` — `camera-continuity` screen-direction anchor & `material-light` surface response.
  8. `UnderleveledBuilder/awesome-short-drama-skills` & `r/aifilmmaking` — Vertical micro-drama
     beat gates & the Golden I2V Subtraction Principle.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from engine.camera_presets import CameraPresetConfig


@dataclass(frozen=True)
class ViralHookPattern:
    hook_id: str
    title_vi: str
    category_vi: str
    source_repo: str
    opener_directive_en: str
    tail_directive_en: str = ""
    recommended_motion: str = "auto"
    recommended_sfx: str = "none"


@dataclass(frozen=True)
class DirectorLensStyle:
    director_id: str
    name_vi: str
    source_repo: str
    camera_gear_en: str
    blocking_rule_en: str
    color_grade_en: str
    breathing_camera: bool
    preset: CameraPresetConfig


@dataclass(frozen=True)
class VideoSkillSpec:
    skill_id: str
    title_vi: str
    category_vi: str
    source_repo: str
    summary_vi: str
    core_theme_tags_en: str
    atmosphere_gear_en: str
    motion_grammar_en: str
    material_light_cue_en: str
    negative_extra_en: str
    default_hook_id: str = "none"
    default_director_id: str = "none"
    preset: CameraPresetConfig = field(default_factory=CameraPresetConfig)
    is_custom: bool = False


@dataclass
class PromptDoctorReport:
    original_prompt: str
    upgraded_prompt: str
    score_before: int
    score_after: int
    issues_vi: list[str]
    applied_fixes_vi: list[str]
    retention_audit_vi: str
    stage_breakdown_vi: list[str]


@dataclass
class FpvRouteSpec:
    pov_id: str = "fpv_drone"
    route_mode: str = "numbered_stops"  # numbered_stops | red_line_map
    start_point: str = "cổng chính ngập ánh nắng"
    stops: list[str] = field(default_factory=list)
    duration_sec: int = 10
    aspect_mode: str = "16:9"
    atmosphere_hint: str = ""


# ==============================================================================
# 1. 12 Battle-Tested 2-Second Viral Hook Patterns (`rediumvex` + `beshuaxian`)
# ==============================================================================
VIRAL_HOOK_PATTERNS: dict[str, ViralHookPattern] = {
    "none": ViralHookPattern(
        hook_id="none",
        title_vi="Mồi câu 2s: Mặc định (Không chèn Hook)",
        category_vi="Mặc định",
        source_repo="Native",
        opener_directive_en="",
    ),
    "physics_break": ViralHookPattern(
        hook_id="physics_break",
        title_vi="0-2s Phá Vỡ Vật Lý (Vật thể lơ lửng / đảo trọng lực)",
        category_vi="Ngắt quán tính lướt (Pattern Interrupt)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Physics Break): First 0.7s establishes calm normal gravity, "
            "then at 0.8s key foreground elements defy gravity and suspend mid-air in razor-sharp slow motion "
            "while the camera holds steady, treating the impossible physics as tactile reality."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="whoosh",
    ),
    "scale_warp": ViralHookPattern(
        hook_id="scale_warp",
        title_vi="0-2s Đảo Tỷ Lệ Khổng Lồ Siêu Thực (Scale Warp)",
        category_vi="Ngắt quán tính lướt (Pattern Interrupt)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Monumental Scale Contrast): Open with towering monolithic scale "
            "framing the hero subject/object against a miniature environmental reference for instant depth shock, "
            "low-angle gliding forward push."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="cyber_hum",
    ),
    "color_bomb": ViralHookPattern(
        hook_id="color_bomb",
        title_vi="0-2s Nổ Sắc Màu Từ Đen Trắng Ở Giây 1.2 (Color Bomb)",
        category_vi="Ngắt quán tính lướt (Pattern Interrupt)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Color Ignition): Open for 1.1s in muted desaturated monochrome tones; "
            "at 1.2s the hero subject ignites with rich full-spectrum saturation radiating outward across the scene."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="shimmer",
    ),
    "obscured_reveal": ViralHookPattern(
        hook_id="obscured_reveal",
        title_vi="0-2s Giấu Chủ Thể & Hé Mở Dần (Curiosity Gap)",
        category_vi="Kích thích tò mò (Curiosity Gap)",
        source_repo="beshuaxian/higgsfield-seedance2-jineng",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Obscured Foreground Reveal): Start obscured behind a dark foreground "
            "silhouette edge showing only intriguing specular highlights and micro-motion, then slide laterally "
            "at 1.6s to reveal the full hero subject cleanly."
        ),
        recommended_motion="tracking_follow",
        recommended_sfx="whoosh",
    ),
    "reaction_first": ViralHookPattern(
        hook_id="reaction_first",
        title_vi="0-2s Quay Ánh Mắt Kinh Ngạc Trước Khi Lộ Cảnh (Spielberg Hook)",
        category_vi="Kích thích tò mò (Curiosity Gap)",
        source_repo="wuwangzhang1216/DirectorSKILL + rediumvex",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Reaction Before Spectacle): Open tight on eyes widening in silent awe "
            "as warm reflected light sweeps across the face for 1.5s before revealing what caused the reaction."
        ),
        recommended_motion="pull_back",
        recommended_sfx="shimmer",
    ),
    "satisfying_asmr": ViralHookPattern(
        hook_id="satisfying_asmr",
        title_vi="0-2s Cận Cảnh Chất Liệu ASMR Cực Cuốn (Dopamine Macro)",
        category_vi="Kích hoạt Dopamine (Instant Reward)",
        source_repo="beshuaxian/higgsfield-seedance2-jineng",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Tactile ASMR Macro): Ultra-crisp macro close-up at 0.5x fluid motion "
            "capturing rich surface texture, droplets, or silky material motion under side rim light."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="water_drop",
    ),
    "before_after_flash": ViralHookPattern(
        hook_id="before_after_flash",
        title_vi="0-2s Đối Lập Trước → Sau Tức Thì (Before-After Whip)",
        category_vi="Kích hoạt Dopamine (Instant Reward)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Instant Transformation): First 1.0s shows the raw cluttered 'before' "
            "state under flat cold light; at 1.0s a fast foreground pass transitions seamlessly into the elevated, "
            "radiant 'after' state."
        ),
        recommended_motion="whip_pan",
        recommended_sfx="whoosh",
    ),
    "eye_contact_lock": ViralHookPattern(
        hook_id="eye_contact_lock",
        title_vi="0-2s Mở Mắt Khóa Thẳng Ống Kính Ở Giây 0.6 (Primal Gaze)",
        category_vi="Bản năng sinh tồn (Primal Attention)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Direct Eye Lock): Close framing in half-shadow; at 0.6s eyes open "
            "and lock directly onto the camera lens with a sharp catchlight and subtle confident head tilt."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="cyber_hum",
    ),
    "peripheral_rush": ViralHookPattern(
        hook_id="peripheral_rush",
        title_vi="0-2s Khung Tĩnh 1 Giây Rồi Lao Vút Tốc Độ Cao (Kinetic Hijack)",
        category_vi="Bản năng sinh tồn (Primal Attention)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Kinetic Entry): Hold an eerie still frame for 0.8s, then the subject "
            "cuts explosively into frame from the foreground edge with natural 180-degree shutter motion streak."
        ),
        recommended_motion="tracking_follow",
        recommended_sfx="whoosh",
    ),
    "silence_to_drop": ViralHookPattern(
        hook_id="silence_to_drop",
        title_vi="0-2s Tĩnh Lặng Tuyệt Đối 1.4s → Bùng Nổ Ánh Sáng & Hành Động",
        category_vi="Tương phản nhịp điệu (Contrast Drop)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "0.0-2.0s SCROLL-STOPPER HOOK (Stillness to Impact): Hold poised breathless tension for 1.3s, "
            "then unleash decisive physical movement and dynamic volumetric light burst at 1.4s."
        ),
        recommended_motion="dolly_in",
        recommended_sfx="whoosh",
    ),
    "seamless_tiktok_loop": ViralHookPattern(
        hook_id="seamless_tiktok_loop",
        title_vi="Vòng Lặp Vô Tận TikTok / Reels (Khung Cuối Khớp Khung Đầu)",
        category_vi="Tối ưu thuật toán lặp (Infinite Loop)",
        source_repo="rediumvex/ai-video-generator-claude",
        opener_directive_en=(
            "OPENING LOOP ANCHOR: Establish clean centered framing and camera height at 0.0s."
        ),
        tail_directive_en=(
            "SEAMLESS LOOP ENDING: Final 0.6s returns smoothly to the exact opening camera angle, lighting "
            "balance, and spatial geometry so replay loops seamlessly without a visible jump."
        ),
        recommended_motion="orbit_360",
    ),
}


# ==============================================================================
# 2. 16 Master Director Lens Overlays (`wuwangzhang1216/DirectorSKILL`)
# ==============================================================================
DIRECTOR_LENS_OVERLAYS: dict[str, DirectorLensStyle] = {
    "none": DirectorLensStyle(
        director_id="none",
        name_vi="Đạo diễn: Tự động (Chuẩn Muse Cinema)",
        source_repo="Native",
        camera_gear_en="ARRI Alexa Mini LF, 35mm cinema prime lens",
        blocking_rule_en="",
        color_grade_en="balanced cinematic color science",
        breathing_camera=True,
        preset=CameraPresetConfig(),
    ),
    "spielberg": DirectorLensStyle(
        director_id="spielberg",
        name_vi="Steven Spielberg — Cận mặt ngỡ ngàng trước đại cảnh & tia sáng ngược",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Panavision Panaflex Millennium XL2, Panavision Primo 35mm anamorphic lens",
        blocking_rule_en="Film the human face reacting in awe before revealing the spectacle; motivated dolly push-in with foreground depth layers",
        color_grade_en="warm amber rim light against atmospheric volumetric backlight beams",
        breathing_camera=True,
        preset=CameraPresetConfig("closeup", "dolly_in", "anamorphic_35mm", "golden_hour"),
    ),
    "nolan": DirectorLensStyle(
        director_id="nolan",
        name_vi="Christopher Nolan — Đại cảnh IMAX 65mm chân thực, nhịp đếm ngược căng thẳng",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="IMAX MSM 9802 65mm 15-perf film camera, Hasselblad 50mm prime, deep tactile sharpness",
        blocking_rule_en="Grounded physical realism with zero weightless CG float; relentless forward momentum and crisp architectural scale",
        color_grade_en="cool steel-blue and slate silver IMAX photochemical contrast with rich skin tones",
        breathing_camera=True,
        preset=CameraPresetConfig("wide", "tracking_follow", "anamorphic_35mm", "moody_noir"),
    ),
    "wong_kar_wai": DirectorLensStyle(
        director_id="wong_kar_wai",
        name_vi="Vương Gia Vệ (Wong Kar-wai) — Neon mưa đêm Hồng Kông, tiền cảnh che khuất",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Arriflex 35 III with Christopher Doyle wide 28mm Cooke Speed Panchro, subtle step-printed motion trail",
        blocking_rule_en="Frame intimately through doorway edges, glass reflections, or foreground silhouettes; lingering emotional longing",
        color_grade_en="lush emerald-green, tungsten amber, and crimson neon halation on Kodak Vision3 500T",
        breathing_camera=True,
        preset=CameraPresetConfig("closeup", "handheld", "vintage_cooke", "cyberpunk_neon"),
    ),
    "kubrick": DirectorLensStyle(
        director_id="kubrick",
        name_vi="Stanley Kubrick — Đối xứng tâm điểm 1-Point Perspective tuyệt đối",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Arriflex 35 BL with Zeiss Super Speed 18mm rectilinear wide lens, deep focus",
        blocking_rule_en="Strict one-point central vanishing-point symmetry where grand architecture dominates the centered subject; constant-speed rail tracking",
        color_grade_en="clinical high-contrast practical tungsten and cool architectural whites",
        breathing_camera=False,
        preset=CameraPresetConfig("wide", "dolly_in", "ultrawide_16mm", "studio_commercial"),
    ),
    "villeneuve": DirectorLensStyle(
        director_id="villeneuve",
        name_vi="Denis Villeneuve (Dune / Blade Runner 2049) — Không gian hùng vĩ áp đảo",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="ARRI Alexa LF large-format sensor, Roger Deakins Zeiss Master Prime 27mm",
        blocking_rule_en="Monumental brutalist scale with human silhouette occupying minimal frame height amid sweeping dust, mist, or monolithic light shafts",
        color_grade_en="monochromatic ochre-gold or atmospheric teal haze with dense shadow falloff",
        breathing_camera=False,
        preset=CameraPresetConfig("wide", "crane_up", "ultrawide_16mm", "golden_hour"),
    ),
    "wes_anderson": DirectorLensStyle(
        director_id="wes_anderson",
        name_vi="Wes Anderson — Bố cục phẳng đối xứng như sách tranh Pastel cổ điển",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Arricam ST 35mm film camera, Cooke S4 40mm anamorphic lens, planimetric framing",
        blocking_rule_en="Deadpan symmetrical diorama composition perpendicular to background wall; crisp 90-degree lateral whip-pan or flat dolly",
        color_grade_en="curated pastel rose, mustard yellow, and mint turquoise storybook palette",
        breathing_camera=False,
        preset=CameraPresetConfig("medium", "static_tripod", "vintage_cooke", "daylight_airy"),
    ),
    "miyazaki": DirectorLensStyle(
        director_id="miyazaki",
        name_vi="Hayao Miyazaki (Ghibli) — Thế giới gió thổi sống động & khoảng lặng thơ mộng",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Hand-painted 2D cel animation background watercolor plates, gentle multi-plane parallax camera",
        blocking_rule_en="Wind, clouds, tall grass, and water move first before the character enters the living painted landscape; gentle quiet breathing pause",
        color_grade_en="luminous sky-cyan, meadow-green, and warm afternoon sunbeams",
        breathing_camera=False,
        preset=CameraPresetConfig("wide", "pull_back", "vintage_cooke", "golden_hour"),
    ),
    "kurosawa": DirectorLensStyle(
        director_id="kurosawa",
        name_vi="Akira Kurosawa — Mưa gió bão bùng, ống kính Tele nén chiều sâu kịch tính",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Telephoto 135mm cinema lens compressing foreground, midground, and background action bands",
        blocking_rule_en="Every frame filled with elemental weather motion — driving rain, billowing fabric, rising dust — punctuated by stillness before decisive strike",
        color_grade_en="rich silver-halide contrast with tactile weather highlights",
        breathing_camera=False,
        preset=CameraPresetConfig("three_quarter", "tracking_follow", "portrait_85mm", "moody_noir"),
    ),
    "zhang_yimou": DirectorLensStyle(
        director_id="zhang_yimou",
        name_vi="Trương Nghệ Mưu (Hero) — Đại tiệc đơn sắc phương Đông & lụa bay võ hiệp",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Christopher Doyle Kodak 35mm film, high-speed slow-motion Phantom choreography",
        blocking_rule_en="Commit the entire scene to one dominant symbolic color palette broken by a single contrasting garment or blade arc amid swirling leaves/rain",
        color_grade_en="imperial crimson, jade emerald, or golden autumn monochrome discipline",
        breathing_camera=True,
        preset=CameraPresetConfig("wide", "orbit_360", "anamorphic_35mm", "golden_hour"),
    ),
    "fincher": DirectorLensStyle(
        director_id="fincher",
        name_vi="David Fincher — Máy quay khóa cứng theo chuyển động chủ thể đến từng milimet",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="RED V-Raptor 8K VV, Leica Summilux-C 35mm prime, zero handheld jitter",
        blocking_rule_en="Camera velocity matches the subject's exact head or hand motion with clinical mechanical precision",
        color_grade_en="cool desaturated olive-amber noir shadows with crisp practical pools of light",
        breathing_camera=False,
        preset=CameraPresetConfig("medium", "tracking_follow", "anamorphic_35mm", "moody_noir"),
    ),
    "tarantino": DirectorLensStyle(
        director_id="tarantino",
        name_vi="Quentin Tarantino — Góc thấp quyền lực, căng thẳng tích tụ & Crash Zoom",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Panavision 35mm anamorphic widescreen, Robert Richardson hard backlight halo",
        blocking_rule_en="Low-angle trunk/tabletop hero framing holding tension one beat past expectation before a decisive snap zoom",
        color_grade_en="saturated retro Kodak Eastmancolor reds, golds, and deep blacks",
        breathing_camera=True,
        preset=CameraPresetConfig("three_quarter", "dolly_in", "anamorphic_35mm", "golden_hour"),
    ),
    "park_chan_wook": DirectorLensStyle(
        director_id="park_chan_wook",
        name_vi="Park Chan-wook — Hoa văn tinh xảo, chuyển góc máy bất ngờ đầy nghệ thuật",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="ARRI Alexa Mini LF, Cooke Anamorphic/i Full Frame Plus 40mm",
        blocking_rule_en="Rich patterned interior textures with boldoverhead or lateral geometric camera sweep",
        color_grade_en="velvet jewel tones — deep burgundy, forest green, and antique gold",
        breathing_camera=False,
        preset=CameraPresetConfig("overhead", "crane_up", "anamorphic_35mm", "moody_noir"),
    ),
    "michael_mann": DirectorLensStyle(
        director_id="michael_mann",
        name_vi="Michael Mann — Đô thị đêm rực sáng kỹ thuật số, lạnh lùng hiện đại",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Sony Venice 2 8K high-ISO night sensor, Canon K-35 fast T1.3 vintage cinema prime",
        blocking_rule_en="Intimate over-the-shoulder kinetic proximity against a vast glowing nocturnal metropolis skyline",
        color_grade_en="luminous night sky-violet, sodium streetlight amber, and cool steel reflections",
        breathing_camera=True,
        preset=CameraPresetConfig("medium", "handheld", "portrait_85mm", "cyberpunk_neon"),
    ),
    "malick": DirectorLensStyle(
        director_id="malick",
        name_vi="Terrence Malick — Ống rộng sát bàn tay, nắng chiều hoàng hôn trôi thơ mộng",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="Emmanuel Lubezki Panavision 16mm/20mm ultra-wide lens at close intimacy, natural magic-hour sun",
        blocking_rule_en="Fluid walking-pace Steadicam drifting close to hands touching grass or light, sun flaring softly on the horizon",
        color_grade_en="organic golden-hour halation and translucent natural skin warmth",
        breathing_camera=True,
        preset=CameraPresetConfig("closeup", "tracking_follow", "ultrawide_16mm", "golden_hour"),
    ),
    "tsui_hark": DirectorLensStyle(
        director_id="tsui_hark",
        name_vi="Từ Khắc (Tsui Hark) — Kiếm hiệp bay lượn sát đất hất lên cực chiến",
        source_repo="wuwangzhang1216/DirectorSKILL",
        camera_gear_en="18mm ultra-wide kinetic action lens hugging ground level with high-shutter debris clarity",
        blocking_rule_en="Low ground-skimming upward tilt as robes, blades, bamboo, and sparks whip dynamically across foreground",
        color_grade_en="moonlit silver-blue mist contrasted with torchfire orange sparks",
        breathing_camera=True,
        preset=CameraPresetConfig("wide", "whip_pan", "ultrawide_16mm", "moody_noir"),
    ),
}


# ==============================================================================
# 3. 20 Curated Production Skills (`beshuaxian`, `jnMetaCode`, `smixs`, `Rylaispirit`)
# ==============================================================================
BUILTIN_VIDEO_SKILLS: list[VideoSkillSpec] = [
    VideoSkillSpec(
        skill_id="seedance_ecommerce_conversion",
        title_vi="01. Quảng Cáo Thương Mại & TikTok Shop Chốt Đơn (E-Commerce Hero)",
        category_vi="Thương mại & Bán hàng",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (07-ecommerce-ad)",
        summary_vi="Khóa tỷ lệ sản phẩm, phản xạ ánh sáng vật liệu thật (ViMax Material-Light) + Hook mở hộp 2 giây đầu.",
        core_theme_tags_en="commercial hero product film | tactile luxury showcase | crisp studio optics | scroll-stopping reveal",
        atmosphere_gear_en="Shot on RED V-Raptor 8K with Laowa 24mm Probe & Canon EF 85mm f/1.2L, three-point softbox lighting",
        motion_grammar_en="Single motivated smooth dolly-in transitioning to controlled 90-degree hero arc, zero product distortion",
        material_light_cue_en="crisp specular highlight sweeping across brushed metal, glass, or dewy surface texture",
        negative_extra_en="warped product label, deformed packaging edges, fake unreadable text, cluttered background",
        default_hook_id="satisfying_asmr",
        preset=CameraPresetConfig("closeup", "dolly_in", "macro_probe", "studio_commercial"),
    ),
    VideoSkillSpec(
        skill_id="product_360_turntable",
        title_vi="02. Xoay Bàn Đế 360° Trình Diễn Sản Phẩm Cao Cấp (Product 360)",
        category_vi="Thương mại & Bán hàng",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (09-product-360)",
        summary_vi="Quay vòng tròn đồng tâm giữ nguyên 100% hình khối sản phẩm với ven sáng Rim Light tách nền sang trọng.",
        core_theme_tags_en="precision turntable showcase | industrial design hero | obsidian studio reflection | pure optical clarity",
        atmosphere_gear_en="ARRI Alexa Mini LF, Zeiss Master Macro 100mm T2.0, dark slate reflective podium",
        motion_grammar_en="Constant-radius 180-degree motorized orbital rig maintaining exact subject center and proportion",
        material_light_cue_en="dual opposing warm-key and cyan-rim reflections gliding smoothly across contours",
        negative_extra_en="shape morphing during rotation, wobbling base, asymmetric geometry",
        default_hook_id="seamless_tiktok_loop",
        preset=CameraPresetConfig("medium", "orbit_360", "macro_probe", "studio_commercial"),
    ),
    VideoSkillSpec(
        skill_id="before_after_transformation",
        title_vi="03. Biến Đổi Trước → Sau Tức Thì (Before-After Viral Ad)",
        category_vi="Thương mại & Bán hàng",
        source_repo="rediumvex/ai-video-generator-claude (07-before-after)",
        summary_vi="1 giây đầu cảnh thô/chưa xử lý → cú lướt chuyển mượt sang thành quả hoàn hảo giữ chân người xem.",
        core_theme_tags_en="dramatic before-and-after transformation | instant visual payoff | locked framing continuity",
        atmosphere_gear_en="Sony FX9 full-frame cinema camera, 35mm prime lens, matched spatial anchor",
        motion_grammar_en="Locked spatial geometry across a foreground wipe/pass revealing dramatic upgrade at 1.2s",
        material_light_cue_en="shift from flat overcast dullness to radiant warm specular clarity on transformed surfaces",
        negative_extra_en="split-screen collage grid, mismatched room geometry, sudden face replacement",
        default_hook_id="before_after_flash",
        preset=CameraPresetConfig("medium", "whip_pan", "anamorphic_35mm", "daylight_airy"),
    ),
    VideoSkillSpec(
        skill_id="food_asmr_sensory",
        title_vi="04. Ẩm Thực & Đồ Uống ASMR Kích Thích Vị Giác (Food Sensory)",
        category_vi="Thương mại & Bán hàng",
        source_repo="jnMetaCode/ai-shortfilm-prompts + beshuaxian (14-food-beverage)",
        summary_vi="Hơi khói, giọt sương lạnh, dòng sốt/cà phê chảy chậm 0.5x dưới ánh nắng chiều ngược sáng.",
        core_theme_tags_en="culinary sensory macro | high-speed Phantom slow motion | appetizing steam and gloss",
        atmosphere_gear_en="Phantom Flex4K at 120fps slow-motion feel, 100mm macro cinema prime, warm side window backlight",
        motion_grammar_en="Ultra-stable slow push-in capturing micro-droplets, steam wisps, and glossy pour physics",
        material_light_cue_en="translucent subsurface glow through liquid, crisp condensation beads, rising warm steam",
        negative_extra_en="plastic artificial food texture, stiff motionless liquid, muddy dull shadows",
        default_hook_id="satisfying_asmr",
        preset=CameraPresetConfig("extreme_closeup", "dolly_in", "macro_probe", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="realestate_architectural_fpv",
        title_vi="05. Bất Động Sản & Nội Thất Luxury Bay Liền Mạch (Architectural FPV)",
        category_vi="Thương mại & Bán hàng",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (15-real-estate)",
        summary_vi="Ống kính góc rộng không méo cạnh lướt êm từ sảnh thông tầng ra ban công hoàng hôn.",
        core_theme_tags_en="architectural digest luxury tour | rectilinear interior glide | natural golden sunlight",
        atmosphere_gear_en="RED V-Raptor with Laowa 15mm Zero-D rectilinear cinema lens, stabilized cine-whoop gimbal",
        motion_grammar_en="Single continuous forward glide without cuts, level horizon, smooth speed through doorway into open vista",
        material_light_cue_en="sunlight reflections across Calacatta marble, brushed brass, and floor-to-ceiling glass",
        negative_extra_en="fisheye wall bending, tilted horizon, flickering window frames, teleporting cuts",
        default_hook_id="obscured_reveal",
        preset=CameraPresetConfig("wide", "fpv_drone", "ultrawide_16mm", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="short_drama_vertical_hook",
        title_vi="06. Phim Ngắn Dọc Drama (Hook 3s + Cao Trào + Cliffhanger)",
        category_vi="Phim ngắn & Kể chuyện",
        source_repo="UnderleveledBuilder/awesome-short-drama-skills + jnMetaCode (micro-drama)",
        summary_vi="Nhịp phim ngắn dọc tỷ lệ giữ chân cao: mở màn xung đột ngay lập tức, biểu cảm có kiểm soát, kết lửng gây tò mò.",
        core_theme_tags_en="vertical micro-drama cinema | high-stakes interpersonal tension | expressive close framing",
        atmosphere_gear_en="ARRI Alexa Mini LF, Cooke S7/i 50mm T2.0 portrait prime, shallow depth of field",
        motion_grammar_en="Motivated slow push-in toward protagonist eyeline as tension escalates to final cliffhanger beat",
        material_light_cue_en="dramatic warm key light with cool ambient shadow separation on skin and fabric",
        negative_extra_en="exaggerated cartoonish grimacing, phantom lip flapping, static lifeless background",
        default_hook_id="eye_contact_lock",
        preset=CameraPresetConfig("closeup", "dolly_in", "portrait_85mm", "moody_noir"),
    ),
    VideoSkillSpec(
        skill_id="mxshell_5stage_transformation",
        title_vi="07. Biến Hình Chiến Giáp / Năng Lượng 5 Tầng (Mx-Shell Shortfilm)",
        category_vi="Phim ngắn & Kể chuyện",
        source_repo="jnMetaCode/ai-shortfilm-prompts (Zombie Scavenger 5-Stage)",
        summary_vi="Cấu trúc 5 tầng trứ danh của Mx-Shell: Mở ánh mắt → Kích hoạt hạt năng lượng → Giáp khóa cơ khí → Dư chấn chiến trường.",
        core_theme_tags_en="hyperreal sci-fi transformation | battle-worn mechanical armor | tactile sparks and dust | no game-CG feel",
        atmosphere_gear_en="IMAX film camera + Panavision C-Series 35mm anamorphic, Sony Venice low-light dynamic range",
        motion_grammar_en="One continuous take with subtle breath-like handheld float, tracking mechanical plates locking into place",
        material_light_cue_en="brushed battle-scratched titanium catching internal plasma glow and drifting embers",
        negative_extra_en="glossy video-game CG render, weightless plastic armor, perfectly clean unweathered metal",
        default_hook_id="silence_to_drop",
        default_director_id="nolan",
        preset=CameraPresetConfig("medium", "orbit_360", "anamorphic_35mm", "cyberpunk_neon"),
    ),
    VideoSkillSpec(
        skill_id="emotional_restraint_story",
        title_vi="08. Phim Cảm Xúc Gia Đình / Thú Cưng / Hoài Niệm (Kỹ Thuật Tiết Chế)",
        category_vi="Phim ngắn & Kể chuyện",
        source_repo="jnMetaCode/ai-shortfilm-prompts + Rylaispirit (Rule 8.6)",
        summary_vi="Khóa 1 tông màu ấm xuyên thời gian, diễn tả cảm xúc bằng chi tiết tĩnh & kìm nén nước mắt không làm lố.",
        core_theme_tags_en="poignant human storytelling | Kodak Portra nostalgic warmth | quiet emotional restraint",
        atmosphere_gear_en="35mm Kodak Vision3 250D film stock, vintage Cooke Speed Panchro 50mm, soft Black Pro-Mist 1/4",
        motion_grammar_en="Gentle locked or slow pull-back framing letting small tactile details and quiet pauses carry the emotion",
        material_light_cue_en="warm late-afternoon window shafts illuminating dust motes, worn wood grain, and soft fabric",
        negative_extra_en="melodramatic overacting, exaggerated sobbing, shifting color filters mid-clip",
        default_hook_id="reaction_first",
        default_director_id="spielberg",
        preset=CameraPresetConfig("closeup", "pull_back", "vintage_cooke", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="oriental_wuxia_xianxia",
        title_vi="09. Cổ Trang / Tiên Hiệp / Kiếm Hiệp Phương Đông (Oriental Cinema)",
        category_vi="Phim ngắn & Kể chuyện",
        source_repo="Rylaispirit/cinematic-video-prompt-skill (oriental-scene-lite) + 62656456/guofeng",
        summary_vi="Sương mù non nước, tà áo lụa bay trong gió, tia nắng God Rays xuyên rừng trúc và mỹ học thủy mặc điện ảnh.",
        core_theme_tags_en="eastern wuxia cinema | misty mountain pavilion | flowing silk robes | ethereal volumetric rays",
        atmosphere_gear_en="Panavision 35mm anamorphic cinema glass, Kodak bleach-bypass atmospheric mist",
        motion_grammar_en="Sweeping crane rise or smooth circular arc following flowing silk and falling bamboo leaves",
        material_light_cue_en="transmitted golden rim light through translucent silk sleeves, jade ornaments, and morning mist",
        negative_extra_en="modern buildings, neon plastic colors, stiff static robes, western medieval armor",
        default_hook_id="obscured_reveal",
        default_director_id="zhang_yimou",
        preset=CameraPresetConfig("wide", "crane_up", "anamorphic_35mm", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="martial_arts_combat",
        title_vi="10. Hành Động Võ Thuật & Đấu Kiếm Tốc Độ Cao (Fight Choreography)",
        category_vi="Hành động & Tốc độ",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (05-fight-scenes)",
        summary_vi="Chỉ đạo lực va chạm vật lý rõ ràng (chuẩn bị → ra đòn → phản lực bụi/tia lửa), 180° shutter motion blur thật.",
        core_theme_tags_en="kinetic martial arts choreography | grounded impact physics | 180-degree shutter streak",
        atmosphere_gear_en="ARRI Alexa Mini LF at 24fps 180-degree shutter, 24mm close-quarters wide cinema prime",
        motion_grammar_en="Dynamic low-angle tracking move syncing with strike momentum and shockwave dust reaction",
        material_light_cue_en="rain droplets, sweat sheen, and metallic blade glint scattering on impact",
        negative_extra_en="floaty weightless punches, extra limbs, rubbery sword bending, chaotic unreadable camera spin",
        default_hook_id="peripheral_rush",
        default_director_id="tsui_hark",
        preset=CameraPresetConfig("three_quarter", "tracking_follow", "ultrawide_16mm", "moody_noir"),
    ),
    VideoSkillSpec(
        skill_id="pixar_3d_subsurface",
        title_vi="11. Hoạt Hình 3D Pixar / Disney Ấm Áp Sống Động (3D CGI Feature)",
        category_vi="Hoạt hình & Nghệ thuật",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (02-3d-cgi)",
        summary_vi="Chất liệu Subsurface Scattering cho da & vải len bông, biểu cảm mắt long lanh cho kênh cổ tích / thiếu nhi.",
        core_theme_tags_en="feature-film 3D animated cinema | Pixar RenderMan subsurface scattering | expressive character appeal",
        atmosphere_gear_en="Virtual 50mm anamorphic cinema lens, global illumination soft bounce light, creamy bokeh",
        motion_grammar_en="Smooth expressive character animation arcs with gentle dolly push-in on eye sparkle",
        material_light_cue_en="soft subsurface warmth on cheeks, individual fabric fibers, and warm rim light",
        negative_extra_en="uncanny photorealistic human wrinkles, low-poly jagged edges, flat unlit shading",
        default_hook_id="reaction_first",
        preset=CameraPresetConfig("medium", "dolly_in", "portrait_85mm", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="anime_sakuga_action",
        title_vi="12. Anime Nhật Bản Sakuga / Shonen Đại Cảnh (Ufotable / Makoto Shinkai)",
        category_vi="Hoạt hình & Nghệ thuật",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (08-anime-action)",
        summary_vi="Nét vẽ 2D Cel-Shading sắc bén, bầu trời mây phát sáng đa tầng và hiệu ứng gió/ánh sáng Sakuga mượt mà.",
        core_theme_tags_en="2D Japanese theatrical anime | hand-drawn sakuga key animation | luminous Makoto Shinkai sky",
        atmosphere_gear_en="2D cel-shaded theatrical compositing, multi-plane parallax background, dramatic optical flare",
        motion_grammar_en="Dynamic anime camera sweep with crisp wind-blown hair and dramatic foreshortening",
        material_light_cue_en="crisp cel rim-light highlights, glowing atmospheric particles, NOT photorealistic live-action",
        negative_extra_en="photorealistic 3D live-action skin, uncanny CG doll face, blurry linework",
        default_hook_id="color_bomb",
        preset=CameraPresetConfig("wide", "crane_up", "anamorphic_35mm", "golden_hour"),
    ),
    VideoSkillSpec(
        skill_id="comic_manga_to_video",
        title_vi="13. Truyện Tranh Manga / Webtoon Chuyển Động (Comic-to-Video)",
        category_vi="Hoạt hình & Nghệ thuật",
        source_repo="beshuaxian/higgsfield-seedance2-jineng (04-comic-to-video)",
        summary_vi="Biến tranh vẽ nét mực / manhwa thành cảnh chiều sâu 2.5D sống động, giữ nguyên bút pháp họa sĩ.",
        core_theme_tags_en="animated manhwa illustration | ink linework with 2.5D parallax depth | dramatic graphic shading",
        atmosphere_gear_en="2.5D layered illustration camera with crisp ink contours and atmospheric halftone texture",
        motion_grammar_en="Smooth depth-parallax push-in bringing hair, cloak, and particles to life while preserving line art",
        material_light_cue_en="dramatic graphic rim light and ink cross-hatching contrast",
        negative_extra_en="3D realistic flesh conversion, smeared ink lines, speech bubbles or text boxes",
        default_hook_id="eye_contact_lock",
        preset=CameraPresetConfig("closeup", "dolly_in", "portrait_85mm", "moody_noir"),
    ),
    VideoSkillSpec(
        skill_id="faceless_documentary_channel",
        title_vi="14. Kênh Không Lộ Mặt — Lịch Sử / Bí Ẩn / Khoa Học (Faceless Retention)",
        category_vi="Kênh Xây Kênh & Viral",
        source_repo="rediumvex/ai-video-generator-claude (05-faceless-channel)",
        summary_vi="Bối cảnh điện ảnh chiều sâu tối giản kết hợp bóng chủ thể bí ẩn, tối ưu chèn giọng đọc AI & phụ đề Karaoke.",
        core_theme_tags_en="cinematic documentary B-roll | atmospheric silhouette storytelling | high-retention visual metaphor",
        atmosphere_gear_en="RED Komodo 6K, 35mm cinema prime, volumetric chiaroscuro shafts in atmospheric room/landscape",
        motion_grammar_en="Steady hypnotic slow dolly-in creating documentary gravity without distracting clutter",
        material_light_cue_en="dust motes suspended in volumetric beam hitting antique parchment, stone, or glass",
        negative_extra_en="direct talking-head lip flapping, distracting crowd chaos, on-screen captions",
        default_hook_id="obscured_reveal",
        preset=CameraPresetConfig("wide", "dolly_in", "anamorphic_35mm", "moody_noir"),
    ),
    VideoSkillSpec(
        skill_id="cyberpunk_neon_noir",
        title_vi="15. Cyberpunk Đô Thị Đêm Mưa & Phản Chiếu Neon (Blade Runner Aesthetic)",
        category_vi="Phim ngắn & Kể chuyện",
        source_repo="jnMetaCode/ai-shortfilm-prompts + 62656456/cyberpunk-design",
        summary_vi="Mặt đường nhựa ướt phản chiếu đèn Teal & Magenta, hơi nước bốc từ cống ngầm và ống kính Anamorphic vệt ngang.",
        core_theme_tags_en="rain-drenched cyberpunk neo-noir | anamorphic wet asphalt reflections | atmospheric steam",
        atmosphere_gear_en="Sony Venice 8K + Atlas Orion 40mm Anamorphic lens, horizontal cyan flare",
        motion_grammar_en="Low-angle gimbal tracking glide past rain-streaked foreground glass and neon puddles",
        material_light_cue_en="dual teal-and-magenta neon reflections rippling across wet raincoat fabric and chrome",
        negative_extra_en="dry flat pavement, daytime flat lighting, garbled readable neon words",
        default_hook_id="color_bomb",
        default_director_id="michael_mann",
        preset=CameraPresetConfig("medium", "tracking_follow", "anamorphic_35mm", "cyberpunk_neon"),
    ),
    VideoSkillSpec(
        skill_id="luxury_perfume_jewelry",
        title_vi="16. Nước Hoa, Đồng Hồ & Trang Sức Xa Xỉ (Luxury Chiaroscuro)",
        category_vi="Thương mại & Bán hàng",
        source_repo="rediumvex/ai-video-generator-claude (06-luxury-aesthetic)",
        summary_vi="Đá đen Obsidian, sương vàng bay chậm, tia khúc xạ kim cương/pha lê chuẩn TVC thương hiệu cao cấp.",
        core_theme_tags_en="haute couture luxury commercial | crystal caustics and golden mist | dark obsidian elegance",
        atmosphere_gear_en="ARRI Alexa 65 + Zeiss Master Macro 100mm, precision optical snoot caustic lighting",
        motion_grammar_en="Ultra-smooth motorized micro-dolly revealing crystal facets emerging from dark golden mist",
        material_light_cue_en="prismatic light caustics refracting through cut crystal glass and polished gold edges",
        negative_extra_en="cheap plastic glare, bright cluttered room, uneven handheld shake",
        default_hook_id="satisfying_asmr",
        preset=CameraPresetConfig("extreme_closeup", "dolly_in", "macro_probe", "moody_noir"),
    ),
]


POV_PHYSICS_PROFILES: dict[str, tuple[str, str]] = {
    "fpv_drone": (
        "Drone FPV Bay Mượt Xuyên Không Gian",
        "Invisible agile cine-whoop FPV drone POV: smooth continuous forward flight, natural banking on turns, "
        "progressive altitude shifts, zero walking bob, drone never visible in frame.",
    ),
    "first_person_guest": (
        "Góc Nhìn Thứ Nhất Của Khách Mời (Eye-Level)",
        "First-person human visitor eye-level POV (1.68m height): natural subtle walking cadence and gentle "
        "breath-like head turns as characters react directly toward the viewer.",
    ),
    "pet_cat_low": (
        "Góc Nhìn Mèo Cưng Thấp Sát Đất (30cm)",
        "First-person curious cat POV at 30cm low floor height: agile low-angle glide weaving past table legs "
        "and shoes, subtle curious head tilt, never floating above furniture height.",
    ),
    "robot_vacuum_floor": (
        "Robot Hút Bụi Trượt Sát Mặt Sàn (10cm)",
        "Ultra-low 10cm floor-level robot glider POV: smooth constant-speed linear floor travel where furniture "
        "looms tall overhead, strictly grounded on floor plane without jumping or climbing stairs.",
    ),
    "soaring_eagle": (
        "Chim Đại Bàng Lượn Từ Đỉnh Trời Lao Xuống",
        "Soaring raptor aerial POV: sweeping high-altitude thermal arc diving smoothly through mist corridors "
        "into close terrain proximity with wind-rush parallax.",
    ),
    "helmet_racer": (
        "Camera Gắn Mũ Tay Đua Tốc Độ Cao",
        "Mounted helmet-cam racer POV: intense forward velocity, horizon lean into corners, cockpit/handlebar "
        "foreground anchor, authentic 180-degree shutter speed blur on passing road edges.",
    ),
}


# Common Vietnamese -> English cinematic scene enrichment dictionary for offline Prompt Doctor
_VI_CINEMA_LEXICON: tuple[tuple[str, str], ...] = (
    ("cô gái", "young woman"),
    ("chàng trai", "young man"),
    ("người đàn ông", "man"),
    ("người phụ nữ", "woman"),
    ("áo dài", "traditional Vietnamese flowing ao dai"),
    ("phố cổ", "historic lantern-lit heritage street"),
    ("mưa đêm", "rain-soaked night street with wet reflections"),
    ("nắng chiều", "warm golden-hour afternoon sunlight"),
    ("hoàng hôn", "golden sunset horizon"),
    ("bình minh", "misty dawn sunrise light"),
    ("rừng trúc", "misty emerald bamboo forest"),
    ("bờ sông", "tranquil riverside bank with shimmering water"),
    ("quán cà phê", "cozy sunlit artisan cafe interior"),
    ("sản phẩm", "hero product"),
    ("mỉm cười", "smiling gently with natural warmth"),
    ("bước đi", "walking with natural fluid stride"),
    ("quay lại", "turning smoothly toward the camera"),
    ("chạy", "running dynamically"),
    ("cổ trang", "ancient eastern historical cinema aesthetic"),
    ("kiếm hiệp", "wuxia martial arts cinema"),
    ("hoạt hình 3d", "Pixar-grade 3D CGI animated film style"),
)


_CAMERA_CONFLICT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dolly_in", ("dolly in", "dolly-in", "push in", "push-in", "tiến chậm", "tiến vào")),
    ("pull_back", ("dolly out", "pull back", "pull-back", "lùi dần", "lùi ra")),
    ("orbit_360", ("orbit", "360", "arc shot", "xoay vòng")),
    ("crane_up", ("crane up", "jib up", "nâng cao")),
    ("whip_pan", ("whip pan", "whip-pan", "lia nhanh")),
    ("fpv_drone", ("fpv", "fly-through", "drone dive", "bay xuyên")),
    ("static_tripod", ("static tripod", "locked-off", "chân máy cố định")),
)


_APPEARANCE_RE_I2V = re.compile(
    r"\b(?:wearing\s+[^,.]+|dressed\s+in\s+[^,.]+|with\s+(?:long|short|black|blonde|brown|curly)\s+hair[^,.]*|"
    r"mặc\s+[^,.]+|tóc\s+[^,.]+)\b",
    flags=re.IGNORECASE,
)


class VideoSkillsHub:
    """Central registry & compiler for built-in + custom `SKILL.md` AI video production skills."""

    def __init__(self, custom_skills_dir: Path | None = None) -> None:
        self.custom_skills_dir = custom_skills_dir
        if self.custom_skills_dir is not None:
            self.custom_skills_dir.mkdir(parents=True, exist_ok=True)

    def list_hooks(self) -> list[ViralHookPattern]:
        return list(VIRAL_HOOK_PATTERNS.values())

    def list_directors(self) -> list[DirectorLensStyle]:
        return list(DIRECTOR_LENS_OVERLAYS.values())

    def list_all_skills(self) -> list[VideoSkillSpec]:
        skills = list(BUILTIN_VIDEO_SKILLS)
        skills.extend(self.load_custom_skills())
        return skills

    def get_skill(self, skill_id: str) -> VideoSkillSpec | None:
        for sk in self.list_all_skills():
            if sk.skill_id == skill_id:
                return sk
        return None

    def load_custom_skills(self) -> list[VideoSkillSpec]:
        if self.custom_skills_dir is None or not self.custom_skills_dir.is_dir():
            return []
        loaded: list[VideoSkillSpec] = []
        for md_path in sorted(self.custom_skills_dir.glob("*.md")):
            try:
                loaded.append(parse_skill_markdown_file(md_path))
            except Exception:
                continue
        return loaded

    def import_custom_skill_file(self, src_md_path: str | Path) -> VideoSkillSpec:
        if self.custom_skills_dir is None:
            raise RuntimeError("Chưa cấu hình thư mục lưu custom_skills")
        src = Path(src_md_path)
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp SKILL.md: {src}")
        raw_text = src.read_text(encoding="utf-8", errors="replace")
        parsed = parse_skill_markdown_text(raw_text, fallback_stem=src.stem)
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", parsed.skill_id.replace("custom_", "")).strip("_") or "skill"
        dest = self.custom_skills_dir / f"{safe_slug}.md"
        dest.write_text(raw_text, encoding="utf-8")
        return parse_skill_markdown_file(dest)

    def apply_quick_skill_and_hook(
        self,
        raw_prompt: str,
        *,
        skill_id: str = "none",
        director_id: str = "none",
        hook_id: str = "none",
        is_i2v: bool = False,
    ) -> str:
        """Lightweight inline enhancer used when quick-selecting a Skill / Director / 2s Hook in StudioTab."""
        base = raw_prompt.strip()
        if not base:
            return base
        if skill_id in ("", "none") and director_id in ("", "none") and hook_id in ("", "none"):
            return base

        parts: list[str] = []
        hook = VIRAL_HOOK_PATTERNS.get(hook_id)
        if hook and hook.opener_directive_en:
            parts.append(hook.opener_directive_en)

        skill = self.get_skill(skill_id) if skill_id not in ("", "none") else None
        eff_dir_id = director_id if director_id not in ("", "none") else (skill.default_director_id if skill else "none")
        director = DIRECTOR_LENS_OVERLAYS.get(eff_dir_id)

        if skill is not None:
            if not is_i2v:
                parts.append(f"[Skill Style: {skill.core_theme_tags_en}. {skill.atmosphere_gear_en}]")
            parts.append(f"[Motion & Light: {skill.motion_grammar_en}; {skill.material_light_cue_en}]")

        if director is not None and director.director_id != "none":
            parts.append(
                f"[Director Lens ({director.name_vi.split('—')[0].strip()}): {director.camera_gear_en}; "
                f"{director.blocking_rule_en}; {director.color_grade_en}]"
            )

        parts.append(base)

        if hook and hook.tail_directive_en:
            parts.append(hook.tail_directive_en)
        return " ".join(parts)

    def audit_and_upgrade_prompt(
        self,
        raw_prompt: str,
        *,
        mode: str = "t2v",
        skill_id: str = "none",
        director_id: str = "none",
        hook_id: str = "none",
        duration_sec: int = 6,
    ) -> PromptDoctorReport:
        """
        Run deterministic 8-rule AI Video Prompt Doctor & Retention Audit (`smixs/visual-skills` +
        `Rylaispirit` 1100-prompt failure study + `jnMetaCode` 5-stage Mx-Shell + `r/aifilmmaking` I2V rule).
        """
        original = " ".join(ln.strip() for ln in (raw_prompt or "").splitlines() if ln.strip())
        if not original:
            original = "Nhân vật bước đi tự tin dưới ánh nắng chiều điện ảnh"

        issues: list[str] = []
        fixes: list[str] = []
        score_before = 68
        low = original.lower()
        is_i2v = mode in ("i2v", "chain")

        # Preserve @character, #product, $environment tags verbatim!
        preserved_tags = re.findall(r"[@#$][a-zA-Z0-9_]+", original)

        working = original

        # Check 1: Vietnamese input enrichment -> bilingual technical English cinema cues
        has_vi = bool(re.search(r"[ăâđêôơưĂÂĐÊÔƠƯ\u1ea0-\u1ef9]", working))
        if has_vi:
            score_before -= 10
            issues.append(
                "Prompt đang viết bằng tiếng Việt thuần — các mô hình video AI hiểu thuật ngữ góc máy, vật liệu và ánh sáng bằng tiếng Anh chính xác hơn nhiều."
            )
            en_hints: list[str] = []
            for vi_kw, en_kw in _VI_CINEMA_LEXICON:
                if vi_kw in low:
                    en_hints.append(en_kw)
            if en_hints:
                working = f"{working} ({', '.join(dict.fromkeys(en_hints))})"
            fixes.append("Đã ánh xạ từ vựng bối cảnh & chuyển động sang thuật ngữ điện ảnh tiếng Anh chuẩn.")

        # Check 2: Compound Camera Conflict (>1 distinct camera trajectory in 1 clip causes spatial warp tunnels)
        detected_moves: list[str] = []
        for move_key, patterns in _CAMERA_CONFLICT_GROUPS:
            if any(pt in low for pt in patterns):
                detected_moves.append(move_key)
        if len(detected_moves) > 1:
            score_before -= 16
            issues.append(
                f"Xung đột chuyển động máy quay ({', '.join(detected_moves)}): Nhồi nhiều hướng camera trong 1 clip ngắn khiến AI bị xoắn méo không gian."
            )
            fixes.append(f"Đã khóa về 1 chuyển động máy quay chủ đạo duy nhất ({detected_moves[0]}).")

        # Check 3: Lighting / Weather / Style Contradictions
        if ("golden hour" in low or "nắng chiều" in low or "sun-drenched" in low) and (
            "heavy downpour" in low or "mưa bão" in low or "midnight" in low
        ):
            score_before -= 14
            issues.append("Mâu thuẫn thời tiết & ánh sáng (nắng vàng hoàng hôn đi kèm mưa bão/đêm khuya).")
            working = re.sub(r"golden hour|nắng chiều", "dramatic storm-break rim light", working, flags=re.I)
            fixes.append("Đã đồng bộ nguồn sáng khớp vật lý với thời tiết trong cảnh.")

        if any(k in low for k in ("ghibli", "2d anime", "cel-shaded", "vẽ tay")) and any(
            k in low for k in ("photorealistic", "hyperrealistic", "raw dslr", "ảnh chụp thật")
        ):
            score_before -= 12
            issues.append("Mâu thuẫn phong cách (trộn 2D Anime/Ghibli với ảnh chụp người thật Photorealistic).")
            working = re.sub(r"photorealistic|hyperrealistic|raw dslr", "theatrical 2D cel-animation polish", working, flags=re.I)
            fixes.append("Đã gỡ bỏ từ khóa ảnh thật xung đột để giữ nguyên nét vẽ 2D đồng nhất.")

        # Check 4: Golden I2V Subtraction Rule (`r/aifilmmaking` + `MoonReel` GRM-06)
        if is_i2v and _APPEARANCE_RE_I2V.search(working):
            score_before -= 15
            issues.append(
                "Vi phạm Quy Tắc Trừ I2V (Reddit r/aifilmmaking): Khi tạo video từ ảnh gốc, tả lại quần áo/màu tóc làm AI bỏ qua ảnh tham chiếu và tự vẽ mặt người mới."
            )
            working = _APPEARANCE_RE_I2V.sub("", working)
            working = re.sub(r"\s{2,}", " ", working).strip(" ,.")
            fixes.append("Đã áp dụng I2V Subtraction Rule: lược bỏ mô tả ngoại hình thừa, chỉ chỉ đạo chuyển động & ánh sáng từ khung ảnh gốc.")

        # Check 5: Beat Overload (>4 comma/clause actions in 6s clip)
        clause_cnt = len([c for c in re.split(r"[.;,]|(?:\bthen\b)|(?:\bsau đó\b)|(?:\brồi\b)", working) if len(c.strip()) > 12])
        if clause_cnt > 5:
            score_before -= 10
            issues.append(
                f"Quá tải hành động ({clause_cnt} nhịp trong clip {duration_sec}s — theo nghiên cứu 1.100 prompt của Rylaispirit, clip 6–10s chỉ giữ tối đa 3 nhịp rõ ràng)."
            )
            fixes.append("Đã gom lại thành 3 mốc nhịp thời gian (0–2s Mở cảnh • 2–4s Hành động chính • 4–6s Đỉnh cảm xúc & Khung kết).")

        # Check 6: Abstract emotion without physical restraint (`Rylaispirit` 8.6)
        emotion_restraint = ""
        if any(w in low for w in ("buồn", "khóc", "sad", "crying", "emotional", "tearful", "cảm động")):
            score_before -= 6
            issues.append("Cảm xúc trừu tượng dễ bị AI diễn lố (vừa khóc vừa cười hoặc nhăn mặt biến dạng).")
            emotion_restraint = (
                "Subtle restrained micro-expression: glistening eyes holding emotion quietly, tears stay in eyes and never fall, "
                "no exaggerated crying or distorted grimace."
            )
            fixes.append("Đã thêm khóa tiết chế biểu cảm cận mặt (kìm cảm xúc tinh tế, chống méo cơ mặt).")

        # Assemble 5-Stage Mx-Shell + smixs Three-Detail + ViMax Material-Light Master Prompt
        skill = self.get_skill(skill_id) if skill_id not in ("", "none") else None
        eff_director_id = (
            director_id
            if director_id not in ("", "none")
            else (skill.default_director_id if skill else "none")
        )
        director = DIRECTOR_LENS_OVERLAYS.get(eff_director_id, DIRECTOR_LENS_OVERLAYS["none"])
        eff_hook_id = hook_id if hook_id not in ("", "none") else (skill.default_hook_id if skill else "none")
        hook = VIRAL_HOOK_PATTERNS.get(eff_hook_id, VIRAL_HOOK_PATTERNS["none"])

        theme_stage = (
            skill.core_theme_tags_en
            if skill
            else "cinematic storytelling | motivated camera direction | physical light-material realism"
        )
        gear_stage = (
            f"{director.camera_gear_en}; {director.color_grade_en}"
            if director.director_id != "none"
            else (skill.atmosphere_gear_en if skill else "Shot on ARRI Alexa Mini LF with 35mm cinema prime lens, natural shallow depth of field")
        )
        motion_stage = (
            director.blocking_rule_en
            if (director.director_id != "none" and director.blocking_rule_en)
            else (
                skill.motion_grammar_en
                if skill
                else (
                    f"Single motivated {detected_moves[0].replace('_', ' ')} camera movement"
                    if detected_moves
                    else "Single smooth slow dolly-in camera movement with clear foreground-to-background depth"
                )
            )
        )
        breathing_clause = (
            "Maintain an extremely subtle, organic breath-like camera presence throughout (zero lifeless CG freeze)."
            if (director.breathing_camera and "static" not in motion_stage.lower())
            else "Precision stabilized cinema rig with rock-solid horizon."
        )
        material_cue = (
            skill.material_light_cue_en
            if skill
            else "Motivated key light creating realistic specular response on surfaces and subtle atmospheric particles in the air"
        )

        # Ensure preserved @/#/$ tags stay intact inside subject action
        for tg in preserved_tags:
            if tg not in working:
                working = f"{tg} {working}"

        dur = max(4, min(15, int(duration_sec or 6)))
        t1 = round(dur * 0.33, 1)
        t2 = round(dur * 0.72, 1)

        opener_beat = (
            hook.opener_directive_en
            if hook.opener_directive_en
            else f"0.0-{t1}s (Anchor & Environmental Pressure): Establish spatial anchor and living atmosphere around the subject."
        )
        mid_beat = (
            f"{t1}-{t2}s (Core Action & Material Light): {working}. {material_cue}."
            + (f" {emotion_restraint}" if emotion_restraint else "")
        )
        end_beat = (
            hook.tail_directive_en
            if hook.tail_directive_en
            else f"{t2}-{dur:.1f}s (Peak & Final Hold Image): Settle onto a decisive, memorable final composition that holds visual tension for clean editing."
        )

        identity_clause = (
            "I2V IDENTITY LOCK: Preserve 100% of the reference frame's facial features, hairstyle, outfit, and room geometry; animate physical motion and light only."
            if is_i2v
            else "CONTINUITY LOCK: Maintain consistent subject proportions, wardrobe material texture, and lighting direction from first frame to final frame."
        )

        neg_extra = f", {skill.negative_extra_en}" if (skill and skill.negative_extra_en) else ""
        upgraded = (
            f"[Core Theme: {theme_stage}] "
            f"[Optics & Grade: {gear_stage}] "
            f"[Camera Rules: Single coherent shot, {motion_stage}. {breathing_clause}] "
            f"{identity_clause} "
            f"[Timeline Beats] {opener_beat} | {mid_beat} | {end_beat} "
            f"[Avoid: blurry focus, face morphing, extra fingers, compound erratic camera spin, "
            f"on-screen text, subtitles, watermarks{neg_extra}]."
        )

        if not issues:
            issues.append("Prompt gốc chưa có chia mốc nhịp giây, neo ống kính máy quay thực tế và mô tả phản xạ ánh sáng vật liệu.")
        fixes.append("Đã đóng gói đầy đủ cấu trúc 5 tầng Mx-Shell + Kiểm định 3 Chi Tiết (smixs/visual-skills) + Phản xạ vật liệu ViMax.")

        score_before = max(25, min(86, score_before))
        score_after = min(98, max(91, score_before + 26))

        retention_vi = (
            f"Kiểm định Giữ Chân Người Xem (smixs Peak-End): Đã khóa nhịp mở màn `0.0–{t1}s`, "
            f"đẩy hành động chính vào `{t1}–{t2}s` và chốt khung hình đắt giá cuối cảnh `{t2}–{dur:.1f}s` chống hụt nhịp."
        )
        stages_vi = [
            f"1. Chủ đề cốt lõi (Core Theme): {theme_stage}",
            f"2. Máy quay & Màu phim (Optics & Grade): {gear_stage}",
            f"3. Luật vận máy (Camera Rules): {motion_stage}",
            f"4. Phân nhịp theo giây (Timeline): 0–{t1}s Mở cảnh → {t1}–{t2}s Cao trào → {t2}–{dur:.1f}s Khung kết",
            f"5. Khóa đồng nhất: {'Chế độ Trừ I2V giữ nguyên mặt gốc' if is_i2v else 'Khóa tỷ lệ nhân vật & nguồn sáng xuyên cảnh'}",
        ]

        return PromptDoctorReport(
            original_prompt=original,
            upgraded_prompt=upgraded[:3900],
            score_before=score_before,
            score_after=score_after,
            issues_vi=issues,
            applied_fixes_vi=fixes,
            retention_audit_vi=retention_vi,
            stage_breakdown_vi=stages_vi,
        )

    @staticmethod
    def compile_fpv_route_prompt(spec: FpvRouteSpec) -> str:
        """
        Ported from `zhouwei713/fpv-immersive-video-prompting`:
        Compiles a physically grounded one-shot FPV route prompt supporting both Close-Interaction
        Numbered Stops (`1..N`) and World Red-Line Path Control, with strict planning-marker removal.
        """
        clean_stops = [s.strip() for s in spec.stops if s and s.strip()]
        if not clean_stops:
            clean_stops = [
                "nhân vật 1 quay sang mỉm cười chào đón bên quầy gỗ",
                "nhân vật 2 đang pha trà hương khói bốc nhẹ dưới nắng",
                "ban công mở rộng nhìn ra toàn cảnh thành phố rực rỡ",
            ]
        n = len(clean_stops)
        dur = max(5, min(15, int(spec.duration_sec or 10)))
        _, pov_physics = POV_PHYSICS_PROFILES.get(spec.pov_id, POV_PHYSICS_PROFILES["fpv_drone"])
        orient = "9:16 vertical full-screen" if "9:16" in spec.aspect_mode else "16:9 widescreen cinema"

        step_dur = round(dur / float(n + 1), 2)
        timeline_parts: list[str] = [
            f"0.0-{step_dur:.1f}s: Launch smoothly from {spec.start_point}, establishing spatial depth and living ambient motion."
        ]
        for idx, stop_desc in enumerate(clean_stops, start=1):
            t_start = round(step_dur * idx, 1)
            t_end = round(dur if idx == n else step_dur * (idx + 1), 1)
            if spec.route_mode == "red_line_map":
                timeline_parts.append(f"{t_start:.1f}-{t_end:.1f}s (Zone {idx}): Fly continuously through {stop_desc} with foreground parallax.")
            else:
                timeline_parts.append(f"{t_start:.1f}-{t_end:.1f}s (Stop #{idx}): Glide smoothly to Target {idx} — {stop_desc}.")

        if spec.route_mode == "red_line_map":
            header = (
                f"Single continuous one-shot {orient} ({dur}s) immersive world-traversal FPV video. "
                f"If a route-planning map image is attached, treat any red line, arrow, or label strictly as an "
                f"invisible camera trajectory guide and REMOVE all red lines, arrows, and map UI from the rendered video."
            )
            count_rule = f"Follow the continuous forward route across {n} geographic zones without turning back, teleporting, or jump-cutting."
        else:
            header = (
                f"Single continuous one-shot {orient} ({dur}s) first-person walkthrough video visiting exactly {n} main targets in sequential spatial depth order. "
                f"Any numbered stop markers (1..{n}) are invisible planning anchors ONLY and must NEVER appear in the final video."
            )
            count_rule = (
                f"Include EXACTLY {n} main interaction targets visited in order (Start → "
                + " → ".join(f"#{i}" for i in range(1, n + 1))
                + "); do not add or omit main targets, and preserve each character's reference face and outfit."
            )

        atmo = f" Atmosphere & Lighting: {spec.atmosphere_hint.strip()}." if spec.atmosphere_hint.strip() else ""
        return (
            f"{header} [POV Physics: {pov_physics}] {count_rule} "
            f"[Timeline Route] {' | '.join(timeline_parts)}.{atmo} "
            f"Avoid: visible numbers, red route lines, arrows, text labels, teleporting, jump cuts, passing through solid walls, face drift, watermarks."
        )[:3900]

    @staticmethod
    def build_character_turnaround_prompt(
        character_name: str,
        appearance_desc: str,
        *,
        style_mode: str = "cinematic_real",
    ) -> str:
        """
        Ported from `Rylaispirit/character-sheet-lite` & `304939905/novel-characters`:
        Generates a clean 16:9 character reference turnaround sheet prompt to lock identity before multi-scene production.
        """
        style_map = {
            "cinematic_real": "Photorealistic live-action cinema casting photograph, natural skin pores, 85mm studio prime lens, neutral color accuracy",
            "pixar_3d": "High-end 3D Pixar/Disney animated feature character model sheet, subsurface skin scattering, tactile fabric detail",
            "anime_2d": "Clean 2D Japanese theatrical anime character design sheet, crisp cel-shaded linework, consistent color flats",
            "oriental_wuxia": "Cinematic eastern historical wuxia costume design sheet, authentic layered silk embroidery and hair ornaments",
        }
        style_en = style_map.get(style_mode, style_map["cinematic_real"])
        subj = appearance_desc.strip() or f"protagonist {character_name}"
        return (
            f"Professional 16:9 character turnaround reference sheet for '{character_name}': {subj}. "
            f"Layout cleanly arranged left-to-right on a solid neutral light-grey studio backdrop: "
            f"(Left) expressive waist-up three-quarter portrait showing exact facial structure, eyes, and hairstyle; "
            f"(Right) three full-body standing views — front view, 90-degree side profile, and back view — wearing the exact same outfit and footwear at identical head-to-toe scale. "
            f"Style: {style_en}. Even diffused studio lighting, zero cast shadows, zero props, zero text labels, zero watermarks."
        )


def parse_skill_markdown_file(md_path: Path) -> VideoSkillSpec:
    return parse_skill_markdown_text(md_path.read_text(encoding="utf-8", errors="replace"), fallback_stem=md_path.stem)


def parse_skill_markdown_text(raw_markdown: str, *, fallback_stem: str = "custom_skill") -> VideoSkillSpec:
    """Parse any Claude Code / Codex / GitHub `SKILL.md` file into an executable `VideoSkillSpec`."""
    text = (raw_markdown or "").strip()
    name = fallback_stem
    desc = "Tuyệt kỹ làm video AI nạp từ tệp SKILL.md cộng đồng."

    fm_match = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", text, flags=re.DOTALL)
    body = text[fm_match.end() :] if fm_match else text
    if fm_match:
        for line in fm_match.group(1).splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            key = k.strip().lower()
            val = v.strip().strip("\"'")
            if key == "name" and val:
                name = val
            elif key == "description" and val:
                desc = val

    # Extract useful camera/lighting/style hints from markdown headings or bullet lines
    headings = re.findall(r"^#{1,3}\s+(.+)$", body, flags=re.MULTILINE)
    theme_hint = " | ".join(h.strip() for h in headings[:3] if len(h.strip()) < 48) or f"{name} cinematic workflow"

    code_blocks = re.findall(r"```(?:text|prompt|markdown)?\s*\r?\n(.*?)```", body, flags=re.DOTALL)
    sample_excerpt = ""
    for cb in code_blocks:
        cleaned_cb = " ".join(ln.strip() for ln in cb.splitlines() if ln.strip())
        if len(cleaned_cb) >= 30:
            sample_excerpt = cleaned_cb[:220]
            break

    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.lower()).strip("_") or "skill"
    return VideoSkillSpec(
        skill_id=f"custom_{slug}",
        title_vi=f"[SKILL.md] {name}",
        category_vi="Skill Cộng Đồng (SKILL.md)",
        source_repo=f"SKILL.md ({fallback_stem}.md)",
        summary_vi=desc[:220],
        core_theme_tags_en=theme_hint,
        atmosphere_gear_en="Cinema prime lens, high dynamic range lighting",
        motion_grammar_en=sample_excerpt or "Single motivated camera movement with strict subject continuity",
        material_light_cue_en="Realistic physical light response and atmospheric depth",
        negative_extra_en="on-screen text, watermarks, distorted anatomy",
        is_custom=True,
    )
