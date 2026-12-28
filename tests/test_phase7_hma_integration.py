from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from curl_cffi.requests import AsyncSession

from core.config import DEFAULT_CONFIG_PATH, load_config
from core.database import Account, Database
from core.hma_manager import (
    InterfaceBoundSocks5Server,
    NetAdapterInfo,
    build_isolated_ovpn_config,
    detect_hma_installation,
    list_windows_net_adapters,
)
from core.vpn_manager import IpCheckResult, KillSwitchError, VpnManager


def test_default_studio_config_uses_any_vpn_provider_and_exact_inf_matching() -> None:
    studio_cfg = load_config(DEFAULT_CONFIG_PATH)
    assert studio_cfg.vpn.provider == "any_vpn"
    assert studio_cfg.vpn.block_vn_exit is True
    assert studio_cfg.vpn.enforce_mandatory_vpn is True

    # Exact DeviceDesc strings extracted from C:\Program Files\Privax\HMA VPN\*\*.inf
    for desc in (
        "HMA VPN Wintun Adapter",
        "HMA VPN WireGuard Adapter",
        "HMA VPN OpenVPN Data Channel Offload",
    ):
        ad = NetAdapterInfo(
            if_index=42,
            adapter_name="{GUID}",
            friendly_name="Local Area Connection",
            description=desc,
            is_up=True,
            ipv4_addresses=["10.200.0.2"],
        )
        assert ad.is_hma_candidate is True, f"Should match real HMA INF description: {desc}"

    # Non-HMA virtual adapters (like Tailscale on this machine) must NEVER match
    for non_hma_desc in (
        "Tailscale Tunnel",
        "Hyper-V Virtual Ethernet Adapter (vEthernet WSL)",
        "VMware Virtual Ethernet Adapter for VMnet8",
    ):
        other = NetAdapterInfo(
            if_index=37,
            adapter_name="{GUID-OTHER}",
            friendly_name="Tailscale",
            description=non_hma_desc,
            is_up=True,
            ipv4_addresses=["100.64.0.1"],
        )
        assert other.is_hma_candidate is False, f"Must exclude non-HMA adapter: {non_hma_desc}"


