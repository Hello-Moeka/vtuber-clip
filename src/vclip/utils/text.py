"""Text normalization, Bilibili subtitle wrapping, and timestamp formatting helpers."""

from __future__ import annotations

import re

import zhconv

_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_SPLIT_PUNCTS = set("，。！？、；：,.!?;:")


def to_simplified(text: str) -> str:
    """Convert text to Simplified Chinese and normalize whitespace."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    return zhconv.convert(cleaned, "zh-cn")


def apply_corrections(text: str, corrections: dict[str, str]) -> str:
    """Apply profile-specific homophone/terminology corrections."""
    result = text
    for wrong, right in corrections.items():
        if wrong and wrong != right:
            result = result.replace(wrong, right)
    return result


def wrap_bilibili_subtitle(text: str, max_chars: int = 16) -> str:
    """Wrap subtitle into at most 2 balanced lines for Bilibili readability."""
    s = re.sub(r"\s+", " ", text.strip())
    if len(s) <= max_chars:
        return s

    mid = len(s) // 2
    best_idx = -1
    best_dist = len(s)

    for i, ch in enumerate(s):
        if 2 <= i <= len(s) - 2 and ch in _SPLIT_PUNCTS:
            dist = abs(i + 1 - mid)
            if dist < best_dist:
                best_dist = dist
                best_idx = i + 1

    if best_idx != -1:
        left = s[:best_idx].strip()
        right = s[best_idx:].strip()
        if left and right:
            return f"{left}\n{right}"

    for offset in range(0, max(2, len(s) // 3)):
        for cand in (mid - offset, mid + offset):
            if 2 <= cand <= len(s) - 2 and s[cand] == " ":
                return f"{s[:cand].strip()}\n{s[cand:].strip()}"

    split_at = min(max_chars, max(1, mid))
    return f"{s[:split_at].strip()}\n{s[split_at:].strip()}"


def sanitize_filename(name: str, max_len: int = 48) -> str:
    """Make a string safe as a Windows file or directory name."""
    cleaned = _ILLEGAL_WIN_CHARS.sub("_", name).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return "clip"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._")
    return cleaned or "clip"


def format_ts_srt(seconds: float) -> str:
    """Format seconds as SRT timestamp `HH:MM:SS,mmm`."""
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_ts_ass(seconds: float) -> str:
    """Format seconds as ASS timestamp `H:MM:SS.cc`."""
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def format_ts_hms(seconds: float) -> str:
    """Format seconds as `HH:MM:SS` or `MM:SS`."""
    total_s = max(0, int(seconds))
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"
