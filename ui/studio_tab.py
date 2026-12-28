from __future__ import annotations

import json

from nicegui import events, ui
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Character, Job, utc_now
from engine.importers import SAMPLE_CSV_CONTENT, import_jobs_from_tabular_bytes


JOB_STATUS_COLORS = {
    "queued": "grey-7",
    "uploading": "info",
    "submitted": "primary",
    "downloading": "indigo",
    "done": "positive",
    "failed": "negative",
    "policy_rejected": "deep-orange",
    "paused": "warning",
}


def render_studio_tab(ctx: StudioContext) -> ui.column:
    container = ui.column().classes("w-full gap-4")
    filter_state = {"project": "ALL"}

    with ui.row().classes("w-full gap-4 items-stretch flex-wrap"):
        # Left Card: Single & Auto-Chain Multi-Scene Creator
        with ui.card().classes("flex-1 min-w-[380px] p-4 gap-3"):
            ui.label("Tạo Video Đơn Lẻ & Chuỗi Nối Cảnh Auto-Chain").classes("text-base font-bold")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                proj_input = ui.input("Project Name", value="Project_01").classes("w-44")
                mode_select = ui.select(
                    {
                        "chain": "Auto-Chain (Nối cảnh OpenCV nét nhất)",
                        "char_ref": "Character Ref (Giữ mặt Vault)",
                        "t2v": "Text-to-Video (T2V)",
                        "i2v": "Image-to-Video (I2V)",
                    },
                    value="chain",
                    label="Chế độ tạo",
                ).classes("flex-1 min-w-[220px]")

            @ui.refreshable
            def character_selector_row() -> dict[str, ui.element]:
                with ctx.db.session() as sess:
                    chars = sess.exec(select(Character).order_by(Character.id)).all()
                opts: dict[int, str] = {0: "— Không khóa nhân vật (hoặc tự nhận @tag trong prompt) —"}
                for c in chars:
                    if c.id is not None:
                        opts[c.id] = f"{c.name} ({c.tag})"
                with ui.row().classes("w-full gap-2 items-center"):
                    sel = ui.select(opts, value=0, label="Nhân vật Character Vault").classes("flex-1")
                    ui.button(
                        icon="refresh",
                        on_click=character_selector_row.refresh,
                    ).props("flat dense").tooltip("Làm mới danh sách nhân vật")
                return {"select": sel}

            char_refs = character_selector_row()

            with ui.row().classes("w-full gap-2"):
                style_input = ui.input(
                    "Style Lock (khóa bối cảnh & ánh sáng)",
                    value=ctx.config.muse.default_style_lock,
                ).classes("flex-1")
                seed_input = ui.number("Seed (tùy chọn)", value=None, format="%.0f").classes("w-32")

            scenes_textarea = (
                ui.textarea(
                    "Kịch bản Scene (Mỗi dòng = 1 Scene theo đúng thứ tự Scene 1, Scene 2...)",
                    placeholder=(
                        "@linh bước vào con hẻm neon dưới mưa đêm Singapore\n"
                        "@linh quay lại nhìn biển quảng cáo hologram phản chiếu mặt nước\n"
                        "@linh nhảy lên tàu điện trên cao nhìn ra vịnh Marina Bay"
                    ),
                )
                .classes("w-full")
                .props("rows=5 outlined")
            )

            def _enqueue_scenes() -> None:
                raw_lines = [
                    ln.strip()
                    for ln in (scenes_textarea.value or "").splitlines()
                    if ln.strip()
                ]
                if not raw_lines:
                    ui.notify("Vui lòng nhập ít nhất 1 dòng prompt!", type="warning")
                    return
                proj = (proj_input.value or "Project_01").strip()
                mode = str(mode_select.value or "chain")
                sel_widget = char_refs.get("select")
                chosen_cid = int(sel_widget.value) if (sel_widget and sel_widget.value) else 0

                with ctx.db.session() as sess:
                    existing_max = sess.exec(
                        select(Job)
                        .where(Job.project_name == proj)
                        .order_by(Job.scene_order.desc())  # type: ignore[union-attr]
                    ).first()
                    base_order = existing_max.scene_order if existing_max else 0

                params: dict[str, object] = {}
                if style_input.value and style_input.value.strip():
                    params["style_lock"] = style_input.value.strip()
                if seed_input.value is not None:
                    params["seed"] = int(seed_input.value)

                added = 0
                for idx, line in enumerate(raw_lines, start=1):
                    cid: int | None = chosen_cid if chosen_cid > 0 else None
                    if cid is None:
                        detected = ctx.character_vault.find_character_by_tag_in_prompt(line)
                        if detected is not None:
                            cid = detected.id
                    with ctx.db.session() as sess:
                        job = Job(
                            project_name=proj,
                            scene_order=base_order + idx,
                            mode=mode,
                            prompt=line,
                            character_id=cid,
                            params_json=json.dumps(params, ensure_ascii=False),
                            status="queued",
                        )
                        sess.add(job)
                        sess.commit()
                        added += 1

                scenes_textarea.value = ""
                ctx.scheduler.notify_new_work()
                ui.notify(f"Đã đẩy {added} scene vào hàng đợi dự án '{proj}'", type="positive")
                queue_table_view.refresh()

            with ui.row().classes("w-full justify-end"):
                ui.button(
                    "Đẩy Vào Hàng Đợi Studio",
                    icon="playlist_add",
                    on_click=_enqueue_scenes,
                ).props("color=primary")

        # Right Card: CSV / Excel Drag & Drop Batch Import
        with ui.card().classes("w-96 max-w-full p-4 gap-3 justify-between"):
            with ui.column().classes("w-full gap-2"):
                ui.label("Import Hàng Loạt CSV / Excel (.xlsx)").classes("text-base font-bold")
                ui.label(
                    "Kéo thả file .csv hoặc .xlsx chứa các cột: project_name, scene_order, mode, prompt, character_tag, seed, style_lock."
                ).classes("text-xs text-gray-500")

                async def _on_batch_file(e: events.UploadEventArguments) -> None:
                    try:
                        raw = await e.file.read()
                        created = import_jobs_from_tabular_bytes(
                            raw,
                            e.file.name,
                            db=ctx.db,
                            vault=ctx.character_vault,
                        )
                        batch_uploader.reset()
                        ctx.scheduler.notify_new_work()
                        ui.notify(
                            f"Đã import {len(created)} scene từ {e.file.name}!",
                            type="positive",
                        )
                        queue_table_view.refresh()
                    except Exception as exc:
                        ui.notify(f"Lỗi đọc file CSV/Excel: {exc}", type="negative")

                batch_uploader = (
                    ui.upload(
                        label="Kéo thả CSV / Excel (.csv, .xlsx) vào đây",
                        auto_upload=True,
                        max_files=1,
                        on_upload=_on_batch_file,
                    )
                    .props("accept=.csv,.xlsx,.xlsm flat bordered")
                    .classes("w-full")
                )

            def _download_sample_csv() -> None:
                ui.download.content(
                    SAMPLE_CSV_CONTENT.encode("utf-8-sig"),
                    filename="muse_batch_sample.csv",
                    media_type="text/csv; charset=utf-8",
                )

            ui.button(
                "Tải CSV Mẫu (Sample CSV)",
                icon="download",
                on_click=_download_sample_csv,
            ).props("outline color=secondary").classes("w-full")

    # Queue Action Helpers
    def _retry_failed_jobs() -> None:
        count = 0
        with ctx.db.session() as sess:
            rows = sess.exec(
                select(Job).where(Job.status.in_(["failed", "paused"]))  # type: ignore[attr-defined]
            ).all()
            for j in rows:
                j.status = "queued"
                j.remote_task_id = None
                j.assigned_account_id = None
                j.retry_count = 0
                j.error_log = None
                j.updated_at = utc_now()
                sess.add(j)
                count += 1
            sess.commit()
        ctx.scheduler.notify_new_work()
        ui.notify(f"Đã xếp hàng chạy lại {count} job lỗi/tạm dừng", type="positive")
        queue_table_view.refresh()

    def _clear_completed_jobs() -> None:
        with ctx.db.session() as sess:
            rows = sess.exec(select(Job).where(Job.status == "done")).all()
            for j in rows:
                sess.delete(j)
            sess.commit()
        ui.notify("Đã dọn danh sách job hoàn tất khỏi bảng tiến độ", type="info")
        queue_table_view.refresh()

    def _requeue_single(job_id: int) -> None:
        with ctx.db.session() as sess:
            j = sess.get(Job, job_id)
            if j is not None:
                j.status = "queued"
                j.remote_task_id = None
                j.assigned_account_id = None
                j.retry_count = 0
                j.error_log = None
                j.updated_at = utc_now()
                sess.add(j)
                sess.commit()
        ctx.scheduler.notify_new_work()
        queue_table_view.refresh()

    def _delete_job(job_id: int) -> None:
        with ctx.db.session() as sess:
            j = sess.get(Job, job_id)
            if j is not None:
                sess.delete(j)
                sess.commit()
        queue_table_view.refresh()

    @ui.refreshable
    def queue_table_view() -> None:
        with ctx.db.session() as sess:
            jobs = sess.exec(
                select(Job).order_by(Job.created_at.desc(), Job.scene_order.asc())  # type: ignore[union-attr]
            ).all()
            acc_map = {a.id: a.email for a in sess.exec(select(Account)).all() if a.id is not None}
            char_map = {c.id: c.tag for c in sess.exec(select(Character)).all() if c.id is not None}

        projects = ["ALL"] + sorted({j.project_name for j in jobs})
        if filter_state["project"] not in projects:
            filter_state["project"] = "ALL"

        visible_jobs = (
            jobs
            if filter_state["project"] == "ALL"
            else [j for j in jobs if j.project_name == filter_state["project"]]
        )

        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full justify-between items-center flex-wrap gap-2"):
                ui.label(f"Bảng Tiến Độ Hàng Đợi Realtime ({len(visible_jobs)} scene)").classes(
                    "text-base font-bold"
                )
                with ui.row().classes("items-center gap-2"):
                    ui.select(
                        projects,
                        value=filter_state["project"],
                        label="Lọc theo Project",
                        on_change=lambda e: (
                            filter_state.update({"project": str(e.value)}),
                            queue_table_view.refresh(),
                        ),
                    ).classes("w-48").props("dense outlined")
                    ui.button("Retry Lỗi/Paused", icon="replay", on_click=_retry_failed_jobs).props(
                        "size=sm outline color=primary"
                    )
                    ui.button("Ẩn Job Xong", icon="cleaning_services", on_click=_clear_completed_jobs).props(
                        "size=sm flat"
                    )

            if not visible_jobs:
                ui.label("Hàng đợi đang trống.").classes("text-sm text-gray-500 italic py-4")
            else:
                for j in visible_jobs[:100]:
                    assert j.id is not None
                    acc_label = acc_map.get(j.assigned_account_id, "—") if j.assigned_account_id else "—"
                    char_label = char_map.get(j.character_id, "—") if j.character_id else "—"
                    with ui.row().classes(
                        "w-full items-center justify-between border rounded px-3 py-2 gap-3 text-xs hover:bg-slate-50"
                    ):
                        with ui.row().classes("items-center gap-2 min-w-[240px]"):
                            ui.label(f"#{j.id}").classes("font-mono text-gray-400")
                            ui.label(f"{j.project_name} • Scene {j.scene_order}").classes("font-bold text-sm")
                            ui.badge(j.mode, color="blue-grey")
                            if char_label != "—":
                                ui.badge(char_label, color="indigo")

                        ui.label(j.prompt).classes("flex-1 truncate text-gray-700")

                        with ui.row().classes("items-center gap-2"):
                            ui.label(f"Acc: {acc_label}").classes("text-gray-500")
                            if j.retry_count > 0:
                                ui.badge(f"Retry {j.retry_count}", color="orange")
                            ui.badge(j.status, color=JOB_STATUS_COLORS.get(j.status, "grey"))
                            if j.status in ("failed", "paused", "policy_rejected"):
                                ui.button(
                                    icon="replay",
                                    on_click=lambda _e=None, jid=j.id: _requeue_single(jid),
                                ).props("size=xs flat color=primary dense").tooltip("Chạy lại scene này")
                            ui.button(
                                icon="delete",
                                on_click=lambda _e=None, jid=j.id: _delete_job(jid),
                            ).props("size=xs flat color=negative dense")

                    if j.error_log:
                        ui.label(f"↳ {j.error_log}").classes("text-[11px] text-rose-600 pl-4 -mt-2")

    with container:
        queue_table_view()
        ui.timer(2.0, queue_table_view.refresh)
    return container
