from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx

from core.config import StudioConfig
from core.database import utc_now

logger = logging.getLogger("muse_studio.notifier")


class TelegramNotifier:
    """
    Asynchronous Telegram Bot alert dispatcher using httpx[socks].
    Supports routing through isolated local SOCKS5 if configured, deduplicates
    state alerts, and keeps an in-memory history for tests and UI inspection.
    """

    def __init__(self, config: StudioConfig) -> None:
        self.config = config
        self.sent_history: list[dict[str, Any]] = []
        self._low_quota_alerted: bool = False
        self._exhausted_alerted: bool = False
        self._relogin_alerted_emails: set[str] = set()

    def reset_quota_latches(self) -> None:
        self._low_quota_alerted = False
        self._exhausted_alerted = False

    def clear_relogin_latch(self, email: str) -> None:
        self._relogin_alerted_emails.discard(email)

    async def send_message(self, text: str, event_type: str = "general", force: bool = False) -> bool:
        entry = {
            "timestamp": utc_now().isoformat(),
            "event_type": event_type,
            "text": text,
            "delivered": False,
        }
        self.sent_history.append(entry)
        logger.info("[Alert:%s] %s", event_type, text.replace("\n", " | "))

        tg = self.config.telegram
        if not force and not tg.enabled:
            return False
        if not tg.bot_token.strip() or not tg.chat_id.strip():
            return False

        proxy_url: str | None = None
        if tg.use_vpn_proxy and self.config.vpn.enabled:
            proxy_url = f"socks5://{self.config.vpn.socks_host}:{self.config.vpn.socks_port}"

        api_url = f"https://api.telegram.org/bot{tg.bot_token.strip()}/sendMessage"
        payload = {
            "chat_id": tg.chat_id.strip(),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            async with httpx.AsyncClient(proxy=proxy_url, timeout=15.0) as client:
                resp = await client.post(api_url, json=payload)
                ok = resp.status_code == 200
                entry["delivered"] = ok
                if not ok:
                    logger.warning("Telegram API HTTP %d: %s", resp.status_code, resp.text[:200])
                return ok
        except Exception as exc:
            logger.warning("Telegram notification failed: %s", exc)
            return False

    async def notify_batch_completed(
        self,
        project_name: str,
        total_scenes: int,
        merged_path: str | None = None,
    ) -> bool:
        extra = f"\nMerged File: <code>{merged_path}</code>" if merged_path else ""
        msg = (
            f"✅ <b>[Muse Studio] Batch Completed</b>\n"
            f"Project: <b>{project_name}</b>\n"
            f"Completed Scenes: <b>{total_scenes}</b>{extra}"
        )
        return await self.send_message(msg, event_type="batch_completed")

    async def notify_all_quota_exhausted(
        self,
        total_accounts: int,
        next_reset_at: datetime | None = None,
    ) -> bool:
        if self._exhausted_alerted:
            return False
        self._exhausted_alerted = True
        reset_str = next_reset_at.strftime("%Y-%m-%d %H:%M UTC") if next_reset_at else "Unknown"
        msg = (
            f"🛑 <b>[Muse Studio] All Account Quotas Exhausted</b>\n"
            f"Pool Size: <b>{total_accounts}</b> accounts\n"
            f"Scheduler State: <code>paused_waiting_quota</code>\n"
            f"Earliest Reset: <b>{reset_str}</b>"
        )
        return await self.send_message(msg, event_type="all_quota_exhausted")

    async def notify_low_quota(
        self,
        remaining_credits: int,
        total_capacity: int,
        pct: float,
    ) -> bool:
        if self._low_quota_alerted:
            return False
        self._low_quota_alerted = True
        msg = (
            f"⚠️ <b>[Muse Studio] Fleet Quota Below {self.config.scheduler.quota_low_threshold_pct:.0f}%</b>\n"
            f"Remaining: <b>{remaining_credits} / {total_capacity}</b> credits ({pct:.1f}%)"
        )
        return await self.send_message(msg, event_type="low_quota")

    async def notify_account_need_relogin(self, email: str, reason: str) -> bool:
        if email in self._relogin_alerted_emails:
            return False
        self._relogin_alerted_emails.add(email)
        msg = (
            f"🔐 <b>[Muse Studio] Account Needs Relogin</b>\n"
            f"Account: <code>{email}</code>\n"
            f"Reason: {reason[:240]}"
        )
        return await self.send_message(msg, event_type="need_relogin")

    async def send_test_message(self) -> bool:
        return await self.send_message(
            "🔔 <b>[Muse Studio]</b> Test alert connected successfully.",
            event_type="test",
            force=True,
        )
