"""Browser-free Pure-Protocol Muse Hatch Engine (`Noise_XX_25519_AESGCM_SHA256`).

Adapted & hardened from open-source `muse2api` pure-protocol transport + `czg86389-hub/muse2api`
7 MiB inline image budget allocator & quota/refusal classifiers:
  - Uses `curl_cffi` (`impersonate="chrome"`) for BOTH HTTP bootstrap (`/api/session`, `/api/hatch/vm/wake`,
    `/api/hatch/token`) AND binary WebSocket (`wss://hatch.metaaivm.com/v1/noise`) strictly over our
    isolated Singapore `socks5h://` tunnel (zero direct IP leak, zero Chromium RAM overhead).
  - Pools warm Noise sessions per account (`HatchNoisePool`) with 30s `/api/ping` heartbeats.
  - Supports up to 10 `multi-ref` reference attachments (`@Image1..@Image10`), automatic WebP/oversized
    image transcoding within Muse's 7 MiB inline budget, `/fs/write` file_ref uploads, and `/fs/read`
    1 MiB chunked binary extraction of generated 1280x720 / 720x1280 `.mp4` and `.png` outputs.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import mimetypes
from pathlib import Path
import posixpath
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlencode
import uuid

import cv2
from curl_cffi import CurlWsFlag
from curl_cffi.requests import AsyncSession
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import numpy as np

from muse import hatch_proto as pb
from muse.errors import (
    MuseAuthError,
    MuseError,
    MuseOutputError,
    MusePolicyError,
    MuseQuotaError,
    MuseTransientError,
)

logger = logging.getLogger("muse_studio.noise")

PROTOCOL_NAME = b"Noise_XX_25519_AESGCM_SHA256"
MAX_PLAINTEXT_FRAME = 65489
MAX_REFERENCE_IMAGES = 10
MUSE_IMAGE_INLINE_BUDGET_BYTES = 7 * 1024 * 1024
FILE_REF_DEFAULT_BYTES = 10 * 1024 * 1024
FILE_REF_VIDEO_FALLBACK_BYTES = 60 * 1024 * 1024

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)

# Ephemeral 10-minute native auth handshake cookies (from czg86389-hub/muse2api store.py)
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

# Battle-tested quota / region / busy / progress regexes from czg86389-hub/muse2api
WEEKLY_QUOTA_RE = re.compile(
    r"(?:过去|最近|近|滚动)?\s*7\s*天|一周|本周|每周|"
    r"(?:past|last|rolling)\s*7\s*days?|\b7[\s-]*days?\b|\bweekly\b",
    re.I,
)
QUOTA_EXHAUSTED_RE = re.compile(
    r"额度已达|达(?:到)?[^。！？!?\n]{0,16}上限|额度[^。！？!?\n]{0,12}(?:耗尽|用完|用尽|上限|已满|不足)|"
    r"budget_exhausted|limit\s*(?:reached|exceeded|已用完|用完)|"
    r"quota\s*(?:exhausted|exceeded|reached)|"
    r"out\s*of\s*(?:credits?|quota)|\btoken limit (?:reached|exceeded)\b|"
    r"(?:reached|exceeded|hit)\s+(?:your|the)\b[^.\n]{0,48}\b(?:limit|quota|cap)\b|"
    r"\b(?:video|daily|weekly|usage|generation|media)\s+limit\b[^.\n]{0,32}\b(?:reached|exceeded|exhausted)\b|"
    r"try again tomorrow",
    re.I,
)
REGION_RESTRICTED_RE = re.compile(
    r"\b(?:country|region)\b[^.\n]{0,48}\b(?:not\s+(?:supported|available)|unavailable|unsupported|restricted)\b|"
    r"\b(?:not\s+(?:supported|available)|unavailable)\s+in\s+(?:your\s+|this\s+)?(?:country|region)\b|"
    r"地区(?:不支持|受限|限制)",
    re.I,
)
POLICY_REFUSAL_RE = re.compile(
    r"violates?\s+our\s+(?:content\s+)?(?:policy|guidelines|terms)|"
    r"against\s+our\s+(?:content\s+)?(?:policy|guidelines|safety)|"
    r"(?:can['’]?t|cannot|unable\s+to)\s+(?:generate|create|produce)\s+(?:that|this|a|explicit|nsfw)?\s*(?:video|image|content)[^.\n]{0,60}(?:policy|safety|explicit|harmful|violent|guidelines)?|"
    r"blocked\s+by\s+safety",
    re.I,
)
SERVICE_BUSY_RE = re.compile(
    r"\b(?:service|server|system|backend)\s+is\s+(?:currently\s+)?(?:busy|overloaded|unavailable)\b|"
    r"\b503\b|temporarily\s+unavailable|high\s+demand",
    re.I,
)


class ConfidentialVmUnsupportedError(MuseTransientError):
    """Raised when an account's VM requires Confidential-VM browser attestation, signalling CDP/Patchright fallback."""


def clean_auth_cookies(cookies: dict[str, str] | None) -> dict[str, str]:
    return {
        str(k): str(v)
        for k, v in (cookies or {}).items()
        if k and v and str(k) not in EPHEMERAL_AUTH_COOKIES
    }


def sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    return None


def allocate_inline_budgets(sizes: list[int], total_budget: int = MUSE_IMAGE_INLINE_BUDGET_BYTES) -> list[int]:
    """Fair-share 7 MiB inline image budget allocator (ported from czg86389-hub/muse2api)."""
    if not sizes:
        return []
    budgets = [0] * len(sizes)
    ordered = sorted(((idx, max(0, int(sz))) for idx, sz in enumerate(sizes)), key=lambda item: item[1])
    remaining = max(0, int(total_budget))
    count = len(ordered)
    for pos, (idx, sz) in enumerate(ordered):
        share = remaining // (count - pos)
        if sz <= share:
            budgets[idx] = sz
            remaining -= sz
        else:
            for tail_idx, _ in ordered[pos:]:
                budgets[tail_idx] = share
            break
    return budgets


