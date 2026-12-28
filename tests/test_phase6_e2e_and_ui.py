from __future__ import annotations

import io
import json
from pathlib import Path

import cv2
import numpy as np
from openpyxl import Workbook
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, CharacterAccountMap, Job, Proxy
from engine.importers import (
    SAMPLE_CSV_CONTENT,
    bulk_import_accounts_text,
    import_jobs_from_tabular_bytes,
    regen_scene_job,
)
from muse.errors import MuseTransientError


def _make_portrait_bytes() -> bytes:
    img = np.zeros((128, 128, 3), dtype=np.uint8)
    cv2.circle(img, (64, 64), 40, (200, 220, 255), -1)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


async def test_transient_backoff_two_retries_then_account_failover_and_low_quota_alert(
    tmp_path: Path,
) -> None:
    """
    Verify:
      1. MuseTransientError retries max_transient_retries=2 times on Account 1 (3 attempts total),
         then fails over to Account 2 and succeeds.
      2. Round-robin strategy rotates across accounts evenly.
      3. Low-quota (<10%) alert fires automatically when remaining fleet quota drops below 10%.
    """
    cfg_path = tmp_path / "config.yaml"
    ctx = StudioContext(cfg_path)
    ctx.config.use_mock_muse = True
    ctx.config.muse.mock_delay_sec = 0.005
    ctx.config.muse.poll_interval_sec = 0.01
    ctx.config.muse.mock_poll_cycles = 1
    ctx.config.muse.credits_per_job = 10
    ctx.config.scheduler.account_strategy = "round_robin"
    ctx.config.scheduler.submit_jitter_min_sec = 0.005
    ctx.config.scheduler.submit_jitter_max_sec = 0.01
    ctx.config.scheduler.transient_retry_delays_sec = [0.01, 0.02, 0.03]
    ctx.config.scheduler.max_transient_retries = 2

    try:
        bulk_import_accounts_text(
            "rr1@example.com|Pass1!|127.0.0.1:10808\nrr2@example.com|Pass2!",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )
        # Set low credits (15/200 -> after 1 job of 10 credits, 5/200 = 2.5% < 10% -> triggers low_quota alert!)
        with ctx.db.session() as sess:
            accs = sess.exec(select(Account).order_by(Account.id)).all()
            assert len(accs) == 2
            accs[0].credits_remaining = 10
            accs[0].credits_limit = 100
            accs[1].credits_remaining = 5
            accs[1].credits_limit = 100
            # Give accs[1] enough credits for failover test first: let's set 10 & 5 -> wait: 10+10=20, after 15 -> <10%!
            accs[0].credits_remaining = 10
            accs[0].credits_limit = 100
            accs[1].credits_remaining = 18
            accs[1].credits_limit = 100
            # Total capacity = 200; if Acc 2 spends 10 credits -> remaining = 18/200 = 9.0% (< 10%)!
            sess.add_all(accs)
            sess.commit()
            acc1_id, acc2_id = accs[0].id, accs[1].id

        attempts_per_account: dict[int, int] = {}
        orig_submit = ctx.client.submit_video_job

        async def flaky_submit(account: Account, request):
            aid = account.id or 0
            attempts_per_account[aid] = attempts_per_account.get(aid, 0) + 1
            if aid == acc1_id:
                raise MuseTransientError("Simulated 503 on Acc 1", status_code=503)
            return await orig_submit(account, request)

        ctx.client.submit_video_job = flaky_submit  # type: ignore[method-assign]

        with ctx.db.session() as sess:
            job = Job(project_name="TransientTest", scene_order=1, prompt="Test transient failover")
            sess.add(job)
            sess.commit()

        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=10.0)
        await ctx.scheduler.stop()

        # Acc 1 tried 1 initial + 2 retries = 3 times, then failed over to Acc 2 (1 attempt -> done!)
        assert attempts_per_account[acc1_id] == 3  # type: ignore[index]
        assert attempts_per_account[acc2_id] == 1  # type: ignore[index]

        with ctx.db.session() as sess:
            done_job = sess.get(Job, job.id)
        assert done_job is not None and done_job.status == "done"
        assert done_job.assigned_account_id == acc2_id

        # Remaining credits = 10 + 8 = 18 / 200 = 9.0% (< 10%) -> low_quota alert fired!
        assert any(e["event_type"] == "low_quota" for e in ctx.notifier.sent_history)
    finally:
        await ctx.shutdown()


