"""FFmpeg composer for dual-mode Bilibili final MP4 + JianyingPro 11.9.3 asset pack."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from vclip.analyze.asr import TranscriptData
from vclip.analyze.danmaku import DanmakuEvent
from vclip.analyze.digest import CombinedHeatmap
from vclip.config import AppConfig, VtuberProfile
from vclip.planner.schema import ClipItem, ClipPlan
from vclip.render.ass_builder import build_ass_file
from vclip.render.cover import probe_candidate_frames, render_quick_cover, write_vtuber_art_brief
from vclip.render.jumpcut import TimelineMapper, TimelineSegment
from vclip.render.srt_builder import build_main_cues, build_track2_cues, write_srt
from vclip.utils.ffmpeg import MediaInfo, check_nvenc, find_ffmpeg, get_filter_complex_script_flag, run_ffmpeg
from vclip.utils.text import format_ts_hms, sanitize_filename


def _resolve_bgm_path(explicit_bgm: str | None, profile: VtuberProfile, cfg: AppConfig) -> Path | None:
    cand = (explicit_bgm or "").strip() or profile.bgm_path.strip() or cfg.render.bgm_path.strip()
    if cand.lower() == "auto":
        bgm_dir = Path(cfg.paths.assets_dir) / "bgm"
        if bgm_dir.exists():
            for ext in ("*.mp3", "*.wav", "*.flac", "*.m4a", "*.ogg"):
                files = sorted(bgm_dir.glob(ext))
                if files:
                    return files[0].resolve()
        return None
    if cand:
        p = Path(cand)
        if p.exists():
            return p.resolve()
    return None


def _encode_video_args(use_nvenc: bool, cfg: AppConfig) -> list[str]:
    if use_nvenc:
        return [
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p4",
            "-cq",
            str(cfg.render.nvenc_cq),
            "-pix_fmt",
            "yuv420p",
        ]
    return [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(cfg.render.x264_crf),
        "-pix_fmt",
        "yuv420p",
    ]


def _build_concat_script(
    segments: list[TimelineSegment],
    has_audio: bool,
    apply_loudnorm: bool,
) -> str:
    lines: list[str] = []
    v_labels: list[str] = []
    a_labels: list[str] = []
    for idx, seg in enumerate(segments):
        lines.append(
            f"[0:v]trim=start={seg.src_start:.3f}:end={seg.src_end:.3f},setpts=PTS-STARTPTS[v{idx}];"
        )
        v_labels.append(f"[v{idx}]")
        if has_audio:
            lines.append(
                f"[0:a]atrim=start={seg.src_start:.3f}:end={seg.src_end:.3f},asetpts=PTS-STARTPTS[a{idx}];"
            )
            a_labels.append(f"[a{idx}]")

    n = len(segments)
    if has_audio:
        interleaved = "".join(f"{v_labels[i]}{a_labels[i]}" for i in range(n))
        a_out = "[aout]" if apply_loudnorm else "[aout]"
        lines.append(f"{interleaved}concat=n={n}:v=1:a=1[vout][acat];")
        if apply_loudnorm:
            lines.append("[acat]loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
        else:
            lines.append("[acat]anull[aout]")
    else:
        lines.append(f"{''.join(v_labels)}concat=n={n}:v=1:a=0[vout]")

    return "\n".join(lines)


def _render_clean_master(
    src_video: Path,
    segments: list[TimelineSegment],
    media_info: MediaInfo,
    out_clean_mp4: Path,
    cfg: AppConfig,
    ffmpeg_bin: str,
    use_nvenc: bool,
) -> None:
    """Cut & concatenate hook + jump-cut segments cleanly using `-filter_complex_script`."""
    out_clean_mp4.parent.mkdir(parents=True, exist_ok=True)
    fc_flag = get_filter_complex_script_flag(ffmpeg_bin)
    with tempfile.TemporaryDirectory(prefix="vclip_cut_") as tmp:
        tmp_dir = Path(tmp)

        # If > 40 segments, do hierarchical 2-stage concat so FFmpeg filtergraph stays fast
        if len(segments) > 40:
            batch_size = 30
            batch_files: list[Path] = []
            for b_idx in range(0, len(segments), batch_size):
                chunk = segments[b_idx : b_idx + batch_size]
                chunk_mp4 = tmp_dir / f"batch_{b_idx // batch_size:02d}.mp4"
                script_p = tmp_dir / f"script_{b_idx // batch_size:02d}.txt"
                script_p.write_text(
                    _build_concat_script(chunk, media_info.has_audio, apply_loudnorm=False),
                    encoding="utf-8",
                )
                maps = ["-map", "[vout]", "-map", "[aout]"] if media_info.has_audio else ["-map", "[vout]"]
                a_args = ["-c:a", "aac", "-b:a", cfg.render.audio_bitrate] if media_info.has_audio else []
                run_ffmpeg(
                    [
                        "-y",
                        "-i",
                        str(src_video),
                        fc_flag,
                        str(script_p),
                        *maps,
                        *_encode_video_args(use_nvenc, cfg),
                        *a_args,
                        "-movflags",
                        "+faststart",
                        str(chunk_mp4),
                    ],
                    ffmpeg_bin=ffmpeg_bin,
                )
                batch_files.append(chunk_mp4)

            concat_list = tmp_dir / "concat.txt"
            concat_list.write_text(
                "\n".join(f"file '{p.as_posix()}'" for p in batch_files),
                encoding="utf-8",
            )
            af = ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", cfg.render.audio_bitrate] if (media_info.has_audio and cfg.render.loudnorm) else ["-c:a", "copy"]
            v_args = ["-c:v", "copy"]
            run_ffmpeg(
                [
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_list),
                    *v_args,
                    *af,
                    "-movflags",
                    "+faststart",
                    str(out_clean_mp4),
                ],
                ffmpeg_bin=ffmpeg_bin,
            )
            return

        script_p = tmp_dir / "cut_script.txt"
        script_p.write_text(
            _build_concat_script(segments, media_info.has_audio, apply_loudnorm=cfg.render.loudnorm),
            encoding="utf-8",
        )
        maps = ["-map", "[vout]", "-map", "[aout]"] if media_info.has_audio else ["-map", "[vout]"]
        a_args = ["-c:a", "aac", "-b:a", cfg.render.audio_bitrate] if media_info.has_audio else []
        run_ffmpeg(
            [
                "-y",
                "-i",
                str(src_video),
                fc_flag,
                str(script_p),
                *maps,
                *_encode_video_args(use_nvenc, cfg),
                *a_args,
                "-movflags",
                "+faststart",
                str(out_clean_mp4),
            ],
            ffmpeg_bin=ffmpeg_bin,
        )


def _build_zoom_filter(
    clip: ClipItem,
    timeline: TimelineMapper,
    width: int,
    height: int,
    default_scale: float,
) -> str | None:
    """Build smooth per-frame crop+scale zoom filter preserving exact FPS & resolution."""
    spans: list[tuple[float, float, float]] = []
    for zm in clip.zoom_events:
        scale = max(1.02, min(1.45, zm.scale or default_scale))
        for ds, de in timeline.map_span(zm.start, zm.end, include_hook=False):
            if de - ds >= 0.4:
                spans.append((ds, de, scale))
    if not spans:
        return None

    ramp = 0.25
    terms: list[str] = []
    for ds, de, sc in spans:
        delta = sc - 1.0
        half = min(ramp, (de - ds) / 3.0)
        # Smooth linear ramp in/out inside [ds, de]
        expr = (
            f"if(between(t,{ds:.3f},{de:.3f}),"
            f"{delta:.4f}*min(1,min((t-{ds:.3f})/{half:.3f},({de:.3f}-t)/{half:.3f})),0)"
        )
        terms.append(expr)

    zoom_sum = "+".join(terms)
    zoom_expr = f"min(1.45,1+{zoom_sum})"
    return (
        f"crop=w='trunc(iw/({zoom_expr})/2)*2':h='trunc(ih/({zoom_expr})/2)*2'"
        f":x='(iw-ow)/2':y='(ih-oh)/2',scale={width}:{height}:flags=lanczos"
    )


def _render_final_from_clean(
    clean_mp4: Path,
    ass_path: Path,
    clip: ClipItem,
    timeline: TimelineMapper,
    media_info: MediaInfo,
    bgm_file: Path | None,
    out_final_mp4: Path,
    cfg: AppConfig,
    ffmpeg_bin: str,
    use_nvenc: bool,
) -> None:
    """Burn ASS subtitles (+ optional zoom & ducked BGM) onto the clean jump-cut master."""
    out_final_mp4.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vclip_fin_") as tmp:
        tmp_dir = Path(tmp)
        local_ass = tmp_dir / "sub.ass"
        shutil.copy2(ass_path, local_ass)

        v_filters: list[str] = []
        zoom_f = _build_zoom_filter(clip, timeline, media_info.width, media_info.height, cfg.style.zoom_scale)
        if zoom_f:
            v_filters.append(zoom_f)
        v_filters.append("ass=sub.ass")
        vf_chain = ",".join(v_filters)

        if bgm_file and bgm_file.exists() and media_info.has_audio:
            fg = (
                f"[0:v]{vf_chain}[vout];"
                f"[1:a]volume={cfg.render.bgm_volume:.3f}[bgm];"
                f"[bgm][0:a]sidechaincompress=threshold=0.03:ratio=4:attack=20:release=250[ducked];"
                f"[0:a][ducked]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
            script_p = tmp_dir / "final_script.txt"
            script_p.write_text(fg, encoding="utf-8")
            fc_flag = get_filter_complex_script_flag(ffmpeg_bin)
            run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(clean_mp4.resolve()),
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(bgm_file.resolve()),
                    fc_flag,
                    str(script_p),
                    "-map",
                    "[vout]",
                    "-map",
                    "[aout]",
                    *_encode_video_args(use_nvenc, cfg),
                    "-c:a",
                    "aac",
                    "-b:a",
                    cfg.render.audio_bitrate,
                    "-movflags",
                    "+faststart",
                    str(out_final_mp4.resolve()),
                ],
                ffmpeg_bin=ffmpeg_bin,
                cwd=tmp_dir,
            )
        else:
            a_args = ["-c:a", "copy"] if media_info.has_audio else ["-an"]
            run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(clean_mp4.resolve()),
                    "-vf",
                    vf_chain,
                    *_encode_video_args(use_nvenc, cfg),
                    *a_args,
                    "-movflags",
                    "+faststart",
                    str(out_final_mp4.resolve()),
                ],
                ffmpeg_bin=ffmpeg_bin,
                cwd=tmp_dir,
            )


def _write_jianying_guide(out_txt: Path, clean_name: str) -> None:
    text = f"""=== 剪映专业版 11.9.3 导入与精修指南 ===

