from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from nicegui import events, ui
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Character, CharacterAccountMap


def _generate_placeholder_portrait() -> bytes:
    img = np.zeros((256, 256, 3), dtype=np.uint8)
    img[:] = (45, 52, 70)
    cv2.circle(img, (128, 105), 52, (180, 210, 240), -1)
    cv2.ellipse(img, (128, 225), (78, 55), 0, 180, 360, (120, 165, 220), -1)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else b""


def render_characters_tab(ctx: StudioContext) -> ui.column:
    container = ui.column().classes("w-full gap-4")
    upload_state: dict[str, bytes | str | None] = {"bytes": None, "filename": None}

    with ui.card().classes("w-full p-4 gap-3"):
        ui.label("Thêm Nhân Vật Mới Vào Character Vault (Đồng Nhất Khuôn Mặt Xuyên Tài Khoản)").classes(
            "text-base font-bold"
        )
        with ui.row().classes("w-full gap-3 flex-wrap"):
            c_name = ui.input("Tên nhân vật", placeholder="Linh").classes("w-48")
            c_tag = ui.input("@tag (duy nhất)", placeholder="@linh_main").classes("w-48")
            c_seed = ui.number("Default Seed (tùy chọn)", value=7788, format="%.0f").classes("w-44")
            c_lock = ui.input(
                "Character Lock Prompt (khóa trang phục / khuôn mặt / đặc điểm)",
                placeholder="young Vietnamese woman, black bob hair, silver cyberpunk jacket",
            ).classes("flex-1 min-w-[260px]")

        async def _on_face_upload(e: events.UploadEventArguments) -> None:
            upload_state["bytes"] = await e.file.read()
            upload_state["filename"] = e.file.name
            ui.notify(f"Đã chọn ảnh chân dung: {e.file.name}", type="info")

        with ui.row().classes("w-full items-center justify-between flex-wrap gap-3"):
            face_uploader = (
                ui.upload(
                    label="Tải ảnh chân dung gốc (.png / .jpg)",
                    auto_upload=True,
                    max_files=1,
                    on_upload=_on_face_upload,
                )
                .props("accept=.png,.jpg,.jpeg,.webp flat bordered")
                .classes("max-w-md")
            )

            def _save_character() -> None:
                name_val = (c_name.value or "").strip()
                tag_val = (c_tag.value or "").strip()
                if not name_val or not tag_val:
                    ui.notify("Vui lòng nhập Tên nhân vật và @tag", type="warning")
                    return
                img_bytes = upload_state["bytes"]
                fname = str(upload_state["filename"] or "portrait.png")
                if not isinstance(img_bytes, bytes) or not img_bytes:
                    # Allow quick demo creation with generated placeholder portrait if no file uploaded
                    img_bytes = _generate_placeholder_portrait()
                    fname = "placeholder_portrait.png"
                try:
                    seed_val = int(c_seed.value) if c_seed.value is not None else None
                    char = ctx.character_vault.create_character(
                        name=name_val,
                        tag=tag_val,
                        primary_face_source=img_bytes,
                        primary_filename=fname,
                        character_lock_prompt=c_lock.value or "",
                        default_seed=seed_val,
                    )
                    upload_state["bytes"] = None
                    upload_state["filename"] = None
                    face_uploader.reset()
                    c_name.value = ""
                    c_tag.value = ""
                    ui.notify(f"Đã lưu nhân vật {char.name} ({char.tag})", type="positive")
                    refresh_grid.refresh()
                except Exception as exc:
                    ui.notify(f"Lỗi tạo nhân vật: {exc}", type="negative")

            ui.button("Lưu Vào Character Vault", icon="person_add", on_click=_save_character).props(
                "color=primary"
            )

    async def _sync_char_all_accounts(char_id: int) -> None:
        with ctx.db.session() as sess:
            ready_accs = sess.exec(
                select(Account).where(Account.status.in_(["ready", "out_of_quota"]))  # type: ignore[attr-defined]
            ).all()
        if not ready_accs:
            ui.notify("Chưa có tài khoản khả dụng để đồng bộ ảnh nhân vật", type="warning")
            return
        synced = 0
        for acc in ready_accs:
            try:
                await ctx.character_vault.ensure_character_synced(char_id, acc)
                synced += 1
            except Exception as exc:
                ui.notify(f"Sync lỗi trên {acc.email}: {exc}", type="warning")
        ui.notify(f"Đã đồng bộ khuôn mặt lên {synced}/{len(ready_accs)} tài khoản", type="positive")
        refresh_grid.refresh()

    def _delete_char(char_id: int) -> None:
        ctx.db.delete_character_cascade(char_id)
        ui.notify("Đã xóa hồ sơ nhân vật", type="info")
        refresh_grid.refresh()

    @ui.refreshable
    def refresh_grid() -> None:
        with ctx.db.session() as sess:
            chars = sess.exec(select(Character).order_by(Character.id)).all()
            maps = sess.exec(select(CharacterAccountMap)).all()

        sync_counts: dict[int, int] = {}
        for m in maps:
            sync_counts[m.character_id] = sync_counts.get(m.character_id, 0) + 1

        if not chars:
            with ui.card().classes("w-full p-6 items-center"):
                ui.label(
                    "Chưa có nhân vật nào trong Character Vault. Tạo hồ sơ ở trên để giữ đồng nhất khuôn mặt xuyên tài khoản."
                ).classes("text-sm text-gray-500 italic")
            return

        with ui.row().classes("w-full gap-4 flex-wrap"):
            for ch in chars:
                assert ch.id is not None
                p = Path(ch.primary_face_path)
                rel_url = ""
                if p.exists():
                    try:
                        rel = p.resolve().relative_to(ctx.config.characters_dir.resolve())
                        rel_url = f"/characters/{rel.as_posix()}"
                    except ValueError:
                        rel_url = ""

                with ui.card().classes("w-80 p-4 gap-2"):
                    with ui.row().classes("w-full items-center gap-3"):
                        if rel_url:
                            ui.image(rel_url).classes("w-16 h-16 rounded-lg object-cover border")
                        else:
                            ui.icon("face", size="48px").classes("text-gray-400")
                        with ui.column().classes("gap-0.5 flex-1"):
                            ui.label(ch.name).classes("font-bold text-base")
                            ui.badge(ch.tag, color="indigo")
                            ui.label(f"Seed: {ch.default_seed if ch.default_seed is not None else 'Auto'}").classes(
                                "text-xs text-gray-500"
                            )

                    ui.label(ch.character_lock_prompt or "(Chưa đặt character_lock_prompt)").classes(
                        "text-xs text-gray-600 line-clamp-3 min-h-[36px]"
                    )
                    ui.label(
                        f"Đã đồng bộ Asset ID trên: {sync_counts.get(ch.id, 0)} tài khoản"
                    ).classes("text-xs font-medium text-emerald-700")

                    with ui.row().classes("w-full justify-between pt-1"):
                        ui.button(
                            "Sync Toàn Dàn Acc",
                            icon="cloud_upload",
                            on_click=lambda _e=None, cid=ch.id: _sync_char_all_accounts(cid),
                        ).props("size=sm outline color=primary dense")
                        ui.button(
                            icon="delete",
                            on_click=lambda _e=None, cid=ch.id: _delete_char(cid),
                        ).props("size=sm flat color=negative dense")

    with container:
        refresh_grid()
    return container
