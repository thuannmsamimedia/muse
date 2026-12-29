from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

from sqlmodel import select

from core.config import load_config
from core.crypto import CryptoManager
from core.database import Account, Database, Job, utc_now
from core.notifier import TelegramNotifier
from core.vpn_manager import VpnManager
from engine.account_pool import AccountLease, AccountPool
from engine.scheduler import JobScheduler
from muse.auth import MuseAuthManager
from muse.client import MuseClient


def _build_stack(tmp_path: Path):
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = True
    cfg.muse.mock_delay_sec = 0.005
    cfg.muse.poll_interval_sec = 0.01
    cfg.muse.mock_poll_cycles = 1
    cfg.muse.credits_per_job = 10
    cfg.scheduler.submit_jitter_min_sec = 0.01
    cfg.scheduler.submit_jitter_max_sec = 0.02
    cfg.scheduler.transient_retry_delays_sec = [0.01, 0.02, 0.03]
    cfg.scheduler.max_transient_retries = 2

    db = Database(cfg.db_path)
    db.init_db()
    crypto = CryptoManager(cfg.secret_key_path)
    vpn = VpnManager(cfg, db=db, crypto=crypto)
    auth = MuseAuthManager(cfg, db=db, crypto=crypto, vpn=vpn)
    client = MuseClient(cfg, db=db, crypto=crypto, vpn=vpn, auth=auth)
    notifier = TelegramNotifier(cfg)
    pool = AccountPool(cfg, db=db, auth=auth, client=client, notifier=notifier)
    scheduler = JobScheduler(
        cfg,
        db=db,
        vpn=vpn,
        auth=auth,
        client=client,
        pool=pool,
        notifier=notifier,
    )
    return cfg, db, crypto, vpn, auth, client, notifier, pool, scheduler


async def test_real_staged_jobs_reject_duplicates_and_missing_files(tmp_path: Path, monkeypatch) -> None:
    cfg, db, _, vpn, _, client, _, pool, scheduler = _build_stack(tmp_path)
    cfg.use_mock_muse = False
    monkeypatch.setattr(vpn, "ensure_safe_exit", AsyncMock())
    submit = AsyncMock()
    monkeypatch.setattr(client, "submit_video_job", submit)
    payload = b"video" * 10_000
    staging = client._staging_dir()

    async def postprocess(job_id, account, clip):
        assert (staging / "muse_live_first.mp4").is_file()
        return clip, 80.0

    monkeypatch.setattr(scheduler, "_postprocess_completed_clip", postprocess)
    try:
        with db.session() as session:
            account = Account(email="live@example.test")
            session.add(account)
            session.commit()
            jobs = [
                Job(project_name="Film", scene_order=order, prompt=str(order), status="submitted",
                    assigned_account_id=account.id, remote_task_id=f"muse_live_{suffix}")
                for order, suffix in enumerate(("first", "duplicate", "missing"), 1)
            ]
            session.add_all(jobs)
            session.commit()
        for job in jobs[:2]:
            (staging / f"{job.remote_task_id}.mp4").write_bytes(payload)
            (staging / f"{job.remote_task_id}.json").write_text("{}", encoding="utf-8")

        lease = AccountLease(pool, account, asyncio.Lock())
        for job in jobs:
            assert await scheduler._run_single_attempt(job.id, lease, is_resume=True)

        with db.session() as session:
            first, duplicate, missing = session.exec(select(Job).order_by(Job.scene_order)).all()
        assert first.status == "done" and first.media_sha256
        assert Path(first.output_path).read_bytes() == payload
        assert duplicate.status == "failed" and "trùng từng byte" in duplicate.error_log
        assert missing.status == "failed" and "Thiếu tệp video" in missing.error_log
        assert all(job.output_path is None and job.remote_task_id is None for job in (duplicate, missing))
        assert not list(staging.iterdir())
        assert list(Path(first.output_path).parent.glob("*.mp4")) == [Path(first.output_path)]
        submit.assert_not_awaited()
    finally:
        db.dispose()