def prepare_reference_attachments(file_paths: list[str | Path]) -> list[tuple[bytes, str, str]]:
    """
    Read up to 10 reference images/videos, automatically transcoding WebP or oversized images
    to high-quality JPEG within Muse's 7 MiB total inline image budget so Muse never rejects attachments.
    """
    selected = [Path(p) for p in file_paths if Path(p).is_file()][:MAX_REFERENCE_IMAGES]
    if not selected:
        return []

    raw_entries: list[tuple[Path, bytes, str]] = []
    img_indices: list[int] = []
    img_sizes: list[int] = []

    for idx, p in enumerate(selected):
        data = p.read_bytes()
        mime = sniff_mime(data) or mimetypes.guess_type(p.name)[0] or "image/png"
        raw_entries.append((p, data, mime))
        if mime.startswith("image/"):
            img_indices.append(idx)
            img_sizes.append(len(data))

    img_budgets = allocate_inline_budgets(img_sizes, MUSE_IMAGE_INLINE_BUDGET_BYTES)
    budget_by_entry = {entry_idx: img_budgets[pos] for pos, entry_idx in enumerate(img_indices)}

    prepared: list[tuple[bytes, str, str]] = []
    for idx, (p, data, mime) in enumerate(raw_entries):
        if mime.startswith("image/"):
            max_bytes = budget_by_entry.get(idx, MUSE_IMAGE_INLINE_BUDGET_BYTES)
            # Muse web/daemon rejects oversized WebP inline; transcode WebP or >budget images to crisp JPEG
            if mime == "image/webp" or len(data) > max_bytes:
                compressed = _compress_image_cv2(data, max_bytes)
                if compressed is not None:
                    data = compressed
                    mime = "image/jpeg"
        ext = mimetypes.guess_extension(mime) or p.suffix.lower() or ".jpg"
        if ext == ".jpe":
            ext = ".jpg"
        prepared.append((data, mime, f"reference-{idx + 1}{ext}"))
    return prepared


def _compress_image_cv2(data: bytes, max_bytes: int) -> bytes | None:
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None
    best: bytes | None = None
    for max_side, quality in ((3072, 92), (2560, 88), (2048, 85), (1600, 82), (1280, 78), (960, 72)):
        h, w = img.shape[:2]
        if max(h, w) > max_side:
            scale = max_side / float(max(h, w))
            resized = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        else:
            resized = img
        ok, enc = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            continue
        cand = enc.tobytes()
        if best is None or len(cand) < len(best):
            best = cand
        if len(cand) <= max_bytes:
            return cand
    return best


# ----------------------------------------------------------------------
# Noise_XX_25519_AESGCM_SHA256 Cryptographic Primitives
# ----------------------------------------------------------------------
def _sha256(value: bytes) -> bytes:
    return hashlib.sha256(value).digest()


def _hkdf(chaining_key: bytes, ikm: bytes, outputs: int = 2) -> list[bytes]:
    prk = hmac.new(chaining_key, ikm, hashlib.sha256).digest()
    result: list[bytes] = []
    last = b""
    for index in range(1, outputs + 1):
        last = hmac.new(prk, last + bytes([index]), hashlib.sha256).digest()
        result.append(last)
    return result


def _dh(private: X25519PrivateKey, public_bytes: bytes) -> bytes:
    shared = private.exchange(X25519PublicKey.from_public_bytes(public_bytes))
    if shared == b"\x00" * 32:
        raise ValueError("Invalid all-zero X25519 DH output")
    return shared


class _NoiseCipher:
    def __init__(self, key: bytes | None = None) -> None:
        self.key = key
        self.n = 0

    def enc(self, ad: bytes, plain: bytes) -> bytes:
        if self.key is None:
            return plain
        nonce = b"\x00" * 4 + self.n.to_bytes(8, "big")
        self.n += 1
        return AESGCM(self.key).encrypt(nonce, plain, ad)

    def dec(self, ad: bytes, cipher: bytes) -> bytes:
        if self.key is None:
            return cipher
        nonce = b"\x00" * 4 + self.n.to_bytes(8, "big")
        self.n += 1
        return AESGCM(self.key).decrypt(nonce, cipher, ad)


class _NoiseSymmetric:
    def __init__(self) -> None:
        self.ck = PROTOCOL_NAME.ljust(32, b"\x00")
        self.h = self.ck
        self.c = _NoiseCipher()
        self.mix_hash(b"")

    def mix_hash(self, value: bytes) -> None:
        self.h = _sha256(self.h + value)

    def mix_key(self, value: bytes) -> None:
        self.ck, key = _hkdf(self.ck, value, 2)
        self.c = _NoiseCipher(key)

    def encrypt_hash(self, plain: bytes) -> bytes:
        cipher = self.c.enc(self.h, plain)
        self.mix_hash(cipher)
        return cipher

    def decrypt_hash(self, cipher: bytes) -> bytes:
        plain = self.c.dec(self.h, cipher)
        self.mix_hash(cipher)
        return plain

    def split(self) -> tuple[_NoiseCipher, _NoiseCipher]:
        k1, k2 = _hkdf(self.ck, b"", 2)
        return _NoiseCipher(k1), _NoiseCipher(k2)


class _NoiseXXHandshake:
    def __init__(self) -> None:
        self.s = _NoiseSymmetric()
        self.client_nonce = secrets.token_bytes(32)
        self.e: X25519PrivateKey | None = None
        self.st: X25519PrivateKey | None = None
        self.re: bytes = b""
        self.rs: bytes = b""

    def msg1(self) -> bytes:
        self.e = X25519PrivateKey.generate()
        ephemeral = self.e.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        self.s.mix_hash(ephemeral)
        return ephemeral + self.s.encrypt_hash(b"\x0a\x20" + self.client_nonce)

    def read_msg2(self, message: bytes) -> bytes:
        if len(message) < 96 or self.e is None:
            raise ValueError(f"Short Noise message 2 ({len(message)} bytes)")
        self.re = message[:32]
        self.s.mix_hash(self.re)
        self.s.mix_key(_dh(self.e, self.re))
        self.rs = self.s.decrypt_hash(message[32:80])
        self.s.mix_key(_dh(self.e, self.rs))
        return self.s.decrypt_hash(message[80:])

    def msg3(self, payload: bytes = b"") -> bytes:
        self.st = X25519PrivateKey.generate()
        static = self.st.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        enc_static = self.s.encrypt_hash(static)
        self.s.mix_key(_dh(self.st, self.re))
        return enc_static + self.s.encrypt_hash(payload)

    def split(self) -> tuple[_NoiseCipher, _NoiseCipher]:
        return self.s.split()


