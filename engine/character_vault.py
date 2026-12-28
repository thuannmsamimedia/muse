from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from core.config import StudioConfig
from core.database import Account, Character, CharacterAccountMap, Database, utc_now
from muse.client import MuseClient

logger = logging.getLogger("muse_studio.character_vault")

KIND_PREFIX = {
    "character": "@",
    "product": "#",
    "environment": "$",
}


def normalize_character_tag(raw_tag: str, asset_kind: str = "character") -> str:
    """
    Normalize ingredient tags:
      - character   -> `@linh`
      - product     -> `#serum` (preserves `#` if user typed `#`, or prefixes `#` for product)
      - environment -> `$cafe`  (preserves `$` if user typed `$`, or prefixes `$` for environment)
    """
    cleaned = raw_tag.strip()
    if not cleaned:
        raise ValueError("Ingredient tag cannot be empty")

    if cleaned[0] in ("@", "#", "$"):
        prefix = cleaned[0]
        body = cleaned[1:]
    else:
        prefix = KIND_PREFIX.get(asset_kind.strip().lower(), "@")
        body = cleaned

    safe_body = re.sub(r"[^a-zA-Z0-9_\-]", "_", body).strip("_")
    if not safe_body:
        raise ValueError(f"Invalid tag body in {raw_tag!r}")
    return f"{prefix}{safe_body.lower()}"