async def test_drain_first_and_auto_failover_when_quota_exhausted(tmp_path: Path) -> None:
    cfg, db, crypto, vpn, _auth, _client, notifier, pool, scheduler = _build_stack(tmp_path)
    cfg.scheduler.account_strategy = "drain_first"
    try:
        with db.session() as sess:
            # Acc 1 has only 10 credits (enough for 1 job, then hits MuseQuotaError -> failover to Acc 2)
            a1 = Account(
                email="low_credit@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "ok1"}),
                credits_remaining=10,
                credits_limit=100,
                quota_reset_at=utc_now() + timedelta(hours=1),
            )
            a2 = Account(
                email="full_credit@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "ok2"}),
                credits_remaining=50,
                credits_limit=100,
                quota_reset_at=utc_now() + timedelta(hours=12),
            )
            sess.add(a1)
            sess.add(a2)
            sess.commit()

            # Add 3 jobs (total 30 credits needed): Job 1 drains Acc 1, Jobs 2 & 3 failover/run on Acc 2.
            # Also test explicit [MOCK_QUOTA] mid-run!
            j1 = Job(project_name="FailoverProj", scene_order=1, prompt="Scene 1")
            j2 = Job(project_name="FailoverProj", scene_order=2, prompt="Scene 2")
            j3 = Job(project_name="FailoverProj", scene_order=3, prompt="Scene 3")
            sess.add_all([j1, j2, j3])
            sess.commit()

        cfg.scheduler.max_concurrency = 1  # Force sequential to verify drain_first order deterministically
        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=10.0)
        await scheduler.stop()

        with db.session() as sess:
            acc1 = sess.get(Account, a1.id)
            acc2 = sess.get(Account, a2.id)
            jobs = sess.exec(select(Job).order_by(Job.scene_order)).all()

        assert acc1 is not None and acc1.credits_remaining == 0 and acc1.status == "out_of_quota"
        assert acc2 is not None and acc2.credits_remaining == 30 and acc2.status == "ready"
        assert [j.status for j in jobs] == ["done", "done", "done"]
        assert jobs[0].assigned_account_id == a1.id
        assert jobs[1].assigned_account_id == a2.id
        assert jobs[2].assigned_account_id == a2.id
        assert any(e["event_type"] == "batch_completed" for e in notifier.sent_history)
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()


async def test_policy_error_immediately_stops_without_rotating_accounts(tmp_path: Path) -> None:
    _cfg, db, crypto, vpn, _auth, _client, _notifier, _pool, scheduler = _build_stack(tmp_path)
    try:
        with db.session() as sess:
            a1 = Account(
                email="safe1@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "s1"}),
                credits_remaining=100,
            )
            a2 = Account(
                email="safe2@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "s2"}),
                credits_remaining=100,
            )
            sess.add_all([a1, a2])
            sess.commit()

            bad_job = Job(
                project_name="PolicyCheck",
                scene_order=1,
                prompt="Forbidden prompt [MOCK_POLICY]",
            )
            sess.add(bad_job)
            sess.commit()

        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=5.0)
        await scheduler.stop()

        with db.session() as sess:
            reloaded_job = sess.get(Job, bad_job.id)
            accs = sess.exec(select(Account)).all()

        assert reloaded_job is not None
        assert reloaded_job.status == "policy_rejected"
        assert reloaded_job.retry_count == 0
        # Neither account lost credits or got penalized!
        assert all(a.status == "ready" and a.credits_remaining == 100 and a.fail_count == 0 for a in accs)
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()


async def test_circuit_breaker_quarantines_after_three_failures_and_failovers(tmp_path: Path) -> None:
    cfg, db, crypto, vpn, _auth, _client, notifier, _pool, scheduler = _build_stack(tmp_path)
    cfg.scheduler.max_concurrency = 1
    try:
        with db.session() as sess:
            # Broken account with fail_count=2 and unrefreshable session: next auth error is strike #3 -> quarantined!
            bad_acc = Account(
                email="broken_auth@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "UNREFRESHABLE"}),
                refresh_token_enc=crypto.encrypt("EXPIRED_REFRESH"),
                credits_remaining=10,  # Picked first by drain_first
                fail_count=2,
            )
            good_acc = Account(
                email="healthy_backup@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "VALID"}),
                credits_remaining=100,
            )
            sess.add_all([bad_acc, good_acc])
            sess.commit()

            job = Job(project_name="CBProj", scene_order=1, prompt="Valid scene after auth failover")
            sess.add(job)
            sess.commit()

        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=8.0)
        await scheduler.stop()

        with db.session() as sess:
            reloaded_bad = sess.get(Account, bad_acc.id)
            reloaded_good = sess.get(Account, good_acc.id)
            reloaded_job = sess.get(Job, job.id)

        assert reloaded_bad is not None
        assert reloaded_bad.fail_count == 3
        assert reloaded_bad.status == "quarantined"
        assert reloaded_good is not None and reloaded_good.status == "ready"
        assert reloaded_job is not None and reloaded_job.status == "done"
        assert reloaded_job.assigned_account_id == good_acc.id
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()