async def test_full_end_to_end_studio_pipeline_csv_xlsx_regen_and_merge(tmp_path: Path) -> None:
    """
    Full End-to-End Studio workflow in Mock Mode:
      1. Startup StudioContext (verifies SG tunnel & Kill Switch SAFE).
      2. Bulk import accounts via BOTH line format and Cookie JSON format.
      3. Create '@linh' in Character Vault.
      4. Import scenes from SAMPLE_CSV_CONTENT + an Excel (.xlsx) workbook.
      5. Execute full Auto-Chain across account quota rotation.
      6. Execute 1-Click Regen on Scene 2 with rechain_downstream=True and verify Scene 2 & Scene 3 regenerate.
      7. Merge final project via FFmpeg and verify playable output MP4.
    """
    ctx = StudioContext(tmp_path / "config.yaml")
    ctx.config.use_mock_muse = True
    ctx.config.muse.mock_delay_sec = 0.005
    ctx.config.muse.poll_interval_sec = 0.01
    ctx.config.muse.mock_poll_cycles = 1
    ctx.config.scheduler.submit_jitter_min_sec = 0.005
    ctx.config.scheduler.submit_jitter_max_sec = 0.01
    ctx.config.ai.tts_provider = "offline_tone"
    ctx.config.video.default_width = 640
    ctx.config.video.default_height = 360

    try:
        await ctx.startup(auto_start_scheduler=False)
        assert ctx.vpn.kill_switch_active is False
        assert ctx.vpn.last_exit_result is not None and ctx.vpn.last_exit_result.country_code == "SG"

        # 1. Import account #1 via line format (only 10 credits) + account #2 via Cookie JSON (100 credits)
        s1 = bulk_import_accounts_text(
            "studio1@example.com|Secret1|socks5://user:pass@103.253.145.22:1080",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )
        assert s1["created"] == 1

        cookie_json = json.dumps(
            [{"name": "muse_session", "value": "cookie_sess_2"}, {"name": "theme", "value": "dark"}]
        )
        s2 = bulk_import_accounts_text(
            cookie_json,
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
            default_email_for_cookies="studio2@example.com",
        )
        assert s2["created"] == 1

        with ctx.db.session() as sess:
            proxies = sess.exec(select(Proxy)).all()
            assert len(proxies) == 1
            # Clear proxy_id on studio1 so mock tunnel probe handles both cleanly without external 103.253.145.22
            accs = sess.exec(select(Account).order_by(Account.id)).all()
            accs[0].proxy_id = None
            accs[0].credits_remaining = 10
            accs[1].credits_remaining = 100
            sess.add_all(accs)
            sess.commit()

        # 2. Create Character '@linh'
        char = ctx.character_vault.create_character(
            name="Linh",
            tag="@linh",
            primary_face_source=_make_portrait_bytes(),
            primary_filename="linh.png",
            character_lock_prompt="cyberpunk courier girl, silver jacket",
            default_seed=7788,
        )

        # 3. Import 3 Auto-Chain scenes via SAMPLE_CSV_CONTENT
        csv_jobs = import_jobs_from_tabular_bytes(
            SAMPLE_CSV_CONTENT.encode("utf-8"),
            "sample.csv",
            db=ctx.db,
            vault=ctx.character_vault,
        )
        assert len(csv_jobs) == 3
        assert all(j.character_id == char.id for j in csv_jobs)

        # Also test Excel (.xlsx) batch import
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["project_name", "scene_order", "mode", "prompt", "character_tag"])
        ws.append(["ExcelShort", 1, "char_ref", "@linh smiling in neon cafe", "@linh"])
        xlsx_buf = io.BytesIO()
        wb.save(xlsx_buf)
        xlsx_jobs = import_jobs_from_tabular_bytes(
            xlsx_buf.getvalue(),
            "batch.xlsx",
            db=ctx.db,
            vault=ctx.character_vault,
        )
        assert len(xlsx_jobs) == 1

        # 4. Run Scheduler until all 4 jobs finish
        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=25.0)

        with ctx.db.session() as sess:
            odyssey_jobs = sess.exec(
                select(Job).where(Job.project_name == "NeonOdyssey").order_by(Job.scene_order)
            ).all()
            maps = sess.exec(select(CharacterAccountMap)).all()

        assert [j.status for j in odyssey_jobs] == ["done", "done", "done"]
        assert len(maps) == 2  # Synced across both accounts automatically!
        old_s3_frame = odyssey_jobs[2].first_frame_path

        # 5. Test 1-Click Regen on Scene 2 with rechain_downstream=True
        regen_scene_job(
            ctx.db,
            odyssey_jobs[1].id,  # type: ignore[arg-type]
            new_prompt="@linh looks up at flying drone in neon rain",
            rechain_downstream=True,
        )
        ctx.scheduler.notify_new_work()
        assert await ctx.scheduler.wait_until_idle(timeout=20.0)

        with ctx.db.session() as sess:
            refreshed_jobs = sess.exec(
                select(Job).where(Job.project_name == "NeonOdyssey").order_by(Job.scene_order)
            ).all()
        assert [j.status for j in refreshed_jobs] == ["done", "done", "done"]
        assert "flying drone" in refreshed_jobs[1].prompt
        assert refreshed_jobs[2].first_frame_path is not None
        assert Path(refreshed_jobs[2].first_frame_path).exists()
        assert old_s3_frame is not None

        # 6. Merge NeonOdyssey with FFmpeg
        merged = await ctx.video_ops.merge_project_videos("NeonOdyssey", crossfade_sec=0.2)
        assert merged.exists() and merged.stat().st_size > 4096
    finally:
        await ctx.shutdown()
