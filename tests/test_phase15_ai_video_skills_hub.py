from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from sqlmodel import select

from core.context import StudioContext
from core.database import Job
from engine.templates_library import COMMERCIAL_TEMPLATES
from engine.video_reverse_skill import VideoReverseEngine
from engine.video_skills_hub import FpvRouteSpec, VideoSkillsHub
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.main_window import MainWindow
from ui_desktop.skills_dialog import SkillHubDialog


def _make_two_shot_test_video_with_flash(video_path: Path) -> Path:
    """
    Create a 3.0s (24fps = 72 frames) synthetic MP4 with:
      - Shot 1 (frames 0..35, 0.0s..1.5s): warm golden checkerboard with a 2-frame white camera flash at frames 16..17
      - Shot 2 (frames 36..71, 1.5s..3.0s): hard cut to cool neon-blue vertical bars panning horizontally
    """
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(video_path), fourcc, 24.0, (320, 180))
    assert writer.isOpened()
    try:
        for f in range(72):
            canvas = np.zeros((180, 320, 3), dtype=np.uint8)
            if f < 36:
                if f in (16, 17):
                    # 2-frame whiteout flash (< 0.28s) -> must NOT split Shot 1!
                    canvas[:] = (252, 252, 252)
                else:
                    # Warm golden textured grid
                    canvas[:] = (40, 130, 220)
                    for y in range(0, 180, 30):
                        for x in range(0, 320, 40):
                            if ((x // 40) + (y // 30)) % 2 == 0:
                                cv2.rectangle(canvas, (x, y), (x + 28, y + 20), (60, 185, 250), -1)
            else:
                # Hard cut at 1.5s -> cool cyan/magenta bars moving right (horizontal tracking)
                canvas[:] = (160, 40, 30)
                shift = (f - 36) * 4
                for x in range(-40, 340, 45):
                    px = (x + shift) % 320
                    cv2.rectangle(canvas, (px, 15), (min(319, px + 18), 165), (245, 200, 50), -1)
            writer.write(canvas)
    finally:
        writer.release()
    return video_path


def test_prompt_doctor_fixes_conflicts_contradictions_and_i2v_subtraction(tmp_path: Path) -> None:
    hub = VideoSkillsHub(tmp_path / "custom_skills")
    assert len(COMMERCIAL_TEMPLATES) >= 20

    # 1. T2V audit with compound camera conflict + weather contradiction + Vietnamese prose + @tag
    raw_t2v = (
        "@chubandau cô gái buồn khóc đi dưới mưa bão nắng chiều golden hour, "
        "camera dolly in và xoay orbit 360 rồi bay crane up"
    )
    rep = hub.audit_and_upgrade_prompt(
        raw_t2v,
        mode="t2v",
        skill_id="short_drama_vertical_hook",
        director_id="wong_kar_wai",
        hook_id="eye_contact_lock",
    )
    assert rep.score_after > rep.score_before
    assert "@chubandau" in rep.upgraded_prompt
    assert "SCROLL-STOPPER HOOK" in rep.upgraded_prompt
    assert "tears stay in eyes and never fall" in rep.upgraded_prompt
    assert any("Xung đột chuyển động máy quay" in msg for msg in rep.issues_vi)

    # 2. I2V Subtraction Principle (`r/aifilmmaking` Golden Rule)
    raw_i2v = "@linh wearing a red leather jacket with long black hair turning head left and smiling gently"
    rep_i2v = hub.audit_and_upgrade_prompt(raw_i2v, mode="i2v")
    assert "I2V IDENTITY LOCK" in rep_i2v.upgraded_prompt
    assert "wearing a red leather jacket" not in rep_i2v.upgraded_prompt.lower()
    assert "@linh" in rep_i2v.upgraded_prompt


def test_fpv_route_compiler_charsheet_and_custom_skill_md_importer(tmp_path: Path) -> None:
    hub = VideoSkillsHub(tmp_path / "custom_skills")

    fpv_prompt = hub.compile_fpv_route_prompt(
        FpvRouteSpec(
            pov_id="pet_cat_low",
            route_mode="numbered_stops",
            start_point="thảm gỗ phòng khách",
            stops=["@char1 đang đọc sách trên ghế", "@char2 đang rót trà nóng", "cửa kính nhìn ra vườn mưa"],
            duration_sec=12,
            aspect_mode="9:16",
        )
    )
    assert "EXACTLY 3 main interaction targets" in fpv_prompt
    assert "30cm low floor height" in fpv_prompt
    assert "NEVER appear in the final video" in fpv_prompt

    cs_prompt = hub.build_character_turnaround_prompt("Linh", "silver bob hair, emerald trench coat", style_mode="pixar_3d")
    assert "character turnaround reference sheet" in cs_prompt
    assert "front view, 90-degree side profile, and back view" in cs_prompt

    sample_md = tmp_path / "SKILL.md"
    sample_md.write_text(
        "---\n"
        "name: cyber-samurai-cuts\n"
        "description: Tuyệt kỹ dựng cảnh kiếm khách neon tốc độ cao từ cộng đồng GitHub.\n"
        "---\n\n"
        "# Cyber Samurai Framing\n"
        "```text\n"
        "Low-angle anamorphic katana draw with rain droplets freezing mid-air under magenta neon rim light.\n"
        "```\n",
        encoding="utf-8",
    )
    imported = hub.import_custom_skill_file(sample_md)
    assert imported.is_custom is True
    assert imported.skill_id == "custom_cyber-samurai-cuts"
    assert any(s.skill_id == "custom_cyber-samurai-cuts" for s in hub.list_all_skills())


async def test_video_reverse_zncc_rejects_flash_and_extracts_shots_and_ffmpeg_grades(tmp_path: Path) -> None:
    src_mp4 = _make_two_shot_test_video_with_flash(tmp_path / "viral_sample.mp4")
    rev_engine = VideoReverseEngine()
    res = await rev_engine.analyze_video(
        src_mp4,
        tmp_path / "rev_out",
        subject_override="@chubandau cầm #dauhao",
    )

    # Must detect exactly 2 real shots (ignoring the 2-frame white flash inside Shot 1!)
    assert len(res.shots) == 2, [(s.start_sec, s.end_sec) for s in res.shots]
    assert 1.25 <= res.shots[1].start_sec <= 1.75
    assert res.contact_sheet_path.is_file()
    assert res.shots[0].first_frame_path.is_file()
    assert res.shots[1].last_frame_path.is_file()
    assert "@chubandau" in res.shots[0].synthesized_prompt
    assert res.shots[0].lighting == "golden_hour"

    # Also verify upgraded VideoOps dynamic xfade transition + Kodak 35mm film grain + BT.709 color tags
    clip_b = _make_two_shot_test_video_with_flash(tmp_path / "viral_sample_2.mp4")
    ctx = StudioContext(tmp_path / "config.yaml")
    try:
        merged = await ctx.video_ops.merge_clips(
            [src_mp4, clip_b],
            tmp_path / "graded_master.mp4",
            crossfade_sec=0.25,
            transition_style="random_dynamic",
            color_grade="kodak_35mm_grain",
        )
        assert merged.is_file() and merged.stat().st_size > 2048
    finally:
        await ctx.shutdown()


def test_skill_hub_dialog_and_inline_studio_upgrade_ui(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    runner = AsyncioEngineRunner()
    cfg_p = tmp_path / "config.yaml"
    cfg_p.write_text("USE_MOCK_MUSE: true\n", encoding="utf-8")
    ctx = StudioContext(cfg_p)

    try:
        runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=10.0)
        win = MainWindow(ctx, runner, enable_startup_hw_popup=False)
        win.show()
        app.processEvents()

        # MainWindow keeps exact 5 primary navigation pages + new Sidebar Skill Hub shortcut
        assert win.tabs.count() == 5
        assert hasattr(win, "sidebar_skills_btn")
        assert win.gallery_tab.transition_combo.count() >= 11
        assert win.gallery_tab.color_grade_combo.count() >= 6

        # Test 1-click inline Prompt Doctor inside StudioTab
        win.tabs.setCurrentIndex(2)
        win.studio_tab._switch_inspector_mode(0)
        win.studio_tab.ag_proj_edit.setText("Du_An_Skill_Hub")
        win.studio_tab.t2v_prompt_area.setPlainText("Cô gái áo dài bước đi dưới nắng chiều || Lời thoại giữ nguyên")
        win.studio_tab._quick_upgrade_active_prompt()
        upgraded_txt = win.studio_tab.t2v_prompt_area.toPlainText()
        assert "[Core Theme:" in upgraded_txt
        assert "|| Lời thoại giữ nguyên" in upgraded_txt

        # Instantiate 5-tab SkillHubDialog and push a job from Tab 0 directly to DB queue
        dlg = SkillHubDialog(
            ctx,
            runner,
            initial_tab=0,
            default_project_name="Du_An_Skill_Hub",
            selected_ingredients_fn=win.studio_tab._selected_ingredients,
            parent=win,
        )
        assert dlg.tab_widget.count() == 5
        for ti in range(5):
            dlg.tab_widget.setCurrentIndex(ti)
            app.processEvents()
        dlg._enqueue_fpv_now = dlg._enqueue_fpv_now  # verify callable
        dlg._enqueue_prompts_direct(
            [(dlg.fpv_output_area.toPlainText(), None, None, None, "t2v")],
            project_name="Du_An_Skill_Hub",
        )
        dlg.close()

        with ctx.db.session() as sess:
            jobs = sess.exec(select(Job).where(Job.project_name == "Du_An_Skill_Hub")).all()
        assert len(jobs) == 1
        assert "POV Physics:" in jobs[0].prompt

        win.close()
        app.processEvents()
    finally:
        if runner.loop is not None and runner.loop.is_running():
            try:
                runner.run_blocking(ctx.shutdown(), timeout=5.0)
            except Exception:
                pass
        runner.stop()
