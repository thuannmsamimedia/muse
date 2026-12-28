from __future__ import annotations

import asyncio
import base64
import configparser
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, unquote, urlparse

from curl_cffi.requests import AsyncSession

from core.config import StudioConfig
from core.crypto import CryptoManager
from core.database import Account, Database, Proxy
from core.hma_manager import (
    HmaInstallationStatus,
    HmaOpenVpnRunner,
    InterfaceBoundSocks5Server,
    UniversalVpnStatus,
    detect_hma_installation,
    detect_universal_vpn_status,
    detect_windows_system_proxy,
)

logger = logging.getLogger("muse_studio.vpn")


class KillSwitchError(RuntimeError):
    """Raised when Singapore VPN/Proxy exit verification fails and Kill Switch locks workers."""


@dataclass
class IpCheckResult:
    ok: bool
    ip: str = ""
    country_code: str = ""
    org: str = ""
    via_proxy: str = ""
    is_mock: bool = False
    error: str = ""
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


IpProbeFn = Callable[[str | None, list[str], float], Awaitable[IpCheckResult]]


def ensure_socks5h_url(
    protocol: str,
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
) -> str:
    """Normalize proxy URL, upgrading socks5 -> socks5h so DNS resolves on the Singapore side."""
    proto = protocol.strip().lower()
    if proto in ("socks5", "socks5h", "socks"):
        proto = "socks5h"
    elif proto not in ("http", "https"):
        raise ValueError(f"Unsupported proxy protocol: {protocol}")

    auth = ""
    if username:
        user_enc = unquote(username)
        pwd_enc = unquote(password or "")
        auth = f"{user_enc}:{pwd_enc}@"
    return f"{proto}://{auth}{host}:{port}"


def _pad_b64(data: str) -> str:
    missing = len(data) % 4
    return data + ("=" * (4 - missing) if missing else "")


def parse_outbound_profile(raw_input: str | dict[str, Any] | Path) -> dict[str, Any]:
    """
    Parse WireGuard (.conf), VLESS, Trojan, Shadowsocks share URI, or sing-box JSON
    into a clean sing-box outbound object tagged 'sg-out'.
    """
    if isinstance(raw_input, Path):
        text = raw_input.read_text(encoding="utf-8").strip()
    elif isinstance(raw_input, dict):
        return _normalize_json_outbound(raw_input)
    else:
        text = str(raw_input).strip()

    if not text:
        raise ValueError("Empty VPN outbound configuration")

    if text.startswith("{"):
        parsed_json = json.loads(text)
        if not isinstance(parsed_json, dict):
            raise ValueError("VPN JSON configuration must be an object")
        return _normalize_json_outbound(parsed_json)

    if "[Interface]" in text and "[Peer]" in text:
        return _parse_wireguard_conf(text)

    lower = text.lower()
    if lower.startswith("vless://"):
        return _parse_vless_uri(text)
    if lower.startswith("trojan://"):
        return _parse_trojan_uri(text)
    if lower.startswith("ss://"):
        return _parse_shadowsocks_uri(text)

    candidate = Path(text)
    if candidate.exists() and candidate.is_file():
        return parse_outbound_profile(candidate.read_text(encoding="utf-8"))

    raise ValueError(
        "Unsupported VPN profile format. Expected VLESS/Trojan/Shadowsocks URI, WireGuard .conf, or sing-box JSON."
    )


def _normalize_json_outbound(data: dict[str, Any]) -> dict[str, Any]:
    if "outbounds" in data and isinstance(data["outbounds"], list):
        for item in data["outbounds"]:
            if isinstance(item, dict) and item.get("type") not in ("direct", "block", "dns"):
                out = dict(item)
                out["tag"] = "sg-out"
                return out
        raise ValueError("No proxy outbound found in sing-box JSON 'outbounds'")
    if "type" not in data:
        raise ValueError("Outbound JSON missing 'type' field")
    if data["type"] in ("direct", "block", "dns", "tun"):
        raise ValueError(f"Disallowed outbound type: {data['type']}")
    out = dict(data)
    out["tag"] = "sg-out"
    return out


def _apply_transport_and_tls(outbound: dict[str, Any], qs: dict[str, list[str]], default_sni: str) -> None:
    security = (qs.get("security", ["none"])[0] or "none").lower()
    sni = qs.get("sni", qs.get("peer", [default_sni]))[0]
    if security in ("tls", "reality"):
        tls_obj: dict[str, Any] = {
            "enabled": True,
            "server_name": sni,
        }
        alpn = qs.get("alpn", [""])[0]
        if alpn:
            tls_obj["alpn"] = [x.strip() for x in alpn.split(",") if x.strip()]
        fp = qs.get("fp", [""])[0]
        if fp:
            tls_obj["utls"] = {"enabled": True, "fingerprint": fp}
        if security == "reality":
            pbk = qs.get("pbk", [""])[0]
            sid = qs.get("sid", [""])[0]
            tls_obj["reality"] = {"enabled": True, "public_key": pbk, "short_id": sid}
        outbound["tls"] = tls_obj

    net_type = (qs.get("type", ["tcp"])[0] or "tcp").lower()
    if net_type == "ws":
        ws_headers: dict[str, str] = {}
        host_hdr = qs.get("host", [""])[0]
        if host_hdr:
            ws_headers["Host"] = host_hdr
        outbound["transport"] = {
            "type": "ws",
            "path": qs.get("path", ["/"])[0] or "/",
            **({"headers": ws_headers} if ws_headers else {}),
        }
    elif net_type == "grpc":
        outbound["transport"] = {
            "type": "grpc",
            "service_name": qs.get("serviceName", [""])[0],
        }


