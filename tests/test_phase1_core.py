from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from core.config import load_config
from core.crypto import CryptoManager
from core.database import (
    Account,
    Character,
    CharacterAccountMap,
    Database,
    Job,
    Proxy,
    ensure_utc,
    utc_now,
)


def test_crypto_roundtrip_and_key_persistence(tmp_path: Path) -> None:
    key_file = tmp_path / "storage" / ".secret.key"
    crypto = CryptoManager(key_file)
    assert key_file.exists()

    secret = "p@ssw0rd-TiếngViệt-123"
    enc = crypto.encrypt(secret)
    assert enc is not None and enc != secret
    assert crypto.decrypt(enc) == secret
    assert crypto.encrypt(None) is None
    assert crypto.decrypt(None) is None

    cookies = [{"name": "session", "value": "tok_abc", "domain": ".muse.ai"}]
    enc_json = crypto.encrypt_json(cookies)
    assert crypto.decrypt_json(enc_json) == cookies

    crypto2 = CryptoManager(key_file)
    assert crypto2.decrypt(enc) == secret
    assert crypto2.decrypt_json(enc_json) == cookies


def test_crypto_wrong_key_raises(tmp_path: Path) -> None:
    c1 = CryptoManager(tmp_path / "k1.key")
    c2 = CryptoManager(tmp_path / "k2.key")
    token = c1.encrypt("secret-token")
    with pytest.raises(ValueError):
        c2.decrypt(token)


def test_database_schema_utc_and_constraints(tmp_path: Path) -> None:
    db = Database(tmp_path / "muse_studio.db")
    db.init_db()
    crypto = CryptoManager(tmp_path / ".secret.key")
    reset_at = utc_now() + timedelta(hours=6)

    with db.session() as sess:
        proxy = Proxy(
            name="SG-Node-1",
            protocol="socks5h",
            host="127.0.0.1",
            port=10808,
            password_enc=crypto.encrypt("proxy-pass"),
            country_code="SG",
        )
        sess.add(proxy)
        sess.commit()

        acc = Account(
            email="creator1@example.com",
            password_enc=crypto.encrypt("acc-pass"),
            cookies_enc=crypto.encrypt_json({"sid": "abc"}),
            profile_dir=str(tmp_path / "profiles" / "acc_1"),
            proxy_id=proxy.id,
            credits_remaining=120,
            credits_limit=150,
            quota_reset_at=reset_at,
        )
        sess.add(acc)
        sess.commit()

        char = Character(
            name="Linh",
            tag="@linh_main",
            primary_face_path=str(tmp_path / "characters" / "linh.png"),
            character_lock_prompt="young Vietnamese woman, black bob hair, silver jacket",
            default_seed=4242,
        )
        sess.add(char)
        sess.commit()

        mapping = CharacterAccountMap(
            character_id=char.id,
            account_id=acc.id,
            remote_asset_id="asset_001",
        )
        sess.add(mapping)
        sess.commit()

        job = Job(
            project_name="DemoFilm",
            scene_order=1,
            mode="char_ref",
            prompt="@linh_main walking in neon rain",
            character_id=char.id,
            assigned_account_id=acc.id,
        )
        sess.add(job)
        sess.commit()

    # Detached objects stay readable thanks to expire_on_commit=False
    assert job.id is not None
    assert job.status == "queued"
    assert acc.email == "creator1@example.com"

    # Normalized UTC comparison works safely after SQLite roundtrip
    with db.session() as sess:
        reloaded_acc = sess.get(Account, acc.id)
        assert reloaded_acc is not None
        normalized = ensure_utc(reloaded_acc.quota_reset_at)
        assert normalized is not None and normalized > utc_now()

        # Verify unique constraint on (character_id, account_id)
        dup = CharacterAccountMap(
            character_id=char.id,
            account_id=acc.id,
            remote_asset_id="asset_duplicate",
        )
        sess.add(dup)
        with pytest.raises(IntegrityError):
            sess.commit()

    # Cascade delete helpers preserve foreign-key integrity
    assert db.delete_character_cascade(char.id) is True
    assert db.delete_account_cascade(acc.id) is True
    assert db.delete_proxy_safe(proxy.id) is True
    db.dispose()


def test_config_top_level_use_mock_muse_sync(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("USE_MOCK_MUSE: false\nvpn:\n  socks_port: 10818\n", encoding="utf-8")
    loaded = load_config(cfg_file)
    assert loaded.use_mock_muse is False
    assert loaded.muse.use_mock_muse is False
    assert loaded.vpn.socks_port == 10818

    loaded.use_mock_muse = True
    loaded.save(cfg_file)
    saved_text = cfg_file.read_text(encoding="utf-8")
    assert "USE_MOCK_MUSE: true" in saved_text
