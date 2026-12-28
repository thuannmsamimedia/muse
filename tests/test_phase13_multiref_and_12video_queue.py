from __future__ import annotations

import asyncio
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Job
from core.vpn_manager import IpCheckResult, _parse_cdn_cgi_trace
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.main_window import MainWindow


def _write_dummy_png(path: Path, rgb: tuple[int, int, int]) -> Path:
    img = np.zeros((160, 160, 3), dtype=np.uint8)
    img[:] = rgb
    ok, buf = cv2.imencode(".png", img)
    assert ok
    path.write_bytes(buf.tobytes())
    return path


def test_cdn_cgi_trace_parser() -> None:
    raw = "fl=21f19\nh=www.cloudflare.com\nip=54.254.93.63\nts=1798232000.12\nloc=SG\ncolo=SIN\n"
    ip, cc, org = _parse_cdn_cgi_trace(raw)
    assert ip == "54.254.93.63"
    assert cc == "SG"
    assert "SIN" in org


def test_multi_select_5_characters_and_12_video_batch_never_stalls(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    runner = AsyncioEngineRunner()

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "USE_MOCK_MUSE: true\n"
        "muse:\n"
        "  mock_delay_sec: 0.01\n"
        "  mock_poll_cycles: 1\n"
        "  credits_per_job: 10\n"
        "scheduler:\n"
        "  max_concurrency: 5\n"
        "  submit_jitter_min_sec: 0.01\n"
        "  submit_jitter_max_sec: 0.02\n",
        encoding="utf-8",
    )

    ctx = StudioContext(cfg_path)
    try:
        runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=10.0)
        assert ctx.scheduler.state == "stopped"

        # Seed 3 ready accounts with plenty of quota
        with ctx.db.session() as sess:
            for i in range(1, 4):
                sess.add(
                    Account(
                        email=f"acc{i}@example.com",
                        password_enc=ctx.crypto.encrypt("Pass123!"),
                        cookies_enc=ctx.crypto.encrypt_json({"muse_session": f"tok_{i}"}),
                        credits_remaining=200,
                        credits_limit=200,
                        status="ready",
                    )
                )
            sess.commit()

        # Seed 5 characters + 1 prop + 1 environment (7 simultaneous references!)
        cast_specs = [
            ("Chú Bán Dầu", "@chubandau", "character", (60, 120, 210)),
            ("Chú Bán Ếch", "@chubanech", "character", (70, 180, 110)),
            ("Chim Le Le", "@chimlele", "character", (210, 165, 65)),
            ("Chim Bìm Bịp", "@chimbimbip", "character", (180, 80, 190)),
            ("Bác Nông Dân", "@bacnongdan", "character", (120, 150, 90)),
            ("Gánh Dầu Cổ", "#ganhdau", "product", (220, 190, 90)),
            ("Bến Sông Quê", "$bensong", "environment", (60, 160, 180)),
        ]
        created_ids: list[int] = []
        char_ids: list[int] = []
        for idx, (nm, tg, kind, col) in enumerate(cast_specs, start=1):
            p_img = _write_dummy_png(tmp_path / f"ref_{idx}.png", col)
            ch = ctx.character_vault.create_character(
                name=nm,
                tag=tg,
                asset_kind=kind,
                primary_face_source=p_img,
                character_lock_prompt=f"Tạo hình cố định của {nm}",
            )
            assert ch.id is not None
            created_ids.append(ch.id)
            if kind == "character":
                char_ids.append(ch.id)

        win = MainWindow(ctx, runner, enable_startup_hw_popup=False)
        win.show()
        win.studio_tab.reload_characters()
        app.processEvents()

        # 1. Tick ALL 5 characters + 1 prop + 1 environment via the new MultiSelectIngredientPicker!
        win.studio_tab.char_picker.set_selected_ids(char_ids)
        win.studio_tab.prod_picker.select_all()
        win.studio_tab.env_picker.select_all()
        app.processEvents()

        assert len(win.studio_tab.char_picker.selected_ids()) == 5
        primary_id, extra_ids, c_tags, p_tags, e_tags = win.studio_tab._selected_ingredients()
        assert primary_id == created_ids[0]
        assert len(extra_ids) == 6
        assert "@chubandau" in c_tags and "@chimbimbip" in c_tags
        assert "#ganhdau" in p_tags and "$bensong" in e_tags
        assert "7/10" in win.studio_tab.multi_ref_lbl.text()

        # 2. Import a 12-line .txt script WITH Vietnamese project name while scheduler was 'stopped'
        win.studio_tab.ag_proj_edit.setText("Cổ_Tích_Chú_Bán_Dầu")
        txt_12 = tmp_path / "Cổ_Tích_Chú_Bán_Dầu.txt"
        txt_12.write_text(
            "\n".join(f"Phân cảnh {i}: Cả nhóm trò chuyện bên bờ sông quê nắng sớm" for i in range(1, 13)),
            encoding="utf-8",
        )
        win.studio_tab._import_file_path(txt_12)

        # Wait for auto-start coroutine + all 12 jobs to execute across the 5 workers -> 0 stuck in queued!
        for _ in range(300):
            runner.run_blocking(asyncio.sleep(0.1), timeout=5.0)
            app.processEvents()
            with ctx.db.session() as sess:
                jobs = sess.exec(
                    select(Job).where(Job.project_name == "Cổ_Tích_Chú_Bán_Dầu").order_by(Job.scene_order)
                ).all()
            if len(jobs) == 12 and all(j.status == "done" for j in jobs):
                break

        with ctx.db.session() as sess:
            jobs = sess.exec(
                select(Job).where(Job.project_name == "Cổ_Tích_Chú_Bán_Dầu").order_by(Job.scene_order)
            ).all()
        assert len(jobs) == 12
        assert all(j.status == "done" for j in jobs), [j.status for j in jobs]
        # Verify every mock task record actually received all 7 reference assets (1 primary + 6 extra)!
        assert len(ctx.client._mock_tasks) == 12
        for rec in ctx.client._mock_tasks.values():
            assert rec.request.character_asset_id is not None
            assert len(rec.request.extra_asset_ids) == 6

        # 3. Verify Multi-Ref Single-Scene Mode in Hình Ảnh -> Video (5 loose photos -> 1 combined scene!)
        loose_imgs = [_write_dummy_png(tmp_path / f"loose_actor_{k}.png", (40 * k, 90, 150)) for k in range(1, 6)]
        win.studio_tab._switch_inspector_mode(1)
        win.studio_tab.char_picker.clear_selection()
        win.studio_tab.prod_picker.clear_selection()
        win.studio_tab.env_picker.clear_selection()
        win.studio_tab.ag_proj_edit.setText("Cảnh_Gộp_5_Diễn_Viên")
        # Index 0 is "multi_ref_scene"
        win.studio_tab.i2v_pair_combo.setCurrentIndex(0)
        win.studio_tab._set_i2v_first_images(loose_imgs)
        win.studio_tab.i2v_prompt_area.setPlainText("Cả 5 nhân vật cùng ngồi quanh bàn trà mỉm cười")
        win.studio_tab._enqueue_i2v_jobs(start_now=True)

        for _ in range(150):
            runner.run_blocking(asyncio.sleep(0.1), timeout=5.0)
            app.processEvents()
            with ctx.db.session() as sess:
                m_jobs = sess.exec(select(Job).where(Job.project_name == "Cảnh_Gộp_5_Diễn_Viên")).all()
            if len(m_jobs) == 1 and m_jobs[0].status == "done":
                break

        with ctx.db.session() as sess:
            m_jobs = sess.exec(select(Job).where(Job.project_name == "Cảnh_Gộp_5_Diễn_Viên")).all()
        assert len(m_jobs) == 1
        assert m_jobs[0].status == "done"
        m_rec = ctx.client._mock_tasks[m_jobs[0].remote_task_id]
        total_attached = (1 if m_rec.request.character_asset_id else 0) + len(m_rec.request.extra_asset_ids)
        assert total_attached == 5

        win.close()
    finally:
        if runner.loop is not None and runner.loop.is_running():
            runner.run_blocking(ctx.shutdown(), timeout=10.0)
        runner.stop()


