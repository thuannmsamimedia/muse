from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from core.config import StudioConfig
from core.database import Account, Database, ensure_utc, utc_now
from core.notifier import TelegramNotifier
from muse.auth import MuseAuthManager
from muse.client import MuseClient
from muse.errors import MuseAuthError

logger = logging.getLogger("muse_studio.pool")


@dataclass
class FleetQuotaSummary:
    total_accounts: int
    ready_accounts: int
    busy_accounts: int
    out_of_quota_accounts: int
    need_relogin_accounts: int
    quarantined_accounts: int
    remaining_credits: int
    total_capacity: int
    remaining_pct: float
    earliest_reset_at: datetime | None
    measured_accounts: int = 0
    videos_24h: int = 0
    videos_5h: int = 0


class AccountLease:
    """Async context manager representing exclusive ownership of a Muse account during a task."""

    VIDEO_5H_WINDOW_SEC = 5 * 3600
    VIDEO_WINDOW_SEC = 86400
    VIDEO_WEEKLY_COOLDOWN_SEC = 7 * 86400
    VIDEO_REGION_COOLDOWN_SEC = 12 * 3600
    VIDEO_QUOTA_MIN_COOLDOWN_SEC = 1800
    VIDEO_QUOTA_MAX_COOLDOWN_SEC = 5 * 3600
    VIDEO_QUOTA_BUFFER_SEC = 120
    _FIVE_HOUR_RE = re.compile(r"\b5\s*(?:h|hr|hrs|hours?|giờ|tiếng)\b|session\s+limit", re.I)
    _WEEKLY_RE = re.compile(r"(?:past|last|rolling)?\s*7[\s-]*days?|\bweekly\b|tuần|7\s*ngày", re.I)
    _REGION_RE = re.compile(r"\b(?:country|region)\b.*\b(?:not\s+supported|unavailable|restricted)\b|khu vực", re.I)

    def __init__(self, pool: AccountPool, account: Account, lock: asyncio.Lock) -> None:
        self.pool = pool
        self.account = account
        self._lock = lock
        self._released = False

    async def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if self.account.id is not None:
                await self.pool.release_busy(self.account.id)
        finally:
            if self._lock.locked():
                self._lock.release()


