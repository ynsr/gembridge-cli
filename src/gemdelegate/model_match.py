"""model_match.py: Deterministic reply stability detector, text excerpt, and model candidate matching."""

from __future__ import annotations

import re

_CANDIDATE_SPLIT_RE = re.compile(r"[,|]")
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*")
DEFAULT_FALLBACK_MODEL = "Neon, Hydrogen"
DEFAULT_FREE_MODEL = "Hydrogen"


class ReplyStability:
    """Detects when a DOM reply has remained non-empty, non-busy, and unchanged across samples."""

    def __init__(self, required_samples: int = 3, min_interval_s: float = 2.0) -> None:
        self.required_samples = max(1, int(required_samples))
        self.min_interval_s = max(0.0, float(min_interval_s))
        self._last_text = ""
        self._stable_count = 0
        self._last_sample_at: float | None = None

    def reset(self) -> None:
        self._last_text = ""
        self._stable_count = 0
        self._last_sample_at = None

    def observe(self, text: str, *, busy: bool, now: float) -> bool:
        candidate = text.strip()
        if busy or not candidate:
            self.reset()
            return False
        if candidate != self._last_text:
            self._last_text = candidate
            self._stable_count = 1
            self._last_sample_at = now
            return self._stable_count >= self.required_samples
        if self._last_sample_at is None or (now - self._last_sample_at) >= self.min_interval_s:
            self._stable_count += 1
            self._last_sample_at = now
        return self._stable_count >= self.required_samples


def excerpt_text(text: str, max_chars: int = 1500) -> str:
    """Normalize line endings, trim whitespace, and truncate to at most max_chars."""
    if max_chars <= 0:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return cleaned[: max_chars - 3].rstrip() + "..."


def parse_model_candidates(raw: str | list[str] | None) -> list[str]:
    """Split comma/pipe-separated model candidates, trim, drop empties, and deduplicate case-insensitively."""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        for part in _CANDIDATE_SPLIT_RE.split(item):
            cleaned = part.strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen.add(key)
                result.append(cleaned)
    return result


def tokenize_model_label(label: str) -> list[str]:
    """Return lowercase alphanumeric/dot tokens for deterministic model label matching."""
    return _TOKEN_RE.findall(label.lower())


def extract_picker_model_label(inner_text: str, aria_label: str) -> str:
    """Return the first meaningful line from inner_text, falling back to aria_label."""
    for line in inner_text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        cleaned = " ".join(line.split())
        if cleaned:
            return cleaned
    return " ".join(aria_label.split())


def match_model_candidate(candidates: list[str], available: list[tuple[str, bool]]) -> int | None:
    """Match the highest-priority candidate against enabled available options.

    Disabled options (enabled=False) are skipped. Exact normalized matches are
    preferred over token-subset matches for each candidate in priority order.
    """
    prepared: list[tuple[int, str, set[str]]] = []
    for idx, (label, enabled) in enumerate(available):
        if not enabled:
            continue
        tokens = tokenize_model_label(label)
        if not tokens:
            continue
        prepared.append((idx, " ".join(tokens), set(tokens)))

    for candidate in candidates:
        cand_tokens = tokenize_model_label(candidate)
        if not cand_tokens:
            continue
        cand_norm = " ".join(cand_tokens)
        cand_set = set(cand_tokens)
        for idx, opt_norm, _ in prepared:
            if opt_norm == cand_norm:
                return idx
        for idx, _, opt_set in prepared:
            if cand_set.issubset(opt_set):
                return idx
    return None
