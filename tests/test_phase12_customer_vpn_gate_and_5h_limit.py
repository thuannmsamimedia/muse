from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from curl_cffi.requests import AsyncSession
from PySide6.QtWidgets import QApplication

from core.config import load_config
from core.context import StudioContext
from core.database import Account, ensure_utc, utc_now
from core.hma_manager import InterfaceBoundSocks5Server, NetAdapterInfo
from core.vpn_manager import IpCheckResult, KillSwitchError, VpnManager
from engine.importers import bulk_import_accounts_text
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.main_window import MainWindow


def test_universal_vpn_adapter_matching_covers_all_major_vpns() -> None:
    for vpn_desc in (
        "NordLynx Tunnel",
        "WireGuard Tunnel",
        "Surfshark WireGuard",
        "ExpressVPN Wintun Driver",
        "ProtonVPN TUN",
        "Cloudflare WARP Interface",
        "Meta / Clash Mihomo TUN",
        "HMA VPN OpenVPN Data Channel Offload",
    ):
        ad = NetAdapterInfo(
            if_index=55,
            adapter_name="{VPN-GUID}",
            friendly_name="VPN",
            description=vpn_desc,
            is_up=True,
            ipv4_addresses=["10.5.0.2"],
        )
        assert ad.is_any_vpn_candidate is True, f"Expected VPN match for {vpn_desc}"

    for non_vpn_desc in (
        "Tailscale Tunnel",
        "Hyper-V Virtual Ethernet Adapter",
        "VMware Virtual Ethernet Adapter for VMnet8",
    ):
        non_ad = NetAdapterInfo(
            if_index=12,
            adapter_name="{NON-GUID}",
            friendly_name="LAN",
            description=non_vpn_desc,
            is_up=True,
            ipv4_addresses=["192.168.56.1"],
        )
        assert non_ad.is_any_vpn_candidate is False


async def test_any_vpn_blocks_vietnam_ip_and_allows_any_foreign_country(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = False
    cfg.vpn.provider = "any_vpn"
    cfg.vpn.require_sg_exit = False
    cfg.vpn.block_vn_exit = True
    cfg.vpn.enforce_mandatory_vpn = True
    # Even if user edits enabled=False, enforce_mandatory_vpn must still enforce non-VN check!
    cfg.vpn.enabled = False

    state = {"ip": "14.161.22.88", "cc": "VN", "ok": True}

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        if not state["ok"]:
            return IpCheckResult(ok=False, via_proxy=proxy_url or "", error="Network unreachable")
        return IpCheckResult(ok=True, ip=state["ip"], country_code=state["cc"], via_proxy=proxy_url or "")

    vpn = VpnManager(cfg, ip_probe=fake_probe)
    try:
        # 1. Vietnam IP -> Strictly Blocked!
        with pytest.raises(KillSwitchError, match="VIỆT NAM"):
            await vpn.ensure_safe_exit()
        assert vpn.kill_switch_active is True

        # 2. Singapore, US, Japan, Korea, Germany -> All Allowed!
        for cc, ip, expected_tz in (
            ("SG", "54.254.93.63", "Asia/Singapore"),
            ("US", "104.28.14.99", "America/Los_Angeles"),
            ("JP", "45.76.102.11", "Asia/Tokyo"),
            ("KR", "141.164.55.20", "Asia/Seoul"),
            ("DE", "185.220.101.5", "Europe/Berlin"),
        ):
            state["cc"] = cc
            state["ip"] = ip
            res = await vpn.ensure_safe_exit()
            assert res.ok is True and res.country_code == cc
            assert vpn.kill_switch_active is False
            opts = vpn.build_patchright_context_options(tmp_path / f"prof_{cc}")
            assert opts["timezone_id"] == expected_tz

        # 3. VPN drops back to Vietnam -> Immediate Kill Switch Lock!
        state["cc"] = "VN"
        state["ip"] = "113.161.50.10"
        with pytest.raises(KillSwitchError):
            await vpn.ensure_safe_exit()
        assert vpn.kill_switch_active is True
    finally:
        await vpn.shutdown()


async def test_system_proxy_http_connect_chaining_for_v2ray_clash_apps() -> None:
    """Verify customer bridge automatically tunnels through HTTP CONNECT System Proxy (e.g. V2RayN/Clash)."""

    async def handle_target_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            body = b'{"ip":"45.76.102.11","country_code":"JP","org":"Tokyo VPN Node"}'
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    target_srv = await asyncio.start_server(handle_target_http, "127.0.0.1", 0)
    target_port = target_srv.sockets[0].getsockname()[1]
    seen_connects: list[str] = []

    async def handle_http_proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote_w = None
        try:
            hdr = await reader.readuntil(b"\r\n\r\n")
            req_line = hdr.decode("ascii").splitlines()[0]
            seen_connects.append(req_line)
            remote_r, remote_w = await asyncio.open_connection("127.0.0.1", target_port)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(
                InterfaceBoundSocks5Server._pipe(reader, remote_w),
                InterfaceBoundSocks5Server._pipe(remote_r, writer),
            )
        finally:
            if remote_w is not None:
                remote_w.close()
            writer.close()
            await writer.wait_closed()

    proxy_srv = await asyncio.start_server(handle_http_proxy, "127.0.0.1", 0)
    proxy_port = proxy_srv.sockets[0].getsockname()[1]

    bridge = InterfaceBoundSocks5Server(
        listen_host="127.0.0.1",
        listen_port=0,
        if_index_getter=lambda: None,
        upstream_proxy_getter=lambda: f"http://127.0.0.1:{proxy_port}",
    )
    bridge_port = await bridge.start()

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=f"socks5h://127.0.0.1:{bridge_port}",
            timeout=10,
        ) as s:
            r = await s.get(f"http://v2ray-chain.test.invalid:{target_port}/geo")
            assert r.status_code == 200
            assert r.json()["country_code"] == "JP"
        assert any("v2ray-chain.test.invalid" in ln for ln in seen_connects)
    finally:
        await bridge.stop()
        proxy_srv.close()
        target_srv.close()
        await proxy_srv.wait_closed()
        await target_srv.wait_closed()


