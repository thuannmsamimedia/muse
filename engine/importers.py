from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from openpyxl import load_workbook
from sqlmodel import select

from core.config import StudioConfig
from core.crypto import CryptoManager
from core.database import Account, Character, Database, Job, Proxy, utc_now
from engine.camera_presets import CameraPresetConfig
from engine.character_vault import CharacterVault, normalize_character_tag

SAMPLE_CSV_CONTENT = (
    "project_name,scene_order,mode,prompt,character_tag,narration_text,shot_size,camera_motion,sfx_tag,takes_count,seed,style_lock\n"
    "NeonOdyssey,1,chain,\"@linh enters rain-soaked Singapore hawker alley holding #cyber_deck\",@linh,\"Giữa cơn mưa đêm Singapore, thiết bị giải mã cuối cùng đã lên đèn.\",wide,dolly_in,rain_neon,1,7788,\"cinematic anamorphic 24fps, teal and amber neon\"\n"
    "NeonOdyssey,2,chain,\"@linh turns toward hologram billboard reflecting in puddles with #cyber_deck\",@linh,\"Mọi dữ liệu mật đều hội tụ ngay tại con hẻm rực ánh đèn này.\",closeup,orbit_360,cyber_hum,1,7788,\"cinematic anamorphic 24fps, teal and amber neon\"\n"
    "NeonOdyssey,3,chain,\"@linh boards futuristic skytrain overlooking Marina Bay\",@linh,\"Và hành trình xuyên màn đêm chính thức bắt đầu!\",wide,crane_up,whoosh,1,7788,\"cinematic anamorphic 24fps, teal and amber neon\"\n"
)


def parse_proxy_spec(
    raw_proxy: str,
    db: Database,
    crypto: CryptoManager,
) -> int | None:
    """
    Parse proxy token from bulk import (e.g. 'socks5://user:pass@host:port' or 'host:port:user:pass'
    or 'host:port') and get-or-create a Proxy row in SQLite.
    """
    spec = raw_proxy.strip()
    if not spec:
        return None

    protocol = "socks5h"
    host = ""
    port = 0
    username: str | None = None
    password: str | None = None

    if "://" in spec:
        parsed = urlparse(spec)
        protocol = "socks5h" if parsed.scheme.lower().startswith("socks") else parsed.scheme.lower()
        host = parsed.hostname or ""
        port = int(parsed.port or 0)
        username = parsed.username
        password = parsed.password
    else:
        parts = spec.split(":")
        if len(parts) == 2:
            host, port = parts[0], int(parts[1])
        elif len(parts) >= 4:
            host, port, username, password = parts[0], int(parts[1]), parts[2], ":".join(parts[3:])
        else:
            raise ValueError(f"Unrecognized proxy format: {spec}")

    if not host or port <= 0:
        raise ValueError(f"Invalid proxy host/port in: {spec}")

    with db.session() as sess:
        existing = sess.exec(
            select(Proxy).where(
                Proxy.host == host,
                Proxy.port == port,
                Proxy.username == username,
            )
        ).first()
        if existing is not None:
            return existing.id

        proxy = Proxy(
            name=f"SG-{host}:{port}",
            protocol=protocol,
            host=host,
            port=port,
            username=username or None,
            password_enc=crypto.encrypt(password) if password else None,
            country_code="SG",
            status="active",
        )
        sess.add(proxy)
        sess.commit()
        sess.refresh(proxy)
        return proxy.id


_EMAIL_TOKEN_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
_PICKUP_URL_RE = re.compile(r"(https?://[^\s\u3000\"'<>|，,。;；]+)")
_INVITE_CODE_RE = re.compile(r"邀请码[^：:]*[：:]\s*([A-Za-z0-9]{4,16})")


def _parse_labeled_cardshop_line(line: str) -> dict[str, Any] | None:
    """
    Parse labeled Chinese card-shop lines such as:
      `账号：user@domain.live----验证码网址：https://xingxuanai.shop/a/user@domain.live----本号自带邀请码(...)：KGPHJ1----【...】`
    """
    if "账号" not in line and "验证码网址" not in line and "/a/" not in line:
        return None
    m_em = _EMAIL_TOKEN_RE.search(line)
    if not m_em:
        return None
    email = m_em.group(0).strip().lower()
    pickup_url: str | None = None
    for part in line.split("----"):
        if "验证码网址" in part or "/a/" in part or "/api/v1/code/" in part:
            m_u = _PICKUP_URL_RE.search(part)
            if m_u:
                pickup_url = m_u.group(1).split("----")[0].strip()
                break
    if not pickup_url:
        return None
    m_inv = _INVITE_CODE_RE.search(line)
    note = f"Invite: {m_inv.group(1)}" if m_inv else "OTP Link"
    return {
        "email": email,
        "password": None,
        "otp_pickup_url": pickup_url,
        "note": note,
    }