async def test_scheduler_auto_recovers_from_transient_vpn_kill_switch_blip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "USE_MOCK_MUSE: true\n"
        "vpn:\n"
        "  enabled: true\n"
        "  provider: hma_app\n"
        "  require_sg_exit: true\n"
        "  enforce_real_vpn_in_mock: true\n"
        "muse:\n"
        "  mock_delay_sec: 0.01\n"
        "  mock_poll_cycles: 1\n"
        "scheduler:\n"
        "  submit_jitter_min_sec: 0.01\n"
        "  submit_jitter_max_sec: 0.02\n",
        encoding="utf-8",
    )

    probe_state = {"ok": False, "ip": "", "cc": "", "err": "HTTP 429 from ipwho.is"}

    async def dynamic_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        return IpCheckResult(
            ok=bool(probe_state["ok"]),
            ip=str(probe_state["ip"]),
            country_code=str(probe_state["cc"]),
            via_proxy=proxy_url or "DIRECT",
            error=str(probe_state["err"]),
        )

    ctx = StudioContext(cfg_path)
    ctx.vpn._ip_probe = dynamic_probe
    try:
        # Startup encounters 429 -> trips kill_switch_active = True
        await ctx.startup(auto_start_scheduler=True)
        assert ctx.vpn.kill_switch_active is True

        with ctx.db.session() as sess:
            sess.add(
                Account(
                    email="live1@example.com",
                    password_enc=ctx.crypto.encrypt("Pass123!"),
                    cookies_enc=ctx.crypto.encrypt_json({"muse_session": "tok1"}),
                    credits_remaining=100,
                    credits_limit=100,
                    status="ready",
                )
            )
            sess.add(Job(project_name="RecoverTest", scene_order=1, mode="t2v", prompt="Test recovery", status="queued"))
            sess.commit()
        ctx.scheduler.notify_new_work()

        # Simulate GeoIP recovering (SG valid) -> scheduler MUST self-reprobe within ~5s without waiting 5 minutes!
        ctx.scheduler._last_ks_reprobe_mono = 0.0
        probe_state.update({"ok": True, "ip": "54.254.93.63", "cc": "SG", "err": ""})
        ctx.scheduler.notify_new_work()

        idle = await ctx.scheduler.wait_until_idle(timeout=8.0)
        assert idle is True
        assert ctx.vpn.kill_switch_active is False

        with ctx.db.session() as sess:
            j = sess.exec(select(Job).where(Job.project_name == "RecoverTest")).one()
            assert j.status == "done"
    finally:
        await ctx.shutdown()


