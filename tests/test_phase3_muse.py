from __future__ import annotations

from pathlib import Path

import pytest

from core.config import load_config
from core.crypto import CryptoManager
from core.database import Account, Database
from core.vpn_manager import KillSwitchError, VpnManager
from muse.auth import MuseAuthManager
from muse.client import MuseClient, VideoSubmitRequest
from muse.errors import (
    MuseAuthError,
    MuseCaptchaError,
    MusePolicyError,
    MuseQuotaError,
    MuseTransientError,
    classify_muse_response,
    classify_transport_exception,
)


def test_classify_all_five_muse_errors_and_preserve_kill_switch() -> None:
    # 200 OK passes cleanly
    classify_muse_response(200, {"ok": True, "task_id": "123"})

    # 1. Quota Error (402 / 429 / credit keywords)
    with pytest.raises(MuseQuotaError):
        classify_muse_response(402, {"error_code": "OUT_OF_CREDITS", "message": "No credits left"})
    with pytest.raises(MuseQuotaError):
        classify_muse_response(429, {"message": "Daily generation limit exceeded"})

    # 2. Policy Error (NSFW / moderation - even on 400/422/451)
    with pytest.raises(MusePolicyError):
        classify_muse_response(422, {"error_code": "NSFW_DETECTED", "message": "Blocked by safety policy"})
    with pytest.raises(MusePolicyError):
        classify_muse_response(451, "Prohibited content")

    # 3. Auth Error (401 / 403 session expired)
    with pytest.raises(MuseAuthError):
        classify_muse_response(401, {"message": "Session token expired"})
    with pytest.raises(MuseAuthError):
        classify_muse_response(403, {"error_code": "INVALID_COOKIE"})

    # 4. Captcha Error (takes priority over generic 403/429!)
    with pytest.raises(MuseCaptchaError):
        classify_muse_response(403, {"error_code": "TURNSTILE_CHALLENGE", "message": "Captcha required"})

    # 5. Transient Error (500/502/503/504 & transport failures)
    with pytest.raises(MuseTransientError):
        classify_muse_response(503, "Service Unavailable")

    mapped = classify_transport_exception(TimeoutError("Connection timed out"))
    assert isinstance(mapped, MuseTransientError)

    # KillSwitchError MUST NOT be downgraded into MuseTransientError
    ks = KillSwitchError("Non-SG IP blocked")
    assert classify_transport_exception(ks) is ks


async def test_manual_login_refresh_and_mock_client_lifecycle(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.yaml")
    cfg.use_mock_muse = True
    cfg.muse.mock_delay_sec = 0.01
    cfg.muse.mock_poll_cycles = 2

    db = Database(cfg.db_path)
    db.init_db()
    crypto = CryptoManager(cfg.secret_key_path)
    vpn = VpnManager(cfg, db=db, crypto=crypto)
    auth = MuseAuthManager(cfg, db=db, crypto=crypto, vpn=vpn)
    client = MuseClient(cfg, db=db, crypto=crypto, vpn=vpn, auth=auth)

    try:
        with db.session() as sess:
            acc = Account(
                email="studio_acc1@example.com",
                password_enc=crypto.encrypt("Secret123!"),
                credits_remaining=25,
                credits_limit=100,
            )
            sess.add(acc)
            sess.commit()

        # Manual login + refresh_session
        creds = await auth.login_manual_assist(acc)
        assert cfg.resolve_path(acc.profile_dir).exists()
        assert "muse_session" in creds.cookies

        with db.session() as sess:
            reloaded = sess.get(Account, acc.id)
            assert reloaded is not None

        c4 = await auth.refresh_session(reloaded)
        assert c4.refresh_token is not None

        # Verify Mock Client: quota -> upload -> submit -> poll -> download playable MP4
        quota = await client.get_quota(reloaded)
        assert quota.credits_remaining == 25

        face_img = cfg.characters_dir / "face.png"
        face_img.write_bytes(b"fake-png-header")
        asset_id = await client.upload_character_image(reloaded, face_img, "Linh")
        assert asset_id.startswith("mock_char_")

        req = VideoSubmitRequest(
            project_name="Ep01",
            scene_order=1,
            mode="char_ref",
            prompt="@linh walking through Marina Bay",
            character_asset_id=asset_id,
        )
        task_id = await client.submit_video_job(reloaded, req)

        st1 = await client.poll_task_status(reloaded, task_id)
        assert st1.status == "processing"
        st2 = await client.poll_task_status(reloaded, task_id)
        assert st2.status == "succeeded"
        assert st2.download_url is not None

        out_mp4 = cfg.outputs_dir / "ep01_s01.mp4"
        await client.download_video(reloaded, st2.download_url, out_mp4)
        assert out_mp4.exists() and out_mp4.stat().st_size > 1024

        # Trigger each error deterministically through Mock prompts
        for tag, exc_cls in (
            ("[MOCK_POLICY]", MusePolicyError),
            ("[MOCK_QUOTA]", MuseQuotaError),
            ("[MOCK_AUTH]", MuseAuthError),
            ("[MOCK_CAPTCHA]", MuseCaptchaError),
            ("[MOCK_TRANSIENT]", MuseTransientError),
        ):
            with pytest.raises(exc_cls):
                await client.submit_video_job(
                    reloaded,
                    VideoSubmitRequest(
                        project_name="ErrTest",
                        scene_order=1,
                        mode="t2v",
                        prompt=f"Test scene {tag}",
                    ),
                )
    finally:
        await vpn.shutdown()
        db.dispose()