def _split_account_line(line: str) -> list[str]:
    """
    Split a bulk account line supporting Chinese card-shop `email----password` (or `email----password----proxy`),
    pipe `email|password|proxy`, tab, semicolon, and `email:password`.
    """
    for sep in ("----", "|", "\t", ";"):
        if sep in line:
            return [p.strip() for p in line.split(sep)]
    if ":" in line and "@" in line:
        left, right = line.split(":", 1)
        if "@" in left:
            return [left.strip(), right.strip()]
    return [line.strip()]


def bulk_import_accounts_text(
    raw_text: str,
    *,
    config: StudioConfig,
    db: Database,
    crypto: CryptoManager,
    default_email_for_cookies: str = "",
) -> dict[str, int]:
    """
    Import accounts from either:
      1. Line-delimited `email----password` (card-shop format), `email|password|proxy`, `email:password`
      2. JSON payload:
         - List of account objects: `[{"email": "...", "password": "...", "cookies": [...], "proxy": "..."}]`
         - Single account dict: `{"email": "...", "cookies": {...}}`
         - Raw browser cookie JSON array `[ {"name": "...", "value": "..."} ]` paired with `default_email_for_cookies`.
    """
    text = raw_text.strip()
    if not text:
        return {"created": 0, "updated": 0, "errors": 0}

    records: list[dict[str, Any]] = []
    errors = 0

    if text.startswith("{") or text.startswith("["):
        loaded = json.loads(text)
        if isinstance(loaded, list):
            if loaded and isinstance(loaded[0], dict) and "name" in loaded[0] and "value" in loaded[0]:
                # Raw EditThisCookie / Playwright cookie list
                if not default_email_for_cookies.strip():
                    raise ValueError("Provide an account email when importing a raw Cookie JSON list")
                records.append({"email": default_email_for_cookies.strip(), "cookies": loaded})
            else:
                for item in loaded:
                    if isinstance(item, dict) and item.get("email"):
                        records.append(item)
                    else:
                        errors += 1
        elif isinstance(loaded, dict):
            if loaded.get("email"):
                records.append(loaded)
            elif default_email_for_cookies.strip():
                records.append({"email": default_email_for_cookies.strip(), "cookies": loaded})
            else:
                raise ValueError("Cookie JSON dict missing 'email'")
    else:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            labeled = _parse_labeled_cardshop_line(stripped)
            if labeled is not None:
                records.append(labeled)
                continue
            if "@" not in stripped and (stripped.startswith("【") or "登录必看" in stripped):
                # Ignore trailing vendor tutorial / notice footer lines cleanly
                continue
            parts = _split_account_line(stripped)
            if not parts[0] or "@" not in parts[0]:
                errors += 1
                continue
            rec: dict[str, Any] = {"email": parts[0], "password": parts[1] if len(parts) >= 2 else None}
            if len(parts) >= 3 and parts[2]:
                rec["proxy"] = parts[2]
            records.append(rec)

    created = 0
    updated = 0
    default_credits = config.muse.default_credits_per_account if config.use_mock_muse else 100

    for rec in records:
        try:
            email = str(rec["email"]).strip().lower()
            pwd = rec.get("password")
            otp_pickup_url = str(rec.get("otp_pickup_url") or "").strip() or None
            note = str(rec.get("note") or "").strip() or None
            cookies = rec.get("cookies")
            refresh_tok = rec.get("refresh_token")
            proxy_str = str(rec.get("proxy") or "").strip()
            proxy_id = parse_proxy_spec(proxy_str, db, crypto) if proxy_str else None
            has_explicit_credits = "credits_remaining" in rec and rec["credits_remaining"] is not None
            if has_explicit_credits:
                credits = int(rec["credits_remaining"])
            else:
                credits = default_credits if config.use_mock_muse else 0

            with db.session() as sess:
                existing = sess.exec(select(Account).where(Account.email == email)).first()
                if existing is not None:
                    if pwd:
                        existing.password_enc = crypto.encrypt(str(pwd))
                    if otp_pickup_url:
                        existing.otp_pickup_url = otp_pickup_url
                    if note and not existing.note:
                        existing.note = note
                    if cookies is not None:
                        existing.cookies_enc = crypto.encrypt_json(cookies)
                    if refresh_tok:
                        existing.refresh_token_enc = crypto.encrypt(str(refresh_tok))
                    if proxy_id is not None:
                        existing.proxy_id = proxy_id
                    if existing.status in ("need_relogin", "quarantined"):
                        existing.status = "ready"
                        existing.fail_count = 0
                    sess.add(existing)
                    sess.commit()
                    updated += 1
                else:
                    if config.use_mock_muse or has_explicit_credits:
                        init_status = "ready" if credits > 0 else "out_of_quota"
                    else:
                        init_status = "ready"
                    acc = Account(
                        email=email,
                        password_enc=crypto.encrypt(str(pwd)) if pwd else None,
                        otp_pickup_url=otp_pickup_url,
                        note=note,
                        cookies_enc=crypto.encrypt_json(cookies) if cookies is not None else None,
                        refresh_token_enc=crypto.encrypt(str(refresh_tok)) if refresh_tok else None,
                        proxy_id=proxy_id,
                        credits_remaining=credits,
                        credits_limit=default_credits,
                        status=init_status,
                    )
                    sess.add(acc)
                    sess.commit()
                    sess.refresh(acc)
                    prof = config.profiles_dir / f"acc_{acc.id}"
                    prof.mkdir(parents=True, exist_ok=True)
                    acc.profile_dir = str(prof)
                    sess.add(acc)
                    sess.commit()
                    created += 1
        except Exception:
            errors += 1

    return {"created": created, "updated": updated, "errors": errors}