async def test_12_scenes_distribute_1_to_1_across_12_distinct_accounts_simultaneously(tmp_path: Path) -> None:
    import json
    import time

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "USE_MOCK_MUSE: true\n"
        "muse:\n"
        "  mock_delay_sec: 0.08\n"
        "  mock_poll_cycles: 2\n"
        "  poll_interval_sec: 0.03\n"
        "scheduler:\n"
        "  max_concurrency: 12\n"
        "  account_strategy: round_robin\n"
        "  submit_jitter_min_sec: 0.0\n"
        "  submit_jitter_max_sec: 0.0\n",
        encoding="utf-8",
    )

    ctx = StudioContext(cfg_path)
    try:
        await ctx.startup(auto_start_scheduler=False)
        now_ts = int(time.time())
        with ctx.db.session() as sess:
            # Accounts 1..3 already worked earlier in the 5h window; Accounts 4..15 are completely fresh (0 in 5h)
            for idx in range(1, 16):
                used_5h = [now_ts - 600] if idx <= 3 else []
                sess.add(
                    Account(
                        email=f"fleet_{idx:02d}@example.com",
                        cookies_enc=ctx.crypto.encrypt_json({"muse_session": f"tok_{idx}"}),
                        credits_remaining=100,
                        credits_limit=100,
                        video_timestamps_json=json.dumps(used_5h),
                        status="ready",
                    )
                )
            for sc in range(1, 13):
                sess.add(
                    Job(
                        project_name="Parallel12",
                        scene_order=sc,
                        mode="t2v",
                        prompt=f"Scene {sc}",
                        status="queued",
                    )
                )
            sess.commit()

        peak_active = 0
        orig_submit = ctx.client.submit_video_job

        async def tracked_submit(acc, req):
            nonlocal peak_active
            peak_active = max(peak_active, ctx.scheduler.active_count)
            await asyncio.sleep(0.12)
            peak_active = max(peak_active, ctx.scheduler.active_count)
            return await orig_submit(acc, req)

        ctx.client.submit_video_job = tracked_submit  # type: ignore[method-assign]

        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=40.0)

        with ctx.db.session() as sess:
            jobs = sess.exec(select(Job).where(Job.project_name == "Parallel12").order_by(Job.scene_order)).all()

        assert len(jobs) == 12
        assert all(j.status == "done" for j in jobs)
        assigned_ids = [j.assigned_account_id for j in jobs]
        # Every single one of the 12 scenes MUST be assigned to a DIFFERENT account (12 distinct accounts, 0 overlap)!
        assert len(set(assigned_ids)) == 12, f"Expected 12 distinct accounts, got {assigned_ids}"
        # Fresh accounts 4..15 MUST be preferred over already-used accounts 1..3!
        assert set(assigned_ids) == set(range(4, 16)), f"Expected fresh accounts 4..15, got {sorted(assigned_ids)}"
        # All 12 workers ran concurrently in a single wave!
        assert peak_active == 12, f"Expected 12 concurrent active workers, got peak={peak_active}"
    finally:
        await ctx.shutdown()


