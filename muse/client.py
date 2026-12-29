from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shutil
import subprocess
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import cv2
import numpy as np
from curl_cffi.requests import AsyncSession

from core.config import StudioConfig
from core.crypto import CryptoManager
from core.database import Account, Database, ensure_utc, utc_now
from core.vpn_manager import KillSwitchError, VpnManager
from muse.auth import MuseAuthManager, SessionCredentials
from muse.errors import (
    MuseAuthError,
    MuseCaptchaError,
    MuseError,
    MusePolicyError,
    MuseQuotaError,
    MuseTransientError,
    classify_muse_response,
    classify_transport_exception,
)
from muse.noise_client import ConfidentialVmUnsupportedError, HatchNoisePool
from muse.prompts_core import (
    ReferenceAttachmentSpec,
    compile_muse_image_prompt,
    compile_muse_video_prompt,
    normalize_image_to_aspect,
)

logger = logging.getLogger("muse_studio.client")

LOCAL_ASSET_PREFIX = "muse_local_file://"
STAGED_VIDEO_PREFIX = "muse_staged://"
DEFAULT_SUBSCRIPTION_ACTION_ID = "40c985ea28ddf1a46e03882544f090568fddef8571"
_SUB_ACTION_RE = re.compile(
    r'createServerReference\)\("([0-9a-f]{32,64})"[^)]*"fetchSubscriptionAction"\)'
)
_NEXT_SCRIPT_RE = re.compile(r'src="(/_next/static/[^"]+\.js)"')
_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


@dataclass
class QuotaInfo:
    credits_remaining: int
    credits_limit: int
    quota_reset_at: datetime | None = None
    weekly_used_pct: float | None = None
    plan_name: str | None = None
    extra_tokens_note: str | None = None
    quota_status: str | None = None
    measured_live: bool = False


def parse_human_weekly_reset(raw_label: str | None, now_dt: datetime | None = None) -> datetime | None:
    """Parse human reset labels like 'Jan 1', 'Weekly limit resets on Sep 30', or '9月30日' to UTC."""
    if not raw_label:
        return None
    txt = unicodedata.normalize("NFKC", str(raw_label)).strip()
    if not txt:
        return None
    ref = ensure_utc(now_dt) or utc_now()

    month: int | None = None
    day: int | None = None

    m_en = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})\b", txt)
    if m_en:
        m_key = m_en.group(1).lower()
        if m_key in _MONTH_MAP:
            month = _MONTH_MAP[m_key]
            day = int(m_en.group(2))

    if month is None:
        m_zh = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?", txt)
        if m_zh:
            month = int(m_zh.group(1))
            day = int(m_zh.group(2))

    if month is None or day is None or not (1 <= month <= 12 and 1 <= day <= 31):
        return None

    for yr in (ref.year, ref.year + 1):
        try:
            cand = datetime(yr, month, day, 0, 0, 0, tzinfo=timezone.utc)
        except ValueError:
            continue
        if cand >= ref - timedelta(days=2):
            return cand
    return None


def parse_subscription_rsc_payload(
    raw_text: str,
    now_dt: datetime | None = None,
) -> QuotaInfo | None:
    """
    Parse real upstream Next.js Server Action (`fetchSubscriptionAction`) RSC stream or JSON dict
    from `https://muse.ai/` into an exact measured `QuotaInfo`.
    """
    if not raw_text:
        return None

    candidates: list[dict[str, Any]] = []
    stripped = raw_text.strip()
    if stripped.startswith("{") and '"subscription"' in stripped:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                candidates.append(obj)
        except Exception:
            pass

    for line in raw_text.splitlines():
        if '"subscription"' not in line and '"percentUsed"' not in line and '"percent_used"' not in line:
            continue
        idx = line.find(":")
        payload = line[idx + 1 :].strip() if 0 < idx < 16 else line.strip()
        if payload.startswith("{"):
            try:
                obj = json.loads(payload)
                if isinstance(obj, dict):
                    candidates.append(obj)
            except Exception:
                continue

    for obj in candidates:
        sub = obj.get("subscription") if isinstance(obj.get("subscription"), dict) else obj
        if not isinstance(sub, dict):
            continue
        usage = sub.get("usage")
        if not isinstance(usage, dict):
            continue

        state = str(usage.get("state") or "").upper()
        q_status = str(usage.get("quotaStatus") or usage.get("quota_status") or "").upper()
        raw_pct = usage.get("percentUsed") if usage.get("percentUsed") is not None else usage.get("percent_used")

        used_pct: float | None = None
        if state == "UNLIMITED":
            used_pct = 0.0
        elif isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool):
            used_pct = max(0.0, min(100.0, float(raw_pct)))
        elif q_status == "DEPLETED":
            used_pct = 100.0

        if used_pct is None:
            continue

        rem_pct = 0 if (q_status == "DEPLETED" or used_pct >= 100.0) else max(0, min(100, int(round(100.0 - used_pct))))

        reset_dt: datetime | None = None
        raw_reset = usage.get("resetsAt") if usage.get("resetsAt") is not None else usage.get("resets_at")
        if isinstance(raw_reset, (int, float)) and raw_reset > 1_000_000_000:
            sec = float(raw_reset) / 1000.0 if raw_reset > 100_000_000_000 else float(raw_reset)
            reset_dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        if reset_dt is None:
            subtitle = str(sub.get("statusSubtitle") or sub.get("usageRowFooter") or "").strip()
            reset_dt = parse_human_weekly_reset(subtitle, now_dt=now_dt)

        tier = sub.get("tier") if isinstance(sub.get("tier"), dict) else {}
        plan_name = (
            str(sub.get("usageRowLabel") or sub.get("usage_row_label") or tier.get("name") or sub.get("subscriptionType") or "")
            .strip()
            or None
        )

        extra_note = str(sub.get("topupRowValueLabel") or sub.get("topup_row_value_label") or "").strip() or None
        if not extra_note:
            t_bal = sub.get("topupBalance")
            t_tot = sub.get("topupTotal")
            if isinstance(t_bal, (int, float)) and isinstance(t_tot, (int, float)) and t_tot > 0:
                extra_used = max(0, min(100, int(round((t_tot - t_bal) / t_tot * 100.0))))
                extra_note = f"{extra_used}% used"

        return QuotaInfo(
            credits_remaining=rem_pct,
            credits_limit=100,
            quota_reset_at=reset_dt,
            weekly_used_pct=used_pct,
            plan_name=plan_name,
            extra_tokens_note=extra_note,
            quota_status=q_status or None,
            measured_live=True,
        )
    return None


def parse_usage_dialog_text(
    raw_dialog_text: str,
    now_dt: datetime | None = None,
) -> QuotaInfo | None:
    """
    Parse visible `Settings -> General -> Usage` modal text on `https://muse.ai`
    (English, Traditional Chinese, Simplified Chinese) as a fallback quota reader.
    """
    normalized = unicodedata.normalize("NFKC", raw_dialog_text or "")
    lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]
    if not lines:
        return None

    start = next(
        (i + 1 for i, ln in enumerate(lines) if ln.lower() in ("usage", "用量", "使用量")),
        0,
    )
    lines = lines[start:]
    end = next(
        (i for i, ln in enumerate(lines) if ln.lower() in ("language", "语言", "語言")),
        len(lines),
    )
    lines = lines[:end]
    if not lines:
        return None

    plan_name: str | None = None
    for ln in lines:
        if re.fullmatch(r".{1,60}?(?:\s+plan|計劃|计划|方案)", ln, re.I):
            plan_name = ln
            break

    joined = "\n".join(lines)
    reset_match = re.search(r"Weekly limit resets? on ([^\n]+)", joined, re.I)
    if not reset_match:
        reset_match = re.search(
            r"(?:每(?:週|周|星期)|週|周)(?:上限|限額|限额|額度|额度)"
            r"(?:會|会|將|将)?(?:於|于|在)\s*([^\n]+?)\s*(?:重設|重置)",
            joined,
        )
    reset_dt = parse_human_weekly_reset(reset_match.group(1).strip(), now_dt=now_dt) if reset_match else None

    extra_at = next(
        (
            i
            for i, ln in enumerate(lines)
            if re.match(
                r"^(?:(?:Additional|Extra)\s+tokens|(?:額外|额外)(?:的)?(?:符元|符記|代幣|代币|令牌|憑證|凭证|tokens))",
                ln,
                re.I,
            )
        ),
        len(lines),
    )

    def _extract_pct(line: str) -> float | None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:used\b|已(?:使)?用)", line, re.I)
        if not m:
            m = re.search(r"已(?:使)?用\s*(\d+(?:\.\d+)?)\s*%", line)
        if not m:
            return None
        val = float(m.group(1))
        return val if 0.0 <= val <= 100.0 else None

    used_pct: float | None = None
    for ln in lines[:extra_at]:
        val = _extract_pct(ln)
        if val is not None:
            used_pct = val
            break

    if used_pct is None:
        return None

    extra_note: str | None = None
    for ln in lines[extra_at:]:
        if _extract_pct(ln) is not None:
            extra_note = ln
            break

    rem_pct = max(0, min(100, int(round(100.0 - used_pct))))
    q_status = "DEPLETED" if rem_pct <= 0 else ("LOW" if rem_pct <= 10 else "SUFFICIENT")
    return QuotaInfo(
        credits_remaining=rem_pct,
        credits_limit=100,
        quota_reset_at=reset_dt,
        weekly_used_pct=used_pct,
        plan_name=plan_name,
        extra_tokens_note=extra_note,
        quota_status=q_status,
        measured_live=True,
    )