def test_gui_mandatory_vpn_gate_locks_on_vn_and_unlocks_on_non_vn_plus_5h_limit(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    runner = AsyncioEngineRunner()

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "USE_MOCK_MUSE: false\n"
        "vpn:\n"
        "  enabled: true\n"
        "  provider: any_vpn\n"
        "  require_sg_exit: false\n"
        "  block_vn_exit: true\n"
        "  enforce_mandatory_vpn: true\n",
        encoding="utf-8",
    )

    state = {"ip": "14.161.10.22", "cc": "VN"}

    async def fake_probe(proxy_url: str | None, _urls: list[str], _timeout: float) -> IpCheckResult:
        return IpCheckResult(
            ok=True,
            ip=state["ip"],
            country_code=state["cc"],
            org="ISP Test",
            via_proxy=proxy_url or "DIRECT",
        )

    ctx = StudioContext(cfg_path)
    ctx.vpn._ip_probe = fake_probe

    try:
        runner.run_blocking(ctx.startup(auto_start_scheduler=False), timeout=10.0)
        win = MainWindow(ctx, runner, enable_startup_hw_popup=False)
        win.show()
        app.processEvents()

        # 1. On Vietnam IP -> App MUST be hard-locked on Gate Page 0!
        runner.run_blocking(
            asyncio.sleep(0.25),
            timeout=3.0,
        )
        app.processEvents()
        assert win.is_vpn_locked is True

        # 2. Customer turns on VPN to Japan (JP) -> Poll unlocks Gate to Studio Page 1!
        state["cc"] = "JP"
        state["ip"] = "45.76.102.99"
        win._poll_vpn_gate_unlock()
        for _ in range(30):
            runner.run_blocking(asyncio.sleep(0.05), timeout=2.0)
            app.processEvents()
            if not win.is_vpn_locked:
                break
        assert win.is_vpn_locked is False

        # 3. Verify 5-Hour Limit (`Limit 5h`) tracking & 5h cooldown window
        bulk_import_accounts_text(
            "customer_acc@example.com----Pass123!",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )
        now_ts = int(time.time())
        with ctx.db.session() as sess:
            acc = sess.get(Account, 1)
            assert acc is not None
            # 1 old timestamp (7h ago -> outside 5h, inside 24h) + 2 recent timestamps (inside 5h)
            acc.video_timestamps_json = json.dumps([now_ts - 7 * 3600, now_ts - 2 * 3600, now_ts - 1800])
            acc.weekly_used_pct = 15.0
            acc.credits_remaining = 85
            sess.add(acc)
            sess.commit()

        summary = ctx.pool.get_fleet_summary()
        assert summary.videos_5h == 2
        assert summary.videos_24h == 3

        runner.run_blocking(
            ctx.pool.mark_out_of_quota(1, reason="You hit your 5h session limit", error_code="LIMIT_5H_EXCEEDED"),
            timeout=5.0,
        )
        with ctx.db.session() as sess:
            cooled = sess.get(Account, 1)
            assert cooled is not None and cooled.video_cooldown_until is not None
            rem_h = (ensure_utc(cooled.video_cooldown_until) - utc_now()).total_seconds() / 3600.0
            # Oldest 5h timestamp was 2h ago -> 5h rolling reset is ~3h from now!
            assert 2.8 <= rem_h <= 3.2

        win.accounts_tab.refresh_data(force=True)
        app.processEvents()

        # 4. Customer turns OFF VPN mid-session (reverts to VN) -> Kill Switch trips & re-locks UI!
        state["cc"] = "VN"
        state["ip"] = "14.161.10.22"
        with pytest.raises(KillSwitchError):
            runner.run_blocking(ctx.vpn.ensure_safe_exit(force_real=True), timeout=5.0)
        app.processEvents()
        assert win.is_vpn_locked is True

        win.close()
        app.processEvents()
    finally:
        if runner.loop is not None and runner.loop.is_running():
            try:
                runner.run_blocking(ctx.shutdown(), timeout=5.0)
            except Exception:
                pass
        runner.stop()
