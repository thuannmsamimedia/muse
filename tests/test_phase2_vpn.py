from __future__ import annotations

import asyncio
import json
import socket
import struct
from pathlib import Path
from typing import Any

import pytest

from core.config import load_config
from core.crypto import CryptoManager
from core.database import Account, Database, Proxy
from core.vpn_manager import (
    IpCheckResult,
    KillSwitchError,
    VpnManager,
    build_isolated_singbox_config,
    ensure_socks5h_url,
    parse_outbound_profile,
    validate_singbox_isolation,
)


def test_parse_all_four_vpn_protocols_and_enforce_no_tun(tmp_path: Path) -> None:
    # 1. VLESS Reality/WS
    vless = parse_outbound_profile(
        "vless://11111111-2222-3333-4444-555555555555@sg1.node.example:443"
        "?security=reality&sni=www.cloudflare.com&fp=chrome&pbk=PUBKEY123&sid=abcd&type=tcp#SG-VLESS"
    )
    assert vless["type"] == "vless"
    assert vless["server"] == "sg1.node.example"
    assert vless["tls"]["reality"]["public_key"] == "PUBKEY123"

    # 2. Trojan WS
    trojan = parse_outbound_profile(
        "trojan://s3cr3t@sg2.node.example:443?sni=sg2.node.example&type=ws&path=%2Fws#SG-Trojan"
    )
    assert trojan["type"] == "trojan"
    assert trojan["transport"]["type"] == "ws"
    assert trojan["transport"]["path"] == "/ws"

    # 3. Shadowsocks SIP002
    ss = parse_outbound_profile("ss://YWVzLTI1Ni1nY206cGFzc3dvcmQxMjM=@103.253.145.10:8388#SG-SS")
    assert ss["type"] == "shadowsocks"
    assert ss["method"] == "aes-256-gcm"
    assert ss["password"] == "password123"
    assert ss["server_port"] == 8388

    # 4. WireGuard .conf
    wg_conf = """
[Interface]
PrivateKey = WG_PRIV_KEY_BASE64
Address = 10.66.66.2/32
MTU = 1420

[Peer]
PublicKey = WG_PUB_KEY_BASE64
Endpoint = 185.201.8.88:51820
Reserved = 12, 34, 56
"""
    wg = parse_outbound_profile(wg_conf)
    assert wg["type"] == "wireguard"
    assert wg["server"] == "185.201.8.88"
    assert wg["reserved"] == [12, 34, 56]

    # Build singbox_config.json and verify strictly SOCKS5 127.0.0.1 with NO TUN / NO System Proxy
    cfg = build_isolated_singbox_config(vless, socks_host="127.0.0.1", socks_port=10808)
    assert len(cfg["inbounds"]) == 1
    inbound = cfg["inbounds"][0]
    assert inbound["type"] == "socks"
    assert inbound["listen"] == "127.0.0.1"
    assert inbound["listen_port"] == 10808
    assert inbound["set_system_proxy"] is False
    assert cfg["route"]["final"] == "sg-out"

    # Attempting to sneak TUN or set_system_proxy=True must fail validation
    bad_tun = json.loads(json.dumps(cfg))
    bad_tun["inbounds"].append({"type": "tun", "tag": "tun-in"})
    with pytest.raises(ValueError, match="TUN"):
        validate_singbox_isolation(bad_tun)

    bad_sys = json.loads(json.dumps(cfg))
    bad_sys["inbounds"][0]["set_system_proxy"] = True
    with pytest.raises(ValueError, match="set_system_proxy"):
        validate_singbox_isolation(bad_sys)


async def test_compare_direct_vn_ip_vs_tool_sg_ip_and_socks5h_dns(tmp_path: Path) -> None:
    """
    Verify Direct IP (VN) vs Tool SOCKS5h IP (SG) comparison and confirm socks5h://
    scheme is enforced so DNS never leaks locally.
    """
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = False
    observed_proxies: list[str | None] = []

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        observed_proxies.append(proxy_url)
        if proxy_url is None:
            return IpCheckResult(
                ok=True,
                ip="14.161.22.99",
                country_code="VN",
                org="VNPT Viet Nam",
                via_proxy="DIRECT",
            )
        assert proxy_url.startswith("socks5h://"), "Must enforce socks5h:// remote DNS resolution"
        return IpCheckResult(
            ok=True,
            ip="185.201.8.88",
            country_code="SG",
            org="Singapore Datacenter Pte Ltd",
            via_proxy=proxy_url,
        )

    vpn = VpnManager(cfg, ip_probe=fake_probe)
    comparison = await vpn.compare_direct_vs_vpn()
    assert comparison["direct"].country_code == "VN"
    assert comparison["direct"].ip == "14.161.22.99"
    assert comparison["vpn"].country_code == "SG"
    assert comparison["vpn"].ip == "185.201.8.88"
    assert comparison["isolated"] is True

    safe = await vpn.ensure_safe_exit()
    assert safe.country_code == "SG"
    assert vpn.kill_switch_active is False