class AccountPool:
    """
    Manages multi-account locking, drain_first / round_robin selection, 3-10s submit jitter,
    quota reset recovery, low-quota (<10%) alerts, and 3-strike Circuit Breaker quarantine.
    """

    VIDEO_5H_WINDOW_SEC = 5 * 3600
    VIDEO_WINDOW_SEC = 86400
    VIDEO_WEEKLY_COOLDOWN_SEC = 7 * 86400
    VIDEO_REGION_COOLDOWN_SEC = 12 * 3600
    VIDEO_QUOTA_MIN_COOLDOWN_SEC = 1800
    VIDEO_QUOTA_MAX_COOLDOWN_SEC = 5 * 3600
    VIDEO_QUOTA_BUFFER_SEC = 120
    _FIVE_HOUR_RE = re.compile(r"\b5\s*(?:h|hr|hrs|hours?|giờ|tiếng)\b|session\s+limit", re.I)
    _WEEKLY_RE = re.compile(r"(?:past|last|rolling)?\s*7[\s-]*days?|\bweekly\b|tuần|7\s*ngày", re.I)
    _REGION_RE = re.compile(r"\b(?:country|region)\b.*\b(?:not\s+supported|unavailable|restricted)\b|khu vực", re.I)

    def __init__(
        self,
        config: StudioConfig,
        db: Database,
        auth: MuseAuthManager,
        client: MuseClient,
        notifier: TelegramNotifier,
    ) -> None:
        self.config = config
        self.db = db
        self.auth = auth
        self.client = client
        self.notifier = notifier

        self._select_lock = asyncio.Lock()
        self._account_locks: dict[int, asyncio.Lock] = {}
        self._last_submit_monotonic: dict[int, float] = {}
        self._session_dispatch_counts: dict[int, int] = {}
        self._rr_last_picked_id: int = 0
        self._keepalive_task: asyncio.Task[None] | None = None

    def _get_account_lock(self, account_id: int) -> asyncio.Lock:
        lock = self._account_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_id] = lock
        return lock

    def has_usable_quota(self, acc: Account) -> bool:
        """
        Determine whether an account has usable quota to accept a new video job:
          - Mock Mode (`use_mock_muse=True`): checks `credits_remaining >= credits_per_job`.
          - Real Mode (`use_mock_muse=False`): never blocks unmeasured accounts (`weekly_used_pct is None`);
            requires no active `video_cooldown_until` and `< 100%` weekly usage (`credits_remaining >= 1`).
        """
        if self.config.use_mock_muse:
            cost = max(1, int(self.config.muse.credits_per_job))
            return acc.credits_remaining >= cost
        cool_dt = ensure_utc(getattr(acc, "video_cooldown_until", None))
        if cool_dt is not None and cool_dt > utc_now():
            return False
        if acc.weekly_used_pct is None:
            return True
        return float(acc.weekly_used_pct) < 100.0 and acc.credits_remaining >= 1

    def recover_stale_busy_accounts(self) -> int:
        """Reset accounts stuck in 'busy' from a prior unclean shutdown."""
        recovered = 0
        with self.db.session() as sess:
            busy_rows = sess.exec(select(Account).where(Account.status == "busy")).all()
            for acc in busy_rows:
                if acc.id is not None and self._get_account_lock(acc.id).locked():
                    continue
                acc.status = "ready" if self.has_usable_quota(acc) else "out_of_quota"
                sess.add(acc)
                recovered += 1
            if recovered:
                sess.commit()
                logger.info("Recovered %d stale busy account(s) on startup", recovered)
        return recovered

    @classmethod
    def prune_5h_timestamps(cls, account: Account, now_ts: int | None = None) -> list[int]:
        cur = int(time.time() if now_ts is None else now_ts)
        cutoff = cur - cls.VIDEO_5H_WINDOW_SEC
        return [ts for ts in cls.prune_video_timestamps(account, cur) if ts > cutoff]

    @classmethod
    def next_5h_slot_reset_at(cls, account: Account, now_ts: int | None = None) -> datetime | None:
        cur = int(time.time() if now_ts is None else now_ts)
        v5 = cls.prune_5h_timestamps(account, cur)
        if not v5:
            return None
        return datetime.fromtimestamp(min(v5) + cls.VIDEO_5H_WINDOW_SEC, tz=timezone.utc)

    @classmethod
    def prune_video_timestamps(cls, account: Account, now_ts: int | None = None) -> list[int]:
        cur = int(time.time() if now_ts is None else now_ts)
        cutoff = cur - cls.VIDEO_WINDOW_SEC
        raw_json = getattr(account, "video_timestamps_json", "[]") or "[]"
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, list):
                return sorted(int(x) for x in loaded if isinstance(x, (int, float)) and int(x) > cutoff)
        except Exception:
            pass
        return []

    async def recover_reset_accounts(self) -> int:
        """
        Promote out_of_quota / cooldown accounts whose video_cooldown_until or quota_reset_at has passed back to ready.
        """
        now = utc_now()
        cost = max(1, int(self.config.muse.credits_per_job))
        candidates: list[Account] = []
        with self.db.session() as sess:
            rows = sess.exec(
                select(Account).where(Account.status.in_(["out_of_quota", "cooldown"]))  # type: ignore[attr-defined]
            ).all()
            for acc in rows:
                cool_dt = ensure_utc(getattr(acc, "video_cooldown_until", None))
                reset_dt = ensure_utc(acc.quota_reset_at)
                wake_dt = cool_dt or reset_dt
                if wake_dt is not None and wake_dt <= now:
                    candidates.append(acc)

        recovered = 0
        for acc in candidates:
            if acc.id is None:
                continue
            with self.db.session() as sess:
                db_acc = sess.get(Account, acc.id)
                if db_acc is None:
                    continue
                if self.config.use_mock_muse:
                    replenish = max(db_acc.credits_limit, self.config.muse.default_credits_per_account)
                    db_acc.credits_remaining = replenish
                    db_acc.quota_reset_at = now + timedelta(hours=24)
                    db_acc.video_cooldown_until = None
                    db_acc.video_cooldown_reason = None
                    db_acc.status = "ready"
                    sess.add(db_acc)
                    sess.commit()
                    recovered += 1
                else:
                    # Query real upstream quota after cooldown/reset timestamp
                    try:
                        db_acc.video_cooldown_until = None
                        db_acc.video_cooldown_reason = None
                        q = await self.client.get_quota(db_acc)
                        db_acc.credits_remaining = q.credits_remaining
                        db_acc.credits_limit = q.credits_limit
                        db_acc.quota_reset_at = q.quota_reset_at
                        if q.measured_live:
                            db_acc.weekly_used_pct = q.weekly_used_pct
                            db_acc.quota_plan = q.plan_name
                            db_acc.extra_tokens_note = q.extra_tokens_note
                            db_acc.quota_synced_at = utc_now()
                        if self.has_usable_quota(db_acc):
                            db_acc.status = "ready"
                            recovered += 1
                        else:
                            db_acc.status = "out_of_quota"
                        sess.add(db_acc)
                        sess.commit()
                    except Exception as exc:
                        logger.warning("Quota reset check failed for %s: %s", db_acc.email, exc)

        if recovered > 0:
            self.notifier.reset_quota_latches()
            logger.info("Quota reset recovered %d account(s) back to ready", recovered)
        return recovered

    async def acquire_account(
        self,
        *,
        preferred_account_id: int | None = None,
        allow_zero_credits: bool = False,
        exclude_ids: set[int] | None = None,
    ) -> AccountLease | None:
        """
        Atomically select and lock the best available account according to configured strategy
        ('drain_first' or 'round_robin'), marking it 'busy' in SQLite.
        """
        await self.recover_reset_accounts()
        excluded = exclude_ids or set()

        async with self._select_lock:
            with self.db.session() as sess:
                # 1. If resuming an already-submitted job on its original account
                if preferred_account_id is not None and preferred_account_id not in excluded:
                    pref = sess.get(Account, preferred_account_id)
                    if pref is not None and pref.id is not None:
                        lock = self._get_account_lock(pref.id)
                        if not lock.locked() and pref.status not in ("quarantined", "need_relogin"):
                            if allow_zero_credits or self.has_usable_quota(pref):
                                await lock.acquire()
                                if pref.status == "ready":
                                    pref.status = "busy"
                                pref.last_used_at = utc_now()
                                sess.add(pref)
                                sess.commit()
                                sess.refresh(pref)
                                return AccountLease(self, pref, lock)

                # 2. Standard pool selection
                rows = sess.exec(select(Account).where(Account.status == "ready")).all()
                eligible: list[Account] = []
                for acc in rows:
                    if acc.id is None or acc.id in excluded:
                        continue
                    if self._get_account_lock(acc.id).locked():
                        continue
                    if not allow_zero_credits and not self.has_usable_quota(acc):
                        acc.status = "out_of_quota"
                        if self.config.use_mock_muse and acc.quota_reset_at is None:
                            acc.quota_reset_at = utc_now() + timedelta(hours=24)
                        sess.add(acc)
                        continue
                    eligible.append(acc)
                sess.commit()

                if not eligible:
                    return None

                chosen = self._pick_by_strategy(eligible)
                assert chosen.id is not None
                lock = self._get_account_lock(chosen.id)
                await lock.acquire()
                self._session_dispatch_counts[chosen.id] = self._session_dispatch_counts.get(chosen.id, 0) + 1
                chosen.status = "busy"
                chosen.last_used_at = utc_now()
                sess.add(chosen)
                sess.commit()
                sess.refresh(chosen)
                return AccountLease(self, chosen, lock)

    def _pick_by_strategy(self, eligible: list[Account]) -> Account:
        strategy = self.config.scheduler.account_strategy.strip().lower()
        far_future = datetime.max.replace(tzinfo=timezone.utc)
        far_past = datetime.min.replace(tzinfo=timezone.utc)

        if strategy == "round_robin":
            # Least-Loaded Round-Robin Spread:
            # Always pick among ready accounts with the fewest recent 5h videos & fewest dispatches in
            # this session, advancing the RR cursor so N parallel scenes distribute 1-to-1 across N distinct accounts!
            now_ts = int(time.time())

            def _acc_load(a: Account) -> tuple[int, int]:
                v5 = len(self.prune_5h_timestamps(a, now_ts))
                dispatched = self._session_dispatch_counts.get(a.id or 0, 0)
                return (v5, dispatched)

            min_load = min(_acc_load(a) for a in eligible)
            least_loaded = sorted(
                (a for a in eligible if _acc_load(a) == min_load),
                key=lambda a: a.id or 0,
            )
            for acc in least_loaded:
                if (acc.id or 0) > self._rr_last_picked_id:
                    self._rr_last_picked_id = acc.id or 0
                    return acc
            chosen = least_loaded[0]
            self._rr_last_picked_id = chosen.id or 0
            return chosen

        # Default: drain_first (prioritize accounts resetting soonest & lowest positive leftover quota)
        eligible.sort(
            key=lambda a: (
                a.quota_reset_at is None,
                ensure_utc(a.quota_reset_at) or far_future,
                a.credits_remaining if (self.config.use_mock_muse or a.weekly_used_pct is not None) else 100,
                ensure_utc(a.last_used_at) or far_past,
                a.id or 0,
            )
        )
        return eligible[0]

    async def wait_submit_jitter(self, account_id: int) -> float:
        """
        Enforce configurable random delay (default 3–10 seconds) between consecutive submits
        on the same account. Returns actual seconds slept.
        """
        low = max(0.0, float(self.config.scheduler.submit_jitter_min_sec))
        high = max(low, float(self.config.scheduler.submit_jitter_max_sec))
        if high <= 0.0:
            self._last_submit_monotonic[account_id] = time.monotonic()
            return 0.0

        target_gap = random.uniform(low, high)
        now_mono = time.monotonic()
        prev = self._last_submit_monotonic.get(account_id)
        slept = 0.0
        if prev is not None:
            elapsed = now_mono - prev
            if elapsed < target_gap:
                slept = target_gap - elapsed
                await asyncio.sleep(slept)
        elif high >= 1.0:
            # First submit on a fresh account in a parallel multi-account wave: tiny 0.08..0.30s micro-stagger
            slept = random.uniform(0.08, 0.30)
            await asyncio.sleep(slept)
        self._last_submit_monotonic[account_id] = time.monotonic()
        return slept

    async def release_busy(self, account_id: int) -> None:
        with self.db.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return
            if acc.status == "busy":
                acc.status = "ready" if self.has_usable_quota(acc) else "out_of_quota"
                sess.add(acc)
                sess.commit()
        await self.check_and_alert_low_quota()

    async def record_success(self, account_id: int) -> None:
        now_ts = int(time.time())
        with self.db.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return
            acc.fail_count = 0
            acc.last_used_at = utc_now()
            vts = self.prune_video_timestamps(acc, now_ts)
            vts.append(now_ts)
            acc.video_timestamps_json = json.dumps(vts)
            acc.video_cooldown_until = None
            acc.video_cooldown_reason = None
            acc.video_quota_streak = 0
            self.notifier.clear_relogin_latch(acc.email)
            if acc.status in ("busy", "ready"):
                acc.status = "ready" if self.has_usable_quota(acc) else "out_of_quota"
            sess.add(acc)
            sess.commit()
        await self.check_and_alert_low_quota()

    async def mark_out_of_quota(
        self,
        account_id: int,
        reset_at: datetime | None = None,
        *,
        reason: str = "",
        error_code: str = "",
    ) -> None:
        """
        Smart escalating cooldown ported from `czg86389-hub/muse2api/store.py`:
          - Explicit `reset_at` (e.g. parsed upstream reset timestamp / unit tests) -> exact `reset_at`.
          - Region restriction (`REGION_RESTRICTED`) -> 12h cooldown.
          - Weekly 7-day cap (`WEEKLY_VIDEO_QUOTA_EXCEEDED`) -> 7-day cooldown.
          - Standard rolling 24h video quota -> escalating `1h -> 2h -> 4h -> max 6h` (or rolling oldest-slot + 5m).
        """
        now = utc_now()
        now_ts = int(time.time())
        with self.db.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return
            if self.config.use_mock_muse or acc.weekly_used_pct is None or error_code == "WEEKLY_VIDEO_QUOTA_EXCEEDED":
                acc.credits_remaining = 0
            acc.status = "out_of_quota"

            vts = self.prune_video_timestamps(acc, now_ts)
            v5h = [ts for ts in vts if ts > (now_ts - self.VIDEO_5H_WINDOW_SEC)]
            acc.video_timestamps_json = json.dumps(vts)

            if reset_at is not None:
                wake_dt = ensure_utc(reset_at)
            elif not self.config.use_mock_muse:
                rolling_5h_wake = (min(v5h) + self.VIDEO_5H_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if v5h else 0
                if error_code == "REGION_RESTRICTED" or self._REGION_RE.search(reason or ""):
                    until_ts = now_ts + self.VIDEO_REGION_COOLDOWN_SEC
                elif error_code == "WEEKLY_VIDEO_QUOTA_EXCEEDED" or self._WEEKLY_RE.search(reason or ""):
                    acc.video_quota_streak = int(acc.video_quota_streak or 0) + 1
                    until_ts = now_ts + self.VIDEO_WEEKLY_COOLDOWN_SEC
                elif error_code == "LIMIT_5H_EXCEEDED" or self._FIVE_HOUR_RE.search(reason or ""):
                    acc.video_quota_streak = int(acc.video_quota_streak or 0) + 1
                    until_ts = rolling_5h_wake if rolling_5h_wake > now_ts else (now_ts + self.VIDEO_5H_WINDOW_SEC)
                else:
                    streak = int(acc.video_quota_streak or 0) + 1
                    acc.video_quota_streak = streak
                    esc_sec = (3600, 7200, 14400, self.VIDEO_5H_WINDOW_SEC)[min(streak - 1, 3)]
                    if rolling_5h_wake > now_ts:
                        until_ts = max(
                            now_ts + self.VIDEO_QUOTA_MIN_COOLDOWN_SEC,
                            min(rolling_5h_wake, now_ts + self.VIDEO_5H_WINDOW_SEC),
                        )
                    else:
                        until_ts = min(now_ts + esc_sec, now_ts + self.VIDEO_5H_WINDOW_SEC)
                wake_dt = datetime.fromtimestamp(until_ts, tz=timezone.utc)
            else:
                wake_dt = ensure_utc(acc.quota_reset_at) or (now + timedelta(hours=5))

            acc.video_cooldown_until = wake_dt
            acc.video_cooldown_reason = (reason or error_code or "Chạm giới hạn chu kỳ 5h tạm thời")[:200]
            acc.quota_reset_at = wake_dt
            sess.add(acc)
            sess.commit()
            logger.warning(
                "Account %s marked out_of_quota (wake_at=%s, 24h_videos=%d, streak=%d)",
                acc.email,
                acc.quota_reset_at,
                len(vts),
                acc.video_quota_streak,
            )
        await self.check_and_alert_low_quota()

    async def record_auth_or_abnormal_failure(
        self,
        account_id: int,
        reason: str,
        *,
        target_status: str = "need_relogin",
    ) -> str:
        """
        Increment consecutive fail_count. Trips Circuit Breaker -> 'quarantined' at threshold (3).
        Otherwise transitions to target_status and sends Telegram alert if need_relogin.
        """
        threshold = max(1, int(self.config.scheduler.circuit_breaker_threshold))
        email = ""
        new_status = target_status
        with self.db.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return "missing"
            email = acc.email
            acc.fail_count += 1
            if acc.fail_count >= threshold:
                new_status = "quarantined"
                logger.error(
                    "CIRCUIT BREAKER: Account %s quarantined after %d consecutive failures (%s)",
                    acc.email,
                    acc.fail_count,
                    reason,
                )
            else:
                new_status = target_status
                logger.warning(
                    "Account %s failure #%d/%d -> status=%s (%s)",
                    acc.email,
                    acc.fail_count,
                    threshold,
                    new_status,
                    reason,
                )
            acc.status = new_status
            sess.add(acc)
            sess.commit()

        if new_status == "need_relogin" and email:
            await self.notifier.notify_account_need_relogin(email, reason)
        return new_status

    async def sync_account_quota(self, account_id: int) -> Account | None:
        with self.db.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return None

        try:
            q = await self.client.get_quota(acc)
        except MuseAuthError as auth_err:
            try:
                await self.auth.refresh_session(acc)
                with self.db.session() as sess:
                    acc = sess.get(Account, account_id)
                    assert acc is not None
                q = await self.client.get_quota(acc)
            except Exception:
                await self.record_auth_or_abnormal_failure(
                    account_id,
                    str(auth_err),
                    target_status="need_relogin",
                )
                with self.db.session() as sess:
                    return sess.get(Account, account_id)

        now = utc_now()
        with self.db.session() as sess:
            db_acc = sess.get(Account, account_id)
            if db_acc is None:
                return None
            db_acc.credits_remaining = q.credits_remaining
            db_acc.credits_limit = q.credits_limit
            if q.measured_live:
                db_acc.weekly_used_pct = q.weekly_used_pct
                db_acc.quota_plan = q.plan_name
                db_acc.extra_tokens_note = q.extra_tokens_note
                db_acc.quota_synced_at = now

            cool_dt = ensure_utc(db_acc.video_cooldown_until)
            if cool_dt is not None and cool_dt > now:
                db_acc.quota_reset_at = cool_dt
            else:
                db_acc.video_cooldown_until = None
                db_acc.video_cooldown_reason = None
                db_acc.quota_reset_at = q.quota_reset_at

            db_acc.fail_count = 0
            usable = self.has_usable_quota(db_acc)
            if db_acc.status not in ("busy", "quarantined"):
                db_acc.status = "ready" if usable else "out_of_quota"
            sess.add(db_acc)
            sess.commit()
            sess.refresh(db_acc)
            if usable:
                self.notifier.reset_quota_latches()
            return db_acc

    async def sync_all_quotas(self, *, only_stale_sec: float = 0.0) -> list[Account]:
        now = utc_now()
        with self.db.session() as sess:
            rows = sess.exec(select(Account).order_by(Account.id)).all()
            ids: list[int] = []
            for a in rows:
                if a.id is None or a.status == "quarantined":
                    continue
                if only_stale_sec > 0.0 and a.quota_synced_at is not None and a.weekly_used_pct is not None:
                    synced_dt = ensure_utc(a.quota_synced_at)
                    if synced_dt is not None and (now - synced_dt).total_seconds() < only_stale_sec:
                        continue
                ids.append(a.id)
        if not ids:
            return []
        sem = asyncio.Semaphore(4)

        async def _sync_one(aid: int) -> Account | None:
            async with sem:
                return await self.sync_account_quota(aid)

        results = await asyncio.gather(*(_sync_one(aid) for aid in ids))
        updated = [r for r in results if r is not None]
        await self.check_and_alert_low_quota()
        return updated

    def get_fleet_summary(self) -> FleetQuotaSummary:
        with self.db.session() as sess:
            rows = sess.exec(select(Account)).all()

        total = len(rows)
        ready = sum(1 for a in rows if a.status == "ready")
        busy = sum(1 for a in rows if a.status == "busy")
        ooq = sum(1 for a in rows if a.status == "out_of_quota")
        relogin = sum(1 for a in rows if a.status == "need_relogin")
        quar = sum(1 for a in rows if a.status == "quarantined")
        now_ts = int(time.time())
        videos_24h = sum(len(self.prune_video_timestamps(a, now_ts)) for a in rows)
        videos_5h = sum(len(self.prune_5h_timestamps(a, now_ts)) for a in rows)

        active_rows = [a for a in rows if a.status != "quarantined"]
        if self.config.use_mock_muse:
            measured_cnt = len(active_rows)
            rem = sum(max(0, a.credits_remaining) for a in active_rows)
            cap = sum(
                max(a.credits_limit, a.credits_remaining, self.config.muse.default_credits_per_account)
                for a in active_rows
            )
            pct = (rem / cap * 100.0) if cap > 0 else 0.0
        else:
            measured_rows = [a for a in active_rows if a.weekly_used_pct is not None]
            measured_cnt = len(measured_rows)
            rem = sum(
                max(0, min(100, int(round(100.0 - float(a.weekly_used_pct)))))
                for a in measured_rows
                if a.weekly_used_pct is not None
            )
            cap = measured_cnt * 100
            pct = (rem / cap * 100.0) if cap > 0 else 0.0

        resets = [
            ensure_utc(a.quota_reset_at)
            for a in active_rows
            if a.status == "out_of_quota" and a.quota_reset_at is not None
        ]
        valid_resets = [r for r in resets if r is not None]
        earliest = min(valid_resets) if valid_resets else None

        return FleetQuotaSummary(
            total_accounts=total,
            ready_accounts=ready,
            busy_accounts=busy,
            out_of_quota_accounts=ooq,
            need_relogin_accounts=relogin,
            quarantined_accounts=quar,
            remaining_credits=rem,
            total_capacity=cap,
            remaining_pct=pct,
            earliest_reset_at=earliest,
            measured_accounts=measured_cnt,
            videos_24h=videos_24h,
            videos_5h=videos_5h,
        )

    async def check_and_alert_low_quota(self) -> None:
        summary = self.get_fleet_summary()
        if summary.total_capacity <= 0:
            return
        if 0 < summary.remaining_pct < self.config.scheduler.quota_low_threshold_pct:
            await self.notifier.notify_low_quota(
                summary.remaining_credits,
                summary.total_capacity,
                summary.remaining_pct,
            )

    # ------------------------------------------------------------------
    # Session Keepalive ("Nuôi Phiên Tự Động": 48h hatch_vml + 30d/90d One-Tap)
    # ------------------------------------------------------------------
    async def keepalive_all_sessions(
        self,
        *,
        only_stale_hours: float = 0.0,
    ) -> dict[str, int]:
        """
        Refresh authenticated Muse sessions (`/api/session` + One-Tap renewal + VM wake) without
        consuming any generation quota. When `only_stale_hours > 0`, skips accounts already touched
        recently unless their `hatch_sess` / `__Host-hatch_one_tap` is inside the renewal window.
        """
        now = utc_now()
        with self.db.session() as sess:
            rows = [
                a
                for a in sess.exec(select(Account).order_by(Account.id)).all()
                if a.id is not None and a.cookies_enc and a.status not in ("busy", "quarantined")
            ]

        candidates: list[Account] = []
        for acc in rows:
            if only_stale_hours > 0:
                ck = self.auth.load_session_cookies(acc)
                ce = self.auth.load_cookies_exp(acc)
                needs_ot = self.auth.needs_one_tap_renewal(ck, ce)
                last_dt = ensure_utc(acc.last_used_at) or ensure_utc(acc.quota_synced_at)
                is_recent = last_dt is not None and (now - last_dt).total_seconds() < (only_stale_hours * 3600.0)
                if is_recent and not needs_ot:
                    continue
            candidates.append(acc)

        ok_cnt = 0
        fail_cnt = 0
        sem = asyncio.Semaphore(4)

        async def _touch(acc: Account) -> None:
            nonlocal ok_cnt, fail_cnt
            assert acc.id is not None
            async with sem:
                if self._get_account_lock(acc.id).locked():
                    return
                try:
                    await self.auth.refresh_session(acc)
                    if not self.config.use_mock_muse:
                        await self.sync_account_quota(acc.id)
                    ok_cnt += 1
                except Exception as exc:
                    fail_cnt += 1
                    logger.warning("Keepalive refresh warning for %s: %s", acc.email, exc)
                await asyncio.sleep(0.35)

        if candidates:
            await asyncio.gather(*(_touch(a) for a in candidates))
        return {"checked": len(candidates), "refreshed": ok_cnt, "failed": fail_cnt}

    def start_keepalive_daemon(self, interval_sec: float = 900.0) -> None:
        """
        Background 15-minute daemon that:
          1. Unlocks accounts whose 5-hour session limit (`video_cooldown_until`) has elapsed.
          2. Re-syncs upstream `muse.ai` quota for accounts unsynced or older than 5 hours (`5h`).
          3. Silently renews 48h `hatch_vml` + 30d/90d One-Tap tokens every 12h.
        """
        if self._keepalive_task is not None and not self._keepalive_task.done():
            return

        async def _loop() -> None:
            await asyncio.sleep(30.0)
            while True:
                try:
                    if not self.config.use_mock_muse and not self.auth.vpn.kill_switch_active:
                        await self.recover_reset_accounts()
                        now = utc_now()
                        with self.db.session() as sess:
                            stale_quota_ids = [
                                a.id
                                for a in sess.exec(select(Account).order_by(Account.id)).all()
                                if a.id is not None
                                and a.cookies_enc
                                and a.status not in ("busy", "quarantined", "need_relogin")
                                and (
                                    a.quota_synced_at is None
                                    or (now - (ensure_utc(a.quota_synced_at) or now)).total_seconds() >= self.VIDEO_5H_WINDOW_SEC
                                )
                            ]
                        for aid in stale_quota_ids:
                            if self.auth.vpn.kill_switch_active:
                                break
                            await self.sync_account_quota(aid)
                            await asyncio.sleep(0.35)

                        stats = await self.keepalive_all_sessions(only_stale_hours=12.0)
                        if stats["refreshed"] > 0:
                            logger.info(
                                "[Auto-Keepalive & 5h Sync] Đã nuôi phiên & đồng bộ hạn mức cho %d/%d tài khoản",
                                stats["refreshed"],
                                stats["checked"],
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Background 5h sync/keepalive cycle skipped: %s", exc)
                await asyncio.sleep(max(120.0, interval_sec))

        self._keepalive_task = asyncio.create_task(_loop())

    async def stop_keepalive_daemon(self) -> None:
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            try:
                await self._keepalive_task
            except (asyncio.CancelledError, Exception):
                pass
            self._keepalive_task = None