class _FrameReassembler:
    def __init__(self) -> None:
        self.parts: dict[int, dict[str, Any]] = {}

    def push(self, frame: pb.NoiseTransportFrame) -> bytes | None:
        total = int(frame.total_chunks or 0)
        idx = int(frame.chunk_index or 0)
        cid = int(frame.chunk_id or 0)
        payload = frame.payload or b""
        if not 1 <= total <= 256 or idx >= total or len(payload) > MAX_PLAINTEXT_FRAME:
            raise ValueError("Invalid NoiseTransportFrame chunk bounds")
        entry = self.parts.setdefault(cid, {"total": total, "chunks": {}})
        if entry["total"] != total:
            raise ValueError("Inconsistent NoiseTransportFrame chunk total")
        entry["chunks"][idx] = payload
        if len(entry["chunks"]) != total:
            return None
        del self.parts[cid]
        return b"".join(entry["chunks"][i] for i in range(total))


@dataclass
class _LogicalResponse:
    status: int | None = None
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytearray = field(default_factory=bytearray)
    ended: bool = False
    reset: dict[str, Any] | None = None

    def json(self) -> Any:
        return json.loads(bytes(self.body))


def _normalize_media_path(path: Any) -> tuple[str, str] | None:
    if not isinstance(path, str) or not path:
        return None
    if path.startswith("sandbox://"):
        remote = path[len("sandbox://") :]
        uri = path
    elif path.startswith("workspace/"):
        remote = path
        uri = "sandbox://" + path
    else:
        return None
    if remote.startswith("workspace/user/"):
        return None
    return uri, remote


