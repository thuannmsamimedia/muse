from __future__ import annotations

import logging
import math
import re
import wave
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import numpy as np

from core.config import StudioConfig

logger = logging.getLogger("muse_studio.audio")

VOICE_CATALOG: dict[str, str] = {
    "vi-VN-HoaiMyNeural": "Tiếng Việt — Nữ Hoài My (Tự nhiên / Quảng cáo)",
    "vi-VN-NamMinhNeural": "Tiếng Việt — Nam Minh (Trầm ấm / Thuyết minh)",
    "en-US-AriaNeural": "Tiếng Anh (Mỹ) — Giọng nữ Aria",
    "en-US-GuyNeural": "Tiếng Anh (Mỹ) — Giọng nam Guy",
    "zh-CN-XiaoxiaoNeural": "Tiếng Trung — Giọng nữ Hiểu Hiểu",
    "ja-JP-NanamiNeural": "Tiếng Nhật — Giọng nữ Nanami",
}

SFX_CATALOG: dict[str, str] = {
    "none": "Không chèn tiếng động nền",
    "whoosh": "Tiếng lướt gió chuyển cảnh",
    "shimmer": "Tiếng lấp lánh sang trọng",
    "rain_neon": "Tiếng mưa đêm đô thị",
    "city_ambience": "Âm thanh phố thị nhộn nhịp",
    "cyber_hum": "Âm thanh công nghệ tương lai",
    "water_drop": "Tiếng giọt nước / tinh chất rơi",
    "wind_soft": "Tiếng gió nhẹ ngoài trời",
}


@dataclass
class WordTiming:
    word: str
    start_sec: float
    end_sec: float


@dataclass
class VoiceTrackResult:
    audio_path: Path
    duration_sec: float
    word_timings: list[WordTiming] = field(default_factory=list)
    provider_used: str = "edge_tts"


def _heuristic_word_timings(text: str, total_duration: float) -> list[WordTiming]:
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    if not words:
        return []
    usable = max(0.3, total_duration - 0.1)
    weights = [max(1, len(w)) for w in words]
    total_w = sum(weights)
    cursor = 0.05
    timings: list[WordTiming] = []
    for w, weight in zip(words, weights):
        dur = usable * (weight / total_w)
        timings.append(WordTiming(word=w, start_sec=round(cursor, 3), end_sec=round(cursor + dur, 3)))
        cursor += dur
    return timings


