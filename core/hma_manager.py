from __future__ import annotations

import asyncio
import ctypes
import errno
import logging
import os
import random
import re
import socket
import ssl
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

if sys.platform == "win32":
    import ctypes.wintypes as wintypes

logger = logging.getLogger("muse_studio.hma")

# Socket options to pin outbound IPv4 traffic to a specific interface index:
#   - Windows Winsock2: IP_UNICAST_IF = 31 (network byte order uint32)
#   - macOS / Darwin BSD: IP_BOUND_IF = 25 (host byte order uint32)
IPPROTO_IP = socket.IPPROTO_IP
IP_UNICAST_IF = 31
DARWIN_IP_BOUND_IF = 25

DEFAULT_HMA_PATHS = (
    (
        Path("/Applications/HMA VPN.app"),
        Path("/Applications/Privax HMA VPN.app"),
        Path.home() / "Applications" / "HMA VPN.app",
    )
    if sys.platform == "darwin"
    else (
        Path(r"C:\Program Files\Privax\HMA VPN\Vpn.exe"),
        Path(r"C:\Program Files (x86)\Privax\HMA VPN\Vpn.exe"),
        Path(r"C:\Program Files\HMA! Pro VPN\bin\HMA! Pro VPN.exe"),
    )
)

DEFAULT_HMA_OPENVPN_PATHS = (
    (
        Path("/opt/homebrew/sbin/openvpn"),
        Path("/usr/local/sbin/openvpn"),
        Path("/opt/homebrew/bin/openvpn"),
        Path("/usr/local/bin/openvpn"),
    )
    if sys.platform == "darwin"
    else (
        Path(r"C:\Program Files\Privax\HMA VPN\OpenVPN\openvpn.exe"),
        Path(r"C:\Program Files (x86)\Privax\HMA VPN\OpenVPN\openvpn.exe"),
        Path(r"C:\Program Files\OpenVPN\bin\openvpn.exe"),
    )
)

HMA_ADAPTER_KEYWORDS = (
    "hma",
    "hma vpn",
    "hma! pro vpn",
    "privax",
    "pvxwintun",
    "pvxwireguard",
    "pvx-ovpn-dco",
    "ovpn-dco",
    "tap-windows",
)

ANY_VPN_ADAPTER_KEYWORDS = (
    "hma",
    "privax",
    "pvxwintun",
    "pvxwireguard",
    "ovpn-dco",
    "openvpn",
    "tap-windows",
    "wintun",
    "wireguard",
    "nordlynx",
    "nordvpn",
    "surfshark",
    "expressvpn",
    "proton",
    "mullvad",
    "cyberghost",
    "windscribe",
    "private internet access",
    "pia ",
    "cloudflare",
    "warp",
    "clash",
    "mihomo",
    "sing-box",
    "singbox",
    "nekobox",
    "v2ray",
    "outline",
    "psiphon",
    "kaspersky vpn",
    "bitdefender vpn",
    "adguard vpn",
    "urban vpn",
    "avast secureline",
    "avg secure",
    "wan miniport (ikev2)",
    "wan miniport (sstp)",
    "wan miniport (l2tp)",
    "utun",
    "ipsec",
    "ppp",
    "wg",
    "tap",
    "tun",
)

NON_HMA_VIRTUAL_KEYWORDS = (
    "tailscale",
    "zerotier",
    "hamachi",
    "radmin",
    "vmware",
    "virtualbox",
    "vethernet",
    "hyper-v",
    "loopback",
    "bluetooth",
)


@dataclass
class NetAdapterInfo:
    if_index: int
    adapter_name: str
    friendly_name: str
    description: str
    is_up: bool
    ipv4_addresses: list[str] = field(default_factory=list)

    @property
    def is_hma_candidate(self) -> bool:
        haystack = f"{self.friendly_name} {self.description} {self.adapter_name}".lower()
        if any(excl in haystack for excl in NON_HMA_VIRTUAL_KEYWORDS):
            return False
        return any(k in haystack for k in HMA_ADAPTER_KEYWORDS)

    @property
    def is_any_vpn_candidate(self) -> bool:
        haystack = f"{self.friendly_name} {self.description} {self.adapter_name}".lower()
        if any(excl in haystack for excl in NON_HMA_VIRTUAL_KEYWORDS):
            return False
        return any(k in haystack for k in ANY_VPN_ADAPTER_KEYWORDS)


@dataclass
class UniversalVpnStatus:
    active_adapters: list[NetAdapterInfo]
    system_proxy_url: str | None

    @property
    def has_detected_tunnel(self) -> bool:
        return bool(self.active_adapters or self.system_proxy_url)

    @property
    def summary_vi(self) -> str:
        parts: list[str] = []
        if self.active_adapters:
            ad = self.active_adapters[0]
            label = ad.description or ad.friendly_name
            parts.append(f"{label} ({', '.join(ad.ipv4_addresses[:1])})")
        if self.system_proxy_url:
            parts.append(f"System Proxy {self.system_proxy_url}")
        return " + ".join(parts) if parts else "Mạng Định Tuyến Hệ Thống"