@dataclass
class VideoSubmitRequest:
    project_name: str
    scene_order: int
    mode: str  # t2v | i2v | char_ref | chain
    prompt: str
    character_asset_id: str | None = None
    extra_asset_ids: list[str] = field(default_factory=list)
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    seed: int | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskStatusResult:
    remote_task_id: str
    status: str  # queued | processing | succeeded | failed
    progress: int = 0
    download_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class _MockTaskRecord:
    remote_task_id: str
    account_id: int
    request: VideoSubmitRequest
    polls: int = 0
    required_polls: int = 2
    status: str = "processing"
    silent_watchdog_complete: bool = False


@dataclass(frozen=True)
class MuseEndpoints:
    session_live: str = "/api/session"
    vm_wake: str = "/api/hatch/vm/wake"
    quota: str = "/api/v1/user/quota"
    upload_asset: str = "/api/v1/assets/upload"
    submit_storyboard: str = "/api/v1/images/generations"
    submit_video: str = "/api/v1/videos/generations"
    task_status: str = "/api/v1/videos/generations/{task_id}"
    recent_tasks: str = "/api/v1/videos/generations?limit={limit}"


class MuseClient:
    """
    Dual-mode Muse execution engine:
      - Production Live Mode (`USE_MOCK_MUSE=false`): Drives real `https://muse.ai` cloud VM sessions
        over Singapore-isolated Patchright Chrome profiles (`socks5h://`, WebRTC disabled, en-SG),
        supporting Prompt-to-Video (`t2v`), Image-to-Video (`i2v`), Auto-Chain (`chain`), and
        Multi-Ingredient Character/Product/Environment reference uploads (`char_ref`), extracting
        bit-exact 1280x720 24fps H.264 `.mp4` streams directly from Muse's media blob pipeline.
      - Deterministic Mock Mode (`USE_MOCK_MUSE=true`): Fast offline test synthesizer for automated CI.
    """

    POLICY_REFUSAL_PHRASES = (
        "violates our",
        "against our content policy",
        "against our guidelines",
        "against our safety",
        "can't generate that video",
        "cannot generate that video",
        "can't create videos depicting",
        "cannot create videos depicting",
        "cannot create explicit",
        "unable to generate this video due to",
        "blocked by safety",
    )

    QUOTA_LIMIT_PHRASES = (
        "reached your limit",
        "reached your daily",
        "usage limit",
        "daily limit",
        "generation limit",
        "out of credits",
        "quota exceeded",
        "try again tomorrow",
        "too many videos",
    )

    def __init__(
        self,
        config: StudioConfig,
        db: Database,
        crypto: CryptoManager,
        vpn: VpnManager,
        auth: MuseAuthManager,
        endpoints: MuseEndpoints | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.crypto = crypto
        self.vpn = vpn
        self.auth = auth
        self.endpoints = endpoints or MuseEndpoints()
        self._mock_tasks: dict[str, _MockTaskRecord] = {}
        self._mock_account_tasks: dict[int, list[str]] = {}
        self.noise_pool = HatchNoisePool(self.config.muse.base_url)
        self._cached_sub_action_id: str | None = None
        self._sub_action_lock = asyncio.Lock()
        self._patchright_sem = asyncio.Semaphore(4)

    async def close(self) -> None:
        await self.noise_pool.close_all()

    def _staging_dir(self) -> Path:
        d = self.config.outputs_dir / "_staging"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ------------------------------------------------------------------
    # 1. Quota & Live Session Sync
    # ------------------------------------------------------------------
    async def get_quota(self, account: Account) -> QuotaInfo:
        await self.vpn.ensure_safe_exit(account=account)

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            reset_at = ensure_utc(account.quota_reset_at) or (utc_now() + timedelta(hours=24))
            limit = max(account.credits_limit, self.config.muse.default_credits_per_account)
            return QuotaInfo(
                credits_remaining=max(0, account.credits_remaining),
                credits_limit=limit,
                quota_reset_at=reset_at,
            )

        cookies = dict(self.auth.load_session_cookies(account))
        if not any(k in cookies for k in self.auth.AUTH_COOKIE_KEYS):
            raise MuseAuthError(
                f"Tài khoản {account.email} chưa có phiên đăng nhập Muse hợp lệ",
                status_code=401,
            )

        proxy_url = self.vpn.resolve_account_proxy_url(account)
        base_url = self.config.muse.base_url.rstrip("/")
        url = f"{base_url}{self.endpoints.session_live}"
        try:
            async with AsyncSession(
                impersonate="chrome",
                proxy=proxy_url,
                timeout=self.config.muse.request_timeout_sec,
            ) as session:
                cookie_hdr = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
                sess_headers = {
                    **self._build_auth_headers(cookies),
                    "Sec-Fetch-Site": "same-origin",
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Dest": "empty",
                    "Cookie": cookie_hdr,
                }
                resp = await session.get(url, headers=sess_headers)
                body = self._safe_json(resp)
                if resp.status_code in (401, 403):
                    raise MuseAuthError(
                        f"Phiên đăng nhập Muse của {account.email} đã hết hạn ({resp.status_code})",
                        status_code=resp.status_code,
                    )
                if resp.status_code >= 500:
                    raise MuseTransientError(
                        f"Máy chủ Muse phản hồi HTTP {resp.status_code}",
                        status_code=resp.status_code,
                    )

                # Persist any rotated hatch_sess / hatch_gw / hatch_vml cookies safely via jar
                rotated_jar: dict[str, str] = {}
                MuseAuthManager._harvest_muse_cookie_jar(session, rotated_jar)
                if rotated_jar:
                    changed = False
                    for k, v in rotated_jar.items():
                        if v and cookies.get(k) != v:
                            cookies[k] = v
                            changed = True
                    if changed and account.id is not None:
                        self.auth.persist_credentials(account, SessionCredentials(cookies=cookies))

                if isinstance(body, dict):
                    st_val = str(body.get("status") or "").lower()
                    if (
                        body.get("authenticated") is False
                        or body.get("error") == "unauthorized"
                        or st_val in ("unauthenticated", "unauthorized", "logged_out")
                    ):
                        raise MuseAuthError(
                            f"Phiên Muse của {account.email} không còn hiệu lực",
                            status_code=401,
                        )
                    if "credits_remaining" in body or "credits" in body:
                        return self._parse_real_quota_response(body)

                # Primary Pure-Protocol Quota Query: Next.js Server Action `fetchSubscriptionAction`
                live_quota = await self._fetch_quota_via_next_action(session, base_url, cookies)
                if live_quota is not None:
                    return live_quota
        except MuseError:
            raise
        except KillSwitchError:
            raise
        except BaseException as exc:
            raise classify_transport_exception(exc) from exc

        # Secondary Fallback: Headless Patchright Settings -> Usage modal parser
        dialog_quota = await self._fetch_quota_via_patchright_dialog(account)
        if dialog_quota is not None:
            return dialog_quota

        raise MuseTransientError(
            f"Không đọc được hạn mức Usage thực tế từ Muse.ai cho {account.email}",
            status_code=502,
        )

    async def _discover_subscription_action_id(
        self,
        session: AsyncSession,
        base_url: str,
        cookie_hdr: str,
    ) -> str | None:
        r_home = await session.get(
            f"{base_url}/",
            headers={"Cookie": cookie_hdr, "Accept": "text/html,application/xhtml+xml"},
        )
        if r_home.status_code != 200 or not r_home.text:
            return None
        m_inline = _SUB_ACTION_RE.search(r_home.text)
        if m_inline:
            return m_inline.group(1)
        scripts = list(dict.fromkeys(_NEXT_SCRIPT_RE.findall(r_home.text)))
        for sc_path in scripts:
            r_js = await session.get(f"{base_url}{sc_path}")
            if r_js.status_code == 200 and "fetchSubscriptionAction" in r_js.text:
                m_act = _SUB_ACTION_RE.search(r_js.text)
                if m_act:
                    return m_act.group(1)
        return None

    async def _fetch_quota_via_next_action(
        self,
        session: AsyncSession,
        base_url: str,
        cookies: dict[str, str],
    ) -> QuotaInfo | None:
        cookie_hdr = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)

        async def _call_action(action_id: str) -> QuotaInfo | None:
            headers = {
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
                "Next-Action": action_id,
                "Origin": base_url,
                "Referer": f"{base_url}/",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "Cookie": cookie_hdr,
            }
            for csrf_key in ("hatch_csrf", "csrf_token", "__Host-csrf"):
                if cookies.get(csrf_key):
                    headers["x-csrf-token"] = cookies[csrf_key]
                    break
            r_act = await session.post(
                f"{base_url}/",
                data='[{"includeAgreement":true}]',
                headers=headers,
            )
            if r_act.status_code == 401:
                raise MuseAuthError("Phiên đăng nhập Muse hết hạn khi truy vấn hạn mức (401)", status_code=401)
            if r_act.status_code != 200:
                return None
            return parse_subscription_rsc_payload(r_act.text)

        cand_id = self._cached_sub_action_id or DEFAULT_SUBSCRIPTION_ACTION_ID
        parsed = await _call_action(cand_id)
        if parsed is not None:
            self._cached_sub_action_id = cand_id
            return parsed

        # Action hash may have rotated on a new Muse web deployment -> re-discover from static JS chunks once
        async with self._sub_action_lock:
            fresh_id = await self._discover_subscription_action_id(session, base_url, cookie_hdr)
            if fresh_id and fresh_id != cand_id:
                self._cached_sub_action_id = fresh_id
                parsed_retry = await _call_action(fresh_id)
                if parsed_retry is not None:
                    return parsed_retry
        return None

    async def _fetch_quota_via_patchright_dialog(self, account: Account) -> QuotaInfo | None:
        from patchright.async_api import async_playwright

        profile_dir = self.auth.ensure_account_profile_dir(account)
        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=True,
        )
        base_url = self.config.muse.base_url.rstrip("/")
        async with self._patchright_sem, self.auth.get_profile_lock(account.id):
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(**ctx_opts)
                try:
                    await self._inject_stored_cookies_if_missing(context, account, base_url)
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=60000)
                    await self._ensure_live_composer_ready(context, page, account)

                    more_btn = page.locator('[data-testid="hatch-dock-more"]').first
                    await more_btn.wait_for(state="visible", timeout=15000)
                    await more_btn.click()
                    await page.wait_for_timeout(1200)

                    settings_item = page.locator(
                        '[role="menuitem"]:has-text("Settings"), '
                        '[role="menuitem"]:has-text("設定"), '
                        '[role="menuitem"]:has-text("设置")'
                    ).first
                    await settings_item.wait_for(state="visible", timeout=8000)
                    await settings_item.click()

                    for _ in range(20):
                        await page.wait_for_timeout(500)
                        dialogs = await page.evaluate(
                            """() => Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
                                .map(d => (d.innerText || '').trim())"""
                        )
                        for d_txt in dialogs:
                            q = parse_usage_dialog_text(d_txt)
                            if q is not None:
                                return q
                except MuseAuthError:
                    raise
                except Exception as exc:
                    logger.warning("Fallback đọc bảng Settings -> Usage thất bại trên %s: %s", account.email, exc)
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass
        return None

    # ------------------------------------------------------------------
    # 2. Asset Uploads (Character Face & Reference Frames)
    # ------------------------------------------------------------------
    async def upload_character_image(
        self,
        account: Account,
        image_path: str | Path,
        character_name: str,
    ) -> str:
        await self.vpn.ensure_safe_exit(account=account)
        path = Path(image_path)
        if not path.exists():
            raise FileNotFoundError(f"Character image not found: {path}")

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            asset_id = f"mock_char_acc{account.id}_{uuid.uuid4().hex[:10]}"
            logger.info(
                "[Mock] Uploaded character '%s' (%s) to account %s -> %s",
                character_name,
                path.name,
                account.email,
                asset_id,
            )
            return asset_id

        # On live muse.ai, reference portraits/ingredients are attached directly via composer
        # `<input type="file" multiple>` during video prompt submission on that account's VM.
        resolved = path.resolve()
        asset_token = f"{LOCAL_ASSET_PREFIX}{resolved}"
        logger.info(
            "[Live Muse] Staged ingredient '%s' (%s) for account %s",
            character_name,
            resolved.name,
            account.email,
        )
        return asset_token

    async def upload_frame_image(
        self,
        account: Account,
        image_path: str | Path,
    ) -> str:
        await self.vpn.ensure_safe_exit(account=account)
        path = Path(image_path)
        if not path.exists():
            raise FileNotFoundError(f"Frame image not found: {path}")

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            return f"mock_frame_acc{account.id}_{uuid.uuid4().hex[:10]}"

        return f"{LOCAL_ASSET_PREFIX}{path.resolve()}"

    # ------------------------------------------------------------------
    # 3. Video Job Submission (Live Muse.ai Cloud VM via Patchright SG)
    # ------------------------------------------------------------------
    async def submit_video_job(
        self,
        account: Account,
        request: VideoSubmitRequest,
    ) -> str:
        await self.vpn.ensure_safe_exit(account=account)

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            self._evaluate_mock_prompt_triggers(request.prompt)

            cost = max(1, int(self.config.muse.credits_per_job))
            with self.db.session() as sess:
                db_acc = sess.get(Account, account.id) if account.id is not None else None
                avail = db_acc.credits_remaining if db_acc is not None else account.credits_remaining
                if avail < cost:
                    reset_at = (
                        ensure_utc(db_acc.quota_reset_at if db_acc else account.quota_reset_at)
                        or (utc_now() + timedelta(hours=12))
                    )
                    raise MuseQuotaError(
                        f"Account {account.email} has {avail} credits (< {cost} required)",
                        reset_at=reset_at,
                        status_code=402,
                        error_code="OUT_OF_CREDITS",
                    )
                if db_acc is not None:
                    db_acc.credits_remaining = avail - cost
                    if db_acc.quota_reset_at is None:
                        db_acc.quota_reset_at = utc_now() + timedelta(hours=24)
                    sess.add(db_acc)
                    sess.commit()
                    account.credits_remaining = db_acc.credits_remaining

            task_id = f"mock_task_{uuid.uuid4().hex[:12]}"
            silent_slow = "[MOCK_WATCHDOG_SILENT_DONE]" in request.prompt
            never_done = "[MOCK_WATCHDOG_STUCK]" in request.prompt
            req_polls = 999999 if (silent_slow or never_done) else max(1, self.config.muse.mock_poll_cycles)

            rec = _MockTaskRecord(
                remote_task_id=task_id,
                account_id=account.id or 0,
                request=request,
                required_polls=req_polls,
                silent_watchdog_complete=silent_slow,
            )
            self._mock_tasks[task_id] = rec
            self._mock_account_tasks.setdefault(account.id or 0, []).append(task_id)
            logger.info(
                "[Mock] Submitted job (%s scene %d) on %s -> task_id=%s",
                request.project_name,
                request.scene_order,
                account.email,
                task_id,
            )
            return task_id

        if self.config.muse.prefer_pure_noise_protocol:
            try:
                return await self._real_generate_video_via_noise(account, request)
            except ConfidentialVmUnsupportedError as cvm_exc:
                logger.info(
                    "[Dual Engine] Tài khoản %s dùng Confidential VM (%s) -> chuyển mượt sang Patchright Chrome...",
                    account.email,
                    cvm_exc,
                )

        return await self._real_generate_video_via_patchright(account, request)

    def _build_attachment_specs(self, request: VideoSubmitRequest) -> list[ReferenceAttachmentSpec]:
        specs: list[ReferenceAttachmentSpec] = []
        seen_paths: set[str] = set()
        do_norm = bool(request.params.get("normalize_aspect")) if isinstance(request.params, dict) else False
        aspect_mode = str(
            (request.params.get("aspect_mode") if isinstance(request.params, dict) else None)
            or self.config.video.aspect_mode
            or "16:9"
        )

        def _add(token: str | None, role: str, tag: str = "") -> None:
            if not token or len(specs) >= 10:
                return
            raw_p = token[len(LOCAL_ASSET_PREFIX) :] if token.startswith(LOCAL_ASSET_PREFIX) else token
            p = Path(raw_p)
            if p.is_file():
                use_p = p.resolve()
                if do_norm and role in ("first_frame", "last_frame"):
                    try:
                        norm_dst = self._staging_dir() / f"_norm_{use_p.stem}_{aspect_mode.split('_')[0].replace(':', 'x')}.png"
                        use_p = normalize_image_to_aspect(use_p, norm_dst, aspect_mode=aspect_mode).resolve()
                    except Exception:
                        pass
                resolved = str(use_p)
                if resolved not in seen_paths:
                    seen_paths.add(resolved)
                    specs.append(ReferenceAttachmentSpec(path=resolved, role=role, tag=tag))

        _add(request.first_frame_asset_id, "first_frame")
        _add(request.last_frame_asset_id, "last_frame")

        ing_roles = request.params.get("ingredient_kinds") if isinstance(request.params, dict) else None
        ing_tokens = (
            ([request.character_asset_id] if request.character_asset_id else [])
            + list(request.extra_asset_ids or [])
        )
        for idx, tok in enumerate(ing_tokens):
            r_name, r_tag = ("character", "")
            if isinstance(ing_roles, list) and idx < len(ing_roles) and isinstance(ing_roles[idx], (list, tuple)):
                r_name = str(ing_roles[idx][0] or "reference")
                r_tag = str(ing_roles[idx][1] or "")
            _add(tok, r_name, r_tag)

        return specs

    async def _real_generate_video_via_noise(
        self,
        account: Account,
        request: VideoSubmitRequest,
    ) -> str:
        """
        Primary Zero-Browser Engine (`Noise_XX_25519_AESGCM_SHA256` + `hatch.proto` over Singapore SOCKS5h):
        Reuses warm WebSocket connection per account, supports up to 10 `multi-ref` images with 7 MiB
        fair-share JPEG budget allocation, and reads bit-exact 1280x720/720x1280 `.mp4` via `/fs/read`.
        """
        if account.id is None:
            raise MuseAuthError(f"Tài khoản {account.email} chưa có ID hợp lệ")
        cookies = self.auth.load_session_cookies(account)
        if not cookies.get("hatch_sess"):
            raise MuseAuthError(f"Tài khoản {account.email} chưa có cookie hatch_sess", status_code=401)

        proxy_url = self.vpn.resolve_account_proxy_url(account)
        specs = self._build_attachment_specs(request)
        aspect_mode = str(request.params.get("aspect_mode") or self.config.video.aspect_mode or "16:9")
        compiled_prompt = compile_muse_video_prompt(
            request.prompt,
            mode=request.mode,
            attachments=specs,
            aspect_mode=aspect_mode,
            duration_sec=int(request.params.get("duration") or 6),
            has_post_voiceover=bool(request.params.get("has_post_voiceover")),
            enable_lipsync=bool(request.params.get("enable_lipsync")),
            coherent_chain=(request.mode == "chain"),
        )
        gen_timeout_sec = max(240.0, float(self.config.muse.request_timeout_sec) * 5.0)

        logger.info(
            "[Noise Pure Protocol] Tạo video thật không cần trình duyệt (%s • Cảnh %d • mode=%s • %d multi-ref) trên %s...",
            request.project_name,
            request.scene_order,
            request.mode,
            len(specs),
            account.email,
        )

        def _on_rotated(new_ck: dict[str, str]) -> None:
            try:
                self.auth.persist_credentials(account, SessionCredentials(cookies=new_ck))
            except Exception:
                pass

        try:
            res = await self.noise_pool.execute_on_account(
                account.id,
                cookies,
                proxy_url,
                compiled_prompt,
                expect="video",
                reference_files=[s.path for s in specs],
                timeout_sec=gen_timeout_sec,
                on_cookies_rotated=_on_rotated,
            )
        except (MuseError, KillSwitchError):
            raise
        except BaseException as exc:
            curr_t = asyncio.current_task()
            if (
                isinstance(exc, asyncio.CancelledError)
                and curr_t is not None
                and hasattr(curr_t, "cancelling")
                and curr_t.cancelling() > 0
            ):
                raise
            raise classify_transport_exception(exc) from exc
        raw_mp4_bytes: bytes = res["data"]
        if len(raw_mp4_bytes) < 20_000:
            raise MuseTransientError(f"Tệp MP4 từ kênh Noise quá nhỏ ({len(raw_mp4_bytes)} bytes)")

        task_id = f"muse_live_{uuid.uuid4().hex[:12]}"
        staging_dir = self._staging_dir()
        staged_mp4 = staging_dir / f"{task_id}.mp4"
        staged_meta = staging_dir / f"{task_id}.json"

        tmp_part = staged_mp4.with_suffix(".part")
        tmp_part.write_bytes(raw_mp4_bytes)
        tmp_part.replace(staged_mp4)
        staged_meta.write_text(
            json.dumps(
                {
                    "remote_task_id": task_id,
                    "account_id": account.id,
                    "email": account.email,
                    "project_name": request.project_name,
                    "scene_order": request.scene_order,
                    "bytes": len(raw_mp4_bytes),
                    "via": "noise_xx_pure_protocol",
                    "created_at": utc_now().isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        await self._refresh_real_quota_after_job(account)
        logger.info(
            "[Noise Pure Protocol] Hoàn tất trích xuất video thật %.2f MB qua /fs/read (%s • Cảnh %d) -> %s",
            len(raw_mp4_bytes) / (1024 * 1024),
            request.project_name,
            request.scene_order,
            task_id,
        )
        return task_id

    async def chat_completion(
        self,
        account: Account,
        prompt: str,
        *,
        timeout_sec: float = 120.0,
    ) -> str:
        """Pure-protocol Muse LLM chat completion over Singapore SOCKS5h (used by AI Director & Local API)."""
        await self.vpn.ensure_safe_exit(account=account)
        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            return f"[Mock Muse Chat] {prompt[:160]}"
        if account.id is None:
            raise MuseAuthError(f"Tài khoản {account.email} chưa lưu DB")
        cookies = self.auth.load_session_cookies(account)
        proxy_url = self.vpn.resolve_account_proxy_url(account)
        res = await self.noise_pool.execute_on_account(
            account.id,
            cookies,
            proxy_url,
            prompt,
            expect=None,
            timeout_sec=timeout_sec,
        )
        return str(res.get("text") or "").strip()

    async def _real_generate_video_via_patchright(
        self,
        account: Account,
        request: VideoSubmitRequest,
    ) -> str:
        """
        Drive live `https://muse.ai` inside the account's Singapore-isolated Chromium profile:
          1. Verify/restore session cookies & SSO card if needed.
          2. Attach reference images (`first_frame`, `last_frame`, `@character`, `#product`, `$scene`)
             directly to Muse's `<input type="file" multiple>`.
          3. Submit video generation directive to `textarea[aria-label='Message']`.
          4. Monitor live WebSocket DOM updates for new `[data-hatch-video-wrapper="true"]`,
             policy refusals (`MusePolicyError`), or usage limits (`MuseQuotaError`).
          5. Extract raw 1280x720 24fps H.264 `.mp4` bytes via `fetch(blobUrl)` into `_staging/`
             and deduct local credit counter.
        """
        from patchright.async_api import async_playwright

        task_id = f"muse_live_{uuid.uuid4().hex[:12]}"
        staging_dir = self._staging_dir()
        staged_mp4 = staging_dir / f"{task_id}.mp4"
        staged_meta = staging_dir / f"{task_id}.json"

        specs = self._build_attachment_specs(request)
        attachment_files = [s.path for s in specs]
        compose_prompt = compile_muse_video_prompt(
            request.prompt,
            mode=request.mode,
            attachments=specs,
            aspect_mode=str(request.params.get("aspect_mode") or self.config.video.aspect_mode or "16:9"),
            duration_sec=int(request.params.get("duration") or 6),
            has_post_voiceover=bool(request.params.get("has_post_voiceover")),
            enable_lipsync=bool(request.params.get("enable_lipsync")),
            coherent_chain=(request.mode == "chain"),
        )

        profile_dir = self.auth.ensure_account_profile_dir(account)
        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=True,
        )
        base_url = self.config.muse.base_url.rstrip("/")
        gen_timeout_sec = max(240.0, float(self.config.muse.request_timeout_sec) * 6.0)

        logger.info(
            "[Live Muse] Bắt đầu tạo video thật (%s • Cảnh %d • mode=%s • %d ảnh đính kèm) trên %s...",
            request.project_name,
            request.scene_order,
            request.mode,
            len(attachment_files),
            account.email,
        )

        async with self._patchright_sem, self.auth.get_profile_lock(account.id):
            captured_mp4_bodies: list[bytes] = []
            capture_armed = False

            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(**ctx_opts)
                try:
                    await self._inject_stored_cookies_if_missing(context, account, base_url)
                    page = context.pages[0] if context.pages else await context.new_page()

                    async def _on_response(resp: Any) -> None:
                        if not capture_armed:
                            return
                        try:
                            ct = (resp.headers.get("content-type") or "").lower()
                            if "video/mp4" in ct or resp.url.endswith(".mp4"):
                                body = await resp.body()
                                if len(body) > 50_000:
                                    captured_mp4_bodies.append(body)
                        except Exception:
                            pass

                    page.on("response", _on_response)

                    await page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=60000)
                    composer = await self._ensure_live_composer_ready(context, page, account)

                    # Snapshot existing video wrappers & chat text tail before submitting
                    wrappers_loc = page.locator('[data-hatch-video-wrapper="true"]')
                    prev_wrapper_count = await wrappers_loc.count()
                    prev_body_text = await page.inner_text("body")
                    prev_tail_anchor = prev_body_text[-160:] if len(prev_body_text) > 160 else prev_body_text

                    # Attach reference images if any (i2v / chain / char_ref)
                    if attachment_files:
                        file_input = page.locator("input[type='file']").first
                        if await file_input.count() == 0:
                            raise MuseTransientError("Không tìm thấy ô đính kèm ảnh trên Muse.ai")
                        await file_input.set_input_files(attachment_files)
                        await page.wait_for_timeout(3000)

                    # Type/fill video prompt & send
                    capture_armed = True
                    await composer.click()
                    await composer.fill(compose_prompt)
                    await page.wait_for_timeout(450)

                    send_btn = page.locator(
                        "button[aria-label*='Send' i]:visible, "
                        "button[data-testid*='send' i]:visible"
                    ).first
                    if await send_btn.count() > 0 and await send_btn.is_enabled():
                        await send_btn.click()
                    else:
                        await page.keyboard.press("Enter")

                    await page.wait_for_timeout(2000)
                    try:
                        rem_val = (await composer.input_value()).strip()
                        if rem_val:
                            if await send_btn.count() > 0 and await send_btn.is_enabled():
                                await send_btn.click()
                            else:
                                await page.keyboard.press("Enter")
                    except Exception:
                        pass

                    # Poll live WebSocket generation until new `[data-hatch-video-wrapper="true"]` appears
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + gen_timeout_sec
                    raw_mp4_bytes: bytes | None = None

                    while loop.time() < deadline:
                        await page.wait_for_timeout(2500)

                        cur_count = await wrappers_loc.count()
                        if cur_count > prev_wrapper_count:
                            await page.wait_for_timeout(1200)
                            target_card = wrappers_loc.nth(cur_count - 1)
                            card_label = (await target_card.get_attribute("aria-label")) or f"video_{cur_count}"
                            logger.info(
                                "[Live Muse] Phát hiện video mới trên %s: %s -> đang trích xuất MP4...",
                                account.email,
                                card_label,
                            )
                            raw_mp4_bytes = await self._extract_mp4_from_video_card(
                                page,
                                target_card,
                                captured_mp4_bodies,
                            )
                            break

                        # Inspect newly appended assistant reply text for policy refusal or quota limit
                        cur_body = await page.inner_text("body")
                        new_segment = self._extract_new_chat_segment(cur_body, prev_tail_anchor, compose_prompt)
                        if new_segment:
                            low_seg = new_segment.lower()
                            for q_phrase in self.QUOTA_LIMIT_PHRASES:
                                if q_phrase in low_seg:
                                    raise MuseQuotaError(
                                        f"Tài khoản {account.email} chạm giới hạn tạo video trên Muse.ai: {new_segment[:160]}",
                                        reset_at=utc_now() + timedelta(hours=12),
                                        status_code=429,
                                        error_code="DAILY_QUOTA_EXCEEDED",
                                    )
                            for p_phrase in self.POLICY_REFUSAL_PHRASES:
                                if p_phrase in low_seg:
                                    raise MusePolicyError(
                                        f"Muse.ai từ chối nội dung prompt: {new_segment[:180]}",
                                        status_code=422,
                                        error_code="CONTENT_POLICY_VIOLATION",
                                    )

                    if not raw_mp4_bytes:
                        raise MuseTransientError(
                            f"Quá thời gian chờ Muse.ai kết xuất video ({int(gen_timeout_sec)}s) trên {account.email}",
                            status_code=504,
                        )

                    # Atomic write to staging area
                    tmp_part = staged_mp4.with_suffix(".part")
                    tmp_part.write_bytes(raw_mp4_bytes)
                    tmp_part.replace(staged_mp4)
                    staged_meta.write_text(
                        json.dumps(
                            {
                                "remote_task_id": task_id,
                                "account_id": account.id,
                                "email": account.email,
                                "project_name": request.project_name,
                                "scene_order": request.scene_order,
                                "bytes": len(raw_mp4_bytes),
                                "created_at": utc_now().isoformat(),
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )

                    # Keep stored session cookies fresh
                    try:
                        fresh_creds = await self.auth._extract_context_credentials(context, page)
                        if any(k in fresh_creds.cookies for k in self.auth.AUTH_COOKIE_KEYS):
                            self.auth.persist_credentials(account, fresh_creds)
                    except Exception:
                        pass

                    # Close video modal cleanly before shutting down persistent browser context
                    try:
                        await page.keyboard.press("Escape")
                        await page.wait_for_timeout(300)
                    except Exception:
                        pass

                except (MuseError, KillSwitchError):
                    raise
                except BaseException as exc:
                    raise classify_transport_exception(exc) from exc
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass

        # Refresh authentic upstream weekly usage right after confirmed MP4 extraction
        await self._refresh_real_quota_after_job(account)
        logger.info(
            "[Live Muse] Đã trích xuất thành công video thật %.2f MB (%s • Cảnh %d) -> task_id=%s",
            len(raw_mp4_bytes) / (1024 * 1024),
            request.project_name,
            request.scene_order,
            task_id,
        )
        return task_id

    # ------------------------------------------------------------------
    # 4. Task Status Polling & Recent Tasks Discovery (Watchdog support)
    # ------------------------------------------------------------------
    async def poll_task_status(
        self,
        account: Account,
        remote_task_id: str,
    ) -> TaskStatusResult:
        await self.vpn.ensure_safe_exit(account=account)

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            rec = self._mock_tasks.get(remote_task_id)
            if rec is None:
                if remote_task_id.startswith("mock_task_"):
                    return TaskStatusResult(
                        remote_task_id=remote_task_id,
                        status="succeeded",
                        progress=100,
                        download_url=f"mock://video/{remote_task_id}.mp4",
                    )
                raise MuseTransientError(f"Unknown mock task {remote_task_id}", status_code=404)

            rec.polls += 1
            if rec.polls >= rec.required_polls:
                rec.status = "succeeded"
                return TaskStatusResult(
                    remote_task_id=remote_task_id,
                    status="succeeded",
                    progress=100,
                    download_url=f"mock://video/{remote_task_id}.mp4",
                )
            pct = min(95, int((rec.polls / max(1, rec.required_polls)) * 100))
            return TaskStatusResult(
                remote_task_id=remote_task_id,
                status="processing",
                progress=pct,
            )

        # Compatibility for any legacy mock_task_* persisted in DB prior to switching to Real Mode
        if remote_task_id.startswith("mock_task_"):
            return TaskStatusResult(
                remote_task_id=remote_task_id,
                status="succeeded",
                progress=100,
                download_url=f"mock://video/{remote_task_id}.mp4",
            )

        staged_mp4 = self._staging_dir() / f"{remote_task_id}.mp4"
        if staged_mp4.is_file() and staged_mp4.stat().st_size > 20_000:
            return TaskStatusResult(
                remote_task_id=remote_task_id,
                status="succeeded",
                progress=100,
                download_url=f"{STAGED_VIDEO_PREFIX}{staged_mp4.resolve()}",
            )

        # Crash-resume fallback: recover most recent video directly from the account's live Muse.ai chat history
        recovered = await self._recover_latest_video_from_chat(account, staged_mp4)
        if recovered:
            return TaskStatusResult(
                remote_task_id=remote_task_id,
                status="succeeded",
                progress=100,
                download_url=f"{STAGED_VIDEO_PREFIX}{staged_mp4.resolve()}",
            )

        return TaskStatusResult(
            remote_task_id=remote_task_id,
            status="failed",
            progress=0,
            error_code="STAGED_VIDEO_NOT_FOUND",
            error_message=f"Không tìm thấy video {remote_task_id} trên phiên Muse.ai của {account.email}",
        )

    async def fetch_recent_tasks(
        self,
        account: Account,
        limit: int = 20,
    ) -> list[TaskStatusResult]:
        """
        Fetch recent tasks on this account so Watchdog Timeout can verify whether a timed-out
        task actually finished silently on Muse's backend before burning credits on a retry.
        """
        await self.vpn.ensure_safe_exit(account=account)

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            task_ids = self._mock_account_tasks.get(account.id or 0, [])[-limit:]
            results: list[TaskStatusResult] = []
            for tid in reversed(task_ids):
                rec = self._mock_tasks.get(tid)
                if rec is None:
                    continue
                if rec.silent_watchdog_complete or rec.status == "succeeded":
                    results.append(
                        TaskStatusResult(
                            remote_task_id=tid,
                            status="succeeded",
                            progress=100,
                            download_url=f"mock://video/{tid}.mp4",
                        )
                    )
                else:
                    results.append(
                        TaskStatusResult(
                            remote_task_id=tid,
                            status=rec.status,
                            progress=50,
                        )
                    )
            return results

        results: list[TaskStatusResult] = []
        staging_dir = self._staging_dir()
        for meta_file in sorted(staging_dir.glob("muse_live_*.json"), reverse=True):
            try:
                info = json.loads(meta_file.read_text(encoding="utf-8"))
                if account.id is not None and info.get("account_id") != account.id:
                    continue
                tid = str(info.get("remote_task_id") or meta_file.stem)
                mp4_file = staging_dir / f"{tid}.mp4"
                if mp4_file.is_file() and mp4_file.stat().st_size > 20_000:
                    results.append(
                        TaskStatusResult(
                            remote_task_id=tid,
                            status="succeeded",
                            progress=100,
                            download_url=f"{STAGED_VIDEO_PREFIX}{mp4_file.resolve()}",
                        )
                    )
                    if len(results) >= limit:
                        break
            except Exception:
                continue
        return results

    # ------------------------------------------------------------------
    # 5. Video Download (Moves Staged Live 1280x720 MP4 or Remote Stream)
    # ------------------------------------------------------------------
    async def download_video(
        self,
        account: Account,
        download_url: str,
        dest_path: str | Path,
        *,
        label: str = "",
    ) -> Path:
        await self.vpn.ensure_safe_exit(account=account)
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        if self.config.use_mock_muse or download_url.startswith("mock://"):
            task_id = download_url.rsplit("/", 1)[-1].replace(".mp4", "")
            rec = self._mock_tasks.get(task_id)
            title = label or (
                f"{rec.request.project_name} | Scene {rec.request.scene_order}"
                if rec is not None
                else task_id
            )
            subtitle = rec.request.prompt[:64] if rec is not None else "Recovered Mock Video"
            await asyncio.to_thread(
                self._synthesize_mock_mp4,
                target,
                title=title,
                subtitle=subtitle,
            )
            return target

        if download_url.startswith(STAGED_VIDEO_PREFIX):
            staged_path = Path(download_url[len(STAGED_VIDEO_PREFIX) :])
            if not staged_path.is_file():
                raise MuseTransientError(f"Tệp video tạm không tồn tại: {staged_path}")
            tmp_target = target.with_suffix(".part")
            await asyncio.to_thread(shutil.copy2, staged_path, tmp_target)
            tmp_target.replace(target)
            try:
                staged_path.unlink(missing_ok=True)
                staged_path.with_suffix(".json").unlink(missing_ok=True)
            except Exception:
                pass
            return target

        proxy_url = self.vpn.resolve_account_proxy_url(account)
        cookies = self.auth.load_session_cookies(account)
        tmp_target = target.with_suffix(".part")
        try:
            async with AsyncSession(
                impersonate="chrome",
                proxy=proxy_url,
                cookies=cookies,
                timeout=max(120, self.config.muse.request_timeout_sec * 3),
            ) as session:
                resp = await session.get(download_url)
                classify_muse_response(resp.status_code, None)
                tmp_target.write_bytes(resp.content)
                tmp_target.replace(target)
                return target
        except BaseException as exc:
            if tmp_target.exists():
                tmp_target.unlink(missing_ok=True)
            raise classify_transport_exception(exc) from exc

    # ------------------------------------------------------------------
    # Live Patchright DOM & Blob Extraction Helpers
    # ------------------------------------------------------------------
    async def _inject_stored_cookies_if_missing(
        self,
        context: Any,
        account: Account,
        base_url: str,
    ) -> None:
        stored = self.auth.load_session_cookies(account)
        if not stored:
            return
        existing = await context.cookies(base_url)
        existing_names = {str(c.get("name", "")) for c in existing if isinstance(c, dict)}
        if "hatch_sess" in existing_names:
            return

        host = urlparse(base_url).hostname or "muse.ai"
        domain = f".{host}" if not host.startswith(".") else host
        to_add = [
            {
                "name": k,
                "value": v,
                "domain": domain,
                "path": "/",
                "httpOnly": k in ("hatch_sess", "abra_sess", "ecto_1_sess"),
                "secure": True,
            }
            for k, v in stored.items()
            if k and v
        ]
        if to_add:
            try:
                await context.add_cookies(to_add)
            except Exception as exc:
                logger.debug("Cookie pre-injection warning for %s: %s", account.email, exc)

    async def _ensure_live_composer_ready(self, context: Any, page: Any, account: Account) -> Any:
        await page.wait_for_timeout(3500)

        # Handle "Log into Muse" SSO fast-continue card if displayed
        sso_login_btn = page.locator("button:has-text('Log in'):visible")
        use_other_btn = page.locator("button:has-text('Use another account'):visible")
        if await sso_login_btn.count() > 0 and await use_other_btn.count() > 0:
            body_low = (await page.inner_text("body")).lower()
            if account.email.lower() in body_low or "@" not in body_low:
                await sso_login_btn.first.click(timeout=8000)
                await page.wait_for_timeout(4500)

        composer = page.locator(
            "textarea[aria-label='Message']:visible, "
            "textarea[placeholder*='Message' i]:visible, "
            "div[contenteditable='true'][role='textbox']:visible"
        ).first

        try:
            await composer.wait_for(state="visible", timeout=25000)
            return composer
        except Exception as wait_exc:
            if await self.auth._page_has_challenge(page):
                raise MuseCaptchaError(
                    f"Muse.ai yêu cầu xác minh trình duyệt cho {account.email}; hãy bấm Mở Chrome SG"
                ) from wait_exc

            email_input = page.locator(
                "input[autocomplete*='username']:visible, input[type='email']:visible"
            )
            if await email_input.count() > 0 or await sso_login_btn.count() > 0:
                raise MuseAuthError(
                    f"Phiên đăng nhập Muse.ai trên {account.email} đã hết hạn",
                    status_code=401,
                ) from wait_exc

            raise MuseTransientError(
                f"Không mở được giao diện soạn lệnh Muse.ai trên {account.email}: {wait_exc}"
            ) from wait_exc

    async def _extract_mp4_from_video_card(
        self,
        page: Any,
        card_locator: Any,
        captured_mp4_bodies: list[bytes],
    ) -> bytes:
        await card_locator.scroll_into_view_if_needed()
        await card_locator.click(timeout=10000)

        vid_loc = page.locator("video:not([data-hatch-avatar-layer])")
        await vid_loc.first.wait_for(state="attached", timeout=20000)

        # Wait until `<video>` populates a valid `currentSrc` / `src`
        for _ in range(25):
            ready = await page.evaluate(
                """() => {
                    const vids = Array.from(document.querySelectorAll('video:not([data-hatch-avatar-layer])'));
                    const v = vids[vids.length - 1];
                    if (!v) return false;
                    const s = v.currentSrc || v.src || '';
                    return Boolean(s && (v.readyState >= 1 || s.startsWith('blob:') || s.startsWith('http')));
                }"""
            )
            if ready:
                break
            await page.wait_for_timeout(800)

        last_err = ""
        for _ in range(4):
            try:
                b64_data = await page.evaluate(
                    """async () => {
                        const vids = Array.from(document.querySelectorAll('video:not([data-hatch-avatar-layer])'));
                        const target = vids[vids.length - 1];
                        if (!target) return null;
                        const s = target.currentSrc || target.src;
                        if (!s) return null;
                        const resp = await fetch(s);
                        if (!resp.ok) throw new Error('HTTP ' + resp.status);
                        const buf = await resp.arrayBuffer();
                        const bytes = new Uint8Array(buf);
                        if (bytes.length < 20000) return null;
                        const chunkSize = 0x8000;
                        const parts = [];
                        for (let i = 0; i < bytes.length; i += chunkSize) {
                            parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize)));
                        }
                        return btoa(parts.join(''));
                    }"""
                )
                if b64_data:
                    decoded = base64.b64decode(b64_data)
                    if len(decoded) > 20_000:
                        return decoded
            except Exception as exc:
                last_err = str(exc)
            await page.wait_for_timeout(1200)

        if captured_mp4_bodies:
            largest = max(captured_mp4_bodies, key=len)
            if len(largest) > 20_000:
                return largest

        raise MuseTransientError(f"Không trích xuất được luồng MP4 từ thẻ video Muse.ai ({last_err})")

    async def _recover_latest_video_from_chat(self, account: Account, dest_mp4: Path) -> bool:
        """Crash-recovery helper: open account's Muse.ai thread and grab the most recent generated MP4."""
        from patchright.async_api import async_playwright

        profile_dir = self.auth.ensure_account_profile_dir(account)
        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=True,
        )
        base_url = self.config.muse.base_url.rstrip("/")

        async with self._patchright_sem, self.auth.get_profile_lock(account.id):
            captured: list[bytes] = []
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(**ctx_opts)
                try:
                    await self._inject_stored_cookies_if_missing(context, account, base_url)
                    page = context.pages[0] if context.pages else await context.new_page()

                    async def _on_resp(resp: Any) -> None:
                        try:
                            ct = (resp.headers.get("content-type") or "").lower()
                            if "video/mp4" in ct or resp.url.endswith(".mp4"):
                                b = await resp.body()
                                if len(b) > 50_000:
                                    captured.append(b)
                        except Exception:
                            pass

                    page.on("response", _on_resp)
                    await page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=60000)
                    await self._ensure_live_composer_ready(context, page, account)

                    wrappers = page.locator('[data-hatch-video-wrapper="true"]')
                    cnt = await wrappers.count()
                    if cnt <= 0:
                        return False
                    mp4_bytes = await self._extract_mp4_from_video_card(
                        page,
                        wrappers.nth(cnt - 1),
                        captured,
                    )
                    tmp = dest_mp4.with_suffix(".part")
                    tmp.write_bytes(mp4_bytes)
                    tmp.replace(dest_mp4)
                    return True
                except Exception as exc:
                    logger.warning("Chat video recovery failed on %s: %s", account.email, exc)
                    return False
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass

    @staticmethod
    def _resolve_request_attachment_files(request: VideoSubmitRequest) -> list[str]:
        candidates: list[str] = []
        for token in (
            request.first_frame_asset_id,
            request.last_frame_asset_id,
            request.character_asset_id,
            *request.extra_asset_ids,
        ):
            if not token:
                continue
            raw_path = token[len(LOCAL_ASSET_PREFIX) :] if token.startswith(LOCAL_ASSET_PREFIX) else token
            p = Path(raw_path)
            if p.is_file():
                resolved_str = str(p.resolve())
                if resolved_str not in candidates:
                    candidates.append(resolved_str)
            if len(candidates) >= 4:
                break
        return candidates

    @staticmethod
    def _format_live_muse_video_prompt(
        request: VideoSubmitRequest,
        attachment_files: list[str],
    ) -> str:
        clean_scene = " ".join(line.strip() for line in request.prompt.splitlines() if line.strip())
        if attachment_files:
            if request.first_frame_asset_id and request.last_frame_asset_id and len(attachment_files) >= 2:
                return (
                    "Generate a smooth 16:9 720p MP4 animated video clip transitioning naturally from "
                    "the first attached image to the second attached image (output a video, not a still image). "
                    f"Scene description: {clean_scene}"
                )
            if request.mode in ("i2v", "chain") or request.first_frame_asset_id:
                return (
                    "Animate the attached reference image into a smooth cinematic 16:9 MP4 video clip "
                    "(do not output a static image, generate an animated video). "
                    f"Motion and scene prompt: {clean_scene}"
                )
            return (
                "Using the attached reference image(s) to preserve consistent character/object appearance, "
                "generate a cinematic 16:9 MP4 animated video clip (output a video, not a still image). "
                f"Scene prompt: {clean_scene}"
            )
        return (
            "Generate a cinematic 16:9 MP4 animated video clip (do not reply with a static image, "
            f"create a real video): {clean_scene}"
        )

    @staticmethod
    def _extract_new_chat_segment(full_body: str, prev_anchor: str, sent_prompt: str) -> str:
        segment = full_body
        if prev_anchor and prev_anchor in full_body:
            segment = full_body.rsplit(prev_anchor, 1)[-1]
        short_prompt = sent_prompt[:80]
        if short_prompt and short_prompt in segment:
            segment = segment.rsplit(short_prompt, 1)[-1]
        return segment.strip()

    async def _refresh_real_quota_after_job(self, account: Account) -> None:
        """
        In Real Mode, query and persist authentic upstream `muse.ai` usage (`fetchSubscriptionAction`)
        instead of subtracting an invented local `-10` counter.
        """
        if account.id is None:
            return
        if self.config.use_mock_muse:
            self._deduct_local_tracking_credits(account)
            return
        try:
            q = await self.get_quota(account)
        except Exception as exc:
            logger.debug("Post-job quota refresh skipped on %s: %s", account.email, exc)
            return
        if not q.measured_live:
            return
        with self.db.session() as sess:
            db_acc = sess.get(Account, account.id)
            if db_acc is None:
                return
            db_acc.weekly_used_pct = q.weekly_used_pct
            db_acc.quota_plan = q.plan_name
            db_acc.extra_tokens_note = q.extra_tokens_note
            db_acc.quota_synced_at = utc_now()
            db_acc.credits_remaining = q.credits_remaining
            db_acc.credits_limit = q.credits_limit
            cool_dt = ensure_utc(db_acc.video_cooldown_until)
            if cool_dt is None or cool_dt <= utc_now():
                db_acc.quota_reset_at = q.quota_reset_at
            sess.add(db_acc)
            sess.commit()
            account.credits_remaining = db_acc.credits_remaining
            account.weekly_used_pct = db_acc.weekly_used_pct

    def _deduct_local_tracking_credits(self, account: Account) -> None:
        if account.id is None:
            return
        cost = max(1, int(self.config.muse.credits_per_job))
        with self.db.session() as sess:
            db_acc = sess.get(Account, account.id)
            if db_acc is None:
                return
            db_acc.credits_remaining = max(0, db_acc.credits_remaining - cost)
            if db_acc.quota_reset_at is None:
                db_acc.quota_reset_at = utc_now() + timedelta(hours=24)
            sess.add(db_acc)
            sess.commit()
            account.credits_remaining = db_acc.credits_remaining

    # ------------------------------------------------------------------
    # Real HTTP & Parsing Helpers
    # ------------------------------------------------------------------
    def _build_auth_headers(self, cookies: dict[str, str]) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Origin": self.config.muse.base_url.rstrip("/"),
            "Referer": f"{self.config.muse.base_url.rstrip('/')}/",
        }
        if "access_token" in cookies:
            headers["Authorization"] = f"Bearer {cookies['access_token']}"
        return headers

    def _parse_real_quota_response(self, data: dict[str, Any]) -> QuotaInfo:
        remaining = int(data.get("credits_remaining") or data.get("credits") or 0)
        limit = int(
            data.get("credits_limit")
            or data.get("max_credits")
            or self.config.muse.default_credits_per_account
        )
        reset_raw = data.get("quota_reset_at") or data.get("reset_at")
        reset_dt: datetime | None = None
        if isinstance(reset_raw, str) and reset_raw:
            try:
                reset_dt = ensure_utc(datetime.fromisoformat(reset_raw.replace("Z", "+00:00")))
            except ValueError:
                reset_dt = None
        return QuotaInfo(credits_remaining=remaining, credits_limit=limit, quota_reset_at=reset_dt)

    @staticmethod
    def _safe_json(resp: Any) -> dict[str, Any] | str:
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else str(parsed)
        except Exception:
            return getattr(resp, "text", "") or ""

    # ------------------------------------------------------------------
    # Storyboard Frame Generation (Feature [09] - Live & Mock)
    # ------------------------------------------------------------------
    async def generate_storyboard_frame(
        self,
        account: Account,
        prompt: str,
        dest_path: str | Path,
        *,
        title: str = "Storyboard",
        seed: int | None = None,
        reference_images: list[ReferenceAttachmentSpec] | None = None,
        aspect_mode: str | None = None,
        allow_placeholder: bool = True,
    ) -> Path:
        """
        Feature [09]: Generate a static Storyboard preview keyframe image before committing
        video credits, allowing First/Last Keyframe locking.
        """
        await self.vpn.ensure_safe_exit(account=account)
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        references = list(reference_images or [])
        attachment_files = [ref.path for ref in references]
        sb_prompt = compile_muse_image_prompt(
            prompt,
            attachments=references,
            aspect_mode=aspect_mode or self.config.video.aspect_mode or "16:9",
        )

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            self._check_mock_account_auth(account)
            self._render_fallback_storyboard_png(target, prompt, title=title, seed=seed)
            return target

        if self.config.muse.prefer_pure_noise_protocol and account.id is not None:
            cookies = self.auth.load_session_cookies(account)
            if cookies.get("hatch_sess"):
                try:
                    proxy_url = self.vpn.resolve_account_proxy_url(account)
                    res = await self.noise_pool.execute_on_account(
                        account.id,
                        cookies,
                        proxy_url,
                        sb_prompt,
                        expect="image",
                        timeout_sec=110.0,
                        **({"reference_files": attachment_files} if attachment_files else {}),
                    )
                    raw_img = res.get("data") or b""
                    if raw_img:
                        arr = np.frombuffer(raw_img, dtype=np.uint8)
                        decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                        if decoded is not None:
                            target.write_bytes(cv2.imencode(".png", decoded)[1].tobytes())
                            return target
                except ConfidentialVmUnsupportedError:
                    pass
                except (MuseAuthError, MuseQuotaError, MusePolicyError, KillSwitchError):
                    raise
                except Exception as exc:
                    logger.warning("Noise storyboard generation fell back to browser on %s: %s", account.email, exc)

        from patchright.async_api import async_playwright

        profile_dir = self.auth.ensure_account_profile_dir(account)
        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=True,
        )
        base_url = self.config.muse.base_url.rstrip("/")
        async with self._patchright_sem, self.auth.get_profile_lock(account.id):
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(**ctx_opts)
                try:
                    await self._inject_stored_cookies_if_missing(context, account, base_url)
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=60000)
                    composer = await self._ensure_live_composer_ready(context, page, account)

                    if attachment_files:
                        file_input = page.locator("input[type='file']").first
                        if await file_input.count() == 0:
                            raise MuseTransientError("Không tìm thấy ô đính kèm ảnh trên Muse.ai")
                        await file_input.set_input_files(attachment_files)
                        await page.wait_for_timeout(3000)

                    img_sel = (
                        '[data-testid*="image" i] img, '
                        '[data-testid*="attachment" i] img, '
                        'main img[src^="blob:"], '
                        'main img[src^="https://"]'
                    )
                    prev_imgs = await page.locator(img_sel).count()
                    original_sources = await page.locator(img_sel).evaluate_all(
                        "images => images.map(img => img.currentSrc || img.src)"
                    )

                    await composer.click()
                    await composer.fill(sb_prompt + " Return the generated image, not an explanation.")
                    await page.wait_for_timeout(350)
                    await page.keyboard.press("Enter")

                    for _ in range(36):
                        await page.wait_for_timeout(2000)
                        cur_imgs = await page.locator(img_sel).count()
                        if cur_imgs > prev_imgs:
                            await page.wait_for_timeout(1000)
                            b64_img = await page.evaluate(
                                """async ({sel, original}) => {
                                    const imgs = Array.from(document.querySelectorAll(sel))
                                        .filter(i => (i.naturalWidth || i.width || 0) >= 256
                                            && !original.includes(i.currentSrc || i.src));
                                    const img = imgs[imgs.length - 1];
                                    if (!img) return null;
                                    const s = img.currentSrc || img.src;
                                    if (!s) return null;
                                    const r = await fetch(s);
                                    if (!r.ok) return null;
                                    const buf = await r.arrayBuffer();
                                    const bytes = new Uint8Array(buf);
                                    if (bytes.length < 4000) return null;
                                    const chunkSize = 0x8000;
                                    const parts = [];
                                    for (let i = 0; i < bytes.length; i += chunkSize) {
                                        parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize)));
                                    }
                                    return btoa(parts.join(''));
                                }""",
                                {"sel": img_sel, "original": original_sources},
                            )
                            if b64_img:
                                raw_img = base64.b64decode(b64_img)
                                arr = np.frombuffer(raw_img, dtype=np.uint8)
                                decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                                if decoded is not None:
                                    target.write_bytes(cv2.imencode(".png", decoded)[1].tobytes())
                                    return target
                                if allow_placeholder:
                                    target.write_bytes(raw_img)
                                    return target
                except (MuseAuthError, MuseCaptchaError, MuseQuotaError, MusePolicyError, KillSwitchError):
                    raise
                except Exception as exc:
                    logger.warning("Live storyboard fallback canvas used on %s: %s", account.email, exc)
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass

        if not allow_placeholder:
            raise MuseTransientError("Muse chưa trả ảnh phân cảnh. Bấm Chạy tiếp để thử lại từ cảnh này.")
        self._render_fallback_storyboard_png(target, prompt, title=title, seed=seed)
        return target

    def _render_fallback_storyboard_png(
        self,
        target: Path,
        prompt: str,
        *,
        title: str = "Storyboard",
        seed: int | None = None,
    ) -> None:
        w = min(640, self.config.video.default_width)
        h = min(360, self.config.video.default_height)
        img = np.zeros((h, w, 3), dtype=np.uint8)
        hue_shift = (seed or sum(ord(c) for c in prompt)) % 140
        img[:, :, 0] = 55 + hue_shift
        img[:, :, 1] = 45
        img[:, :, 2] = 170 - (hue_shift // 2)
        cv2.rectangle(img, (16, 16), (w - 16, h - 16), (0, 215, 255), 2)
        cv2.putText(
            img,
            f"[STORYBOARD] {title[:36]}",
            (28, 56),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            img,
            prompt[:58],
            (28, h // 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (220, 250, 255),
            1,
            cv2.LINE_AA,
        )
        if len(prompt) > 58:
            cv2.putText(
                img,
                prompt[58:116],
                (28, h // 2 + 26),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (220, 250, 255),
                1,
                cv2.LINE_AA,
            )
        target.write_bytes(cv2.imencode(".png", img)[1].tobytes())

    # ------------------------------------------------------------------
    # Mock Triggers & Real H.264 MP4 Synthesizer
    # ------------------------------------------------------------------
    def _check_mock_account_auth(self, account: Account) -> None:
        cookies = self.auth.load_session_cookies(account)
        if cookies.get("muse_session") in ("EXPIRED", "UNREFRESHABLE"):
            raise MuseAuthError(
                f"Session expired for {account.email}",
                status_code=401,
                error_code="TOKEN_EXPIRED",
            )

    @staticmethod
    def _evaluate_mock_prompt_triggers(prompt: str) -> None:
        upper = prompt.upper()
        if "[MOCK_POLICY]" in upper:
            raise MusePolicyError(
                "Prompt rejected by Muse content safety filter",
                status_code=422,
                error_code="CONTENT_POLICY_VIOLATION",
            )
        if "[MOCK_QUOTA]" in upper:
            raise MuseQuotaError(
                "Daily generation quota reached on this account",
                status_code=429,
                error_code="DAILY_QUOTA_EXCEEDED",
            )
        if "[MOCK_AUTH]" in upper:
            raise MuseAuthError(
                "Authentication token invalidated",
                status_code=401,
                error_code="UNAUTHORIZED",
            )
        if "[MOCK_CAPTCHA]" in upper:
            raise MuseCaptchaError(
                "Turnstile verification challenge required",
                status_code=403,
                error_code="CAPTCHA_REQUIRED",
            )
        if "[MOCK_TRANSIENT]" in upper:
            raise MuseTransientError(
                "Upstream GPU worker 503 unavailable",
                status_code=503,
                error_code="UPSTREAM_UNAVAILABLE",
            )

    def _resolve_ffmpeg(self) -> str | None:
        if hasattr(self.config, "resolve_executable"):
            hit = self.config.resolve_executable(self.config.video.ffmpeg_bin, "ffmpeg")
            if hit is not None:
                return str(hit)
        configured = self.config.resolve_path(self.config.video.ffmpeg_bin)
        if configured.exists():
            return str(configured)
        return shutil.which("ffmpeg")

    def _synthesize_mock_mp4(self, output_path: Path, title: str, subtitle: str) -> None:
        """
        Generate a crisp, browser-playable H.264 MP4 clip (30 frames @ 24fps) where tail frame #25
        has sharp high-frequency checkerboard/text detail and neighboring tail frames have mild motion
        blur so OpenCV Laplacian sharpness extraction can be tested on realistic frame data.
        """
        width = min(640, self.config.video.default_width)
        height = min(360, self.config.video.default_height)
        fps = self.config.video.default_fps
        total_frames = 30
        sharpest_idx = 25

        frames: list[np.ndarray] = []
        for idx in range(total_frames):
            img = np.zeros((height, width, 3), dtype=np.uint8)
            shift = (idx * 7) % 180
            img[:, :, 0] = (40 + shift) % 255
            img[:, :, 1] = 35
            img[:, :, 2] = (140 - shift // 2) % 255

            for r in range(40, height - 40, 32):
                cv2.line(img, (30, r), (width - 30, r), (220, 220, 240), 1)
            cv2.rectangle(img, (24, 24), (width - 24, height - 24), (0, 230, 180), 2)
            cv2.putText(
                img,
                title[:42],
                (40, height // 2 - 20),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.75,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
            )
            cv2.putText(
                img,
                f"{subtitle[:48]} [f={idx}]",
                (40, height // 2 + 24),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (200, 255, 220),
                1,
                cv2.LINE_AA,
            )

            if idx >= 10 and idx != sharpest_idx:
                img = cv2.GaussianBlur(img, (11, 11), 3.5)
            frames.append(img)

        ffmpeg_exe = self._resolve_ffmpeg()
        if ffmpeg_exe:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            cmd = [
                ffmpeg_exe,
                "-y",
                "-f",
                "rawvideo",
                "-vcodec",
                "rawvideo",
                "-s",
                f"{width}x{height}",
                "-pix_fmt",
                "bgr24",
                "-r",
                str(fps),
                "-i",
                "-",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            assert proc.stdin is not None
            raw_bytes = b"".join(f.tobytes() for f in frames)
            _, stderr_data = proc.communicate(input=raw_bytes, timeout=30)
            if proc.returncode == 0 and output_path.exists():
                return
            logger.warning("FFmpeg H.264 encode fallback triggered: %s", stderr_data.decode(errors="ignore"))

        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(output_path), fourcc, float(fps), (width, height))
        try:
            for f in frames:
                writer.write(f)
        finally:
            writer.release()
