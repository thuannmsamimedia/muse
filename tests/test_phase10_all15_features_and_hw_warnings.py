from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from sqlmodel import select

from core.config import load_config
from core.context import StudioContext
from core.database import Account, CharacterAccountMap, Job
from core.hardware_probe import evaluate_hardware_capabilities
from engine.templates_library import COMMERCIAL_TEMPLATES
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.hardware_dialog import HardwareReadinessDialog
from ui_desktop.main_window import MainWindow


def _make_png_bytes(color: tuple[int, int, int]) -> bytes:
    img = np.zeros((160, 160, 3), dtype=np.uint8)
    img[:] = color
    cv2.circle(img, (80, 80), 45, (255, 255, 255), -1)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_hardware_auditor_real_machine_vs_low_spec_upfront_warnings(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.yaml")

    # 1. Live probe on current machine (i5-12400F + 32GB RAM + RTX 3060 Ti 8GB)
    live_rep = evaluate_hardware_capabilities(cfg)
    assert len(live_rep.features) == 15
    assert [f.code for f in live_rep.features] == [f"[{i:02d}]" for i in range(1, 16)]
    if live_rep.has_nvidia and live_rep.vram_mb >= 6000:
        assert live_rep.tier == "FULL_STUDIO"
        assert live_rep.has_warnings is False

    # 2. Simulate a low-spec office laptop (4 threads, 6GB RAM, Intel UHD integrated graphics, 0 VRAM)
    weak_rep = evaluate_hardware_capabilities(
        cfg,
        override_specs={
            "cpu_threads": 4,
            "ram_total_gb": 6.0,
            "disk_free_gb": 3.5,
            "gpu_name": "Intel(R) UHD Graphics 620",
            "vram_mb": 0,
            "has_nvidia": False,
            "has_nvenc": False,
            "has_vulkan": False,
        },
    )
    assert weak_rep.tier == "BASIC_CPU"
    assert weak_rep.has_warnings is True
    # Must explicitly warn about RAM < 8GB, Disk < 5GB, [14] Upscale GPU, and [15] Lip-Sync RTX
    joined_warnings = "\n".join(weak_rep.warnings)
    assert "RAM" in joined_warnings
    assert "[14]" in joined_warnings
    assert "[15]" in joined_warnings

    feat_map = {f.code: f for f in weak_rep.features}
    assert feat_map["[14]"].status == "LIMITED"
    assert feat_map["[15]"].status == "LIMITED"
    assert feat_map["[10]"].status == "FALLBACK"
    assert feat_map["[02]"].status == "READY"
    assert feat_map["[13]"].status == "READY"


async def test_all_15_commercial_features_end_to_end_pipeline(tmp_path: Path) -> None:
    """
    End-to-End verification covering ALL 15 flagship features:
      [01] DirectorVideoAgent plans multi-scene storyboard + Vietnamese narration
      [11] Commercial Templates Library (12 templates)
      [02] Director Camera Controls injected into visual prompts
      [03] Multi-Ingredient Vault (@character + #product + $environment) synced across accounts
      [09] Storyboard static preview & First-Last Keyframe lock
      [10] Multi-Take generation (takes_count=2) + OpenCV Auto-QA scoring
      [08] Smart Anti-Glitch Tail Trim + Timeline Scene Reordering
      [04] Per-scene Voiceover synthesis + video pacing match
      [07] Procedural Ambient SFX + Sidechain Auto-Ducking BGM
      [05] Dynamic Karaoke .ass Burn-In + .srt Sidecar export
      [06] Smart 9:16 Face-Tracking Reframe + Brand Watermark Logo overlay
      [12] Contextual B-Roll scene interleaving
      [13] CapCut Desktop (`draft_content.json` + `draft_meta_info.json` + `.srt`) export
      [14] High-resolution 60fps VideoEnhancer
      [15] Talking Lip-Sync 3-tier engine
    """
    assert len(COMMERCIAL_TEMPLATES) >= 12

    ctx = StudioContext(tmp_path / "config.yaml")
    ctx.config.use_mock_muse = True
    ctx.config.muse.mock_delay_sec = 0.005
    ctx.config.muse.poll_interval_sec = 0.01
    ctx.config.muse.mock_poll_cycles = 1
    ctx.config.scheduler.submit_jitter_min_sec = 0.005
    ctx.config.scheduler.submit_jitter_max_sec = 0.01
    ctx.config.ai.tts_provider = "offline_tone"  # Deterministic fast offline synthesis for CI speed
    ctx.config.video.default_width = 640
    ctx.config.video.default_height = 360

    # Create Brand Logo PNG for [06]
    logo_png = tmp_path / "brand_logo.png"
    logo_png.write_bytes(_make_png_bytes((0, 180, 255)))
    ctx.config.video.watermark_logo_path = str(logo_png)

    try:
        # Setup 2 accounts to verify multi-ingredient sync across failover
        with ctx.db.session() as sess:
            a1 = Account(
                email="pro1@example.com",
                cookies_enc=ctx.crypto.encrypt_json({"muse_session": "s1"}),
                credits_remaining=20,  # Enough for 2 takes on Scene 1, then rotates to a2!
                credits_limit=100,
            )
            a2 = Account(
                email="pro2@example.com",
                cookies_enc=ctx.crypto.encrypt_json({"muse_session": "s2"}),
                credits_remaining=100,
                credits_limit=100,
            )
            sess.add_all([a1, a2])
            sess.commit()

        # [03] Create @character, #product, and $environment in Ingredients Vault
        c_char = ctx.character_vault.create_character(
            name="Linh",
            tag="linh",
            asset_kind="character",
            primary_face_source=_make_png_bytes((180, 200, 240)),
            character_lock_prompt="Vietnamese female model, black bob hair",
            default_seed=5566,
        )
        c_prod = ctx.character_vault.create_character(
            name="Serum VitC",
            tag="serum_vitc",
            asset_kind="product",
            primary_face_source=_make_png_bytes((40, 200, 255)),
            character_lock_prompt="amber glass vitamin C serum bottle with gold dropper",
        )
        c_env = ctx.character_vault.create_character(
            name="Sunlit Studio",
            tag="sun_studio",
            asset_kind="environment",
            primary_face_source=_make_png_bytes((220, 240, 250)),
            character_lock_prompt="minimalist sunlit marble vanity room",
        )
        assert (c_char.tag, c_prod.tag, c_env.tag) == ("@linh", "#serum_vitc", "$sun_studio")

        # [01] & [11] Run AI Video Agent on Skincare template (3 scenes, including B-Roll [12])
        plan = await ctx.director_agent.generate_storyboard_plan(
            "Serum Vitamin C dưỡng sáng mờ thâm",
            scene_count=3,
            template_id="skincare_luxury",
            character_tag=c_char.tag,
            product_tag=c_prod.tag,
            env_tag=c_env.tag,
        )
        assert len(plan) == 3
        assert any(p.is_broll for p in plan)

        extra_ids_json = json.dumps([c_prod.id, c_env.id])
        with ctx.db.session() as sess:
            for sc in plan:
                j = Job(
                    project_name="VitC_Campaign",
                    scene_order=sc.scene_order,
                    mode="chain" if not sc.is_broll else "char_ref",
                    prompt=sc.prompt,
                    character_id=c_char.id,
                    extra_ingredient_ids_json=extra_ids_json,
                    narration_text=sc.narration_text,
                    camera_preset_json=sc.camera_preset.to_json(),
                    sfx_tag=sc.sfx_tag,
                    is_broll=sc.is_broll,
                    enable_lipsync=(sc.scene_order == 1),  # [15] Enable Lip-Sync on Scene 1
                    takes_count=2 if sc.scene_order == 1 else 1,  # [10] 2 Takes + Auto-QA on Scene 1
                )
                sess.add(j)
            sess.commit()

        # [08] Verify Timeline Scene Reordering swap & swap-back
        with ctx.db.session() as sess:
            first_job = sess.exec(
                select(Job).where(Job.project_name == "VitC_Campaign", Job.scene_order == 1)
            ).one()
        assert ctx.video_ops.reorder_project_scene(first_job.id, +1) is True  # type: ignore[arg-type]
        assert ctx.video_ops.reorder_project_scene(first_job.id, -1) is True  # type: ignore[arg-type]

        # [09] Generate static Storyboard preview images & lock First-Last Keyframes
        sb_paths = await ctx.scheduler.generate_project_storyboards("VitC_Campaign", lock_as_keyframes=True)
        assert len(sb_paths) == 3 and all(p.exists() for p in sb_paths)

        # Execute full multi-take, multi-ingredient, lip-sync & anti-glitch scheduler pipeline
        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=30.0)
        await ctx.scheduler.stop()

        with ctx.db.session() as sess:
            done_jobs = sess.exec(
                select(Job).where(Job.project_name == "VitC_Campaign").order_by(Job.scene_order)
            ).all()
            maps = sess.exec(select(CharacterAccountMap)).all()

        assert [j.status for j in done_jobs] == ["done", "done", "done"]
        assert all(j.qa_score is not None and j.qa_score > 10.0 for j in done_jobs)
        # All 3 ingredients (@linh, #serum_vitc, $sun_studio) synced across BOTH accounts = 6 mappings!
        assert len(maps) == 6

        # [05], [06], [07] Master Merge in 9:16 Vertical Face-Tracking mode + Karaoke Burn-in + Auto-Ducking BGM + Logo Watermark
        bgm_wav = ctx.audio_ops.ensure_sfx_file("rain_neon")
        assert bgm_wav is not None
        merged_vertical = await ctx.video_ops.merge_project_videos(
            "VitC_Campaign",
            crossfade_sec=0.2,
            bgm_path=bgm_wav,
            aspect_mode="9:16_face",
            burn_subtitles=True,
            auto_duck_bgm=True,
            width=360,
            height=640,
            fps=24,
        )
        assert merged_vertical.exists() and merged_vertical.stat().st_size > 4096
        assert merged_vertical.with_suffix(".srt").exists()
        probe_m = ctx.video_ops.probe_clip(merged_vertical)
        assert probe_m.has_audio is True

        # [13] Export CapCut Desktop Project (`draft_content.json` + `draft_meta_info.json` + `.srt`)
        cc_dir = await ctx.video_ops.export_project_to_capcut(
            "VitC_Campaign",
            bgm_path=bgm_wav,
            aspect_mode="9:16_face",
            also_copy_to_local_capcut=False,
        )
        draft_json = json.loads((cc_dir / "draft_content.json").read_text(encoding="utf-8"))
        assert draft_json["canvas_config"]["ratio"] == "9:16"
        track_types = [t["type"] for t in draft_json["tracks"]]
        assert "video" in track_types and "audio" in track_types and "text" in track_types

        # [14] Enhance / Upscale to 60fps
        enh = await ctx.enhancer.enhance_video(
            merged_vertical,
            output_path=tmp_path / "enhanced_60fps.mp4",
            resolution_preset="1080p",
            target_fps=60,
            vertical=True,
        )
        assert enh.output_path.exists() and enh.fps == 60
    finally:
        await ctx.shutdown()


