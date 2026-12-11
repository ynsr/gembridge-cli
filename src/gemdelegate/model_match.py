"""model_match.py: Deterministic reply stability detector and text excerpt helper."""

from __future__ import annotations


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