async def test_orphan_submitted_rows_and_internal_cancelled_error_self_heal_and_distribute(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "USE_MOCK_MUSE: true\n"
        "muse:\n"
        "  mock_delay_sec: 0.01\n"
        "  mock_poll_cycles: 1\n"
        "  poll_interval_sec: 0.01\n"
        "scheduler:\n"
        "  max_concurrency: 12\n"
        "  account_strategy: round_robin\n"
        "  submit_jitter_min_sec: 0.0\n"
        "  submit_jitter_max_sec: 0.0\n",
        encoding="utf-8",
    )
    ctx = StudioContext(cfg_path)
    try:
        await ctx.startup(auto_start_scheduler=False)
        with ctx.db.session() as sess:
            for idx in range(1, 6):
                sess.add(
                    Account(
                        email=f"heal_{idx}@example.com",
                        cookies_enc=ctx.crypto.encrypt_json({"muse_session": f"tok_{idx}"}),
                        credits_remaining=100,
                        credits_limit=100,
                        status="ready",
                    )
                )
            # Seed 4 zombie rows (status='submitted', remote_task_id=None, all stacked on account #1)
            for sc in range(9, 13):
                sess.add(
                    Job(
                        project_name="ZombieHeal",
                        scene_order=sc,
                        mode="t2v",
                        prompt=f"Stuck scene {sc}",
                        assigned_account_id=1,
                        remote_task_id=None,
                        status="submitted",
                    )
                )
            sess.commit()

        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=8.0)

        with ctx.db.session() as sess:
            healed_jobs = sess.exec(select(Job).where(Job.project_name == "ZombieHeal").order_by(Job.scene_order)).all()

        assert len(healed_jobs) == 4
        assert all(j.status == "done" and j.remote_task_id is not None for j in healed_jobs)
        # All 4 healed scenes distributed across 4 DISTINCT accounts instead of stacking on account #1!
        assert len({j.assigned_account_id for j in healed_jobs}) == 4
    finally:
        await ctx.shutdown()