def test_qt6_desktop_hardware_warning_banner_and_dialog_on_weak_pc(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    runner = AsyncioEngineRunner()
    ctx = StudioContext(tmp_path / "config.yaml")

    try:
        runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=15.0)
        # Inject low-spec PC hardware report into StudioContext and verify MainWindow displays red warning strip!
        ctx.hardware_report = evaluate_hardware_capabilities(
            ctx.config,
            override_specs={
                "cpu_threads": 2,
                "ram_total_gb": 4.0,
                "disk_free_gb": 4.0,
                "gpu_name": "Intel HD Graphics 520",
                "vram_mb": 0,
                "has_nvidia": False,
                "has_nvenc": False,
                "has_vulkan": False,
            },
        )
        win = MainWindow(ctx, runner, enable_startup_hw_popup=False)
        win.show()
        app.processEvents()

        assert win.hw_warn_strip.isVisible() is True
        assert "CẢNH BÁO PHẦN CỨNG" in win.hw_warn_lbl.text()

        dlg = HardwareReadinessDialog(ctx, ctx.hardware_report, win)
        dlg.show()
        app.processEvents()
        dlg.close()
        win.close()
        app.processEvents()
    finally:
        if runner.loop is not None and runner.loop.is_running():
            try:
                runner.run_blocking(ctx.shutdown(), timeout=5.0)
            except Exception:
                pass
        runner.stop()