@dataclass
class HmaInstallationStatus:
    installed: bool
    vpn_exe: Path | None
    openvpn_exe: Path | None
    active_adapter: NetAdapterInfo | None


# ----------------------------------------------------------------------
# Cross-Platform Network Adapter & VPN Tunnel Enumeration (Windows + macOS)
# ----------------------------------------------------------------------
if sys.platform == "win32":

    class _SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [
            ("lpSockaddr", ctypes.c_void_p),
            ("iSockaddrLength", ctypes.c_int),
        ]

    class _IP_ADAPTER_UNICAST_ADDRESS(ctypes.Structure):
        pass

    _IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
        ("Length", wintypes.ULONG),
        ("Flags", wintypes.DWORD),
        ("Next", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
        ("Address", _SOCKET_ADDRESS),
        ("PrefixOrigin", ctypes.c_int),
        ("SuffixOrigin", ctypes.c_int),
        ("DadState", ctypes.c_int),
        ("ValidLifetime", wintypes.ULONG),
        ("PreferredLifetime", wintypes.ULONG),
        ("LeaseLifetime", wintypes.ULONG),
        ("OnLinkPrefixLength", ctypes.c_ubyte),
    ]

    class _IP_ADAPTER_ADDRESSES(ctypes.Structure):
        pass

    _IP_ADAPTER_ADDRESSES._fields_ = [
        ("Length", wintypes.ULONG),
        ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(_IP_ADAPTER_ADDRESSES)),
        ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
        ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p),
        ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", wintypes.LPWSTR),
        ("Description", wintypes.LPWSTR),
        ("FriendlyName", wintypes.LPWSTR),
        ("PhysicalAddress", ctypes.c_ubyte * 8),
        ("PhysicalAddressLength", wintypes.DWORD),
        ("Flags", wintypes.DWORD),
        ("Mtu", wintypes.DWORD),
        ("IfType", wintypes.DWORD),
        ("OperStatus", ctypes.c_int),
    ]

    class _SOCKADDR_IN(ctypes.Structure):
        _fields_ = [
            ("sin_family", ctypes.c_ushort),
            ("sin_port", ctypes.c_ushort),
            ("sin_addr", ctypes.c_ubyte * 4),
            ("sin_zero", ctypes.c_char * 8),
        ]


def parse_macos_ifconfig(raw_text: str) -> list[NetAdapterInfo]:
    """
    Parse macOS `/sbin/ifconfig` output into `NetAdapterInfo` records.
    Identifies active VPN tunnel interfaces (`utun*`, `ipsec*`, `ppp*`, `wg*`, `tun*`, `tap*`)
    that are `UP` + `RUNNING` and carry a non-loopback IPv4 `inet` address (ignoring macOS's
    IPv6-only `fe80::` system `utun` interfaces).
    """
    adapters: list[NetAdapterInfo] = []
    cur_name = ""
    cur_flags = ""
    cur_ips: list[str] = []

    def _flush(idx_fallback: int) -> None:
        if not cur_name:
            return
        flag_tokens = {t.strip().upper() for t in cur_flags.split(",") if t.strip()}
        is_up = "UP" in flag_tokens and ("RUNNING" in flag_tokens or bool(cur_ips))
        try:
            if_idx = int(socket.if_nametoindex(cur_name))
        except Exception:
            if_idx = idx_fallback
        is_vpn_if = cur_name.startswith(("utun", "ipsec", "ppp", "wg", "tun", "tap"))
        desc = f"macOS VPN Tunnel ({cur_name})" if is_vpn_if else f"macOS Interface ({cur_name})"
        adapters.append(
            NetAdapterInfo(
                if_index=if_idx,
                adapter_name=cur_name,
                friendly_name=cur_name,
                description=desc,
                is_up=is_up,
                ipv4_addresses=list(cur_ips),
            )
        )

    hdr_re = re.compile(r"^([a-zA-Z0-9_]+):\s+flags=\d+<([^>]*)>")
    inet_re = re.compile(r"^\s*inet\s+(\d{1,3}(?:\.\d{1,3}){3})\b")

    seq = 100
    for line in (raw_text or "").splitlines():
        m_hdr = hdr_re.match(line)
        if m_hdr:
            _flush(seq)
            seq += 1
            cur_name = m_hdr.group(1)
            cur_flags = m_hdr.group(2)
            cur_ips = []
            continue
        m_ip = inet_re.match(line)
        if m_ip and cur_name:
            ip_val = m_ip.group(1)
            if not ip_val.startswith("127."):
                cur_ips.append(ip_val)
    _flush(seq)
    return adapters


