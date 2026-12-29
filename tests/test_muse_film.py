from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from core.context import StudioContext
from core.database import Account, Job, utc_now
from engine.muse_film import FilmDraft, MuseFilm
from muse.errors import MuseTransientError


class _Planner:
    calls = 0

    async def plan(self, brief, count, aspect, locks, opening, *, durations):
        self.calls += 1
        assert brief == "Con vật đi qua rừng" and aspect == "16:9"
        assert len(locks) == 1 and locks[0].is_file() and opening.is_file()
        assert durations == [7, 7, 6]
        return {
            "continuity": "The animal has distinctive white markings and remains in the same woods.",
            "ending_image_prompt": "The same animal has come to a full stop by the tree.",
            "scenes": [
                {
                    "title": f"Cảnh {index}",
                    "image_prompt": f"Opening image for movement {index}",
                    "motion_prompt": f"The animal changes its footing in movement {index}",
                    "continues": index == 2,
                }
                for index in range(1, count + 1)
            ],
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("add_lock_image", [False, True])
async def test_film_resumes_images_and_renders_only_its_own_scenes(tmp_path: Path, monkeypatch, add_lock_image) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "USE_MOCK_MUSE: true\n"
        "muse:\n  mock_delay_sec: 0.01\n  mock_poll_cycles: 1\n  poll_interval_sec: 0.05\n"
        "scheduler:\n  submit_jitter_min_sec: 0\n  submit_jitter_max_sec: 0\n"
        "video:\n  prefer_nvenc: false\n  smart_anti_glitch_trim: false\n",
        encoding="utf-8",
    )
    ctx = StudioContext(config)
    await ctx.startup(auto_start_scheduler=False)
    try:
        with ctx.db.session() as session:
            session.add(Account(
                email="test-film@example.test", status="ready", credits_remaining=100,
                cookies_enc=ctx.crypto.encrypt_json({"muse_session": "test"}),
            ))
            legacy = Job(project_name="Old_Project", prompt="Old unrelated job")
            session.add(legacy)
            session.commit()
            legacy_id = legacy.id

        lock, opening = tmp_path / "lock.png", tmp_path / "opening.png"
        assert cv2.imwrite(str(lock), np.full((72, 128, 3), (5, 75, 180), dtype=np.uint8))
        assert cv2.imwrite(str(opening), np.full((72, 128, 3), (40, 65, 180), dtype=np.uint8))
        planner = _Planner()
        films = MuseFilm(ctx, planner)
        draft = films.create(
            "Phim thử", "Con vật đi qua rừng", 3, "16:9",
            [lock] if add_lock_image else [], opening, total_seconds=20,
        )
        original_generator = ctx.client.generate_storyboard_frame
        calls = []

        async def generate(account, prompt, target, **kwargs):
            calls.append((target.name, kwargs["reference_images"]))
            assert kwargs["allow_placeholder"] is False
            if len(calls) == 2:
                raise MuseTransientError("Test interruption after saving scene 2")
            return await original_generator(account, prompt, target, **kwargs)

        monkeypatch.setattr(ctx.client, "generate_storyboard_frame", generate)
        with pytest.raises(MuseTransientError, match="Test interruption"):
            await films.run(draft)
        assert films.jobs(draft) == []
        assert films.image_path(draft, 2).is_file()
        assert not films.image_path(draft, 3).is_file()

        resumed = films.drafts()[0]
        await films.run(resumed)
        assert planner.calls == 1
        expect_first_refs = [draft.lock_images[0], draft.opening_image] if add_lock_image else [draft.opening_image]
        assert [Path(ref.path).name for ref in calls[0][1]] == expect_first_refs
        assert [Path(ref.path).name for ref in calls[-2][1]] == [draft.lock_images[0], films.image_path(draft, 2).name]
        assert [Path(ref.path).name for ref in calls[-1][1]] == [draft.lock_images[0], films.image_path(draft, 3).name]
        jobs = films.jobs(resumed)
        assert len(jobs) == 3
        assert jobs[0].last_frame_path == jobs[1].first_frame_path
        assert jobs[1].last_frame_path is None
        assert jobs[2].last_frame_path == str(films.image_path(draft, 4))
        assert [json.loads(job.params_json)["duration"] for job in jobs] == [7, 7, 6]
        for job in jobs:
            assert Path(job.first_frame_path).is_file()
            identity = films.directory(draft) / draft.lock_images[0]
            assert json.loads(job.params_json)["extra_ref_paths"] == (
                [] if str(identity) == job.first_frame_path else [str(identity)]
            )
        assert await ctx.scheduler.wait_until_idle(timeout=20)
        assert all(job.status == "done" for job in films.jobs(draft))
        with ctx.db.session() as session:
            assert session.get(Job, legacy_id).status == "queued"

        final = await films.merge(resumed)
        assert final == films.output(draft)
        assert final.stat().st_size > 0
        assert ctx.video_ops.probe_clip(final).duration_sec == pytest.approx(20, abs=0.08)
    finally:
        await ctx.shutdown()


@pytest.mark.parametrize("existing_master", [False, True])
async def test_film_resume_queues_legacy_duplicates_before_merging(
    tmp_path: Path, monkeypatch, existing_master: bool,
) -> None:
    ctx = StudioContext(tmp_path / "config.yaml")
    ctx.db.init_db()
    start = Mock()
    monkeypatch.setattr(ctx.scheduler, "start", start)
    films = MuseFilm(ctx)
    draft = FilmDraft("film", "Film", "", 3, "16:9", [], "opening.png")
    directory = films.directory(draft)
    directory.mkdir(parents=True, exist_ok=True)
    master = films.output(draft)
    if existing_master:
        master.write_bytes(b"old master")
    now = utc_now()
    try:
        with ctx.db.session() as session:
            for scene, content in enumerate((b"original", b"distinct", b"original"), 1):
                clip = directory / f"scene_{scene}.mp4"
                clip.write_bytes(content)
                session.add(Job(
                    project_name=draft.key, scene_order=scene, prompt=f"Prompt {scene}",
                    status="done", output_path=str(clip), remote_task_id=f"muse_live_{scene}",
                    updated_at=now + timedelta(seconds=scene),
                ))
            session.commit()

        with pytest.raises(RuntimeError, match="cảnh 03 trùng cảnh 01"):
            await films.merge(draft)
        assert master.exists() == existing_master

        await films.run(draft, retry=True)
        first, second, third = films.jobs(draft)
        assert first.status == second.status == "done"
        assert third.status == "queued" and third.output_path is None and third.remote_task_id is None
        assert third.prompt == "Prompt 3"
        assert (directory / "scene_3.mp4").read_bytes() == b"original"
        assert not master.exists()
        backups = list(directory.glob("film_master_previous_*.mp4"))
        assert len(backups) == int(existing_master)
        if existing_master:
            assert backups[0].read_bytes() == b"old master"
        start.assert_called_once_with(project_name=draft.key)
    finally:
        ctx.db.dispose()
