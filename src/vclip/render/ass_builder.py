"""Bilibili VTuber chatting-style ASS subtitle and danmaku generator."""

from __future__ import annotations

from pathlib import Path

from vclip.analyze.asr import TranscriptData
from vclip.analyze.danmaku import DanmakuEvent
from vclip.config import AppConfig, VtuberProfile
from vclip.planner.schema import ClipItem
from vclip.render.jumpcut import TimelineMapper
from vclip.render.srt_builder import build_main_cues
from vclip.utils.text import format_ts_ass


def _escape_ass(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", r"\N")
    )


def build_ass_file(
    clip: ClipItem,
    transcript: TranscriptData,
    timeline: TimelineMapper,
    danmaku_events: list[DanmakuEvent],
    width: int,
    height: int,
    cfg: AppConfig,
    profile: VtuberProfile,
    recording_date: str,
    out_path: str | Path,
) -> Path:
    """Generate resolution-scaled Bilibili-style ASS file with Main/Emphasis/Commentary/Hook/Watermark/Danmaku."""
    st = cfg.style
    scale = min(width / 1920.0, height / 1080.0) if width > 0 and height > 0 else 1.0
    scale = max(0.55, scale)

    main_fs = max(24, int(round(st.main_font_size * scale)))
    emph_fs = max(30, int(round(st.emphasis_font_size * scale)))
    comm_fs = max(20, int(round(st.commentary_font_size * scale)))
    hook_fs = max(22, int(round(40 * scale)))
    wm_fs = max(16, int(round(26 * scale)))
    dm_fs = max(20, int(round(36 * scale)))

    outline_w = round(st.main_outline * scale, 1)
    margin_v_main = max(24, int(round(52 * scale)))
    margin_v_emph = max(60, int(round(148 * scale)))
    margin_v_comm = max(40, int(round(125 * scale)))

    wm_align = 9 if st.watermark_position == "top_right" else 7

    header = f"""[Script Info]
Title: {clip.title}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: {width}
PlayResY: {height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{st.font_name},{main_fs},{st.main_primary_color},&H000000FF,{st.main_outline_color},&H80000000,-1,0,0,0,100,100,0,0,1,{outline_w},1.8,2,40,40,{margin_v_main},1
Style: Emphasis,{st.font_name},{emph_fs},{st.emphasis_primary_color},&H000000FF,&H00181210,&H90000000,-1,0,0,0,100,100,0,0,1,{round(outline_w * 1.2, 1)},2.5,2,40,40,{margin_v_emph},1
Style: Commentary,{st.font_name},{comm_fs},{st.commentary_primary_color},&H000000FF,&H00201818,&H80000000,-1,0,0,0,100,100,0,0,1,{round(outline_w * 0.9, 1)},1.2,8,40,40,{margin_v_comm},1
Style: HookBadge,{st.font_name},{hook_fs},&H0000E5FF,&H000000FF,&H00101020,&HB0000000,-1,0,0,0,100,100,0,0,3,8,0,7,36,36,32,1
Style: Watermark,{st.font_name},{wm_fs},&H55FFFFFF,&H000000FF,&H55000000,&H00000000,0,0,0,0,100,100,0,0,1,1.5,0,{wm_align},32,32,26,1
Style: Danmaku,{st.font_name},{dm_fs},&H30FFFFFF,&H000000FF,&H45000000,&H00000000,-1,0,0,0,100,100,0,0,1,2.0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events: list[str] = []

    # 1. Corner watermark
    if st.watermark_enabled and timeline.total_duration > 0:
        wm_text = clip.source_label.strip()
        if not wm_text:
            parts = [p for p in (profile.source_prefix, recording_date) if p]
            wm_text = " · ".join(parts) if parts else profile.name
        if wm_text:
            events.append(
                f"Dialogue: 0,{format_ts_ass(0.0)},{format_ts_ass(timeline.total_duration)},Watermark,,0,0,0,,{_escape_ass(wm_text)}"
            )

    # 2. Hook badge during leading hook
    hook_dur = timeline.hook_duration()
    if clip.hook and hook_dur > 0.1:
        badge_txt = f"▶ {clip.hook.label or st.hook_badge_text}"
        if clip.hook.caption:
            badge_txt = f"{badge_txt}：{clip.hook.caption}"
        events.append(
            f"Dialogue: 3,{format_ts_ass(0.0)},{format_ts_ass(hook_dur)},HookBadge,,0,0,0,,{_escape_ass(badge_txt)}"
        )

    # 3. Main speech cues with snappy Bilibili pop-in
    main_cues = build_main_cues(clip, transcript, timeline, st)
    for cue in main_cues:
        pop = r"{\fscx92\fscy92\t(0,80,\fscx100\fscy100)}"
        events.append(
            f"Dialogue: 2,{format_ts_ass(cue.start)},{format_ts_ass(cue.end)},Main,,0,0,0,,{pop}{_escape_ass(cue.text)}"
        )

    # 4. Emphasis punchlines
    for em in clip.emphases:
        for dst_s, dst_e in timeline.map_span(em.start, em.end, include_hook=False):
            anim = r"{\fscx80\fscy80\t(0,110,\fscx108\fscy108)\t(110,180,\fscx100\fscy100)}"
            events.append(
                f"Dialogue: 4,{format_ts_ass(dst_s)},{format_ts_ass(dst_e)},Emphasis,,0,0,0,,{anim}{_escape_ass(em.text.strip())}"
            )

    # 5. Bracketed Bilibili commentaries
    for cm in clip.commentaries:
        for dst_s, dst_e in timeline.map_span(cm.start, cm.end, include_hook=False):
            fade = r"{\fad(100,120)}"
            events.append(
                f"Dialogue: 3,{format_ts_ass(dst_s)},{format_ts_ass(dst_e)},Commentary,,0,0,0,,{fade}{_escape_ass(cm.text.strip())}"
            )

    # 6. Optional scrolling danmaku in top 35% (4 non-overlapping lanes)
    use_dm = cfg.danmaku.render_on_final if clip.render_danmaku is None else clip.render_danmaku
    if use_dm and danmaku_events:
        n_lanes = 4
        lane_height = max(dm_fs + 10, int(round(height * 0.32 / n_lanes)))
        top_offset = max(24, int(round(height * 0.06)))
        lane_free_at = [0.0] * n_lanes
        sec_counts: dict[int, int] = {}
        dm_dur = 7.5
        max_per_sec = max(1, cfg.danmaku.max_danmaku_per_sec)

        for dm in danmaku_events:
            if dm.time < clip.start or dm.time > clip.end:
                continue
            dst_t = timeline.map_point(dm.time, include_hook=False)
            if dst_t is None:
                continue
            sec_bucket = int(dst_t)
            if sec_counts.get(sec_bucket, 0) >= max_per_sec:
                continue

            chosen_lane = -1
            for lane in range(n_lanes):
                if dst_t >= lane_free_at[lane]:
                    chosen_lane = lane
                    break
            if chosen_lane == -1:
                continue

            txt_clean = dm.text.strip().replace("\n", " ")[:40]
            if not txt_clean:
                continue
            est_w = max(80, len(txt_clean) * dm_fs)
            y = top_offset + chosen_lane * lane_height
            x_start = width + 40
            x_end = -est_w - 40
            # Reserve lane until text head clears right 35% of screen
            lane_free_at[chosen_lane] = dst_t + (est_w + 180) / ((x_start - x_end) / dm_dur)
            sec_counts[sec_bucket] = sec_counts.get(sec_bucket, 0) + 1

            end_t = min(timeline.total_duration, dst_t + dm_dur)
            if end_t - dst_t < 1.5:
                continue
            move_tag = rf"{{\move({x_start},{y},{x_end},{y})}}"
            events.append(
                f"Dialogue: 1,{format_ts_ass(dst_t)},{format_ts_ass(end_t)},Danmaku,,0,0,0,,{move_tag}{_escape_ass(txt_clean)}"
            )

    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return p
