from __future__ import annotations

import json
import time
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import httpx
import numpy as np
import pytest

from core.context import StudioContext
from core.database import Account, Job, ensure_utc, utc_now
from engine.importers import bulk_import_accounts_text, import_jobs_from_tabular_bytes
from muse import hatch_proto as pb, noise_client
from muse.auth import MuseAuthManager, SessionCredentials
from muse.client import (
    parse_human_weekly_reset,
    parse_subscription_rsc_payload,
    parse_usage_dialog_text,
)
from muse.errors import MuseOutputError, MusePolicyError, MuseQuotaError
from muse.noise_client import (
    HatchNoiseConnection,
    _dh,
    _NoiseSymmetric,
    _NoiseXXHandshake,
    allocate_inline_budgets,
    prepare_reference_attachments,
)
from muse.prompts_core import (
    ReferenceAttachmentSpec,
    compile_muse_video_prompt,
    normalize_image_to_aspect,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey


@pytest.mark.parametrize("linked", [False, True])
async def test_live_video_requires_a_resource_linked_to_the_current_turn(monkeypatch, linked) -> None:
    now = 0.0
    monkeypatch.setattr(noise_client, "time", SimpleNamespace(monotonic=lambda: now))
    connection = HatchNoiseConnection({}, "")
    stream = SimpleNamespace(body=bytearray())
    connection._subscribe_stream_id = 1
    connection._responses[1] = stream
    download = AsyncMock(return_value=b"current video")
    monkeypatch.setattr(connection, "download_sandbox_bytes", download)

    def emit(event, payload):
        stream.body.extend(json.dumps({"event": event, "payload": payload}).encode() + b"\n")

    async def submit(_method, _path, body, **kwargs):
        emit("delta.presentation", {"path": "workspace/old.mp4"})
        emit("delta.presentation", {"message_id": "old", "path": "workspace/other.mp4",
                                    "chat_context": {"device_id": "previous-turn"}})
        if linked:
            emit("delta.presentation", {"message_id": "current", "path": "workspace/current.mp4"})
        emit("delta.message_done", {"message_id": "current", "status": "completed",
                                    "chat_context": {"device_id": body["node_id"]}})
        return SimpleNamespace(status=200)

    async def wait(*args):
        nonlocal now
        now += 30

    monkeypatch.setattr(connection, "request", submit)
    monkeypatch.setattr(connection, "_wait_update", wait)
    if linked:
        result = await connection.execute_turn("Render this scene", timeout_sec=20)
        assert result["data"] == b"current video"
        assert download.await_args.args[0]["path"] == "sandbox://workspace/current.mp4"
    else:
        with pytest.raises(MuseOutputError) as exc:
            await connection.execute_turn("Render this scene", timeout_sec=20)
        assert exc.value.error_code == "UNMATCHED_MUSE_VIDEO"
        download.assert_not_awaited()


def test_hatch_proto_pure_python_wire_roundtrip_and_noise_xx_handshake() -> None:
    # 1. Negative int64 chunk_id + explicit zero chunk_index roundtrip
    tf = pb.NoiseTransportFrame(chunk_id=-7291847192837419283, chunk_index=0, total_chunks=2, payload=b"\x00\xffhello")
    raw_tf = tf.SerializeToString()
    parsed_tf = pb.NoiseTransportFrame.FromString(raw_tf)
    assert parsed_tf.chunk_id == -7291847192837419283
    assert parsed_tf.chunk_index == 0
    assert parsed_tf.total_chunks == 2
    assert parsed_tf.payload == b"\x00\xffhello"

    # 2. ServiceFrame -> ApplicationRequest roundtrip
    req = pb.ApplicationRequest(
        verb="POST",
        path="/chat/stream",
        headers=[pb.Header(key="x-app-id", value="hatch-web"), pb.Header(key="Content-Type", value="application/json")],
        body=b'{"items":[]}',
        end_body=True,
    )
    sf = pb.ServiceFrame(stream_id=42, request=req)
    sf_parsed = pb.ServiceFrame.FromString(sf.SerializeToString())
    assert sf_parsed.stream_id == 42
    assert sf_parsed.WhichOneof("kind") == "request"
    assert sf_parsed.request is not None
    assert sf_parsed.request.verb == "POST"
    assert sf_parsed.request.path == "/chat/stream"
    assert [(h.key, h.value) for h in sf_parsed.request.headers] == [
        ("x-app-id", "hatch-web"),
        ("Content-Type", "application/json"),
    ]
    assert sf_parsed.request.body == b'{"items":[]}'
    assert sf_parsed.request.end_body is True

    # 3. Full Noise_XX_25519_AESGCM_SHA256 client <-> simulated server cryptographic handshake
    client_hs = _NoiseXXHandshake()
    m1 = client_hs.msg1()
    # In Noise_XX message 1 (`-> e`), payload (34-byte protobuf nonce) is mixed into hash unencrypted: 32 + 34 = 66 bytes
    assert len(m1) == 32 + 34

    # Server side of Noise_XX
    srv_sym = _NoiseSymmetric()
    client_e_pub = m1[:32]
    srv_sym.mix_hash(client_e_pub)
    client_nonce_proto = srv_sym.decrypt_hash(m1[32:])
    assert client_nonce_proto == b"\x0a\x20" + client_hs.client_nonce

    srv_e = X25519PrivateKey.generate()
    srv_s = X25519PrivateKey.generate()
    srv_e_pub = srv_e.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    srv_s_pub = srv_s.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    srv_sym.mix_hash(srv_e_pub)
    srv_sym.mix_key(_dh(srv_e, client_e_pub))
    enc_srv_s = srv_sym.encrypt_hash(srv_s_pub)
    srv_sym.mix_key(_dh(srv_s, client_e_pub))
    enc_challenge = srv_sym.encrypt_hash(b"ok")
    m2 = srv_e_pub + enc_srv_s + enc_challenge

    assert client_hs.read_msg2(m2) == b"ok"
    m3 = client_hs.msg3(b"")
    c_send, c_recv = client_hs.split()

    client_s_pub = srv_sym.decrypt_hash(m3[:48])
    srv_sym.mix_key(_dh(srv_e, client_s_pub))
    assert srv_sym.decrypt_hash(m3[48:]) == b""
    s_recv, s_send = srv_sym.split()

    ct = c_send.enc(b"", b"hello-hatch-vm")
    assert s_recv.dec(b"", ct) == b"hello-hatch-vm"
    ct2 = s_send.enc(b"", b"vm-reply")
    assert c_recv.dec(b"", ct2) == b"vm-reply"


def test_inline_7mib_budget_webp_transcode_prompt_compiler_and_aspect_normalizer(tmp_path: Path) -> None:
    # 1. Fair-share 7 MiB budget allocation + WebP auto-transcode to JPEG
    budgets = allocate_inline_budgets([500_000, 6_000_000, 6_000_000], total_budget=7_000_000)
    assert budgets[0] == 500_000
    assert sum(budgets) <= 7_000_000

    webp_img = tmp_path / "sample.webp"
    canvas = np.zeros((400, 400, 3), dtype=np.uint8)
    canvas[:, :] = (40, 140, 240)
    cv2.imwrite(str(webp_img), canvas)
    prepared = prepare_reference_attachments([webp_img])
    assert len(prepared) == 1
    data, mime, fname = prepared[0]
    assert mime == "image/jpeg"
    assert fname.endswith(".jpg")
    assert data.startswith(b"\xff\xd8\xff")

    # 2. MoonReel Strict Aspect Ratio normalizer (`1:1` -> `1280x720` and `720x1280`)
    norm_16x9 = normalize_image_to_aspect(webp_img, tmp_path / "out_16x9.png", aspect_mode="16:9")
    im_w = cv2.imread(str(norm_16x9))
    assert im_w is not None and im_w.shape[:2] == (720, 1280)

    norm_9x16 = normalize_image_to_aspect(webp_img, tmp_path / "out_9x16.png", aspect_mode="9:16_blur", fit_mode="contain")
    im_v = cv2.imread(str(norm_9x16))
    assert im_v is not None and im_v.shape[:2] == (1280, 720)

    # 3. Multi-ref role prompt compiler + Audio/Lip policy + Quota/Policy regex classifiers
    compiled = compile_muse_video_prompt(
        "Nhân vật giới thiệu sản phẩm dưới nắng vàng",
        mode="i2v",
        attachments=[
            ReferenceAttachmentSpec(path=str(norm_16x9), role="first_frame"),
            ReferenceAttachmentSpec(path=str(norm_9x16), role="prop", tag="#serum"),
        ],
        aspect_mode="16:9",
        has_post_voiceover=True,
        enable_lipsync=False,
    )
    assert "@Image1" in compiled and "@Image2" in compiled
    assert "I2V ANCHOR MOTION" in compiled
    assert "AUDIO/LIP POLICY" in compiled
    assert "Avoid:" in compiled

    with pytest.raises(MuseQuotaError) as q_weekly:
        HatchNoiseConnection._classify_text_failure("You have reached your rolling 7 days video limit.")
    assert q_weekly.value.error_code == "WEEKLY_VIDEO_QUOTA_EXCEEDED"

    with pytest.raises(MusePolicyError):
        HatchNoiseConnection._classify_text_failure("Sorry, I cannot generate that video as it violates our content policy.")


async def test_smart_escalating_cooldown_one_tap_scrub_shorts_zip_txt_and_local_api(tmp_path: Path) -> None:
    ctx = StudioContext(tmp_path / "config.yaml")
    ctx.config.use_mock_muse = True
    ctx.config.muse.mock_delay_sec = 0.01
    ctx.config.muse.mock_poll_cycles = 1
    ctx.config.muse.local_api_key = "test-key-123"
    ctx.config.scheduler.submit_jitter_min_sec = 0.0
    ctx.config.scheduler.submit_jitter_max_sec = 0.0

    try:
        bulk_import_accounts_text(
            "acc_core@example.com----Pass123!",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )
        with ctx.db.session() as sess:
            acc = sess.get(Account, 1)
            assert acc is not None

        # 1. Verify Ephemeral Auth Cookie scrubbing & One-Tap renewal window check
        now_ts = int(time.time())
        saved_acc = ctx.auth.persist_credentials(
            acc,
            SessionCredentials(
                cookies={
                    "hatch_sess": "live_sess_val",
                    "__Host-hatch_one_tap": "onetap_tok",
                    "hatch_native_auth_csrf": "SHOULD_BE_STRIPPED",
                },
                cookies_exp={
                    "hatch_sess": now_ts + 5 * 86400,  # <15 days left -> triggers pre-emptive One-Tap renewal!
                    "__Host-hatch_one_tap": now_ts + 60 * 86400,
                },
            ),
        )
        loaded_ck = ctx.auth.load_session_cookies(saved_acc)
        loaded_ce = MuseAuthManager.load_cookies_exp(saved_acc)
        assert "hatch_native_auth_csrf" not in loaded_ck
        assert MuseAuthManager.needs_one_tap_renewal(loaded_ck, loaded_ce, now_ts) is True

        # 2. Verify Smart Escalating Video Cooldown (1h -> 2h -> 6h / 7-day weekly) in Live Mode simulation
        ctx.config.use_mock_muse = False
        await ctx.pool.mark_out_of_quota(1, reason="Video limit reached", error_code="VIDEO_QUOTA_EXCEEDED")
        with ctx.db.session() as sess:
            a_c1 = sess.get(Account, 1)
            assert a_c1 is not None and a_c1.quota_reset_at is not None
            delta_h1 = (ensure_utc(a_c1.quota_reset_at) - utc_now()).total_seconds() / 3600.0
            assert 0.4 <= delta_h1 <= 1.2

        await ctx.pool.mark_out_of_quota(1, reason="Weekly 7 days limit reached", error_code="WEEKLY_VIDEO_QUOTA_EXCEEDED")
        with ctx.db.session() as sess:
            a_wk = sess.get(Account, 1)
            assert a_wk is not None and a_wk.quota_reset_at is not None
            delta_days = (ensure_utc(a_wk.quota_reset_at) - utc_now()).total_seconds() / 86400.0
            assert 6.8 <= delta_days <= 7.1
            # Restore account back to ready for Mock E2E pipeline below
            a_wk.status = "ready"
            a_wk.credits_remaining = 100
            a_wk.video_cooldown_until = None
            a_wk.quota_reset_at = utc_now() + timedelta(hours=24)
            sess.add(a_wk)
            sess.commit()
        ctx.config.use_mock_muse = True

        # 3. Verify AutoMuse / bitgacon `.txt` batch import -> run scheduler -> MoonReel 3-Shorts + ZIP Packager
        txt_bytes = (
            "# Kịch bản thử nghiệm TXT\n"
            "Cảnh biển bình minh rực rỡ || Chào ngày mới tràn đầy năng lượng\n"
            "Cảnh phố cổ lung linh ánh đèn || Hương vị truyền thống khó quên\n"
            "Cảnh đỉnh núi mây mù hùng vĩ || Chinh phục mọi giới hạn mới\n"
        ).encode("utf-8-sig")
        imported = import_jobs_from_tabular_bytes(
            txt_bytes,
            "PhimNganTXT.txt",
            db=ctx.db,
            vault=ctx.character_vault,
        )
        assert len(imported) == 3
        assert imported[0].project_name == "PhimNganTXT"
        assert imported[0].narration_text == "Chào ngày mới tràn đầy năng lượng"

        ctx.scheduler.start()
        assert await ctx.scheduler.wait_until_idle(timeout=20.0)
        await ctx.scheduler.stop()

        shorts = await ctx.video_ops.export_three_vertical_shorts("PhimNganTXT", max_shorts=3)
        assert len(shorts) == 3
        cap = cv2.VideoCapture(str(shorts[0]))
        sw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        sh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        assert (sw, sh) == (1080, 1920)

        zip_pack = await ctx.video_ops.export_project_zip("PhimNganTXT")
        assert zip_pack.is_file()
        with zipfile.ZipFile(zip_pack, "r") as zf:
            names = zf.namelist()
        assert any(n.startswith("scenes/") for n in names)
        assert any(n.startswith("shorts/") for n in names)

        # 4. Verify Built-in Local Muse2API Gateway (`http://127.0.0.1:<port>/v1/...`)
        bound_port = await ctx.local_api.start(port=0)
        base = f"http://127.0.0.1:{bound_port}/v1"
        headers = {"Authorization": "Bearer test-key-123"}

        async with httpx.AsyncClient(timeout=15.0) as hc:
            r_unauth = await hc.get(f"{base}/models")
            assert r_unauth.status_code == 401

            r_models = await hc.get(f"{base}/models", headers=headers)
            assert r_models.status_code == 200
            assert {m["id"] for m in r_models.json()["data"]} == {"muse-chat", "muse-image", "muse-video"}

            r_chat = await hc.post(
                f"{base}/chat/completions",
                headers=headers,
                json={"model": "muse-chat", "messages": [{"role": "user", "content": "Xin chào Muse"}]},
            )
            assert r_chat.status_code == 200
            assert "Xin chào Muse" in r_chat.json()["choices"][0]["message"]["content"]

            r_img = await hc.post(
                f"{base}/images/generations",
                headers=headers,
                json={"prompt": "Bãi biển hoàng hôn", "size": "1280x720"},
            )
            assert r_img.status_code == 200
            assert len(r_img.json()["data"][0]["b64_json"]) > 200

            r_vid = await hc.post(
                f"{base}/videos/generations",
                headers=headers,
                json={"prompt": "Drone bay qua vịnh Hạ Long", "project_name": "API_Test"},
            )
            assert r_vid.status_code == 200
            vid_job_id = r_vid.json()["job_id"]
            assert await ctx.scheduler.wait_until_idle(timeout=15.0)

            r_vst = await hc.get(f"{base}/videos/generations/{vid_job_id}", headers=headers)
            assert r_vst.status_code == 200
            assert r_vst.json()["status"] == "done"
            assert Path(r_vst.json()["output_path"]).is_file()
    finally:
        await ctx.shutdown()


def test_real_muse_subscription_rsc_and_dialog_quota_parsers(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    ref_now = datetime(2026, 12, 26, 0, 0, 0, tzinfo=timezone.utc)

    # 1. Exact Next.js Server Action (`fetchSubscriptionAction`) RSC response captured from live muse.ai
    rsc_body = (
        '0:{"a":"$@1","q":"","i":false}\n'
        '1:{"success":true,"subscription":{"subscriptionType":"FREE",'
        '"tier":{"tierId":"hatch_free","name":"Muse Free","tierCode":"HATCH_FREE","isPaid":false,"rank":0},'
        '"usage":{"state":"METERED","percentUsed":21,"resetsAt":1798828168,"quotaStatus":"SUFFICIENT"},'
        '"statusSubtitle":"Weekly limit resets on Jan 1","usageRowLabel":"Free plan",'
        '"usageRowValueLabel":"21% used","topupBalance":40000000,"topupTotal":40000000,'
        '"topupRowLabel":"Additional tokens","topupRowValueLabel":"0% used (1B tokens left)"}}\n'
    )
    q_rsc = parse_subscription_rsc_payload(rsc_body, now_dt=ref_now)
    assert q_rsc is not None
    assert q_rsc.measured_live is True
    assert q_rsc.weekly_used_pct == 21.0
    assert q_rsc.credits_remaining == 79
    assert q_rsc.credits_limit == 100
    assert q_rsc.plan_name == "Free plan"
    assert q_rsc.extra_tokens_note == "0% used (1B tokens left)"
    assert q_rsc.quota_reset_at == datetime.fromtimestamp(1798828168, tz=timezone.utc)

    # 2. English Settings -> Usage modal DOM fallback parser
    en_dialog = (
        "Settings\nGeneral\nMeta Account\nUsage\nFree plan\n"
        "Weekly limit resets on Jan 1\n12% used\nAdditional tokens\nNever expires\n"
        "0% used (1B tokens left)\nUpgrade\nLanguage\nAppearance"
    )
    q_en = parse_usage_dialog_text(en_dialog, now_dt=ref_now)
    assert q_en is not None
    assert q_en.measured_live is True
    assert q_en.weekly_used_pct == 12.0
    assert q_en.credits_remaining == 88
    assert q_en.plan_name == "Free plan"
    assert q_en.extra_tokens_note == "0% used (1B tokens left)"
    assert q_en.quota_reset_at == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    # 3. Chinese Settings -> Usage modal DOM fallback parser
    zh_dialog = "设置\n通用\n用量\n免费计划\n每周额度将于 1月2日 重置\n已使用 35%\n额外代币\n已使用 0% (剩余 2B)\n语言"
    q_zh = parse_usage_dialog_text(zh_dialog, now_dt=ref_now)
    assert q_zh is not None
    assert q_zh.weekly_used_pct == 35.0
    assert q_zh.credits_remaining == 65
    assert q_zh.quota_reset_at == datetime(2027, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
    assert parse_human_weekly_reset("Jan 1", now_dt=ref_now) == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    # 4. Verify Real Mode fleet summary keeps unmeasured (`weekly_used_pct=None`) strictly distinct from 0%
    ctx = StudioContext(tmp_path / "cfg_real_quota.yaml")
    ctx.config.use_mock_muse = False
    try:
        bulk_import_accounts_text(
            "real1@example.com----Pass1!\nreal2@example.com----Pass2!",
            config=ctx.config,
            db=ctx.db,
            crypto=ctx.crypto,
        )
        s_before = ctx.pool.get_fleet_summary()
        assert s_before.measured_accounts == 0
        assert s_before.total_capacity == 0  # Unmeasured, never fabricated 200!
        assert s_before.ready_accounts == 2

        with ctx.db.session() as sess:
            a1 = sess.get(Account, 1)
            assert a1 is not None
            assert a1.weekly_used_pct is None
            assert ctx.pool.has_usable_quota(a1) is True
            a1.weekly_used_pct = 12.0
            a1.credits_remaining = 88
            a1.credits_limit = 100
            sess.add(a1)
            sess.commit()

        s_after = ctx.pool.get_fleet_summary()
        assert s_after.measured_accounts == 1
        assert s_after.remaining_credits == 88
        assert s_after.total_capacity == 100
        assert s_after.remaining_pct == 88.0
    finally:
        ctx.db.dispose()
