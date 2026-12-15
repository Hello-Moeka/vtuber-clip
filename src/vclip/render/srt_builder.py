"""Dual-track SRT subtitle builder for JianyingPro 11.9.3 import."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

from vclip.analyze.asr import TranscriptData, Utterance, WordStamp
from vclip.config import StyleConfig
from vclip.planner.schema import ClipItem
from vclip.render.jumpcut import TimelineMapper
from vclip.utils.text import apply_corrections, format_ts_srt, wrap_bilibili_subtitle

_SENT_SPLIT_PUNCTS = set("，。！？、；：,.!?;:")


class SubtitleCue(BaseModel):
    start: float
    end: float
    text: str


def _chunk_utterance(u: Utterance, max_chars: int) -> list[tuple[float, float, str]]:
    """Split a long utterance into crisp short Bilibili subtitle chunks using word timestamps."""
    text = u.text.strip()
    if not text:
        return []
    if len(text) <= max_chars or not u.words:
        return [(u.start, u.end, text)]

    chunks: list[tuple[float, float, str]] = []
    cur_words: list[WordStamp] = []
    cur_text = ""

    for w in u.words:
        cur_words.append(w)
        cur_text += w.word
        hit_punct = bool(w.word) and w.word[-1] in _SENT_SPLIT_PUNCTS and len(cur_text) >= max(4, max_chars // 2)
        if hit_punct or len(cur_text) >= max_chars:
            s_t = cur_words[0].start
            e_t = max(s_t + 0.15, cur_words[-1].end)
            clean = re.sub(r"[，。、；：,.]+$", "", cur_text.strip())
            if clean:
                chunks.append((s_t, e_t, clean))
            cur_words = []
            cur_text = ""

    if cur_words and cur_text.strip():
        s_t = cur_words[0].start
        e_t = max(s_t + 0.15, cur_words[-1].end)
        clean = re.sub(r"[，。、；：,.]+$", "", cur_text.strip())
        if clean:
            chunks.append((s_t, e_t, clean))

    return chunks or [(u.start, u.end, text)]


def build_main_cues(
    clip: ClipItem,
    transcript: TranscriptData,
    timeline: TimelineMapper,
    style: StyleConfig,
) -> list[SubtitleCue]:
    """Build main speech cues aligned to both hook and body segments."""
    cues: list[SubtitleCue] = []
    for seg in timeline.segments:
        for u in transcript.utterances:
            if u.end <= seg.src_start or u.start >= seg.src_end:
                continue
            if u.words:
                kept_words = [
                    w
                    for w in u.words
                    if seg.src_start <= (w.start + w.end) / 2.0 <= seg.src_end
                ]
                if not kept_words:
                    continue
                sub_u = Utterance(
                    id=u.id,
                    start=kept_words[0].start,
                    end=kept_words[-1].end,
                    text="".join(w.word for w in kept_words),
                    speaker=u.speaker,
                    words=kept_words,
                )
                chunks = _chunk_utterance(sub_u, style.max_chars_per_line)
            else:
                chunks = _chunk_utterance(u, style.max_chars_per_line)

            prefix = f"[{u.speaker}] " if u.speaker else ""
            for src_s, src_e, raw_txt in chunks:
                txt = apply_corrections(raw_txt, clip.subtitle_corrections) if clip.subtitle_corrections else raw_txt
                wrapped = wrap_bilibili_subtitle(txt, style.max_chars_per_line)
                if not wrapped:
                    continue
                ov_s = max(src_s, seg.src_start)
                ov_e = min(src_e, seg.src_end)
                if ov_e - ov_s > 0.02:
                    dst_s = round(seg.dst_start + (ov_s - seg.src_start), 3)
                    dst_e = round(seg.dst_start + (ov_e - seg.src_start), 3)
                    cues.append(SubtitleCue(start=dst_s, end=dst_e, text=prefix + wrapped))

    cues.sort(key=lambda c: (c.start, c.end))
    # Prevent slight overlapping cues on the same track
    for i in range(len(cues) - 1):
        if cues[i].end > cues[i + 1].start:
            cues[i].end = max(cues[i].start + 0.08, round(cues[i + 1].start - 0.01, 3))
    return cues


def build_track2_cues(
    clip: ClipItem,
    timeline: TimelineMapper,
) -> list[SubtitleCue]:
    """Build Track 2 cues (hook badge + emphases + commentaries) for JianyingPro."""
    cues: list[SubtitleCue] = []
    hook_dur = timeline.hook_duration()
    if clip.hook and hook_dur > 0.1:
        label = f"【{clip.hook.label}】"
        if clip.hook.caption:
            label = f"{label} {clip.hook.caption}"
        cues.append(SubtitleCue(start=0.0, end=hook_dur, text=label))

    for em in clip.emphases:
        for dst_s, dst_e in timeline.map_span(em.start, em.end, include_hook=False):
            cues.append(SubtitleCue(start=dst_s, end=dst_e, text=em.text.strip()))

    for cm in clip.commentaries:
        for dst_s, dst_e in timeline.map_span(cm.start, cm.end, include_hook=False):
            cues.append(SubtitleCue(start=dst_s, end=dst_e, text=cm.text.strip()))

    cues.sort(key=lambda c: (c.start, c.end))
    return cues


def write_srt(cues: list[SubtitleCue], out_path: str | Path) -> Path:
    lines: list[str] = []
    for idx, cue in enumerate(cues, 1):
        if cue.end <= cue.start:
            continue
        lines.append(str(idx))
        lines.append(f"{format_ts_srt(cue.start)} --> {format_ts_srt(cue.end)}")
        lines.append(cue.text)
        lines.append("")
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