1. 新建草稿，将 `{clean_name}` 拖入主视频轨道（已完成前3秒钩子拼接与温和去冷场）。
2. 点击顶部【文本】->【本地字幕】->【导入】：
   - 先导入 `01_口播主字幕.srt`，在时间线上全选该字幕轨，一键套用你的“主播常用白字描边花字模板”。
   - 再导入 `02_重点强调与吐槽.srt` 到上方独立轨道，全选该轨道批量套用“大字金黄/弹跳吐槽模板”。
3. 仅在少数超级爆笑点按需补几个表情包和综艺音效即可出片！
"""
    out_txt.write_text(text, encoding="utf-8")


def _write_bilibili_meta(
    plan: ClipPlan,
    clip: ClipItem,
    timeline: TimelineMapper,
    profile: VtuberProfile,
    out_md: Path,
) -> None:
    alts = "\n".join(f"  - {t}" for t in clip.alt_titles) if clip.alt_titles else "  - （无）"
    tags_str = ", ".join(clip.tags) if clip.tags else "虚拟主播, VUP, 杂谈"
    source_line = f"录播出处：{profile.name} {plan.recording_date}".strip()
    md = f"""# B站投稿元数据 — #{clip.index}

- **主标题**: {clip.title}
- **备选标题**:
{alts}
- **封面大字**: `{clip.cover_text or '（待定）'}` | **封面副标**: `{clip.cover_subtext or '-'}`
- **成片时长**: `{timeline.total_duration:.1f}s` (含片头钩子 `{timeline.hook_duration():.1f}s`)
- **原录播时间段**: `{format_ts_hms(clip.start)} ~ {format_ts_hms(clip.end)}` (`{clip.start:.1f}s ~ {clip.end:.1f}s`)
- **推荐标签**: `{tags_str}`