def _parse_vless_uri(uri: str) -> dict[str, Any]:
    parsed = urlparse(uri)
    if not parsed.hostname or not parsed.port or not parsed.username:
        raise ValueError("Invalid VLESS URI: missing uuid, host, or port")
    qs = parse_qs(parsed.query)
    outbound: dict[str, Any] = {
        "type": "vless",
        "tag": "sg-out",
        "server": parsed.hostname,
        "server_port": int(parsed.port),
        "uuid": unquote(parsed.username),
    }
    flow = qs.get("flow", [""])[0]
    if flow:
        outbound["flow"] = flow
    _apply_transport_and_tls(outbound, qs, parsed.hostname)
    return outbound


def _parse_trojan_uri(uri: str) -> dict[str, Any]:
    parsed = urlparse(uri)
    if not parsed.hostname or not parsed.port or not parsed.username:
        raise ValueError("Invalid Trojan URI: missing password, host, or port")
    qs = parse_qs(parsed.query)
    if "security" not in qs:
        qs["security"] = ["tls"]
    outbound: dict[str, Any] = {
        "type": "trojan",
        "tag": "sg-out",
        "server": parsed.hostname,
        "server_port": int(parsed.port),
        "password": unquote(parsed.username),
    }
    _apply_transport_and_tls(outbound, qs, parsed.hostname)
    return outbound


def _parse_shadowsocks_uri(uri: str) -> dict[str, Any]:
    body = uri[len("ss://") :].split("#", 1)[0].split("?", 1)[0]
    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        if ":" in userinfo:
            method, password = userinfo.split(":", 1)
            method, password = unquote(method), unquote(password)
        else:
            decoded = base64.urlsafe_b64decode(_pad_b64(userinfo)).decode("utf-8")
            method, password = decoded.split(":", 1)
    else:
        decoded = base64.urlsafe_b64decode(_pad_b64(body)).decode("utf-8")
        creds, hostport = decoded.rsplit("@", 1)
        method, password = creds.split(":", 1)

    host, port_str = hostport.rsplit(":", 1)
    return {
        "type": "shadowsocks",
        "tag": "sg-out",
        "server": host.strip("[]"),
        "server_port": int(port_str),
        "method": method,
        "password": password,
    }


def _parse_wireguard_conf(conf_text: str) -> dict[str, Any]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(conf_text)
    if "Interface" not in parser or "Peer" not in parser:
        raise ValueError("WireGuard config missing [Interface] or [Peer] section")

    iface = parser["Interface"]
    peer = parser["Peer"]
    private_key = iface.get("PrivateKey", "").strip()
    addresses = [a.strip() for a in iface.get("Address", "").split(",") if a.strip()]
    mtu = int(iface.get("MTU", "1280").strip())

    public_key = peer.get("PublicKey", "").strip()
    preshared_key = peer.get("PresharedKey", "").strip()
    endpoint = peer.get("Endpoint", "").strip()
    if not private_key or not public_key or ":" not in endpoint or not addresses:
        raise ValueError("WireGuard config missing PrivateKey, Address, PublicKey, or Endpoint")

    server, port_str = endpoint.rsplit(":", 1)
    outbound: dict[str, Any] = {
        "type": "wireguard",
        "tag": "sg-out",
        "server": server.strip("[]"),
        "server_port": int(port_str),
        "local_address": addresses,
        "private_key": private_key,
        "peer_public_key": public_key,
        "mtu": mtu,
    }
    if preshared_key:
        outbound["pre_shared_key"] = preshared_key
    reserved_raw = peer.get("Reserved", "").strip()
    if reserved_raw:
        if "," in reserved_raw:
            outbound["reserved"] = [int(x.strip()) for x in reserved_raw.split(",")]
        else:
            outbound["reserved"] = reserved_raw
    return outbound


def build_isolated_singbox_config(
    outbound: dict[str, Any],
    socks_host: str = "127.0.0.1",
    socks_port: int = 10808,
) -> dict[str, Any]:
    """
    Build an isolated local SOCKS5-only sing-box configuration.
    Hard constraint: NEVER enables TUN and NEVER sets Windows System Proxy.
    """
    if socks_host not in ("127.0.0.1", "localhost"):
        raise ValueError("sing-box SOCKS5 inbound must bind strictly to 127.0.0.1/localhost")

    clean_outbound = dict(outbound)
    clean_outbound["tag"] = "sg-out"
    if clean_outbound.get("type") == "tun":
        raise ValueError("TUN mode is strictly prohibited by network isolation policy")

    config_dict: dict[str, Any] = {
        "log": {"level": "info", "timestamp": True},
        "dns": {
            "servers": [
                {
                    "tag": "sg-dns",
                    "address": "https://1.1.1.1/dns-query",
                    "detour": "sg-out",
                },
                {
                    "tag": "bootstrap-dns",
                    "address": "1.1.1.1",
                    "detour": "direct-bootstrap",
                },
            ],
            "rules": [
                {
                    "outbound": "any",
                    "server": "bootstrap-dns",
                }
            ],
            "final": "sg-dns",
        },
        "inbounds": [
            {
                "type": "socks",
                "tag": "socks-in",
                "listen": "127.0.0.1",
                "listen_port": int(socks_port),
                "sniff": True,
                "set_system_proxy": False,
            }
        ],
        "outbounds": [
            clean_outbound,
            {
                "type": "direct",
                "tag": "direct-bootstrap",
            },
        ],
        "route": {
            "final": "sg-out",
            "auto_detect_interface": False,
        },
    }
    validate_singbox_isolation(config_dict)
    return config_dict


