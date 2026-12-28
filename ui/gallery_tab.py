from __future__ import annotations

import json
import time
from pathlib import Path

from nicegui import events, ui
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Job
from engine.importers import regen_scene_job


def _to_outputs_url(ctx: StudioContext, file_path: str | Path, bust_token: int | float = 0) -> str:
    p = Path(file_path)
    if not p.exists():
        return ""
    try:
        rel = p.resolve().relative_to(ctx.config.outputs_dir.resolve())
        stamp = int(bust_token or p.stat().st_mtime)
        return f"/outputs/{rel.as_posix()}?v={stamp}"
    except ValueError:
        return ""


def render_gallery_tab(ctx: StudioContext) -> ui.column:
    container = ui.column().classes("w-full gap-4")
    view_state: dict[str, str | None] = {
        "project": None,
        "bgm_path": None,
        "merged_url": None,
        "merged_file": None,
    }

    # 1-Click Regen Dialog
    regen_target: dict[str, int] = {"job_id": 0}
    with ui.dialog() as regen_dialog, ui.card().classes("w-[600px] max-w-full p-5 gap-3"):
        regen_title = ui.label("1-Click Regen Scene").classes("text-lg font-bold")
        regen_mode = ui.select(["chain", "char_ref", "t2v", "i2v"], value="chain", label="Chế độ")
        regen_seed = ui.number("Seed (để trống nếu giữ nguyên)", value=None, format="%.0f")
        regen_prompt = ui.textarea("Chỉnh sửa Prompt cho Scene này").classes("w-full").props("rows=4 outlined")
        regen_rechain = ui.checkbox(
            "Tự động nối lại các Scene Auto-Chain phía sau bằng khung hình nét nhất mới",
            value=True,
        )

        def _confirm_regen() -> None:
            jid = regen_target["job_id"]
            if not jid:
                return
            try:
                seed_val = int(regen_seed.value) if regen_seed.value is not None else None
                job = regen_scene_job(
                    ctx.db,
                    jid,
                    new_prompt=regen_prompt.value,
                    new_mode=str(regen_mode.value),
                    new_seed=seed_val,
                    rechain_downstream=bool(regen_rechain.value),
                )
                regen_dialog.close()
                if ctx.scheduler.state != "running":
                    ctx.scheduler.start()
                else:
                    ctx.scheduler.notify_new_work()
                ui.notify(
                    f"Đã đưa {job.project_name} Scene {job.scene_order} vào tạo lại ngay!",
                    type="positive",
                )
                gallery_view.refresh()
            except Exception as exc:
                ui.notify(f"Lỗi Regen: {exc}", type="negative")

        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Hủy", on_click=regen_dialog.close).props("flat")
            ui.button("Tạo Lại Ngay (1-Click Regen)", icon="auto_fix_high", on_click=_confirm_regen).props(
                "color=primary"
            )

    def _open_regen_dialog(job: Job) -> None:
        assert job.id is not None
        regen_target["job_id"] = job.id
        regen_title.text = f"1-Click Regen • {job.project_name} — Scene {job.scene_order}"
        regen_mode.value = job.mode
        regen_prompt.value = job.prompt
        seed_val = None
        if job.params_json:
            try:
                seed_val = json.loads(job.params_json).get("seed")
            except Exception:
                seed_val = None
        regen_seed.value = seed_val
        regen_dialog.open()

    async def _on_bgm_upload(e: events.UploadEventArguments) -> None:
        bgm_dir = ctx.config.outputs_dir / "_bgm"
        bgm_dir.mkdir(parents=True, exist_ok=True)
        dest = bgm_dir / e.file.name
        await e.file.save(dest)
        view_state["bgm_path"] = str(dest)
        ui.notify(f"Đã nạp nhạc nền BGM: {e.file.name}", type="positive")
        gallery_view.refresh()

    async def _merge_selected_project(xfade_sec: float) -> None:
        proj = view_state["project"]
        if not proj:
            ui.notify("Hãy chọn một Project có các scene đã hoàn thành để ghép", type="warning")
            return
        ui.notify(f"Đang chạy FFmpeg ghép video dự án '{proj}'...", type="info")
        try:
            merged_path = await ctx.video_ops.merge_project_videos(
                proj,
                crossfade_sec=xfade_sec,
                bgm_path=view_state["bgm_path"],
            )
            view_state["merged_file"] = str(merged_path)
            view_state["merged_url"] = _to_outputs_url(ctx, merged_path, time.time())
            await ctx.notifier.notify_batch_completed(
                proj,
                total_scenes=0,
                merged_path=str(merged_path),
            )
            ui.notify(f"Đã xuất phim hoàn chỉnh: {merged_path.name}", type="positive")
            gallery_view.refresh()
        except Exception as exc:
            ui.notify(f"FFmpeg Merge lỗi: {exc}", type="negative")

    @ui.refreshable
    def gallery_view() -> None:
        with ctx.db.session() as sess:
            all_jobs = sess.exec(
                select(Job).order_by(Job.project_name.asc(), Job.scene_order.asc())  # type: ignore[union-attr]
            ).all()
            acc_map = {a.id: a.email for a in sess.exec(select(Account)).all() if a.id is not None}

        projects = sorted({j.project_name for j in all_jobs})
        if projects and (view_state["project"] not in projects):
            view_state["project"] = projects[0]

        # Top Control & FFmpeg Merge Bar
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-3"):
                with ui.row().classes("items-center gap-3"):
                    ui.select(
                        projects if projects else ["(Chưa có Project)"],
                        value=view_state["project"] if projects else "(Chưa có Project)",
                        label="Chọn Project Xem & Duyệt Nhanh",
                        on_change=lambda e: (
                            view_state.update({"project": str(e.value), "merged_url": None}),
                            gallery_view.refresh(),
                        ),
                    ).classes("w-64")
                    xfade_num = ui.number(
                        "Crossfade (giây)",
                        value=ctx.config.video.crossfade_sec,
                        min=0.0,
                        max=3.0,
                        step=0.05,
                        format="%.2f",
                    ).classes("w-36")
                    ui.upload(
                        label="Nhạc nền BGM (.mp3/.wav)",
                        auto_upload=True,
                        max_files=1,
                        on_upload=_on_bgm_upload,
                    ).props("accept=.mp3,.wav,.m4a,.aac flat dense").classes("w-56")

                with ui.row().classes("items-center gap-2"):
                    if view_state["bgm_path"]:
                        ui.badge(f"BGM: {Path(view_state['bgm_path']).name}", color="teal")
                    ui.button(
                        "Merge FFmpeg Xuất Video Hoàn Chỉnh",
                        icon="movie_creation",
                        on_click=lambda: _merge_selected_project(float(xfade_num.value or 0.0)),
                    ).props("color=primary")
                    ui.button(icon="refresh", on_click=gallery_view.refresh).props("flat")

            # Merged Movie Preview Banner if exists
            proj = view_state["project"]
            if proj:
                safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in proj)
                default_merged = ctx.config.outputs_dir / safe_proj / f"{safe_proj}_merged.mp4"
                merged_path = Path(view_state["merged_file"]) if view_state["merged_file"] else default_merged
                if merged_path.exists() and safe_proj in str(merged_path):
                    m_url = view_state["merged_url"] or _to_outputs_url(ctx, merged_path)
                    with ui.row().classes(
                        "w-full items-center gap-4 bg-emerald-50 border border-emerald-200 rounded-lg p-3"
                    ):
                        ui.video(m_url).classes("w-80 rounded shadow")
                        with ui.column().classes("gap-2 flex-1"):
                            ui.label(f"Phim Ghép Hoàn Chỉnh: {merged_path.name}").classes(
                                "font-bold text-emerald-900"
                            )
                            ui.label(str(merged_path)).classes("text-xs font-mono text-gray-600")
                            ui.button(
                                "Tải Phim MP4 Về Máy",
                                icon="download",
                                on_click=lambda mp=merged_path: ui.download.content(
                                    mp.read_bytes(),
                                    filename=mp.name,
                                    media_type="video/mp4",
                                ),
                            ).props("color=positive size=sm")

        # Scene Cards Grid
        if not projects or not view_state["project"]:
            with ui.card().classes("w-full p-8 items-center"):
                ui.label("Chưa có video nào trong Gallery. Hãy tạo scene tại tab Studio & Batch Queue.").classes(
                    "text-sm text-gray-500 italic"
                )
            return

        proj_jobs = [j for j in all_jobs if j.project_name == view_state["project"]]
        with ui.row().classes("w-full gap-4 flex-wrap"):
            for j in proj_jobs:
                vid_url = _to_outputs_url(ctx, j.output_path) if j.output_path else ""
                acc_email = acc_map.get(j.assigned_account_id, "—") if j.assigned_account_id else "—"
                with ui.card().classes("w-[350px] p-3 gap-2 justify-between"):
                    with ui.column().classes("w-full gap-2"):
                        with ui.row().classes("w-full justify-between items-center"):
                            ui.label(f"Scene {j.scene_order}").classes("font-bold text-base")
                            with ui.row().classes("gap-1"):
                                ui.badge(j.mode, color="blue-grey")
                                ui.badge(
                                    j.status,
                                    color="positive" if j.status == "done" else "warning",
                                )

                        if j.status == "done" and vid_url:
                            ui.video(vid_url).classes("w-full rounded bg-black aspect-video")
                        else:
                            with ui.column().classes(
                                "w-full aspect-video bg-slate-100 rounded items-center justify-center p-3"
                            ):
                                ui.icon("hourglass_top", size="32px").classes("text-gray-400")
                                ui.label(f"Trạng thái: {j.status}").classes("text-xs text-gray-500")
                                if j.error_log:
                                    ui.label(j.error_log[:120]).classes(
                                        "text-[11px] text-rose-600 text-center"
                                    )

                        ui.label(j.prompt).classes("text-xs text-gray-700 line-clamp-3")
                        ui.label(f"Tài khoản tạo: {acc_email}").classes("text-[11px] text-gray-400")

                    with ui.row().classes("w-full justify-between pt-1"):
                        ui.button(
                            "1-Click Regen",
                            icon="auto_fix_high",
                            on_click=lambda _e=None, job_obj=j: _open_regen_dialog(job_obj),
                        ).props("size=sm color=amber-8 dense")
                        if j.status == "done" and j.output_path and Path(j.output_path).exists():
                            out_p = Path(j.output_path)
                            ui.button(
                                "Tải Scene",
                                icon="download",
                                on_click=lambda _e=None, p=out_p: ui.download.content(
                                    p.read_bytes(),
                                    filename=p.name,
                                    media_type="video/mp4",
                                ),
                            ).props("size=sm outline dense")

    with container:
        gallery_view()
    return container
