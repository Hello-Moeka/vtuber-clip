"""Fuse danmaku, SenseVoice events, and audio spikes into heatmap.json & transcript_digest.md."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from vclip.analyze.asr import TranscriptData
from vclip.analyze.audio_energy import AudioHeatmap
from vclip.analyze.danmaku import DanmakuHeatmap
from vclip.config import VtuberProfile
from vclip.utils.ffmpeg import MediaInfo
from vclip.utils.text import format_ts_hms


class FusedHighlight(BaseModel):
    start: float
    end: float
    score: float
    triggers: list[str] = Field(default_factory=list)
    danmaku_samples: list[str] = Field(default_factory=list)
    quote: str = ""


class CombinedHeatmap(BaseModel):
    duration: float
    has_danmaku: bool
    highlights: list[FusedHighlight] = Field(default_factory=list)


def _snippet_around(transcript: TranscriptData, start: float, end: float, max_len: int = 90) -> str:
    texts = [
        u.text
        for u in transcript.utterances
        if u.end >= start - 5.0 and u.start <= end + 5.0
    ]
    joined = " ".join(texts).strip()
    if len(joined) > max_len:
        return joined[:max_len] + "…"
    return joined


def build_transcript_digest(
    media_info: MediaInfo,
    transcript: TranscriptData,
    audio_heatmap: AudioHeatmap,
    danmaku_heatmap: DanmakuHeatmap | None,
    profile: VtuberProfile,
    out_md: str | Path,
    out_heatmap_json: str | Path,
) -> CombinedHeatmap:
    """Fuse multimodal highlight signals and write compact `transcript_digest.md`."""
    buckets: list[FusedHighlight] = []

    if danmaku_heatmap:
        for pk in danmaku_heatmap.peaks:
            buckets.append(
                FusedHighlight(
                    start=pk.start,
                    end=pk.end,
                    score=round(pk.score * 1.4, 2),
                    triggers=[f"弹幕高峰({pk.total_count}条/热词{pk.hot_count})"],
                    danmaku_samples=pk.samples,
                )
            )

    for ev in transcript.events:
        weight = 5.5 if ev.event == "Laughter" else 3.5
        buckets.append(
            FusedHighlight(
                start=max(0.0, ev.start - 2.0),
                end=min(media_info.duration, ev.end + 4.0),
                score=weight,
                triggers=[f"情绪/事件({ev.label})"],
            )
        )

    for sp in audio_heatmap.spikes[:35]:
        buckets.append(
            FusedHighlight(
                start=max(0.0, sp.start - 2.0),
                end=min(media_info.duration, sp.end + 4.0),
                score=round(sp.z_score * 2.0, 2),
                triggers=[f"高音量(z={sp.z_score})"],
            )
        )

    # Merge overlapping highlight candidates
    buckets.sort(key=lambda h: h.start)
    merged: list[FusedHighlight] = []
    for item in buckets:
        if merged and item.start <= merged[-1].end + 6.0:
            prev = merged[-1]
            prev.end = max(prev.end, item.end)
            prev.score = round(prev.score + item.score * 0.75, 2)
            for t in item.triggers:
                if t not in prev.triggers:
                    prev.triggers.append(t)
            if not prev.danmaku_samples and item.danmaku_samples:
                prev.danmaku_samples = item.danmaku_samples
        else:
            merged.append(item)

    for h in merged:
        h.quote = _snippet_around(transcript, h.start, h.end)

    merged.sort(key=lambda h: h.score, reverse=True)
    top_highlights = merged[:30]

    combined = CombinedHeatmap(
        duration=media_info.duration,
        has_danmaku=bool(danmaku_heatmap and danmaku_heatmap.total_events > 0),
        highlights=top_highlights,
    )
    hm_path = Path(out_heatmap_json)
    hm_path.parent.mkdir(parents=True, exist_ok=True)
    hm_path.write_text(combined.model_dump_json(indent=2), encoding="utf-8")

    # Build Markdown digest
    lines: list[str] = [
        f"# 录播分析摘要 (`{Path(media_info.path).name}`)",
        "",
        f"- **主播档案**: `{profile.profile_id}` ({profile.name})",
        f"- **视频时长**: `{format_ts_hms(media_info.duration)}` ({media_info.duration:.1f}s) | 分辨率 `{media_info.width}x{media_info.height}` @ `{media_info.fps}fps`",
        f"- **弹幕文件**: {'已加载 (' + str(danmaku_heatmap.total_events) + ' 条)' if combined.has_danmaku and danmaku_heatmap else '无（纯视频模式，依赖语音/笑声/音量信号）'}",
        f"- **转写条数**: {len(transcript.utterances)} 句 | SenseVoice 情绪/笑声事件: {len(transcript.events)} 处",
    ]
    if profile.forbidden_keywords:
        lines.append(f"- **禁切/避坑词提醒**: {', '.join(profile.forbidden_keywords)}")

    lines.extend(["", "## 一、Top 高能时刻候选表", ""])
    if top_highlights:
        lines.append("| # | 时间段 (秒) | 综合分 | 触发信号 | 代表弹幕 | 附近口播 |")
        lines.append("|---:|---|---:|---|---|---|")
        for idx, h in enumerate(top_highlights[:20], 1):
            t_range = f"{format_ts_hms(h.start)}~{format_ts_hms(h.end)} (`{h.start:.0f}-{h.end:.0f}s`)"
            trig = " / ".join(h.triggers[:3])
            dm = "、".join(h.danmaku_samples[:3]) if h.danmaku_samples else "-"
            quote = h.quote.replace("|", "｜")
            lines.append(f"| {idx} | {t_range} | {h.score:.1f} | {trig} | {dm} | {quote} |")
    else:
        lines.append("（未检测到显著波峰，可直接根据下方完整逐字稿挑选杂谈话题。）")

    lines.extend(["", "## 二、带时间戳完整逐字稿（按约30秒分段）", ""])

    # Group utterances into ~30s readable blocks
    block: list[str] = []
    block_start: float | None = None
    block_end: float = 0.0

    def _flush_block() -> None:
        nonlocal block, block_start, block_end
        if not block or block_start is None:
            return
        badges: list[str] = []
        if danmaku_heatmap:
            for pk in danmaku_heatmap.peaks:
                if pk.end >= block_start and pk.start <= block_end:
                    dm_str = "/".join(pk.samples[:3])
                    badges.append(f'🔥[弹幕高峰:{pk.total_count}条 "{dm_str}"]')
                    break
        for ev in transcript.events:
            if ev.end >= block_start and ev.start <= block_end:
                badges.append(f"😂[{ev.label}]")
                break
        for sp in audio_heatmap.spikes[:30]:
            if sp.end >= block_start and sp.start <= block_end:
                badges.append("🔊[高音量]")
                break

        badge_text = (" " + " ".join(badges)) if badges else ""
        lines.append(
            f"### [{format_ts_hms(block_start)} - {format_ts_hms(block_end)}] (`{block_start:.1f}s - {block_end:.1f}s`){badge_text}"
        )
        lines.append(" ".join(block))
        lines.append("")
        block = []
        block_start = None

    for u in transcript.utterances:
        if block_start is None:
            block_start = u.start
        spk_prefix = f"[{u.speaker}]" if u.speaker else ""
        block.append(f"`{u.start:.1f}`{spk_prefix}{u.text}")
        block_end = u.end
        if block_end - block_start >= 30.0:
            _flush_block()
    _flush_block()

    md_path = Path(out_md)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return combined
