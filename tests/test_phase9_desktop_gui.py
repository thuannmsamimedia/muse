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
from engine.importers import bulk_import_accounts_text
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.main_window import MainWindow


def test_qt6_desktop_main_window_renders_all_five_tabs(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    runner = AsyncioEngineRunner()
    ctx = StudioContext(tmp_path / "config.yaml")

    try:
        runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=15.0)
        bulk_import_accounts_text(
            "demo_studio_01@example.test----DemoPassAlpha01\ndemo_studio_02@example.test----DemoPassBravo02",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )

        win = MainWindow(ctx, runner, enable_startup_hw_popup=False)
        win.show()
        app.processEvents()

        assert win.tabs.count() == 5
        assert win.accounts_tab.table.rowCount() == 2

        # Cycle through all 5 tabs to verify every widget refreshes cleanly
        for tab_idx in range(5):
            win.tabs.setCurrentIndex(tab_idx)
            app.processEvents()

        # Verify Mode 0: Văn Bản -> Video (Prompt-to-Video / t2v)
        win.tabs.setCurrentIndex(2)
        win.studio_tab._switch_inspector_mode(0)
        win.studio_tab.ag_proj_edit.setText("Kiem_Thu_T2V_I2V")
        win.studio_tab.t2v_prompt_area.setPlainText(
            "Cô gái dạo bước dưới nắng chiều phố cổ || Khung cảnh bình yên dịu dàng"
        )
        win.studio_tab._enqueue_t2v_prompts(start_now=False)
        app.processEvents()

        # Verify Mode 1: Hình Ảnh -> Video (Image-to-Video / i2v)
        img_file = tmp_path / "anh_mau.png"
        ok, buf = cv2.imencode(".png", np.zeros((120, 200, 3), dtype=np.uint8))
        assert ok
        img_file.write_bytes(buf.tobytes())

        win.studio_tab._switch_inspector_mode(1)
        win.studio_tab._set_i2v_first_images([img_file])
        win.studio_tab.i2v_prompt_area.setPlainText("Máy quay tiến chậm vào sản phẩm || Chất lượng vượt trội")
        win.studio_tab._enqueue_i2v_jobs(start_now=False)
        app.processEvents()

        with ctx.db.session() as sess:
            created_jobs = sess.exec(
                select(Job).where(Job.project_name == "Kiem_Thu_T2V_I2V").order_by(Job.scene_order)
            ).all()
        assert len(created_jobs) == 2
        assert created_jobs[0].mode == "t2v"
        assert created_jobs[1].mode == "i2v"
        assert created_jobs[1].first_frame_path == str(img_file)
        assert win.studio_tab.table.rowCount() == 2

        win.close()
        app.processEvents()
    finally:
        if runner.loop is not None and runner.loop.is_running():
            try:
                runner.run_blocking(ctx.shutdown(), timeout=5.0)
            except Exception:
                pass
        runner.stop()
