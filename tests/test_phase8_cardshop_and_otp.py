from __future__ import annotations

from pathlib import Path

from sqlmodel import select

from core.config import load_config
from core.crypto import CryptoManager
from core.database import Account, Database
from engine.importers import bulk_import_accounts_text


def test_cardshop_four_dash_bulk_import_and_encryption(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "config.yaml")
    db = Database(cfg.db_path)
    db.init_db()
    crypto = CryptoManager(cfg.secret_key_path)

    cardshop_payload = """
    demo_user_01@example.test----DemoPassAlpha01
    demo_user_02@example.test----DemoPassBravo02
    demo_user_03@example.test----DemoPassCharlie03----103.253.145.10:1080
    colon_user@example.test:ColonPass99
    """
    try:
        stats = bulk_import_accounts_text(
            cardshop_payload,
            config=cfg,
            db=db,
            crypto=crypto,
        )
        assert stats == {"created": 4, "updated": 0, "errors": 0}

        with db.session() as sess:
            accs = sess.exec(select(Account).order_by(Account.id)).all()
        assert len(accs) == 4
        assert accs[0].email == "demo_user_01@example.test"
        assert crypto.decrypt(accs[0].password_enc) == "DemoPassAlpha01"
        assert accs[2].proxy_id is not None
        assert crypto.decrypt(accs[3].password_enc) == "ColonPass99"

        # Verify passwordless labeled card-shop format (`账号：...----验证码网址：https://xingxuanai.shop/a/...`)
        xingxuan_payload = (
            "账号：demo_otp_user@example.test----验证码网址：https://xingxuanai.shop/a/demo_otp_user@example.test"
            "----本号自带邀请码(这是本号自己的邀请码，无需您填写)：DEMO01----【登录必看教程】\n"
            "【登录必看教程：末尾独立说明行不会报错】\n"
        )
        stats_xx = bulk_import_accounts_text(xingxuan_payload, config=cfg, db=db, crypto=crypto)
        assert stats_xx == {"created": 1, "updated": 0, "errors": 0}
        with db.session() as sess:
            xx_acc = sess.exec(select(Account).where(Account.email == "demo_otp_user@example.test")).first()
        assert xx_acc is not None
        assert xx_acc.otp_pickup_url == "https://xingxuanai.shop/a/demo_otp_user@example.test"
        assert xx_acc.note == "Invite: DEMO01"
    finally:
        db.dispose()
