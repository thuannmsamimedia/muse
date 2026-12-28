from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from curl_cffi.requests import AsyncSession

from core.config import StudioConfig
from core.crypto import CryptoManager
from core.database import Account, Database, utc_now
from core.vpn_manager import VpnManager
from muse.errors import (
    MuseAuthError,
)

logger = logging.getLogger("muse_studio.auth")



@dataclass
class SessionCredentials:
    cookies: dict[str, str]
    refresh_token: str | None = None
    access_token: str | None = None
    cookies_exp: dict[str, int] | None = None


ONE_TAP_COOKIE = "__Host-hatch_one_tap"
DEVICE_COOKIE = "hatch_native_auth_device"
SESS_RENEW_THRESHOLD_SEC = 15 * 86400
ONETAP_RENEW_THRESHOLD_SEC = 30 * 86400
EPHEMERAL_AUTH_COOKIES = frozenset({
    "hatch_native_auth_csrf",
    "hatch_native_auth_state",
    "hatch_native_auth_temp",
    "hatch_native_auth_save_login",
    "hatch_native_auth_provider_sso",
    "hatch_native_auth_provider_disclosure",
    "hatch_native_auth_provider_completion",
    "oauth_csrf_token",
    "hatch_post_login_oauth_url",
})


class MuseAuthManager:
    """Manual browser login plus silent refresh of the session the user created."""

    AUTH_COOKIE_KEYS = (
        "hatch_sess",
        "__Host-hatch_one_tap",
        "hatch_gw",
        "hatch_vml",
        "abra_sess",
        "ecto_1_sess",
        "c_user",
        "xs",
        "muse_session",
        "access_token",
        "session_token",
        "__Secure-next-auth.session-token",
    )

    # Cookies muse.ai only issues after a successful login
    SESSION_COOKIE_KEYS = ("hatch_sess", "abra_sess", "ecto_1_sess", "muse_session")

    def __init__(
        self,
        config: StudioConfig,
        db: Database,
        crypto: CryptoManager,
        vpn: VpnManager,
    ) -> None:
        self.config = config
        self.db = db
        self.crypto = crypto
        self.vpn = vpn
        self._profile_locks: dict[int, asyncio.Lock] = {}

    def get_profile_lock(self, account_id: int | None) -> asyncio.Lock:
        """Serialize Chromium persistent-profile launches per account to avoid SingletonLock collisions."""
        key = int(account_id or 0)
        lock = self._profile_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._profile_locks[key] = lock
        return lock

    def ensure_account_profile_dir(self, account: Account) -> Path:
        acc_id = account.id or 0
        default_rel = f"storage/profiles/acc_{acc_id}"
        if account.profile_dir:
            raw_p = Path(account.profile_dir)
            if not raw_p.is_absolute():
                p = self.config.resolve_path(account.profile_dir)
            elif raw_p.exists():
                p = raw_p
            else:
                p = self.config.profiles_dir / f"acc_{acc_id}"
        else:
            p = self.config.profiles_dir / f"acc_{acc_id}"
        p.mkdir(parents=True, exist_ok=True)
        if not account.profile_dir and account.id is not None:
            with self.db.session() as sess:
                db_acc = sess.get(Account, account.id)
                if db_acc is not None:
                    db_acc.profile_dir = default_rel
                    sess.add(db_acc)
                    sess.commit()
                    account.profile_dir = default_rel
        return p

    def load_session_cookies(self, account: Account) -> dict[str, str]:
        if not account.cookies_enc:
            return {}
        raw = self.crypto.decrypt_json(account.cookies_enc)
        if isinstance(raw, dict):
            return {
                str(k): str(v)
                for k, v in raw.items()
                if k and v and str(k) not in EPHEMERAL_AUTH_COOKIES
            }
        if isinstance(raw, list):
            result: dict[str, str] = {}
            for item in raw:
                if isinstance(item, dict) and item.get("name") and item.get("value") is not None:
                    name = str(item["name"])
                    if name not in EPHEMERAL_AUTH_COOKIES:
                        result[name] = str(item["value"])
            return result
        return {}

    @staticmethod
    def load_cookies_exp(account: Account) -> dict[str, int]:
        if not getattr(account, "cookies_exp_json", None):
            return {}
        try:
            import json

            parsed = json.loads(account.cookies_exp_json)
            if isinstance(parsed, dict):
                return {
                    str(k): int(v)
                    for k, v in parsed.items()
                    if isinstance(v, (int, float)) and int(v) > 0 and str(k) not in EPHEMERAL_AUTH_COOKIES
                }
        except Exception:
            pass
        return {}

    @staticmethod
    def needs_one_tap_renewal(
        cookies: dict[str, str],
        cookies_exp: dict[str, int] | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """Ported from czg86389-hub/muse2api: check if __Host-hatch_one_tap should proactively renew hatch_sess."""
        import time

        if not cookies.get(ONE_TAP_COOKIE):
            return False
        ce = cookies_exp or {}
        cur = int(time.time() if now_ts is None else now_ts)
        ot_exp = ce.get(ONE_TAP_COOKIE, 0)
        if ot_exp > 0 and ot_exp <= cur:
            return False
        if not cookies.get("hatch_sess"):
            return True
        sess_exp = ce.get("hatch_sess", 0)
        if sess_exp > 0 and (sess_exp - cur) < SESS_RENEW_THRESHOLD_SEC:
            return True
        dev_exp = ce.get(DEVICE_COOKIE, 0)
        if cookies.get(DEVICE_COOKIE) and dev_exp > 0 and (dev_exp - cur) < SESS_RENEW_THRESHOLD_SEC:
            return True
        if ot_exp > 0 and (ot_exp - cur) < ONETAP_RENEW_THRESHOLD_SEC:
            return True
        return False

    def persist_credentials(self, account: Account, creds: SessionCredentials) -> Account:
        import json

        if account.id is None:
            raise ValueError("Account must be persisted in DB before saving credentials")
        cookies_payload = {
            str(k): str(v)
            for k, v in creds.cookies.items()
            if k and v and str(k) not in EPHEMERAL_AUTH_COOKIES
        }
        if creds.access_token and "access_token" not in cookies_payload:
            cookies_payload["access_token"] = creds.access_token

        with self.db.session() as sess:
            db_acc = sess.get(Account, account.id)
            if db_acc is None:
                raise ValueError(f"Account id={account.id} no longer exists")
            db_acc.cookies_enc = self.crypto.encrypt_json(cookies_payload)
            if creds.cookies_exp is not None:
                merged_exp = self.load_cookies_exp(db_acc)
                for ek, ev in creds.cookies_exp.items():
                    if ev > 0 and ek not in EPHEMERAL_AUTH_COOKIES:
                        merged_exp[str(ek)] = int(ev)
                db_acc.cookies_exp_json = json.dumps(merged_exp)
            if creds.refresh_token is not None:
                db_acc.refresh_token_enc = self.crypto.encrypt(creds.refresh_token)
            if db_acc.status in ("need_relogin", "quarantined", "cooldown"):
                db_acc.status = "ready"
            db_acc.fail_count = 0
            db_acc.last_used_at = utc_now()
            sess.add(db_acc)
            sess.commit()
            sess.refresh(db_acc)
            return db_acc

    @staticmethod
    def _harvest_muse_cookie_jar(
        session: AsyncSession,
        jar: dict[str, str],
        exp_jar: dict[str, int] | None = None,
    ) -> None:
        """Harvest muse.ai cookies directly from curl_cffi's underlying jar without cross-domain CookieConflict."""
        for c in session.cookies.jar:
            dom = (getattr(c, "domain", "") or "").lower()
            if not dom or "muse.ai" in dom:
                if c.value:
                    jar[str(c.name)] = str(c.value)
                    if exp_jar is not None and getattr(c, "expires", None):
                        try:
                            exp_val = int(float(c.expires))
                            if exp_val > 0:
                                exp_jar[str(c.name)] = exp_val
                        except Exception:
                            pass

    # ------------------------------------------------------------------
    # Manual login: open a visible Chrome window, the user signs in themselves
    # ------------------------------------------------------------------
    async def login_manual_assist(
        self,
        account: Account,
        timeout_sec: float = 900.0,
        *,
        force_real_browser: bool = False,
    ) -> SessionCredentials:
        """
        Open a visible browser with the account's own profile. Nothing is typed or clicked for the
        user; once muse.ai issues a session cookie it is encrypted, saved and the window is closed.
        """
        await self.vpn.ensure_safe_exit(account=account, force_real=force_real_browser)
        profile_dir = self.ensure_account_profile_dir(account)

        if self.config.use_mock_muse and not force_real_browser:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            creds = self._make_mock_creds(account.email)
            self.persist_credentials(account, creds)
            logger.info("[Mock] Manual login captured session for %s", account.email)
            return creds

        from patchright.async_api import async_playwright

        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=False,
        )
        base_url = self.config.muse.base_url.rstrip("/")

        async with self.get_profile_lock(account.id):
            async with async_playwright() as p:
                context = await p.chromium.launch_persistent_context(**ctx_opts)
                try:
                    # Drop an old session cookie so an expired login is not mistaken for a new one.
                    for name in self.SESSION_COOKIE_KEYS:
                        await context.clear_cookies(name=name)
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(base_url, wait_until="domcontentloaded", timeout=60000)
                    logger.info("Chrome opened for %s, waiting for the user to log in", account.email)
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + timeout_sec
                    while loop.time() < deadline and context.pages:
                        muse_cookies = await context.cookies(base_url)
                        if any(c.get("name") in self.SESSION_COOKIE_KEYS and c.get("value") for c in muse_cookies):
                            await asyncio.sleep(3.0)  # let the remaining cookies arrive
                            creds = await self._extract_context_credentials(context, context.pages[-1])
                            self.persist_credentials(account, creds)
                            logger.info("Manual login saved for %s", account.email)
                            return creds
                        await asyncio.sleep(1.0)
                    raise MuseAuthError(f"Chưa đăng nhập xong cho {account.email} (hết thời gian hoặc đã đóng cửa sổ)")
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # Silent Token / Session Refresh
    # ------------------------------------------------------------------
    async def refresh_session(self, account: Account) -> SessionCredentials:
        await self.vpn.ensure_safe_exit(account=account)
        refresh_token = (
            self.crypto.decrypt(account.refresh_token_enc) if account.refresh_token_enc else None
        )
        cookies = self.load_session_cookies(account)
        if not refresh_token and not cookies:
            raise MuseAuthError(
                f"Account {account.email} has neither refresh_token nor cookies to refresh",
                status_code=401,
            )

        if self.config.use_mock_muse:
            await asyncio.sleep(self.config.muse.mock_delay_sec)
            if refresh_token == "EXPIRED_REFRESH" or cookies.get("muse_session") == "UNREFRESHABLE":
                raise MuseAuthError(
                    f"Refresh token expired for {account.email}",
                    status_code=401,
                )
            creds = self._make_mock_creds(account.email)
            self.persist_credentials(account, creds)
            logger.info("[Mock] Silent session refresh succeeded for %s", account.email)
            return creds

        # === REAL MUSE TWO-TIER KEEPALIVE (48h hatch_vml + 30d/90d One-Tap Passwordless Renewal) ===
        proxy_url = self.vpn.resolve_account_proxy_url(account)
        base_url = self.config.muse.base_url.rstrip("/")
        cookies_exp = self.load_cookies_exp(account)
        one_tap_attempted = False

        if self.needs_one_tap_renewal(cookies, cookies_exp):
            one_tap_attempted = True
            try:
                cookies, cookies_exp = await self._renew_one_tap_http(
                    base_url=base_url,
                    cookies=cookies,
                    cookies_exp=cookies_exp,
                    proxy_url=proxy_url,
                )
                logger.info("[One-Tap Renewal] Đã gia hạn ngầm hatch_sess (+30 ngày) cho %s", account.email)
            except Exception as ot_exc:
                logger.debug("Pre-emptive One-Tap renewal skipped for %s: %s", account.email, ot_exc)

        session_url = f"{base_url}/api/session"
        try:
            async with AsyncSession(
                impersonate="chrome",
                proxy=proxy_url,
                timeout=self.config.muse.request_timeout_sec,
            ) as session:
                hdrs = {
                    "Accept": "application/json",
                    "Origin": base_url,
                    "Referer": f"{base_url}/thread/new",
                    "Cookie": "; ".join(
                        f"{k}={v}" for k, v in cookies.items() if v and k not in EPHEMERAL_AUTH_COOKIES
                    ),
                }
                resp = await session.get(session_url, headers=hdrs)

                # Passive 401 self-heal via __Host-hatch_one_tap without needing OTP!
                if resp.status_code == 401 and not one_tap_attempted and cookies.get(ONE_TAP_COOKIE):
                    one_tap_attempted = True
                    try:
                        cookies, cookies_exp = await self._renew_one_tap_http(
                            base_url=base_url,
                            cookies=cookies,
                            cookies_exp=cookies_exp,
                            proxy_url=proxy_url,
                        )
                        hdrs["Cookie"] = "; ".join(
                            f"{k}={v}" for k, v in cookies.items() if v and k not in EPHEMERAL_AUTH_COOKIES
                        )
                        resp = await session.get(session_url, headers=hdrs)
                        logger.info("[One-Tap 401 Self-Heal] Khôi phục hatch_sess không cần OTP cho %s", account.email)
                    except Exception as heal_exc:
                        logger.warning("One-Tap 401 self-heal failed for %s: %s", account.email, heal_exc)

                if resp.status_code == 200:
                    body = self._safe_json(resp)
                    merged_cookies = dict(cookies)
                    raw_jar: dict[str, str] = {}
                    self._harvest_muse_cookie_jar(session, raw_jar, cookies_exp)
                    for k, v in raw_jar.items():
                        if v and k not in EPHEMERAL_AUTH_COOKIES:
                            merged_cookies[k] = v
                    has_auth_cookie = any(k in merged_cookies for k in self.AUTH_COOKIE_KEYS)
                    explicitly_logged_out = isinstance(body, dict) and (
                        body.get("authenticated") is False
                        or body.get("error") == "unauthorized"
                        or str(body.get("status") or "").lower() in ("unauthenticated", "unauthorized", "logged_out")
                    )
                    if has_auth_cookie and not explicitly_logged_out:
                        # Best-effort VM wake so hatch_vml (+48h) stays rotated & workspace stays warm
                        vm_id = body.get("vm_id") if isinstance(body, dict) else None
                        if vm_id and str(body.get("vm_state") or "").upper() != "DISABLED":
                            try:
                                hdrs["Cookie"] = "; ".join(
                                    f"{k}={v}" for k, v in merged_cookies.items() if v
                                )
                                await session.post(
                                    f"{base_url}/api/hatch/vm/wake",
                                    headers={**hdrs, "Content-Type": "application/json"},
                                    json={"vm_id": vm_id, "retry_count": 0, "connect_attempt_id": str(uuid.uuid4())},
                                    timeout=12,
                                )
                                raw_wake: dict[str, str] = {}
                                self._harvest_muse_cookie_jar(session, raw_wake, cookies_exp)
                                for k, v in raw_wake.items():
                                    if v and k not in EPHEMERAL_AUTH_COOKIES:
                                        merged_cookies[k] = v
                            except Exception:
                                pass
                        creds = SessionCredentials(
                            cookies=merged_cookies,
                            refresh_token=refresh_token,
                            access_token=merged_cookies.get("access_token"),
                            cookies_exp=cookies_exp,
                        )
                        self.persist_credentials(account, creds)
                        logger.info("Live Muse /api/session (+48h hatch_vml) verified & refreshed for %s", account.email)
                        return creds
        except Exception as exc:
            logger.debug("Fast /api/session refresh probe fell back to browser check for %s: %s", account.email, exc)

        # Fallback: check whether the account's browser profile still holds a live session
        from patchright.async_api import async_playwright

        profile_dir = self.ensure_account_profile_dir(account)
        ctx_opts = self.vpn.build_patchright_context_options(
            profile_dir=profile_dir,
            account=account,
            headless=True,
        )
        async with self.get_profile_lock(account.id):
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(**ctx_opts)
                try:
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=45000)
                    await asyncio.sleep(3.0)

                    composer = page.locator(
                        "textarea[aria-label='Message']:visible, textarea[placeholder*='Message' i]:visible"
                    )
                    if await composer.count() > 0:
                        creds = await self._extract_context_credentials(context, page)
                        if any(k in creds.cookies for k in self.AUTH_COOKIE_KEYS):
                            self.persist_credentials(account, creds)
                            logger.info("Browser profile session refreshed for %s", account.email)
                            return creds
                finally:
                    try:
                        await context.close()
                    except Exception:
                        pass

        raise MuseAuthError(
            f"Phiên đăng nhập Muse của {account.email} đã hết hạn và cần đăng nhập lại",
            status_code=401,
        )

    # ------------------------------------------------------------------
    # Internal Helpers
    # ------------------------------------------------------------------
    def _make_mock_creds(self, email: str) -> SessionCredentials:
        tok = uuid.uuid4().hex[:16]
        return SessionCredentials(
            cookies={"muse_session": f"mock_sess_{tok}", "muse_user": email},
            refresh_token=f"mock_rt_{tok}",
            access_token=f"mock_at_{tok}",
        )

    @staticmethod
    def _safe_json(resp: Any) -> dict[str, Any] | str:
        try:
            data = resp.json()
            return data if isinstance(data, dict) else str(data)
        except Exception:
            return getattr(resp, "text", "") or ""

    async def _renew_one_tap_http(
        self,
        *,
        base_url: str,
        cookies: dict[str, str],
        cookies_exp: dict[str, int],
        proxy_url: str,
    ) -> tuple[dict[str, str], dict[str, int]]:
        """
        Ported from czg86389-hub/muse2api `_renew_one_tap_with_proxy`:
        Silently renews `hatch_sess` (+30d) and `__Host-hatch_one_tap` (+90d) via Muse's native
        `/api/auth/native/{restart,saved-accounts,one-tap-login}` protocol over Singapore SOCKS5h.
        """
        import json
        import time

        if not cookies.get(ONE_TAP_COOKIE):
            raise MuseAuthError("Tài khoản chưa có cookie __Host-hatch_one_tap")

        flow_jar = {
            k: v
            for k, v in cookies.items()
            if v and k not in ("hatch_sess", "hatch_vml") and k not in EPHEMERAL_AUTH_COOKIES
        }
        flow_exp = {k: v for k, v in cookies_exp.items() if k in flow_jar}
        base_hdrs = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "Origin": base_url,
            "Referer": f"{base_url}/login",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }

        async with AsyncSession(impersonate="chrome", proxy=proxy_url, timeout=25) as s:
            async def _post_native(ep: str, payload: dict[str, Any], csrf: str | None = None) -> Any:
                h = dict(base_hdrs)
                if csrf:
                    h["X-Hatch-CSRF-Token"] = csrf
                h["Cookie"] = "; ".join(f"{k}={v}" for k, v in flow_jar.items() if v)
                r = await s.post(
                    f"{base_url}/api/auth/native/{ep}",
                    headers=h,
                    data=json.dumps(payload),
                    allow_redirects=False,
                )
                self._harvest_muse_cookie_jar(s, flow_jar, flow_exp)
                return r

            r_res = await _post_native("restart", {})
            if r_res.status_code not in (200, 201):
                raise MuseAuthError(f"One-Tap /restart HTTP {r_res.status_code}", status_code=r_res.status_code)
            j_res = self._safe_json(r_res)
            csrf_tok = j_res.get("csrf_token") if isinstance(j_res, dict) else None
            if not isinstance(csrf_tok, str) or not csrf_tok:
                raise MuseAuthError("One-Tap /restart không trả về csrf_token")

            saved_accs = j_res.get("saved_accounts") if isinstance(j_res, dict) else None
            if not isinstance(saved_accs, list) or not saved_accs:
                r_sav = await _post_native("saved-accounts", {}, csrf=csrf_tok)
                j_sav = self._safe_json(r_sav)
                saved_accs = j_sav.get("saved_accounts") if isinstance(j_sav, dict) else None

            cand = next(
                (
                    it
                    for it in (saved_accs or [])
                    if isinstance(it, dict)
                    and isinstance(it.get("saved_account_id"), str)
                    and it["saved_account_id"]
                    and it.get("one_tap_available", True) is not False
                ),
                None,
            )
            if not cand:
                raise MuseAuthError("Thẻ One-Tap không khả dụng trên tài khoản này")

            r_log = await _post_native(
                "one-tap-login",
                {"saved_account_id": cand["saved_account_id"], "security_key_related_origins": False},
                csrf=csrf_tok,
            )
            if r_log.status_code not in (200, 201, 302, 303) or not flow_jar.get("hatch_sess"):
                raise MuseAuthError(f"One-Tap login thất bại (HTTP {r_log.status_code})")

            now_ts = int(time.time())
            flow_exp["hatch_sess"] = now_ts + 30 * 86400
            if flow_jar.get(ONE_TAP_COOKIE):
                flow_exp[ONE_TAP_COOKIE] = now_ts + 90 * 86400

            merged_ck = {
                **{k: v for k, v in cookies.items() if k not in EPHEMERAL_AUTH_COOKIES},
                **{k: v for k, v in flow_jar.items() if v and k not in EPHEMERAL_AUTH_COOKIES},
            }
            merged_ce = {
                **{k: v for k, v in cookies_exp.items() if k not in EPHEMERAL_AUTH_COOKIES},
                **{k: v for k, v in flow_exp.items() if v > 0 and k not in EPHEMERAL_AUTH_COOKIES},
            }
            return merged_ck, merged_ce

    async def _extract_context_credentials(self, context: Any, page: Any) -> SessionCredentials:
        raw_cookies = await context.cookies()
        cookies_map: dict[str, str] = {}
        cookies_exp: dict[str, int] = {}
        for c in raw_cookies:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            name = str(c["name"])
            if name in EPHEMERAL_AUTH_COOKIES:
                continue
            cookies_map[name] = str(c.get("value") or "")
            try:
                exp = int(float(c.get("expires") or 0))
                if exp > 0:
                    cookies_exp[name] = exp
            except (TypeError, ValueError):
                pass
        access_tok: str | None = None
        refresh_tok: str | None = None
        try:
            storage_tokens = await page.evaluate(
                """() => ({
                    access: window.localStorage.getItem('access_token') || window.localStorage.getItem('token'),
                    refresh: window.localStorage.getItem('refresh_token')
                })"""
            )
            if isinstance(storage_tokens, dict):
                access_tok = storage_tokens.get("access") or None
                refresh_tok = storage_tokens.get("refresh") or None
        except Exception:
            pass
        return SessionCredentials(
            cookies=cookies_map,
            refresh_token=refresh_tok,
            access_token=access_tok,
            cookies_exp=cookies_exp,
        )
