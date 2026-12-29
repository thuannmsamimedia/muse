from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata
from uuid import uuid4

import cv2
import numpy as np
from sqlalchemy import text
from sqlmodel import select

from core.context import StudioContext
from core.database import Job, utc_now
from engine.codex_film_planner import CodexFilmPlanner, validate_film_plan
from muse.prompts_core import ReferenceAttachmentSpec


@dataclass
class FilmDraft:
    key: str
    title: str
    brief: str
    scene_count: int
    aspect: str
    lock_images: list[str]
    opening_image: str
    plan: dict | None = None
    total_seconds: int | None = None

    def durations(self) -> list[int]:
        seconds, remainder = divmod(self.total_seconds or 6 * self.scene_count, self.scene_count)
        return [seconds + (i < remainder) for i in range(self.scene_count)]


def _read_photo(path: Path) -> np.ndarray | None:
    try:
        data = path.read_bytes()
        return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR) if data else None
    except (OSError, cv2.error):
        return None


def _save_input(path: Path, target: Path) -> None:
    image = _read_photo(path)
    if image is None:
        raise ValueError(f"Không đọc được ảnh {path.name}. Hãy chọn PNG, JPG hoặc WebP.")
    scale = min(1, 1920 / max(image.shape[:2]))
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    target.write_bytes(cv2.imencode(".png", image)[1].tobytes())