async def test_kill_switch_locks_on_non_sg_or_drop_and_restarts_singbox(tmp_path: Path) -> None:
    """
    Verify mandatory Kill Switch:
    1. If proxy returns VN (leak!) or fails connection -> locks Kill Switch, auto-restarts sing-box,
       never falls back to direct IP.
    2. Once sing-box restarts and returns SG -> unlocks Kill Switch.
    """
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = False

    probe_state = {"country": "VN", "ok": True}
    events: list[tuple[bool, str]] = []

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        assert proxy_url is not None, "Kill Switch must NEVER probe or fallback to direct connection!"
        assert proxy_url.startswith("socks5h://")
        if not probe_state["ok"]:
            return IpCheckResult(ok=False, via_proxy=proxy_url, error="SOCKS5 connection refused")
        return IpCheckResult(
            ok=True,
            ip="14.161.22.99" if probe_state["country"] == "VN" else "103.253.145.77",
            country_code=probe_state["country"],
            via_proxy=proxy_url,
        )

    vpn = VpnManager(cfg, ip_probe=fake_probe)
    vpn.on_kill_switch_change(lambda active, reason: events.append((active, reason)))

    restart_called = 0

    async def fake_restart_fail() -> bool:
        nonlocal restart_called
        restart_called += 1
        return False

    vpn.restart_singbox = fake_restart_fail  # type: ignore[method-assign]

    # Case 1: Exit country is VN -> Kill Switch MUST lock and raise KillSwitchError
    with pytest.raises(KillSwitchError):
        await vpn.ensure_safe_exit()
    assert vpn.kill_switch_active is True
    assert restart_called == 1

    # Workers waiting on wait_until_safe must remain blocked while Kill Switch is active
    with pytest.raises(asyncio.TimeoutError):
        await vpn.wait_until_safe(timeout=0.05)

    # Case 2: Restart succeeds and brings back SG IP -> Kill Switch unlocks automatically
    async def fake_restart_recover() -> bool:
        nonlocal restart_called
        restart_called += 1
        probe_state["country"] = "SG"
        probe_state["ok"] = True
        return True

    vpn.restart_singbox = fake_restart_recover  # type: ignore[method-assign]
    probe_state["ok"] = False  # Simulate broken tunnel before restart

    recovered = await vpn.ensure_safe_exit()
    assert recovered.country_code == "SG"
    assert vpn.kill_switch_active is False
    await asyncio.wait_for(vpn.wait_until_safe(), timeout=0.05)
    assert any(active is True for active, _ in events)
    assert events[-1][0] is False


async def test_local_socks5h_remote_dns_handshake_and_patchright_antileak_flags(tmp_path: Path) -> None:
    """
    Spin up an in-process minimal SOCKS5 server to prove socks5h:// sends ATYP=0x03 (DOMAINNAME)
    remotely rather than resolving DNS locally, and verify Patchright anti-leak options.
    """
    cfg = load_config(tmp_path / "config.yaml")
    db = Database(cfg.db_path)
    db.init_db()
    crypto = CryptoManager(cfg.secret_key_path)

    received_atyp: list[int] = []
    received_domain: list[bytes] = []

    async def handle_socks5(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            greeting = await reader.readexactly(2)
            nmethods = greeting[1]
            await reader.readexactly(nmethods)
            writer.write(b"\x05\x00")  # NO AUTH
            await writer.drain()

            hdr = await reader.readexactly(4)
            atyp = hdr[3]
            received_atyp.append(atyp)
            if atyp == 0x03:  # DOMAINNAME (remote DNS via socks5h!)
                dlen = (await reader.readexactly(1))[0]
                domain = await reader.readexactly(dlen)
                received_domain.append(domain)
            elif atyp == 0x01:
                await reader.readexactly(4)
            await reader.readexactly(2)  # port

            # Reply success and serve minimal HTTP JSON response
            writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack("!H", 1080))
            await writer.drain()

            _req = await reader.readuntil(b"\r\n\r\n")
            body = b'{"ip":"185.201.8.99","country_code":"SG","org":"SG Local SOCKS5h Test"}'
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle_socks5, "127.0.0.1", 0)
    sock = server.sockets[0]
    port = sock.getsockname()[1]

    try:
        with db.session() as sess:
            proxy = Proxy(
                name="Group-A-SG",
                protocol="socks5",  # Should auto-upgrade to socks5h://
                host="127.0.0.1",
                port=port,
            )
            sess.add(proxy)
            sess.commit()

            acc = Account(
                email="acc_sg@example.com",
                proxy_id=proxy.id,
                profile_dir=str(cfg.profiles_dir / "acc_1"),
            )
            sess.add(acc)
            sess.commit()

        cfg.use_mock_muse = False
        cfg.vpn.ip_check_urls = ["http://geo-test.sg-remote-only.invalid/json"]
        vpn = VpnManager(cfg, db=db, crypto=crypto)

        resolved_url = vpn.resolve_account_proxy_url(acc)
        assert resolved_url == f"socks5h://127.0.0.1:{port}"

        exit_res = await vpn.ensure_safe_exit(account=acc)
        assert exit_res.ok is True
        assert exit_res.country_code == "SG"
        assert exit_res.ip == "185.201.8.99"
        # ATYP 0x03 proves curl_cffi sent the unresolvable domain name directly to the SOCKS5 proxy!
        assert received_atyp == [0x03]
        assert received_domain == [b"geo-test.sg-remote-only.invalid"]

        # Verify Patchright anti-leak flags
        pr_opts = vpn.build_patchright_context_options(acc.profile_dir, account=acc, headless=False)
        assert pr_opts["timezone_id"] == "Asia/Singapore"
        assert pr_opts["locale"] == "en-SG"
        assert pr_opts["proxy"]["server"] == f"socks5://127.0.0.1:{port}"
        assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in pr_opts["args"]
    finally:
        server.close()
        await server.wait_closed()
        db.dispose()
