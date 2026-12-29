from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import UniqueConstraint, event, text
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, create_engine, select


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Normalize SQLite naive datetimes back to timezone-aware UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Proxy(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    protocol: str = Field(default="socks5h")
    host: str
    port: int
    username: Optional[str] = None
    password_enc: Optional[str] = None
    country_code: Optional[str] = None
    status: str = Field(default="active", index=True)  # active | cooldown | dead
    fail_count: int = Field(default=0)
    cooldown_until: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None


class Account(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    password_enc: Optional[str] = None
    cookies_enc: Optional[str] = None
    refresh_token_enc: Optional[str] = None
    profile_dir: str = Field(default="")
    proxy_id: Optional[int] = Field(default=None, foreign_key="proxy.id")
    credits_remaining: int = Field(default=0)
    credits_limit: int = Field(default=100)
    quota_reset_at: Optional[datetime] = None
    status: str = Field(
        default="ready", index=True
    )  # ready | busy | cooldown | out_of_quota | need_relogin | quarantined
    fail_count: int = Field(default=0)
    last_used_at: Optional[datetime] = None
    note: Optional[str] = None
    cookies_exp_json: str = Field(default="{}")
    video_timestamps_json: str = Field(default="[]")
    video_cooldown_until: Optional[datetime] = None
    video_cooldown_reason: Optional[str] = None
    video_quota_streak: int = Field(default=0)
    weekly_used_pct: Optional[float] = None
    quota_plan: Optional[str] = None
    extra_tokens_note: Optional[str] = None
    quota_synced_at: Optional[datetime] = None
    otp_pickup_url: Optional[str] = None


class Character(SQLModel, table=True):
    """
    Ingredient Vault entity supporting Characters (@tag), Products (#tag), and Environments ($tag).
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    tag: str = Field(unique=True, index=True)
    asset_kind: str = Field(default="character", index=True)  # character | product | environment
    primary_face_path: str
    extra_images_json: str = Field(default="[]")
    character_lock_prompt: str = Field(default="")
    default_seed: Optional[int] = None


class CharacterAccountMap(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("character_id", "account_id", name="uq_character_account"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    character_id: int = Field(foreign_key="character.id", index=True)
    account_id: int = Field(foreign_key="account.id", index=True)
    remote_asset_id: str
    uploaded_at: datetime = Field(default_factory=utc_now)


class Job(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    project_name: str = Field(index=True)
    scene_order: int = Field(default=1)
    mode: str = Field(default="t2v")  # t2v | i2v | char_ref | chain
    prompt: str
    character_id: Optional[int] = Field(default=None, foreign_key="character.id")
    extra_ingredient_ids_json: str = Field(default="[]")
    first_frame_path: Optional[str] = None
    last_frame_path: Optional[str] = None
    storyboard_path: Optional[str] = None
    narration_text: Optional[str] = None
    voice_id: str = Field(default="vi-VN-HoaiMyNeural")
    voice_audio_path: Optional[str] = None
    subtitle_ass_path: Optional[str] = None
    camera_preset_json: str = Field(default="{}")
    sfx_tag: Optional[str] = None
    is_broll: bool = Field(default=False)
    enable_lipsync: bool = Field(default=False)
    takes_count: int = Field(default=1)
    qa_score: Optional[float] = None
    params_json: str = Field(default="{}")
    assigned_account_id: Optional[int] = Field(default=None, foreign_key="account.id")
    remote_task_id: Optional[str] = None
    status: str = Field(
        default="queued", index=True
    )  # queued | uploading | submitted | downloading | done | failed | policy_rejected | paused
    retry_count: int = Field(default=0)
    output_path: Optional[str] = None
    media_sha256: Optional[str] = None
    error_log: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


_MIGRATION_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "account": [
        ("credits_limit", "INTEGER NOT NULL DEFAULT 100"),
        ("cookies_exp_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("video_timestamps_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("video_cooldown_until", "DATETIME"),
        ("video_cooldown_reason", "TEXT"),
        ("video_quota_streak", "INTEGER NOT NULL DEFAULT 0"),
        ("weekly_used_pct", "REAL"),
        ("quota_plan", "TEXT"),
        ("extra_tokens_note", "TEXT"),
        ("quota_synced_at", "DATETIME"),
        ("otp_pickup_url", "TEXT"),
    ],
    "character": [
        ("asset_kind", "TEXT NOT NULL DEFAULT 'character'"),
    ],
    "job": [
        ("media_sha256", "TEXT"),
        ("extra_ingredient_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("storyboard_path", "TEXT"),
        ("narration_text", "TEXT"),
        ("voice_id", "TEXT NOT NULL DEFAULT 'vi-VN-HoaiMyNeural'"),
        ("voice_audio_path", "TEXT"),
        ("subtitle_ass_path", "TEXT"),
        ("camera_preset_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("sfx_tag", "TEXT"),
        ("is_broll", "INTEGER NOT NULL DEFAULT 0"),
        ("enable_lipsync", "INTEGER NOT NULL DEFAULT 0"),
        ("takes_count", "INTEGER NOT NULL DEFAULT 1"),
        ("qa_score", "REAL"),
    ],
}


class Database:
    """SQLite/SQLModel database wrapper with WAL mode, FK enforcement, and non-destructive column migration."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{self.db_path.as_posix()}"
        self.engine: Engine = create_engine(
            url,
            echo=False,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        self._register_sqlite_pragmas()

    def _register_sqlite_pragmas(self) -> None:
        @event.listens_for(self.engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=30000;")
            cursor.close()

    def init_db(self) -> None:
        SQLModel.metadata.create_all(self.engine)
        self._migrate_sqlite_columns()

    def _migrate_sqlite_columns(self) -> None:
        with self.engine.begin() as conn:
            for table_name, cols in _MIGRATION_COLUMNS.items():
                rows = conn.execute(text(f"PRAGMA table_info({table_name});")).fetchall()
                existing = {str(r[1]) for r in rows}
                for col_name, col_def in cols:
                    if col_name not in existing:
                        conn.execute(
                            text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def};")
                        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as sess:
            yield sess

    def delete_account_cascade(self, account_id: int) -> bool:
        with self.session() as sess:
            acc = sess.get(Account, account_id)
            if acc is None:
                return False
            for m in sess.exec(
                select(CharacterAccountMap).where(CharacterAccountMap.account_id == account_id)
            ).all():
                sess.delete(m)
            for j in sess.exec(
                select(Job).where(Job.assigned_account_id == account_id)
            ).all():
                j.assigned_account_id = None
                sess.add(j)
            sess.delete(acc)
            sess.commit()
            return True

    def delete_character_cascade(self, character_id: int) -> bool:
        with self.session() as sess:
            char = sess.get(Character, character_id)
            if char is None:
                return False
            for m in sess.exec(
                select(CharacterAccountMap).where(CharacterAccountMap.character_id == character_id)
            ).all():
                sess.delete(m)
            for j in sess.exec(
                select(Job).where(Job.character_id == character_id)
            ).all():
                j.character_id = None
                sess.add(j)
            sess.delete(char)
            sess.commit()
            return True

    def delete_proxy_safe(self, proxy_id: int) -> bool:
        with self.session() as sess:
            proxy = sess.get(Proxy, proxy_id)
            if proxy is None:
                return False
            for acc in sess.exec(
                select(Account).where(Account.proxy_id == proxy_id)
            ).all():
                acc.proxy_id = None
                sess.add(acc)
            sess.delete(proxy)
            sess.commit()
            return True

    def dispose(self) -> None:
        self.engine.dispose()
