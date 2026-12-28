from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import cv2
import numpy as np
from sqlmodel import select

from core.config import load_config
from core.crypto import CryptoManager
from core.database import Account, CharacterAccountMap, Database, Job
from core.notifier import TelegramNotifier
from core.vpn_manager import VpnManager
from engine.account_pool import AccountPool
from engine.character_vault import CharacterVault
from engine.scheduler import JobScheduler
from engine.video_ops import VideoOps
from muse.auth import MuseAuthManager
from muse.client import MuseClient


def _write_test_portrait(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.zeros((256, 256, 3), dtype=np.uint8)
    cv2.circle(img, (128, 110), 60, (190, 210, 245), -1)
    cv2.circle(img, (108, 98), 8, (30, 30, 30), -1)
    cv2.circle(img, (148, 98), 8, (30, 30, 30), -1)
    cv2.imwrite(str(path), img)
    return path


def _write_sine_wav(path: Path, duration_sec: float = 4.0, sample_rate: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    total_samples = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total_samples):
            val = int(8000 * math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return path


async def test_character_sync_across_account_rotation_and_autochain_merge(tmp_path: Path) -> None:
    """
    End-to-end Phase 5 verification:
      1. Create Character '@linh' in CharacterVault.
      2. Run 3 Auto-Chain scenes where Account A only has 10 credits (runs Scene 1, exhausts quota)
         and Auto-Failover rotates Scene 2 & Scene 3 onto Account B.
      3. Verify CharacterVault automatically uploads '@linh' portrait to BOTH Account A and Account B
         (2 rows in CharacterAccountMap) without re-uploading on Scene 3!
      4. Verify OpenCV Laplacian sharpness selector picks exact frame #25 (the unblurred crisp frame
         synthesized by Mock Mode) as Scene 2 & Scene 3's first_frame_path.
      5. Merge all 3 scenes with FFmpeg crossfade + custom WAV background music and verify output video
         has both video frames and merged AAC audio!
    """
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = True
    cfg.muse.mock_delay_sec = 0.005
    cfg.muse.poll_interval_sec = 0.01
    cfg.muse.mock_poll_cycles = 1
    cfg.muse.credits_per_job = 10
    cfg.scheduler.submit_jitter_min_sec = 0.005
    cfg.scheduler.submit_jitter_max_sec = 0.01
    cfg.video.default_width = 640
    cfg.video.default_height = 360

    db = Database(cfg.db_path)
    db.init_db()
    crypto = CryptoManager(cfg.secret_key_path)
    vpn = VpnManager(cfg, db=db, crypto=crypto)
    auth = MuseAuthManager(cfg, db=db, crypto=crypto, vpn=vpn)
    client = MuseClient(cfg, db=db, crypto=crypto, vpn=vpn, auth=auth)
    notifier = TelegramNotifier(cfg)
    pool = AccountPool(cfg, db=db, auth=auth, client=client, notifier=notifier)
    vault = CharacterVault(cfg, db=db, client=client)
    video_ops = VideoOps(cfg, db=db)
    scheduler = JobScheduler(
        cfg,
        db=db,
        vpn=vpn,
        auth=auth,
        client=client,
        pool=pool,
        notifier=notifier,
        character_vault=vault,
        video_ops=video_ops,
    )

    try:
        src_face = _write_test_portrait(tmp_path / "raw_linh.png")
        char = vault.create_character(
            name="Linh",
            tag="linh",  # Should auto-normalize to @linh
            primary_face_source=src_face,
            character_lock_prompt="Vietnamese cyberpunk courier, silver bob hair, neon visor",
            default_seed=7788,
        )
        assert char.tag == "@linh"
        assert Path(char.primary_face_path).exists()

        # Verify prompt + style lock + default_seed composition
        locked_prompt, seed = vault.compose_prompt_and_seed(
            char.id,  # type: ignore[arg-type]
            "@linh sprinting across rain-slick rooftop",
        )
        assert "silver bob hair" in locked_prompt
        assert cfg.muse.default_style_lock in locked_prompt
        assert seed == 7788

        with db.session() as sess:
            acc_a = Account(
                email="acc_a@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "a"}),
                credits_remaining=10,  # Runs Scene 1, then exhausted!
                credits_limit=100,
            )
            acc_b = Account(
                email="acc_b@example.com",
                cookies_enc=crypto.encrypt_json({"muse_session": "b"}),
                credits_remaining=50,  # Picks up Scene 2 and Scene 3!
                credits_limit=100,
            )
            sess.add_all([acc_a, acc_b])
            sess.commit()

            scenes = [
                Job(
                    project_name="CyberChain",
                    scene_order=1,
                    mode="chain",
                    prompt="@linh enters neon alley",
                    character_id=char.id,
                ),
                Job(
                    project_name="CyberChain",
                    scene_order=2,
                    mode="chain",
                    prompt="@linh leaps onto skytrain",
                    character_id=char.id,
                ),
                Job(
                    project_name="CyberChain",
                    scene_order=3,
                    mode="chain",
                    prompt="@linh lands on glass tower",
                    character_id=char.id,
                ),
            ]
            sess.add_all(scenes)
            sess.commit()

        scheduler.start()
        assert await scheduler.wait_until_idle(timeout=20.0)
        await scheduler.stop()

        with db.session() as sess:
            done_jobs = sess.exec(
                select(Job).where(Job.project_name == "CyberChain").order_by(Job.scene_order)
            ).all()
            mappings = sess.exec(
                select(CharacterAccountMap).where(CharacterAccountMap.character_id == char.id)
            ).all()

        assert [j.status for j in done_jobs] == ["done", "done", "done"]
        # Scene 1 ran on acc_a; Scenes 2 & 3 failed over to acc_b
        assert done_jobs[0].assigned_account_id == acc_a.id
        assert done_jobs[1].assigned_account_id == acc_b.id
        assert done_jobs[2].assigned_account_id == acc_b.id

        # Both accounts automatically received character face upload in CharacterAccountMap!
        mapped_acc_ids = {m.account_id for m in mappings}
        assert mapped_acc_ids == {acc_a.id, acc_b.id}

        # Scene 2 and Scene 3 automatically got extracted sharpest tail frames from Scene 1 and Scene 2!
        assert done_jobs[1].first_frame_path is not None and Path(done_jobs[1].first_frame_path).exists()
        assert done_jobs[2].first_frame_path is not None and Path(done_jobs[2].first_frame_path).exists()

        # Verify OpenCV Variance-of-Laplacian directly selects frame #25 (the unblurred crisp frame out of frames 10..29)
        sharp_check = video_ops.analyze_sharpest_tail_frame(
            done_jobs[0].output_path,  # type: ignore[arg-type]
            tmp_path / "verify_sharp.png",
            tail_frames=20,
        )
        assert sharp_check.scanned_frames == 20
        assert sharp_check.frame_index == 25
        assert sharp_check.laplacian_variance > 50.0

        # Merge all 3 scenes via FFmpeg with crossfade + background music WAV
        bgm_wav = _write_sine_wav(tmp_path / "bgm.wav", duration_sec=5.0)
        merged_mp4 = await video_ops.merge_project_videos(
            "CyberChain",
            crossfade_sec=0.25,
            bgm_path=bgm_wav,
            width=640,
            height=360,
            fps=24,
        )
        assert merged_mp4.exists() and merged_mp4.stat().st_size > 4096
        probe = video_ops.probe_clip(merged_mp4)
        assert probe.has_audio is True
        assert probe.duration_sec > 2.5
    finally:
        await scheduler.stop()
        await vpn.shutdown()
        db.dispose()
