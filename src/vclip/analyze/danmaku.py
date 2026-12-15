"""Bilibili XML danmaku parsing and Poisson surprisal peak detection."""

from __future__ import annotations

import html
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field

_DANMAKU_RE = re.compile(r'<d\s+p="([^"]+)"[^>]*>(.*?)</d>', re.DOTALL)


class DanmakuEvent(BaseModel):
    time: float
    mode: int = 1
    size: int = 25
    color: int = 16777215
    text: str


class DanmakuPeak(BaseModel):
    start: float
    end: float
    total_count: int
    hot_count: int
    surprisal: float
    score: float
    samples: list[str] = Field(default_factory=list)


class DanmakuHeatmap(BaseModel):
    total_events: int
    duration: float
    window_sec: float
    peaks: list[DanmakuPeak] = Field(default_factory=list)


def _parse_color(raw_color: str) -> int:
    try:
        return int(raw_color)
    except ValueError:
        return 16777215


def parse_bilibili_xml(xml_path: str | Path) -> list[DanmakuEvent]:
    """Parse standard/BililiveRecorder/blrec Bilibili XML with regex fallback for truncated files."""
    xp = Path(xml_path)
    if not xp.exists():
        return []

    raw_text = xp.read_text(encoding="utf-8", errors="replace")
    events: list[DanmakuEvent] = []

    try:
        root = ET.fromstring(raw_text)
        for elem in root.iter("d"):
            p_attr = elem.attrib.get("p", "")
            text = (elem.text or "").strip()
            if not p_attr or not text:
                continue
            parts = p_attr.split(",")
            try:
                t = float(parts[0])
            except (ValueError, IndexError):
                continue
            mode = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            size = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 25
            color = _parse_color(parts[3]) if len(parts) > 3 else 16777215
            events.append(
                DanmakuEvent(time=max(0.0, t), mode=mode, size=size, color=color, text=text)
            )
    except ET.ParseError:
        for m in _DANMAKU_RE.finditer(raw_text):
            p_attr, inner = m.group(1), html.unescape(m.group(2)).strip()
            if not inner:
                continue
            parts = p_attr.split(",")
            try:
                t = float(parts[0])
            except (ValueError, IndexError):
                continue
            mode = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            size = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 25
            color = _parse_color(parts[3]) if len(parts) > 3 else 16777215
            events.append(
                DanmakuEvent(time=max(0.0, t), mode=mode, size=size, color=color, text=inner)
            )

    events.sort(key=lambda e: e.time)
    return events


def _poisson_surprisal(k: int, lam: float) -> float:
    """Compute -ln P(X >= k) approximately via upper tail bound for Poisson(lam)."""
    if k <= 0 or k <= lam:
        return 0.0
    lam = max(lam, 0.25)
    # Chernoff / exact-sum hybrid for moderate k
    if k <= 40:
        # sum_{i=0}^{k-1} e^{-lam} lam^i / i!
        log_lam = math.log(lam)
        cdf = 0.0
        for i in range(k):
            log_term = -lam + i * log_lam - math.lgamma(i + 1)
            cdf += math.exp(log_term)
        tail = max(1e-12, 1.0 - min(cdf, 1.0 - 1e-12))
        return -math.log(tail)
    # Large k Stirling/Chernoff approximation
    return k * math.log(k / lam) - (k - lam)


def analyze_danmaku(
    events: list[DanmakuEvent],
    duration: float,
    window_sec: float = 15.0,
    hot_keywords: list[str] | None = None,
) -> DanmakuHeatmap:
    """Detect danmaku highlight peaks using rolling density, hot keywords, and Poisson surprisal."""
    if not events or duration <= 0:
        return DanmakuHeatmap(total_events=len(events), duration=duration, window_sec=window_sec)

    kws = [kw.lower() for kw in (hot_keywords or []) if kw]
    step = max(3.0, window_sec / 3.0)
    n_bins = max(1, int(math.ceil(duration / step)))

    win_events: list[list[DanmakuEvent]] = [[] for _ in range(n_bins)]
    for ev in events:
        idx = min(n_bins - 1, max(0, int(ev.time / step)))
        win_events[idx].append(ev)

    # Global baseline rate per window
    global_rate = len(events) * (window_sec / max(duration, window_sec))
    local_half = max(2, int(round(120.0 / step)))  # +/- 2 min local baseline

    step_counts = [len(b) for b in win_events]
    span_bins = max(1, int(round(window_sec / step)))

    candidates: list[DanmakuPeak] = []
    for i in range(n_bins):
        end_bin = min(n_bins, i + span_bins)
        bucket = [ev for b in win_events[i:end_bin] for ev in b]
        total_cnt = len(bucket)
        if total_cnt < 3:
            continue

        bg_lo = max(0, i - local_half)
        bg_hi = min(n_bins, end_bin + local_half)
        bg_bins = max(1, bg_hi - bg_lo)
        bg_total = sum(step_counts[bg_lo:bg_hi])
        local_lam = (bg_total / bg_bins) * span_bins
        lam = max(0.5, 0.5 * local_lam + 0.5 * global_rate)

        hot_cnt = 0
        for ev in bucket:
            low = ev.text.lower()
            if any(k in low for k in kws):
                hot_cnt += 1

        surprisal = _poisson_surprisal(total_cnt, lam)
        score = surprisal + 0.6 * hot_cnt
        if surprisal < 1.5 and hot_cnt < 2:
            continue

        top_texts = [t for t, _ in Counter(ev.text for ev in bucket).most_common(5)]
        candidates.append(
            DanmakuPeak(
                start=round(i * step, 2),
                end=round(min(duration, i * step + window_sec), 2),
                total_count=total_cnt,
                hot_count=hot_cnt,
                surprisal=round(surprisal, 2),
                score=round(score, 2),
                samples=top_texts,
            )
        )

    # Merge overlapping candidate windows, keeping highest-scoring summary
    candidates.sort(key=lambda p: p.start)
    merged: list[DanmakuPeak] = []
    for c in candidates:
        if merged and c.start <= merged[-1].end + 3.0:
            prev = merged[-1]
            prev.end = max(prev.end, c.end)
            prev.total_count = max(prev.total_count, c.total_count)
            prev.hot_count = max(prev.hot_count, c.hot_count)
            prev.surprisal = max(prev.surprisal, c.surprisal)
            if c.score > prev.score:
                prev.score = c.score
                prev.samples = c.samples
        else:
            merged.append(c)

    merged.sort(key=lambda p: p.score, reverse=True)
    return DanmakuHeatmap(
        total_events=len(events),
        duration=round(duration, 2),
        window_sec=window_sec,
        peaks=merged[:60],
    )
