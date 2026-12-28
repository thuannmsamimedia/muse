from __future__ import annotations

import sys
from pathlib import Path

from nicegui import events, ui

from core.context import StudioContext
from core.hma_manager import launch_hma_gui


PROVIDER_OPTIONS = {
    "hma_app": "1. HMA VPN App trên máy (Gắn thẳng card mạng HMA + SOCKS5 chống leak DNS)",
    "hma_ovpn": "2. HMA OpenVPN Cô lập (.ovpn chạy ngầm không đổi mạng toàn máy)",
    "singbox": "3. sing-box Cô lập (VLESS / Trojan / Shadowsocks / WireGuard)",
    "proxy_only": "4. Chỉ dùng Proxy Singapore riêng gắn trên từng Tài khoản",
}


def render_settings_tab(ctx: StudioContext) -> ui.column:
    container = ui.column().classes("w-full gap-4")

    with ui.row().classes("w-full gap-4 items-stretch flex-wrap"):
        # Card 1: Core Studio & Scheduler Configuration (config.yaml)
        with ui.card().classes("flex-1 min-w-[380px] p-4 gap-3"):
            ui.label("Cấu Hình Hệ Thống & Chiến Lược Xoay Tài Khoản (config.yaml)").classes(
                "text-base font-bold"
            )
            mock_switch = ui.switch(
                "Chế độ Mock Mode (USE_MOCK_MUSE=true — test toàn luồng không tốn credit thật)",
                value=ctx.config.use_mock_muse,
            )
            base_url_in = ui.input("Muse Base URL (Meta AI / Muse)", value=ctx.config.muse.base_url).classes(
                "w-full"
            )
            mail_url_in = ui.input(
                "Trạm Mail Lấy OTP Tự Động (Mail Pickup URL)",
                value=ctx.config.muse.mail_pickup_url,
            ).classes("w-full")
            style_lock_in = ui.input(
                "Default Style Lock",
                value=ctx.config.muse.default_style_lock,
            ).classes("w-full")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                concurrency_in = ui.number(
                    "Số luồng song song",
                    value=ctx.config.scheduler.max_concurrency,
                    min=1,
                    max=16,
                    format="%.0f",
                ).classes("w-36")
                strategy_in = ui.select(
                    {
                        "drain_first": "drain_first (Vét acc lẻ / sắp reset)",
                        "round_robin": "round_robin (Tản tải đều)",
                    },
                    value=ctx.config.scheduler.account_strategy,
                    label="Chiến lược chọn Acc",
                ).classes("flex-1 min-w-[220px]")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                jitter_min_in = ui.number(
                    "Jitter tối thiểu (s)",
                    value=ctx.config.scheduler.submit_jitter_min_sec,
                    min=0.0,
                    step=0.5,
                ).classes("w-36")
                jitter_max_in = ui.number(
                    "Jitter tối đa (s)",
                    value=ctx.config.scheduler.submit_jitter_max_sec,
                    min=0.0,
                    step=0.5,
                ).classes("w-36")
                watchdog_in = ui.number(
                    "Watchdog Timeout (s)",
                    value=ctx.config.scheduler.watchdog_timeout_sec,
                    min=10.0,
                    step=30.0,
                ).classes("w-40")

            def _save_core_config() -> None:
                ctx.config.use_mock_muse = bool(mock_switch.value)
                ctx.config.muse.base_url = (base_url_in.value or "").strip()
                ctx.config.muse.mail_pickup_url = (mail_url_in.value or "").strip()
                ctx.config.muse.default_style_lock = (style_lock_in.value or "").strip()
                ctx.config.scheduler.max_concurrency = max(1, int(concurrency_in.value or 1))
                ctx.config.scheduler.account_strategy = str(strategy_in.value or "drain_first")
                ctx.config.scheduler.submit_jitter_min_sec = float(jitter_min_in.value or 0.0)
                ctx.config.scheduler.submit_jitter_max_sec = float(jitter_max_in.value or 0.0)
                ctx.config.scheduler.watchdog_timeout_sec = float(watchdog_in.value or 600.0)
                saved = ctx.config.save()
                ui.notify(f"Đã lưu cấu hình xuống {saved.name}", type="positive")

            ui.button("Lưu config.yaml", icon="save", on_click=_save_core_config).props("color=primary")

            ui.separator()
            ui.label("Cảnh Báo Telegram Bot").classes("text-sm font-bold")
            with ui.row().classes("w-full items-center gap-3"):
                tg_enable = ui.switch("Bật Telegram", value=ctx.config.telegram.enabled)
                tg_via_vpn = ui.switch("Qua SOCKS5 SG", value=ctx.config.telegram.use_vpn_proxy)
            with ui.row().classes("w-full gap-2"):
                tg_token = ui.input(
                    "Bot Token",
                    value=ctx.config.telegram.bot_token,
                    password=True,
                    password_toggle_button=True,
                ).classes("flex-1")
                tg_chat = ui.input("Chat ID", value=ctx.config.telegram.chat_id).classes("w-40")

            async def _save_and_test_telegram() -> None:
                ctx.config.telegram.enabled = bool(tg_enable.value)
                ctx.config.telegram.use_vpn_proxy = bool(tg_via_vpn.value)
                ctx.config.telegram.bot_token = (tg_token.value or "").strip()
                ctx.config.telegram.chat_id = (tg_chat.value or "").strip()
                ctx.config.save()
                if ctx.config.telegram.bot_token and ctx.config.telegram.chat_id:
                    ok = await ctx.notifier.send_test_message()
                    ui.notify(
                        "Đã gửi tin nhắn test Telegram thành công!"
                        if ok
                        else "Gửi test Telegram thất bại (kiểm tra Token/Chat ID)",
                        type="positive" if ok else "warning",
                    )
                else:
                    ui.notify("Đã lưu cấu hình Telegram", type="positive")

            ui.button("Lưu & Gửi Test Telegram", icon="send", on_click=_save_and_test_telegram).props(
                "color=secondary size=sm"
            )

        # Card 2: Multi-Mode Commercial VPN / HMA Singapore Integration
        with ui.card().classes("flex-1 min-w-[420px] p-4 gap-3"):
            ui.label("Tích Hợp Mạng Singapore Cô Lập (HMA VPN / sing-box / Proxy) & Kill Switch").classes(
                "text-base font-bold"
            )

            provider_sel = ui.select(
                PROVIDER_OPTIONS,
                value=ctx.config.vpn.provider
                if ctx.config.vpn.provider in PROVIDER_OPTIONS
                else "hma_app",
                label="Chế độ hạ tầng mạng Singapore",
            ).classes("w-full")

            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                socks_port_in = ui.number(
                    "Local SOCKS5 Port",
                    value=ctx.config.vpn.socks_port,
                    min=1025,
                    max=65535,
                    format="%.0f",
                ).classes("w-36")
                bind_if_sw = ui.switch(
                    "Gắn cứng socket vào Card HMA (IP_UNICAST_IF)",
                    value=ctx.config.vpn.bind_hma_interface,
                )
                rotate_ip_sw = ui.switch(
                    "Bắt đổi IP SG mới khi xoay Acc (Chống trùng IP HMA)",
                    value=ctx.config.vpn.rotate_ip_on_account_switch,
                )
                enforce_real_hma_sw = ui.switch(
                    "Ép dùng IP HMA Singapore thật ngay cả khi test Mock Muse",
                    value=ctx.config.vpn.enforce_real_vpn_in_mock,
                )

            # Live HMA Hardware/Software Status Box
            @ui.refreshable
            def hma_status_banner() -> None:
                st = ctx.vpn.get_hma_status()
                ovpn_count = len(
                    [p for p in ctx.config.hma_ovpn_path.glob("*.ovpn") if not p.name.startswith("_")]
                )
                with ui.column().classes("w-full bg-slate-50 border rounded-lg p-3 gap-1.5 text-xs"):
                    with ui.row().classes("w-full justify-between items-center"):
                        ui.label("Trạng thái nhận diện HMA VPN trên máy:").classes("font-bold")
                        ui.badge(
                            "ĐÃ CÀI HMA" if st.installed else "CHƯA THẤY HMA",
                            color="positive" if st.installed else "warning",
                        )
                    ui.label(f"• App HMA: {st.vpn_exe or 'Không tìm thấy'}")
                    ui.label(f"• OpenVPN Engine: {st.openvpn_exe or 'Không tìm thấy'}")
                    if st.active_adapter:
                        ad = st.active_adapter
                        ui.label(
                            f"• Card mạng HMA đang BẬT: {ad.friendly_name} ({ad.description}) "
                            f"| ifIndex={ad.if_index} | IP={', '.join(ad.ipv4_addresses)}"
                        ).classes("text-emerald-700 font-semibold")
                    else:
                        ui.label(
                            "• Card mạng HMA: Đang tắt (Mở HMA chọn Singapore hoặc dùng chế độ HMA OpenVPN .ovpn bên dưới)"
                        ).classes("text-amber-700")
                    python_exe_str = str(Path(sys.executable).resolve())
                    ui.label(
                        f"• File duy nhất cần chọn nếu bật HMA Split Tunneling: {python_exe_str}"
                    ).classes("font-mono text-[11px] text-indigo-700")
                    ui.label(
                        "  (Cả trình duyệt tự động Patchright cũng đi chui qua cổng SOCKS5h của python.exe nên không cần thêm chrome.exe)"
                    ).classes("text-[11px] text-gray-500")
                    ui.label(f"• Số file Singapore .ovpn đã nạp trong kho: {ovpn_count} file")

                    with ui.row().classes("gap-2 pt-1 flex-wrap"):
                        if st.vpn_exe:
                            ui.button(
                                "Mở Ứng Dụng HMA VPN",
                                icon="launch",
                                on_click=lambda: (
                                    launch_hma_gui(ctx.config.vpn.hma_exe_path),
                                    ui.notify("Đã gọi mở giao diện HMA VPN", type="info"),
                                ),
                            ).props("size=xs outline color=primary")
                        ui.button(
                            "Copy Đường Dẫn python.exe",
                            icon="content_copy",
                            on_click=lambda p=python_exe_str: (
                                ui.clipboard.write(p),
                                ui.notify("Đã copy đường dẫn python.exe để dán vào HMA Split Tunneling!", type="positive"),
                            ),
                        ).props("size=xs outline color=secondary")
                        ui.button(
                            "Quét lại Card HMA",
                            icon="refresh",
                            on_click=hma_status_banner.refresh,
                        ).props("size=xs flat")

            hma_status_banner()

            # HMA OpenVPN (.ovpn) credentials & uploader
            with ui.expansion("Cấu hình HMA OpenVPN Cô lập (.ovpn) / sing-box Key", icon="settings_ethernet").classes(
                "w-full border rounded"
            ):
                with ui.column().classes("w-full p-2 gap-2"):
                    with ui.row().classes("w-full gap-2"):
                        ovpn_user_in = ui.input(
                            "HMA OpenVPN Username (tùy chọn cho chế độ 2)",
                            value=ctx.config.vpn.hma_ovpn_username,
                        ).classes("flex-1")
                        ovpn_pass_in = ui.input(
                            "HMA OpenVPN Password",
                            password=True,
                            password_toggle_button=True,
                        ).classes("flex-1")

                    async def _on_ovpn_upload(e: events.UploadEventArguments) -> None:
                        dest = ctx.config.hma_ovpn_path / e.file.name
                        await e.file.save(dest)
                        ui.notify(f"Đã nạp file HMA Singapore .ovpn: {e.file.name}", type="positive")
                        hma_status_banner.refresh()

                    ui.upload(
                        label="Nạp file cấu hình HMA Singapore (.ovpn) — có thể nạp nhiều server để tự xoay IP",
                        auto_upload=True,
                        multiple=True,
                        on_upload=_on_ovpn_upload,
                    ).props("accept=.ovpn,.conf flat dense bordered").classes("w-full")

                    vpn_profile_in = (
                        ui.textarea(
                            "Hoặc dán khóa VLESS / Trojan / SS / WireGuard (khi dùng chế độ 3: sing-box)",
                            placeholder="vless://uuid@sg-server:443?security=tls&sni=...#SG",
                        )
                        .classes("w-full")
                        .props("rows=2 outlined")
                    )

            ip_compare_label = ui.label("Chưa chạy đối chiếu IP.").classes(
                "text-xs font-mono bg-slate-100 p-2 rounded w-full"
            )

            async def _apply_vpn_and_restart() -> None:
                ctx.config.vpn.provider = str(provider_sel.value or "hma_app")
                ctx.config.vpn.socks_port = int(socks_port_in.value or 10808)
                ctx.config.vpn.bind_hma_interface = bool(bind_if_sw.value)
                ctx.config.vpn.rotate_ip_on_account_switch = bool(rotate_ip_sw.value)
                ctx.config.vpn.enforce_real_vpn_in_mock = bool(enforce_real_hma_sw.value)
                if ctx.config.vpn.rotate_ip_on_account_switch and ctx.config.vpn.provider in ("hma_app", "hma_ovpn"):
                    # Keep sequential execution when rotating single shared HMA IP per account
                    ctx.config.scheduler.max_concurrency = 1
                    concurrency_in.value = 1
                if ovpn_user_in.value is not None:
                    ctx.config.vpn.hma_ovpn_username = ovpn_user_in.value.strip()
                if ovpn_pass_in.value:
                    ctx.config.vpn.hma_ovpn_password_enc = (
                        ctx.crypto.encrypt(ovpn_pass_in.value) or ""
                    )

                raw_sb = (vpn_profile_in.value or "").strip()
                try:
                    if raw_sb and ctx.config.vpn.provider == "singbox":
                        out_cfg = ctx.vpn.write_singbox_config(raw_sb)
                        ui.notify(f"Đã sinh {out_cfg.name}", type="positive")
                    ctx.config.save()
                    await ctx.vpn.restart_tunnel()
                    if ctx.vpn.provider != "proxy_only":
                        res = await ctx.vpn.ensure_safe_exit()
                        ui.notify(
                            f"Đã kích hoạt [{ctx.vpn.provider.upper()}] • IP SG: {res.ip} ({res.country_code})",
                            type="positive",
                        )
                    else:
                        ui.notify("Đã chuyển sang chế độ dùng Proxy riêng từng tài khoản", type="positive")
                    hma_status_banner.refresh()
                except Exception as exc:
                    ui.notify(f"Kill Switch khóa (chưa có IP Singapore hợp lệ): {exc}", type="negative")

            async def _compare_ips() -> None:
                ip_compare_label.text = "Đang kiểm tra IP thật trên mạng (Direct vs Tool SOCKS5h)..."
                hma_status_banner.refresh()
                comp = await ctx.vpn.compare_direct_vs_vpn(force_real=True)
                d = comp["direct"]
                v = comp["vpn"]
                d_str = f"{d.ip} ({d.country_code})" if d.ok else f"Đã chặn/Lỗi ({d.error})"
                v_str = (
                    f"{v.ip} ({v.country_code}{' • MOCK' if v.is_mock else ''})"
                    if v.ok
                    else f"Lỗi ({v.error})"
                )
                ip_compare_label.text = (
                    f"Mạng Máy: {d_str}  |  Tool [{ctx.vpn.provider.upper()}]: {v_str}  |  {comp['routing_label']}"
                )

            with ui.row().classes("gap-2 flex-wrap"):
                ui.button(
                    "Áp Dụng Chế Độ Mạng & Khởi Động Tunnel",
                    icon="vpn_lock",
                    on_click=_apply_vpn_and_restart,
                ).props("color=primary size=sm")
                ui.button(
                    "Đối Chiếu IP Thật vs IP Tool",
                    icon="travel_explore",
                    on_click=_compare_ips,
                ).props("outline size=sm")

    # Realtime System Log Console
    with ui.card().classes("w-full p-4 gap-2"):
        with ui.row().classes("w-full justify-between items-center"):
            ui.label("Realtime System Logs").classes("text-base font-bold")
            ui.button(
                "Xóa Log",
                icon="delete_sweep",
                on_click=lambda: (ctx.log_buffer.clear(), _refresh_logs()),
            ).props("size=sm flat")

        log_area = (
            ui.textarea()
            .classes("w-full font-mono text-xs")
            .props("readonly outlined rows=12 bg-color=grey-10 dark")
        )

        def _refresh_logs() -> None:
            lines = ctx.log_buffer.get_lines(limit=150)
            new_text = "\n".join(lines) if lines else "(Chưa có log hệ thống)"
            if log_area.value != new_text:
                log_area.value = new_text

        _refresh_logs()
        ui.timer(1.5, _refresh_logs)

    return container