def validate_singbox_isolation(config_dict: dict[str, Any]) -> None:
    """Assert that a sing-box configuration has zero TUN interfaces and never touches System Proxy."""
    inbounds = config_dict.get("inbounds")
    if not isinstance(inbounds, list) or not inbounds:
        raise ValueError("sing-box config must define at least one SOCKS inbound")
    for ib in inbounds:
        ib_type = str(ib.get("type", "")).lower()
        if ib_type == "tun":
            raise ValueError("Isolation violation: TUN inbound is forbidden")
        if ib.get("set_system_proxy") is True:
            raise ValueError("Isolation violation: set_system_proxy=True is forbidden")
        if ib_type != "socks":
            raise ValueError(f"Isolation violation: only local 'socks' inbound allowed, got '{ib_type}'")
        if ib.get("listen") not in ("127.0.0.1", "localhost"):
            raise ValueError(f"Isolation violation: SOCKS must bind to 127.0.0.1, got '{ib.get('listen')}'")


def _parse_cdn_cgi_trace(raw_text: str) -> tuple[str, str, str]:
    kv: dict[str, str] = {}
    for line in (raw_text or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip().lower()] = v.strip()
    ip = kv.get("ip", "")
    cc = kv.get("loc", "").upper()
    colo = kv.get("colo", "")
    org = f"Cloudflare Edge ({colo})" if colo else ""
    return ip, cc, org


async def default_curl_ip_probe(
    proxy_url: str | None,
    check_urls: list[str],
    timeout_sec: float = 12.0,
) -> IpCheckResult:
    """Query public IP & country code via curl_cffi (Chrome TLS impersonation + zero-rate-limit Cloudflare fallback)."""
    urls = list(check_urls or [])
    if any(u.startswith("https://") for u in urls):
        for cf_url in ("https://www.cloudflare.com/cdn-cgi/trace", "https://1.1.1.1/cdn-cgi/trace"):
            if cf_url not in urls:
                urls.append(cf_url)

    last_err = "No IP check URLs configured"
    for url in urls:
        try:
            async with AsyncSession(
                impersonate="chrome",
                proxy=proxy_url,
                timeout=timeout_sec,
            ) as session:
                resp = await session.get(url)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code} from {url}"
                    continue

                txt = resp.text or ""
                if "cdn-cgi/trace" in url or ("loc=" in txt and "ip=" in txt and not txt.lstrip().startswith("{")):
                    ip, cc, org = _parse_cdn_cgi_trace(txt)
                    if ip and len(cc) == 2 and cc != "XX":
                        return IpCheckResult(
                            ok=True,
                            ip=ip,
                            country_code=cc,
                            org=org,
                            via_proxy=proxy_url or "DIRECT",
                        )
                    last_err = f"Missing IP/loc in trace from {url}: ip={ip!r} cc={cc!r}"
                    continue

                data = resp.json()
                if not isinstance(data, dict):
                    last_err = f"Invalid JSON payload from {url}"
                    continue
                if data.get("success") is False:
                    last_err = str(data.get("message") or "GeoIP lookup failed")
                    continue
                ip = str(data.get("ip") or "").strip()
                cc = str(data.get("country_code") or data.get("country") or "").strip().upper()
                conn_obj = data.get("connection")
                org = str(
                    data.get("org")
                    or data.get("organization")
                    or (conn_obj.get("isp") if isinstance(conn_obj, dict) else "")
                    or ""
                ).strip()
                if ip and len(cc) == 2:
                    return IpCheckResult(
                        ok=True,
                        ip=ip,
                        country_code=cc,
                        org=org,
                        via_proxy=proxy_url or "DIRECT",
                    )
                last_err = f"Missing IP or country_code from {url}: ip={ip!r} cc={cc!r}"
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
    return IpCheckResult(
        ok=False,
        via_proxy=proxy_url or "DIRECT",
        error=last_err,
    )


