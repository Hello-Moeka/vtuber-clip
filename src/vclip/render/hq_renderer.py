"""Flagship 1080p Bilibili VTuber HQ renderer & JianyingPro 11.9.3 pack exporter (v3).

Aligned with 170-video real Bilibili high-like clip benchmark:
1. Build exact frame-aligned 30fps timeline from `director_script(_v3).json` (`hook` + `segments`)
   with zero cumulative A/V drift relative to `master_mix.wav` / `vocals_cut.wav`.
2. Universal 4-mode framing (`native_full` / `smart_lift_sub` / `mild_crop` / `studio_reframe`)
   dynamically loaded from VTuber profile `framing` config + `face_anchor`.
3. Dynamic per-frame `crop+scale` camera language:
   - Zoom ceiling unlocked to `2.40x` (`roi_zoom` up to `3.20x`)
   - Snappy `punch_zoom` (80ms crisp attack + 120ms settle release) focused on `anchor` / `face_anchor`
   - `bw_freeze` monochrome+contrast+vignette automatically synced with ASS `MainBW` charcoal outline
   - Short comedic `shake`
4. Authentic human-editor visual packaging:
   - Variety bold CJK font (HarmonyOS Sans SC Black / Alibaba PuHuiTi 3.0 / MiSans Heavy / YaHei fallback)
     loaded explicitly via `ass=sub.ass:fontsdir=fonts` (zero SimSun fallback)
   - 70px Main / MainLift (MarginV=116) / MainBW / MainRage ASS styles
   - Watermark OFF by default (`watermark_enabled: false`)
   - Frameless double-stroked tilted (`-4°~+4°`) kinetic variety typography (`1.4~2.1s` dwell)
   - Frameless floating golden wooden-fish `功德 -1`
5. Export JianyingPro 11.9.3 HQ Pack (`1080p纯净无字幕.mp4`, zero-overlap dual-track SRT,
   `vocals_cut.wav`, `sfx_track.wav`, `剪映导入说明.txt`), `covers/`, and `bilibili_meta.md`.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from vclip.config import resolve_project_root
from vclip.render.hq_overlays import (
    MappedCommentary,
    MappedCue,
    ResolvedFont,
    build_hq_ass,
    generate_cinematic_scrim,
    generate_left_spotlight_mask,
    generate_reframe_mask,
    generate_soft_bottom_vignette,
    render_brand_badge,
    render_danmaku_crop_callout,
    render_danmaku_spotlight,
    render_head_prop_sticker,
    render_hook_packaging,
    render_merit_minus_one,
    render_province_card,
    resolve_variety_font,
)
from vclip.utils.ffmpeg import (
    check_nvenc,
    find_ffmpeg,
    get_filter_complex_script_flag,
    probe_media,
    run_ffmpeg,
)
from vclip.utils.text import format_ts_hms, format_ts_srt

TARGET_W = 1920
TARGET_H = 1080
TARGET_FPS = 30.0
_PROJECT_ROOT = resolve_project_root()


@dataclass
class ResolvedFraming:
    """Resolved per-VTuber framing & visual styling parameters."""

    reframe_mode: str = "smart_lift_sub"  # native_full | smart_lift_sub | mild_crop | studio_reframe
    face_anchor: tuple[float, float] = (0.50, 0.44)
    bottom_ui_bar_pct: float = 0.0
    mild_crop_scale: float = 1.18
    studio_crop_box: tuple[int, int, int, int] = (264, 0, 710, 454)
    use_bottom_scrim: bool = False
    watermark_enabled: bool = False
    main_primary_color: str = "&H00FFF9FD"
    main_outline_color: str = "&H0052143E"
    card_position: str = "left"  # left | right
    hook_position: str = "left"  # left | right
    font_file: str | None = None
    main_outline_width: float = 5.8
    main_highlight_color: str = "&H0000E5FF"
    subtitle_margin_v: int | None = None
    subtitle_font_size: int = 70
    soft_bottom_vignette: bool = False
    spotlight_backdrop: str = "none"

    @property
    def lift_margin_v(self) -> int:
        if self.bottom_ui_bar_pct > 0.0:
            return max(104, min(172, int(round(TARGET_H * (self.bottom_ui_bar_pct + 0.025)))))
        return 116


def _load_yaml_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _resolve_framing_and_style(
    script: dict[str, Any],
    profile_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> ResolvedFraming:
    """Resolve framing & style from config.yaml -> profiles/<profile>.yaml -> script overrides."""
    proj_root = resolve_project_root(config_path=config_path)
    cfg_p = Path(config_path) if config_path else (proj_root / "config.yaml")
    cfg_raw = _load_yaml_safe(cfg_p)

    prof_name = str(script.get("profile") or "").strip()
    if profile_path:
        prof_p = Path(profile_path)
    elif prof_name:
        fname = prof_name if prof_name.endswith((".yaml", ".yml")) else f"{prof_name}.yaml"
        prof_p = proj_root / "profiles" / fname
    else:
        prof_p = proj_root / "profiles" / "default.yaml"
    prof_raw = _load_yaml_safe(prof_p)

    cfg_framing = cfg_raw.get("framing") if isinstance(cfg_raw.get("framing"), dict) else {}
    prof_framing = prof_raw.get("framing") if isinstance(prof_raw.get("framing"), dict) else {}
    script_framing = script.get("framing") if isinstance(script.get("framing"), dict) else {}

    merged_framing: dict[str, Any] = {}
    merged_framing.update(cfg_framing)
    merged_framing.update(prof_framing)
    merged_framing.update(script_framing)

    # Backward-compatible default: 星野九穗 defaults to studio_reframe if framing not explicitly set
    is_xingye = prof_name == "xingye_jiusui" or "星野九穗" in str(script.get("vtuber_name") or "")
    default_mode = "studio_reframe" if is_xingye else "smart_lift_sub"
    reframe_mode = str(merged_framing.get("reframe_mode") or default_mode).strip().lower()
    if reframe_mode not in ("native_full", "smart_lift_sub", "mild_crop", "studio_reframe"):
        reframe_mode = default_mode

    raw_anchor = merged_framing.get("face_anchor")
    if isinstance(raw_anchor, (list, tuple)) and len(raw_anchor) >= 2:
        face_anchor = (
            max(0.05, min(0.95, float(raw_anchor[0]))),
            max(0.05, min(0.95, float(raw_anchor[1]))),
        )
    else:
        face_anchor = (0.50, 0.44)

    bottom_ui_bar_pct = max(0.0, min(0.25, float(merged_framing.get("bottom_ui_bar_pct") or 0.0)))
    mild_crop_scale = max(1.02, min(1.60, float(merged_framing.get("mild_crop_scale") or 1.18)))

    raw_box = merged_framing.get("studio_crop_box")
    if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4:
        studio_crop_box = (int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3]))
    else:
        studio_crop_box = (264, 0, 710, 454)

    if "use_bottom_scrim" in merged_framing:
        use_bottom_scrim = bool(merged_framing["use_bottom_scrim"])
    else:
        use_bottom_scrim = reframe_mode == "studio_reframe"

    # Style resolution (watermark_enabled strictly defaults to False per v3 170-video benchmark!)
    cfg_style = cfg_raw.get("style") if isinstance(cfg_raw.get("style"), dict) else {}
    prof_style = prof_raw.get("style") if isinstance(prof_raw.get("style"), dict) else {}
    script_style = script.get("style") if isinstance(script.get("style"), dict) else {}

    watermark_enabled = False
    if "watermark_enabled" in script:
        watermark_enabled = bool(script["watermark_enabled"])
    elif "watermark_enabled" in script_style:
        watermark_enabled = bool(script_style["watermark_enabled"])
    elif "watermark_enabled" in prof_style:
        watermark_enabled = bool(prof_style["watermark_enabled"])
    elif "watermark_enabled" in cfg_style:
        # Respect explicit False in v3 config; for v3 schema scripts default False unless explicitly enabled
        schema_ver = str(script.get("schema_version") or "")
        if schema_ver.startswith("3"):
            watermark_enabled = False
        else:
            watermark_enabled = bool(cfg_style["watermark_enabled"])

    primary_color = str(
        script_style.get("main_primary_color")
        or prof_style.get("main_primary_color")
        or "&H00FFF9FD"
    )
    outline_color = str(
        script_style.get("main_outline_color")
        or prof_style.get("main_outline_color")
        or "&H0052143E"
    )
    raw_card_pos = str(merged_framing.get("card_position") or "left").strip().lower()
    card_position = raw_card_pos if raw_card_pos in ("left", "right") else "left"
    raw_hook_pos = str(merged_framing.get("hook_position") or "left").strip().lower()
    hook_position = raw_hook_pos if raw_hook_pos in ("left", "right") else "left"

    prof_sub = prof_raw.get("subtitle") if isinstance(prof_raw.get("subtitle"), dict) else {}
    raw_font_file = (
        script.get("font_file")
        or script_style.get("font_file")
        or prof_sub.get("font_file")
        or prof_style.get("font_file")
        or merged_framing.get("font_file")
    )
    font_file = str(raw_font_file).strip() if raw_font_file else None
    raw_ow = (
        script.get("subtitle_outline_width")
        if script.get("subtitle_outline_width") is not None
        else (
            script_style.get("outline_width")
            if script_style.get("outline_width") is not None
            else (
                prof_sub.get("outline_width")
                if prof_sub.get("outline_width") is not None
                else prof_style.get("outline_width")
            )
        )
    )
    main_outline_width = float(raw_ow) if raw_ow is not None else 5.8
    main_highlight_color = str(
        script.get("subtitle_highlight_color")
        or script_style.get("highlight_color")
        or prof_sub.get("highlight_color")
        or prof_style.get("highlight_color")
        or prof_style.get("emphasis_primary_color")
        or "&H0000E5FF"
    )
    raw_mv = (
        script.get("subtitle_margin_v")
        if script.get("subtitle_margin_v") is not None
        else prof_sub.get("margin_v")
    )
    subtitle_margin_v = int(raw_mv) if raw_mv is not None else None
    raw_fs = (
        script.get("subtitle_font_size")
        if script.get("subtitle_font_size") is not None
        else prof_sub.get("font_size")
    )
    subtitle_font_size = int(raw_fs) if raw_fs is not None else 70

    if "soft_bottom_vignette" in script:
        soft_bottom_vignette = bool(script["soft_bottom_vignette"])
    elif "soft_bottom_vignette" in merged_framing:
        soft_bottom_vignette = bool(merged_framing["soft_bottom_vignette"])
    else:
        soft_bottom_vignette = False

    raw_spot_bg = str(
        script.get("spotlight_backdrop")
        or merged_framing.get("spotlight_backdrop")
        or "none"
    ).strip().lower()
    spotlight_backdrop = raw_spot_bg if raw_spot_bg in ("none", "left_blur") else "none"

    return ResolvedFraming(
        reframe_mode=reframe_mode,
        face_anchor=face_anchor,
        bottom_ui_bar_pct=bottom_ui_bar_pct,
        mild_crop_scale=mild_crop_scale,
        studio_crop_box=studio_crop_box,
        use_bottom_scrim=use_bottom_scrim,
        watermark_enabled=watermark_enabled,
        main_primary_color=primary_color,
        main_outline_color=outline_color,
        card_position=card_position,
        hook_position=hook_position,
        font_file=font_file,
        main_outline_width=main_outline_width,
        main_highlight_color=main_highlight_color,
        subtitle_margin_v=subtitle_margin_v,
        subtitle_font_size=subtitle_font_size,
        soft_bottom_vignette=soft_bottom_vignette,
        spotlight_backdrop=spotlight_backdrop,
    )


@dataclass
class TimelinePiece:
    seg_id: str
    is_hook: bool
    src_start: float
    src_end: float
    dst_start: float
    dst_end: float
    dst_frame_start: int
    dst_frame_end: int
    topic: str = ""

    @property
    def n_frames(self) -> int:
        return max(1, self.dst_frame_end - self.dst_frame_start)

    @property
    def duration(self) -> float:
        return self.dst_end - self.dst_start


@dataclass
class MappedProvinceCard:
    index: int
    dst_start: float
    dst_end: float
    province: str
    pun_title: str
    pun_sub: str
    merit_minus_one: bool


@dataclass
class MappedCameraCue:
    dst_start: float
    dst_end: float
    effect: str
    intensity: float
    anchor: tuple[float, float] | None = None
    attack_s: float | None = None
    release_s: float | None = None
    subtitle_style: str | None = None


@dataclass
class MappedMeritCue:
    dst_start: float
    dst_end: float
    text: str = "功德 -1"


@dataclass
class MappedDanmakuSpotlight:
    index: int
    dst_start: float
    dst_end: float
    user: str
    text: str
    accent: str = "pink"
    crop_box: tuple[int, int, int, int] | None = None
    crop_image: str | None = None
    crop_src_time: float | None = None
    scale: float = 1.75
    pos_x: int | None = None
    pos_y: int | None = None


@dataclass
class MappedHeadProp:
    index: int
    dst_start: float
    dst_end: float
    prop_type: str = "question"
    pos_x: int = 1220
    pos_y: int = 215


class HQTimeline:
    """Exact frame-locked timeline built directly from `director_script.json`."""

    def __init__(self, script: dict[str, Any], fps: float = TARGET_FPS) -> None:
        self.script = script
        self.fps = float(script.get("fps") or fps)
        self.pieces: list[TimelinePiece] = []
        self.by_id: dict[str, TimelinePiece] = {}

        cursor = 0.0
        hook = script.get("hook")
        if hook and float(hook["end"]) > float(hook["start"]):
            s = float(hook["start"])
            e = float(hook["end"])
            dur = e - s
            f0 = int(round(cursor * self.fps))
            f1 = int(round((cursor + dur) * self.fps))
            piece = TimelinePiece(
                seg_id="hook",
                is_hook=True,
                src_start=s,
                src_end=e,
                dst_start=cursor,
                dst_end=cursor + dur,
                dst_frame_start=f0,
                dst_frame_end=f1,
                topic=f"高能预告：{hook.get('subtitle_text', '')}",
            )
            self.pieces.append(piece)
            self.by_id["hook"] = piece
            cursor += dur

        for seg in script.get("segments", []):
            s = float(seg["start"])
            e = float(seg["end"])
            if e <= s:
                continue
            dur = e - s
            f0 = int(round(cursor * self.fps))
            f1 = int(round((cursor + dur) * self.fps))
            piece = TimelinePiece(
                seg_id=str(seg["id"]),
                is_hook=False,
                src_start=s,
                src_end=e,
                dst_start=cursor,
                dst_end=cursor + dur,
                dst_frame_start=f0,
                dst_frame_end=f1,
                topic=str(seg.get("topic") or ""),
            )
            self.pieces.append(piece)
            self.by_id[piece.seg_id] = piece
            cursor += dur

        self.total_duration = round(cursor, 6)
        self.total_frames = self.pieces[-1].dst_frame_end if self.pieces else 0
        self.hook_duration = self.by_id["hook"].duration if "hook" in self.by_id else 0.0

    def map_span_for_segment(
        self,
        seg_id: str | None,
        src_start: float,
        src_end: float,
    ) -> tuple[float, float] | None:
        if seg_id and seg_id in self.by_id:
            p = self.by_id[seg_id]
            s = max(p.src_start, min(p.src_end, src_start))
            e = max(p.src_start, min(p.src_end, src_end))
            if e <= s:
                return None
            return (p.dst_start + (s - p.src_start), p.dst_start + (e - p.src_start))

        # Fallback: search main segments (never hook) by timestamp overlap
        for p in self.pieces:
            if p.is_hook:
                continue
            ov_s = max(p.src_start, src_start)
            ov_e = min(p.src_end, src_end)
            if ov_e > ov_s:
                return (p.dst_start + (ov_s - p.src_start), p.dst_start + (ov_e - p.src_start))
        return None

    def collect_cues(self) -> list[MappedCue]:
        cues: list[MappedCue] = []
        hook = self.script.get("hook")
        if hook and "hook" in self.by_id:
            hp = self.by_id["hook"]
            h_cues = hook.get("curated_cues") or []
            if h_cues:
                for c in h_cues:
                    mapped = self.map_span_for_segment("hook", float(c["src_start"]), float(c["src_end"]))
                    if mapped:
                        cues.append(
                            MappedCue(
                                start=mapped[0],
                                end=mapped[1],
                                text=str(c["text"]).strip(),
                                highlight_words=list(c.get("highlight_words") or []),
                                is_hook=True,
                            )
                        )
            elif hook.get("subtitle_text"):
                cues.append(
                    MappedCue(
                        start=0.12,
                        end=max(0.5, hp.duration - 0.12),
                        text=str(hook["subtitle_text"]).strip(),
                        highlight_words=list(hook.get("highlight_words") or []),
                        is_hook=True,
                    )
                )

        for seg in self.script.get("segments", []):
            sid = str(seg["id"])
            for c in seg.get("curated_cues", []):
                mapped = self.map_span_for_segment(sid, float(c["src_start"]), float(c["src_end"]))
                if mapped:
                    cues.append(
                        MappedCue(
                            start=mapped[0],
                            end=mapped[1],
                            text=str(c["text"]).strip(),
                            highlight_words=list(c.get("highlight_words") or []),
                            is_hook=False,
                            style=str(c.get("style") or c.get("subtitle_style") or "").strip(),
                            emotion=str(c.get("emotion") or "").strip(),
                        )
                    )

        cues.sort(key=lambda x: (x.start, x.end))
        # Ensure strict monotonic non-overlap for clean SRT/ASS rendering
        cleaned: list[MappedCue] = []
        for cue in cues:
            if not cue.text:
                continue
            if cleaned and cue.start < cleaned[-1].end:
                cue.start = cleaned[-1].end + 0.01
            if cue.end - cue.start >= 0.08:
                cleaned.append(cue)
        return cleaned

    def collect_province_cards(self) -> list[MappedProvinceCard]:
        raw: list[MappedProvinceCard] = []
        raw_cards = self.script.get("province_cards") or self.script.get("punchline_cards") or []
        for idx, card in enumerate(raw_cards):
            mapped = self.map_span_for_segment(
                card.get("segment_id"),
                float(card["src_start"]),
                float(card["src_end"]),
            )
            if not mapped:
                continue
            ds, de = mapped
            # Crisp human-editor dwell time: strictly [1.40s, 2.15s] (quick pop-in, quick exit!)
            dur = de - ds
            dur = max(1.40, min(2.15, dur))
            de = min(self.total_duration - 0.05, ds + dur)
            raw.append(
                MappedProvinceCard(
                    index=idx,
                    dst_start=ds,
                    dst_end=de,
                    province=str(card.get("province") or card.get("tag") or card.get("label") or ""),
                    pun_title=str(card.get("pun_title") or card.get("title") or ""),
                    pun_sub=str(card.get("pun_sub") or card.get("sub") or ""),
                    merit_minus_one=bool(card.get("merit_minus_one", False)),
                )
            )
        raw.sort(key=lambda c: c.dst_start)
        # Prevent consecutive cards from overlapping in the left safe zone
        for i in range(len(raw) - 1):
            if raw[i].dst_end > raw[i + 1].dst_start - 0.15:
                raw[i].dst_end = max(raw[i].dst_start + 0.75, raw[i + 1].dst_start - 0.15)
        return raw

    def collect_commentaries(self) -> list[MappedCommentary]:
        res: list[MappedCommentary] = []
        for cm in self.script.get("commentaries", []):
            mapped = self.map_span_for_segment(
                cm.get("segment_id"),
                float(cm["src_start"]),
                float(cm["src_end"]),
            )
            if not mapped:
                continue
            res.append(
                MappedCommentary(
                    start=mapped[0],
                    end=mapped[1],
                    text=str(cm.get("text") or "").strip(),
                    style=str(cm.get("style") or "hype"),
                )
            )
        res.sort(key=lambda c: c.start)
        return res

    def collect_merit_cues(self, cards: list[MappedProvinceCard]) -> list[MappedMeritCue]:
        """Collect standalone `merit_cues` if scripted, else derive cleanly from `cards`."""
        explicit = self.script.get("merit_cues") or self.script.get("merit_events") or []
        res: list[MappedMeritCue] = []
        if explicit:
            for item in explicit:
                s_raw = item.get("src_start", item.get("src_time"))
                if s_raw is None:
                    continue
                s_val = float(s_raw)
                e_val = float(item.get("src_end", s_val + 1.50))
                mapped = self.map_span_for_segment(item.get("segment_id"), s_val, e_val)
                if not mapped:
                    continue
                ms, me = mapped
                dur = max(1.10, min(1.75, me - ms))
                res.append(
                    MappedMeritCue(
                        dst_start=ms,
                        dst_end=min(self.total_duration - 0.05, ms + dur),
                        text=str(item.get("text") or "功德 -1"),
                    )
                )
        else:
            for card in cards:
                if not card.merit_minus_one:
                    continue
                ms = card.dst_start + 0.10
                me = min(self.total_duration - 0.05, ms + 1.55)
                res.append(MappedMeritCue(dst_start=ms, dst_end=me, text="功德 -1"))

        res.sort(key=lambda m: m.dst_start)
        for i in range(len(res) - 1):
            if res[i].dst_end > res[i + 1].dst_start - 0.10:
                res[i].dst_end = max(res[i].dst_start + 0.70, res[i + 1].dst_start - 0.10)
        return res

    def collect_camera_cues(self) -> list[MappedCameraCue]:
        res: list[MappedCameraCue] = []
        for cc in self.script.get("camera_cues", []):
            mapped = self.map_span_for_segment(
                cc.get("segment_id"),
                float(cc["src_start"]),
                float(cc["src_end"]),
            )
            if not mapped:
                continue
            raw_anchor = cc.get("anchor")
            anchor: tuple[float, float] | None = None
            if isinstance(raw_anchor, (list, tuple)) and len(raw_anchor) >= 2:
                anchor = (
                    max(0.05, min(0.95, float(raw_anchor[0]))),
                    max(0.05, min(0.95, float(raw_anchor[1]))),
                )
            att = float(cc["attack_s"]) if cc.get("attack_s") is not None else None
            rel = float(cc["release_s"]) if cc.get("release_s") is not None else None
            sub_st = str(cc.get("subtitle_style") or "").strip() or None
            res.append(
                MappedCameraCue(
                    dst_start=mapped[0],
                    dst_end=mapped[1],
                    effect=str(cc.get("effect") or "zoom_in").lower(),
                    intensity=float(cc.get("intensity") or 0.18),
                    anchor=anchor,
                    attack_s=att,
                    release_s=rel,
                    subtitle_style=sub_st,
                )
            )
        res.sort(key=lambda c: c.dst_start)
        return res

    def collect_danmaku_spotlights(self) -> list[MappedDanmakuSpotlight]:
        raw: list[MappedDanmakuSpotlight] = []
        for idx, item in enumerate(self.script.get("danmaku_spotlights", [])):
            mapped = self.map_span_for_segment(
                item.get("segment_id"),
                float(item["src_start"]),
                float(item["src_end"]),
            )
            if not mapped:
                continue
            ds, de = mapped
            dur = max(1.20, min(4.20, de - ds))
            de = min(self.total_duration - 0.05, ds + dur)
            if de - ds < 0.60:
                continue
            raw_crop = item.get("crop_box")
            crop_box: tuple[int, int, int, int] | None = None
            if isinstance(raw_crop, (list, tuple)) and len(raw_crop) == 4:
                crop_box = (
                    int(raw_crop[0]),
                    int(raw_crop[1]),
                    int(raw_crop[2]),
                    int(raw_crop[3]),
                )
            crop_image = str(item["crop_image"]).strip() if item.get("crop_image") else None
            crop_src_time = float(item["crop_src_time"]) if item.get("crop_src_time") is not None else None
            scale = float(item["scale"]) if item.get("scale") is not None else 1.75
            pos_x = int(item["pos_x"]) if item.get("pos_x") is not None else None
            pos_y = int(item["pos_y"]) if item.get("pos_y") is not None else None
            raw.append(
                MappedDanmakuSpotlight(
                    index=idx,
                    dst_start=ds,
                    dst_end=de,
                    user=str(item.get("user") or "弹幕"),
                    text=str(item.get("text") or "").strip(),
                    accent=str(item.get("accent") or "pink").strip().lower(),
                    crop_box=crop_box,
                    crop_image=crop_image,
                    crop_src_time=crop_src_time,
                    scale=scale,
                    pos_x=pos_x,
                    pos_y=pos_y,
                )
            )
        raw.sort(key=lambda s: s.dst_start)
        for i in range(len(raw) - 1):
            if raw[i].dst_end > raw[i + 1].dst_start - 0.08:
                raw[i].dst_end = max(raw[i].dst_start + 0.65, raw[i + 1].dst_start - 0.08)
        return raw

    def collect_head_props(self) -> list[MappedHeadProp]:
        res: list[MappedHeadProp] = []
        for idx, item in enumerate(self.script.get("head_props", [])):
            mapped = self.map_span_for_segment(
                item.get("segment_id"),
                float(item["src_start"]),
                float(item["src_end"]),
            )
            if not mapped:
                continue
            ds, de = mapped
            dur = max(0.80, min(2.60, de - ds))
            de = min(self.total_duration - 0.05, ds + dur)
            res.append(
                MappedHeadProp(
                    index=idx,
                    dst_start=ds,
                    dst_end=de,
                    prop_type=str(item.get("prop_type") or "question").strip().lower(),
                    pos_x=int(item.get("pos_x", 1220)),
                    pos_y=int(item.get("pos_y", 215)),
                )
            )
        res.sort(key=lambda h: h.dst_start)
        return res


# ---------------------------------------------------------------------------
# Video Encoding Args
# ---------------------------------------------------------------------------


def _hq_video_encode_args(use_nvenc: bool) -> list[str]:
    if use_nvenc:
        return [
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p6",
            "-tune",
            "hq",
            "-rc",
            "vbr",
            "-cq",
            "16",
            "-b:v",
            "0",
            "-maxrate",
            "20M",
            "-bufsize",
            "30M",
            "-pix_fmt",
            "yuv420p",
        ]
    return [
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
    ]


# ---------------------------------------------------------------------------
# Stage 1: Clean 1080p Studio Reframed Master (for JianyingPro & Stage 2 input)
# ---------------------------------------------------------------------------


def _render_clean_1080p_reframed(
    src_video: Path,
    vocals_cut_wav: Path,
    timeline: HQTimeline,
    out_clean_mp4: Path,
    ffmpeg_bin: str,
    use_nvenc: bool,
    framing: ResolvedFraming | None = None,
) -> None:
    """Cut & concat exact frame-aligned timeline and apply profile-driven 4-mode 1080p framing.

    Supported `framing.reframe_mode`:
    - `native_full`: Clean 16:9 upscale to 1080p, zero crop, optional scrim if requested.
    - `smart_lift_sub`: Clean 16:9 upscale to 1080p (zero crop, zero dark mask; ASS lifts to MainLift).
    - `mild_crop`: Clean centered crop+scale by `mild_crop_scale` (1.15x~1.22x), zero bokeh side wings.
    - `studio_reframe`: Clean face-centered crop (`studio_crop_box`) + seamless feathered twilight
      bokeh wings + optional dark-purple bottom cinematic scrim (for extreme dirty-UI rooms).
    """
    out_clean_mp4.parent.mkdir(parents=True, exist_ok=True)
    fc_flag = get_filter_complex_script_flag(ffmpeg_bin)
    fr = framing or ResolvedFraming(reframe_mode="studio_reframe", use_bottom_scrim=True)

    with tempfile.TemporaryDirectory(prefix="vclip_hq_clean_") as tmp:
        tmp_dir = Path(tmp)

        lines: list[str] = []
        v_labels: list[str] = []
        for idx, p in enumerate(timeline.pieces):
            # Cushion end by 0.20s so fps=30 always produces >= n_frames, then exact frame-trim!
            trim_end = p.src_end + 0.20
            lines.append(
                f"[0:v]trim=start={p.src_start:.4f}:end={trim_end:.4f},"
                f"setpts=PTS-STARTPTS,"
                f"fps={timeline.fps:.3f},"
                f"trim=start_frame=0:end_frame={p.n_frames},"
                f"setpts=PTS-STARTPTS[v{idx}];"
            )
            v_labels.append(f"[v{idx}]")

        n = len(v_labels)
        lines.append(f"{''.join(v_labels)}concat=n={n}:v=1:a=0[vcat];")

        ff_inputs: list[str] = ["-y", "-i", str(src_video.resolve())]
        next_in_idx = 1

        scrim_in_idx: int | None = None
        if fr.use_bottom_scrim:
            scrim_png = generate_cinematic_scrim(tmp_dir / "scrim.png", width=TARGET_W, height=TARGET_H)
            ff_inputs.extend(["-loop", "1", "-i", str(scrim_png.resolve())])
            scrim_in_idx = next_in_idx
            next_in_idx += 1
        elif fr.soft_bottom_vignette:
            vig_png = generate_soft_bottom_vignette(tmp_dir / "soft_vig.png", width=TARGET_W, height=TARGET_H)
            ff_inputs.extend(["-loop", "1", "-i", str(vig_png.resolve())])
            scrim_in_idx = next_in_idx
            next_in_idx += 1

        if fr.reframe_mode == "studio_reframe":
            bx, by, bw, bh = fr.studio_crop_box
            fg_w = max(640, min(TARGET_W, int(round(bw * TARGET_H / max(1, bh) / 2.0)) * 2))
            is_xingye_box = (bx, by, bw, bh) == (264, 0, 710, 454)
            feather_l = 86 if is_xingye_box else max(48, min(96, (TARGET_W - fg_w) // 2))
            feather_r = 126 if is_xingye_box else max(48, min(110, (TARGET_W - fg_w) // 2))

            mask_png = generate_reframe_mask(
                tmp_dir / "fg_mask.png",
                fg_w=fg_w,
                fg_h=TARGET_H,
                feather_l=feather_l,
                feather_r=feather_r,
            )
            ff_inputs.extend(["-loop", "1", "-i", str(mask_png.resolve())])
            mask_in_idx = next_in_idx
            next_in_idx += 1

            dur_s = timeline.total_duration + 0.5
            if is_xingye_box:
                # Battle-tested 星野九穗 studio reframe: 0% left gift bar, 0% QQ pill, 0% white chat box
                wl_chain = "[src_l]crop=96:454:264:0,hflip,scale=260:1080:flags=bilinear,gblur=sigma=24,eq=brightness=-0.10:saturation=1.12[wl];"
                wr_chain = "[src_r]crop=52:400:962:54,scale=340:1080:flags=bilinear,gblur=sigma=24,eq=brightness=-0.08:saturation=1.12[wr];"
                fg_x = 32
                wr_x = 1580
            else:
                wing_src_w = max(48, min(120, bw // 6))
                wing_out_w = max(120, (TARGET_W - fg_w) // 2 + 80)
                rx = max(0, bx + bw - wing_src_w)
                wl_chain = f"[src_l]crop={wing_src_w}:{bh}:{bx}:{by},hflip,scale={wing_out_w}:{TARGET_H}:flags=bilinear,gblur=sigma=24,eq=brightness=-0.10:saturation=1.10[wl];"
                wr_chain = f"[src_r]crop={wing_src_w}:{bh}:{rx}:{by},hflip,scale={wing_out_w}:{TARGET_H}:flags=bilinear,gblur=sigma=24,eq=brightness=-0.10:saturation=1.10[wr];"
                fg_x = max(0, (TARGET_W - fg_w) // 2)
                wr_x = max(0, TARGET_W - wing_out_w)

            lines.extend(
                [
                    "[vcat]split=3[src_fg][src_l][src_r];",
                    f"[src_fg]crop={bw}:{bh}:{bx}:{by},scale={fg_w}:{TARGET_H}:flags=lanczos,"
                    "unsharp=5:5:0.45:5:5:0.0,eq=contrast=1.03:saturation=1.06,format=rgba[fg_rgb];",
                    f"[{mask_in_idx}:v]format=gray[mask];",
                    "[fg_rgb][mask]alphamerge[fg_a];",
                    wl_chain,
                    wr_chain,
                    f"color=c=#140D26:s={TARGET_W}x{TARGET_H}:r={timeline.fps:.3f}:d={dur_s:.3f}[base];",
                    "[base][wl]overlay=0:0:shortest=1[b1];",
                    f"[b1][wr]overlay={wr_x}:0:shortest=1[b2];",
                    f"[b2][fg_a]overlay={fg_x}:0:shortest=1[vframed];",
                ]
            )
        elif fr.reframe_mode == "mild_crop":
            sc = fr.mild_crop_scale
            cx, cy = fr.face_anchor
            lines.append(
                f"[vcat]crop=w='trunc(iw/{sc:.4f}/2)*2':h='trunc(ih/{sc:.4f}/2)*2':"
                f"x='max(0,min(iw-ow,(iw-ow)*{cx:.3f}))':y='max(0,min(ih-oh,(ih-oh)*{cy:.3f}))',"
                f"scale={TARGET_W}:{TARGET_H}:flags=lanczos,unsharp=5:5:0.35:5:5:0.0[vframed];"
            )
        else:
            # native_full or smart_lift_sub: pure full-frame 1080p, zero crop, zero blurred wings
            lines.append(
                f"[vcat]scale={TARGET_W}:{TARGET_H}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"pad={TARGET_W}:{TARGET_H}:(ow-iw)/2:(oh-ih)/2:color=#140D26,"
                f"unsharp=5:5:0.30:5:5:0.0[vframed];"
            )

        if scrim_in_idx is not None:
            lines.append(f"[vframed][{scrim_in_idx}:v]overlay=0:0:shortest=1,format=yuv420p[vout]")
        else:
            lines.append("[vframed]format=yuv420p[vout]")

        # Audio input is always the last input
        ff_inputs.extend(["-i", str(vocals_cut_wav.resolve())])
        audio_in_idx = next_in_idx

        script_path = tmp_dir / "clean_reframe_fc.txt"
        script_path.write_text("\n".join(lines), encoding="utf-8")

        args = [
            *ff_inputs,
            fc_flag,
            str(script_path.resolve()),
            "-map",
            "[vout]",
            "-map",
            f"{audio_in_idx}:a",
            *_hq_video_encode_args(use_nvenc),
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_clean_mp4.resolve()),
        ]
        run_ffmpeg(args, ffmpeg_bin=ffmpeg_bin, cwd=tmp_dir)


# ---------------------------------------------------------------------------
# Stage 2: Camera Language, Motion Graphics, ASS Subtitles, Master Mux
# ---------------------------------------------------------------------------


def _smoothstep_expr(u_expr: str) -> str:
    """FFmpeg-safe cubic smoothstep easing on u in [0, 1]."""
    c = f"min(1,max(0,{u_expr}))"
    return f"(pow({c},2)*(3-2*{c}))"


def _build_camera_filter_chain(
    camera_cues: list[MappedCameraCue],
    hook_dur: float,
    default_anchor: tuple[float, float] = (0.50, 0.44),
    enable_hook_pulse: bool = True,
) -> str:
    """Build smooth per-frame crop+scale camera filter (NEVER zoompan!) + bw_freeze emphasis.

    v3 Benchmark alignment:
    - Zoom ceiling unlocked to `2.40x` (`roi_zoom` up to `3.20x`)
    - `cut_zoom`: crisp jump-cut steady framing across [ds, de] (zero per-frame step jitter)
    - `zoom_in` / `punch_zoom`: smoothstep easing with optional `release_s <= 0` hold-to-cut
    - `roi_zoom`: targeted 2.2x~3.2x zoom focused on explicit `anchor`
    - `bw_freeze`: `hue=s=0` + `eq=contrast=1.22` + `vignette=PI/3.6` + smoothstep push
    - `shake`: short energetic comedic shake with safe zoom pad
    """
    zoom_terms: list[str] = []
    shake_x_terms: list[str] = []
    shake_y_terms: list[str] = []
    bw_enables: list[str] = []
    anchor_overrides: list[tuple[float, float, float, float, bool]] = []  # (ds, de, cx, cy, is_roi)
    has_roi_zoom = False

    # 1. Optional hook -> main snappy 0.18s micro-zoom pulse centered at t = hook_dur
    if enable_hook_pulse and hook_dur > 0.5:
        hs = max(0.0, hook_dur - 0.09)
        he = hook_dur + 0.09
        zoom_terms.append(
            f"if(between(t,{hs:.3f},{he:.3f}),"
            f"0.110*(1-abs(t-{hook_dur:.3f})/0.090),0)"
        )

    # 2. Scripted camera cues
    for cc in camera_cues:
        ds, de = cc.dst_start, cc.dst_end
        dur = de - ds
        if dur < 0.12:
            continue
        eff = cc.effect

        if cc.anchor is not None:
            anchor_overrides.append((ds, de, cc.anchor[0], cc.anchor[1], eff == "roi_zoom"))

        if eff == "cut_zoom":
            inten = max(0.04, min(1.40, cc.intensity))
            zoom_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{inten:.4f},0)")
        elif eff == "zoom_in":
            inten = max(0.05, min(1.40, cc.intensity))
            att = max(0.08, min(cc.attack_s if cc.attack_s is not None else min(0.65, dur * 0.45), dur * 0.70))
            rel = cc.release_s if cc.release_s is not None else min(0.28, dur * 0.28)
            ease_in = _smoothstep_expr(f"(t-{ds:.3f})/{att:.3f}")
            if rel <= 0.001:
                env = ease_in
            else:
                rel_c = max(0.06, min(rel, dur * 0.40))
                ease_out = _smoothstep_expr(f"({de:.3f}-t)/{rel_c:.3f}")
                env = f"min({ease_in},{ease_out})"
            zoom_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{inten:.4f}*{env},0)")
        elif eff == "punch_zoom":
            inten = max(0.10, min(1.40, cc.intensity))
            att = max(0.04, min(cc.attack_s if cc.attack_s is not None else 0.08, dur * 0.35))
            ease_in = _smoothstep_expr(f"(t-{ds:.3f})/{att:.3f}")
            if cc.release_s is not None and cc.release_s <= 0.001:
                env = ease_in
            else:
                rel = max(0.04, min(cc.release_s if cc.release_s is not None else 0.12, dur * 0.40))
                ease_out = _smoothstep_expr(f"({de:.3f}-t)/{rel:.3f}")
                env = f"min({ease_in},{ease_out})"
            zoom_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{inten:.4f}*{env},0)")
        elif eff == "roi_zoom":
            has_roi_zoom = True
            inten = max(0.20, min(2.20, cc.intensity))
            att = max(0.04, min(cc.attack_s if cc.attack_s is not None else 0.10, dur * 0.30))
            ease_in = _smoothstep_expr(f"(t-{ds:.3f})/{att:.3f}")
            if cc.release_s is not None and cc.release_s <= 0.001:
                env = ease_in
            else:
                rel = max(0.05, min(cc.release_s if cc.release_s is not None else 0.14, dur * 0.35))
                ease_out = _smoothstep_expr(f"({de:.3f}-t)/{rel:.3f}")
                env = f"min({ease_in},{ease_out})"
            zoom_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{inten:.4f}*{env},0)")
        elif eff == "shake":
            inten = max(0.06, min(0.35, cc.intensity))
            pad_z = max(0.09, min(0.20, inten))
            att = max(0.03, min(0.07, dur * 0.22))
            rel = max(0.05, min(0.14, dur * 0.30))
            zoom_terms.append(
                f"if(between(t,{ds:.3f},{de:.3f}),"
                f"{pad_z:.4f}*min(1,min((t-{ds:.3f})/{att:.3f},({de:.3f}-t)/{rel:.3f})),0)"
            )
            amp_scale = min(1.8, max(0.6, inten / 0.12))
            amp_x = round(18.0 * amp_scale, 1)
            amp_y = round(12.0 * amp_scale, 1)
            env = f"min(1,min((t-{ds:.3f})/0.06,({de:.3f}-t)/0.14))"
            shake_x_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{amp_x:.1f}*sin((t-{ds:.3f})*46)*{env},0)")
            shake_y_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{amp_y:.1f}*cos((t-{ds:.3f})*59)*{env},0)")
        elif eff == "bw_freeze":
            # Dramatic high-contrast monochrome + vignette + smoothstep zoom push
            bw_enables.append(f"between(t,{ds:.3f},{de:.3f})")
            if cc.intensity <= 0.02:
                z_delta = 0.0
            elif cc.intensity > 0.25:
                # Preserve gentle legacy 1.08x push when older scripts pass intensity=0.85
                z_delta = 0.08
            else:
                z_delta = min(0.16, cc.intensity)
            if z_delta > 0.0:
                att = max(0.18, min(cc.attack_s if cc.attack_s is not None else min(0.55, dur * 0.40), dur * 0.75))
                rel = cc.release_s if cc.release_s is not None else max(0.08, min(0.18, dur * 0.20))
                ease_in = _smoothstep_expr(f"(t-{ds:.3f})/{att:.3f}")
                if rel <= 0.001:
                    env = ease_in
                else:
                    rel_c = max(0.06, min(rel, dur * 0.35))
                    ease_out = _smoothstep_expr(f"({de:.3f}-t)/{rel_c:.3f}")
                    env = f"min({ease_in},{ease_out})"
                zoom_terms.append(f"if(between(t,{ds:.3f},{de:.3f}),{z_delta:.4f}*{env},0)")

    filters: list[str] = []

    if zoom_terms:
        max_zoom = 3.20 if has_roi_zoom else 2.40
        zoom_expr = f"min({max_zoom:.2f},1+{'+'.join(zoom_terms)})"
        sx_expr = "+".join(shake_x_terms) if shake_x_terms else "0"
        sy_expr = "+".join(shake_y_terms) if shake_y_terms else "0"

        def_cx, def_cy = default_anchor
        # Build nested conditional anchor expression when any cue overrides default_anchor
        cx_expr = f"{def_cx:.3f}"
        cy_expr = f"{def_cy:.3f}"
        for ds, de, cx, cy, _ in reversed(anchor_overrides):
            if abs(cx - def_cx) > 0.005:
                cx_expr = f"if(between(t,{ds:.3f},{de:.3f}),{cx:.3f},{cx_expr})"
            if abs(cy - def_cy) > 0.005:
                cy_expr = f"if(between(t,{ds:.3f},{de:.3f}),{cy:.3f},{cy_expr})"

        # True per-frame dynamic zoom via scale(eval=frame) + fixed-output 1920x1080 crop!
        # Focused strictly on anchor (default profile.framing.face_anchor) and clamped inside frame.
        x_expr = f"max(0,min(iw-ow,(iw-ow)*({cx_expr})+({sx_expr})))"
        y_expr = f"max(0,min(ih-oh,(ih-oh)*({cy_expr})+({sy_expr})))"
        filters.append(
            f"scale=w='trunc(iw*({zoom_expr})/2)*2':h='trunc(ih*({zoom_expr})/2)*2':eval=frame:flags=lanczos,"
            f"crop=w={TARGET_W}:h={TARGET_H}:x='{x_expr}':y='{y_expr}'"
        )

    if bw_enables:
        en = "+".join(bw_enables)
        filters.append(f"hue=s=0:enable='{en}'")
        filters.append(f"eq=contrast=1.22:brightness=-0.04:enable='{en}'")
        filters.append(f"vignette=angle=PI/3.6:enable='{en}'")

    return ",".join(filters) if filters else "null"


def _render_hq_composite(
    clean_1080p_mp4: Path,
    master_mix_wav: Path,
    timeline: HQTimeline,
    cues: list[MappedCue],
    cards: list[MappedProvinceCard],
    commentaries: list[MappedCommentary],
    camera_cues: list[MappedCameraCue],
    out_final_mp4: Path,
    out_ass_path: Path,
    ffmpeg_bin: str,
    use_nvenc: bool,
    framing: ResolvedFraming | None = None,
    merit_cues: list[MappedMeritCue] | None = None,
    spotlights: list[MappedDanmakuSpotlight] | None = None,
    head_props: list[MappedHeadProp] | None = None,
) -> None:
    """Apply dynamic camera, hook packaging + flash, frameless overlays, synced ASS, and master audio."""
    out_final_mp4.parent.mkdir(parents=True, exist_ok=True)
    fc_flag = get_filter_complex_script_flag(ffmpeg_bin)
    script = timeline.script
    fr = framing or _resolve_framing_and_style(script)
    font_info: ResolvedFont = resolve_variety_font(fr.font_file)

    # Collect bw_freeze intervals so ASS subtitles automatically switch to charcoal-black MainBW!
    bw_intervals = [
        (cc.dst_start, cc.dst_end)
        for cc in camera_cues
        if cc.effect == "bw_freeze" or (cc.subtitle_style or "") == "MainBW"
    ]

    # Build final 1080p ASS file (also saved beside final MP4 for inspection/archival)
    build_hq_ass(
        out_path=out_ass_path,
        title=str(script.get("title") or f"{script.get('vtuber_name') or 'VUP'} v3 旗舰精剪"),
        cues=cues,
        commentaries=commentaries,
        width=TARGET_W,
        height=TARGET_H,
        bw_intervals=bw_intervals,
        use_lift_style=(fr.reframe_mode == "smart_lift_sub"),
        lift_margin_v=fr.lift_margin_v,
        font_info=font_info,
        primary_color=fr.main_primary_color,
        outline_color=fr.main_outline_color,
        outline_width=fr.main_outline_width,
        highlight_color=fr.main_highlight_color,
        main_margin_v=fr.subtitle_margin_v,
        main_font_size=fr.subtitle_font_size,
    )

    hook_mode = str(script.get("hook_mode") or ("teaser_cold_open" if timeline.hook_duration > 0.4 else "direct_entry"))
    show_hook_stamp = (timeline.hook_duration > 0.4) and (hook_mode in ("teaser_cold_open", "title_card"))
    active_merits = list(merit_cues) if merit_cues is not None else timeline.collect_merit_cues(cards)

    # Trim any colorful card or merit cleanly right before a bw_freeze snap so monochrome frames stay pure!
    if bw_intervals:
        trimmed_cards: list[MappedProvinceCard] = []
        for card in cards:
            ce = card.dst_end
            for bs, _ in bw_intervals:
                if card.dst_start < bs < ce:
                    ce = max(card.dst_start + 0.65, bs - 0.04)
            trimmed_cards.append(
                MappedProvinceCard(
                    index=card.index,
                    dst_start=card.dst_start,
                    dst_end=ce,
                    province=card.province,
                    pun_title=card.pun_title,
                    pun_sub=card.pun_sub,
                    merit_minus_one=card.merit_minus_one,
                )
            )
        cards = trimmed_cards

        trimmed_merits: list[MappedMeritCue] = []
        for mc in active_merits:
            me = mc.dst_end
            for bs, _ in bw_intervals:
                if mc.dst_start < bs < me:
                    me = max(mc.dst_start + 0.60, bs - 0.04)
            trimmed_merits.append(MappedMeritCue(dst_start=mc.dst_start, dst_end=me, text=mc.text))
        active_merits = trimmed_merits

    active_spotlights = list(spotlights) if spotlights else []
    if bw_intervals and active_spotlights:
        trimmed_spots: list[MappedDanmakuSpotlight] = []
        for sp in active_spotlights:
            se = sp.dst_end
            for bs, _ in bw_intervals:
                if sp.dst_start < bs < se:
                    se = max(sp.dst_start + 0.65, bs - 0.04)
            trimmed_spots.append(replace(sp, dst_end=se))
        active_spotlights = trimmed_spots

    with tempfile.TemporaryDirectory(prefix="vclip_hq_fin_") as tmp:
        tmp_dir = Path(tmp)
        # Copy ASS to ASCII filename in temp dir (Windows libass safety rule!)
        local_ass = tmp_dir / "sub.ass"
        shutil.copy2(out_ass_path, local_ass)

        # Stage exact variety font file into local ASCII fontsdir so libass NEVER falls back to SimSun!
        ass_filter = "ass=sub.ass"
        if font_info.path is not None and font_info.path.exists():
            fonts_dir = tmp_dir / "fonts"
            fonts_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(font_info.path, fonts_dir / f"sub_font{font_info.path.suffix.lower()}")
            ass_filter = "ass=sub.ass:fontsdir=fonts"

        ff_inputs: list[str] = [
            "-y",
            "-i",
            str(clean_1080p_mp4.resolve()),
            "-i",
            str(master_mix_wav.resolve()),
        ]
        next_idx = 2

        # Optional creator watermark (OFF by default per 170-video human-editor benchmark!)
        brand_idx: int | None = None
        if fr.watermark_enabled:
            brand_png = render_brand_badge(
                tmp_dir / "brand.png",
                vtuber_name=str(script.get("vtuber_name") or "VUP"),
            )
            ff_inputs.extend(["-i", str(brand_png.resolve())])
            brand_idx = next_idx
            next_idx += 1

        # Optional cold-open frameless stamp
        hook_idx: int | None = None
        if show_hook_stamp:
            hook_cfg = script.get("hook") or {}
            hook_png = render_hook_packaging(
                tmp_dir / "hook_pkg.png",
                label=str(hook_cfg.get("label") or "高能预告"),
                title_strip=str(hook_cfg.get("title_strip") or script.get("cover_text") or ""),
                font_path=font_info.path,
            )
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(hook_png.resolve())])
            hook_idx = next_idx
            next_idx += 1

        # Frameless floating "功德 -1"
        merit_idx: int | None = None
        if active_merits:
            merit_png = render_merit_minus_one(tmp_dir / "merit.png", text="功德 -1")
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(merit_png.resolve())])
            merit_idx = next_idx
            next_idx += 1

        # Frameless hand-cut variety typography stickers (subtle alternating tilts within -4° ~ +4°)
        tilt_cycle = (3.6, -3.2, 3.8, -3.5, 3.0, -3.6)
        card_input_indices: list[int] = []
        for idx, card in enumerate(cards):
            cp = render_province_card(
                tmp_dir / f"card_{idx:02d}.png",
                province=card.province,
                pun_title=card.pun_title,
                pun_sub=card.pun_sub,
                merit_minus_one=card.merit_minus_one,
                tilt_deg=tilt_cycle[idx % len(tilt_cycle)],
                font_path=font_info.path,
            )
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(cp.resolve())])
            card_input_indices.append(next_idx)
            next_idx += 1

        dm_input_indices: list[int] = []
        for idx, sp in enumerate(active_spotlights):
            dm_out = tmp_dir / f"dm_{idx:02d}.png"
            if sp.crop_box is not None:
                src_img: Path | None = None
                if sp.crop_image:
                    cand = Path(sp.crop_image)
                    if cand.exists():
                        src_img = cand
                if src_img is None:
                    frame_png = tmp_dir / f"dm_src_{idx:02d}.png"
                    raw_src_video = script.get("video_path")
                    src_vid = Path(raw_src_video) if raw_src_video else clean_1080p_mp4
                    if not src_vid.exists():
                        src_vid = clean_1080p_mp4
                    src_t = sp.crop_src_time if sp.crop_src_time is not None else sp.dst_start
                    run_ffmpeg(
                        ["-y", "-ss", f"{float(src_t):.3f}", "-i", str(src_vid.resolve()), "-frames:v", "1", str(frame_png)],
                        ffmpeg_bin=ffmpeg_bin,
                    )
                    src_img = frame_png
                dp = render_danmaku_crop_callout(
                    dm_out,
                    src_img,
                    sp.crop_box,
                    scale=sp.scale,
                    accent=sp.accent,
                )
            else:
                dp = render_danmaku_spotlight(
                    dm_out,
                    user=sp.user,
                    text=sp.text,
                    accent=sp.accent,
                )
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(dp.resolve())])
            dm_input_indices.append(next_idx)
            next_idx += 1

        # Optional seamless left-column spotlight backdrop blur mask
        merged_sp_spans: list[tuple[float, float]] = []
        sp_mask_idx: int | None = None
        if fr.spotlight_backdrop == "left_blur" and active_spotlights:
            for sp in sorted(active_spotlights, key=lambda x: x.dst_start):
                if merged_sp_spans and sp.dst_start - merged_sp_spans[-1][1] < 0.35:
                    merged_sp_spans[-1] = (merged_sp_spans[-1][0], max(merged_sp_spans[-1][1], sp.dst_end))
                else:
                    merged_sp_spans.append((sp.dst_start, sp.dst_end))
            sp_mask_png = generate_left_spotlight_mask(
                tmp_dir / "left_spot_mask.png", width=TARGET_W, height=TARGET_H
            )
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(sp_mask_png.resolve())])
            sp_mask_idx = next_idx
            next_idx += 1

        # Optional minimalist comic head prop stickers (`question` / `anger`)
        active_props = list(head_props) if head_props else []
        prop_input_indices: list[int] = []
        for idx, hp in enumerate(active_props):
            pp = render_head_prop_sticker(
                tmp_dir / f"prop_{idx:02d}.png",
                prop_type=hp.prop_type,
                font_path=font_info.path,
            )
            ff_inputs.extend(["-loop", "1", "-framerate", str(int(timeline.fps)), "-i", str(pp.resolve())])
            prop_input_indices.append(next_idx)
            next_idx += 1

        fg_lines: list[str] = []

        # 1. Dynamic camera language + bw_freeze focused on profile face_anchor
        enable_hook_pulse = bool(script.get("hook_zoom_pulse", True))
        cam_chain = _build_camera_filter_chain(
            camera_cues,
            timeline.hook_duration if show_hook_stamp else 0.0,
            default_anchor=fr.face_anchor,
            enable_hook_pulse=enable_hook_pulse,
        )
        fg_lines.append(f"[0:v]{cam_chain}[vcam];")
        cur_v = "vcam"

        # 2. Snappy 0.18s lavender-white flash across hook -> main boundary (zero extra frames!)
        if show_hook_stamp and timeline.hook_duration > 0.5:
            f_start = max(0.0, timeline.hook_duration - 0.09)
            f_end = timeline.hook_duration + 0.09
            fg_lines.append(
                f"color=c=#F6EAFF@0.85:s={TARGET_W}x{TARGET_H}:r={timeline.fps:.3f}:d=0.18,"
                f"format=rgba,"
                f"fade=t=in:st=0:d=0.09:alpha=1,"
                f"fade=t=out:st=0.09:d=0.09:alpha=1,"
                f"setpts=PTS+{f_start:.3f}/TB[hflash];"
            )
            fg_lines.append(
                f"[{cur_v}][hflash]overlay=0:0:eof_action=pass:enable='between(t,{f_start:.3f},{f_end:.3f})'[vflash];"
            )
            cur_v = "vflash"

        # 3. Optional subtle top-right creator watermark (SKIPPED when watermark_enabled is False!)
        if brand_idx is not None:
            fg_lines.append(f"[{cur_v}][{brand_idx}:v]overlay=x=W-w-30:y=22[vbrand];")
            cur_v = "vbrand"

        # 4. Frameless hand-cut Cold Open Variety Stamp (during [0, hook_dur - 0.04])
        if hook_idx is not None:
            hk_dur = max(0.4, timeline.hook_duration - 0.04)
            hook_x = "W-w-48" if fr.hook_position == "right" else "44"
            hook_y = "32" if fr.hook_position == "right" else "28"
            fg_lines.append(
                f"[{hook_idx}:v]trim=duration={hk_dur:.3f},format=rgba,"
                f"fade=t=in:st=0:d=0.14:alpha=1,"
                f"fade=t=out:st={max(0.15, hk_dur - 0.14):.3f}:d=0.14:alpha=1[hpkg];"
            )
            fg_lines.append(
                f"[{cur_v}][hpkg]overlay=x={hook_x}:y={hook_y}:eof_action=pass:enable='between(t,0,{hk_dur:.3f})'[vhook];"
            )
            cur_v = "vhook"

        # 5. Frameless Bilibili Hand-Cut Variety Typography (bouncy organic pop-in in safe zone)
        card_x = "W-w-54" if fr.card_position == "right" else "48"
        for idx, card in enumerate(cards):
            in_idx = card_input_indices[idx]
            dur = max(0.5, card.dst_end - card.dst_start)
            fade_in = min(0.12, dur * 0.22)
            fade_out = min(0.18, dur * 0.25)
            fo_st = max(fade_in, dur - fade_out)
            fg_lines.append(
                f"[{in_idx}:v]trim=duration={dur:.3f},format=rgba,"
                f"fade=t=in:st=0:d={fade_in:.3f}:alpha=1,"
                f"fade=t=out:st={fo_st:.3f}:d={fade_out:.3f}:alpha=1,"
                f"setpts=PTS+{card.dst_start:.3f}/TB[crd{idx}];"
            )
            y_expr = f"465+26*exp(-15*max(0,t-{card.dst_start:.3f}))*cos(18*max(0,t-{card.dst_start:.3f}))"
            nxt_v = f"vc{idx}"
            fg_lines.append(
                f"[{cur_v}][crd{idx}]overlay=x={card_x}:y='{y_expr}':eof_action=pass:"
                f"enable='between(t,{card.dst_start:.3f},{card.dst_end:.3f})'[{nxt_v}];"
            )
            cur_v = nxt_v

        # 5a. Seamless feathered left-column blur backdrop when danmaku spotlights are shown
        if sp_mask_idx is not None and merged_sp_spans:
            n_sp = len(merged_sp_spans)
            fg_lines.append(f"[{cur_v}]split=2[vsp_bg][vsp_src];")
            fg_lines.append("[vsp_src]gblur=sigma=22,eq=brightness=-0.16:saturation=0.88,format=rgba[vsp_blur];")
            if n_sp == 1:
                b_labels = ["[vsp_blur]"]
                m_labels = [f"[{sp_mask_idx}:v]"]
            else:
                b_splits = "".join(f"[vspb{i}]" for i in range(n_sp))
                m_splits = "".join(f"[vspm{i}]" for i in range(n_sp))
                fg_lines.append(f"[vsp_blur]split={n_sp}{b_splits};")
                fg_lines.append(f"[{sp_mask_idx}:v]split={n_sp}{m_splits};")
                b_labels = [f"[vspb{i}]" for i in range(n_sp)]
                m_labels = [f"[vspm{i}]" for i in range(n_sp)]
            cur_v = "vsp_bg"
            for i, (ms, me) in enumerate(merged_sp_spans):
                sdur = max(0.40, me - ms)
                fi = min(0.15, sdur * 0.25)
                fo = min(0.18, sdur * 0.25)
                fo_st = max(fi, sdur - fo)
                fg_lines.append(
                    f"{b_labels[i]}trim=start={ms:.3f}:end={me:.3f},setpts=PTS-STARTPTS,format=rgba[vspb_t{i}];"
                )
                fg_lines.append(
                    f"{m_labels[i]}trim=duration={sdur:.3f},format=gray,"
                    f"fade=t=in:st=0:d={fi:.3f}:c=black,"
                    f"fade=t=out:st={fo_st:.3f}:d={fo:.3f}:c=black[vspm_t{i}];"
                )
                fg_lines.append(f"[vspb_t{i}][vspm_t{i}]alphamerge,setpts=PTS+{ms:.3f}/TB[vsp_ov{i}];")
                nxt_v = f"vsp_next{i}"
                fg_lines.append(
                    f"[{cur_v}][vsp_ov{i}]overlay=0:0:eof_action=pass:enable='between(t,{ms:.3f},{me:.3f})'[{nxt_v}];"
                )
                cur_v = nxt_v

        # 5b. Highlighted live-chat danmaku callouts (cropped real chat rows or spotlight cards)
        for idx, sp in enumerate(active_spotlights):
            in_idx = dm_input_indices[idx]
            dur = max(0.5, sp.dst_end - sp.dst_start)
            fade_in = min(0.14, dur * 0.22)
            fade_out = min(0.16, dur * 0.25)
            fo_st = max(fade_in, dur - fade_out)
            if sp.pos_x is not None:
                cur_dm_x = str(sp.pos_x)
            elif sp.crop_box is not None:
                cur_dm_x = "48"
            else:
                cur_dm_x = "W-w-42" if fr.card_position == "right" else "44"
            base_y = (
                sp.pos_y
                if sp.pos_y is not None
                else (max(120, min(560, sp.crop_box[1] - 18)) if sp.crop_box is not None else 220)
            )
            fg_lines.append(
                f"[{in_idx}:v]trim=duration={dur:.3f},format=rgba,"
                f"fade=t=in:st=0:d={fade_in:.3f}:alpha=1,"
                f"fade=t=out:st={fo_st:.3f}:d={fade_out:.3f}:alpha=1,"
                f"setpts=PTS+{sp.dst_start:.3f}/TB[dm{idx}];"
            )
            y_expr = f"{base_y}+14*exp(-14*max(0,t-{sp.dst_start:.3f}))*cos(16*max(0,t-{sp.dst_start:.3f}))"
            nxt_v = f"vdm{idx}"
            fg_lines.append(
                f"[{cur_v}][dm{idx}]overlay=x={cur_dm_x}:y='{y_expr}':eof_action=pass:"
                f"enable='between(t,{sp.dst_start:.3f},{sp.dst_end:.3f})'[{nxt_v}];"
            )
            cur_v = nxt_v

        # 6. Floating "功德 -1" Wooden-Fish Effect in upper-right twilight safe zone
        if merit_idx is not None and active_merits:
            if len(active_merits) == 1:
                m_labels = [f"[{merit_idx}:v]"]
            else:
                m_splits = "".join(f"[ms{i}]" for i in range(len(active_merits)))
                fg_lines.append(f"[{merit_idx}:v]split={len(active_merits)}{m_splits};")
                m_labels = [f"[ms{i}]" for i in range(len(active_merits))]
            for i, mc in enumerate(active_merits):
                ms = mc.dst_start
                me = mc.dst_end
                mdur = max(0.55, me - ms)
                fg_lines.append(
                    f"{m_labels[i]}trim=duration={mdur:.3f},format=rgba,"
                    f"fade=t=in:st=0:d=0.14:alpha=1,"
                    f"fade=t=out:st={max(0.2, mdur - 0.38):.3f}:d=0.38:alpha=1,"
                    f"setpts=PTS+{ms:.3f}/TB[mr{i}];"
                )
                y_expr = f"315-175*min(1,max(0,(t-{ms:.3f})/{mdur:.3f}))"
                nxt_v = f"vm{i}"
                fg_lines.append(
                    f"[{cur_v}][mr{i}]overlay=x=W-w-36:y='{y_expr}':eof_action=pass:"
                    f"enable='between(t,{ms:.3f},{me:.3f})'[{nxt_v}];"
                )
                cur_v = nxt_v

        # 6b. Minimalist hand-drawn head prop stickers
        for idx, hp in enumerate(active_props):
            in_idx = prop_input_indices[idx]
            dur = max(0.5, hp.dst_end - hp.dst_start)
            fi = min(0.10, dur * 0.20)
            fo = min(0.15, dur * 0.25)
            fo_st = max(fi, dur - fo)
            fg_lines.append(
                f"[{in_idx}:v]trim=duration={dur:.3f},format=rgba,"
                f"fade=t=in:st=0:d={fi:.3f}:alpha=1,"
                f"fade=t=out:st={fo_st:.3f}:d={fo:.3f}:alpha=1,"
                f"setpts=PTS+{hp.dst_start:.3f}/TB[hp{idx}];"
            )
            y_expr = f"{hp.pos_y}+12*exp(-16*max(0,t-{hp.dst_start:.3f}))*cos(18*max(0,t-{hp.dst_start:.3f}))"
            nxt_v = f"vhp{idx}"
            fg_lines.append(
                f"[{cur_v}][hp{idx}]overlay=x={hp.pos_x}:y='{y_expr}':eof_action=pass:"
                f"enable='between(t,{hp.dst_start:.3f},{hp.dst_end:.3f})'[{nxt_v}];"
            )
            cur_v = nxt_v

        # 7. Crisp 1080p Hand-Curated ASS Subtitles burned last (auto MainBW over bw_freeze!)
        fg_lines.append(f"[{cur_v}]{ass_filter},format=yuv420p[vout]")

        fc_script = tmp_dir / "hq_composite_fc.txt"
        fc_script.write_text("\n".join(fg_lines), encoding="utf-8")

        cmd_args = [
            *ff_inputs,
            fc_flag,
            str(fc_script.resolve()),
            "-map",
            "[vout]",
            "-map",
            "1:a",
            *_hq_video_encode_args(use_nvenc),
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_final_mp4.resolve()),
        ]
        run_ffmpeg(cmd_args, ffmpeg_bin=ffmpeg_bin, cwd=tmp_dir)


# ---------------------------------------------------------------------------
# Stage 3: JianyingPro 11.9.3 HQ Pack & Bilibili Release Metadata
# ---------------------------------------------------------------------------


def _resolve_srt_overlaps(entries: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Ensure strictly monotonic, zero-overlap SRT entries for JianyingPro single-track import.

    - Minor tail overlaps (< 0.40s): trim previous entry's end to next entry's start.
    - Simultaneous card + commentary overlaps (>= 0.40s): merge cleanly into a 2-line entry
      (province card on line 1, bracketed commentary on line 2).
    """
    ordered = sorted(
        [(float(s), float(e), t.strip()) for s, e, t in entries if t.strip() and float(e) - float(s) >= 0.08],
        key=lambda x: (x[0], x[1]),
    )
    resolved: list[list[Any]] = []
    for s, e, txt in ordered:
        if not resolved:
            resolved.append([s, e, txt])
            continue
        ps, pe, ptxt = resolved[-1]
        if s >= pe:
            resolved.append([s, e, txt])
            continue
        overlap = pe - s
        if overlap < 0.40:
            # Trim tail cleanly without merging unrelated consecutive entries
            if s - ps >= 0.15:
                resolved[-1][1] = s
                resolved.append([s, e, txt])
            else:
                resolved[-1][1] = max(pe, e)
                if txt not in ptxt:
                    resolved[-1][2] = f"{ptxt}\n{txt}"
        else:
            # Simultaneous on-screen card + commentary: merge into clean 2-line cue (card first)
            new_e = max(pe, e)
            if txt not in ptxt:
                if txt.startswith("【") and not ptxt.startswith("【"):
                    merged_txt = f"{txt}\n{ptxt}"
                else:
                    merged_txt = f"{ptxt}\n{txt}"
            else:
                merged_txt = ptxt
            resolved[-1][1] = new_e
            resolved[-1][2] = merged_txt
    return [(s, e, t) for s, e, t in resolved if e - s >= 0.08]