class MuseFilm:
    def __init__(self, context: StudioContext, planner: CodexFilmPlanner | None = None) -> None:
        self.ctx = context
        self.planner = planner or CodexFilmPlanner()
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def directory(self, draft: FilmDraft) -> Path:
        return self.ctx.config.project_output_dir(draft.key)

    def output(self, draft: FilmDraft) -> Path:
        return self.directory(draft) / f"{draft.key}_master.mp4"

    def _save(self, draft: FilmDraft) -> None:
        manifest = self.directory(draft) / "film.json"
        pending = manifest.with_suffix(".tmp")
        pending.write_text(json.dumps(asdict(draft), ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(manifest)

    def drafts(self) -> list[FilmDraft]:
        result = []
        for path in self.ctx.config.outputs_dir.glob("*/film.json"):
            try:
                draft = FilmDraft(**json.loads(path.read_text(encoding="utf-8")))
                if draft.key != path.parent.name:
                    continue
                result.append((path.stat().st_mtime, draft))
            except (OSError, ValueError, TypeError):
                continue
        return [draft for _, draft in sorted(result, key=lambda item: item[0], reverse=True)]

    def create(
        self,
        title: str,
        brief: str,
        scene_count: int,
        aspect: str,
        lock_images: list[Path],
        opening: Path,
        total_seconds: int | None = None,
    ) -> FilmDraft:
        if len(lock_images) > 4:
            raise ValueError("Chọn tối đa 4 ảnh khóa bổ sung của cùng nhân vật hoặc nhóm nhân vật.")
        if not 1 <= scene_count <= 30 or aspect not in {"16:9", "9:16"}:
            raise ValueError("Chọn 1–30 cảnh và tỷ lệ 16:9 hoặc 9:16.")
        total_seconds = total_seconds if total_seconds is not None else 6 * scene_count
        if not 4 * scene_count <= total_seconds <= 10 * scene_count:
            raise ValueError("Đặt thời lượng từ 4 đến 10 giây cho mỗi cảnh.")
        title = title.strip() or "Phim Muse"
        plain_title = unicodedata.normalize("NFKD", title.replace("đ", "d").replace("Đ", "D"))
        ascii_title = plain_title.encode("ascii", errors="ignore").decode("ascii")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", ascii_title).strip("_")[:40] or "Phim_Muse"
        key = f"{slug}_{uuid4().hex[:8]}"
        opening_name = f"{key}_opening.png"
        lock_names = [f"{key}_lock_{index}.png" for index in range(1, len(lock_images) + 1)]
        draft = FilmDraft(
            key, title, brief.strip(), scene_count, aspect,
            lock_names or [opening_name], opening_name, total_seconds=total_seconds,
        )
        directory = self.directory(draft)
        directory.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory.parent, prefix=".film-") as temporary:
            stage = Path(temporary)
            for path, name in zip(lock_images, lock_names):
                _save_input(path, stage / name)
            _save_input(opening, stage / draft.opening_image)
            (stage / "film.json").write_text(
                json.dumps(asdict(draft), ensure_ascii=False, indent=2), encoding="utf-8",
            )
            stage.rename(directory)
        return draft

    def image_path(self, draft: FilmDraft, number: int) -> Path:
        name = draft.opening_image if number == 1 else f"{draft.key}_frame_{number:02d}.png"
        return self.directory(draft) / name

    def jobs(self, draft: FilmDraft) -> list[Job]:
        with self.ctx.db.session() as session:
            return list(session.exec(
                select(Job).where(Job.project_name == draft.key).order_by(Job.scene_order)
            ).all())

    async def run(self, draft: FilmDraft, *, retry: bool = False) -> None:
        async with self._locks[draft.key]:
            jobs = self.jobs(draft)
            if jobs:
                if retry:
                    await asyncio.to_thread(self._retry_failed, draft, jobs)
            else:
                directory = self.directory(draft)
                lock_images = [directory / name for name in draft.lock_images]
                opening = directory / draft.opening_image
                if draft.plan is None:
                    draft.plan = await self.planner.plan(
                        draft.brief, draft.scene_count, draft.aspect, lock_images, opening,
                        durations=draft.durations(),
                    )
                    self._save(draft)
                draft.plan = validate_film_plan(draft.plan, draft.scene_count)
                await self._generate_images(draft, lock_images)
                self._queue_scenes(draft, lock_images)
            self.ctx.scheduler.start(project_name=draft.key)

    async def _generate_images(self, draft: FilmDraft, lock_images: list[Path]) -> None:
        assert draft.plan is not None
        missing = [
            number for number in range(2, draft.scene_count + 2)
            if not self.image_path(draft, number).is_file()
        ]
        if not missing:
            return
        lease = await self.ctx.pool.acquire_account(allow_zero_credits=self.ctx.config.use_mock_muse)
        if lease is None:
            raise RuntimeError("Chưa có tài khoản Muse rảnh để tạo ảnh. Kiểm tra tài khoản rồi bấm Chạy tiếp.")
        try:
            for number in missing:
                is_ending = number == draft.scene_count + 1
                scene = draft.plan["scenes"][number - 1] if not is_ending else {
                    "continues": True, "image_prompt": draft.plan["ending_image_prompt"],
                }
                previous = self.image_path(draft, number - 1)
                target = self.image_path(draft, number)
                pending = target.with_suffix(".pending.png")
                refs = [ReferenceAttachmentSpec(path=str(path), role="character") for path in lock_images]
                reference_note = "Use the attached opening image as scene context as well."
                if previous not in lock_images:
                    refs.append(ReferenceAttachmentSpec(path=str(previous), role="reference"))
                    reference_note = "The additional attachment is the preceding scene for color and screen direction."
                bridge = (
                    "This shot continues the preceding action. Preserve camera side, direction and positions; "
                    "advance to the new body pose described below."
                    if scene["continues"] else
                    "This is a cut. Change the framing as described while preserving the same cast and world."
                )
                prompt = (
                    f"The first {len(lock_images)} attached images lock the same character or cast. "
                    f"{reference_note} Continuity: {draft.plan['continuity']}. {bridge} "
                    f"New keyframe: {scene['image_prompt']}"
                )
                await self.ctx.client.generate_storyboard_frame(
                    lease.account, prompt, pending, title="Khung kết phim" if is_ending else f"Cảnh {number:02d}",
                    reference_images=refs, aspect_mode=draft.aspect, allow_placeholder=False,
                )
                generated = _read_photo(pending)
                if generated is None:
                    label = "khung kết phim" if is_ending else f"cảnh {number}"
                    raise RuntimeError(f"Muse chưa trả về ảnh hợp lệ cho {label}.")
                thumbnail = cv2.resize(generated, (160, 90), interpolation=cv2.INTER_AREA)
                for ref in refs:
                    source = _read_photo(Path(ref.path))
                    if source is not None:
                        original = cv2.resize(source, (160, 90), interpolation=cv2.INTER_AREA)
                        if cv2.absdiff(thumbnail, original).mean() < 0.5:
                            label = "khung kết phim" if is_ending else f"cảnh {number}"
                            raise RuntimeError(f"Muse trả lại ảnh tham chiếu cho {label}. Bấm Chạy tiếp để tạo ảnh mới.")
                pending.replace(target)
        finally:
            await lease.release()

    def _queue_scenes(self, draft: FilmDraft, lock_images: list[Path]) -> None:
        assert draft.plan is not None
        scenes = draft.plan["scenes"]
        if any(not self.image_path(draft, i).is_file() for i in range(1, draft.scene_count + 2)):
            raise RuntimeError("Còn thiếu ảnh mở màn hoặc khung kết phim.")
        with self.ctx.db.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            existing = session.exec(select(Job.id).where(Job.project_name == draft.key)).first()
            if existing is not None:
                return
            for number, (scene, duration) in enumerate(zip(scenes, draft.durations()), 1):
                start = self.image_path(draft, number)
                next_scene_follows = number < len(scenes) and scenes[number]["continues"]
                end = self.image_path(draft, number + 1) if next_scene_follows or number == len(scenes) else None
                prompt = (
                    f"{scene['motion_prompt']} "
                    "Animate actual subject pose changes through multiple beats. Do not substitute "
                    "camera zoom, translations of a still, a slideshow or a freeze for the action. "
                    f"Keep the same characters throughout; match the attached identity photos. "
                    f"Continuity: {draft.plan['continuity']}. Use natural ambient sound only."
                )
                session.add(Job(
                    project_name=draft.key, scene_order=number, mode="i2v", prompt=prompt,
                    first_frame_path=str(start), last_frame_path=str(end) if end else None,
                    storyboard_path=str(start), takes_count=1, params_json=json.dumps({
                        "aspect_mode": draft.aspect, "duration": duration, "normalize_aspect": True,
                        "extra_ref_paths": [str(path) for path in lock_images if path != start],
                    }),
                ))
            session.commit()

    @staticmethod
    def _duplicate_clips(jobs: list[Job]) -> list[tuple[Job, Job]]:
        by_size: dict[int, list[Job]] = defaultdict(list)
        for job in jobs:
            if job.status != "done" or not job.output_path:
                continue
            try:
                by_size[Path(job.output_path).stat().st_size].append(job)
            except OSError:
                continue

        duplicates: list[tuple[Job, Job]] = []
        for group in by_size.values():
            if len(group) < 2:
                continue
            originals: dict[str, Job] = {}
            for job in sorted(group, key=lambda item: (item.updated_at, item.scene_order)):
                try:
                    with Path(job.output_path).open("rb") as clip:
                        digest = hashlib.file_digest(clip, "sha256").hexdigest()
                except OSError:
                    continue
                original = originals.setdefault(digest, job)
                if original is not job:
                    duplicates.append((job, original))
        return duplicates

    def _retry_failed(self, draft: FilmDraft, jobs: list[Job]) -> None:
        duplicates = self._duplicate_clips(jobs)
        with self.ctx.db.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            queued_duplicates = False
            for duplicate, _ in duplicates:
                job = session.get(Job, duplicate.id)
                if job is None or job.status != "done" or job.updated_at != duplicate.updated_at:
                    continue
                job.status = "queued"
                job.remote_task_id = None
                job.assigned_account_id = None
                job.output_path = None
                job.media_sha256 = None
                job.qa_score = None
                job.retry_count = 0
                job.error_log = None
                job.updated_at = utc_now()
                queued_duplicates = True
            failed = session.exec(select(Job).where(
                Job.project_name == draft.key, Job.status.in_(("failed", "paused")),
            )).all()
            for job in failed:
                job.status = "submitted" if job.remote_task_id else "queued"
                if not job.remote_task_id:
                    job.assigned_account_id = None
                job.retry_count = 0
                job.error_log = None
                job.updated_at = utc_now()
            master = self.output(draft)
            previous = None
            if queued_duplicates and master.is_file():
                previous = master.with_name(f"{master.stem}_previous_{uuid4().hex[:8]}.mp4")
                master.rename(previous)
            try:
                session.commit()
            except Exception:
                if previous is not None and not master.exists():
                    previous.rename(master)
                raise

    async def merge(self, draft: FilmDraft) -> Path:
        async with self._locks[draft.key]:
            target = self.output(draft)
            jobs = self.jobs(draft)
            duplicates = await asyncio.to_thread(self._duplicate_clips, jobs)
            if duplicates:
                duplicate, original = duplicates[0]
                raise RuntimeError(
                    f"Video cảnh {duplicate.scene_order:02d} trùng cảnh {original.scene_order:02d}. "
                    "Bấm Chạy tiếp để tạo lại các cảnh trùng."
                )
            if target.is_file() and target.stat().st_size > 0:
                return target
            if (
                [job.scene_order for job in jobs] != list(range(1, draft.scene_count + 1))
                or any(
                    job.status != "done" or not job.output_path or not Path(job.output_path).is_file()
                    for job in jobs
                )
            ):
                raise RuntimeError("Chưa có đủ clip Muse để ghép phim.")
            width, height = (720, 1280) if draft.aspect == "9:16" else (1280, 720)
            pending = target.with_suffix(".pending.mp4")
            await self.ctx.video_ops.merge_clips(
                [job.output_path for job in jobs if job.output_path], pending,
                crossfade_sec=0, width=width, height=height, fps=24,
                clip_durations_sec=draft.durations(),
            )
            pending.replace(target)
            return target
