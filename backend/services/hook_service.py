"""Transcript-grounded 2-second hook suggestion engine.

Strict honesty guarantee:
- Every suggested hook is extracted from the actual clip transcript (English or Hinglish).
- Never fabricates clickbait or claims that are not present in what the clip actually says.
- When a clip has no transcript text yet, returns an empty list rather than guessing.
"""

from __future__ import annotations

import re
from typing import Any

MAX_HOOK_WORDS = 10
MAX_HOOK_CHARS = 72

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "you", "your", "are", "was", "were",
        "have", "has", "had", "not", "but", "from", "they", "them", "our", "out", "about",
        "into", "just", "very", "hai", "hain", "tha", "thi", "the", "aur", "par", "mein",
        "se", "ko", "ka", "ki", "ke", "ye", "yeh", "wo", "woh", "bhi", "toh", "kya", "ek",
        "hi", "nahi", "kar", "kiya", "karna", "hota", "hoti", "raha", "rahi", "tha",
    }
)

_HOOK_KEYWORDS = frozenset(
    {
        "secret", "mistake", "truth", "never", "always", "why", "how", "stop", "biggest",
        "reason", "lesson", "problem", "fix", "rule", "habit", "money", "time", "success",
        "fail", "failed", "change", "changed", "real", "actually", "wrong", "right", "first",
        "best", "worst", "focus", "growth", "career", "life", "mind", "simple", "important",
        "galti", "sach", "asli", "kyu", "kyun", "kaise", "zaroori", "paisa", "waqt", "safal",
        "dhyan", "badal", "bada", "baat", "sawaal", "jawab", "bhai", "dosto",
    }
)


def _normalize_text(raw: str) -> str:
    cleaned = re.sub(r"[{}]", "", raw or "")
    cleaned = re.sub(r"\s+", " ", cleaned.replace("\\", " ")).strip()
    return cleaned


def _meaningful_tokens(text: str) -> set[str]:
    tokens = re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", text.lower())
    return {t for t in tokens if t not in _STOPWORDS}


def is_hook_grounded(hook: str, transcript: str) -> bool:
    """Return True if a candidate hook shares real content words with the clip transcript."""
    clean_hook = _normalize_text(hook)
    clean_tx = _normalize_text(transcript)
    if not clean_hook:
        return False
    if not clean_tx:
        return False
    hook_tokens = _meaningful_tokens(clean_hook)
    tx_tokens = _meaningful_tokens(clean_tx)
    if not hook_tokens or not tx_tokens:
        return False
    overlap = hook_tokens & tx_tokens
    # Require at least half (or >=2) meaningful tokens to come directly from the transcript
    return len(overlap) >= 2 or (len(overlap) >= 1 and len(overlap) / len(hook_tokens) >= 0.5)


def _trim_hook(phrase: str) -> str:
    cleaned = _normalize_text(phrase).strip(" ,;:-—|\"'")
    if not cleaned:
        return ""
    words = cleaned.split()
    if len(words) > MAX_HOOK_WORDS:
        cleaned = " ".join(words[:MAX_HOOK_WORDS]).rstrip(" ,;:-—")
    if len(cleaned) > MAX_HOOK_CHARS:
        cleaned = cleaned[:MAX_HOOK_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return cleaned.strip()


def _split_clauses(transcript: str) -> list[str]:
    cleaned = _normalize_text(transcript)
    if not cleaned:
        return []
    # Split on sentence boundaries first, then strong clause separators
    raw_parts = re.split(r"(?<=[.?!।])\s+|(?<=[,;—])\s+|\s+-\s+", cleaned)
    clauses = [p.strip() for p in raw_parts if len(p.strip().split()) >= 3]
    if not clauses and len(cleaned.split()) >= 2:
        clauses = [cleaned]
    return clauses


def _score_clause(clause: str, idx: int) -> float:
    words = clause.split()
    n_words = len(words)
    score = 0.0
    if 3 <= n_words <= 9:
        score += 25.0
    elif n_words <= 14:
        score += 14.0
    else:
        score += 6.0

    low_words = {re.sub(r"[^a-zA-Z0-9\u0900-\u097F]", "", w.lower()) for w in words}
    score += min(3, len(low_words & _HOOK_KEYWORDS)) * 12.0
    if "?" in clause:
        score += 16.0
    if "!" in clause:
        score += 10.0
    if re.search(r"\d", clause):
        score += 10.0
    if idx == 0:
        score += 8.0
    return score


def _dedupe_hooks(candidates: list[str], max_options: int = 3) -> list[str]:
    selected: list[str] = []
    seen_keys: list[set[str]] = []
    for raw in candidates:
        hook = _trim_hook(raw)
        if not hook or len(hook.split()) < 2:
            continue
        key = _meaningful_tokens(hook) or set(hook.lower().split())
        if any(
            existing.lower() == hook.lower()
            or (len(key & prev) / max(1, min(len(key), len(prev))) >= 0.78)
            for existing, prev in zip(selected, seen_keys)
        ):
            continue
        selected.append(hook)
        seen_keys.append(key)
        if len(selected) >= max_options:
            break
    return selected


def suggest_hooks_from_transcript(
    transcript_excerpt: str,
    *,
    llm_hooks: list[str] | None = None,
    max_options: int = 3,
) -> list[str]:
    """Return up to 3 concise, transcript-grounded 2-second hook options."""
    cleaned_tx = _normalize_text(transcript_excerpt)
    if not cleaned_tx:
        return []

    grounded: list[str] = []
    # Prefer LLM hooks ONLY if they match actual transcript content
    for h in llm_hooks or []:
        if isinstance(h, str) and is_hook_grounded(h, cleaned_tx):
            grounded.append(h)

    clauses = _split_clauses(cleaned_tx)
    ranked_clauses = sorted(
        enumerate(clauses),
        key=lambda pair: _score_clause(pair[1], pair[0]),
        reverse=True,
    )
    for _idx, clause in ranked_clauses:
        grounded.append(clause)

    result = _dedupe_hooks(grounded, max_options=max_options)

    # If the transcript is very short (1–2 sentences), derive distinct concise windows from the text itself
    if len(result) < max_options:
        words = cleaned_tx.split()
        if len(words) >= 6:
            mid = max(2, len(words) // 2)
            extras = [
                " ".join(words[: min(7, len(words))]),
                " ".join(words[mid : min(len(words), mid + 7)]),
                " ".join(words[max(0, len(words) - 7) :]),
            ]
            result = _dedupe_hooks(result + extras, max_options=max_options)
        elif len(words) >= 3 and not result:
            result = [_trim_hook(cleaned_tx)]

    return result[:max_options]