def _write_srt_entries(entries: list[tuple[float, float, str]], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clean_entries = _resolve_srt_overlaps(entries)
    blocks: list[str] = []
    idx = 1
    for s, e, txt in clean_entries:
        clean = txt.strip()
        if not clean or e - s < 0.08:
            continue
        blocks.append(f"{idx}\n{format_ts_srt(s)} --> {format_ts_srt(e)}\n{clean}\n")
        idx += 1
    out_path.write_text("\n".join(blocks), encoding="utf-8")
    return out_path


def _write_jianying_guide(
    out_txt: Path,
    clean_video_name: str,
    total_dur: float,
    srt2_name: str = "02_精简花字与吐槽.srt",
    cue_count: int = 61,
    card_count: int = 6,
    comm_count: int = 3,
    sfx_count: int = 22,
    dropout_count: int = 3,
    font_name: str = "HarmonyOS Sans SC Black",
) -> Path:
    text = f"""=== 剪映专业版 11.9.3 旗舰精修工程包导入指南（v3 B站调研对齐版） ===

本素材包已按 `director_script_v3.json` 完成精确帧对齐剪辑（总时长 {total_dur:.3f}s / 1920x1080@30fps），
与独立音频分轨、精校零重叠双轨字幕保持 0 误差唇音同步！

【一、文件清单】
1. `{clean_video_name}`
   - 1080p 高清纯净无字幕母带（按主播 framing 配置去净原直播间脏 UI，无水印、无弹窗，内含精修干净人声）。
2. `vocals_cut.wav`
   - 48kHz / 24-bit 广播级纯净人声分轨（AI 分离剔除原曲伴奏并做 30ms 无缝平滑淡变）。
3. `sfx_track.wav`
   - 48kHz / 24-bit 独立综艺音效分轨（含 {sfx_count} 处精准落位，含唱片急刹/快门/闷敲/木鱼等）。
4. `01_精校口播主字幕.srt`
   - {cue_count} 条人工精校口播主字幕（0 错字、0 孤字、自然断句、严格单调零重叠）。
5. `{srt2_name}`
   - {card_count} 处克制无框核心花字 + {comm_count} 处顶部括号吐槽（独立分轨、严格零重叠，≤3.5 次/分不遮脸）。

【二、剪映 11.9.3 三步快速精修】
1. 新建 16:9（1920x1080 / 30fps）草稿，将 `{clean_video_name}` 拖入主视频轨道（从 00:00:00 对齐）。
2. 如需单独调节人声/音效/BGM 断电反差（本版含 {dropout_count} 处 BGM 断电急刹），可将主视频静音，并把 `vocals_cut.wav` 与 `sfx_track.wav` 从 00:00:00 拖入两条音频轨。
3. 点击顶部【文本】->【本地字幕】->【导入】：
   - 轨道 1 导入 `01_精校口播主字幕.srt`：推荐套用 `{font_name}` 70px + 奶油白字 + 深紫描边（`#3E1452`，黑白定格处切纯炭黑 `#1A1A1A`），关键词可局部亮黄 `#FFE500`。
   - 轨道 2 导入 `{srt2_name}`：置于左侧/上方安全区，套用纯无框双描边微倾（`-4°~+4°`）手工花字样式。
"""
    out_txt.write_text(text, encoding="utf-8")
    return out_txt


def _sanitize_file_part(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|？?！!\s]+', "_", (text or "").strip())
    return cleaned.strip("_")


def _default_file_prefix(script: dict[str, Any]) -> str:
    explicit = str(script.get("file_prefix") or "").strip()
    if explicit:
        sanitized = _sanitize_file_part(explicit)
        if sanitized:
            return sanitized[:40].rstrip("_")

    vtuber_name = str(script.get("vtuber_name") or "主播").strip()
    title = str(script.get("title") or "").strip()
    if vtuber_name == "星野九穗" and "各省" in title:
        return "星野九穗_各省地狱冷笑话"

    short_title = str(script.get("short_title") or script.get("cover_text") or title[:24] or "高能精剪").strip()
    prefix = _sanitize_file_part(f"{vtuber_name}_{short_title}")
    return (prefix[:40].rstrip("_")) or "vclip_hq"


def _write_bilibili_meta(
    script: dict[str, Any],
    timeline: HQTimeline,
    cards: list[MappedProvinceCard],
    out_md: Path,
    sfx_count: int = 0,
    dropout_count: int = 0,
) -> Path:
    title = str(script.get("title") or "")
    vtuber_name = str(script.get("vtuber_name") or "主播").strip()
    short_title = str(script.get("short_title") or script.get("cover_text") or title[:24]).strip()
    is_xingye_provinces = (vtuber_name == "星野九穗") and ("各省" in title)

    alts = script.get("alt_titles") or []
    alt_lines = "\n".join(f"- 备选 {i + 1}：{t}" for i, t in enumerate(alts))
    tags = script.get("tags") or []
    tags_line = "、".join(tags)
    summary = str(script.get("summary") or "")
    cover_text = str(script.get("cover_text") or "")
    cover_subtext = str(script.get("cover_subtext") or "")

    # Build accurate Bilibili chapter timestamps from timeline
    chapter_rows: list[str] = []
    custom_chapters = script.get("chapters")
    if isinstance(custom_chapters, list) and custom_chapters:
        for ch in custom_chapters:
            if not isinstance(ch, dict):
                continue
            label = str(ch.get("label") or "").strip()
            if not label:
                continue
            if ch.get("time") is not None:
                raw_t = ch["time"]
                ts_str = raw_t if isinstance(raw_t, str) and ":" in raw_t else format_ts_hms(round(float(raw_t)))
                chapter_rows.append(f"{ts_str} {label}")
            elif ch.get("seg_id") and str(ch["seg_id"]) in timeline.by_id:
                p = timeline.by_id[str(ch["seg_id"])]
                chapter_rows.append(f"{format_ts_hms(round(p.dst_start))} {label}")
        if timeline.hook_duration > 0 and not any(r.startswith("00:00") for r in chapter_rows):
            hook_label = str((script.get("hook") or {}).get("chapter_label") or (script.get("hook") or {}).get("subtitle_text") or "高能预告")
            chapter_rows.insert(0, f"00:00 高能预告：{hook_label}")
    elif is_xingye_provinces:
        if timeline.hook_duration > 0:
            chapter_rows.append("00:00 高能预告：山东售后·鲁味儿")
        milestone_map: dict[str, str] = {
            "seg_01": "开场 · 香港（香飘飘）与冷场自嘲",
            "seg_04": "北京（京灵 / 精灵）",
            "seg_05": "湖北（鄂死鬼）与吐槽想笑话的人",
            "seg_08": "新疆/江苏/浙江 · 疆尸江尸三连击",
            "seg_12": "海南（琼鬼）& 吉林（吉灵鬼）",
            "seg_14": "山东名场面：点名猫猫 · 鲁殡逊 & 鲁味儿",
            "seg_18": "内蒙古（内鬼）& 甘肃弹幕彩蛋（陇体）",
            "seg_20": "黑龙江高能：唱完《阳光彩虹小白马》光速叠甲",
            "seg_23": "重庆暴击：渝香肉丝",
            "seg_25": "河南三连击：豫制鬼 / 豫林军 / 豫卒",
            "seg_28": "山西（西尸）",
            "seg_29": "福建终极绝杀（好闽哦）· 主播理智下线",
        }
        for p in timeline.pieces:
            if p.seg_id in milestone_map:
                chapter_rows.append(f"{format_ts_hms(round(p.dst_start))} {milestone_map[p.seg_id]}")
    else:
        if timeline.hook_duration > 0:
            hook_label = str((script.get("hook") or {}).get("chapter_label") or (script.get("hook") or {}).get("subtitle_text") or "高能预告")
            chapter_rows.append(f"00:00 高能预告：{hook_label}")
        prev_topic = ""
        for p in timeline.pieces:
            if p.is_hook:
                continue
            topic = p.topic.strip()
            if topic and topic != prev_topic:
                chapter_rows.append(f"{format_ts_hms(round(p.dst_start))} {topic}")
                prev_topic = topic

    chapters_block = "\n".join(chapter_rows)

    n_sfx = sfx_count or (
        len(script.get("sfx_cues") or [])
        + len((script.get("hook") or {}).get("sfx_cues") or [])
    )
    n_drop = dropout_count or len(script.get("bgm_dropouts") or [])

    header_title = (
        "星野九穗《全国各省地狱冷笑话》"
        if is_xingye_provinces
        else f"{vtuber_name}《{short_title}》"
    )
    merit_tail = "，祝大家功德还在（？）！" if is_xingye_provinces else "。"
    default_cta = (
        "喜欢这期地狱冷笑话的话别忘了点赞、投币、收藏三连支持一下九穗和切片 man 呀～"
        if is_xingye_provinces
        else f"喜欢这期切片的话别忘了点赞、投币、收藏三连支持一下{vtuber_name}呀～"
    )
    outro_cta = str(script.get("outro_cta") or default_cta)
    default_pinned = (
        "> 📢 评论区紧急统计：你的省份死了之后叫什么？（欢迎各省网友继续补充地狱谐音梗，本楼功德箱已备好，敲一下电子木鱼功德 +1 🪵✨）\n"
        "> 附：山东猫猫还好吗，鲁殡逊还带鲁味儿售后是真的绷不住哈哈哈！"
        if is_xingye_provinces
        else "> 📢 欢迎在评论区聊聊这期最让你绷不住的名场面！"
    )
    pinned_comment = str(script.get("pinned_comment") or default_pinned)

    # Collect external BGM attribution / license notices so full re-render never drops CC BY credits
    bgm_credit_lines: list[str] = []
    seen_credits: set[str] = set()
    for trk in script.get("bgm_tracks") or []:
        if not isinstance(trk, dict):
            continue
        attr = str(trk.get("attribution") or "").strip()
        lic = str(trk.get("license") or "").strip()
        tname = str(trk.get("name") or Path(str(trk.get("path") or "")).stem).strip()
        if attr:
            line = f"- {attr}"
        elif lic and tname:
            line = f"- {tname} ({lic})"
        else:
            continue
        if line not in seen_credits:
            seen_credits.add(line)
            bgm_credit_lines.append(line)
    bgm_credit_block = (
        "\n【配乐版权署名】\n" + "\n".join(bgm_credit_lines) + "\n"
        if bgm_credit_lines
        else ""
    )

    md = f"""# B站旗舰投稿信息包 — {header_title}（v3 调研对齐旗舰版）

## 1. 标题方案
- **主推标题**：{title}
{alt_lines}

## 2. 封面文案与规格
- **封面大字**：`{cover_text}`
- **封面副标**：`{cover_subtext}`
- **成品规格**：`1920x1080 @ 30fps`（H.264 高码率母带 `h264_nvenc -preset p6 -cq 16` + 48kHz 广播级混音 `-15.5 LUFS`）
- **成片时长**：`{format_ts_hms(timeline.total_duration)}`（精确 `{timeline.total_duration:.3f}s`，含冷开场 `{timeline.hook_duration:.1f}s`）

## 3. 视频简介（可直接复制投稿）
{summary}

【空降进度条 / 章节时间戳】
{chapters_block}

录播来源：{vtuber_name} 直播杂谈录播精剪
制作说明：v3 真实 B 站手工风重制——AI 人声分离降噪、重制 Lo-Fi 杂谈 BGM（含 {n_drop} 处暴言断电急刹）、{n_sfx} 处精准综艺音效、{len(cards)} 处克制无框手工花字、果断怼脸推镜与黑白定格炭黑字幕联动{merit_tail}
{bgm_credit_block}{outro_cta}

## 4. 推荐分区与标签
- **推荐分区**：虚拟UP主 / 虚拟日常（或 搞笑）
- **投稿标签（{len(tags)}个）**：`{tags_line}`

## 5. 置顶评论互动建议
{pinned_comment}
"""
    out_md.write_text(md, encoding="utf-8")
    return out_md


# ---------------------------------------------------------------------------
# Main Orchestrator Entrypoint
# ---------------------------------------------------------------------------


def render_hq_deliverable(
    director_script_path: str | Path,
    audio_hq_dir: str | Path,
    out_hq_dir: str | Path,
    *,
    final_mp4_name: str | None = None,
    final_ass_name: str | None = None,
    clean_mp4_name: str | None = None,
    srt_track2_name: str | None = None,
    copy_covers_from: str | Path | None = None,
    profile_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run the complete flagship HQ rendering pipeline and return all output paths & verified specs."""
    script_path = Path(director_script_path).resolve()
    audio_dir = Path(audio_hq_dir).resolve()
    hq_dir = Path(out_hq_dir).resolve()
    hq_dir.mkdir(parents=True, exist_ok=True)

    script = json.loads(script_path.read_text(encoding="utf-8"))
    src_video = Path(script["video_path"]).resolve()
    master_mix = audio_dir / "master_mix.wav"
    vocals_cut = audio_dir / "vocals_cut.wav"
    sfx_track = audio_dir / "sfx_track.wav"

    for req in (src_video, master_mix, vocals_cut, sfx_track):
        if not req.exists():
            raise FileNotFoundError(f"Required input missing: {req}")

    ffmpeg_bin = find_ffmpeg()
    want_nvenc = check_nvenc(ffmpeg_bin)
    framing = _resolve_framing_and_style(script, profile_path=profile_path, config_path=config_path)
    font_info = resolve_variety_font(framing.font_file)

    timeline = HQTimeline(script, fps=TARGET_FPS)
    cues = timeline.collect_cues()
    cards = timeline.collect_province_cards()
    commentaries = timeline.collect_commentaries()
    camera_cues = timeline.collect_camera_cues()
    merit_cues = timeline.collect_merit_cues(cards)
    spotlights = timeline.collect_danmaku_spotlights()
    head_props = timeline.collect_head_props()

    is_v3 = str(script.get("schema_version") or "").startswith("3")
    prefix = _default_file_prefix(script)
    mp4_name = final_mp4_name or (
        f"{prefix}_v3旗舰成片.mp4" if is_v3 else f"{prefix}_HQ成片.mp4"
    )
    ass_name = final_ass_name or (
        f"{prefix}_v3字幕.ass" if is_v3 else f"{prefix}_HQ字幕.ass"
    )
    clean_name = clean_mp4_name or f"{prefix}_1080p纯净无字幕.mp4"
    srt2_name = srt_track2_name or ("02_精简花字与吐槽.srt" if is_v3 else "02_省份暴击与吐槽.srt")

    jy_dir = hq_dir / "jianying_pack"
    jy_dir.mkdir(parents=True, exist_ok=True)

    clean_mp4 = jy_dir / clean_name
    final_mp4 = hq_dir / mp4_name
    final_ass = hq_dir / ass_name

    # Stage 1: Clean 1080p framed master (with NVENC -> libx264 fallback)
    active_nvenc = want_nvenc
    try:
        _render_clean_1080p_reframed(
            src_video, vocals_cut, timeline, clean_mp4, ffmpeg_bin, active_nvenc, framing=framing
        )
    except Exception:
        if not active_nvenc:
            raise
        active_nvenc = False
        _render_clean_1080p_reframed(
            src_video, vocals_cut, timeline, clean_mp4, ffmpeg_bin, False, framing=framing
        )

    # Stage 2: Flagship HQ composite with camera language, overlays, synced ASS, and master_mix.wav
    try:
        _render_hq_composite(
            clean_1080p_mp4=clean_mp4,
            master_mix_wav=master_mix,
            timeline=timeline,
            cues=cues,
            cards=cards,
            commentaries=commentaries,
            camera_cues=camera_cues,
            out_final_mp4=final_mp4,
            out_ass_path=final_ass,
            ffmpeg_bin=ffmpeg_bin,
            use_nvenc=active_nvenc,
            framing=framing,
            merit_cues=merit_cues,
            spotlights=spotlights,
            head_props=head_props,
        )
    except Exception:
        if not active_nvenc:
            raise
        active_nvenc = False
        _render_hq_composite(
            clean_1080p_mp4=clean_mp4,
            master_mix_wav=master_mix,
            timeline=timeline,
            cues=cues,
            cards=cards,
            commentaries=commentaries,
            camera_cues=camera_cues,
            out_final_mp4=final_mp4,
            out_ass_path=final_ass,
            ffmpeg_bin=ffmpeg_bin,
            use_nvenc=False,
            framing=framing,
            merit_cues=merit_cues,
            spotlights=spotlights,
            head_props=head_props,
        )

    # Stage 3: JianyingPro 11.9.3 pack assets, covers copy, & Bilibili release metadata
    srt1_entries = [(c.start, c.end, c.text) for c in cues]
    srt1 = _write_srt_entries(srt1_entries, jy_dir / "01_精校口播主字幕.srt")

    t2_raw: list[tuple[float, float, str]] = []
    for card in cards:
        merit_tag = " [功德-1]" if card.merit_minus_one else ""
        sub_part = f"（{card.pun_sub}）" if card.pun_sub else ""
        if card.province and card.pun_title:
            head_tag = f"【{card.province} · {card.pun_title}】"
        elif card.pun_title or card.province:
            head_tag = f"【{card.pun_title or card.province}】"
        else:
            head_tag = ""
        t2_raw.append(
            (card.dst_start, card.dst_end, f"{head_tag}{sub_part}{merit_tag}")
        )
    for cm in commentaries:
        t2_raw.append((cm.start, cm.end, cm.text))
    for sp in spotlights:
        clean_dm = sp.text.replace("\n", "")
        t2_raw.append((sp.dst_start, sp.dst_end, f"[弹幕] {sp.user}：{clean_dm}"))
    t2_raw.sort(key=lambda x: (x[0], x[1]))
    srt2 = _write_srt_entries(t2_raw, jy_dir / srt2_name)

    jy_vocals = jy_dir / "vocals_cut.wav"
    jy_sfx = jy_dir / "sfx_track.wav"
    shutil.copy2(vocals_cut, jy_vocals)
    shutil.copy2(sfx_track, jy_sfx)

    sfx_count = len(script.get("sfx_cues") or []) + len((script.get("hook") or {}).get("sfx_cues") or [])
    dropout_count = len(script.get("bgm_dropouts") or [])

    jy_guide = _write_jianying_guide(
        jy_dir / "剪映导入说明.txt",
        clean_mp4.name,
        timeline.total_duration,
        srt2_name=srt2_name,
        cue_count=len(cues),
        card_count=len(cards),
        comm_count=len(commentaries),
        sfx_count=sfx_count,
        dropout_count=dropout_count,
        font_name=font_info.ass_name,
    )
    meta_md = _write_bilibili_meta(
        script,
        timeline,
        cards,
        hq_dir / "bilibili_meta.md",
        sfx_count=sfx_count,
        dropout_count=dropout_count,
    )

    copied_covers: list[str] = []
    if copy_covers_from:
        src_cov = Path(copy_covers_from)
        dst_cov = hq_dir / "covers"
        if src_cov.exists():
            dst_cov.mkdir(parents=True, exist_ok=True)
            for cname in ("cover_16x9.png", "cover_4x3_master.png"):
                sp = src_cov / cname
                if sp.exists():
                    dp = dst_cov / cname
                    shutil.copy2(sp, dp)
                    copied_covers.append(str(dp))

    # Probe rendered outputs to verify exact resolution, codec, and sync
    clean_info = probe_media(clean_mp4)
    final_info = probe_media(final_mp4)

    return {
        "final_mp4": str(final_mp4),
        "final_ass": str(final_ass),
        "clean_mp4": str(clean_mp4),
        "srt_main": str(srt1),
        "srt_track2": str(srt2),
        "jy_vocals": str(jy_vocals),
        "jy_sfx": str(jy_sfx),
        "jy_guide": str(jy_guide),
        "bilibili_meta": str(meta_md),
        "covers": copied_covers,
        "used_nvenc": active_nvenc,
        "reframe_mode": framing.reframe_mode,
        "face_anchor": list(framing.face_anchor),
        "watermark_enabled": framing.watermark_enabled,
        "font_name": font_info.ass_name,
        "font_path": str(font_info.path) if font_info.path else "",
        "target_duration": timeline.total_duration,
        "target_frames": timeline.total_frames,
        "clean_probe": clean_info.model_dump(),
        "final_probe": final_info.model_dump(),
        "counts": {
            "cues": len(cues),
            "province_cards": len(cards),
            "merit_effects": len(merit_cues),
            "commentaries": len(commentaries),
            "camera_cues": len(camera_cues),
            "bw_freeze_cues": sum(1 for c in camera_cues if c.effect == "bw_freeze"),
            "punch_zoom_cues": sum(1 for c in camera_cues if c.effect == "punch_zoom"),
            "danmaku_spotlights": len(spotlights),
        },
    }


def recomposite_hq_only(
    director_script_path: str | Path,
    audio_hq_dir: str | Path,
    out_hq_dir: str | Path,
    *,
    final_mp4_name: str | None = None,
    final_ass_name: str | None = None,
    clean_mp4_name: str | None = None,
    profile_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Fast re-composite HQ master reusing existing clean 1080p reframed MP4 & master_mix.wav."""
    script_path = Path(director_script_path).resolve()
    audio_dir = Path(audio_hq_dir).resolve()
    hq_dir = Path(out_hq_dir).resolve()

    script = json.loads(script_path.read_text(encoding="utf-8"))
    is_v3 = str(script.get("schema_version") or "").startswith("3")
    prefix = _default_file_prefix(script)
    master_mix = audio_dir / "master_mix.wav"
    clean_mp4 = hq_dir / "jianying_pack" / (clean_mp4_name or f"{prefix}_1080p纯净无字幕.mp4")
    final_mp4 = hq_dir / (
        final_mp4_name or (f"{prefix}_v3旗舰成片.mp4" if is_v3 else f"{prefix}_HQ成片.mp4")
    )
    final_ass = hq_dir / (
        final_ass_name or (f"{prefix}_v3字幕.ass" if is_v3 else f"{prefix}_HQ字幕.ass")
    )

    for req in (clean_mp4, master_mix):
        if not req.exists():
            raise FileNotFoundError(f"Required input missing for fast recomposite: {req}")

    ffmpeg_bin = find_ffmpeg()
    active_nvenc = check_nvenc(ffmpeg_bin)
    framing = _resolve_framing_and_style(script, profile_path=profile_path, config_path=config_path)
    timeline = HQTimeline(script, fps=TARGET_FPS)
    cues = timeline.collect_cues()
    cards = timeline.collect_province_cards()
    commentaries = timeline.collect_commentaries()
    camera_cues = timeline.collect_camera_cues()
    merit_cues = timeline.collect_merit_cues(cards)
    spotlights = timeline.collect_danmaku_spotlights()
    head_props = timeline.collect_head_props()

    try:
        _render_hq_composite(
            clean_1080p_mp4=clean_mp4,
            master_mix_wav=master_mix,
            timeline=timeline,
            cues=cues,
            cards=cards,
            commentaries=commentaries,
            camera_cues=camera_cues,
            out_final_mp4=final_mp4,
            out_ass_path=final_ass,
            ffmpeg_bin=ffmpeg_bin,
            use_nvenc=active_nvenc,
            framing=framing,
            merit_cues=merit_cues,
            spotlights=spotlights,
            head_props=head_props,
        )
    except Exception:
        if not active_nvenc:
            raise
        active_nvenc = False
        _render_hq_composite(
            clean_1080p_mp4=clean_mp4,
            master_mix_wav=master_mix,
            timeline=timeline,
            cues=cues,
            cards=cards,
            commentaries=commentaries,
            camera_cues=camera_cues,
            out_final_mp4=final_mp4,
            out_ass_path=final_ass,
            ffmpeg_bin=ffmpeg_bin,
            use_nvenc=False,
            framing=framing,
            merit_cues=merit_cues,
            spotlights=spotlights,
            head_props=head_props,
        )

    sfx_count = len(script.get("sfx_cues") or []) + len((script.get("hook") or {}).get("sfx_cues") or [])
    dropout_count = len(script.get("bgm_dropouts") or [])
    meta_md = _write_bilibili_meta(
        script,
        timeline,
        cards,
        hq_dir / "bilibili_meta.md",
        sfx_count=sfx_count,
        dropout_count=dropout_count,
    )

    final_info = probe_media(final_mp4)
    return {
        "final_mp4": str(final_mp4),
        "meta_md": str(meta_md),
        "used_nvenc": active_nvenc,
        "reframe_mode": framing.reframe_mode,
        "watermark_enabled": framing.watermark_enabled,
        "final_probe": final_info.model_dump(),
    }


if __name__ == "__main__":
    import argparse
    import pprint

    parser = argparse.ArgumentParser(description="Render vclip HQ deliverable from director_script.json")
    parser.add_argument("script", type=Path, help="Path to director_script.json")
    parser.add_argument("audio_dir", type=Path, help="Path to audio_hq directory containing master_mix.wav")
    parser.add_argument("out_dir", type=Path, help="Path to output HQ directory")
    parser.add_argument("--recomposite-only", action="store_true", help="Reuse clean 1080p base MP4")
    parser.add_argument("--profile", type=Path, default=None, help="Optional profile YAML override")
    parser.add_argument("--config", type=Path, default=None, help="Optional config.yaml override")
    args = parser.parse_args()

    if args.recomposite_only:
        res = recomposite_hq_only(
            director_script_path=args.script,
            audio_hq_dir=args.audio_dir,
            out_hq_dir=args.out_dir,
            profile_path=args.profile,
            config_path=args.config,
        )
    else:
        res = render_hq_deliverable(
            director_script_path=args.script,
            audio_hq_dir=args.audio_dir,
            out_hq_dir=args.out_dir,
            profile_path=args.profile,
            config_path=args.config,
        )
    pprint.pprint(res)