## 视频简介草稿
{clip.summary}

{source_line}
"""
    out_md.write_text(md, encoding="utf-8")


def render_clip(
    plan: ClipPlan,
    clip: ClipItem,
    transcript: TranscriptData,
    danmaku_events: list[DanmakuEvent],
    heatmap: CombinedHeatmap | None,
    media_info: MediaInfo,
    cfg: AppConfig,
    profile: VtuberProfile,
    out_root: str | Path,
    mode: str = "both",
    explicit_bgm: str | None = None,
) -> dict[str, Path]:
    """Render one clip according to `mode` (`both` | `final` | `jianying`)."""
    ffmpeg_bin = find_ffmpeg(cfg)
    want_nvenc = cfg.render.video_codec == "h264_nvenc" and check_nvenc(ffmpeg_bin)

    safe_title = sanitize_filename(clip.title, max_len=42)
    clip_dir = Path(out_root) / f"{clip.index:02d}_{safe_title}"
    clip_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{clip.index:02d}_{safe_title}"

    timeline = TimelineMapper.build_timeline(clip, transcript, cfg.jumpcut)
    src_video = Path(plan.video_path).resolve()
    artifacts: dict[str, Path] = {}

    with tempfile.TemporaryDirectory(prefix="vclip_master_") as tmp_master:
        temp_clean = Path(tmp_master) / "clean.mp4"
        clean_target = (
            clip_dir / "jianying_pack" / f"{prefix}_粗剪无字幕.mp4"
            if mode in ("both", "jianying")
            else temp_clean
        )

        # Try NVENC first; fall back seamlessly to libx264 on driver/SDK error
        try:
            _render_clean_master(
                src_video, timeline.segments, media_info, clean_target, cfg, ffmpeg_bin, want_nvenc
            )
            active_nvenc = want_nvenc
        except Exception:
            if not want_nvenc:
                raise
            active_nvenc = False
            _render_clean_master(
                src_video, timeline.segments, media_info, clean_target, cfg, ffmpeg_bin, False
            )

        if mode in ("both", "jianying"):
            jy_dir = clip_dir / "jianying_pack"
            jy_dir.mkdir(parents=True, exist_ok=True)
            main_cues = build_main_cues(clip, transcript, timeline, cfg.style)
            t2_cues = build_track2_cues(clip, timeline)
            srt1 = write_srt(main_cues, jy_dir / "01_口播主字幕.srt")
            srt2 = write_srt(t2_cues, jy_dir / "02_重点强调与吐槽.srt")
            _write_jianying_guide(jy_dir / "剪映导入说明.txt", clean_target.name)
            artifacts["jianying_video"] = clean_target
            artifacts["srt_main"] = srt1
            artifacts["srt_track2"] = srt2

        if mode in ("both", "final"):
            ass_path = build_ass_file(
                clip=clip,
                transcript=transcript,
                timeline=timeline,
                danmaku_events=danmaku_events,
                width=media_info.width,
                height=media_info.height,
                cfg=cfg,
                profile=profile,
                recording_date=plan.recording_date,
                out_path=clip_dir / f"{prefix}.ass",
            )
            bgm_file = _resolve_bgm_path(explicit_bgm, profile, cfg)
            final_mp4 = clip_dir / f"{prefix}_成片.mp4"
            try:
                _render_final_from_clean(
                    clean_target,
                    ass_path,
                    clip,
                    timeline,
                    media_info,
                    bgm_file,
                    final_mp4,
                    cfg,
                    ffmpeg_bin,
                    active_nvenc,
                )
            except Exception:
                if not active_nvenc:
                    raise
                _render_final_from_clean(
                    clean_target,
                    ass_path,
                    clip,
                    timeline,
                    media_info,
                    bgm_file,
                    final_mp4,
                    cfg,
                    ffmpeg_bin,
                    False,
                )
            artifacts["final_video"] = final_mp4
            artifacts["ass"] = ass_path

    # Cover probing + quick 16:9 cover + vtuber-art brief
    covers_dir = clip_dir / "covers"
    probed = probe_candidate_frames(src_video, clip, heatmap, covers_dir, cfg)
    if probed and cfg.cover.quick_cover_enabled:
        qc = render_quick_cover(
            probed[0],
            clip.cover_text or clip.title[:10],
            clip.cover_subtext or profile.name,
            cfg,
            covers_dir / "quick_cover_16x9.png",
        )
        artifacts["quick_cover"] = qc
    if cfg.cover.vtuber_art_brief_enabled:
        brief = write_vtuber_art_brief(clip, profile, probed, covers_dir / "vtuber_art_brief.md")
        artifacts["vtuber_art_brief"] = brief

    meta_md = clip_dir / "bilibili_meta.md"
    _write_bilibili_meta(plan, clip, timeline, profile, meta_md)
    artifacts["meta"] = meta_md
    return artifacts
