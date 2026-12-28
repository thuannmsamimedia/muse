"""Built-in Local OpenAI-Compatible & Muse2API Gateway Server (`http://127.0.0.1:8089/v1`).

Combines the core API capabilities of `muse2api` and `Muse Router` directly inside `MuseStudio.exe`
using lightweight pure-stdlib `asyncio.start_server` HTTP/1.1 (zero FastAPI/uvicorn binary bloat):
  - `GET  /v1/models`                  -> Lists `muse-chat`, `muse-image`, `muse-video`
  - `GET  /v1/pool/status`             -> Live fleet telemetry, 24h video counts & SG VPN status
  - `POST /v1/chat/completions`        -> OpenAI chat completion via pure-protocol Noise_XX pool
  - `POST /v1/images/generations`      -> OpenAI + `multi-ref` (`reference_images`) image generation
  - `POST /v1/videos/generations`      -> Submits video job to `JobScheduler` (with SG Kill Switch & Auto-Failover)
  - `GET  /v1/videos/generations/{id}` -> Polls video job status & output file path
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any
import uuid

from core.database import Job
from muse.prompts_core import ReferenceAttachmentSpec, compile_muse_image_prompt

if TYPE_CHECKING:
    from core.context import StudioContext

logger = logging.getLogger("muse_studio.local_api")


class LocalMuseApiServer:
    def __init__(self, ctx: StudioContext) -> None:
        self.ctx = ctx
        self._server: asyncio.AbstractServer | None = None
        self.bound_port: int = 0

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    @property
    def base_url(self) -> str:
        port = self.bound_port or int(self.ctx.config.muse.local_api_port or 8089)
        return f"http://127.0.0.1:{port}/v1"

    async def start(self, host: str = "127.0.0.1", port: int | None = None) -> int:
        if self.is_running:
            return self.bound_port
        target_port = int(self.ctx.config.muse.local_api_port if port is None else port)
        try:
            self._server = await asyncio.start_server(self._handle_conn, host=host, port=target_port)
        except OSError:
            # Fallback to OS-assigned free port if configured port is already occupied
            self._server = await asyncio.start_server(self._handle_conn, host=host, port=0)
        sockets = self._server.sockets or []
        self.bound_port = int(sockets[0].getsockname()[1]) if sockets else target_port
        logger.info("Local Muse2API Gateway listening on http://%s:%d/v1", host, self.bound_port)
        return self.bound_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
            self.bound_port = 0

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header_block = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
            lines = header_block.decode("iso-8859-1", errors="replace").split("\r\n")
            if not lines or not lines[0]:
                return
            req_parts = lines[0].split()
            if len(req_parts) < 2:
                return
            method = req_parts[0].upper()
            raw_target = req_parts[1]
            path = raw_target.split("?", 1)[0]

            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if method == "OPTIONS":
                await self._write_json(writer, 200, {"ok": True})
                return

            content_len = int(headers.get("content-length") or 0)
            if content_len > 60 * 1024 * 1024:
                await self._write_json(writer, 413, {"error": {"message": "Payload exceeds 60 MiB limit"}})
                return
            raw_body = await asyncio.wait_for(reader.readexactly(content_len), timeout=30.0) if content_len > 0 else b""

            if not self._check_auth(headers):
                await self._write_json(
                    writer,
                    401,
                    {"error": {"message": "Invalid or missing Bearer API key", "type": "authentication_error"}},
                )
                return

            status, payload = await self._dispatch(method, path, raw_body)
            await self._write_json(writer, status, payload)
        except Exception as exc:
            try:
                await self._write_json(
                    writer,
                    500,
                    {"error": {"message": f"{type(exc).__name__}: {exc}", "type": "server_error"}},
                )
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _check_auth(self, headers: dict[str, str]) -> bool:
        expected = (self.ctx.config.muse.local_api_key or "").strip()
        if not expected:
            return True
        auth_hdr = headers.get("authorization") or ""
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
            return token == expected
        if headers.get("x-api-key") == expected:
            return True
        return False

    async def _dispatch(self, method: str, path: str, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        if method == "GET" and path in ("/", "/health", "/v1/health"):
            return 200, {"status": "ok", "mock": self.ctx.config.use_mock_muse, "port": self.bound_port}

        if method == "GET" and path == "/v1/models":
            now = int(time.time())
            return 200, {
                "object": "list",
                "data": [
                    {"id": "muse-chat", "object": "model", "created": now, "owned_by": "muse-studio"},
                    {"id": "muse-image", "object": "model", "created": now, "owned_by": "muse-studio"},
                    {"id": "muse-video", "object": "model", "created": now, "owned_by": "muse-studio"},
                ],
            }

        if method == "GET" and path == "/v1/pool/status":
            summary = self.ctx.pool.get_fleet_summary()
            exit_res = self.ctx.vpn.last_exit_result
            return 200, {
                "total_accounts": summary.total_accounts,
                "ready_accounts": summary.ready_accounts,
                "busy_accounts": summary.busy_accounts,
                "out_of_quota_accounts": summary.out_of_quota_accounts,
                "measured_accounts": summary.measured_accounts,
                "remaining_credits": summary.remaining_credits,
                "total_capacity": summary.total_capacity,
                "remaining_pct": round(summary.remaining_pct, 1),
                "videos_5h": summary.videos_5h,
                "videos_24h": summary.videos_24h,
                "kill_switch_active": self.ctx.vpn.kill_switch_active,
                "exit_ip": exit_res.ip if exit_res else "",
                "country_code": exit_res.country_code if exit_res else "",
            }

        body: dict[str, Any] = {}
        if raw_body:
            parsed = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed, dict):
                body = parsed

        if method == "POST" and path == "/v1/chat/completions":
            return await self._handle_chat_completions(body)

        if method == "POST" and path == "/v1/images/generations":
            return await self._handle_image_generations(body)

        if method == "POST" and path == "/v1/videos/generations":
            return await self._handle_video_submit(body)

        if method == "GET" and path.startswith("/v1/videos/generations/"):
            job_id_str = path.rsplit("/", 1)[-1]
            return self._handle_video_status(job_id_str)

        return 404, {"error": {"message": f"Unknown endpoint: {method} {path}"}}

    async def _handle_chat_completions(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        messages = body.get("messages") or []
        parts: list[str] = []
        for m in messages:
            if isinstance(m, dict) and m.get("content"):
                role = str(m.get("role") or "user").upper()
                content = m["content"]
                if isinstance(content, list):
                    txt = " ".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
                else:
                    txt = str(content)
                parts.append(f"{role}: {txt}" if len(messages) > 1 else txt)
        prompt = "\n".join(parts).strip()
        if not prompt:
            return 400, {"error": {"message": "messages cannot be empty"}}

        lease = await self.ctx.pool.acquire_account(allow_zero_credits=True)
        if lease is None:
            return 503, {"error": {"message": "No ready Muse account available in pool"}}
        try:
            reply = await self.ctx.client.chat_completion(lease.account, prompt)
            return 200, {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": str(body.get("model") or "muse-chat"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply},
                        "finish_reason": "stop",
                    }
                ],
            }
        finally:
            await lease.release()

    async def _handle_image_generations(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return 400, {"error": {"message": "prompt is required"}}
        aspect = str(body.get("aspect_ratio") or body.get("size") or "16:9")

        ref_files = self._materialize_temp_refs(body.get("reference_images") or body.get("images") or [])
        lease = await self.ctx.pool.acquire_account(allow_zero_credits=True)
        if lease is None:
            return 503, {"error": {"message": "No ready Muse account available in pool"}}
        try:
            out_dir = self.ctx.config.outputs_dir / "API_Images"
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / f"img_{uuid.uuid4().hex[:10]}.png"
            if not self.ctx.config.use_mock_muse and self.ctx.config.muse.prefer_pure_noise_protocol and ref_files:
                cookies = self.ctx.auth.load_session_cookies(lease.account)
                proxy_url = self.ctx.vpn.resolve_account_proxy_url(lease.account)
                specs = [ReferenceAttachmentSpec(path=str(p), role="reference") for p in ref_files]
                comp = compile_muse_image_prompt(prompt, attachments=specs, aspect_mode=aspect)
                res = await self.ctx.client.noise_pool.execute_on_account(
                    lease.account.id or 0,
                    cookies,
                    proxy_url,
                    comp,
                    expect="image",
                    reference_files=[str(p) for p in ref_files],
                    timeout_sec=120.0,
                )
                dest.write_bytes(res["data"])
                saved = dest
            else:
                saved = await self.ctx.client.generate_storyboard_frame(lease.account, prompt, dest)
            raw_b = saved.read_bytes()
            return 200, {
                "created": int(time.time()),
                "data": [
                    {
                        "b64_json": base64.b64encode(raw_b).decode("ascii"),
                        "file_path": str(saved),
                    }
                ],
            }
        finally:
            await lease.release()

    async def _handle_video_submit(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return 400, {"error": {"message": "prompt is required"}}
        proj = str(body.get("project_name") or "API_Videos").strip() or "API_Videos"
        aspect = str(body.get("aspect_ratio") or body.get("size") or self.ctx.config.video.aspect_mode or "16:9")
        ref_files = self._materialize_temp_refs(
            body.get("reference_images")
            or ([body["reference_image"]] if body.get("reference_image") else [])
        )
        first_frame = str(ref_files[0]) if ref_files else None
        mode = str(body.get("mode") or ("i2v" if first_frame else "t2v"))

        with self.ctx.db.session() as sess:
            job = Job(
                project_name=proj,
                scene_order=int(body.get("scene_order") or 1),
                mode=mode,
                prompt=prompt,
                first_frame_path=first_frame,
                params_json=json.dumps({"aspect_mode": aspect}, ensure_ascii=False),
                status="queued",
            )
            sess.add(job)
            sess.commit()
            sess.refresh(job)
            jid = job.id

        if self.ctx.scheduler.state != "running":
            self.ctx.scheduler.start()
        else:
            self.ctx.scheduler.notify_new_work()

        return 200, {
            "id": str(jid),
            "job_id": jid,
            "status": "queued",
            "project_name": proj,
        }

    def _handle_video_status(self, job_id_str: str) -> tuple[int, dict[str, Any]]:
        try:
            jid = int(job_id_str)
        except ValueError:
            return 400, {"error": {"message": "Invalid numeric job_id"}}
        with self.ctx.db.session() as sess:
            job = sess.get(Job, jid)
        if job is None:
            return 404, {"error": {"message": f"Job {jid} not found"}}
        return 200, {
            "id": str(job.id),
            "job_id": job.id,
            "status": job.status,
            "output_path": job.output_path,
            "qa_score": job.qa_score,
            "error_log": job.error_log,
        }

    def _materialize_temp_refs(self, raw_refs: Any) -> list[Path]:
        if not isinstance(raw_refs, list) or not raw_refs:
            return []
        ref_dir = self.ctx.config.outputs_dir / "_api_refs"
        ref_dir.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        for item in raw_refs[:10]:
            if not isinstance(item, str) or not item.strip():
                continue
            s = item.strip()
            if s.startswith("data:") and ";base64," in s:
                hdr, b64 = s.split(";base64,", 1)
                ext = ".png" if "png" in hdr else ".jpg"
                p = ref_dir / f"ref_{uuid.uuid4().hex[:10]}{ext}"
                p.write_bytes(base64.b64decode(b64))
                out.append(p)
            elif Path(s).is_file():
                out.append(Path(s).resolve())
        return out

    @staticmethod
    async def _write_json(writer: asyncio.StreamWriter, status: int, data: dict[str, Any]) -> None:
        reasons = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 413: "Payload Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}
        body_b = json.dumps(data, ensure_ascii=False).encode("utf-8")
        hdr = (
            f"HTTP/1.1 {status} {reasons.get(status, 'OK')}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Headers: Authorization, Content-Type, X-API-Key\r\n"
            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            f"Content-Length: {len(body_b)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("iso-8859-1")
        writer.write(hdr + body_b)
        await writer.drain()