class CharacterVault:
    """
    Feature [03] Multi-Ingredient Vault (Characters `@tag`, Products `#tag`, Environments `$tag`):
    Stores reference images in storage/characters/, synchronizes remote_asset_id across rotated
    Muse accounts via CharacterAccountMap, and locks combined visual descriptions into prompts.
    """

    def __init__(
        self,
        config: StudioConfig,
        db: Database,
        client: MuseClient,
    ) -> None:
        self.config = config
        self.db = db
        self.client = client
        self._sync_locks: dict[tuple[int, int], asyncio.Lock] = {}

    def _get_sync_lock(self, character_id: int, account_id: int) -> asyncio.Lock:
        key = (character_id, account_id)
        lock = self._sync_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._sync_locks[key] = lock
        return lock

    def create_character(
        self,
        *,
        name: str,
        tag: str,
        primary_face_source: str | Path | bytes,
        primary_filename: str = "face.png",
        character_lock_prompt: str = "",
        default_seed: int | None = None,
        extra_image_sources: list[str | Path] | None = None,
        asset_kind: str = "character",
    ) -> Character:
        kind = asset_kind.strip().lower()
        if kind not in KIND_PREFIX:
            kind = "character"
        norm_tag = normalize_character_tag(tag, asset_kind=kind)
        if norm_tag.startswith("#"):
            kind = "product"
        elif norm_tag.startswith("$"):
            kind = "environment"

        safe_stem = f"{kind}_{norm_tag[1:]}"
        char_folder = self.config.characters_dir / safe_stem
        char_folder.mkdir(parents=True, exist_ok=True)

        ext = Path(primary_filename).suffix or ".png"
        dest_primary = char_folder / f"primary{ext}"
        if isinstance(primary_face_source, bytes):
            dest_primary.write_bytes(primary_face_source)
        else:
            src_path = Path(primary_face_source)
            if not src_path.exists():
                raise FileNotFoundError(f"Primary reference image not found: {src_path}")
            if src_path.resolve() != dest_primary.resolve():
                shutil.copy2(src_path, dest_primary)

        extra_saved: list[str] = []
        for idx, extra_src in enumerate(extra_image_sources or []):
            ep = Path(extra_src)
            if ep.exists():
                edest = char_folder / f"extra_{idx + 1}{ep.suffix or '.png'}"
                if ep.resolve() != edest.resolve():
                    shutil.copy2(ep, edest)
                extra_saved.append(str(edest))

        with self.db.session() as sess:
            char = Character(
                name=name.strip() or norm_tag[1:],
                tag=norm_tag,
                asset_kind=kind,
                primary_face_path=str(dest_primary),
                extra_images_json=json.dumps(extra_saved, ensure_ascii=False),
                character_lock_prompt=character_lock_prompt.strip(),
                default_seed=default_seed,
            )
            sess.add(char)
            sess.commit()
            sess.refresh(char)
            return char

    def find_all_ingredients_in_prompt(self, prompt: str) -> list[Character]:
        """Detect all `@character`, `#product`, and `$environment` tags referenced inside `prompt`."""
        tokens = [t.lower() for t in re.findall(r"[@#$][a-zA-Z0-9_\-]+", prompt)]
        if not tokens:
            return []
        found: list[Character] = []
        seen_ids: set[int] = set()
        with self.db.session() as sess:
            for tok in tokens:
                item = sess.exec(select(Character).where(Character.tag == tok)).first()
                if item is not None and item.id is not None and item.id not in seen_ids:
                    seen_ids.add(item.id)
                    found.append(item)
        return found

    def find_character_by_tag_in_prompt(self, prompt: str) -> Character | None:
        items = self.find_all_ingredients_in_prompt(prompt)
        for it in items:
            if it.asset_kind == "character":
                return it
        return items[0] if items else None

    async def ensure_character_synced(
        self,
        character_id: int,
        account: Account,
    ) -> str:
        if account.id is None:
            raise ValueError("Account must have a persisted ID before syncing assets")

        lock = self._get_sync_lock(character_id, account.id)
        async with lock:
            with self.db.session() as sess:
                existing = sess.exec(
                    select(CharacterAccountMap).where(
                        CharacterAccountMap.character_id == character_id,
                        CharacterAccountMap.account_id == account.id,
                    )
                ).first()
                if existing is not None and existing.remote_asset_id:
                    return existing.remote_asset_id

                char = sess.get(Character, character_id)
                if char is None:
                    raise ValueError(f"Ingredient id={character_id} does not exist")

            face_path = Path(char.primary_face_path)
            if not face_path.exists():
                raise FileNotFoundError(
                    f"Ingredient '{char.name}' ({char.tag}) primary image missing at {face_path}"
                )

            remote_asset_id = await self.client.upload_character_image(
                account=account,
                image_path=face_path,
                character_name=char.name,
            )

            with self.db.session() as sess:
                try:
                    mapping = CharacterAccountMap(
                        character_id=character_id,
                        account_id=account.id,
                        remote_asset_id=remote_asset_id,
                        uploaded_at=utc_now(),
                    )
                    sess.add(mapping)
                    sess.commit()
                except IntegrityError:
                    sess.rollback()
                    raced = sess.exec(
                        select(CharacterAccountMap).where(
                            CharacterAccountMap.character_id == character_id,
                            CharacterAccountMap.account_id == account.id,
                        )
                    ).one()
                    return raced.remote_asset_id

            logger.info(
                "Synced %s %s (%s) to account %s -> remote_asset_id=%s",
                char.asset_kind,
                char.name,
                char.tag,
                account.email,
                remote_asset_id,
            )
            return remote_asset_id

    async def ensure_multiple_ingredients_synced(
        self,
        ingredient_ids: list[int],
        account: Account,
    ) -> list[str]:
        asset_ids: list[str] = []
        seen: set[int] = set()
        for iid in ingredient_ids:
            if iid and iid not in seen:
                seen.add(iid)
                aid = await self.ensure_character_synced(iid, account)
                asset_ids.append(aid)
        return asset_ids

    def compose_multi_ingredient_prompt(
        self,
        ingredient_ids: list[int],
        scene_prompt: str,
        *,
        style_lock: str | None = None,
        explicit_seed: int | None = None,
    ) -> tuple[str, int | None]:
        """Combine visual locks for multiple ingredients (@char + #product + $env) + style_lock."""
        items: list[Character] = []
        seen: set[int] = set()
        with self.db.session() as sess:
            for iid in ingredient_ids:
                if iid and iid not in seen:
                    seen.add(iid)
                    c = sess.get(Character, iid)
                    if c is not None:
                        items.append(c)

        # Also auto-include any @/#/$ tags mentioned directly in scene_prompt
        for auto_c in self.find_all_ingredients_in_prompt(scene_prompt):
            if auto_c.id is not None and auto_c.id not in seen:
                seen.add(auto_c.id)
                items.append(auto_c)

        effective_style = (
            style_lock.strip()
            if style_lock is not None
            else self.config.muse.default_style_lock.strip()
        )
        prompt = scene_prompt.strip()
        parts: list[str] = []
        resolved_seed = explicit_seed

        for it in items:
            lock_desc = it.character_lock_prompt.strip()
            if lock_desc and lock_desc.lower() not in prompt.lower():
                parts.append(f"[{it.tag}: {lock_desc}]")
            if resolved_seed is None and it.default_seed is not None:
                resolved_seed = it.default_seed

        parts.append(prompt)
        if effective_style and effective_style.lower() not in prompt.lower():
            parts.append(f"[Style: {effective_style}]")

        return " ".join(parts), resolved_seed

    def compose_prompt_and_seed(
        self,
        character_id: int,
        scene_prompt: str,
        *,
        style_lock: str | None = None,
        explicit_seed: int | None = None,
    ) -> tuple[str, int | None]:
        return self.compose_multi_ingredient_prompt(
            [character_id] if character_id else [],
            scene_prompt,
            style_lock=style_lock,
            explicit_seed=explicit_seed,
        )