async def test_crash_resume_idempotency_never_resubmits_existing_task_id(tmp_path: Path) -> None:
    _cfg, db, crypto, vpn, _auth, client, _notifier, _pool, scheduler = _build_stack(tmp_path)
    try:
        with db.session() as sess:
            # Simulate account that spent its LAST 10 credits right before power loss (0 credits left!)
            acc = Account(
                email="powercut@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "ok"}),
                credits_remaining=0,
                status="busy",
            )
            sess.add(acc)
            sess.commit()

            # Job was persisted in 'submitted' state with remote_task_id before crash
            inflight_job = Job(
                project_name="CrashRecovery",
                scene_order=1,
                prompt="Already paid scene",
                assigned_account_id=acc.id,
                remote_task_id="mock_task_persisted_before_crash",
                status="submitted",
            )
            sess.add(inflight_job)
            sess.commit()

        submit_calls = 0
        orig_submit = client.submit_video_job

        async def spy_submit(*args, **kwargs):
            nonlocal submit_calls
            submit_calls += 1
            return await orig_submit(*args, **kwargs)

        client.submit_video_job = spy_submit  # type: ignore[method-assign]

        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=8.0)
        await scheduler.stop()

        with db.session() as sess:
            done_job = sess.get(Job, inflight_job.id)

        assert submit_calls == 0, "Idempotency violation: submitted job with remote_task_id must NEVER re-submit!"
        assert done_job is not None and done_job.status == "done"
        assert done_job.output_path is not None and Path(done_job.output_path).exists()
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()


async def test_watchdog_silent_recovery_and_paused_waiting_quota_autoresume(tmp_path: Path) -> None:
    cfg, db, crypto, vpn, _auth, _client, notifier, _pool, scheduler = _build_stack(tmp_path)
    cfg.scheduler.watchdog_timeout_sec = 0.05
    try:
        with db.session() as sess:
            # 1. Start with all accounts out_of_quota -> scheduler enters paused_waiting_quota
            acc = Account(
                email="reset_soon@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "ok"}),
                credits_remaining=0,
                credits_limit=50,
                status="out_of_quota",
                quota_reset_at=utc_now() + timedelta(hours=2),
            )
            sess.add(acc)
            sess.commit()

            # Job also uses [MOCK_WATCHDOG_SILENT_DONE] to test Watchdog fetch_recent_tasks() recovery!
            job = Job(
                project_name="WatchdogAndQuota",
                scene_order=1,
                prompt="Cinematic shot [MOCK_WATCHDOG_SILENT_DONE]",
            )
            sess.add(job)
            sess.commit()

        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=5.0)
        assert scheduler.state == "paused_waiting_quota"
        assert any(e["event_type"] == "all_quota_exhausted" for e in notifier.sent_history)

        # 2. Simulate quota_reset_at passing -> scheduler must auto-wake, recover account, and finish job!
        with db.session() as sess:
            db_acc = sess.get(Account, acc.id)
            assert db_acc is not None
            db_acc.quota_reset_at = utc_now() - timedelta(seconds=5)
            sess.add(db_acc)
            sess.commit()

        scheduler.notify_new_work()
        # Wait until job finishes via Watchdog fetch_recent_tasks()
        for _ in range(100):
            with db.session() as sess:
                j = sess.get(Job, job.id)
                if j is not None and j.status == "done":
                    break
            import asyncio

            await asyncio.sleep(0.05)

        with db.session() as sess:
            final_job = sess.get(Job, job.id)
        assert final_job is not None and final_job.status == "done"
        assert final_job.retry_count == 0, "Watchdog fetch_recent_tasks() recovery must avoid burning a retry!"
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()