async def test_compare_direct_vs_vpn_distinguishes_split_vs_full_hma_modes(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = False
    cfg.vpn.provider = "hma_app"

    mode = {"direct_ip": "14.161.22.99", "direct_cc": "VN", "vpn_ip": "185.213.80.44", "vpn_cc": "SG"}

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        if proxy_url is None:
            return IpCheckResult(ok=True, ip=mode["direct_ip"], country_code=mode["direct_cc"], via_proxy="DIRECT")
        return IpCheckResult(ok=True, ip=mode["vpn_ip"], country_code=mode["vpn_cc"], via_proxy=proxy_url)

    vpn = VpnManager(cfg, ip_probe=fake_probe)

    # 1. HMA Split Tunneling active (Host stays VN, Tool exits SG)
    c_split = await vpn.compare_direct_vs_vpn()
    assert c_split["sg_safe"] is True
    assert c_split["isolated"] is True
    assert c_split["routing_mode"] == "SPLIT_ISOLATED"

    # 2. HMA Full VPN active (Both Host and Tool exit SG)
    mode["direct_ip"] = "185.213.80.44"
    mode["direct_cc"] = "SG"
    c_full = await vpn.compare_direct_vs_vpn()
    assert c_full["sg_safe"] is True
    assert c_full["routing_mode"] == "FULL_VPN_SG"

    # 3. HMA Disconnected (Tool exits VN -> Unsafe!)
    mode["direct_ip"] = "14.161.22.99"
    mode["direct_cc"] = "VN"
    mode["vpn_ip"] = "14.161.22.99"
    mode["vpn_cc"] = "VN"
    c_unsafe = await vpn.compare_direct_vs_vpn()
    assert c_unsafe["sg_safe"] is False
    assert c_unsafe["routing_mode"] == "UNSAFE"


def test_live_windows_adapter_enumeration_and_hma_detection() -> None:
    adapters = list_windows_net_adapters()
    assert len(adapters) >= 1
    up_adapters = [a for a in adapters if a.is_up and a.ipv4_addresses]
    assert len(up_adapters) >= 1

    hma = detect_hma_installation()
    # If HMA is installed on this Windows machine, verify both binaries are found
    if Path(r"C:\Program Files\Privax\HMA VPN\Vpn.exe").exists():
        assert hma.installed is True
        assert hma.vpn_exe is not None and hma.vpn_exe.exists()
        assert hma.openvpn_exe is not None and hma.openvpn_exe.exists()


def test_isolated_hma_ovpn_config_sanitizer_prevents_default_route_hijack(tmp_path: Path) -> None:
    raw_hma_ovpn = """
client
dev tun
proto udp
remote sg-1.hma.rocks 1194
redirect-gateway def1 bypass-dhcp
block-outside-dns
auth-user-pass
cipher AES-256-GCM
"""
    auth_txt = tmp_path / "auth.txt"
    clean = build_isolated_ovpn_config(raw_hma_ovpn, auth_file_path=auth_txt, high_metric=5000)

    assert "redirect-gateway" not in clean
    assert "block-outside-dns" not in clean
    assert "route-nopull" in clean
    assert "route-metric 5000" in clean
    assert "route 0.0.0.0 0.0.0.0 vpn_gateway 5000" in clean
    assert f'auth-user-pass "{auth_txt.as_posix()}"' in clean


async def test_interface_bound_socks5_server_remote_dns_and_tcp_forwarding() -> None:
    """
    Verify InterfaceBoundSocks5Server accepts socks5h:// from curl_cffi, resolves ATYP=0x03
    domains via its pinned DNS callback (never leaking to Windows Dnscache), and forwards HTTP.
    """
    resolved_domains: list[str] = []

    async def handle_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            body = b'{"ip":"185.213.80.44","country_code":"SG","org":"HMA Singapore Node"}'
            resp = (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    http_srv = await asyncio.start_server(handle_http, "127.0.0.1", 0)
    http_port = http_srv.sockets[0].getsockname()[1]

    async def fake_pinned_dns(domain: str, _if_index: int | None) -> str:
        resolved_domains.append(domain)
        return "127.0.0.1"

    bridge = InterfaceBoundSocks5Server(
        listen_host="127.0.0.1",
        listen_port=0,
        if_index_getter=lambda: None,
        dns_resolver=fake_pinned_dns,  # type: ignore[arg-type]
    )
    socks_port = await bridge.start()

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=f"socks5h://127.0.0.1:{socks_port}",
            timeout=10,
        ) as session:
            resp = await session.get(f"http://hma-check.sg-remote.invalid:{http_port}/geo")
            assert resp.status_code == 200
            data = resp.json()
            assert data["country_code"] == "SG"
            assert data["ip"] == "185.213.80.44"
        assert resolved_domains == ["hma-check.sg-remote.invalid"]
    finally:
        await bridge.stop()
        http_srv.close()
        await http_srv.wait_closed()


async def test_hma_account_switch_ip_rotation_guard(tmp_path: Path) -> None:
    """
    Verify Anti-Collision IP Rotation Guard in HMA mode:
      - Account 1 uses SG IP 185.213.80.10 -> allowed.
      - Account 2 switches in while IP is still 185.213.80.10 -> blocked if IP doesn't rotate!
      - Once HMA IP Shuffle rotates to 185.213.80.77 -> Account 2 is allowed and Kill Switch releases!
    """
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = False
    cfg.vpn.provider = "hma_app"
    cfg.vpn.rotate_ip_on_account_switch = True
    cfg.vpn.ip_rotation_timeout_sec = 0.15  # type: ignore[assignment]

    db = Database(cfg.db_path)
    db.init_db()

    state = {"ip": "185.213.80.10", "country": "SG"}

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        assert proxy_url is not None and proxy_url.startswith("socks5h://")
        return IpCheckResult(
            ok=True,
            ip=state["ip"],
            country_code=state["country"],
            via_proxy=proxy_url,
        )

    vpn = VpnManager(cfg, db=db, ip_probe=fake_probe)
    vpn.ip_rotation_poll_sec = 0.04

    try:
        with db.session() as sess:
            a1 = Account(email="hma_acc1@example.com", credits_remaining=50)
            a2 = Account(email="hma_acc2@example.com", credits_remaining=50)
            sess.add_all([a1, a2])
            sess.commit()

        # Account 1 succeeds on 185.213.80.10
        r1 = await vpn.ensure_safe_exit(account=a1)
        assert r1.ip == "185.213.80.10"
        assert vpn.kill_switch_active is False

        # Same Account 1 making another call on the same IP is allowed
        r1_again = await vpn.ensure_safe_exit(account=a1)
        assert r1_again.ip == "185.213.80.10"

        # Switching to Account 2 while IP is STILL 185.213.80.10 must block after timeout!
        with pytest.raises(KillSwitchError, match="IP Rotation Guard"):
            await vpn.ensure_safe_exit(account=a2)
        assert vpn.kill_switch_active is True

        # Now simulate HMA IP Shuffle changing IP mid-wait to 185.213.80.77!
        cfg.vpn.ip_rotation_timeout_sec = 2

        async def delayed_shuffle() -> None:
            await asyncio.sleep(0.06)
            state["ip"] = "185.213.80.77"

        shuffle_task = asyncio.create_task(delayed_shuffle())
        r2 = await vpn.ensure_safe_exit(account=a2)
        await shuffle_task

        assert r2.ip == "185.213.80.77"
        assert vpn.kill_switch_active is False
    finally:
        await vpn.shutdown()
        db.dispose()
