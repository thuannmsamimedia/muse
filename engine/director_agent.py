from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

import httpx

from core.config import StudioConfig
from engine.camera_presets import CameraPresetConfig
from engine.templates_library import COMMERCIAL_TEMPLATES, get_template_by_id
from engine.video_skills_hub import DIRECTOR_LENS_OVERLAYS, VIRAL_HOOK_PATTERNS, VideoSkillsHub

logger = logging.getLogger("muse_studio.director")


@dataclass
class PlannedScene:
    scene_order: int
    prompt: str
    narration_text: str
    camera_preset: CameraPresetConfig
    sfx_tag: str = "none"
    is_broll: bool = False


class DirectorVideoAgent:
    """
    Feature [01]: Autonomous Video Agent inspired by HeyGen Video Agent & Google Flow Assistant.
    Converts a brief Vietnamese/English idea + selected Ingredients (@char, #product, $env)
    into a multi-scene production plan (visual English prompt, Vietnamese voiceover, camera preset,
    ambient SFX, and B-Roll flags). Supports Gemini API, OpenAI/DeepSeek API, and 100% Offline Blueprint Engine.
    """

    def __init__(self, config: StudioConfig, skills_hub: VideoSkillsHub | None = None) -> None:
        self.config = config
        self.skills_hub = skills_hub or VideoSkillsHub(config.custom_skills_dir)

    async def generate_storyboard_plan(
        self,
        brief: str,
        *,
        scene_count: int = 4,
        template_id: str = "affiliate_5scene",
        character_tag: str = "",
        product_tag: str = "",
        env_tag: str = "",
        skill_id: str = "none",
        director_id: str = "none",
        hook_id: str = "none",
    ) -> list[PlannedScene]:
        clean_brief = brief.strip() or "Giới thiệu sản phẩm nổi bật"
        provider = (self.config.ai.llm_provider or "offline").strip().lower()
        api_key = (self.config.ai.llm_api_key or "").strip()

        scenes: list[PlannedScene] | None = None
        if provider in ("gemini", "openai_compat") and api_key:
            try:
                if provider == "gemini":
                    scenes = await self._call_gemini(
                        clean_brief,
                        scene_count=scene_count,
                        character_tag=character_tag,
                        product_tag=product_tag,
                        env_tag=env_tag,
                    )
                else:
                    scenes = await self._call_openai_compat(
                        clean_brief,
                        scene_count=scene_count,
                        character_tag=character_tag,
                        product_tag=product_tag,
                        env_tag=env_tag,
                    )
            except Exception as exc:
                logger.warning("Cloud LLM Video Agent failed (%s); falling back to Offline Director: %s", provider, exc)

        if not scenes:
            scenes = self.generate_offline_plan(
                clean_brief,
                scene_count=scene_count,
                template_id=template_id,
                character_tag=character_tag,
                product_tag=product_tag,
                env_tag=env_tag,
            )

        return self._apply_skill_director_and_hook_to_plan(
            scenes,
            skill_id=skill_id,
            director_id=director_id,
            hook_id=hook_id,
        )

    def _apply_skill_director_and_hook_to_plan(
        self,
        scenes: list[PlannedScene],
        *,
        skill_id: str = "none",
        director_id: str = "none",
        hook_id: str = "none",
    ) -> list[PlannedScene]:
        if not scenes:
            return scenes
        if skill_id in ("", "none") and director_id in ("", "none") and hook_id in ("", "none"):
            return scenes

        director = DIRECTOR_LENS_OVERLAYS.get(director_id)
        hook = VIRAL_HOOK_PATTERNS.get(hook_id)
        for idx, sc in enumerate(scenes):
            sc_hook = hook_id if idx == 0 else ("seamless_tiktok_loop" if hook_id == "seamless_tiktok_loop" and idx == len(scenes) - 1 else "none")
            sc.prompt = self.skills_hub.apply_quick_skill_and_hook(
                sc.prompt,
                skill_id=skill_id,
                director_id=director_id,
                hook_id=sc_hook,
                is_i2v=(idx > 0 and not sc.is_broll),
            )
            if director and director.director_id != "none":
                if director.preset.lens != "auto":
                    sc.camera_preset.lens = director.preset.lens
                if director.preset.lighting != "auto":
                    sc.camera_preset.lighting = director.preset.lighting
            if idx == 0 and hook and hook.recommended_sfx != "none" and sc.sfx_tag == "none":
                sc.sfx_tag = hook.recommended_sfx
        return scenes

    def generate_offline_plan(
        self,
        brief: str,
        *,
        scene_count: int = 4,
        template_id: str = "affiliate_5scene",
        character_tag: str = "",
        product_tag: str = "",
        env_tag: str = "",
    ) -> list[PlannedScene]:
        tpl = get_template_by_id(template_id) if template_id else COMMERCIAL_TEMPLATES[0]
        char_tok = character_tag.strip() or "protagonist"
        prod_tok = product_tag.strip() or brief.strip()[:60]
        env_tok = env_tag.strip() or "modern cinematic setting"
        subject_vi = brief.strip()

        source_scenes = list(tpl.scenes)
        # Pad or slice cleanly to match requested scene_count
        while len(source_scenes) < max(1, scene_count):
            mid = source_scenes[len(source_scenes) % len(tpl.scenes)]
            source_scenes.append(mid)
        selected = source_scenes[: max(1, scene_count)]

        planned: list[PlannedScene] = []
        for idx, bp in enumerate(selected, start=1):
            prompt = bp.prompt_template.format(
                char=char_tok,
                product=prod_tok,
                env=env_tok,
                subject=subject_vi,
            )
            narration = bp.narration_template.format(
                subject=subject_vi,
                char=char_tok.lstrip("@"),
                product=prod_tok.lstrip("#"),
            )
            planned.append(
                PlannedScene(
                    scene_order=idx,
                    prompt=prompt,
                    narration_text=narration,
                    camera_preset=CameraPresetConfig(
                        shot_size=bp.shot_size,
                        camera_motion=bp.camera_motion,
                        lens=bp.lens,
                        lighting=bp.lighting,
                    ),
                    sfx_tag=bp.sfx_tag,
                    is_broll=bp.is_broll,
                )
            )
        return planned

    def _build_system_instruction(
        self,
        scene_count: int,
        character_tag: str,
        product_tag: str,
        env_tag: str,
    ) -> str:
        tags_hint = ", ".join(t for t in (character_tag, product_tag, env_tag) if t) or "none"
        return (
            f"You are an AI Film Director. Break the user's brief into EXACTLY {scene_count} sequential scenes. "
            f"Include provided asset tags verbatim inside visual prompts when relevant: {tags_hint}. "
            "Return ONLY a JSON array of objects with keys: "
            "scene_order (int), prompt (detailed English visual prompt for AI video model), "
            "narration_text (natural Vietnamese voiceover line matching 4-6 seconds), "
            "shot_size (closeup|extreme_closeup|medium|three_quarter|wide|overhead), "
            "camera_motion (static_tripod|dolly_in|pull_back|orbit_360|tracking_follow|crane_up|whip_pan|fpv_drone), "
            "lens (anamorphic_35mm|portrait_85mm|ultrawide_16mm|macro_probe|vintage_cooke), "
            "lighting (golden_hour|cyberpunk_neon|studio_commercial|moody_noir|daylight_airy), "
            "sfx_tag (none|whoosh|shimmer|rain_neon|city_ambience|cyber_hum|water_drop|wind_soft), "
            "is_broll (boolean)."
        )

    async def _call_openai_compat(
        self,
        brief: str,
        *,
        scene_count: int,
        character_tag: str,
        product_tag: str,
        env_tag: str,
    ) -> list[PlannedScene]:
        url = f"{self.config.ai.llm_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.ai.llm_api_key.strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.config.ai.llm_model or "deepseek-chat",
            "temperature": 0.6,
            "messages": [
                {
                    "role": "system",
                    "content": self._build_system_instruction(scene_count, character_tag, product_tag, env_tag),
                },
                {"role": "user", "content": brief},
            ],
        }
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            return self._parse_llm_json(content)

    async def _call_gemini(
        self,
        brief: str,
        *,
        scene_count: int,
        character_tag: str,
        product_tag: str,
        env_tag: str,
    ) -> list[PlannedScene]:
        model = self.config.ai.llm_model or "gemini-2.5-flash"
        if not model.startswith("gemini"):
            model = "gemini-2.5-flash"
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            f"?key={self.config.ai.llm_api_key.strip()}"
        )
        sys_inst = self._build_system_instruction(scene_count, character_tag, product_tag, env_tag)
        payload = {
            "contents": [{"parts": [{"text": f"{sys_inst}\n\nUser Brief:\n{brief}"}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
        }
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            content = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            return self._parse_llm_json(content)

    @staticmethod
    def _parse_llm_json(raw_text: str) -> list[PlannedScene]:
        cleaned = raw_text.strip()
        m = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
        if m:
            cleaned = m.group(0)
        arr = json.loads(cleaned)
        if not isinstance(arr, list) or not arr:
            raise ValueError("LLM did not return a non-empty JSON scene array")
        out: list[PlannedScene] = []
        for idx, item in enumerate(arr, start=1):
            if not isinstance(item, dict):
                continue
            out.append(
                PlannedScene(
                    scene_order=int(item.get("scene_order") or idx),
                    prompt=str(item.get("prompt") or ""),
                    narration_text=str(item.get("narration_text") or ""),
                    camera_preset=CameraPresetConfig(
                        shot_size=str(item.get("shot_size") or "medium"),
                        camera_motion=str(item.get("camera_motion") or "dolly_in"),
                        lens=str(item.get("lens") or "anamorphic_35mm"),
                        lighting=str(item.get("lighting") or "studio_commercial"),
                    ),
                    sfx_tag=str(item.get("sfx_tag") or "none"),
                    is_broll=bool(item.get("is_broll", False)),
                )
            )
        return out