def _write_pcm_wav(path: Path, samples: np.ndarray, sample_rate: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return path


def _synthesize_offline_speech_placeholder(text: str, dest: Path) -> VoiceTrackResult:
    """Deterministic speech-cadence WAV generator for offline tests or airgapped runs."""
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    # Natural Vietnamese reading cadence ~ 3.4 syllables/sec
    duration = max(1.4, min(18.0, len(words) / 3.4 + 0.35))
    sr = 24000
    t = np.linspace(0.0, duration, int(sr * duration), endpoint=False)
    # Soft vocal-range formant hum modulated at syllable rate so auto-ducking & duration sync work realistically
    syllable_env = 0.5 + 0.5 * np.sin(2.0 * math.pi * 3.2 * t)
    signal = 0.18 * syllable_env * (np.sin(2.0 * math.pi * 185.0 * t) + 0.4 * np.sin(2.0 * math.pi * 370.0 * t))
    wav_dest = dest.with_suffix(".wav")
    _write_pcm_wav(wav_dest, signal, sample_rate=sr)
    return VoiceTrackResult(
        audio_path=wav_dest,
        duration_sec=round(duration, 3),
        word_timings=_heuristic_word_timings(text, duration),
        provider_used="offline_tone",
    )


class AudioOps:
    """
    Feature [04] Multi-Language AI Voiceover + Feature [07] Procedural Ambient SFX Generator.
    """

    def __init__(self, config: StudioConfig) -> None:
        self.config = config

    async def synthesize_voiceover(
        self,
        text: str,
        output_path: str | Path,
        *,
        voice_id: str | None = None,
        probe_duration_fn=None,
    ) -> VoiceTrackResult:
        clean_text = text.strip()
        if not clean_text:
            raise ValueError("Narration text cannot be empty")

        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        provider = (self.config.ai.tts_provider or "edge_tts").strip().lower()
        voice = (voice_id or self.config.ai.default_voice or "vi-VN-HoaiMyNeural").strip()

        if provider == "offline_tone":
            return _synthesize_offline_speech_placeholder(clean_text, dest)

        if provider == "elevenlabs" and self.config.ai.elevenlabs_api_key.strip():
            try:
                return await self._synthesize_elevenlabs(clean_text, dest, probe_duration_fn)
            except Exception as exc:
                logger.warning("ElevenLabs TTS failed, falling back to Edge-TTS: %s", exc)

        try:
            return await self._synthesize_edge_tts(clean_text, dest, voice, probe_duration_fn)
        except Exception as exc:
            logger.warning("Edge-TTS network synthesis unavailable (%s); using offline speech cadence WAV", exc)
            return _synthesize_offline_speech_placeholder(clean_text, dest)

    async def _synthesize_edge_tts(
        self,
        text: str,
        dest: Path,
        voice: str,
        probe_duration_fn=None,
    ) -> VoiceTrackResult:
        import edge_tts

        mp3_dest = dest.with_suffix(".mp3")
        communicate = edge_tts.Communicate(text, voice, boundary="WordBoundary")
        timings: list[WordTiming] = []
        audio_chunks = bytearray()

        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_chunks.extend(chunk["data"])
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                # edge-tts reports offset & duration in 100-nanosecond ticks (1e-7 sec)
                offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_sec = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
                wtxt = str(chunk.get("text") or "").strip()
                if wtxt:
                    timings.append(
                        WordTiming(
                            word=wtxt,
                            start_sec=round(offset_sec, 3),
                            end_sec=round(offset_sec + dur_sec, 3),
                        )
                    )

        if not audio_chunks:
            raise RuntimeError("Edge-TTS returned empty audio stream")

        mp3_dest.write_bytes(bytes(audio_chunks))
        duration = timings[-1].end_sec + 0.15 if timings else 0.0
        if probe_duration_fn is not None:
            try:
                duration = float(probe_duration_fn(mp3_dest))
            except Exception:
                pass
        if duration <= 0.1:
            duration = max(1.5, len(text.split()) / 3.2)
        if not timings:
            timings = _heuristic_word_timings(text, duration)

        return VoiceTrackResult(
            audio_path=mp3_dest,
            duration_sec=round(duration, 3),
            word_timings=timings,
            provider_used="edge_tts",
        )

    async def _synthesize_elevenlabs(
        self,
        text: str,
        dest: Path,
        probe_duration_fn=None,
    ) -> VoiceTrackResult:
        vid = self.config.ai.elevenlabs_voice_id.strip() or "21m00Tcm4TlvDq8ikWAM"
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}"
        headers = {
            "xi-api-key": self.config.ai.elevenlabs_api_key.strip(),
            "Content-Type": "application/json",
        }
        payload = {
            "text": text,
            "model_id": "eleven_multilingual_v2",
        }
        mp3_dest = dest.with_suffix(".mp3")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            mp3_dest.write_bytes(resp.content)

        duration = float(probe_duration_fn(mp3_dest)) if probe_duration_fn else max(1.5, len(text.split()) / 3.2)
        return VoiceTrackResult(
            audio_path=mp3_dest,
            duration_sec=round(duration, 3),
            word_timings=_heuristic_word_timings(text, duration),
            provider_used="elevenlabs",
        )

    def ensure_sfx_file(self, sfx_tag: str | None) -> Path | None:
        """
        Resolve or synthesize a clean 48kHz ambient/transition SFX WAV in `storage/sfx/`.
        Also supports user-supplied `<tag>.mp3` or `<tag>.wav` dropped into `storage/sfx/`.
        """
        tag = (sfx_tag or "none").strip().lower()
        if not tag or tag == "none":
            return None

        sfx_dir = self.config.sfx_dir
        sfx_dir.mkdir(parents=True, exist_ok=True)
        for ext in (".wav", ".mp3"):
            cand = sfx_dir / f"{tag}{ext}"
            if cand.exists() and cand.stat().st_size > 256:
                return cand

        out_wav = sfx_dir / f"{tag}.wav"
        sr = 24000
        rng = np.random.default_rng(42)

        if tag == "whoosh":
            dur = 0.85
            t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
            env = np.sin(math.pi * (t / dur)) ** 2.2
            sweep = np.sin(2.0 * math.pi * (120.0 + 520.0 * (t / dur)) * t)
            noise = rng.normal(0.0, 0.35, size=t.shape)
            sig = 0.45 * env * (0.5 * sweep + 0.5 * noise)
        elif tag == "shimmer":
            dur = 1.6
            t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
            env = np.exp(-2.4 * t)
            sig = 0.25 * env * (
                np.sin(2 * math.pi * 880 * t)
                + 0.7 * np.sin(2 * math.pi * 1318.5 * t)
                + 0.5 * np.sin(2 * math.pi * 1760 * t)
            )
        elif tag == "water_drop":
            dur = 0.9
            t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
            env = np.exp(-9.0 * t)
            freq = 480.0 + 700.0 * t
            sig = 0.4 * env * np.sin(2 * math.pi * freq * t)
        elif tag in ("rain_neon", "city_ambience", "wind_soft"):
            dur = 4.0
            n = int(sr * dur)
            white = rng.normal(0.0, 0.22, size=n)
            kernel = np.ones(14 if tag == "rain_neon" else 36) / (14 if tag == "rain_neon" else 36)
            filtered = np.convolve(white, kernel, mode="same")
            t = np.linspace(0.0, dur, n, endpoint=False)
            lfo = 0.75 + 0.25 * np.sin(2 * math.pi * 0.4 * t)
            sig = filtered * lfo
        else:  # cyber_hum / generic
            dur = 3.0
            t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
            sig = 0.2 * (np.sin(2 * math.pi * 95.0 * t) + 0.5 * np.sin(2 * math.pi * 190.5 * t))

        return _write_pcm_wav(out_wav, sig, sample_rate=sr)
