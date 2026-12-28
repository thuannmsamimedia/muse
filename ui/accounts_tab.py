from __future__ import annotations

from nicegui import ui
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Proxy, ensure_utc
from engine.importers import bulk_import_accounts_text


STATUS_COLORS = {
    "ready": "positive",
    "busy": "primary",
    "out_of_quota": "warning",
    "cooldown": "orange",
    "need_relogin": "negative",
    "quarantined": "dark",
}


def render_accounts_tab(ctx: StudioContext) -> ui.column:
    container = ui.column().classes("w-full gap-4")

    # Dialog 1: Bulk Import Accounts (email----pass / email|pass|proxy / Cookie JSON)
    with ui.dialog() as import_dialog, ui.card().classes("w-[680px] max-w-full p-5 gap-3"):
        ui.label("Import Tài Khoản Hàng Loạt (email----pass / email|pass|proxy / Cookie JSON)").classes(
            "text-lg font-bold"
        )
        ui.label(
            "Định dạng 1 (Shop 卡密): mỗi dòng email----password (mật khẩu hòm thư mail.412559.xyz)\n"
            "Định dạng 2: mỗi dòng email|password hoặc email|password|socks5://user:pass@host:port\n"
            "Định dạng 3: dán mảng/object Cookie JSON (nhập Email bên dưới nếu dán raw Cookie list)."
        ).classes("text-xs text-gray-500 whitespace-pre-line")
        cookie_email_input = ui.input("Email (dùng khi dán raw Cookie JSON list)").classes("w-full")
        raw_import_area = ui.textarea(
            "Dữ liệu tài khoản / Cookie JSON",
            placeholder="tai_khoan_01@example.com----MatKhauHomThu01\ntai_khoan_02@example.com----MatKhauHomThu02",
        ).classes("w-full").props("rows=8 outlined")

        def _do_bulk_import() -> None:
            try:
                stats = bulk_import_accounts_text(
                    raw_import_area.value or "",
                    config=ctx.config,
                    db=ctx.db,
                    crypto=ctx.crypto,
                    default_email_for_cookies=cookie_email_input.value or "",
                )
                ui.notify(
                    f"Import xong: +{stats['created']} mới, {stats['updated']} cập nhật, {stats['errors']} lỗi",
                    type="positive",
                )
                raw_import_area.value = ""
                import_dialog.close()
                ctx.scheduler.notify_new_work()
                refresh_view.refresh()
            except Exception as exc:
                ui.notify(f"Lỗi import: {exc}", type="negative")

        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Đóng", on_click=import_dialog.close).props("flat")
            ui.button("Import Ngay", icon="upload", on_click=_do_bulk_import).props("color=primary")

    # Dialog 2: Add SG Proxy
    with ui.dialog() as proxy_dialog, ui.card().classes("w-[520px] max-w-full p-5 gap-3"):
        ui.label("Thêm Proxy Singapore Riêng Cho Nhóm Acc").classes("text-lg font-bold")
        p_name = ui.input("Tên gợi nhớ", value="SG-Proxy-Group1").classes("w-full")
        with ui.row().classes("w-full gap-2"):
            p_proto = ui.select(["socks5h", "socks5", "http"], value="socks5h", label="Giao thức").classes("w-32")
            p_host = ui.input("Host / IP").classes("flex-1")
            p_port = ui.number("Port", value=1080, format="%.0f").classes("w-28")
        with ui.row().classes("w-full gap-2"):
            p_user = ui.input("Username (tùy chọn)").classes("flex-1")
            p_pass = ui.input("Password (tùy chọn)", password=True).classes("flex-1")

        def _add_proxy() -> None:
            host = (p_host.value or "").strip()
            port = int(p_port.value or 0)
            if not host or port <= 0:
                ui.notify("Vui lòng nhập Host và Port hợp lệ", type="warning")
                return
            with ctx.db.session() as sess:
                pr = Proxy(
                    name=(p_name.value or f"SG-{host}").strip(),
                    protocol=p_proto.value or "socks5h",
                    host=host,
                    port=port,
                    username=(p_user.value or "").strip() or None,
                    password_enc=ctx.crypto.encrypt(p_pass.value) if p_pass.value else None,
                    country_code="SG",
                    status="active",
                )
                sess.add(pr)
                sess.commit()
            ui.notify("Đã thêm Proxy SG", type="positive")
            proxy_dialog.close()
            refresh_view.refresh()

        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Hủy", on_click=proxy_dialog.close).props("flat")
            ui.button("Lưu Proxy", icon="save", on_click=_add_proxy).props("color=primary")

    async def _sync_all() -> None:
        ui.notify("Đang đồng bộ hạn mức toàn dàn...", type="info")
        updated = await ctx.pool.sync_all_quotas()
        ctx.scheduler.notify_new_work()
        ui.notify(f"Đã đồng bộ quota cho {len(updated)} tài khoản", type="positive")
        refresh_view.refresh()

    async def _sync_one(acc_id: int) -> None:
        res = await ctx.pool.sync_account_quota(acc_id)
        if res:
            ui.notify(f"Quota {res.email}: {res.credits_remaining}/{res.credits_limit}", type="positive")
        ctx.scheduler.notify_new_work()
        refresh_view.refresh()

    async def _manual_assist(acc_id: int) -> None:
        with ctx.db.session() as sess:
            acc = sess.get(Account, acc_id)
        if acc is None:
            return
        ui.notify(
            f"Đang kiểm tra bắt buộc IP Singapore thật trước khi mở trình duyệt cho {acc.email}...",
            type="info",
        )
        try:
            await ctx.auth.login_manual_assist(acc, force_real_browser=True)
            ctx.scheduler.notify_new_work()
            ui.notify(f"Đã bắt và mã hóa session thành công cho {acc.email}!", type="positive")
        except Exception as exc:
            ui.notify(
                f"CHẶN AN TOÀN ({acc.email}): Chưa có IP Singapore thật! Hãy bật HMA Singapore trước ({exc})",
                type="negative",
                timeout=8000,
            )
        refresh_view.refresh()

    async def _fetch_otp_now(acc_id: int) -> None:
        with ctx.db.session() as sess:
            acc = sess.get(Account, acc_id)
        if acc is None:
            return
        ui.notify(f"Đang đăng nhập {ctx.config.muse.mail_pickup_url} lấy OTP cho {acc.email}...", type="info")
        try:
            msg = await ctx.auth.peek_account_otp(acc)
            if msg and msg.otp_code:
                ui.clipboard.write(msg.otp_code)
                ui.notify(
                    f"OTP của {acc.email}: {msg.otp_code} (Đã tự copy vào Clipboard! • {msg.raw_received_at[:19]})",
                    type="positive",
                    timeout=8000,
                )
            else:
                ui.notify(f"Hòm thư {acc.email} kết nối OK nhưng chưa có thư chứa mã OTP mới.", type="warning")
        except Exception as exc:
            ui.notify(f"Lỗi đọc hòm thư {acc.email}: {exc}", type="negative")

    async def _patchright_otp_login(acc_id: int) -> None:
        with ctx.db.session() as sess:
            acc = sess.get(Account, acc_id)
        if acc is None:
            return
        ui.notify(
            f"Đang mở Patchright SG + tự lấy mã OTP từ {ctx.config.muse.mail_pickup_url} cho {acc.email}...",
            type="info",
        )
        try:
            await ctx.auth.login_patchright(acc, headless=False, force_real_browser=True)
            ctx.scheduler.notify_new_work()
            ui.notify(f"Auto OTP Login thành công: {acc.email}", type="positive")
        except Exception as exc:
            ui.notify(
                f"CHẶN AN TOÀN / Cần kiểm tra VPN SG ({acc.email}): {exc}",
                type="negative",
                timeout=8000,
            )
        refresh_view.refresh()

    async def _api_login(acc_id: int) -> None:
        with ctx.db.session() as sess:
            acc = sess.get(Account, acc_id)
        if acc is None:
            return
        try:
            await ctx.auth.login_api(acc)
            ctx.scheduler.notify_new_work()
            ui.notify(f"API Login thành công: {acc.email}", type="positive")
        except Exception as exc:
            ui.notify(f"API Login lỗi ({acc.email}): {exc}", type="negative")
        refresh_view.refresh()

    def _reset_quarantine(acc_id: int) -> None:
        with ctx.db.session() as sess:
            acc = sess.get(Account, acc_id)
            if acc is not None:
                acc.fail_count = 0
                acc.status = "ready" if acc.credits_remaining > 0 else "out_of_quota"
                sess.add(acc)
                sess.commit()
        ctx.scheduler.notify_new_work()
        ui.notify("Đã gỡ cách ly tài khoản", type="positive")
        refresh_view.refresh()

    def _delete_acc(acc_id: int) -> None:
        ctx.db.delete_account_cascade(acc_id)
        ui.notify("Đã xóa tài khoản", type="info")
        refresh_view.refresh()

    def _delete_proxy(proxy_id: int) -> None:
        ctx.db.delete_proxy_safe(proxy_id)
        ui.notify("Đã xóa Proxy", type="info")
        refresh_view.refresh()

    @ui.refreshable
    def refresh_view() -> None:
        summary = ctx.pool.get_fleet_summary()
        with ctx.db.session() as sess:
            accounts = sess.exec(select(Account).order_by(Account.id)).all()
            proxies = sess.exec(select(Proxy).order_by(Proxy.id)).all()
        proxy_map = {p.id: p for p in proxies if p.id is not None}

        # Top KPI Summary Row
        with ui.row().classes("w-full gap-3 flex-wrap"):
            for title, val, color in (
                ("Tổng Acc", str(summary.total_accounts), "slate-700"),
                ("Sẵn sàng (Ready)", str(summary.ready_accounts), "emerald-600"),
                ("Đang chạy (Busy)", str(summary.busy_accounts), "blue-600"),
                ("Hết Quota", str(summary.out_of_quota_accounts), "amber-600"),
                ("Cần Login / Cách ly", f"{summary.need_relogin_accounts} / {summary.quarantined_accounts}", "rose-600"),
                ("Tổng Credit Còn", f"{summary.remaining_credits} ({summary.remaining_pct:.0f}%)", "indigo-600"),
            ):
                with ui.card().classes("px-4 py-3 min-w-[150px] flex-1"):
                    ui.label(title).classes("text-xs text-gray-500 uppercase")
                    ui.label(val).classes(f"text-xl font-bold text-{color}")

        # Toolbar
        with ui.row().classes("w-full justify-between items-center flex-wrap gap-2"):
            with ui.row().classes("gap-2"):
                ui.button(
                    "Import Hàng Loạt (Acc / Cookie JSON)",
                    icon="group_add",
                    on_click=import_dialog.open,
                ).props("color=primary")
                ui.button("Sync Quota Toàn Dàn", icon="sync", on_click=_sync_all).props("color=secondary")
                ui.button("Thêm Proxy SG", icon="router", on_click=proxy_dialog.open).props("outline")
            ui.button("Làm mới", icon="refresh", on_click=refresh_view.refresh).props("flat")

        # Accounts Table / Cards
        with ui.card().classes("w-full p-4 gap-3"):
            ui.label("Danh Sách Tài Khoản Muse & Thanh Hạn Mức Realtime").classes("text-base font-bold")
            if not accounts:
                ui.label(
                    "Chưa có tài khoản nào. Bấm 'Import Hàng Loạt' để nạp email|pass|proxy hoặc Cookie JSON."
                ).classes("text-sm text-gray-500 italic py-4")
            else:
                for acc in accounts:
                    assert acc.id is not None
                    limit = max(1, acc.credits_limit, acc.credits_remaining)
                    ratio = max(0.0, min(1.0, acc.credits_remaining / limit))
                    reset_dt = ensure_utc(acc.quota_reset_at)
                    reset_label = reset_dt.strftime("%Y-%m-%d %H:%M UTC") if reset_dt else "—"
                    pr_obj = proxy_map.get(acc.proxy_id) if acc.proxy_id else None
                    pr_text = f"{pr_obj.name} ({pr_obj.host}:{pr_obj.port})" if pr_obj else "Local sing-box SG"

                    with ui.row().classes(
                        "w-full items-center justify-between border rounded-lg p-3 gap-3 hover:bg-slate-50"
                    ):
                        with ui.column().classes("min-w-[220px] gap-0.5"):
                            with ui.row().classes("items-center gap-2"):
                                ui.label(acc.email).classes("font-semibold text-sm")
                                ui.badge(
                                    acc.status,
                                    color=STATUS_COLORS.get(acc.status, "grey"),
                                )
                            ui.label(f"Proxy: {pr_text} • Lỗi liên tiếp: {acc.fail_count}").classes(
                                "text-xs text-gray-500"
                            )

                        with ui.column().classes("w-56 gap-1"):
                            with ui.row().classes("w-full justify-between text-xs"):
                                ui.label(f"Credits: {acc.credits_remaining} / {limit}").classes("font-medium")
                                ui.label(f"{ratio * 100:.0f}%").classes("text-gray-500")
                            ui.linear_progress(value=ratio, show_value=False).props(
                                f"color={'positive' if ratio > 0.2 else 'warning'} rounded size=8px"
                            )
                            ui.label(f"Reset: {reset_label}").classes("text-[11px] text-gray-400")

                        with ui.row().classes("gap-1 flex-wrap justify-end"):
                            ui.button(
                                "Lấy OTP Mail",
                                icon="mark_email_read",
                                on_click=lambda _e=None, aid=acc.id: _fetch_otp_now(aid),
                            ).props("size=sm color=teal-7 dense").tooltip(
                                "Đăng nhập mail.412559.xyz rút mã OTP 6 số mới nhất & copy vào Clipboard"
                            )
                            ui.button(
                                "Auto OTP Login",
                                icon="smart_toy",
                                on_click=lambda _e=None, aid=acc.id: _patchright_otp_login(aid),
                            ).props("size=sm color=indigo-7 dense").tooltip(
                                "Tự mở trình duyệt SG, gửi mã & tự điền OTP từ mail.412559.xyz"
                            )
                            ui.button(
                                "Gỡ tay (Manual Assist)",
                                icon="open_in_browser",
                                on_click=lambda _e=None, aid=acc.id: _manual_assist(aid),
                            ).props("size=sm color=amber-8 dense")
                            ui.button(
                                "Sync Quota",
                                icon="sync",
                                on_click=lambda _e=None, aid=acc.id: _sync_one(aid),
                            ).props("size=sm outline dense")
                            if acc.status in ("quarantined", "need_relogin"):
                                ui.button(
                                    "Gỡ cách ly",
                                    icon="healing",
                                    on_click=lambda _e=None, aid=acc.id: _reset_quarantine(aid),
                                ).props("size=sm color=positive dense")
                            ui.button(
                                icon="delete",
                                on_click=lambda _e=None, aid=acc.id: _delete_acc(aid),
                            ).props("size=sm flat color=negative dense")

        # Proxies Sub-section
        if proxies:
            with ui.card().classes("w-full p-4 gap-2"):
                ui.label("Danh Sách Proxy Singapore Riêng").classes("text-sm font-bold")
                for pr in proxies:
                    assert pr.id is not None
                    with ui.row().classes("w-full items-center justify-between text-xs border-b py-1.5"):
                        ui.label(
                            f"{pr.name} • {pr.protocol}://{pr.host}:{pr.port} • Quốc gia: {pr.country_code or 'SG'}"
                        )
                        with ui.row().classes("items-center gap-2"):
                            ui.badge(pr.status, color="positive" if pr.status == "active" else "warning")
                            ui.button(
                                icon="delete",
                                on_click=lambda _e=None, pid=pr.id: _delete_proxy(pid),
                            ).props("size=xs flat color=negative dense")

    with container:
        refresh_view()
        ui.timer(3.0, refresh_view.refresh)
    return container
