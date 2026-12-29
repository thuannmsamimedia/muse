from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlmodel import select

from core.config import StudioConfig
from core.database import Account, Character, Database, Job, utc_now
from core.notifier import TelegramNotifier
from core.vpn_manager import KillSwitchError, VpnManager
from engine.account_pool import AccountLease, AccountPool
from engine.camera_presets import apply_camera_preset_to_prompt
from engine.qa_scorer import score_video_take
from muse.auth import MuseAuthManager
from muse.client import MuseClient, TaskStatusResult, VideoSubmitRequest
from muse.errors import (
    MuseAuthError,
    MuseCaptchaError,
    MuseError,
    MuseOutputError,
    MusePolicyError,
    MuseQuotaError,
    MuseTransientError,
)

logger = logging.getLogger("muse_studio.scheduler")


class JobScheduler:
    """
    Multi-worker asynchronous video job scheduler with:
      - Auto-Failover on MuseQuotaError
      - Hard non-rotating stop on MusePolicyError
      - Silent refresh_session -> failover on MuseAuthError
      - Exponential backoff (10s -> 30s -> 60s, max 2 retries) on same account for MuseTransientError
      - 3-strike Circuit Breaker quarantine via AccountPool
      - Crash-resume idempotency (submitted + remote_task_id resumes straight to poll & download)
      - Watchdog Timeout calling fetch_recent_tasks() before retry (max 2 watchdog retries)
      - Global quota exhaustion state ('paused_waiting_quota') + auto-resume on reset/topup
    """

    def __init__(
        self,
        config: StudioConfig,
        db: Database,
        vpn: VpnManager,
        auth: MuseAuthManager,
        client: MuseClient,
        pool: AccountPool,
        notifier: TelegramNotifier,
        character_vault: Any | None = None,
        video_ops: Any | None = None,
        audio_ops: Any | None = None,
        lipsync_ops: Any | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.vpn = vpn
        self.auth = auth
        self.client = client
        self.pool = pool
        self.notifier = notifier
        self.character_vault = character_vault
        self.video_ops = video_ops
        self.audio_ops = audio_ops
        self.lipsync_ops = lipsync_ops

        self.state: str = "stopped"  # stopped | running | paused | paused_waiting_quota
        self.last_block_reason: str = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_ks_reprobe_mono: float = 0.0
        self._claim_lock = asyncio.Lock()
        self._active_job_ids: set[int] = set()
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._dispatcher_task: asyncio.Task[None] | None = None
        self._wake_event = asyncio.Event()
        self._notified_projects: set[str] = set()
        self._project_scope: set[str] | None = None

    @property
    def active_count(self) -> int:
        return len(self._active_job_ids)

    def _signal_wake(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._wake_event.set()
            else:
                loop.call_soon_threadsafe(self._wake_event.set)
        else:
            self._wake_event.set()

    def notify_new_work(self) -> None:
        """Signal the dispatcher immediately when jobs or accounts are added/updated (thread-safe)."""
        self._signal_wake()

    def recover_inflight_jobs(self) -> dict[str, int]:
        """
        Crash-recovery pass on startup:
          - Jobs interrupted in 'uploading' (no remote_task_id) reset to 'queued'.
          - Jobs in 'submitted' or 'downloading' WITH remote_task_id stay marked for direct
            poll & download resume without re-submitting (0 duplicate credit burn).
        """
        self.pool.recover_stale_busy_accounts()
        resumed = 0
        requeued = 0
        with self.db.session() as sess:
            inflight = sess.exec(
                select(Job).where(Job.status.in_(["uploading", "submitted", "downloading"]))  # type: ignore[attr-defined]
            ).all()
            for job in inflight:
                if job.remote_task_id:
                    job.status = "submitted"
                    job.updated_at = utc_now()
                    sess.add(job)
                    resumed += 1
                else:
                    job.status = "queued"
                    job.assigned_account_id = None
                    job.updated_at = utc_now()
                    sess.add(job)
                    requeued += 1
            if resumed or requeued:
                sess.commit()
        if resumed or requeued:
            logger.info(
                "Crash-recovery complete: %d job(s) set for idempotent poll-resume, %d reset to queued",
                resumed,
                requeued,
            )
        return {"resumed": resumed, "requeued": requeued}

    def start(self, project_name: str | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        if self.state == "stopped":
            self.recover_inflight_jobs()
        if project_name is None:
            self._project_scope = None
        elif self._project_scope is None or self.state == "stopped":
            self._project_scope = {project_name}
        else:
            self._project_scope.add(project_name)
        self.state = "running"
        self.last_block_reason = ""
        self._signal_wake()
        if self._dispatcher_task is None or self._dispatcher_task.done():
            self._dispatcher_task = asyncio.create_task(self._dispatcher_loop())
        logger.info("Scheduler started (max_concurrency=%d)", self.config.scheduler.max_concurrency)

    def pause(self) -> None:
        self.state = "paused"
        self._signal_wake()
        logger.info("Scheduler paused by operator")

    async def stop(self) -> None:
        self.state = "stopped"
        self._signal_wake()
        if self._dispatcher_task is not None:
            self._dispatcher_task.cancel()
            try:
                await self._dispatcher_task
            except asyncio.CancelledError:
                pass
            self._dispatcher_task = None
        if self._active_tasks:
            for t in list(self._active_tasks):
                t.cancel()
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
            self._active_tasks.clear()
            self._active_job_ids.clear()

    async def wait_until_idle(self, timeout: float = 30.0) -> bool:
        """Helper for deterministic tests/E2E runs: wait until no runnable jobs or active workers remain."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if not self._active_job_ids:
                if self.state in ("paused", "paused_waiting_quota", "stopped"):
                    return True
                has_runnable = await self._has_runnable_jobs()
                if not has_runnable and not self._active_job_ids:
                    return True
            await asyncio.sleep(0.05)
        return False

    # ------------------------------------------------------------------
    # Dispatcher Loop
    # ------------------------------------------------------------------
    async def _dispatcher_loop(self) -> None:
        while self.state != "stopped":
            try:
                if self.state == "paused":
                    await self._wait_tick(0.5)
                    continue

                if self.vpn.kill_switch_active:
                    self.last_block_reason = "Cầu Dao VPN đang khóa — đang tự động kiểm tra lại kết nối VPN..."
                    if await self._has_runnable_jobs() and (time.monotonic() - self._last_ks_reprobe_mono) >= 5.0:
                        self._last_ks_reprobe_mono = time.monotonic()
                        try:
                            await self.vpn.ensure_safe_exit()
                        except KillSwitchError as ks_exc:
                            self.last_block_reason = f"Chờ VPN an toàn: {ks_exc}"
                            await self._wait_tick(2.0)
                            continue
                    else:
                        await self._wait_tick(1.0)
                        continue
                else:
                    self.last_block_reason = ""

                # Always check if any out_of_quota accounts crossed quota_reset_at
                await self.pool.recover_reset_accounts()

                if self.state == "paused_waiting_quota":
                    summary = self.pool.get_fleet_summary()
                    if summary.ready_accounts > 0:
                        logger.info(
                            "Quota available again (%d ready account(s)) -> resuming scheduler!",
                            summary.ready_accounts,
                        )
                        self.state = "running"
                    else:
                        await self._wait_tick(0.5)
                        continue

                dispatched_any = False
                max_workers = max(1, int(self.config.scheduler.max_concurrency))
                while (
                    self.state == "running"
                    and len(self._active_job_ids) < max_workers
                    and not self.vpn.kill_switch_active
                ):
                    claimed = await self._claim_job_with_account()
                    if claimed is None:
                        break
                    job, lease, is_resume = claimed
                    assert job.id is not None
                    self._active_job_ids.add(job.id)
                    task = asyncio.create_task(self._worker_entry(job.id, lease, is_resume))
                    self._active_tasks.add(task)
                    task.add_done_callback(self._active_tasks.discard)
                    dispatched_any = True

                # Check if queue still has runnable fresh jobs but zero accounts are available
                if not dispatched_any and not self._active_job_ids and self.state == "running":
                    if await self._has_runnable_jobs():
                        summary = self.pool.get_fleet_summary()
                        if summary.ready_accounts == 0 and summary.busy_accounts == 0:
                            self.state = "paused_waiting_quota"
                            logger.warning("All accounts out of quota/unavailable -> paused_waiting_quota")
                            await self.notifier.notify_all_quota_exhausted(
                                summary.total_accounts,
                                summary.earliest_reset_at,
                            )

                await self._wait_tick(0.15 if dispatched_any else 0.35)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Scheduler dispatcher error: %s", exc)
                await asyncio.sleep(0.5)

    async def _wait_tick(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self._wake_event.clear()

    def _job_select(self):
        query = select(Job)
        if self._project_scope is not None:
            query = query.where(Job.project_name.in_(self._project_scope))
        return query

    async def _has_runnable_jobs(self) -> bool:
        with self.db.session() as sess:
            candidates = sess.exec(
                self._job_select()
                .where(Job.status.in_(["queued", "submitted"]))  # type: ignore[attr-defined]
                .order_by(Job.scene_order, Job.id)
            ).all()
            for j in candidates:
                if j.id in self._active_job_ids:
                    continue
                if self._is_chain_ready_in_session(sess, j):
                    return True
        return False

    def _is_chain_ready_in_session(self, sess: Any, job: Job) -> bool:
        """
        For Auto-Chain jobs (mode == 'chain' and scene_order > 1), verify predecessor scene
        in the same project_name has completed ('done'). If predecessor failed/policy_rejected,
        pause this downstream scene to prevent invalid chain continuity.
        """
        if job.mode != "chain" or job.scene_order <= 1:
            return True
        preds = sess.exec(
            select(Job)
            .where(Job.project_name == job.project_name, Job.scene_order < job.scene_order)
            .order_by(Job.scene_order.desc())  # type: ignore[union-attr]
        ).all()
        if not preds:
            return True
        prev = preds[0]
        if prev.status == "done" and prev.output_path:
            return True
        if prev.status in ("policy_rejected", "failed"):
            job.status = "paused"
            job.error_log = (
                f"Auto-Chain paused: predecessor Scene {prev.scene_order} ended as {prev.status}"
            )
            job.updated_at = utc_now()
            sess.add(job)
            sess.commit()
        return False

    async def _claim_job_with_account(self) -> tuple[Job, AccountLease, bool] | None:
        async with self._claim_lock:
            # Priority 0: Self-heal any orphaned inflight row without remote_task_id whose worker exited unexpectedly
            with self.db.session() as sess:
                orphans = sess.exec(
                    self._job_select().where(
                        Job.status.in_(["uploading", "submitted", "downloading"]),  # type: ignore[attr-defined]
                        Job.remote_task_id.is_(None),  # type: ignore[union-attr]
                    )
                ).all()
                healed = 0
                for oj in orphans:
                    if oj.id is not None and oj.id not in self._active_job_ids:
                        oj.status = "queued"
                        oj.assigned_account_id = None
                        oj.updated_at = utc_now()
                        sess.add(oj)
                        healed += 1
                if healed:
                    sess.commit()

            # Priority 1: Idempotent resume of already-submitted jobs (costs 0 extra credits!)
            with self.db.session() as sess:
                resumable = sess.exec(
                    self._job_select()
                    .where(Job.status == "submitted", Job.remote_task_id.is_not(None))  # type: ignore[union-attr]
                    .order_by(Job.scene_order, Job.id)
                ).all()
                target_resume = next(
                    (j for j in resumable if j.id is not None and j.id not in self._active_job_ids),
                    None,
                )

            if target_resume is not None:
                lease = await self.pool.acquire_account(
                    preferred_account_id=target_resume.assigned_account_id,
                    allow_zero_credits=True,
                )
                if lease is not None:
                    return target_resume, lease, True

            # Priority 2: Fresh queued jobs (respecting Auto-Chain scene ordering)
            with self.db.session() as sess:
                queued = sess.exec(
                    self._job_select()
                    .where(Job.status == "queued")
                    .order_by(Job.scene_order, Job.created_at, Job.id)
                ).all()
                target_fresh: Job | None = None
                for candidate in queued:
                    if candidate.id is None or candidate.id in self._active_job_ids:
                        continue
                    if self._is_chain_ready_in_session(sess, candidate):
                        target_fresh = candidate
                        break

            if target_fresh is None:
                return None

            lease = await self.pool.acquire_account()
            if lease is None:
                return None
            return target_fresh, lease, False

    # ------------------------------------------------------------------
    # Worker Execution & Fault-Handling State Machine
    # ------------------------------------------------------------------
    async def _worker_entry(self, job_id: int, initial_lease: AccountLease, is_resume: bool) -> None:
        lease: AccountLease | None = initial_lease
        excluded_accounts: set[int] = set()
        try:
            while self.state != "stopped":
                assert lease is not None
                last_acc_id = lease.account.id
                try:
                    done = await self._run_single_attempt(job_id, lease, is_resume=is_resume)
                    if done:
                        return
                finally:
                    await lease.release()
                    lease = None

                if last_acc_id is not None:
                    excluded_accounts.add(last_acc_id)

                # If job still needs failover to another account, try acquiring next healthy account
                with self.db.session() as sess:
                    job = sess.get(Job, job_id)
                    if job is None or job.status not in ("queued", "submitted"):
                        return
                    is_resume = bool(job.status == "submitted" and job.remote_task_id)

                if is_resume:
                    lease = await self.pool.acquire_account(
                        preferred_account_id=job.assigned_account_id,
                        allow_zero_credits=True,
                    )
                else:
                    lease = await self.pool.acquire_account(exclude_ids=excluded_accounts)
                if lease is None:
                    # Fallback without exclusion only if no other account exists, else yield to dispatcher
                    if not is_resume:
                        lease = await self.pool.acquire_account()
                    if lease is None:
                        self.notify_new_work()
                        return
        finally:
            if lease is not None:
                await lease.release()
            self._active_job_ids.discard(job_id)
            self.notify_new_work()

    async def _run_single_attempt(
        self,
        job_id: int,
        lease: AccountLease,
        *,
        is_resume: bool,
    ) -> bool:
        """
        Execute upload -> submit -> poll -> download for `job_id` on `lease.account`.
        Returns True if job reached a terminal state (done / policy_rejected / failed / paused),
        or False if job was returned to 'queued' for immediate Auto-Failover to another account.
        """
        acc = lease.account
        assert acc.id is not None

        with self.db.session() as sess:
            job = sess.get(Job, job_id)
            if job is None:
                return True

        max_transient = max(0, int(self.config.scheduler.max_transient_retries))
        delays = self.config.scheduler.transient_retry_delays_sec or [10.0, 30.0, 60.0]
        transient_attempt = 0
        auth_refreshed_once = False

        has_remote_task = bool(is_resume and job.remote_task_id)

        while True:
            try:
                if has_remote_task and job.remote_task_id:
                    logger.info(
                        "Resuming submitted job #%d (%s scene %d, task_id=%s) directly at poll step",
                        job_id,
                        job.project_name,
                        job.scene_order,
                        job.remote_task_id,
                    )
                    output_file = await self._poll_and_download(job_id, acc, job.remote_task_id)
                    if output_file is None:
                        # Watchdog triggered a retry reset to queued
                        return False
                    await self.pool.record_success(acc.id)
                    await self._check_project_batch_completion(job.project_name)
                    return True

                # Step 1: Prepare Auto-Chain sharpest frame, Character sync & Prompt lock
                job = self._update_job(
                    job_id,
                    status="uploading",
                    assigned_account_id=acc.id,
                )
                submit_req = await self._prepare_submit_request(job, acc)

                # Step 2: Enforce per-account jitter & submit (keep status='uploading' until remote_task_id is minted!)
                await self.pool.wait_submit_jitter(acc.id)
                remote_task_id = await self.client.submit_video_job(acc, submit_req)

                # Immediately persist 'submitted' + remote_task_id to SQLite (Crash Idempotency!)
                job = self._update_job(
                    job_id,
                    status="submitted",
                    remote_task_id=remote_task_id,
                    assigned_account_id=acc.id,
                    error_log=None,
                )
                has_remote_task = True  # From this point on, any transient error resumes polling, never re-submits!

                # Step 3: Poll until finished (with Watchdog) & Download MP4
                output_file = await self._poll_and_download(job_id, acc, remote_task_id)
                if output_file is None:
                    return False

                await self.pool.record_success(acc.id)
                await self._check_project_batch_completion(job.project_name)
                return True

            except MuseOutputError as output_err:
                self._update_job(
                    job_id,
                    status="failed",
                    remote_task_id=None,
                    media_sha256=None,
                    output_path=None,
                    error_log=str(output_err),
                )
                return True

            except MusePolicyError as pol_err:
                # CRITICAL RULE: Mark policy_rejected immediately; FORBID rotating to other accounts!
                logger.error(
                    "Job #%d rejected by content policy on %s: %s (Failover FORBIDDEN)",
                    job_id,
                    acc.email,
                    pol_err,
                )
                self._update_job(
                    job_id,
                    status="policy_rejected",
                    error_log=f"PolicyRejected: {pol_err}",
                )
                await self.pool.record_success(acc.id)
                return True

            except MuseQuotaError as quota_err:
                # Auto-Failover: mark account out_of_quota with smart 6h/7d escalating cooldown, rotate to next account
                logger.warning(
                    "Account %s hit MuseQuotaError on job #%d -> Auto-Failover to next account",
                    acc.email,
                    job_id,
                )
                await self.pool.mark_out_of_quota(
                    acc.id,
                    reset_at=quota_err.reset_at,
                    reason=str(quota_err),
                    error_code=str(getattr(quota_err, "error_code", "") or ""),
                )
                if not has_remote_task:
                    self._update_job(
                        job_id,
                        status="queued",
                        assigned_account_id=None,
                        remote_task_id=None,
                        error_log=f"Failover from {acc.email}: {quota_err}",
                    )
                return False

            except MuseAuthError as auth_err:
                # Try silent refresh_session() once on this account; if refresh fails -> need_relogin / quarantine + failover
                if not auth_refreshed_once:
                    auth_refreshed_once = True
                    try:
                        await self.auth.refresh_session(acc)
                        with self.db.session() as sess:
                            refreshed = sess.get(Account, acc.id)
                            if refreshed is not None:
                                acc = refreshed
                                lease.account = refreshed
                        continue
                    except MuseError as refresh_err:
                        auth_err = MuseAuthError(f"{auth_err} | Refresh failed: {refresh_err}")

                await self.pool.record_auth_or_abnormal_failure(
                    acc.id,
                    str(auth_err),
                    target_status="need_relogin",
                )
                if not has_remote_task:
                    self._update_job(
                        job_id,
                        status="queued",
                        assigned_account_id=None,
                        error_log=f"Auth failover from {acc.email}: {auth_err}",
                    )
                return False

            except MuseCaptchaError as cap_err:
                await self.pool.record_auth_or_abnormal_failure(
                    acc.id,
                    str(cap_err),
                    target_status="need_relogin",
                )
                if not has_remote_task:
                    self._update_job(
                        job_id,
                        status="queued",
                        assigned_account_id=None,
                        error_log=f"Challenge failover from {acc.email}: {cap_err}",
                    )
                return False

            except MuseTransientError as trans_err:
                # Exponential/stepped backoff (10s -> 30s -> 60s) up to max_transient_retries (2) on SAME account
                if transient_attempt < max_transient:
                    delay = float(delays[min(transient_attempt, len(delays) - 1)])
                    transient_attempt += 1
                    logger.warning(
                        "Transient error on job #%d (%s) retry %d/%d in %.2fs: %s",
                        job_id,
                        acc.email,
                        transient_attempt,
                        max_transient,
                        delay,
                        trans_err,
                    )
                    self._update_job(
                        job_id,
                        error_log=f"Transient retry {transient_attempt}/{max_transient}: {trans_err}",
                    )
                    await asyncio.sleep(delay)
                    continue

                # Exhausted retries on this account -> record abnormal failure (Circuit Breaker aware) & switch account
                await self.pool.record_auth_or_abnormal_failure(
                    acc.id,
                    str(trans_err),
                    target_status="ready",
                )
                with self.db.session() as sess:
                    cur_job = sess.get(Job, job_id)
                    next_retry = (cur_job.retry_count if cur_job else 0) + 1

                if has_remote_task:
                    # Task was already submitted; keep remote_task_id so next poll attempt doesn't double-spend
                    if next_retry > 3:
                        self._update_job(
                            job_id,
                            status="failed",
                            retry_count=next_retry,
                            error_log=f"Failed polling submitted task after retries: {trans_err}",
                        )
                        return True
                    self._update_job(
                        job_id,
                        status="submitted",
                        retry_count=next_retry,
                        error_log=f"Transient poll error: {trans_err}",
                    )
                    return False

                if next_retry > 3:
                    self._update_job(
                        job_id,
                        status="failed",
                        retry_count=next_retry,
                        error_log=f"Max transient failovers exceeded: {trans_err}",
                    )
                    return True

                self._update_job(
                    job_id,
                    status="queued",
                    assigned_account_id=None,
                    retry_count=next_retry,
                    error_log=f"Switched account after transient retries on {acc.email}: {trans_err}",
                )
                return False

            except KillSwitchError as ks_err:
                logger.error("Kill Switch halted job #%d on %s: %s", job_id, acc.email, ks_err)
                if not has_remote_task:
                    self._update_job(
                        job_id,
                        status="queued",
                        assigned_account_id=None,
                        error_log=f"Paused by VPN Kill Switch: {ks_err}",
                    )
                return True

            except Exception as unexpected:
                logger.exception("Unexpected fatal error on job #%d: %s", job_id, unexpected)
                self._update_job(
                    job_id,
                    status="failed",
                    error_log=f"Unexpected error ({type(unexpected).__name__}): {unexpected}",
                )
                return True

            except BaseException as fatal_base:
                # Guarantee zero zombie rows if an unexpected BaseException (e.g. shutdown CancelledError) unwinds pre-task_id
                if not has_remote_task:
                    try:
                        self._update_job(
                            job_id,
                            status="queued",
                            assigned_account_id=None,
                        )
                    except Exception:
                        pass
                raise

    async def _prepare_submit_request(self, job: Job, account: Account) -> VideoSubmitRequest:
        params: dict[str, Any] = {}
        if job.params_json:
            try:
                loaded = json.loads(job.params_json)
                if isinstance(loaded, dict):
                    params = loaded
            except json.JSONDecodeError:
                params = {}

        first_frame_path = job.first_frame_path
        # Auto-Chain: extract sharpest frame from predecessor Scene N's last 20 frames!
        if job.mode == "chain" and job.scene_order > 1 and not first_frame_path:
            prev_video = self._get_predecessor_output(job.project_name, job.scene_order)
            if prev_video is not None and self.video_ops is not None:
                chain_frame_dest = (
                    self.config.outputs_dir
                    / job.project_name
                    / "chain_frames"
                    / f"scene_{job.scene_order:03d}_from_{job.scene_order - 1:03d}.png"
                )
                sharp_frame = await asyncio.to_thread(
                    self.video_ops.extract_sharpest_tail_frame,
                    prev_video,
                    chain_frame_dest,
                    self.config.video.chain_tail_frames,
                )
                first_frame_path = str(sharp_frame)
                job = self._update_job(job.id, first_frame_path=first_frame_path)  # type: ignore[arg-type]

        # Multi-Ingredient Vault ([03]): primary character_id + extra_ingredient_ids_json + @/#/$ prompt tags
        ingredient_ids: list[int] = []
        if job.character_id is not None:
            ingredient_ids.append(job.character_id)
        if job.extra_ingredient_ids_json:
            try:
                extra_ids = json.loads(job.extra_ingredient_ids_json)
                if isinstance(extra_ids, list):
                    for eid in extra_ids:
                        if int(eid) not in ingredient_ids:
                            ingredient_ids.append(int(eid))
            except Exception:
                pass
        if self.character_vault is not None:
            for auto_item in self.character_vault.find_all_ingredients_in_prompt(job.prompt):
                if auto_item.id is not None and auto_item.id not in ingredient_ids:
                    ingredient_ids.append(auto_item.id)

        character_asset_id: str | None = None
        extra_asset_ids: list[str] = []
        final_prompt = apply_camera_preset_to_prompt(job.prompt, job.camera_preset_json)
        seed: int | None = params.pop("seed", None)

        if ingredient_ids:
            if self.character_vault is not None:
                synced_assets = await self.character_vault.ensure_multiple_ingredients_synced(
                    ingredient_ids,
                    account,
                )
                if synced_assets:
                    character_asset_id = synced_assets[0]
                    extra_asset_ids = synced_assets[1:]
                final_prompt, vault_seed = self.character_vault.compose_multi_ingredient_prompt(
                    ingredient_ids,
                    final_prompt,
                    style_lock=params.pop("style_lock", None),
                    explicit_seed=seed,
                )
                seed = vault_seed
            else:
                with self.db.session() as sess:
                    char = sess.get(Character, ingredient_ids[0])
                    if char is not None and seed is None:
                        seed = char.default_seed
        else:
            style_lock = params.pop("style_lock", None) or self.config.muse.default_style_lock
            if style_lock and style_lock.lower() not in final_prompt.lower():
                final_prompt = f"{final_prompt}, {style_lock}"

        first_frame_asset_id: str | None = None
        if first_frame_path and Path(first_frame_path).exists():
            first_frame_asset_id = await self.client.upload_frame_image(account, first_frame_path)

        last_frame_asset_id: str | None = None
        if job.last_frame_path and Path(job.last_frame_path).exists():
            last_frame_asset_id = await self.client.upload_frame_image(account, job.last_frame_path)

        ing_roles = self._resolve_ingredient_roles(ingredient_ids)
        extra_ref_paths = params.pop("extra_ref_paths", None)
        if isinstance(extra_ref_paths, list):
            for raw_ref in extra_ref_paths:
                rp = Path(str(raw_ref))
                if rp.is_file():
                    ref_tok = await self.client.upload_frame_image(account, rp)
                    if character_asset_id is None:
                        character_asset_id = ref_tok
                    else:
                        extra_asset_ids.append(ref_tok)
                    ing_roles.append(("reference", rp.stem[:24]))

        params["aspect_mode"] = params.get("aspect_mode") or self.config.video.aspect_mode or "16:9"
        params["has_post_voiceover"] = bool(job.narration_text and job.narration_text.strip())
        params["enable_lipsync"] = bool(job.enable_lipsync)
        params["ingredient_kinds"] = ing_roles

        return VideoSubmitRequest(
            project_name=job.project_name,
            scene_order=job.scene_order,
            mode=job.mode,
            prompt=final_prompt,
            character_asset_id=character_asset_id,
            extra_asset_ids=extra_asset_ids,
            first_frame_asset_id=first_frame_asset_id,
            last_frame_asset_id=last_frame_asset_id,
            seed=seed,
            params=params,
        )

    def _resolve_ingredient_roles(self, ingredient_ids: list[int]) -> list[tuple[str, str]]:
        if not ingredient_ids:
            return []
        kind_to_role = {"character": "character", "product": "prop", "environment": "environment"}
        out: list[tuple[str, str]] = []
        with self.db.session() as sess:
            for iid in ingredient_ids:
                ch = sess.get(Character, iid)
                if ch is not None:
                    out.append((kind_to_role.get(ch.asset_kind, "reference"), ch.tag))
                else:
                    out.append(("reference", ""))
        return out

    async def _poll_and_download(
        self,
        job_id: int,
        account: Account,
        remote_task_id: str,
    ) -> Path | None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        watchdog_sec = max(0.05, float(self.config.scheduler.watchdog_timeout_sec))
        poll_interval = max(0.01, float(self.config.muse.poll_interval_sec))

        status_res: TaskStatusResult | None = None
        while True:
            st = await self.client.poll_task_status(account, remote_task_id)
            if st.status == "succeeded" and st.download_url:
                status_res = st
                break
            if st.status == "failed":
                if st.error_code == "STAGED_VIDEO_NOT_FOUND":
                    raise MuseOutputError(
                        st.error_message or "Không có tệp video khớp mã tác vụ Muse.",
                        error_code=st.error_code,
                    )
                raise MuseTransientError(
                    st.error_message or f"Task {remote_task_id} reported server-side failure"
                )

            if (loop.time() - started) >= watchdog_sec:
                # Watchdog Timeout: check fetch_recent_tasks() first before burning credits on retry!
                logger.warning(
                    "Watchdog timeout (%.1fs) on job #%d (task_id=%s) -> checking fetch_recent_tasks()",
                    watchdog_sec,
                    job_id,
                    remote_task_id,
                )
                recent = await self.client.fetch_recent_tasks(account)
                recovered = next(
                    (
                        r
                        for r in recent
                        if r.remote_task_id == remote_task_id
                        and r.status == "succeeded"
                        and r.download_url
                    ),
                    None,
                )
                if recovered is not None:
                    logger.info(
                        "Watchdog recovered silently completed task %s via fetch_recent_tasks()!",
                        remote_task_id,
                    )
                    status_res = recovered
                    break

                with self.db.session() as sess:
                    cur = sess.get(Job, job_id)
                    retries = cur.retry_count if cur else 0

                max_wd = max(0, int(self.config.scheduler.max_watchdog_retries))
                if retries < max_wd:
                    self._update_job(
                        job_id,
                        status="queued",
                        remote_task_id=None,
                        assigned_account_id=None,
                        retry_count=retries + 1,
                        error_log=f"Watchdog timeout -> retry {retries + 1}/{max_wd}",
                    )
                    return None

                self._update_job(
                    job_id,
                    status="failed",
                    error_log=f"Watchdog timeout exceeded max retries ({max_wd})",
                )
                return Path()  # Non-None sentinel indicating terminal failure handled

            await asyncio.sleep(poll_interval)

        assert status_res is not None and status_res.download_url is not None
        self._update_job(job_id, status="downloading")
        safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in self._get_job_project(job_id))
        scene_order = self._get_job_scene_order(job_id)
        dest = (
            self.config.outputs_dir
            / safe_proj
            / f"scene_{scene_order:03d}_job{job_id}.mp4"
        )
        pending = dest.with_suffix(".pending.mp4")
        live = not self.config.use_mock_muse and not status_res.download_url.startswith("mock://")
        try:
            saved = await self.client.download_video(
                account,
                status_res.download_url,
                pending,
                label=f"{safe_proj} | Scene {scene_order}",
                retain_staging=live,
            )
            if live:
                fingerprint = await asyncio.to_thread(self._video_fingerprint, saved)
                await asyncio.to_thread(self._claim_video_fingerprint, job_id, fingerprint)
            saved.replace(dest)
        except MuseOutputError:
            if live:
                self.client.discard_staged_video(status_res.download_url)
            raise
        finally:
            pending.unlink(missing_ok=True)
        saved, qa_score = await self._postprocess_completed_clip(job_id, account, dest)
        self._update_job(
            job_id,
            status="done",
            output_path=str(saved),
            qa_score=qa_score,
            error_log=None,
        )
        if live:
            self.client.discard_staged_video(status_res.download_url)
        logger.info("Job #%d completed (QA=%.1f) -> %s", job_id, qa_score, saved)
        return saved

    @staticmethod
    def _video_fingerprint(path: Path) -> tuple[int, str]:
        size = path.stat().st_size
        with path.open("rb") as stream:
            return size, hashlib.file_digest(stream, "sha256").hexdigest()

    def _claim_video_fingerprint(self, job_id: int, fingerprint: tuple[int, str]) -> None:
        size, digest = fingerprint
        with self.db.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            current = session.get(Job, job_id)
            if current is None:
                raise MuseOutputError("Cảnh đã bị xóa trong lúc tải video.")
            duplicate = session.exec(select(Job).where(
                Job.id != job_id,
                Job.media_sha256 == digest,
                Job.status.in_(("done", "submitted", "downloading")),
            )).first()
            if duplicate is None:
                # Older rows predate the fingerprint. Check their saved clips of the same size.
                candidates = session.exec(select(Job).where(
                    Job.id != job_id, Job.media_sha256.is_(None), Job.status == "done",
                    Job.output_path.is_not(None),
                )).all()
                for item in candidates:
                    candidate = Path(item.output_path)
                    try:
                        if candidate.stat().st_size != size:
                            continue
                        with candidate.open("rb") as stream:
                            matches = hashlib.file_digest(stream, "sha256").hexdigest() == digest
                    except OSError:
                        continue
                    if matches:
                        duplicate = item
                        break
            if duplicate is not None:
                raise MuseOutputError(
                    f"Muse trả lại video trùng từng byte với cảnh {duplicate.scene_order:02d} "
                    f"của dự án {duplicate.project_name}. Bấm Chạy tiếp để tạo lại cảnh.",
                    error_code="DUPLICATE_MUSE_VIDEO",
                )
            current.media_sha256 = digest
            session.commit()

    async def _postprocess_completed_clip(
        self,
        job_id: int,
        primary_account: Account,
        primary_clip: Path,
    ) -> tuple[Path, float]:
        """
        Post-download pipeline:
          - [08] Smart Anti-Glitch Tail Trim
          - [10] Multi-Take A/B Generation & OpenCV Auto-QA Selection (`takes_count > 1`)
          - [04] & [15] Pre-synthesize Voiceover + Optional Lip-Sync (`enable_lipsync`)
        """
        with self.db.session() as sess:
            job = sess.get(Job, job_id)
            if job is None:
                return primary_clip, 80.0
            ref_img: str | None = None
            if job.character_id is not None:
                ch = sess.get(Character, job.character_id)
                if ch is not None:
                    ref_img = ch.primary_face_path

        if self.video_ops is not None and self.config.video.smart_anti_glitch_trim:
            await self.video_ops.smart_trim_tail_glitch(primary_clip)

        best_clip = primary_clip
        best_qa = (await asyncio.to_thread(score_video_take, primary_clip, ref_img)).total_score

        # [10] Multi-Take Generation & OpenCV Auto-QA Best-Take Selection
        desired_takes = max(1, min(4, int(job.takes_count or 1)))
        if desired_takes > 1:
            for take_idx in range(2, desired_takes + 1):
                extra_lease = await self.pool.acquire_account()
                use_acc = extra_lease.account if extra_lease is not None else primary_account
                try:
                    req = await self._prepare_submit_request(job, use_acc)
                    req.seed = (req.seed or 1000) + take_idx * 101
                    tid = await self.client.submit_video_job(use_acc, req)
                    for _ in range(120):
                        st = await self.client.poll_task_status(use_acc, tid)
                        if st.status == "succeeded" and st.download_url:
                            cand_dest = primary_clip.with_name(f"{primary_clip.stem}_take{take_idx}.mp4")
                            await self.client.download_video(
                                use_acc,
                                st.download_url,
                                cand_dest,
                                label=f"{job.project_name} | S{job.scene_order} Take {take_idx}",
                            )
                            fingerprint = None
                            if not self.config.use_mock_muse and not st.download_url.startswith("mock://"):
                                fingerprint = await asyncio.to_thread(self._video_fingerprint, cand_dest)
                            if self.video_ops is not None and self.config.video.smart_anti_glitch_trim:
                                await self.video_ops.smart_trim_tail_glitch(cand_dest)
                            sc = (await asyncio.to_thread(score_video_take, cand_dest, ref_img)).total_score
                            logger.info(
                                "Job #%d Take %d/%d QA=%.2f (current best=%.2f)",
                                job_id,
                                take_idx,
                                desired_takes,
                                sc,
                                best_qa,
                            )
                            if sc > best_qa:
                                if fingerprint is not None:
                                    await asyncio.to_thread(self._claim_video_fingerprint, job_id, fingerprint)
                                best_qa = sc
                                best_clip = cand_dest
                            break
                        if st.status == "failed":
                            break
                        await asyncio.sleep(max(0.01, float(self.config.muse.poll_interval_sec)))
                except Exception as exc:
                    logger.warning("Multi-take #%d skipped on job #%d: %s", take_idx, job_id, exc)
                finally:
                    if extra_lease is not None:
                        await extra_lease.release()

            if best_clip != primary_clip and best_clip.exists():
                best_clip.replace(primary_clip)
                best_clip = primary_clip

        # [04] & [15] Pre-synthesize Voiceover + Optional Lip-Sync if enabled on scene
        if job.narration_text and job.narration_text.strip() and self.audio_ops is not None:
            try:
                vo_dest = primary_clip.parent / "_voices" / f"scene_{job.scene_order:03d}_job{job_id}"
                probe_fn = (
                    (lambda ap: self.video_ops.probe_clip(ap).duration_sec)
                    if self.video_ops is not None
                    else None
                )
                vres = await self.audio_ops.synthesize_voiceover(
                    job.narration_text,
                    vo_dest,
                    voice_id=job.voice_id,
                    probe_duration_fn=probe_fn,
                )
                self._update_job(job_id, voice_audio_path=str(vres.audio_path))
                if job.enable_lipsync and self.lipsync_ops is not None:
                    ls_res = await self.lipsync_ops.apply_lipsync(
                        best_clip,
                        vres.audio_path,
                        best_clip.with_name(f"{best_clip.stem}_lipsync.mp4"),
                    )
                    if ls_res.output_path.exists():
                        ls_res.output_path.replace(best_clip)
            except Exception as exc:
                logger.warning("Scene voice/lipsync post-step warning on job #%d: %s", job_id, exc)

        return best_clip, best_qa

    def _get_predecessor_output(self, project_name: str, scene_order: int) -> Path | None:
        with self.db.session() as sess:
            preds = sess.exec(
                select(Job)
                .where(
                    Job.project_name == project_name,
                    Job.scene_order < scene_order,
                    Job.status == "done",
                )
                .order_by(Job.scene_order.desc())  # type: ignore[union-attr]
            ).all()
            if preds and preds[0].output_path:
                p = Path(preds[0].output_path)
                if p.exists():
                    return p
        return None

    def _get_job_project(self, job_id: int) -> str:
        with self.db.session() as sess:
            j = sess.get(Job, job_id)
            return j.project_name if j else "default"

    def _get_job_scene_order(self, job_id: int) -> int:
        with self.db.session() as sess:
            j = sess.get(Job, job_id)
            return j.scene_order if j else 1

    def _update_job(self, job_id: int, **updates: Any) -> Job:
        with self.db.session() as sess:
            job = sess.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found")
            for k, v in updates.items():
                setattr(job, k, v)
            job.updated_at = utc_now()
            sess.add(job)
            sess.commit()
            sess.refresh(job)
            return job

    async def _check_project_batch_completion(self, project_name: str) -> None:
        with self.db.session() as sess:
            jobs = sess.exec(select(Job).where(Job.project_name == project_name)).all()
        if not jobs:
            return
        active_states = {"queued", "uploading", "submitted", "downloading"}
        if any(j.status in active_states for j in jobs):
            return
        done_jobs = [j for j in jobs if j.status == "done"]
        batch_key = f"{project_name}:{len(jobs)}:{len(done_jobs)}"
        if done_jobs and batch_key not in self._notified_projects:
            self._notified_projects.add(batch_key)
            await self.notifier.notify_batch_completed(project_name, len(done_jobs))