def _collect_media_candidates(value: Any, output: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        meta = value.get("metadata")
        if isinstance(meta, str) and meta.strip().startswith("{"):
            try:
                parsed = json.loads(meta)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                value = {**value, "metadata": parsed}
                _collect_media_candidates(parsed, output)

        raw_path = (
            value.get("path")
            or value.get("uri")
            or value.get("image_path")
            or value.get("video_path")
        )
        normalized = _normalize_media_path(raw_path)
        if normalized is None and isinstance(value.get("metadata"), dict):
            m_dict = value["metadata"]
            normalized = _normalize_media_path(m_dict.get("path") or m_dict.get("uri"))
            if normalized is not None:
                value = {
                    **value,
                    "path": normalized[0],
                    "mime": value.get("mime") or value.get("mime_type") or m_dict.get("mime_type"),
                    "mime_type": value.get("mime_type") or m_dict.get("mime_type"),
                    "width": value.get("width") or m_dict.get("width"),
                    "height": value.get("height") or m_dict.get("height"),
                }
        if normalized is not None:
            uri, _ = normalized
            res_copy = dict(value)
            res_copy["path"] = uri
            if not any(item.get("path") == uri for item in output):
                output.append(res_copy)
        for k, child in value.items():
            if k not in ("request", "data_base64"):
                _collect_media_candidates(child, output)
    elif isinstance(value, list):
        for child in value:
            _collect_media_candidates(child, output)


def _resource_kind(resource: dict[str, Any]) -> str:
    mime = str(resource.get("mime") or resource.get("mime_type") or "").lower()
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("image/"):
        return "image"
    explicit_kind = str(resource.get("kind") or "").lower()
    if explicit_kind in ("video", "animated_video"):
        return "video"
    if resource.get("video_path") or (isinstance(resource.get("data"), dict) and resource["data"].get("videos")):
        return "video"
    path = str(
        resource.get("path")
        or resource.get("uri")
        or resource.get("video_path")
        or resource.get("image_path")
        or ""
    )
    if Path(path).suffix.lower() in (".mp4", ".webm", ".mov"):
        return "video"
    if explicit_kind == "image":
        return "image"
    return "image"


class HatchNoiseConnection:
    """
    Single authenticated Noise_XX_25519_AESGCM_SHA256 WebSocket session to an account's `hatch_vm`,
    tunnelled strictly through our isolated Singapore `socks5h://` proxy via `curl_cffi`.
    """

    def __init__(
        self,
        cookies: dict[str, str],
        proxy_url: str,
        *,
        base_url: str = "https://muse.ai",
        on_cookies_rotated: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        self.cookies = clean_auth_cookies(cookies)
        self.proxy_url = proxy_url
        self.base_url = base_url.rstrip("/")
        self.on_cookies_rotated = on_cookies_rotated

        self._session: AsyncSession | None = None
        self._ws: Any | None = None
        self._send_cipher: _NoiseCipher | None = None
        self._recv_cipher: _NoiseCipher | None = None
        self._reassembler = _FrameReassembler()
        self._send_lock = asyncio.Lock()

        self._next_stream_id = 1
        self._responses: dict[int, _LogicalResponse] = {}
        self._waiters: dict[int, set[asyncio.Future[bool]]] = {}
        self._subscribe_stream_id: int | None = None
        self._scan_offset: int = 0
        self._capabilities: list[str] = []

        self._receiver_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self.closing = False
        self.last_used_monotonic = time.monotonic()

    @property
    def is_alive(self) -> bool:
        return bool(
            not self.closing
            and self._ws is not None
            and not getattr(self._ws, "closed", False)
            and self._subscribe_stream_id is not None
            and self._receiver_task is not None
            and not self._receiver_task.done()
        )

    async def _http_json(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        timeout: float = 35.0,
    ) -> dict[str, Any]:
        assert self._session is not None
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/thread/new",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v),
        }
        url = f"{self.base_url}{path}"
        resp = await self._session.request(
            method,
            url,
            headers=headers,
            json=json_body,
            timeout=timeout,
            allow_redirects=False,
        )
        # Harvest any rotated muse.ai cookies from Set-Cookie without cross-domain CookieConflict
        if self._session.cookies:
            rotated = False
            for c in self._session.cookies.jar:
                dom = (getattr(c, "domain", "") or "").lower()
                if (not dom or "muse.ai" in dom) and c.value:
                    ck_name = str(c.name)
                    ck_val = str(c.value)
                    if ck_name not in EPHEMERAL_AUTH_COOKIES and self.cookies.get(ck_name) != ck_val:
                        self.cookies[ck_name] = ck_val
                        rotated = True
            if rotated and self.on_cookies_rotated is not None:
                try:
                    self.on_cookies_rotated(dict(self.cookies))
                except Exception:
                    pass

        if resp.status_code == 401:
            raise MuseAuthError("Phiên đăng nhập Muse hết hạn (HTTP 401)", status_code=401)
        if resp.status_code == 407:
            raise MuseTransientError("Xác thực Proxy thất bại (HTTP 407)", status_code=407)
        if resp.status_code != 200:
            raise MuseTransientError(
                f"Muse protocol bootstrap HTTP {resp.status_code} tại {path.split('?')[0]}",
                status_code=resp.status_code,
            )
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            raise MuseTransientError("Phản hồi JSON từ Muse không hợp lệ")
        return data

    async def connect(self) -> None:
        self._session = AsyncSession(
            impersonate="chrome",
            proxy=self.proxy_url,
            timeout=45,
        )
        try:
            sess = await self._http_json("GET", "/api/session?vm_state=live", timeout=35.0)
            vm_id = sess.get("vm_id") or ((sess.get("cvm_eligibility") or {}).get("defaultVm") or {}).get("vmId")
            vm_state = str(sess.get("vm_state") or "").upper()

            if sess.get("status") != "assigned" or not sess.get("endpoint_url") or vm_state in ("STOPPED", "STOPPING", "SUSPENDED"):
                if not vm_id:
                    raise MuseTransientError("Tài khoản Muse chưa được cấp máy ảo workspace")
                try:
                    await self._http_json(
                        "POST",
                        "/api/hatch/vm/wake",
                        {
                            "vm_id": vm_id,
                            "retry_count": 0,
                            "connect_attempt_id": str(uuid.uuid4()),
                        },
                        timeout=25.0,
                    )
                except MuseTransientError:
                    pass
                await asyncio.sleep(1.5)
                sess = await self._http_json("GET", "/api/session?vm_state=live", timeout=35.0)
                vm_id = sess.get("vm_id") or vm_id
                vm_state = str(sess.get("vm_state") or "").upper()
            elif vm_id and vm_state == "UNKNOWN":
                # Best-effort non-blocking wake before opening Noise WebSocket (mirrors czg86389-hub/engine.py)
                try:
                    await self._http_json(
                        "POST",
                        "/api/hatch/vm/wake",
                        {
                            "vm_id": vm_id,
                            "retry_count": 0,
                            "connect_attempt_id": str(uuid.uuid4()),
                        },
                        timeout=15.0,
                    )
                except MuseTransientError:
                    pass

            if sess.get("status") != "assigned":
                raise MuseTransientError(f"Workspace Muse chưa sẵn sàng (status={sess.get('status')})")
            endpoint = sess.get("endpoint_url")
            if not vm_id or not endpoint:
                raise MuseTransientError("Phiên Muse thiếu endpoint_url để mở kênh Noise")
            if vm_state == "DISABLED":
                raise MuseTransientError("Máy ảo Muse đang bị DISABLED")

            vm_type = str(sess.get("vm_type") or "").lower()
            if "confidential" in vm_type:
                raise ConfidentialVmUnsupportedError(f"Confidential VM ({vm_type}) cần chạy qua Chrome CDP")

            cvm = sess.get("cvm_eligibility") or sess.get("cvmEligibility") or {}
            if isinstance(cvm, dict):
                cvm_state = str(cvm.get("state") or cvm.get("status") or "").upper()
                if cvm_state and cvm_state not in ("NOT_ELIGIBLE", "INELIGIBLE", "NONE", "DISABLED", "N/A"):
                    if "ELIGIB" in cvm_state or cvm_state in ("REQUIRED", "ENROLLED", "ENABLED"):
                        raise ConfidentialVmUnsupportedError(
                            f"Confidential VM state={cvm_state} cần chạy qua Chrome CDP"
                        )

            ws_connected = False
            last_ws_err: BaseException | None = None
            for wake_attempt in range(8):
                tok_payload: dict[str, Any] = {"vmAddress": endpoint}
                if sess.get("vm_name"):
                    tok_payload["vmName"] = sess["vm_name"]
                tok_resp = await self._http_json("POST", "/api/hatch/token", tok_payload, timeout=25.0)
                auth_token = tok_resp.get("token")
                if not auth_token:
                    raise MuseTransientError("Muse /api/hatch/token không trả về auth_token")

                notary = tok_resp.get("notary_token")
                if isinstance(notary, str) and notary.startswith("delegation."):
                    raise ConfidentialVmUnsupportedError("Notary delegation yêu cầu chạy qua Chrome CDP")

                query: dict[str, str] = {
                    "vm_id": str(vm_id),
                    "auth_token": str(auth_token),
                    "app_id": "hatch-web",
                    "request_id": str(uuid.uuid4()),
                }
                if notary:
                    query["notary_token"] = str(notary)
                ws_url = "wss://hatch.metaaivm.com/v1/noise?" + urlencode(query)

                try:
                    self._ws = await self._session.ws_connect(
                        ws_url,
                        headers={
                            "Origin": self.base_url,
                            "User-Agent": USER_AGENT,
                            "Accept-Language": "en-SG,en-US;q=0.9,en;q=0.8",
                            "Cache-Control": "no-cache",
                            "Pragma": "no-cache",
                        },
                        autoclose=True,
                    )
                    ws_connected = True
                    break
                except Exception as ws_exc:
                    last_ws_err = ws_exc
                    err_str = str(ws_exc)
                    # Cold-sleeping hatch_vm returns HTTP 502/503/504 during the 3-12s container boot window
                    if any(code in err_str for code in ("502", "503", "504", "Refused WebSocket upgrade")) and wake_attempt < 7:
                        logger.info(
                            "[Noise Pure Protocol] Máy ảo %s đang thức dậy (%s) -> chờ 2.5s thử lại (%d/8)...",
                            vm_id,
                            "HTTP 502/503",
                            wake_attempt + 1,
                        )
                        try:
                            await self._http_json(
                                "POST",
                                "/api/hatch/vm/wake",
                                {
                                    "vm_id": vm_id,
                                    "retry_count": wake_attempt + 1,
                                    "connect_attempt_id": str(uuid.uuid4()),
                                },
                                timeout=15.0,
                            )
                        except Exception:
                            pass
                        await asyncio.sleep(2.5)
                        sess = await self._http_json("GET", "/api/session?vm_state=live", timeout=25.0)
                        endpoint = sess.get("endpoint_url") or endpoint
                        continue
                    raise MuseTransientError(f"Không mở được WebSocket Noise tới VM {vm_id}: {ws_exc}") from ws_exc

            if not ws_connected or self._ws is None:
                raise MuseTransientError(f"Máy ảo Muse {vm_id} chưa sẵn sàng sau khi đánh thức: {last_ws_err}")

            # Noise_XX_25519_AESGCM_SHA256 3-way handshake
            noise = _NoiseXXHandshake()
            await self._ws.send_binary(noise.msg1(), timeout=20.0)
            msg2, flags = await self._ws.recv(timeout=30.0)
            if flags & CurlWsFlag.CLOSE:
                raise MuseTransientError("Kênh WebSocket đóng ngay trong bước bắt tay Noise")
            noise.read_msg2(bytes(msg2))
            await self._ws.send_binary(noise.msg3(), timeout=20.0)
            self._send_cipher, self._recv_cipher = noise.split()

            self._receiver_task = asyncio.create_task(self._receiver_loop())
            self._subscribe_stream_id, ack = await self._subscribe()
            caps = ((ack.get("payload") or {}).get("capabilities")) if isinstance(ack, dict) else None
            if isinstance(caps, list):
                self._capabilities = [str(x) for x in caps]
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            self.last_used_monotonic = time.monotonic()
            logger.info("[Noise Pure Protocol] Đã kết nối kênh nhị phân Noise_XX thành công tới VM %s", vm_id)
        except BaseException:
            await self.close()
            raise

    def _notify_waiters(self, stream_id: int) -> None:
        for fut in list(self._waiters.get(stream_id, ())):
            if not fut.done():
                fut.set_result(True)

    def _fail_all_waiters(self, exc: Exception) -> None:
        for group in self._waiters.values():
            for fut in list(group):
                if not fut.done():
                    fut.set_exception(exc)

    async def _receiver_loop(self) -> None:
        assert self._ws is not None and self._recv_cipher is not None
        try:
            while not self.closing:
                data, flags = await self._ws.recv(timeout=120.0)
                if flags & CurlWsFlag.CLOSE:
                    break
                if not data:
                    continue
                if flags & (CurlWsFlag.PING | CurlWsFlag.PONG):
                    continue
                decrypted = self._recv_cipher.dec(b"", bytes(data))
                t_frame = pb.NoiseTransportFrame.FromString(decrypted)
                assembled = self._reassembler.push(t_frame)
                if assembled is None:
                    continue
                svc_resp = pb.ServiceResponse.FromString(assembled)
                svc_frame = pb.ServiceFrame.FromString(svc_resp.payload)
                kind = svc_frame.WhichOneof("kind")
                sid = svc_frame.stream_id
                resp_obj = self._responses.setdefault(sid, _LogicalResponse())
                if kind == "response" and svc_frame.response is not None:
                    resp_obj.status = svc_frame.response.status
                    resp_obj.headers = [(h.key, h.value) for h in svc_frame.response.headers]
                    resp_obj.body.extend(svc_frame.response.body)
                    resp_obj.ended = svc_frame.response.end_body
                elif kind == "body_chunk" and svc_frame.body_chunk is not None:
                    resp_obj.body.extend(svc_frame.body_chunk.data)
                    resp_obj.ended = svc_frame.body_chunk.end_body
                elif kind == "reset" and svc_frame.reset is not None:
                    resp_obj.reset = {"code": svc_frame.reset.code, "reason": svc_frame.reset.reason}
                    resp_obj.ended = True
                self._notify_waiters(sid)
            if not self.closing:
                self._fail_all_waiters(MuseTransientError("Kênh Noise WebSocket bị ngắt kết nối"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self.closing:
                self._fail_all_waiters(MuseTransientError(f"Lỗi nhận gói tin Noise ({type(exc).__name__}): {exc}"))

    async def _heartbeat_loop(self) -> None:
        try:
            while not self.closing:
                await asyncio.sleep(28.0)
                await self.request("POST", "/api/ping", {"presence": "active"}, timeout=15.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _wait_update(self, stream_id: int, timeout: float = 30.0) -> None:
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(stream_id, set()).add(fut)
        try:
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._waiters.get(stream_id, set()).discard(fut)

    async def _wait_headers(self, stream_id: int, timeout: float = 30.0) -> _LogicalResponse:
        deadline = time.monotonic() + timeout
        while True:
            resp = self._responses[stream_id]
            if resp.status is not None or resp.reset or resp.ended:
                return resp
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise asyncio.TimeoutError("Timed out waiting for Noise headers")
            await self._wait_update(stream_id, min(2.0, max(0.1, rem)))

    async def _wait_end(self, stream_id: int, timeout: float = 40.0) -> _LogicalResponse:
        deadline = time.monotonic() + timeout
        while not self._responses[stream_id].ended:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise asyncio.TimeoutError("Timed out waiting for Noise stream end")
            await self._wait_update(stream_id, min(2.0, max(0.1, rem)))
        return self._responses[stream_id]

    def _pack_encrypted(self, msg: pb.ServiceRequest) -> list[bytes]:
        assert self._send_cipher is not None
        raw = msg.SerializeToString()
        chunk_id = int.from_bytes(secrets.token_bytes(8), "big", signed=True)
        chunks = [raw[i : i + MAX_PLAINTEXT_FRAME] for i in range(0, len(raw), MAX_PLAINTEXT_FRAME)] or [b""]
        out: list[bytes] = []
        for idx, chunk in enumerate(chunks):
            tf = pb.NoiseTransportFrame(
                chunk_id=chunk_id,
                chunk_index=idx,
                total_chunks=len(chunks),
                payload=chunk,
            )
            out.append(self._send_cipher.enc(b"", tf.SerializeToString()))
        return out

    async def send_request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        stream: bool = False,
    ) -> int:
        assert self._ws is not None
        async with self._send_lock:
            stream_id = self._next_stream_id
            self._next_stream_id += 1
            self._responses[stream_id] = _LogicalResponse()
            headers = [
                pb.Header(key="x-request-id", value=str(uuid.uuid4())),
                pb.Header(key="x-app-id", value="hatch-web"),
                pb.Header(key="Accept-Language", value="en-US"),
                pb.Header(key="Accept-Encoding", value="identity"),
            ]
            if body is not None:
                headers.append(pb.Header(key="Content-Type", value="application/json"))
            app_req = pb.ApplicationRequest(
                verb=method,
                path=path,
                headers=headers,
                body=json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if body is not None
                else b"",
                end_body=not stream,
            )
            s_frame = pb.ServiceFrame(stream_id=stream_id, request=app_req)
            s_req = pb.ServiceRequest(service=pb.SERVICE_DAEMON, payload=s_frame.SerializeToString())
            for pkt in self._pack_encrypted(s_req):
                await self._ws.send_binary(pkt, timeout=30.0)
            return stream_id

    async def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float = 45.0,
    ) -> _LogicalResponse:
        sid = await self.send_request(method, path, body)
        resp = await self._wait_end(sid, timeout)
        if resp.reset:
            raise MuseTransientError(f"Hatch stream reset cho {path}: {resp.reset}")
        return resp

    async def _subscribe(self) -> tuple[int, dict[str, Any]]:
        sid = await self.send_request(
            "POST",
            "/chat/subscribe",
            {"after_stream_seq": 0, "after_chat_event_seq": 0, "capabilities": []},
        )
        resp = await self._wait_headers(sid, 30.0)
        if resp.status != 200:
            raise MuseTransientError(f"chat.subscribe HTTP {resp.status}")
        deadline = time.monotonic() + 30.0
        while b"\n" not in resp.body:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise MuseTransientError("chat.subscribe không trả về dòng xác nhận NDJSON")
            await self._wait_update(sid, min(2.0, max(0.1, rem)))
        first_line = bytes(resp.body).split(b"\n", 1)[0]
        ack = json.loads(first_line)
        if not isinstance(ack, dict) or ack.get("status") != "ok":
            raise MuseTransientError("chat.subscribe bị từ chối bởi máy ảo Muse")
        self._scan_offset = len(first_line) + 1
        return sid, ack

    async def upload_file_ref(self, data: bytes, mime: str, filename: str) -> dict[str, Any]:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("._") or "reference.bin"
        suffix = posixpath.splitext(safe)[1].lower() or mimetypes.guess_extension(mime) or ".bin"
        stem = posixpath.splitext(safe)[0]
        final_path = f"workspace/user/files/{stem}_0_{uuid.uuid4().hex[:8]}{suffix}"
        staging_path = f"workspace/user/files/.upload-{uuid.uuid4()}.part"
        try:
            for index, offset in enumerate(range(0, len(data), 524288)):
                chunk = data[offset : offset + 524288]
                r_w = await self.request(
                    "POST",
                    "/fs/write",
                    {
                        "path": staging_path,
                        "data_base64": base64.b64encode(chunk).decode("ascii"),
                        "overwrite": index == 0,
                        "append": index != 0,
                        "create_parent": index == 0,
                    },
                    timeout=90.0,
                )
                if r_w.status != 200:
                    raise MuseTransientError(f"fs.write HTTP {r_w.status}")
            r_stat = await self.request("POST", "/fs/stat", {"path": staging_path}, timeout=40.0)
            stat_body = r_stat.json().get("result", r_stat.json())
            if r_stat.status != 200 or stat_body.get("kind") != "file" or stat_body.get("size") != len(data):
                raise MuseTransientError("Kiểm tra dung lượng tệp tải lên fs.stat không khớp")
            r_ren = await self.request(
                "POST",
                "/fs/rename",
                {
                    "source": staging_path,
                    "destination": final_path,
                    "create_parent": True,
                    "overwrite": True,
                },
                timeout=60.0,
            )
            if r_ren.status != 200:
                raise MuseTransientError(f"fs.rename HTTP {r_ren.status}")
            return {"type": "file_ref", "mime_type": mime, "path": final_path, "filename": filename}
        except Exception:
            try:
                await self.request("POST", "/fs/delete", {"path": staging_path, "recursive": False}, timeout=20.0)
            except Exception:
                pass
            raise

    async def download_sandbox_bytes(self, resource: dict[str, Any]) -> bytes:
        path = str(resource.get("path") or "").removeprefix("sandbox://")
        if not path:
            raise MuseTransientError("Tài nguyên kết xuất không có đường dẫn sandbox://")
        output = bytearray()
        offset = 0
        while True:
            resp = await self.request(
                "POST",
                "/fs/read",
                {"path": path, "offset": offset, "len": 1048576},
                timeout=60.0,
            )
            if resp.status != 200:
                raise MuseTransientError(f"fs.read HTTP {resp.status}")
            body = resp.json()
            result = body.get("result", body)
            chunk = base64.b64decode(result["data_base64"])
            if len(chunk) != result.get("len", len(chunk)):
                raise MuseTransientError("fs.read sai lệch độ dài gói dữ liệu")
            output.extend(chunk)
            if result.get("eof"):
                break
            if not chunk:
                raise MuseTransientError("fs.read trả về 0 byte trước khi kết thúc tệp")
            offset += len(chunk)
        return bytes(output)

    async def execute_turn(
        self,
        prompt: str,
        *,
        expect: str | None = "video",  # "video" | "image" | None (text chat)
        reference_files: list[str | Path] | None = None,
        timeout_sec: float = 300.0,
    ) -> dict[str, Any]:
        """
        Execute a full generation turn over `/chat/stream` + `/chat/subscribe` NDJSON events.
        Returns `{"data": bytes, "resource": dict, "text": str}` for media, or `{"text": str}` for chat.
        """
        assert self._subscribe_stream_id is not None
        self.last_used_monotonic = time.monotonic()
        node_id = str(uuid.uuid4())

        sub_resp = self._responses[self._subscribe_stream_id]
        items: list[dict[str, Any]] = []
        prepared_refs = await asyncio.to_thread(prepare_reference_attachments, list(reference_files or []))
        for data, mime, fname in prepared_refs:
            use_fref = False
            if mime.startswith("video/"):
                thresh = (
                    FILE_REF_DEFAULT_BYTES
                    if "video_file_ref_ingest" in self._capabilities
                    else FILE_REF_VIDEO_FALLBACK_BYTES
                )
                use_fref = len(data) >= thresh
            elif not mime.startswith("image/") and len(data) >= FILE_REF_DEFAULT_BYTES:
                use_fref = True

            if use_fref:
                items.append(await self.upload_file_ref(data, mime, fname))
            else:
                items.append(
                    {
                        "type": "image" if mime.startswith("image/") else "file",
                        "mime_type": mime,
                        "data_base64": base64.b64encode(data).decode("ascii"),
                        "filename": fname,
                    }
                )

        items.append({"type": "text", "text": prompt})
        # Ignore events left by an earlier turn, including events received while uploading references.
        last_nl = sub_resp.body.rfind(b"\n")
        self._scan_offset = max(self._scan_offset, last_nl + 1)
        sent = await self.request(
            "POST",
            "/chat/stream",
            {"items": items, "node_id": node_id, "capabilities": {}},
            timeout=60.0,
        )
        if sent.status != 200:
            raise MuseTransientError(f"chat.stream trả về HTTP {sent.status}")

        deadline = time.monotonic() + max(20.0, timeout_sec)
        seen_seqs: set[Any] = set()
        text_parts: list[str] = []
        candidates: list[dict[str, Any]] = []
        video_message_ids: set[str] = set()
        deferred_presentations: dict[str, list[dict[str, Any]]] = {}
        saw_uncorrelated_video = False
        presentation_ready = False
        done_payload: dict[str, Any] | None = None
        done_at: float | None = None

        while time.monotonic() < deadline:
            raw = bytes(sub_resp.body)
            complete_nl = raw.rfind(b"\n", self._scan_offset)
            events: list[dict[str, Any]] = []
            if complete_nl >= self._scan_offset:
                chunk_bytes = raw[self._scan_offset : complete_nl + 1]
                self._scan_offset = complete_nl + 1
                for line in chunk_bytes.splitlines():
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                        if isinstance(ev, dict):
                            events.append(ev)
                    except Exception:
                        continue
            else:
                try:
                    await self._wait_update(self._subscribe_stream_id, 0.75)
                except asyncio.TimeoutError:
                    pass

            for ev in events:
                seq = ev.get("seq")
                if seq is not None:
                    if seq in seen_seqs:
                        continue
                    seen_seqs.add(seq)
                ev_name = ev.get("event") or ev.get("type")
                payload = ev.get("payload")
                if ev_name == "res" or not isinstance(payload, dict):
                    continue

                ctx = payload.get("chat_context")
                dev_id = str(ctx.get("device_id") or "") if isinstance(ctx, dict) else ""
                message_id = ""
                if expect == "video" and not dev_id:
                    dev_id = str(payload.get("node_id") or "")
                ours = dev_id == node_id
                if expect == "video":
                    message_id = str(payload.get("message_id") or "")
                    if ours and message_id:
                        video_message_ids.add(message_id)
                        deferred = deferred_presentations.pop(message_id, [])
                        if deferred:
                            _collect_media_candidates(deferred, candidates)
                            presentation_ready = True
                    if not dev_id and message_id in video_message_ids:
                        ours = True

                if ev_name == "delta.text_append" and ours:
                    delta = str(payload.get("text") or "")
                    if delta:
                        text_parts.append(delta)

                if ev_name in ("delta.presentation", "delta.message_done", "delta.tool_done", "delta.placeholder"):
                    if ours or (expect != "video" and not dev_id):
                        before_cnt = len(candidates)
                        _collect_media_candidates(payload, candidates)
                        if ev_name == "delta.presentation" and len(candidates) > before_cnt:
                            presentation_ready = True
                    elif expect == "video":
                        unrelated: list[dict[str, Any]] = []
                        _collect_media_candidates(payload, unrelated)
                        videos = [res for res in unrelated if _resource_kind(res) == "video"]
                        if videos:
                            saw_uncorrelated_video = True
                            if not dev_id and message_id and ev_name == "delta.presentation":
                                deferred_presentations.setdefault(message_id, []).extend(videos)

                if ev_name == "delta.message_done":
                    st = payload.get("status")
                    if ours and st not in (None, "completed"):
                        self._classify_text_failure("".join(text_parts) or f"Muse status={st}")
                        raise MuseTransientError(f"Muse kết thúc lượt tạo với trạng thái: {st}")
                    if ours or (expect == "image" and (presentation_ready or candidates)):
                        done_payload = payload
                        done_at = time.monotonic()

                if ev_name == "delta.message_removed" and ours:
                    raise MusePolicyError(
                        "Muse đã gỡ kết quả do bộ lọc kiểm duyệt nội dung",
                        status_code=422,
                        error_code="CONTENT_POLICY_REMOVED",
                    )

            # 1. Pure text completion
            if expect is None and done_payload is not None:
                full_text = "".join(text_parts).strip()
                if not full_text:
                    transcript = done_payload.get("transcript") or {}
                    collected: list[str] = []
                    for msg in transcript.get("messages") or []:
                        for part in msg.get("content") or []:
                            if isinstance(part, dict) and part.get("type") == "text":
                                collected.append(str(part.get("text") or ""))
                    full_text = "".join(collected).strip()
                return {"text": full_text, "node_id": node_id}

            # 2. Media completion (`video` or `image`)
            if expect is not None:
                matching = [res for res in candidates if _resource_kind(res) == expect]
                if matching and (presentation_ready or done_payload is not None):
                    target_res = matching[-1]
                    media_bytes = await self.download_sandbox_bytes(target_res)
                    self.last_used_monotonic = time.monotonic()
                    return {
                        "data": media_bytes,
                        "resource": target_res,
                        "text": "".join(text_parts).strip(),
                        "node_id": node_id,
                    }

                # Live ground-truth on muse.ai:
                #   When launching a background video render (~45-100s), Muse emits an immediate intermediate
                #   `delta.message_done` (~5s) with `joined_txt == ""` (or a progress notice), followed later
                #   by `delta.presentation` (carrying `sandbox://workspace/video-projects/...mp4`) + a second
                #   `delta.message_done`. Therefore:
                #   - Immediately classify any quota / region / policy refusal text.
                #   - Keep waiting for `delta.presentation` when `joined_txt` is empty or indicates progress!
                #   - Only fail early (15s grace) when Muse replied with non-empty plain text instead of media.
                if done_payload is not None:
                    joined_txt = "".join(text_parts).strip()
                    if joined_txt:
                        self._classify_text_failure(joined_txt)
                        if (
                            done_at is not None
                            and (time.monotonic() - done_at) >= 15.0
                            and not self._looks_like_in_progress_announcement(joined_txt)
                            and not saw_uncorrelated_video
                        ):
                            raise MuseTransientError(
                                f"Muse hoàn tất phản hồi chữ nhưng không trả tệp {expect}: {joined_txt[:180]}"
                            )

        joined_timeout_txt = "".join(text_parts).strip()
        if joined_timeout_txt:
            self._classify_text_failure(joined_timeout_txt)
        if saw_uncorrelated_video:
            raise MuseOutputError(
                "Muse trả về video nhưng không xác nhận video thuộc cảnh này. Bấm Chạy tiếp để tạo lại cảnh.",
                error_code="UNMATCHED_MUSE_VIDEO",
            )
        raise MuseTransientError(f"Quá thời gian chờ kênh Noise kết xuất {expect} ({int(timeout_sec)}s)")

    @staticmethod
    def _looks_like_in_progress_announcement(text: str) -> bool:
        if not text:
            return False
        return bool(
            re.search(
                r"\b(?:generating|creating|rendering|working on|started|underway|in progress|will deliver|once complete)\b|"
                r"(?:đang tạo|đang dựng|đang kết xuất|sẽ gửi)",
                text,
                re.I,
            )
        )

    @staticmethod
    def _classify_text_failure(text: str) -> None:
        if not text:
            return
        if REGION_RESTRICTED_RE.search(text):
            raise MuseQuotaError(
                f"Giới hạn khu vực IP trên Muse.ai (hãy kiểm tra VPN Singapore): {text[:180]}",
                status_code=403,
                error_code="REGION_RESTRICTED",
            )
        if WEEKLY_QUOTA_RE.search(text) and QUOTA_EXHAUSTED_RE.search(text):
            raise MuseQuotaError(
                f"Tài khoản chạm hạn mức video tuần (7 ngày) trên Muse.ai: {text[:180]}",
                status_code=429,
                error_code="WEEKLY_VIDEO_QUOTA_EXCEEDED",
            )
        if QUOTA_EXHAUSTED_RE.search(text):
            raise MuseQuotaError(
                f"Tài khoản chạm hạn mức tạo video trên Muse.ai: {text[:180]}",
                status_code=429,
                error_code="VIDEO_QUOTA_EXCEEDED",
            )
        if POLICY_REFUSAL_RE.search(text):
            raise MusePolicyError(
                f"Muse.ai từ chối nội dung theo chính sách an toàn: {text[:180]}",
                status_code=422,
                error_code="CONTENT_POLICY_VIOLATION",
            )
        if SERVICE_BUSY_RE.search(text):
            raise MuseTransientError(
                f"Máy chủ dựng video Muse.ai đang quá tải tạm thời: {text[:180]}",
                status_code=503,
                error_code="UPSTREAM_BUSY",
            )

    async def close(self) -> None:
        self.closing = True
        for t in (self._heartbeat_task, self._receiver_task):
            if t is not None:
                t.cancel()
        for t in (self._heartbeat_task, self._receiver_task):
            if t is not None:
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._heartbeat_task = None
        self._receiver_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._session is not None:
            try:
                await self._session.close()
            except Exception:
                pass
            self._session = None


class HatchNoisePool:
    """Per-account warm `HatchNoiseConnection` manager serialized per account ID."""

    def __init__(self, base_url: str = "https://muse.ai") -> None:
        self.base_url = base_url.rstrip("/")
        self._conns: dict[int, HatchNoiseConnection] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    def get_lock(self, account_id: int) -> asyncio.Lock:
        lock = self._locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[account_id] = lock
        return lock

    async def execute_on_account(
        self,
        account_id: int,
        cookies: dict[str, str],
        proxy_url: str,
        prompt: str,
        *,
        expect: str | None = "video",
        reference_files: list[str | Path] | None = None,
        timeout_sec: float = 300.0,
        on_cookies_rotated: Callable[[dict[str, str]], None] | None = None,
    ) -> dict[str, Any]:
        async with self.get_lock(account_id):
            last_exc: Exception | None = None
            for attempt in range(2):
                conn = self._conns.get(account_id)
                if conn is None or not conn.is_alive or conn.proxy_url != proxy_url:
                    if conn is not None:
                        await conn.close()
                    conn = HatchNoiseConnection(
                        cookies=cookies,
                        proxy_url=proxy_url,
                        base_url=self.base_url,
                        on_cookies_rotated=on_cookies_rotated,
                    )
                    await conn.connect()
                    self._conns[account_id] = conn
                try:
                    return await conn.execute_turn(
                        prompt,
                        expect=expect,
                        reference_files=reference_files,
                        timeout_sec=timeout_sec,
                    )
                except (MusePolicyError, MuseQuotaError, MuseAuthError, MuseOutputError, ConfidentialVmUnsupportedError):
                    if not conn.is_alive:
                        self._conns.pop(account_id, None)
                    raise
                except BaseException as exc:
                    await conn.close()
                    self._conns.pop(account_id, None)
                    curr_task = asyncio.current_task()
                    is_outer_cancel = (
                        isinstance(exc, asyncio.CancelledError)
                        and curr_task is not None
                        and hasattr(curr_task, "cancelling")
                        and curr_task.cancelling() > 0
                    )
                    if is_outer_cancel or isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    wrapped_exc: Exception = (
                        exc
                        if isinstance(exc, Exception)
                        else MuseTransientError(
                            f"Kênh WebSocket Noise trên acc_{account_id} bị ngắt đột ngột ({type(exc).__name__})"
                        )
                    )
                    last_exc = wrapped_exc
                    if attempt == 0:
                        logger.warning(
                            "[Noise Pool] Kênh Noise trên acc_%d ngắt giữa chừng (%s) -> tự nối lại lần 2...",
                            account_id,
                            wrapped_exc,
                        )
                        continue
                    raise wrapped_exc from exc
            assert last_exc is not None
            raise last_exc

    async def drop_account(self, account_id: int) -> None:
        conn = self._conns.pop(account_id, None)
        if conn is not None:
            await conn.close()

    async def close_all(self) -> None:
        conns = list(self._conns.values())
        self._conns.clear()
        for c in conns:
            await c.close()