def list_macos_net_adapters() -> list[NetAdapterInfo]:
    if sys.platform != "darwin":
        return []
    ifconfig_bin = "/sbin/ifconfig" if Path("/sbin/ifconfig").exists() else "ifconfig"
    try:
        proc = subprocess.run(
            [ifconfig_bin],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
            check=False,
        )
        if proc.returncode == 0:
            return parse_macos_ifconfig(proc.stdout.decode("utf-8", errors="replace"))
    except Exception:
        pass
    return []


def list_windows_net_adapters() -> list[NetAdapterInfo]:
    """Enumerate IPv4 network adapters on Windows (via iphlpapi) or macOS (via ifconfig)."""
    if sys.platform == "darwin":
        return list_macos_net_adapters()
    if sys.platform != "win32":
        return []

    AF_INET = 2
    GAA_FLAG_INCLUDE_PREFIX = 0x0010
    ERROR_BUFFER_OVERFLOW = 111
    ERROR_SUCCESS = 0
    IF_OPER_STATUS_UP = 1

    iphlpapi = ctypes.windll.iphlpapi
    size = wintypes.ULONG(32768)
    buf = ctypes.create_string_buffer(size.value)

    ret = iphlpapi.GetAdaptersAddresses(
        AF_INET,
        GAA_FLAG_INCLUDE_PREFIX,
        None,
        ctypes.byref(buf),
        ctypes.byref(size),
    )
    if ret == ERROR_BUFFER_OVERFLOW:
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(
            AF_INET,
            GAA_FLAG_INCLUDE_PREFIX,
            None,
            ctypes.byref(buf),
            ctypes.byref(size),
        )
    if ret != ERROR_SUCCESS:
        raise OSError(f"GetAdaptersAddresses failed with Win32 error {ret}")

    adapters: list[NetAdapterInfo] = []
    curr = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES))
    while curr:
        node = curr.contents
        ipv4s: list[str] = []
        ua = node.FirstUnicastAddress
        while ua:
            ua_node = ua.contents
            if ua_node.Address.lpSockaddr and ua_node.Address.iSockaddrLength >= ctypes.sizeof(_SOCKADDR_IN):
                sa = ctypes.cast(ua_node.Address.lpSockaddr, ctypes.POINTER(_SOCKADDR_IN)).contents
                if sa.sin_family == AF_INET:
                    ip_str = ".".join(str(b) for b in sa.sin_addr)
                    if not ip_str.startswith("127."):
                        ipv4s.append(ip_str)
            ua = ua_node.Next

        adapters.append(
            NetAdapterInfo(
                if_index=int(node.IfIndex),
                adapter_name=(node.AdapterName or b"").decode("ascii", errors="replace"),
                friendly_name=node.FriendlyName or "",
                description=node.Description or "",
                is_up=(int(node.OperStatus) == IF_OPER_STATUS_UP),
                ipv4_addresses=ipv4s,
            )
        )
        curr = node.Next
    return adapters


def detect_hma_installation(
    custom_hma_exe: str = "",
    custom_openvpn_exe: str = "",
) -> HmaInstallationStatus:
    vpn_exe: Path | None = None
    if custom_hma_exe and Path(custom_hma_exe).exists():
        vpn_exe = Path(custom_hma_exe)
    else:
        for p in DEFAULT_HMA_PATHS:
            if p.exists():
                vpn_exe = p
                break

    ovpn_exe: Path | None = None
    if custom_openvpn_exe and Path(custom_openvpn_exe).exists():
        ovpn_exe = Path(custom_openvpn_exe)
    else:
        for p in DEFAULT_HMA_OPENVPN_PATHS:
            if p.exists():
                ovpn_exe = p
                break

    active_hma: NetAdapterInfo | None = None
    for ad in list_windows_net_adapters():
        if ad.is_hma_candidate and ad.is_up and ad.ipv4_addresses:
            active_hma = ad
            break

    return HmaInstallationStatus(
        installed=(vpn_exe is not None or ovpn_exe is not None),
        vpn_exe=vpn_exe,
        openvpn_exe=ovpn_exe,
        active_adapter=active_hma,
    )