def resolve_patchright_browser_executable() -> str | None:
    """
    Locate a real Chromium-compatible browser executable on Windows or macOS so frozen PyInstaller
    `.exe` / `.app` builds work out-of-the-box without `patchright install`,
    preferring genuine Google Chrome (best stealth fingerprint) -> Playwright cache -> Brave / Edge.
    """
    env_exe = os.environ.get("MUSE_BROWSER_EXE", "").strip()
    if env_exe and Path(env_exe).is_file():
        return str(Path(env_exe))

    if sys.platform == "darwin":
        home = Path.home()
        mac_chrome = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            home / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
        for mc in mac_chrome:
            if mc.is_file():
                return str(mc)

        mac_pw_root = home / "Library" / "Caches" / "ms-playwright"
        if mac_pw_root.is_dir():
            for match in sorted(
                mac_pw_root.glob("chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium"),
                reverse=True,
            ):
                if match.is_file():
                    return str(match)

        mac_fallbacks = [
            Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
        for fb in mac_fallbacks:
            if fb.is_file():
                return str(fb)
        return None

    pf = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    pfx86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))

    chrome_candidates = [
        pf / "Google" / "Chrome" / "Application" / "chrome.exe",
        pfx86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for c in chrome_candidates:
        if c.is_file():
            return str(c)

    pw_root = local_app / "ms-playwright"
    if pw_root.is_dir():
        for match in sorted(pw_root.glob("chromium-*/chrome-win*/chrome.exe"), reverse=True):
            if match.is_file():
                return str(match)

    edge_candidates = [
        pfx86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        local_app / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for e in edge_candidates:
        if e.is_file():
            return str(e)

    return None


class VpnManager:
    """
    Commercial Multi-Backend Network Isolation & Kill Switch Manager:
      - `singbox`: Isolated local sing-box SOCKS5h tunnel (VLESS/Trojan/SS/WireGuard).
      - `hma_app`: Integrates installed HMA VPN Desktop App via Winsock2 IP_UNICAST_IF
                   interface pinning + DNS-over-TCP local SOCKS5h bridge (prevents svchost DNS leaks).
      - `hma_ovpn`: Runs HMA's bundled openvpn.exe in isolated `--route-nopull` + metric-5000 mode
                    pinned to local SOCKS5h (100% isolated from Windows host routing).
      - `proxy_only`: Dedicated per-account Singapore SOCKS5/HTTP proxies from SQLite.
      + Mandatory Singapore Kill Switch & optional Anti-Collision IP Rotation across accounts.
    """

    def __init__(
        self,
        config: StudioConfig,
        db: Database | None = None,
        crypto: CryptoManager | None = None,
        ip_probe: IpProbeFn | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.crypto = crypto
        self._ip_probe: IpProbeFn = ip_probe or default_curl_ip_probe

        self._proc: asyncio.subprocess.Process | None = None
        self._log_task: asyncio.Task[None] | None = None
        self._monitor_task: asyncio.Task[None] | None = None
        self._restart_lock = asyncio.Lock()
        self._rotation_lock = asyncio.Lock()

        self._hma_socks_bridge: InterfaceBoundSocks5Server | None = None
        self._hma_ovpn_runner = HmaOpenVpnRunner(self.config.hma_ovpn_path)

        self.kill_switch_active: bool = False
        # Set by the "skip" button on the lock screen; lasts until the app closes (never saved).
        self.bypass_gate: bool = False
        self._safe_event = asyncio.Event()
        self._safe_event.set()

        self.last_exit_result: IpCheckResult | None = None
        self.last_direct_result: IpCheckResult | None = None
        self.restart_count: int = 0
        self.ip_rotation_poll_sec: float = 2.0
        self._last_shared_account_id: int | None = None
        self._last_shared_exit_ip: str = ""
        self._on_kill_switch_callbacks: list[Callable[[bool, str], Any]] = []
        self._verified_exit_cache: dict[str, tuple[float, IpCheckResult]] = {}
        self._exit_probe_locks: dict[str, asyncio.Lock] = {}

    @property
    def provider(self) -> str:
        return (self.config.vpn.provider or "singbox").strip().lower()

    @property
    def active_socks_port(self) -> int:
        if self._hma_socks_bridge is not None and self._hma_socks_bridge.is_running:
            return self._hma_socks_bridge.bound_port
        return int(self.config.vpn.socks_port)

    @property
    def default_socks5h_url(self) -> str:
        return ensure_socks5h_url(
            "socks5h",
            self.config.vpn.socks_host,
            self.active_socks_port,
        )

    @property
    def singbox_bin_path(self) -> Path:
        if hasattr(self.config, "resolve_executable"):
            hit = self.config.resolve_executable(self.config.vpn.singbox_bin, "sing-box")
            if hit is not None:
                return hit
        return self.config.resolve_path(self.config.vpn.singbox_bin)

    @property
    def singbox_config_path(self) -> Path:
        return self.config.resolve_path(self.config.vpn.singbox_config_path)

    def get_hma_status(self) -> HmaInstallationStatus:
        return detect_hma_installation(
            custom_hma_exe=self.config.vpn.hma_exe_path,
            custom_openvpn_exe=self.config.vpn.openvpn_bin,
        )

    def get_universal_vpn_status(self) -> UniversalVpnStatus:
        return detect_universal_vpn_status(ignore_local_port=self.active_socks_port)

    def _resolve_system_upstream_proxy(self) -> str | None:
        if self.provider != "any_vpn":
            return None
        return detect_windows_system_proxy(ignore_local_port=self.active_socks_port)

    def _resolve_hma_if_index(self) -> int | None:
        if self.provider == "any_vpn" and not self.config.vpn.bind_hma_interface:
            return None
        if not self.config.vpn.bind_hma_interface:
            return None
        if self.provider == "hma_ovpn":
            idx = self._hma_ovpn_runner.find_isolated_if_index()
            if idx is not None:
                return idx
        st = self.get_hma_status()
        if st.active_adapter is not None:
            return st.active_adapter.if_index
        return None

    def on_kill_switch_change(self, callback: Callable[[bool, str], Any]) -> None:
        self._on_kill_switch_callbacks.append(callback)

    def _set_kill_switch(self, active: bool, reason: str = "") -> None:
        changed = self.kill_switch_active != active
        self.kill_switch_active = active
        if active:
            self._safe_event.clear()
            logger.error("KILL SWITCH LOCKED: %s", reason)
        else:
            self._safe_event.set()
            if changed:
                logger.info("KILL SWITCH RELEASED: %s", reason or "Singapore exit verified")
        if changed:
            for cb in self._on_kill_switch_callbacks:
                try:
                    cb(active, reason)
                except Exception as exc:
                    logger.warning("Kill switch listener error: %s", exc)

    async def wait_until_safe(self, timeout: float | None = None) -> None:
        if timeout is None:
            await self._safe_event.wait()
        else:
            await asyncio.wait_for(self._safe_event.wait(), timeout=timeout)

    def write_singbox_config(self, raw_profile: str | dict[str, Any] | Path) -> Path:
        outbound = parse_outbound_profile(raw_profile)
        cfg_dict = build_isolated_singbox_config(
            outbound=outbound,
            socks_host=self.config.vpn.socks_host,
            socks_port=self.config.vpn.socks_port,
        )
        target = self.singbox_config_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(cfg_dict, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info("Generated isolated sing-box SOCKS5 config at %s", target)
        return target

    def resolve_account_proxy_url(self, account: Account | None = None) -> str:
        """
        Return mandatory socks5h:// (or SG proxy) URL for an account.
        Never returns None or falls back to direct internet when VPN isolation is enabled.
        """
        if account is not None and account.proxy_id is not None and self.db is not None:
            with self.db.session() as sess:
                proxy = sess.get(Proxy, account.proxy_id)
                if proxy is None or proxy.status == "dead":
                    raise KillSwitchError(
                        f"Assigned proxy_id={account.proxy_id} for {account.email} is missing or dead"
                    )
                password = (
                    self.crypto.decrypt(proxy.password_enc)
                    if (proxy.password_enc and self.crypto is not None)
                    else None
                )
                return ensure_socks5h_url(
                    proxy.protocol,
                    proxy.host,
                    proxy.port,
                    proxy.username,
                    password,
                )

        if self.provider == "proxy_only":
            acc_label = account.email if account else "(global)"
            raise KillSwitchError(
                f"Provider is 'proxy_only' but account {acc_label} has no dedicated SG Proxy assigned"
            )
        return self.default_socks5h_url

    def build_patchright_context_options(
        self,
        profile_dir: str | Path,
        account: Account | None = None,
        headless: bool = True,
    ) -> dict[str, Any]:
        """
        Build Patchright launch_persistent_context kwargs with mandatory WebRTC leak disable,
        remote SOCKS5 DNS enforcement, Asia/Singapore timezone, and en-SG locale.
        """
        proxy_host = self.config.vpn.socks_host
        proxy_port = self.active_socks_port
        proxy_scheme = "socks5"
        proxy_username: str | None = None
        proxy_password: str | None = None

        if account is not None and account.proxy_id is not None and self.db is not None:
            with self.db.session() as sess:
                proxy = sess.get(Proxy, account.proxy_id)
                if proxy is None or proxy.status == "dead":
                    raise KillSwitchError(
                        f"Assigned proxy_id={account.proxy_id} for {account.email} is unavailable"
                    )
                proxy_host = proxy.host
                proxy_port = proxy.port
                proto = proxy.protocol.lower()
                proxy_scheme = "socks5" if proto.startswith("socks") else proto
                proxy_username = proxy.username
                if proxy.password_enc and self.crypto is not None:
                    proxy_password = self.crypto.decrypt(proxy.password_enc)
        elif self.provider == "proxy_only":
            raise KillSwitchError("Provider 'proxy_only' requires an assigned SG proxy for Patchright")

        proxy_dict: dict[str, Any] = {"server": f"{proxy_scheme}://{proxy_host}:{proxy_port}"}
        if proxy_username:
            proxy_dict["username"] = proxy_username
        if proxy_password:
            proxy_dict["password"] = proxy_password

        chromium_args = [
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--enforce-webrtc-ip-handling-policy",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--disable-features=WebRtcHideLocalIpsWithMdns",
            f"--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {proxy_host}, EXCLUDE localhost",
        ]

        target_dir = Path(profile_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        _TZ_BY_CC = {
            "SG": ("Asia/Singapore", "en-SG"),
            "US": ("America/Los_Angeles", "en-US"),
            "CA": ("America/Toronto", "en-US"),
            "JP": ("Asia/Tokyo", "en-US"),
            "KR": ("Asia/Seoul", "en-US"),
            "TW": ("Asia/Taipei", "en-US"),
            "HK": ("Asia/Hong_Kong", "en-US"),
            "AU": ("Australia/Sydney", "en-AU"),
            "GB": ("Europe/London", "en-GB"),
            "DE": ("Europe/Berlin", "en-US"),
            "FR": ("Europe/Paris", "en-US"),
            "NL": ("Europe/Amsterdam", "en-US"),
        }
        cur_cc = (self.last_exit_result.country_code.upper() if (self.last_exit_result and self.last_exit_result.ok) else "SG")
        tz_id, loc_id = _TZ_BY_CC.get(cur_cc, ("Asia/Singapore", "en-SG" if cur_cc == "SG" else "en-US"))

        opts: dict[str, Any] = {
            "user_data_dir": str(target_dir),
            "headless": headless,
            "proxy": proxy_dict,
            "timezone_id": tz_id,
            "locale": loc_id,
            "args": chromium_args,
        }
        browser_exe = resolve_patchright_browser_executable()
        if browser_exe:
            opts["executable_path"] = browser_exe
        return opts

    # ------------------------------------------------------------------
    # Unified Tunnel Lifecycle (sing-box | hma_app | hma_ovpn | proxy_only)
    # ------------------------------------------------------------------
    async def start_tunnel(self) -> bool:
        mode = self.provider
        if mode == "singbox":
            await self._stop_hma_engines()
            return await self.start_singbox()

        if mode in ("any_vpn", "hma_app"):
            await self.stop_singbox()
            await self._hma_ovpn_runner.stop()
            await self._ensure_hma_socks_bridge()
            return True

        if mode == "hma_ovpn":
            await self.stop_singbox()
            await self._ensure_hma_socks_bridge()
            st = self.get_hma_status()
            if st.openvpn_exe is None:
                logger.error("HMA OpenVPN binary not found; install HMA or set vpn.openvpn_bin")
                return False
            ovpn_files = sorted(
                p for p in self.config.hma_ovpn_path.glob("*.ovpn") if not p.name.startswith("_")
            )
            pwd = (
                self.crypto.decrypt(self.config.vpn.hma_ovpn_password_enc) or ""
                if (self.config.vpn.hma_ovpn_password_enc and self.crypto is not None)
                else ""
            )
            return await self._hma_ovpn_runner.start(
                openvpn_exe=st.openvpn_exe,
                ovpn_files=ovpn_files,
                username=self.config.vpn.hma_ovpn_username,
                password=pwd,
            )

        if mode == "proxy_only":
            await self.stop_singbox()
            await self._stop_hma_engines()
            return True

        raise ValueError(f"Unknown VPN provider mode: {mode}")

    async def _ensure_hma_socks_bridge(self) -> int:
        if self._hma_socks_bridge is not None and self._hma_socks_bridge.is_running:
            return self._hma_socks_bridge.bound_port
        self._hma_socks_bridge = InterfaceBoundSocks5Server(
            listen_host=self.config.vpn.socks_host,
            listen_port=self.config.vpn.socks_port,
            if_index_getter=self._resolve_hma_if_index,
            upstream_proxy_getter=self._resolve_system_upstream_proxy,
        )
        return await self._hma_socks_bridge.start()

    async def _stop_hma_engines(self) -> None:
        await self._hma_ovpn_runner.stop()
        if self._hma_socks_bridge is not None:
            await self._hma_socks_bridge.stop()
            self._hma_socks_bridge = None

    async def start_singbox(self) -> bool:
        """Start isolated sing-box SOCKS5 daemon without console window or system proxy."""
        if self._proc is not None and self._proc.returncode is None:
            return True

        if self.config.vpn.outbound_profile_path:
            prof_path = self.config.resolve_path(self.config.vpn.outbound_profile_path)
            if prof_path.exists():
                self.write_singbox_config(prof_path)

        if not self.singbox_config_path.exists():
            logger.warning("sing-box config not found at %s", self.singbox_config_path)
            return False

        cfg_data = json.loads(self.singbox_config_path.read_text(encoding="utf-8"))
        validate_singbox_isolation(cfg_data)

        bin_path = self.singbox_bin_path
        if not bin_path.exists():
            logger.warning("sing-box binary not found at %s", bin_path)
            return False

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._proc = await asyncio.create_subprocess_exec(
            str(bin_path),
            "run",
            "-c",
            str(self.singbox_config_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=creationflags,
        )
        self._log_task = asyncio.create_task(self._consume_singbox_stdout(self._proc))
        ready = await self._wait_for_socks_port(timeout_sec=5.0)
        if not ready:
            logger.error("sing-box failed to open SOCKS5 port %d within timeout", self.config.vpn.socks_port)
            await self.stop_singbox()
            return False

        logger.info(
            "sing-box started (pid=%s) listening on %s:%d",
            self._proc.pid,
            self.config.vpn.socks_host,
            self.config.vpn.socks_port,
        )
        return True

    async def _consume_singbox_stdout(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stdout is None:
            return
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                logger.info("[sing-box] %s", line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            pass

    async def _wait_for_socks_port(self, timeout_sec: float = 5.0) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec
        while loop.time() < deadline:
            if self._proc is not None and self._proc.returncode is not None:
                return False
            try:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(
                        self.config.vpn.socks_host,
                        self.config.vpn.socks_port,
                    ),
                    timeout=0.4,
                )
                writer.close()
                await writer.wait_closed()
                return True
            except OSError:
                await asyncio.sleep(0.15)
        return False

    async def stop_singbox(self) -> None:
        if self._log_task is not None:
            self._log_task.cancel()
            self._log_task = None
        if self._proc is not None:
            if self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    self._proc.kill()
                    await self._proc.wait()
            self._proc = None

    async def restart_singbox(self) -> bool:
        async with self._restart_lock:
            self.restart_count += 1
            logger.warning("Restarting sing-box (attempt #%d)...", self.restart_count)
            await self.stop_singbox()
            return await self.start_singbox()

    async def restart_tunnel(self) -> bool:
        mode = self.provider
        if mode == "singbox":
            return await self.restart_singbox()
        async with self._restart_lock:
            self.restart_count += 1
            logger.warning("Restarting %s tunnel (attempt #%d)...", mode, self.restart_count)
            if mode == "hma_ovpn":
                await self._hma_ovpn_runner.stop()
            return await self.start_tunnel()

    async def check_direct_ip(self, timeout_sec: float = 10.0) -> IpCheckResult:
        """Probe direct host IP (without proxy) strictly for diagnostic comparison against SG VPN."""
        res = await self._ip_probe(None, self.config.vpn.ip_check_urls, timeout_sec)
        self.last_direct_result = res
        return res

    def _should_use_live_tunnel_probe(self, *, force_real: bool = False) -> bool:
        if self._ip_probe is not default_curl_ip_probe:
            return True
        if force_real or not self.config.use_mock_muse or self.config.vpn.enforce_real_vpn_in_mock:
            return True
        if self.provider == "any_vpn" and self.config.vpn.enforce_mandatory_vpn and self.config.vpn.enforce_real_vpn_in_mock:
            return True
        if self.provider == "hma_app" and self.get_hma_status().active_adapter is not None:
            return True
        if self.provider == "hma_ovpn" and self._hma_ovpn_runner.is_running:
            return True
        if self.provider == "singbox" and self._proc is not None and self._proc.returncode is None:
            return True
        return False

    async def check_proxy_ip(
        self,
        proxy_url: str | None = None,
        timeout_sec: float = 12.0,
        *,
        force_real: bool = False,
    ) -> IpCheckResult:
        """Probe exit IP strictly through socks5h:// (remote DNS)."""
        use_live = self._should_use_live_tunnel_probe(force_real=force_real)
        if (
            use_live
            and proxy_url is None
            and self.provider in ("any_vpn", "hma_app", "hma_ovpn")
            and self._ip_probe is default_curl_ip_probe
        ):
            await self._ensure_hma_socks_bridge()

        target_proxy = proxy_url or self.default_socks5h_url
        if not target_proxy:
            raise KillSwitchError("Proxy URL cannot be empty under VPN isolation policy")

        if not use_live and target_proxy == self.default_socks5h_url:
            mock_res = IpCheckResult(
                ok=True,
                ip="103.253.145.12",
                country_code="SG",
                org=f"Mock Singapore Tunnel ({self.provider.upper()}, USE_MOCK_MUSE=true)",
                via_proxy=target_proxy,
                is_mock=True,
            )
            self.last_exit_result = mock_res
            return mock_res

        res = await self._ip_probe(target_proxy, self.config.vpn.ip_check_urls, timeout_sec)
        self.last_exit_result = res
        return res

    async def compare_direct_vs_vpn(
        self,
        proxy_url: str | None = None,
        *,
        force_real: bool = False,
    ) -> dict[str, Any]:
        """Compare host's real IP (e.g. VN) vs tool's isolated SOCKS5h IP (SG)."""
        direct_res, vpn_res = await asyncio.gather(
            self.check_direct_ip(),
            self.check_proxy_ip(proxy_url, force_real=force_real),
        )
        sg_safe = self._is_valid_exit(vpn_res)
        isolated = sg_safe and (not direct_res.ok or direct_res.ip != vpn_res.ip)
        exit_cc = vpn_res.country_code.upper() if vpn_res.ok else ""

        if not sg_safe:
            routing_mode = "UNSAFE"
            if exit_cc == "VN":
                routing_label = f"ĐANG Ở IP VIỆT NAM ({vpn_res.ip}) — BẮT BUỘC BẬT VPN NGOÀI VN!"
            else:
                routing_label = "CHƯA KẾT NỐI VPN HỢP LỆ NGOÀI VIỆT NAM (Cầu Dao ĐÃ KHÓA)"
        elif vpn_res.is_mock:
            routing_mode = "MOCK_SG"
            routing_label = "Giả lập SG (Bật VPN ngoài Việt Nam để chạy mạng thật)"
        elif isolated:
            host_cc = direct_res.country_code if direct_res.ok else "Gốc"
            routing_mode = "SPLIT_ISOLATED"
            routing_label = f"Cô lập chuẩn (Máy giữ IP {host_cc}, Tool đi riêng ra {exit_cc})"
        else:
            routing_mode = "FULL_VPN_SG"
            routing_label = f"VPN Toàn máy ({exit_cc}: {vpn_res.ip} — Ngoài Việt Nam an toàn)"

        return {
            "direct": direct_res,
            "vpn": vpn_res,
            "isolated": isolated,
            "sg_safe": sg_safe,
            "routing_mode": routing_mode,
            "routing_label": routing_label,
        }

    async def ensure_safe_exit(
        self,
        account: Account | None = None,
        proxy_url: str | None = None,
        *,
        force_real: bool = False,
    ) -> IpCheckResult:
        """
        Mandatory Kill Switch gate called before EVERY login/video job and every 5 minutes.
        Also enforces Anti-Collision IP Rotation across accounts on shared HMA tunnels when enabled.
        """
        if not self.config.vpn.enabled and not force_real and not self.config.vpn.enforce_mandatory_vpn:
            return IpCheckResult(ok=True, ip="127.0.0.1", country_code="SG", via_proxy="DISABLED", is_mock=True)

        if (
            (force_real or not self.config.use_mock_muse)
            and self.provider in ("any_vpn", "hma_app", "hma_ovpn")
            and self._ip_probe is default_curl_ip_probe
        ):
            await self._ensure_hma_socks_bridge()

        target_proxy = proxy_url or self.resolve_account_proxy_url(account)

        # Anti-Collision IP Rotation Guard when switching accounts on shared HMA/default tunnel
        if (
            account is not None
            and account.id is not None
            and account.proxy_id is None
            and target_proxy == self.default_socks5h_url
            and self.config.vpn.rotate_ip_on_account_switch
        ):
            res = await self._enforce_account_switch_ip_rotation(account, target_proxy)
            self._set_kill_switch(False, f"Verified rotated {res.country_code} exit ({res.ip})")
            return res

        use_ttl_cache = (
            not force_real
            and not self.kill_switch_active
            and self._ip_probe is default_curl_ip_probe
        )
        if use_ttl_cache:
            cached = self._verified_exit_cache.get(target_proxy)
            if cached is not None and (time.monotonic() - cached[0]) < 20.0 and self._is_valid_exit(cached[1]):
                if self.provider != "hma_app" or not self.config.vpn.bind_hma_interface or self.get_hma_status().active_adapter is not None:
                    self._record_shared_account_ip(account, target_proxy, cached[1])
                    return cached[1]

        probe_lock = self._exit_probe_locks.setdefault(target_proxy, asyncio.Lock())
        async with probe_lock:
            if use_ttl_cache:
                cached = self._verified_exit_cache.get(target_proxy)
                if cached is not None and (time.monotonic() - cached[0]) < 20.0 and self._is_valid_exit(cached[1]):
                    self._record_shared_account_ip(account, target_proxy, cached[1])
                    return cached[1]
            res = await self.check_proxy_ip(target_proxy, force_real=force_real)
            if self._is_valid_exit(res):
                self._verified_exit_cache[target_proxy] = (time.monotonic(), res)
                self._record_shared_account_ip(account, target_proxy, res)
                self._set_kill_switch(False, f"Verified {res.country_code} exit ({res.ip})")
                self._update_proxy_record(account, res, healthy=True)
                return res
            self._verified_exit_cache.pop(target_proxy, None)

        # Immediate hard lock!
        cc_up = res.country_code.strip().upper() if res.ok else ""
        if cc_up == "VN":
            fail_reason = (
                f"ĐANG Ở IP VIỆT NAM ({res.ip} - VN): Bắt buộc bật VPN kết nối sang Singapore "
                f"hoặc quốc gia bất kỳ ngoài Việt Nam mới được sử dụng phần mềm!"
            )
        elif cc_up == "CN":
            fail_reason = (
                f"IP {res.ip} ({cc_up}) thuộc vùng bị Muse.ai chặn: Vui lòng đổi VPN sang Singapore, Mỹ, Nhật..."
            )
        elif self.config.vpn.require_sg_exit and res.ok:
            fail_reason = (
                f"Đang bật khóa riêng Singapore nhưng IP hiện tại là {res.ip} ({cc_up})"
            )
        else:
            fail_reason = (
                f"Không thể xác thực kết nối VPN ngoài Việt Nam qua {target_proxy} ({self.provider}): "
                f"country={res.country_code!r}, ip={res.ip!r}, err={res.error!r}"
            )
        self._set_kill_switch(True, fail_reason)
        self._update_proxy_record(account, res, healthy=False)

        if target_proxy == self.default_socks5h_url and self.provider in ("singbox", "hma_ovpn"):
            restarted = await self.restart_tunnel()
            if restarted:
                retry_res = await self.check_proxy_ip(target_proxy)
                if self._is_valid_exit(retry_res):
                    self._record_shared_account_ip(account, target_proxy, retry_res)
                    self._set_kill_switch(
                        False,
                        f"Recovered SG exit ({retry_res.ip}) after {self.provider} restart",
                    )
                    return retry_res
                fail_reason = (
                    f"Post-restart exit still invalid: country={retry_res.country_code!r}, "
                    f"ip={retry_res.ip!r}, err={retry_res.error!r}"
                )
                self._set_kill_switch(True, fail_reason)

        raise KillSwitchError(fail_reason)

    async def _enforce_account_switch_ip_rotation(
        self,
        account: Account,
        target_proxy: str,
    ) -> IpCheckResult:
        async with self._rotation_lock:
            prev_acc_id = self._last_shared_account_id
            prev_ip = self._last_shared_exit_ip

            res = await self.check_proxy_ip(target_proxy)
            if prev_acc_id is None or prev_acc_id == account.id or not prev_ip:
                if not self._is_valid_exit(res):
                    self._set_kill_switch(True, f"Invalid exit for {account.email}: {res.error or res.country_code}")
                    raise KillSwitchError(f"Exit IP is not SG ({res.country_code})")
                self._record_shared_account_ip(account, target_proxy, res)
                return res

            # Account changed! If IP is still identical to previous account's IP, rotate/wait!
            if self._is_valid_exit(res) and not res.is_mock and res.ip != prev_ip:
                self._record_shared_account_ip(account, target_proxy, res)
                return res

            if res.is_mock:
                # In Mock Mode simulate a fresh SG IP on rotation
                rotated_octet = ((account.id or 1) * 17) % 240 + 10
                res = IpCheckResult(
                    ok=True,
                    ip=f"103.253.145.{rotated_octet}",
                    country_code="SG",
                    org=res.org,
                    via_proxy=target_proxy,
                    is_mock=True,
                )
                self.last_exit_result = res
                self._record_shared_account_ip(account, target_proxy, res)
                return res

            logger.info(
                "Account switch #%s -> #%s on shared tunnel: rotating away from previous IP %s...",
                prev_acc_id,
                account.id,
                prev_ip,
            )
            if self.provider == "hma_ovpn":
                await self.restart_tunnel()

            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.1, float(self.config.vpn.ip_rotation_timeout_sec))
            while True:
                res = await self.check_proxy_ip(target_proxy)
                if self._is_valid_exit(res) and res.ip != prev_ip:
                    logger.info(
                        "Confirmed fresh Singapore IP %s (was %s) for account %s",
                        res.ip,
                        prev_ip,
                        account.email,
                    )
                    self._record_shared_account_ip(account, target_proxy, res)
                    return res
                if loop.time() >= deadline:
                    msg = (
                        f"IP Rotation Guard blocked account {account.email}: Singapore IP did not change "
                        f"from {prev_ip} within {self.config.vpn.ip_rotation_timeout_sec}s "
                        f"(trigger HMA IP Shuffle or add more SG .ovpn nodes)"
                    )
                    self._set_kill_switch(True, msg)
                    raise KillSwitchError(msg)
                await asyncio.sleep(self.ip_rotation_poll_sec)

    def _record_shared_account_ip(
        self,
        account: Account | None,
        target_proxy: str,
        res: IpCheckResult,
    ) -> None:
        if (
            account is not None
            and account.id is not None
            and account.proxy_id is None
            and target_proxy == self.default_socks5h_url
            and res.ok
            and res.ip
        ):
            self._last_shared_account_id = account.id
            self._last_shared_exit_ip = res.ip

    def _is_valid_exit(self, res: IpCheckResult) -> bool:
        if not res.ok or not res.country_code:
            return False
        if self.bypass_gate:
            return True
        cc = res.country_code.strip().upper()
        if getattr(self.config.vpn, "block_vn_exit", True) and cc in ("VN", "CN"):
            return False
        if self.config.vpn.require_sg_exit and cc != "SG":
            return False
        return True

    def _update_proxy_record(self, account: Account | None, res: IpCheckResult, healthy: bool) -> None:
        if account is None or account.proxy_id is None or self.db is None:
            return
        with self.db.session() as sess:
            proxy = sess.get(Proxy, account.proxy_id)
            if proxy is None:
                return
            proxy.last_checked_at = datetime.now(timezone.utc)
            if healthy:
                proxy.country_code = res.country_code
                proxy.fail_count = 0
                proxy.status = "active"
            else:
                proxy.fail_count += 1
                if proxy.fail_count >= 3:
                    proxy.status = "cooldown"
            sess.add(proxy)
            sess.commit()

    def start_monitor(self) -> None:
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(self._periodic_monitor_loop())

    async def stop_monitor(self) -> None:
        if self._monitor_task is not None:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None

    async def _periodic_monitor_loop(self) -> None:
        interval = max(5, int(self.config.vpn.health_check_interval_sec))
        while True:
            try:
                if self.provider != "proxy_only":
                    await self.ensure_safe_exit()
            except KillSwitchError as exc:
                logger.error("Periodic 5-min VPN health check tripped Kill Switch: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Unexpected error in VPN monitor loop: %s", exc)
            await asyncio.sleep(interval)

    async def shutdown(self) -> None:
        await self.stop_monitor()
        await self.stop_singbox()
        await self._stop_hma_engines()
