"""Local Ollama ranking and copy-generation client (default: llama3.2:3b).

Strictly connects to localhost/127.0.0.1 and passes keep_alive=0 so VRAM is
released immediately after scoring candidate clips.
"""

from __future__ import annotations

import json
from typing import Any
from urllib import request as urllib_request

from ..config import settings


CONTENT_STYLE_GUIDANCE = {
    "talking_head": (
        "Prioritize talking-head podcasts, commentary, bold opinions, storytelling payoffs, "
        "relatable lessons, emotional delivery, laughter, and self-contained takeaways in English or Hinglish."
    ),
    "gaming": (
        "Prioritize clutch moments, funny fails, hype reactions, unexpected twists, and intense gameplay commentary."
    ),
    "livestream": (
        "Prioritize high-energy reactions, laughter spikes, chat interactions, and memorable livestream moments."
    ),
    "balanced": (
        "Prioritize strong opening hooks, emotional reactions, clear payoffs, and high viewer retention."
    ),
}


def is_ollama_reachable(base_url: str | None = None) -> bool:
    url = (base_url or settings.ollama_base_url).rstrip("/")
    if not (url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
        return False
    try:
        req = urllib_request.Request(f"{url}/api/tags", method="GET")
        with urllib_request.urlopen(req, timeout=2.0) as resp:
            return int(getattr(resp, "status", 0)) == 200
    except Exception:
        return False


def _validate_local_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if not (cleaned.startswith("http://127.0.0.1") or cleaned.startswith("http://localhost")):
        raise ValueError("Ollama URL must remain on localhost or 127.0.0.1.")
    return cleaned


def score_candidates_with_ollama(
    candidates: list[dict[str, Any]],
    *,
    video_title: str,
    model: str = "llama3.2:3b",
    base_url: str | None = None,
    content_style: str = "talking_head",
    language_mode: str = "en",
    batch_size: int = 5,
) -> dict[int, dict[str, Any]]:
    """Score and copy-write candidate clip windows via local Ollama.

    Returns a mapping from candidate `window_index` -> structured score + metadata.
    """
    endpoint = _validate_local_url(base_url or settings.ollama_base_url)
    guidance = CONTENT_STYLE_GUIDANCE.get(content_style, CONTENT_STYLE_GUIDANCE["talking_head"])
    if language_mode == "en":
        lang_note = (
            "Write ALL titles, hook_text, hook_options, descriptions, and reasons in natural, punchy English "
            "(translating any Hindi/Hinglish ideas accurately)."
        )
    elif language_mode == "hinglish":
        lang_note = (
            "The video uses a Hindi + English (Hinglish) mix. Write catchy titles/hooks in natural English or Hinglish matching the transcript."
        )
    else:
        lang_note = f"Transcript language mode: {language_mode}."

    results: dict[int, dict[str, Any]] = {}

    for start_idx in range(0, len(candidates), batch_size):
        batch = candidates[start_idx : start_idx + batch_size]
        compact_items = [
            {
                "window_index": c["window_index"],
                "start_seconds": c["start_seconds"],
                "end_seconds": c["end_seconds"],
                "audio_energy": c["audio"]["avg_energy"],
                "reaction_spikes": c["audio"]["spike_count"],
                "scene_cuts": c["visual"]["cut_count"],
                "transcript": (c.get("transcript_excerpt") or "")[:900],
            }
            for c in batch
        ]

        prompt = (
            f"You are an expert short-form video editor analyzing '{video_title}'.\n"
            f"{guidance}\n{lang_note}\n\n"
            "Judge each candidate strictly like a real human scrolling Reels/Shorts:\n"
            "- High score (70-100): grabs attention in the first 2 seconds, sparks curiosity/emotion/surprise/relatability/debate, tells a complete mini-story, and delivers a clear payoff.\n"
            "- Medium score (50-69): decent context but slower start or mild payoff.\n"
            "- Low score (0-49): greetings, filler, sponsor reads, rambling, mid-thought cutoffs, or boring transitions with no emotional pull. BE STRICT so weak clips get filtered out.\n\n"
            "Respond strictly as JSON with a top-level key 'clips' containing an array of objects with these exact keys:\n"
            "window_index (int), engagement_score (0-100), hook_strength (0-100), payoff_clarity (0-100), "
            "title (concise max 65 chars), hook_text (short 2s opening overlay line max 9 words strictly grounded in the transcript), "
            "hook_options (array of 3 distinct 2s hook lines max 9 words each that match what the transcript actually says — do not invent claims), "
            "description (1-2 engaging sentences), hashtags (array of 3-5 lowercase hashtags without spaces), "
            "reason (brief 1 sentence explaining the human hook/emotion/payoff).\n\n"
            f"Candidates:\n{json.dumps(compact_items, ensure_ascii=False)}"
        )

        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "keep_alive": 0,  # free VRAM after batch on 4 GB laptop GPUs
            "options": {
                "temperature": 0.25,
                "num_ctx": 4096,
            },
        }

        try:
            body = json.dumps(payload).encode("utf-8")
            req = urllib_request.Request(
                f"{endpoint}/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib_request.urlopen(req, timeout=120.0) as resp:
                raw_json = json.loads(resp.read().decode("utf-8"))
                parsed = json.loads(raw_json.get("response", "{}"))
        except Exception:
            continue

        for item in parsed.get("clips", []) if isinstance(parsed, dict) else []:
            if not isinstance(item, dict):
                continue
            w_idx = item.get("window_index")
            if not isinstance(w_idx, int):
                continue
            hashtags = item.get("hashtags", [])
            if isinstance(hashtags, list):
                clean_tags = [
                    (f"#{str(t).lstrip('#').strip().replace(' ', '')}").lower()
                    for t in hashtags
                    if str(t).strip()
                ][:6]
            else:
                clean_tags = []

            raw_hook_options = item.get("hook_options", [])
            clean_hook_options = [
                str(h).strip()[:120]
                for h in (raw_hook_options if isinstance(raw_hook_options, list) else [])
                if str(h).strip()
            ][:3]

            results[w_idx] = {
                "engagement_score": max(0.0, min(100.0, float(item.get("engagement_score", 60.0)))),
                "hook_strength": max(0.0, min(100.0, float(item.get("hook_strength", 60.0)))),
                "payoff_clarity": max(0.0, min(100.0, float(item.get("payoff_clarity", 60.0)))),
                "title": str(item.get("title") or "").strip()[:120],
                "hook_text": str(item.get("hook_text") or "").strip()[:120],
                "hook_options": clean_hook_options,
                "description": str(item.get("description") or "").strip()[:500],
                "hashtags": clean_tags,
                "reason": str(item.get("reason") or "").strip()[:280],
            }

    return results