def import_jobs_from_tabular_bytes(
    raw_bytes: bytes,
    filename: str,
    *,
    db: Database,
    vault: CharacterVault,
    default_project_name: str = "BatchProject",
) -> list[Job]:
    """
    Parse batch video jobs from TXT (.txt, 1 prompt per line, AutoMuse / bitgacon format),
    CSV (.csv), or Excel (.xlsx) bytes and insert into SQLite.
    """
    ext = Path(filename).suffix.lower()
    rows: list[dict[str, Any]] = []

    if ext == ".txt":
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        proj_stem = Path(filename).stem.strip() or default_project_name
        idx = 0
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            idx += 1
            if "||" in stripped:
                p_part, vo_part = [x.strip() for x in stripped.split("||", 1)]
            else:
                p_part, vo_part = stripped, ""
            rows.append(
                {
                    "project_name": proj_stem,
                    "scene_order": idx,
                    "mode": "t2v",
                    "prompt": p_part,
                    "narration_text": vo_part,
                }
            )
    elif ext in (".xlsx", ".xlsm"):
        wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                return []
            iter_rows = ws.iter_rows(values_only=True)
            headers_raw = next(iter_rows, None)
            if not headers_raw:
                return []
            headers = [str(h or "").strip().lower() for h in headers_raw]
            for r in iter_rows:
                if not r or all(cell is None or str(cell).strip() == "" for cell in r):
                    continue
                row_dict = {headers[i]: r[i] for i in range(min(len(headers), len(r)))}
                rows.append(row_dict)
        finally:
            wb.close()
    else:
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        for r in reader:
            norm = {(k or "").strip().lower(): v for k, v in r.items()}
            if any(str(v or "").strip() for v in norm.values()):
                rows.append(norm)

    created_jobs: list[Job] = []
    project_counters: dict[str, int] = {}

    for r in rows:
        prompt = str(r.get("prompt") or "").strip()
        if not prompt:
            continue
        project_name = str(r.get("project_name") or r.get("project") or "BatchProject").strip()
        project_counters[project_name] = project_counters.get(project_name, 0) + 1

        raw_order = r.get("scene_order") or r.get("scene")
        try:
            scene_order = int(raw_order) if raw_order not in (None, "") else project_counters[project_name]
        except (TypeError, ValueError):
            scene_order = project_counters[project_name]

        mode = str(r.get("mode") or "t2v").strip().lower()
        if mode not in ("t2v", "i2v", "char_ref", "chain"):
            mode = "t2v"

        char_id: int | None = None
        extra_ing_ids: list[int] = []
        raw_tag = str(r.get("character_tag") or r.get("character") or "").strip()
        if raw_tag:
            norm_tag = normalize_character_tag(raw_tag)
            with db.session() as sess:
                found = sess.exec(select(Character).where(Character.tag == norm_tag)).first()
                if found is not None:
                    char_id = found.id

        for detected_ing in vault.find_all_ingredients_in_prompt(prompt):
            if detected_ing.id is not None:
                if char_id is None:
                    char_id = detected_ing.id
                elif detected_ing.id != char_id and detected_ing.id not in extra_ing_ids:
                    extra_ing_ids.append(detected_ing.id)

        params: dict[str, Any] = {}
        raw_seed = r.get("seed")
        if raw_seed not in (None, ""):
            try:
                params["seed"] = int(raw_seed)
            except (TypeError, ValueError):
                pass
        style_lock = str(r.get("style_lock") or "").strip()
        if style_lock:
            params["style_lock"] = style_lock

        cam_preset = CameraPresetConfig(
            shot_size=str(r.get("shot_size") or "auto").strip() or "auto",
            camera_motion=str(r.get("camera_motion") or "auto").strip() or "auto",
            lens=str(r.get("lens") or "auto").strip() or "auto",
            lighting=str(r.get("lighting") or "auto").strip() or "auto",
        )
        narration = str(r.get("narration_text") or r.get("narration") or "").strip() or None
        voice_id = str(r.get("voice_id") or "vi-VN-HoaiMyNeural").strip() or "vi-VN-HoaiMyNeural"
        sfx_tag = str(r.get("sfx_tag") or "none").strip() or "none"
        is_broll = str(r.get("is_broll") or "").strip().lower() in ("1", "true", "yes")
        enable_lipsync = str(r.get("enable_lipsync") or "").strip().lower() in ("1", "true", "yes")
        try:
            takes_count = max(1, min(4, int(r.get("takes_count") or 1)))
        except (TypeError, ValueError):
            takes_count = 1

        first_frame = str(r.get("first_frame_path") or "").strip() or None
        last_frame = str(r.get("last_frame_path") or "").strip() or None

        with db.session() as sess:
            job = Job(
                project_name=project_name,
                scene_order=scene_order,
                mode=mode,
                prompt=prompt,
                character_id=char_id,
                extra_ingredient_ids_json=json.dumps(extra_ing_ids),
                first_frame_path=first_frame,
                last_frame_path=last_frame,
                narration_text=narration,
                voice_id=voice_id,
                camera_preset_json=cam_preset.to_json(),
                sfx_tag=sfx_tag,
                is_broll=is_broll,
                enable_lipsync=enable_lipsync,
                takes_count=takes_count,
                params_json=json.dumps(params, ensure_ascii=False),
                status="queued",
            )
            sess.add(job)
            sess.commit()
            sess.refresh(job)
            created_jobs.append(job)

    return created_jobs


