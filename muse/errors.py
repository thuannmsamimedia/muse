from __future__ import annotations

from datetime import datetime
from typing import Any

from core.vpn_manager import KillSwitchError


class MuseError(Exception):
    """Base exception for all Muse platform errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload


class MuseQuotaError(MuseError):
    """Account out of credits, daily generation cap reached, HTTP 402 or quota-429."""

    def __init__(
        self,
        message: str,
        *,
        reset_at: datetime | None = None,
        status_code: int | None = None,
        error_code: str | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message, status_code=status_code, error_code=error_code, payload=payload)
        self.reset_at = reset_at


class MusePolicyError(MuseError):
    """Prompt or reference image rejected by content moderation / NSFW policy. MUST NOT failover."""


class MuseAuthError(MuseError):
    """Session expired, invalid token/cookie, HTTP 401/403 authentication failure."""


class MuseCaptchaError(MuseError):
    """Interactive human verification challenge detected; requires Manual Assist or challenge hook."""


class MuseTransientError(MuseError):
    """Temporary upstream 5xx, gateway timeout, or transient network interruption."""


class MuseOutputError(MuseError):
    """The current job did not return a verifiable video. Do not submit it again automatically."""


_POLICY_KEYWORDS = (
    "policy",
    "nsfw",
    "moderation",
    "safety",
    "prohibited",
    "violat",
    "inappropriate",
    "sensitive_content",
    "content_blocked",
)

_CAPTCHA_KEYWORDS = (
    "captcha",
    "turnstile",
    "hcaptcha",
    "arkose",
    "human_verification",
    "challenge_required",
    "bot_check",
)

_QUOTA_KEYWORDS = (
    "quota",
    "credit",
    "insufficient_balance",
    "out_of_credits",
    "daily_limit",
    "rate_limit",
    "limit_exceeded",
    "payment_required",
)

_AUTH_KEYWORDS = (
    "unauthorized",
    "unauthenticated",
    "token_expired",
    "invalid_token",
    "session_expired",
    "login_required",
    "invalid_cookie",
)


def _extract_error_text_and_code(body: dict[str, Any] | str | None) -> tuple[str, str]:
    if body is None:
        return "", ""
    if isinstance(body, str):
        return body, ""
    if isinstance(body, dict):
        err_obj = body.get("error")
        code = str(
            body.get("error_code")
            or body.get("code")
            or (err_obj.get("code") if isinstance(err_obj, dict) else "")
            or ""
        )
        msg_parts = [
            str(body.get("message") or ""),
            str(body.get("detail") or ""),
            str(err_obj.get("message") if isinstance(err_obj, dict) else (err_obj or "")),
            code,
        ]
        return " ".join(p for p in msg_parts if p).strip(), code
    return str(body), ""


def classify_muse_response(
    status_code: int,
    body: dict[str, Any] | str | None = None,
) -> None:
    """
    Inspect HTTP status code and response payload and raise one of the 5 canonical Muse errors.
    Does nothing if 200 <= status_code < 300 and body does not report an application-level error.
    """
    text, err_code = _extract_error_text_and_code(body)
    haystack = f"{err_code} {text}".lower()

    # Check application-level error envelope even on HTTP 200 if explicit error code is set
    has_app_error = False
    if isinstance(body, dict):
        if body.get("ok") is False or body.get("success") is False:
            has_app_error = True
        elif body.get("error") or body.get("error_code"):
            has_app_error = True

    if 200 <= status_code < 300 and not has_app_error:
        return

    summary = text or f"Muse HTTP {status_code}"

    # 1. Captcha / verification challenge takes precedence over generic 403/429
    if any(k in haystack for k in _CAPTCHA_KEYWORDS):
        raise MuseCaptchaError(summary, status_code=status_code, error_code=err_code, payload=body)

    # 2. Content Policy / NSFW rejection (CRITICAL: never rotate across accounts!)
    if status_code == 451 or any(k in haystack for k in _POLICY_KEYWORDS):
        raise MusePolicyError(summary, status_code=status_code, error_code=err_code, payload=body)

    # 3. Quota / Credits / 402 / 429
    if status_code in (402, 429) or any(k in haystack for k in _QUOTA_KEYWORDS):
        raise MuseQuotaError(summary, status_code=status_code, error_code=err_code, payload=body)

    # 4. Authentication / Session expiry (401 / 403)
    if status_code in (401, 403) or any(k in haystack for k in _AUTH_KEYWORDS):
        raise MuseAuthError(summary, status_code=status_code, error_code=err_code, payload=body)

    # 5. Server 5xx / 408 timeout -> Transient
    if status_code >= 500 or status_code == 408:
        raise MuseTransientError(summary, status_code=status_code, error_code=err_code, payload=body)

    # Fallback for other 4xx without policy keywords: treat as transient or auth based on status
    raise MuseTransientError(summary, status_code=status_code, error_code=err_code, payload=body)


def classify_transport_exception(exc: BaseException) -> BaseException:
    """
    Normalize low-level curl_cffi / network exceptions into MuseTransientError,
    while NEVER masking KillSwitchError or existing MuseError subclasses.
    """
    if isinstance(exc, (MuseError, KillSwitchError, asyncio.CancelledError)):
        return exc
    return MuseTransientError(f"Transport error ({type(exc).__name__}): {exc}")


import asyncio  # noqa: E402