def parse_macos_scutil_proxy(raw_text: str, ignore_local_port: int = 0) -> str | None:
    """
    Parse macOS `/usr/sbin/scutil --proxy` output to detect active SOCKS5 or HTTP/HTTPS
    System Proxy (ClashX, Clash Verge Rev, V2RayU, Surge, Shadowrocket, Proxifier, NekoBox).
    """
    kv: dict[str, str] = {}
    for line in (raw_text or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv[k.strip()] = v.strip()

    candidates: list[str] = []
    if kv.get("SOCKSEnable") == "1" and kv.get("SOCKSProxy") and kv.get("SOCKSPort"):
        candidates.append(f"socks5://{kv['SOCKSProxy']}:{kv['SOCKSPort']}")
    if kv.get("HTTPSEnable") == "1" and kv.get("HTTPSProxy") and kv.get("HTTPSPort"):
        candidates.append(f"http://{kv['HTTPSProxy']}:{kv['HTTPSPort']}")
    if kv.get("HTTPEnable") == "1" and kv.get("HTTPProxy") and kv.get("HTTPPort"):
        candidates.append(f"http://{kv['HTTPProxy']}:{kv['HTTPPort']}")

    for cand in candidates:
        if ignore_local_port > 0 and cand.rstrip("/").endswith(f":{ignore_local_port}"):
            continue
        return cand
    return None


def detect_macos_system_proxy(ignore_local_port: int = 0) -> str | None:
    if sys.platform != "darwin":
        return None
    scutil_bin = "/usr/sbin/scutil" if Path("/usr/sbin/scutil").exists() else "scutil"
    try:
        proc = subprocess.run(
            [scutil_bin, "--proxy"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            check=False,
        )
        if proc.returncode == 0:
            return parse_macos_scutil_proxy(
                proc.stdout.decode("utf-8", errors="replace"),
                ignore_local_port=ignore_local_port,
            )
    except Exception:
        pass
    return None


def detect_windows_system_proxy(ignore_local_port: int = 0) -> str | None:
    """
    Detect active OS System Proxy on Windows (HKCU Registry) or macOS (`scutil --proxy`).
    Ignores `ignore_local_port` to prevent self-looping into our own internal SOCKS5h bridge.
    """
    if sys.platform == "darwin":
        return detect_macos_system_proxy(ignore_local_port=ignore_local_port)
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None
            raw_srv, _ = winreg.QueryValueEx(key, "ProxyServer")
            srv = str(raw_srv or "").strip()
            if not srv:
                return None
    except OSError:
        return None

    chosen = ""
    if ";" in srv or "=" in srv:
        mapping: dict[str, str] = {}
        for part in srv.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                mapping[k.strip().lower()] = v.strip()
        if mapping.get("socks"):
            val = mapping["socks"]
            chosen = val if "://" in val else f"socks5://{val}"
        elif mapping.get("https"):
            val = mapping["https"]
            chosen = val if "://" in val else f"http://{val}"
        elif mapping.get("http"):
            val = mapping["http"]
            chosen = val if "://" in val else f"http://{val}"
    else:
        chosen = srv if "://" in srv else f"http://{srv}"

    if not chosen:
        return None
    if ignore_local_port > 0 and chosen.rstrip("/").endswith(f":{ignore_local_port}"):
        return None
    return chosen


def detect_universal_vpn_status(ignore_local_port: int = 0) -> UniversalVpnStatus:
    """Detect any active Windows VPN virtual adapter and/or Windows System Proxy."""
    vpn_ads = [
        ad
        for ad in list_windows_net_adapters()
        if ad.is_up and ad.ipv4_addresses and ad.is_any_vpn_candidate
    ]
    sys_prx = detect_windows_system_proxy(ignore_local_port=ignore_local_port)
    return UniversalVpnStatus(active_adapters=vpn_ads, system_proxy_url=sys_prx)


def apply_interface_pin(sock: socket.socket, if_index: int | None) -> None:
    """Pin an IPv4 socket on Windows (`IP_UNICAST_IF`) or macOS (`IP_BOUND_IF`) to egress via `if_index`."""
    if if_index is None or if_index <= 0:
        return
    if sys.platform == "win32":
        # Winsock2 IP_UNICAST_IF expects interface index in network byte order (big-endian 32-bit)
        sock.setsockopt(IPPROTO_IP, IP_UNICAST_IF, struct.pack("!I", int(if_index)))
    elif sys.platform == "darwin":
        # Darwin BSD IP_BOUND_IF (25) expects interface index in host byte order (native uint32)
        sock.setsockopt(IPPROTO_IP, DARWIN_IP_BOUND_IF, struct.pack("I", int(if_index)))


_UNROUTABLE_PIN_WINERRORS = frozenset({10049, 10051, 10065, 1231, 1232})
_UNROUTABLE_PIN_ERRNOS = frozenset({
    errno.ENETUNREACH,
    errno.EHOSTUNREACH,
    errno.EADDRNOTAVAIL,
    errno.ENXIO,
    errno.EINVAL,
})


_DOH_SERVERS: dict[str, str] = {
    "1.1.1.1": "cloudflare-dns.com",
    "1.0.0.1": "cloudflare-dns.com",
    "8.8.8.8": "dns.google",
    "8.8.4.4": "dns.google",
}


async def open_pinned_tcp_connection(
    host_ip: str,
    port: int,
    *,
    if_index: int | None = None,
    timeout_sec: float = 10.0,
    ssl_hostname: str | None = None,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Open an asyncio TCP (or TLS) connection pinned to `if_index` via Winsock2 IP_UNICAST_IF.
    If HMA is operating in WFP process-based Split Tunneling mode (where the virtual
    adapter has no OS FIB default route, raising WSAENETUNREACH 10051/10065), transparently
    falls back to a process-owned socket so HMA's WFP driver redirects the app while
    Kill Switch still verifies the exit IP is Singapore (`SG`).
    """
    loop = asyncio.get_running_loop()
    ssl_ctx = ssl.create_default_context() if ssl_hostname else None
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setblocking(False)
    try:
        apply_interface_pin(sock, if_index)
        await asyncio.wait_for(loop.sock_connect(sock, (host_ip, int(port))), timeout=timeout_sec)
        if ssl_ctx is not None:
            return await asyncio.wait_for(
                asyncio.open_connection(sock=sock, ssl=ssl_ctx, server_hostname=ssl_hostname),
                timeout=timeout_sec,
            )
        return await asyncio.open_connection(sock=sock)
    except OSError as exc:
        sock.close()
        win_err = getattr(exc, "winerror", None)
        err_no = getattr(exc, "errno", None)
        if if_index is not None and (win_err in _UNROUTABLE_PIN_WINERRORS or err_no in _UNROUTABLE_PIN_ERRNOS):
            logger.debug(
                "IP_UNICAST_IF (ifIndex=%s) raised WinError %s (WFP Split Tunnel mode); "
                "retrying via process-routed socket",
                if_index,
                win_err,
            )
            fallback_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            fallback_sock.setblocking(False)
            try:
                await asyncio.wait_for(
                    loop.sock_connect(fallback_sock, (host_ip, int(port))),
                    timeout=timeout_sec,
                )
                if ssl_ctx is not None:
                    return await asyncio.wait_for(
                        asyncio.open_connection(
                            sock=fallback_sock,
                            ssl=ssl_ctx,
                            server_hostname=ssl_hostname,
                        ),
                        timeout=timeout_sec,
                    )
                return await asyncio.open_connection(sock=fallback_sock)
            except BaseException:
                fallback_sock.close()
                raise
        raise
    except BaseException:
        sock.close()
        raise


def _build_dns_a_query(domain: str, tx_id: int) -> bytes:
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)  # Standard recursive query
    qname = bytearray()
    for label in domain.strip(".").split("."):
        enc = label.encode("idna")
        qname.append(len(enc))
        qname.extend(enc)
    qname.append(0)
    question = bytes(qname) + struct.pack("!HH", 1, 1)  # QTYPE=A (1), QCLASS=IN (1)
    payload = header + question
    return struct.pack("!H", len(payload)) + payload  # RFC 1035 2-byte TCP length prefix


def _skip_dns_name(buf: bytes, offset: int) -> int:
    while offset < len(buf):
        length = buf[offset]
        if length == 0:
            return offset + 1
        if (length & 0xC0) == 0xC0:
            return offset + 2
        offset += 1 + length
    return offset


def _parse_dns_a_response(buf: bytes, expected_tx_id: int) -> str | None:
    if len(buf) < 12:
        return None
    tx_id, flags, qdcount, ancount, _ns, _ar = struct.unpack("!HHHHHH", buf[:12])
    if tx_id != expected_tx_id or (flags & 0x000F) != 0 or ancount == 0:
        return None
    offset = 12
    for _ in range(qdcount):
        offset = _skip_dns_name(buf, offset) + 4
    for _ in range(ancount):
        offset = _skip_dns_name(buf, offset)
        if offset + 10 > len(buf):
            return None
        rtype, rclass, _ttl, rdlen = struct.unpack("!HHIH", buf[offset : offset + 10])
        offset += 10
        if rtype == 1 and rclass == 1 and rdlen == 4 and offset + 4 <= len(buf):
            return ".".join(str(b) for b in buf[offset : offset + 4])
        offset += rdlen
    return None


async def resolve_dns_over_pinned_tcp(
    domain: str,
    *,
    if_index: int | None = None,
    nameservers: tuple[str, ...] = ("1.1.1.1", "8.8.8.8"),
    timeout_sec: float = 6.0,
) -> str:
    """
    Resolve IPv4 A record strictly over the pinned HMA tunnel (Winsock2 IP_UNICAST_IF),
    bypassing Windows svchost.exe (Dnscache) so Split Tunneling NEVER leaks DNS.

    Uses RFC 8484 DNS-over-HTTPS (`POST /dns-query` over TLS port 443) first when `ns` is a known
    DoH endpoint (`1.1.1.1` / `8.8.8.8`) because HMA WireGuard's WFP DNS-leak firewall drops
    direct port-53 packets to external DNS servers while passing TLS :443 cleanly. Falls back to
    RFC 1035 DNS-over-TCP port 53 if DoH fails or custom nameservers are used.
    """
    # Fast-path if already an IPv4 literal
    try:
        socket.inet_aton(domain)
        return domain
    except OSError:
        pass

    last_err = f"Unable to resolve {domain}"

    # 1. Primary path: RFC 8484 DNS-over-HTTPS over pinned TLS :443
    for ns in nameservers:
        sni = _DOH_SERVERS.get(ns)
        if not sni:
            continue
        tx_id = random.randint(1, 0xFFFF)
        wire = _build_dns_a_query(domain, tx_id)[2:]
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await open_pinned_tcp_connection(
                ns,
                443,
                if_index=if_index,
                timeout_sec=min(timeout_sec, 4.0),
                ssl_hostname=sni,
            )
            http_req = (
                f"POST /dns-query HTTP/1.0\r\n"
                f"Host: {sni}\r\n"
                f"Content-Type: application/dns-message\r\n"
                f"Accept: application/dns-message\r\n"
                f"Content-Length: {len(wire)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii") + wire
            writer.write(http_req)
            await writer.drain()
            raw_resp = await asyncio.wait_for(reader.read(8192), timeout=min(timeout_sec, 4.0))
            if b"\r\n\r\n" in raw_resp:
                hdr_bytes, body = raw_resp.split(b"\r\n\r\n", 1)
                hdr_txt = hdr_bytes.decode("latin-1", errors="ignore")
                if " 200 " in hdr_txt.splitlines()[0]:
                    for line in hdr_txt.splitlines()[1:]:
                        if line.lower().startswith("content-length:"):
                            clen = int(line.split(":", 1)[1].strip())
                            body = body[:clen]
                            break
                    ip = _parse_dns_a_response(body, tx_id)
                    if ip:
                        return ip
            last_err = f"No A record in DoH response from {ns} ({sni}) for {domain}"
        except Exception as exc:
            last_err = f"DoH via {ns}:443 failed: {exc}"
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    # 2. Secondary fallback: RFC 1035 DNS-over-TCP port 53
    for ns in nameservers:
        tx_id = random.randint(1, 0xFFFF)
        pkt = _build_dns_a_query(domain, tx_id)
        writer = None
        try:
            reader, writer = await open_pinned_tcp_connection(
                ns,
                53,
                if_index=if_index,
                timeout_sec=min(timeout_sec, 3.0),
            )
            writer.write(pkt)
            await writer.drain()
            resp_len_bytes = await asyncio.wait_for(reader.readexactly(2), timeout=min(timeout_sec, 3.0))
            resp_len = struct.unpack("!H", resp_len_bytes)[0]
            resp_body = await asyncio.wait_for(reader.readexactly(resp_len), timeout=min(timeout_sec, 3.0))
            ip = _parse_dns_a_response(resp_body, tx_id)
            if ip:
                return ip
            last_err = f"No A record in DNS response from {ns} for {domain}"
        except Exception as exc:
            last_err = f"DNS-over-TCP via {ns} failed: {exc}"
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    # 3. Universal VPN fallback (only when not interface-pinned, e.g. Clash Fake-IP TUN / custom VPN DNS)
    if if_index is None:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                domain,
                None,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
            for info in infos:
                addr = info[4][0]
                if addr:
                    return str(addr)
        except Exception as exc:
            last_err = f"OS VPN resolver fallback failed: {exc}"

    raise OSError(last_err)


async def open_via_upstream_proxy(
    upstream_proxy_url: str,
    target_host: str,
    target_port: int,
    timeout_sec: float = 12.0,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Tunnel a TCP stream through an active Windows System Proxy (HTTP CONNECT or SOCKS5)."""
    from urllib.parse import urlparse

    parsed = urlparse(upstream_proxy_url)
    scheme = (parsed.scheme or "http").lower()
    p_host = parsed.hostname or "127.0.0.1"
    p_port = int(parsed.port or (1080 if scheme.startswith("socks") else 8080))

    reader, writer = await asyncio.wait_for(asyncio.open_connection(p_host, p_port), timeout=timeout_sec)
    try:
        if scheme.startswith("socks"):
            writer.write(b"\x05\x01\x00")
            await writer.drain()
            greet = await asyncio.wait_for(reader.readexactly(2), timeout=timeout_sec)
            if greet != b"\x05\x00":
                raise OSError("Upstream SOCKS5 proxy rejected no-auth greeting")
            host_bytes = target_host.encode("idna")
            req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", int(target_port))
            writer.write(req)
            await writer.drain()
            rep = await asyncio.wait_for(reader.readexactly(4), timeout=timeout_sec)
            if rep[1] != 0x00:
                raise OSError(f"Upstream SOCKS5 CONNECT failed with code {rep[1]}")
            atyp = rep[3]
            if atyp == 0x01:
                await asyncio.wait_for(reader.readexactly(6), timeout=timeout_sec)
            elif atyp == 0x03:
                blen = (await asyncio.wait_for(reader.readexactly(1), timeout=timeout_sec))[0]
                await asyncio.wait_for(reader.readexactly(blen + 2), timeout=timeout_sec)
            elif atyp == 0x04:
                await asyncio.wait_for(reader.readexactly(18), timeout=timeout_sec)
            return reader, writer

        connect_req = (
            f"CONNECT {target_host}:{int(target_port)} HTTP/1.1\r\n"
            f"Host: {target_host}:{int(target_port)}\r\n"
            f"Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode("ascii")
        writer.write(connect_req)
        await writer.drain()
        hdr = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout_sec)
        status_line = hdr.decode("iso-8859-1", errors="replace").splitlines()[0]
        if " 200 " not in status_line and not status_line.endswith(" 200"):
            raise OSError(f"Upstream HTTP CONNECT rejected: {status_line}")
        return reader, writer
    except BaseException:
        writer.close()
        raise


DnsResolverFn = Callable[[str, int | None], "asyncio.Future[str] | object"]


class InterfaceBoundSocks5Server:
    """
    Local 127.0.0.1 SOCKS5/SOCKS5h proxy server that pins all outbound TCP & DNS-over-TCP
    connections to the active HMA interface `if_index` (or python.exe Split Tunnel).
    Allows curl_cffi and Patchright to use `socks5h://127.0.0.1:{port}` uniformly in HMA mode!
    """

    def __init__(
        self,
        listen_host: str = "127.0.0.1",
        listen_port: int = 10808,
        if_index_getter: Callable[[], int | None] | None = None,
        dns_resolver: Callable[[str, int | None], asyncio.Future[str]] | None = None,
        upstream_proxy_getter: Callable[[], str | None] | None = None,
    ) -> None:
        self.listen_host = listen_host
        self.listen_port = listen_port
        self._if_index_getter = if_index_getter or (lambda: None)
        self._dns_resolver = dns_resolver
        self._upstream_proxy_getter = upstream_proxy_getter or (lambda: None)
        self._server: asyncio.Server | None = None

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.listen_port

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    async def start(self) -> int:
        if self.is_running:
            return self.bound_port
        try:
            self._server = await asyncio.start_server(
                self._handle_client,
                host=self.listen_host,
                port=self.listen_port,
            )
        except OSError:
            # If configured port is temporarily occupied, bind an ephemeral local port cleanly
            self._server = await asyncio.start_server(
                self._handle_client,
                host=self.listen_host,
                port=0,
            )
        logger.info(
            "HMA Local SOCKS5h Bridge started on %s:%d",
            self.listen_host,
            self.bound_port,
        )
        return self.bound_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        remote_writer: asyncio.StreamWriter | None = None
        try:
            greeting = await asyncio.wait_for(client_reader.readexactly(2), timeout=10.0)
            if greeting[0] != 0x05:
                return
            await asyncio.wait_for(client_reader.readexactly(greeting[1]), timeout=10.0)
            client_writer.write(b"\x05\x00")
            await client_writer.drain()

            req_hdr = await asyncio.wait_for(client_reader.readexactly(4), timeout=10.0)
            ver, cmd, _rsv, atyp = req_hdr
            if ver != 0x05 or cmd != 0x01:  # Only CONNECT (0x01)
                client_writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
                return

            if_index = self._if_index_getter()
            upstream_proxy = self._upstream_proxy_getter() if if_index is None else None
            raw_domain: str | None = None
            target_ip: str | None = None

            if atyp == 0x01:
                raw_ip = await client_reader.readexactly(4)
                target_ip = ".".join(str(b) for b in raw_ip)
            elif atyp == 0x03:
                dlen = (await client_reader.readexactly(1))[0]
                raw_domain = (await client_reader.readexactly(dlen)).decode("idna")
                if not upstream_proxy:
                    if self._dns_resolver is not None:
                        target_ip = await self._dns_resolver(raw_domain, if_index)  # type: ignore[misc]
                    else:
                        target_ip = await resolve_dns_over_pinned_tcp(raw_domain, if_index=if_index)
            else:
                client_writer.write(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
                return

            target_port = struct.unpack("!H", await client_reader.readexactly(2))[0]

            remote_reader: asyncio.StreamReader | None = None
            if upstream_proxy:
                try:
                    remote_reader, remote_writer = await open_via_upstream_proxy(
                        upstream_proxy,
                        raw_domain or target_ip or "",
                        target_port,
                        timeout_sec=15.0,
                    )
                except OSError:
                    # Stale Windows System Proxy entry -> fall back to active OS VPN tunnel
                    remote_reader = None
                    remote_writer = None

            if remote_reader is None or remote_writer is None:
                if target_ip is None and raw_domain is not None:
                    if self._dns_resolver is not None:
                        target_ip = await self._dns_resolver(raw_domain, if_index)  # type: ignore[misc]
                    else:
                        target_ip = await resolve_dns_over_pinned_tcp(raw_domain, if_index=if_index)
                assert target_ip is not None
                remote_reader, remote_writer = await open_pinned_tcp_connection(
                    target_ip,
                    target_port,
                    if_index=if_index,
                    timeout_sec=15.0,
                )

            client_writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack("!H", self.bound_port))
            await client_writer.drain()

            await asyncio.gather(
                self._pipe(client_reader, remote_writer),
                self._pipe(remote_reader, client_writer),
            )
        except Exception:
            try:
                client_writer.write(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
            except Exception:
                pass
        finally:
            if remote_writer is not None:
                remote_writer.close()
            client_writer.close()

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await reader.read(32768)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except Exception:
            pass
        finally:
            try:
                if writer.can_write_eof():
                    writer.write_eof()
            except Exception:
                pass


def build_isolated_ovpn_config(
    raw_ovpn_text: str,
    auth_file_path: Path | None = None,
    high_metric: int = 5000,
) -> str:
    """
    Sanitize an HMA .ovpn configuration so OpenVPN does NOT hijack host Windows default routes
    or block host DNS, installing only a high-metric (5000) fallback route on the VPN adapter
    that `IP_UNICAST_IF` sockets can traverse cleanly!
    """
    stripped_prefixes = (
        "redirect-gateway",
        "block-outside-dns",
        "auth-user-pass",
        "route-nopull",
    )
    out_lines: list[str] = []
    for line in raw_ovpn_text.splitlines():
        s = line.strip()
        lower = s.lower()
        if any(lower.startswith(p) for p in stripped_prefixes):
            continue
        out_lines.append(line)

    out_lines.append("route-nopull")
    out_lines.append(f"route-metric {int(high_metric)}")
    out_lines.append(f"route 0.0.0.0 0.0.0.0 vpn_gateway {int(high_metric)}")
    if auth_file_path is not None:
        out_lines.append(f'auth-user-pass "{auth_file_path.as_posix()}"')
    return "\n".join(out_lines) + "\n"


class HmaOpenVpnRunner:
    """Manages isolated OpenVPN background process using HMA's bundled openvpn.exe."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._proc: asyncio.subprocess.Process | None = None
        self._log_task: asyncio.Task[None] | None = None
        self._ovpn_cursor: int = 0
        self.baseline_adapter_indices: set[int] = set()

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(
        self,
        openvpn_exe: Path,
        ovpn_files: list[Path],
        username: str = "",
        password: str = "",
    ) -> bool:
        if not openvpn_exe.exists():
            logger.error("OpenVPN binary not found at %s", openvpn_exe)
            return False
        if not ovpn_files:
            logger.error("No Singapore .ovpn files configured in %s", self.work_dir)
            return False

        await self.stop()
        self.baseline_adapter_indices = {
            a.if_index for a in list_windows_net_adapters() if a.is_up and a.ipv4_addresses
        }

        chosen = ovpn_files[self._ovpn_cursor % len(ovpn_files)]
        self._ovpn_cursor += 1

        auth_file: Path | None = None
        if username:
            auth_file = self.work_dir / ".hma_ovpn_auth.txt"
            auth_file.write_text(f"{username}\n{password}\n", encoding="utf-8")

        sanitized_text = build_isolated_ovpn_config(
            chosen.read_text(encoding="utf-8", errors="replace"),
            auth_file_path=auth_file,
        )
        runtime_ovpn = self.work_dir / "_isolated_active.ovpn"
        runtime_ovpn.write_text(sanitized_text, encoding="utf-8")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._proc = await asyncio.create_subprocess_exec(
            str(openvpn_exe),
            "--config",
            str(runtime_ovpn),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=creationflags,
        )
        self._log_task = asyncio.create_task(self._consume_logs(self._proc))

        # Wait up to 15s for the isolated HMA adapter to come UP with an IPv4 address
        for _ in range(30):
            if self._proc.returncode is not None:
                return False
            if self.find_isolated_if_index() is not None:
                return True
            await asyncio.sleep(0.5)
        return self.is_running

    def find_isolated_if_index(self) -> int | None:
        for ad in list_windows_net_adapters():
            if not ad.is_up or not ad.ipv4_addresses:
                continue
            if ad.if_index not in self.baseline_adapter_indices and ad.is_hma_candidate:
                return ad.if_index
        for ad in list_windows_net_adapters():
            if ad.is_hma_candidate and ad.is_up and ad.ipv4_addresses:
                return ad.if_index
        return None

    async def _consume_logs(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stdout is None:
            return
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                logger.info("[HMA-OpenVPN] %s", line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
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


def launch_hma_gui(custom_hma_exe: str = "") -> bool:
    """Launch installed HMA VPN app or macOS Network VPN Settings."""
    status = detect_hma_installation(custom_hma_exe=custom_hma_exe)
    if sys.platform == "darwin":
        if status.vpn_exe is not None and status.vpn_exe.exists():
            subprocess.Popen(["open", str(status.vpn_exe)])  # noqa: S603, S607
            return True
        # Open macOS System Settings -> Network / VPN panel directly so user can connect any VPN!
        subprocess.Popen(["open", "x-apple.systempreferences:com.apple.Network-Settings.extension"])  # noqa: S603, S607
        return True
    if status.vpn_exe is None or not status.vpn_exe.exists():
        return False
    if sys.platform == "win32":
        os.startfile(str(status.vpn_exe))  # noqa: S606
        return True
    return False