def regen_scene_job(
    db: Database,
    job_id: int,
    *,
    new_prompt: str | None = None,
    new_mode: str | None = None,
    new_seed: int | None = None,
    rechain_downstream: bool = True,
) -> Job:
    """
    1-Click Regen helper for Gallery & Quick Review:
    Updates prompt/mode/seed in place, resets job back to 'queued' at its exact scene_order,
    and optionally resets downstream Auto-Chain scenes in the same project so they re-extract
    the new sharpest tail frame once this regenerated scene completes.
    """
    with db.session() as sess:
        job = sess.get(Job, job_id)
        if job is None:
            raise ValueError(f"Job #{job_id} not found")

        if new_prompt is not None and new_prompt.strip():
            job.prompt = new_prompt.strip()
        if new_mode is not None and new_mode in ("t2v", "i2v", "char_ref", "chain"):
            job.mode = new_mode

        params: dict[str, Any] = {}
        if job.params_json:
            try:
                loaded = json.loads(job.params_json)
                if isinstance(loaded, dict):
                    params = loaded
            except json.JSONDecodeError:
                params = {}
        if new_seed is not None:
            params["seed"] = int(new_seed)
        job.params_json = json.dumps(params, ensure_ascii=False)

        if job.mode == "chain" and job.scene_order > 1:
            # Force re-extraction from predecessor scene
            job.first_frame_path = None

        job.status = "queued"
        job.remote_task_id = None
        job.assigned_account_id = None
        job.retry_count = 0
        job.error_log = None
        job.updated_at = utc_now()
        sess.add(job)

        if rechain_downstream:
            downstream = sess.exec(
                select(Job)
                .where(
                    Job.project_name == job.project_name,
                    Job.scene_order > job.scene_order,
                    Job.mode == "chain",
                )
                .order_by(Job.scene_order)
            ).all()
            for d in downstream:
                d.first_frame_path = None
                d.remote_task_id = None
                d.assigned_account_id = None
                d.status = "queued"
                d.retry_count = 0
                d.error_log = None
                d.updated_at = utc_now()
                sess.add(d)

        sess.commit()
        sess.refresh(job)
        return job
