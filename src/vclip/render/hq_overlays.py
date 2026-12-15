"""Authentic Bilibili human-editor variety typography & ASS subtitle generators for HQ VTuber clips.

Aligned with 170-video real Bilibili high-like clip benchmark (v3):
- Priority rounded/modern CJK variety fonts (HarmonyOS Sans SC Black / Alibaba PuHuiTi 3.0 /
  MiSans Heavy / Source Han Sans CN Heavy / Microsoft YaHei Bold fallback) with guaranteed libass
  loading (zero SimSun fallback).
- Seamless studio reframe feather mask & optional dark-purple cinematic scrim (RGBA PNG)
- Optional frameless ultra-subtle creator watermark (disabled by default per v3 spec)
- Frameless tilted cold-open variety stamp ("高能预告") with hand-brushed underline
- Frameless double-stroked tilted Bilibili kinetic typography for punchlines
  (colloquial sub-notes, zero encyclopedia prefixes, zero cards/boxes/badges)
- Frameless golden floating "功德 -1" with minimalist wooden-fish doodle
- 1080p ASS subtitle generator:
  - `Main` (70px / 6.5% height, Outline=5.8, MarginV=54)
  - `MainLift` (70px, MarginV=116 dynamic lift for bottom UI bar avoidance)
  - `MainBW` (70px pure white + charcoal-black stroke `&H001A1A1A` synced with `bw_freeze`)
  - `MainRage` (76px emotional burst style with crimson stroke)
  - `HookSub` & top/inline bracketed commentary styles
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from vclip.utils.text import format_ts_ass


@dataclass(frozen=True)
class ResolvedFont:
    """Resolved font file + matching libass style metadata."""

    path: Path | None
    ass_name: str
    ass_bold: int = -1


def _font_search_dirs() -> list[Path]:
    dirs: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    dirs.append(Path(r"C:\Windows\Fonts"))
    return [d for d in dirs if d.exists()]


# Priority order verified against both PIL and libass (DirectWrite + fontsdir) for full CJK coverage:
# Tuple of (filename, ass_font_name, ass_bold_flag)
_VARIETY_FONT_SPECS: tuple[tuple[str, str, int], ...] = (
    ("HarmonyOS_Sans_SC_Black.ttf", "HarmonyOS Sans SC Black", 0),
    ("AlibabaPuHuiTi-3-95-ExtraBold.ttf", "Alibaba PuHuiTi 3.0 95 ExtraBold", 0),
    ("MiSans-Heavy.ttf", "MiSans Heavy", 0),
    ("SourceHanSansCN-Heavy.otf", "Source Han Sans CN Heavy", 0),
    ("SourceHanSansSC-Heavy.otf", "Source Han Sans SC Heavy", 0),
    ("HarmonyOS_Sans_SC_Bold.ttf", "HarmonyOS Sans SC Bold", 0),
    ("MiSans-Bold.ttf", "MiSans Bold", 0),
    ("msyhbd.ttc", "Microsoft YaHei", -1),
    ("msyh.ttc", "Microsoft YaHei", -1),
    ("simhei.ttf", "SimHei", -1),
)

_EXTRA_FONT_SPECS: dict[str, tuple[str, int]] = {
    "lxgwmarkergothic-regular.ttf": ("LXGW Marker Gothic", 0),
    "zcoolkuaile-regular.ttf": ("ZCOOL KuaiLe", 0),
    "smileysans-oblique.otf": ("Smiley Sans", 0),
    "smileysans-oblique.ttf": ("Smiley Sans", 0),
    "lxgwwenkai-medium.ttf": ("LXGW WenKai Medium", 0),
    "仓耳渔阳体-w05.ttf": ("TsangerYuYangT W05", 0),
    "仓耳渔阳体-w04.ttf": ("TsangerYuYangT W04", 0),
    "仓耳渔阳体-w03.ttf": ("TsangerYuYangT W03", 0),
}

_CACHED_VARIETY_FONT: ResolvedFont | None = None


def resolve_variety_font(preferred_file: str | Path | None = None) -> ResolvedFont:
    """Resolve the best installed rounded/modern bold CJK variety font for PIL & libass."""
    global _CACHED_VARIETY_FONT
    if preferred_file:
        raw_pref = Path(preferred_file)
        candidates: list[Path] = []
        if raw_pref.exists():
            candidates.append(raw_pref)
        else:
            pref_name = raw_pref.name
            for d in _font_search_dirs():
                cand = d / pref_name
                if cand.exists():
                    candidates.append(cand)
        if candidates:
            p = candidates[0]
            lname = p.name.lower()
            for fname, ass_name, bold_flag in _VARIETY_FONT_SPECS:
                if lname == fname.lower():
                    return ResolvedFont(path=p, ass_name=ass_name, ass_bold=bold_flag)
            if lname in _EXTRA_FONT_SPECS:
                ass_name, bold_flag = _EXTRA_FONT_SPECS[lname]
                return ResolvedFont(path=p, ass_name=ass_name, ass_bold=bold_flag)
            try:
                fam, sty = ImageFont.truetype(str(p), 32).getname()
                if fam and "?" not in fam:
                    if sty and re.fullmatch(r"W0[1-9]", sty.strip()) and sty.strip() not in fam:
                        return ResolvedFont(path=p, ass_name=f"{fam} {sty.strip()}", ass_bold=0)
                    return ResolvedFont(path=p, ass_name=fam, ass_bold=0)
            except Exception:
                pass
            return ResolvedFont(path=p, ass_name="Microsoft YaHei", ass_bold=-1)

    if _CACHED_VARIETY_FONT is not None:
        return _CACHED_VARIETY_FONT

    search_dirs = _font_search_dirs()
    for fname, ass_name, bold_flag in _VARIETY_FONT_SPECS:
        for d in search_dirs:
            candidate = d / fname
            if candidate.exists():
                _CACHED_VARIETY_FONT = ResolvedFont(path=candidate, ass_name=ass_name, ass_bold=bold_flag)
                return _CACHED_VARIETY_FONT

    _CACHED_VARIETY_FONT = ResolvedFont(path=None, ass_name="Microsoft YaHei", ass_bold=-1)
    return _CACHED_VARIETY_FONT


def _load_font(
    size: int,
    index: int = 0,
    font_path: str | Path | None = None,
) -> ImageFont.FreeTypeFont:
    if font_path:
        fp = Path(font_path)
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size, index=index)
            except Exception:
                pass
    resolved = resolve_variety_font()
    if resolved.path is not None and resolved.path.exists():
        try:
            return ImageFont.truetype(str(resolved.path), size=size, index=index)
        except Exception:
            pass
    for d in _font_search_dirs():
        for fname, _, _ in _VARIETY_FONT_SPECS:
            p = d / fname
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size=size, index=index)
                except Exception:
                    continue
    return ImageFont.load_default()


def _text_bbox_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    stroke_width: int = 0,
) -> tuple[int, int, int, int]:
    """Return (x0, y0, width, height) for exact baseline-aligned placement."""
    if not text:
        return (0, 0, 0, 0)
    b = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return (b[0], b[1], b[2] - b[0], b[3] - b[1])


def _draw_double_stroke_text(
    canvas: Image.Image,
    pos: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill_top: tuple[int, int, int],
    fill_bot: tuple[int, int, int],
    outer_stroke_color: tuple[int, int, int, int],
    outer_stroke_w: int,
    inner_stroke_color: tuple[int, int, int, int] | None = None,
    inner_stroke_w: int = 0,
    shadow_offset: tuple[int, int] = (4, 6),
    shadow_color: tuple[int, int, int, int] = (20, 6, 36, 175),
    shadow_blur: int = 6,
) -> None:
    """Draw Bilibili human-clipper style double-stroked gradient text directly on transparent RGBA canvas."""
    if not text:
        return
    cw, ch = canvas.size
    x, y = pos

    # 1. Soft drop shadow behind outer stroke
    if shadow_blur > 0 or shadow_offset != (0, 0):
        sh = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        sd.text(
            (x + shadow_offset[0], y + shadow_offset[1]),
            text,
            font=font,
            fill=shadow_color,
            stroke_width=outer_stroke_w,
            stroke_fill=shadow_color,
        )
        if shadow_blur > 0:
            sh = sh.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
        canvas.alpha_composite(sh)

    # 2. Outer thick stroke (dark violet / deep plum)
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (x, y),
        text,
        font=font,
        fill=outer_stroke_color,
        stroke_width=outer_stroke_w,
        stroke_fill=outer_stroke_color,
    )

    # 3. Optional crisp inner bright stroke (classic B站贴纸花字质感)
    if inner_stroke_color is not None and inner_stroke_w > 0:
        draw.text(
            (x, y),
            text,
            font=font,
            fill=inner_stroke_color,
            stroke_width=inner_stroke_w,
            stroke_fill=inner_stroke_color,
        )

    # 4. Crisp vertical gradient fill clipped strictly to glyph alpha
    glyph_mask = Image.new("L", (cw, ch), 0)
    md = ImageDraw.Draw(glyph_mask)
    md.text((x, y), text, font=font, fill=255)
    bbox = glyph_mask.getbbox()
    if not bbox:
        return

    bx0, by0, bx1, by1 = bbox
    bh = max(1, by1 - by0)
    bw = max(1, bx1 - bx0)
    ys = np.linspace(0.0, 1.0, bh, dtype=np.float32)[:, None]
    grad = np.zeros((bh, bw, 4), dtype=np.uint8)
    grad[:, :, 0] = (fill_top[0] + (fill_bot[0] - fill_top[0]) * ys).clip(0, 255).astype(np.uint8)
    grad[:, :, 1] = (fill_top[1] + (fill_bot[1] - fill_top[1]) * ys).clip(0, 255).astype(np.uint8)
    grad[:, :, 2] = (fill_top[2] + (fill_bot[2] - fill_top[2]) * ys).clip(0, 255).astype(np.uint8)
    grad[:, :, 3] = np.array(glyph_mask.crop(bbox), dtype=np.uint8)
    canvas.alpha_composite(Image.fromarray(grad, mode="RGBA"), dest=(bx0, by0))


def _colloquialize_pun_sub(pun_sub: str, pun_title: str = "") -> str:
    """Strip stiff encyclopedia prefixes ('简称X · ', '谐音：') into snappy human-clipper notes."""
    s = (pun_sub or "").strip()
    if not s:
        return ""
    # Strip "简称X · " or "简称X·"
    s = re.sub(r"^简称[\u4e00-\u9fff]{1,2}\s*[·•、:：\-]\s*", "", s)
    # Handle "尸臭了 · 谐音卤味儿" -> "卤味儿"
    if "·" in s and "谐音" in s:
        parts = [p.strip() for p in s.split("·") if p.strip()]
        for p in parts:
            if "谐音" in p:
                s = p
                break
    # Strip leading "谐音：" / "谐音"
    s = re.sub(r"^谐音[：:\s]*", "", s)
    # Strip stiff "字面意义的"
    s = re.sub(r"^字面意义的", "字面", s)
    # Tighten a few wordy phrases
    replacements = {
        "江浙沪联动买一送一": "江浙沪买一送一",
        "危险发言高能预警": "高能预警",
    }
    s = replacements.get(s, s).strip()
    if s == pun_title.strip():
        return ""
    return s


# ---------------------------------------------------------------------------
# 1. Reframe Feather Mask & Bottom Dark-Purple Cinematic Scrim
# ---------------------------------------------------------------------------


def generate_reframe_mask(
    out_path: str | Path,
    fg_w: int = 1688,
    fg_h: int = 1080,
    feather_l: int = 86,
    feather_r: int = 126,
) -> Path:
    """Create horizontal cosine-feathered grayscale alpha mask for seamless studio bokeh wings."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    m = np.ones(fg_w, dtype=np.float32)
    if feather_l > 0:
        m[:feather_l] = 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, feather_l)))
    if feather_r > 0:
        m[-feather_r:] = 0.5 * (1.0 - np.cos(np.pi * np.linspace(1.0, 0.0, feather_r)))
    arr = (np.tile(m, (fg_h, 1)) * 255.0).clip(0, 255).astype(np.uint8)
    Image.fromarray(arr, mode="L").save(out)
    return out


def generate_cinematic_scrim(
    out_path: str | Path,
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """Create sleek bottom deep-plum cinematic gradient bar + subtle top vignette (1920x1080 RGBA)."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    scrim = np.zeros((height, width, 4), dtype=np.uint8)

    y_bot_start = int(height * 0.718)
    y_bot = np.arange(y_bot_start, height, dtype=np.float32)
    t_bot = (y_bot - y_bot_start) / max(1.0, float(height - y_bot_start))
    alpha_bot = np.clip(250.0 * (t_bot**1.42), 0, 250).astype(np.uint8)
    scrim[y_bot_start:height, :, 0] = 17
    scrim[y_bot_start:height, :, 1] = 10
    scrim[y_bot_start:height, :, 2] = 32
    scrim[y_bot_start:height, :, 3] = alpha_bot[:, None]

    y_top_end = int(height * 0.095)
    y_top = np.arange(0, y_top_end, dtype=np.float32)
    t_top = 1.0 - (y_top / max(1.0, float(y_top_end)))
    alpha_top = np.clip(95.0 * (t_top**1.65), 0, 95).astype(np.uint8)
    scrim[0:y_top_end, :, 0] = 15
    scrim[0:y_top_end, :, 1] = 9
    scrim[0:y_top_end, :, 2] = 28
    scrim[0:y_top_end, :, 3] = alpha_top[:, None]

    Image.fromarray(scrim, mode="RGBA").save(out)
    return out


def generate_left_spotlight_mask(
    out_path: str | Path,
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """Create a seamless cosine-feathered grayscale mask covering the left live-chat column."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    xs = np.arange(width, dtype=np.float32)
    wx = np.zeros(width, dtype=np.float32)
    wx[xs <= 430.0] = 1.0
    x_fade = (xs > 430.0) & (xs < 545.0)
    wx[x_fade] = 0.5 * (1.0 + np.cos(np.pi * (xs[x_fade] - 430.0) / 115.0))

    ys = np.arange(height, dtype=np.float32)
    wy = np.zeros(height, dtype=np.float32)
    y_in = (ys > 125.0) & (ys < 185.0)
    wy[y_in] = 0.5 * (1.0 - np.cos(np.pi * (ys[y_in] - 125.0) / 60.0))
    wy[(ys >= 185.0) & (ys <= 775.0)] = 1.0
    y_out = (ys > 775.0) & (ys < 825.0)
    wy[y_out] = 0.5 * (1.0 + np.cos(np.pi * (ys[y_out] - 775.0) / 50.0))

    mask = (wy[:, None] * wx[None, :] * 248.0).clip(0, 255).astype(np.uint8)
    Image.fromarray(mask, mode="L").save(out)
    return out


def generate_soft_bottom_vignette(
    out_path: str | Path,
    width: int = 1920,
    height: int = 1080,
    max_alpha: int = 92,
) -> Path:
    """Create a subtle warm bottom gradient vignette (y=84.5%..100%) for clean MarginV=40 subtitles."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    vig = np.zeros((height, width, 4), dtype=np.uint8)
    y_start = int(height * 0.845)
    ys = np.arange(y_start, height, dtype=np.float32)
    t = (ys - y_start) / max(1.0, float(height - y_start))
    alpha = np.clip(float(max_alpha) * (t**1.5), 0, 255).astype(np.uint8)
    vig[y_start:height, :, 0] = 18
    vig[y_start:height, :, 1] = 10
    vig[y_start:height, :, 2] = 24
    vig[y_start:height, :, 3] = alpha[:, None]

    Image.fromarray(vig, mode="RGBA").save(out)
    return out


def render_head_prop_sticker(
    out_path: str | Path,
    prop_type: str = "question",
    size: int = 118,
    font_path: str | Path | None = None,
) -> Path:
    """Render minimalist frameless hand-drawn comic head sticker ('question' or 'anger')."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    sz = max(64, int(size))
    cw = sz * S + 44 * S
    ch = sz * S + 44 * S
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    kind = (prop_type or "question").strip().lower()

    if kind == "anger":
        # Classic 4-arc anime cross anger mark (`💢`) with crisp white sticker edge
        sh = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        cx, cy = cw // 2, ch // 2
        r_arm = int(sz * 0.25 * S)
        gap = int(sz * 0.13 * S)
        box_span = int(sz * 0.30 * S)

        def _draw_arcs(d: ImageDraw.ImageDraw, col: tuple[int, int, int, int], w: int, off: tuple[int, int] = (0, 0)) -> None:
            ox, oy = cx + off[0], cy + off[1]
            # 4 rounded corner arcs facing inward
            arcs = [
                ([ox - gap - box_span, oy - gap - box_span, ox - gap, oy - gap], 0, 90),
                ([ox + gap, oy - gap - box_span, ox + gap + box_span, oy - gap], 90, 180),
                ([ox + gap, oy + gap, ox + gap + box_span, oy + gap + box_span], 180, 270),
                ([ox - gap - box_span, oy + gap, ox - gap, oy + gap + box_span], 270, 360),
            ]
            for bbox, st, en in arcs:
                d.arc(bbox, start=st, end=en, fill=col, width=w)

        _draw_arcs(sd, (26, 6, 18, 170), w=int(18 * S), off=(3 * S, 5 * S))
        sh = sh.filter(ImageFilter.GaussianBlur(radius=4 * S))
        canvas.alpha_composite(sh)

        draw = ImageDraw.Draw(canvas)
        _draw_arcs(draw, (88, 18, 32, 245), w=int(19 * S))
        _draw_arcs(draw, (255, 250, 248, 255), w=int(14 * S))
        _draw_arcs(draw, (255, 92, 108, 255), w=int(8 * S))
        tilted = canvas.rotate(6.0, resample=Image.Resampling.BICUBIC, expand=True)
    else:
        # Cute hand-drawn tilted `?` sticker
        f_q = _load_font(int(sz * 0.92) * S, font_path=font_path)
        tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
        x0, y0, qw, qh = _text_bbox_size(ImageDraw.Draw(tmp), "？", f_q, stroke_width=10 * S)
        px = (cw - qw) // 2 - x0
        py = (ch - qh) // 2 - y0
        _draw_double_stroke_text(
            canvas=canvas,
            pos=(px, py),
            text="？",
            font=f_q,
            fill_top=(255, 242, 152),
            fill_bot=(255, 214, 72),
            outer_stroke_color=(68, 28, 48, 255),
            outer_stroke_w=10 * S,
            inner_stroke_color=(255, 252, 248, 255),
            inner_stroke_w=4 * S,
            shadow_offset=(3 * S, 5 * S),
            shadow_color=(20, 6, 28, 175),
            shadow_blur=4 * S,
        )
        tilted = canvas.rotate(-8.0, resample=Image.Resampling.BICUBIC, expand=True)

    bbox = tilted.getbbox()
    if bbox:
        pad_c = 6 * S
        tilted = tilted.crop((
            max(0, bbox[0] - pad_c),
            max(0, bbox[1] - pad_c),
            min(tilted.width, bbox[2] + pad_c),
            min(tilted.height, bbox[3] + pad_c),
        ))
    final = tilted.resize((max(2, tilted.width // S), max(2, tilted.height // S)), Image.Resampling.LANCZOS)
    final.save(out)
    return out


# ---------------------------------------------------------------------------
# 2. Frameless Subtle Creator Watermark (Top-Right, Zero Box/Pill)
# ---------------------------------------------------------------------------


def render_brand_badge(
    out_path: str | Path,
    vtuber_name: str = "主播",
    series_tag: str = "",
) -> Path:
    """Render ultra-subtle, frameless, <=25% opacity top-right creator watermark (only when enabled)."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    label = (vtuber_name or "主播").strip()
    font = _load_font(22 * S)
    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    _, _, tw, th = _text_bbox_size(ImageDraw.Draw(tmp), label, font, stroke_width=2 * S)

    pad = 12 * S
    cw = tw + pad * 2
    ch = th + pad * 2
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    # Whisper-light frameless watermark (<=25% opacity per 170-video human-editor spec)
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (pad, pad),
        label,
        font=font,
        fill=(255, 248, 255, 62),
        stroke_width=1 * S,
        stroke_fill=(32, 14, 48, 48),
    )

    final = canvas.resize((cw // S, ch // S), Image.Resampling.LANCZOS)
    final.save(out)
    return out


# ---------------------------------------------------------------------------
# 3. Frameless Hand-Cut Cold Open Variety Stamp (Top-Left, Zero UI Card)
# ---------------------------------------------------------------------------


def render_hook_packaging(
    out_path: str | Path,
    label: str = "高能预告",
    title_strip: str = "各省地狱冷笑话",
    font_path: str | Path | None = None,
) -> Path:
    """Render frameless hand-cut Bilibili variety hook stamp with slanted brush accent."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    label = (label or "高能预告").strip().lstrip("▶► ").strip()
    sub = (title_strip or "").strip()
    # Keep cold-open sub-tag ultra-short & punchy (no clunky long banner!)
    if "·" in sub:
        sub = sub.split("·", 1)[0].strip()

    f_main = _load_font(44 * S, font_path=font_path)
    f_sub = _load_font(24 * S, font_path=font_path)
    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    _, _, mw, mh = _text_bbox_size(td, label, f_main, stroke_width=8 * S)
    _, _, sw, sh = _text_bbox_size(td, sub, f_sub, stroke_width=4 * S) if sub else (0, 0, 0, 0)

    pad_x = 42 * S
    pad_y = 32 * S
    brush_h = 10 * S
    gap = 12 * S
    cw = max(mw, sw) + pad_x * 2
    ch = mh + brush_h + (gap + sh if sub else 0) + pad_y * 2

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    # Organic hand-drawn slanted highlighter brush stroke beneath main title (NOT a box!)
    brush_y0 = pad_y + mh - 6 * S
    brush_x0 = pad_x - 6 * S
    brush_x1 = pad_x + mw + 10 * S
    brush_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    bd = ImageDraw.Draw(brush_layer)
    # Tapered parallelogram brushstroke in vibrant violet-magenta
    pts = [
        (brush_x0 + 6 * S, brush_y0),
        (brush_x1, brush_y0 - 4 * S),
        (brush_x1 - 8 * S, brush_y0 + brush_h + 2 * S),
        (brush_x0, brush_y0 + brush_h + 5 * S),
    ]
    bd.polygon(pts, fill=(198, 62, 168, 205))
    brush_layer = brush_layer.filter(ImageFilter.GaussianBlur(radius=1.2 * S))
    canvas.alpha_composite(brush_layer)

    # Double-stroked golden-cream hero "高能预告"
    _draw_double_stroke_text(
        canvas=canvas,
        pos=(pad_x, pad_y),
        text=label,
        font=f_main,
        fill_top=(255, 250, 198),
        fill_bot=(255, 214, 52),
        outer_stroke_color=(56, 14, 78, 255),
        outer_stroke_w=8 * S,
        inner_stroke_color=(255, 250, 255, 255),
        inner_stroke_w=3 * S,
        shadow_offset=(4 * S, 6 * S),
        shadow_color=(18, 4, 34, 175),
        shadow_blur=5 * S,
    )

    # Clean frameless colloquial subtext right underneath
    if sub:
        _draw_double_stroke_text(
            canvas=canvas,
            pos=(pad_x + 4 * S, pad_y + mh + gap + 2 * S),
            text=sub,
            font=f_sub,
            fill_top=(255, 246, 255),
            fill_bot=(255, 214, 240),
            outer_stroke_color=(50, 14, 70, 245),
            outer_stroke_w=4 * S,
            shadow_offset=(2 * S, 4 * S),
            shadow_color=(16, 4, 30, 150),
            shadow_blur=3 * S,
        )

    # Playful -3.2 deg human-editor tilt
    tilted = canvas.rotate(3.2, resample=Image.Resampling.BICUBIC, expand=True)
    bbox = tilted.getbbox()
    if bbox:
        pad_c = 8 * S
        tilted = tilted.crop((
            max(0, bbox[0] - pad_c),
            max(0, bbox[1] - pad_c),
            min(tilted.width, bbox[2] + pad_c),
            min(tilted.height, bbox[3] + pad_c),
        ))
    final = tilted.resize((max(2, tilted.width // S), max(2, tilted.height // S)), Image.Resampling.LANCZOS)
    final.save(out)
    return out


# ---------------------------------------------------------------------------
# 4. Frameless Bilibili Hand-Cut Variety Typography for Province Punchlines
# ---------------------------------------------------------------------------


def render_province_card(
    out_path: str | Path,
    province: str,
    pun_title: str,
    pun_sub: str = "",
    merit_minus_one: bool = False,
    tilt_deg: float = 3.6,
    font_path: str | Path | None = None,
) -> Path:
    """Render frameless tilted B站真人手工综艺花字 (zero rectangle card, zero borders, zero UI badges)."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    prov = (province or "").strip().replace("（售后）", "·售后")
    pun_title = (pun_title or "").strip()
    sub = _colloquialize_pun_sub(pun_sub, pun_title)

    f_prov = _load_font(33 * S, font_path=font_path)
    f_sub = _load_font(29 * S, font_path=font_path)

    # Auto-size hero pun title big & punchy (60~78px) while fitting cleanly in left safe zone (~380px)
    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    max_hero_w = 375 * S
    hero_fs = 78 if len(pun_title) <= 2 else (70 if len(pun_title) == 3 else 60)
    while hero_fs >= 42:
        f_hero = _load_font(hero_fs * S, font_path=font_path)
        _, _, hw, hh = _text_bbox_size(td, pun_title, f_hero, stroke_width=10 * S)
        if hw <= max_hero_w:
            break
        hero_fs -= 4
    f_hero = _load_font(hero_fs * S, font_path=font_path)

    _, _, pw, ph = _text_bbox_size(td, prov, f_prov, stroke_width=5 * S) if prov else (0, 0, 0, 0)
    _, _, hw, hh = _text_bbox_size(td, pun_title, f_hero, stroke_width=10 * S)
    sub_display = f"({sub})" if sub else ""
    _, _, sw, sh = _text_bbox_size(td, sub_display, f_sub, stroke_width=5 * S) if sub_display else (0, 0, 0, 0)

    pad_x = 46 * S
    pad_y = 38 * S
    gap_top = 8 * S
    gap_bot = 10 * S

    content_w = max(pw, hw, sw)
    cw = content_w + pad_x * 2
    ch = (
        pad_y
        + (ph + gap_top if prov else 0)
        + hh
        + (gap_bot + sh if sub_display else 0)
        + pad_y
    )

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    cur_y = pad_y

    # 1. Top small province name (sakura-pink -> soft lilac cream, frameless bold stroke)
    if prov:
        _draw_double_stroke_text(
            canvas=canvas,
            pos=(pad_x + 4 * S, cur_y),
            text=prov,
            font=f_prov,
            fill_top=(255, 224, 244),
            fill_bot=(255, 146, 206),
            outer_stroke_color=(56, 14, 78, 255),
            outer_stroke_w=6 * S,
            inner_stroke_color=(255, 248, 255, 245),
            inner_stroke_w=2 * S,
            shadow_offset=(3 * S, 4 * S),
            shadow_color=(20, 5, 36, 165),
            shadow_blur=4 * S,
        )
        cur_y += ph + gap_top

    # 2. Hero pun title (vivid butter-cream -> sunshine gold, chunky double-layer B站 sticker outline!)
    if merit_minus_one:
        hero_top, hero_bot = (255, 252, 186), (255, 212, 34)
    else:
        hero_top, hero_bot = (255, 252, 240), (255, 224, 118)

    _draw_double_stroke_text(
        canvas=canvas,
        pos=(pad_x, cur_y),
        text=pun_title,
        font=f_hero,
        fill_top=hero_top,
        fill_bot=hero_bot,
        outer_stroke_color=(52, 12, 74, 255),
        outer_stroke_w=11 * S,
        inner_stroke_color=(255, 252, 255, 255),
        inner_stroke_w=4 * S,
        shadow_offset=(5 * S, 8 * S),
        shadow_color=(18, 4, 34, 195),
        shadow_blur=7 * S,
    )
    cur_y += hh + gap_bot

    # 3. Ultra-concise colloquial explanation (frameless crisp cream-white + deep violet stroke)
    if sub_display:
        _draw_double_stroke_text(
            canvas=canvas,
            pos=(pad_x + 6 * S, cur_y),
            text=sub_display,
            font=f_sub,
            fill_top=(255, 252, 255),
            fill_bot=(236, 224, 255),
            outer_stroke_color=(48, 12, 68, 250),
            outer_stroke_w=5 * S,
            shadow_offset=(2 * S, 4 * S),
            shadow_color=(16, 4, 30, 165),
            shadow_blur=4 * S,
        )

    # Playful human-editor tilt constrained strictly within [-4.0°, +4.0°]
    clamped_tilt = max(-4.0, min(4.0, float(tilt_deg)))
    tilted = canvas.rotate(clamped_tilt, resample=Image.Resampling.BICUBIC, expand=True)
    bbox = tilted.getbbox()
    if bbox:
        pad_c = 10 * S
        tilted = tilted.crop((
            max(0, bbox[0] - pad_c),
            max(0, bbox[1] - pad_c),
            min(tilted.width, bbox[2] + pad_c),
            min(tilted.height, bbox[3] + pad_c),
        ))

    final = tilted.resize((max(2, tilted.width // S), max(2, tilted.height // S)), Image.Resampling.LANCZOS)
    final.save(out)
    return out


# ---------------------------------------------------------------------------
# 5. Frameless Floating "功德 -1" (Zero Pill Box, Pure Handmade Variety Text)
# ---------------------------------------------------------------------------


def render_merit_minus_one(out_path: str | Path, text: str = "功德 -1") -> Path:
    """Render frameless golden double-stroked floating `功德 -1` + tiny clean wooden-fish icon."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    f_merit = _load_font(46 * S)
    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    _, _, tw, th = _text_bbox_size(ImageDraw.Draw(tmp), text, f_merit, stroke_width=9 * S)

    icon_space = 74 * S
    pad_x = 34 * S
    pad_y = 32 * S
    cw = icon_space + tw + pad_x * 2
    ch = max(th, 72 * S) + pad_y * 2

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    # Minimalist cute hand-drawn wooden fish (no pill frame behind it!)
    mx = pad_x + 32 * S
    my = ch // 2 + 4 * S

    # Soft shadow under wooden fish
    msh = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    msd = ImageDraw.Draw(msh)
    msd.ellipse([mx - 26 * S, my - 19 * S + 4 * S, mx + 26 * S, my + 19 * S + 4 * S], fill=(22, 6, 36, 160))
    msh = msh.filter(ImageFilter.GaussianBlur(radius=5 * S))
    canvas.alpha_composite(msh)

    draw = ImageDraw.Draw(canvas)
    # Clean bright white outer sticker rim around wooden fish so it matches the double-stroked text!
    draw.ellipse(
        [mx - 27 * S, my - 21 * S, mx + 27 * S, my + 20 * S],
        fill=(255, 250, 240, 255),
        outline=(58, 16, 62, 255),
        width=5 * S,
    )
    draw.ellipse(
        [mx - 23 * S, my - 17 * S, mx + 23 * S, my + 16 * S],
        fill=(238, 162, 52, 255),
        outline=(88, 32, 16, 255),
        width=2 * S,
    )
    draw.arc(
        [mx - 16 * S, my - 12 * S, mx + 14 * S, my + 6 * S],
        start=200,
        end=330,
        fill=(255, 242, 172, 235),
        width=3 * S,
    )
    draw.line([(mx - 15 * S, my + 3 * S), (mx + 12 * S, my + 3 * S)], fill=(76, 24, 14, 255), width=3 * S)
    draw.ellipse([mx + 8 * S, my - 2 * S, mx + 17 * S, my + 7 * S], fill=(76, 24, 14, 255))

    # Tiny mallet & knock sparks
    draw.line([(mx - 27 * S, my - 26 * S), (mx - 6 * S, my - 15 * S)], fill=(255, 224, 146, 255), width=4 * S)
    draw.ellipse(
        [mx - 10 * S, my - 22 * S, mx + 2 * S, my - 10 * S],
        fill=(255, 236, 120, 255),
        outline=(72, 22, 36, 255),
        width=2 * S,
    )
    for ang_deg in (-120, -88, -56):
        rad = math.radians(ang_deg)
        x0 = mx + int(math.cos(rad) * 24 * S)
        y0 = my - 4 * S + int(math.sin(rad) * 22 * S)
        x1 = mx + int(math.cos(rad) * 32 * S)
        y1 = my - 4 * S + int(math.sin(rad) * 29 * S)
        draw.line([(x0, y0), (x1, y1)], fill=(255, 244, 134, 250), width=3 * S)

    # Frameless double-stroked golden "功德 -1"
    _draw_double_stroke_text(
        canvas=canvas,
        pos=(pad_x + icon_space, ch // 2 - th // 2 - 4 * S),
        text=text,
        font=f_merit,
        fill_top=(255, 252, 178),
        fill_bot=(255, 206, 28),
        outer_stroke_color=(64, 16, 48, 255),
        outer_stroke_w=9 * S,
        inner_stroke_color=(255, 250, 242, 255),
        inner_stroke_w=3 * S,
        shadow_offset=(4 * S, 6 * S),
        shadow_color=(20, 5, 34, 185),
        shadow_blur=6 * S,
    )

    # Slight playful tilt (-3.5 deg clockwise so it feels hand-placed!)
    tilted = canvas.rotate(-3.5, resample=Image.Resampling.BICUBIC, expand=True)
    bbox = tilted.getbbox()
    if bbox:
        pad_c = 8 * S
        tilted = tilted.crop((
            max(0, bbox[0] - pad_c),
            max(0, bbox[1] - pad_c),
            min(tilted.width, bbox[2] + pad_c),
            min(tilted.height, bbox[3] + pad_c),
        ))
    final = tilted.resize((max(2, tilted.width // S), max(2, tilted.height // S)), Image.Resampling.LANCZOS)
    final.save(out)
    return out


# ---------------------------------------------------------------------------
# 6. Polished 1080p Hand-Curated ASS Subtitle Generator
# ---------------------------------------------------------------------------


def _escape_ass(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", r"\N")
    )


def _apply_inline_highlights(
    text: str,
    highlight_words: list[str],
    base_style: str = "Main",
    highlight_color: str = "&H0000E5FF",
    outline_color: str = "&H00340C4A",
    outline_width: float = 6.2,
) -> str:
    """Highlight punchline keywords inline; stays strictly monochrome during `MainBW`."""
    escaped = _escape_ass(text.strip())
    if not highlight_words:
        return escaped

    uniq = sorted({w.strip() for w in highlight_words if w and w.strip()}, key=len, reverse=True)
    if not uniq:
        return escaped

    hl_bord = round(float(outline_width) + 0.4, 1)
    if base_style == "MainBW":
        # Pure monochrome emphasis (larger pure white + deep charcoal stroke, ZERO colored clash!)
        hl_open = rf"{{\c&H00FFFFFF&\fs76\3c&H000A0A0A&\bord{round(float(outline_width) + 0.6, 1)}}}"
    elif base_style == "MainRage":
        hl_open = rf"{{\c{highlight_color}&\fs84\3c&H00120E9A&\bord{round(float(outline_width) + 1.0, 1)}}}"
    else:
        hl_fs = 78 if base_style in ("Main", "MainLift") else 80
        hl_open = rf"{{\c{highlight_color}&\fs{hl_fs}\3c{outline_color}&\bord{hl_bord}}}"
    hl_close = rf"{{\r{base_style}}}"

    pattern = re.compile("|".join(re.escape(_escape_ass(w)) for w in uniq))
    return pattern.sub(lambda m: f"{hl_open}{m.group(0)}{hl_close}", escaped)


def _overlaps_intervals(start: float, end: float, intervals: list[tuple[float, float]]) -> bool:
    """Return True if a cue's midpoint falls inside or >=35% of its span overlaps any interval."""
    if not intervals or end <= start:
        return False
    dur = end - start
    mid = 0.5 * (start + end)
    for iv_s, iv_e in intervals:
        if iv_s <= mid <= iv_e:
            return True
        ov = min(end, iv_e) - max(start, iv_s)
        if ov > 0 and (ov / dur) >= 0.35:
            return True
    return False


@dataclass
class MappedCue:
    start: float
    end: float
    text: str
    highlight_words: list[str]
    is_hook: bool = False
    style: str = ""
    emotion: str = ""


@dataclass
class MappedCommentary:
    start: float
    end: float
    text: str
    style: str = "hype"


def build_hq_ass(
    out_path: str | Path,
    title: str,
    cues: list[MappedCue],
    commentaries: list[MappedCommentary],
    width: int = 1920,
    height: int = 1080,
    bw_intervals: list[tuple[float, float]] | None = None,
    use_lift_style: bool = False,
    lift_margin_v: int = 116,
    font_info: ResolvedFont | None = None,
    primary_color: str = "&H00FFF9FD",
    outline_color: str = "&H0052143E",
    outline_width: float = 5.8,
    highlight_color: str = "&H0000E5FF",
    main_margin_v: int | None = None,
    main_font_size: int = 70,
    rage_outline_color: str = "&H002C1E8E",
) -> Path:
    """Generate 1920x1080 Bilibili v3 flagship ASS file aligned with 170-video benchmark.

    - Main: 70px (or custom `main_font_size`), Outline=5.8, MarginV=54 (or custom `main_margin_v`)
    - MainLift: 70px, Outline=5.8, MarginV=lift_margin_v (default 116px) for bottom UI avoidance
    - MainBW: 70px pure white + pure charcoal-black stroke (`&H001A1A1A`) auto-synced to `bw_freeze`
    - MainRage: +6px emotional burst style with warm berry-crimson stroke (`&H002C1E8E`)
    - CommInline / CommHype / CommAlert / CommChat / CommDry / CommBW
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    fi = font_info or resolve_variety_font()
    fn = fi.ass_name
    bd = fi.ass_bold
    base_mv = int(main_margin_v) if main_margin_v is not None else 54
    main_mv = max(48, int(lift_margin_v)) if use_lift_style else base_mv
    bw_mv = main_mv
    fs = max(44, int(main_font_size))
    rage_fs = fs + 6
    bw_spans = list(bw_intervals or [])
    ow = round(float(outline_width), 1)
    bw_ow = round(float(outline_width) + 0.2, 1)
    hook_ow = round(float(outline_width) + 0.2, 1)

    header = f"""[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: {width}
PlayResY: {height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{fn},{fs},{primary_color},&H000000FF,{outline_color},&H881E0814,{bd},0,0,0,100,100,1.2,0,1,{ow},2.4,2,80,80,{base_mv},1
Style: MainLift,{fn},{fs},{primary_color},&H000000FF,{outline_color},&H881E0814,{bd},0,0,0,100,100,1.2,0,1,{ow},2.4,2,80,80,{max(96, int(lift_margin_v))},1
Style: MainBW,{fn},{fs},&H00FFFFFF,&H000000FF,&H001A1A1A,&H90000000,{bd},0,0,0,100,100,1.2,0,1,{bw_ow},2.6,2,80,80,{bw_mv},1
Style: MainRage,{fn},{rage_fs},&H00FFF8F2,&H000000FF,{rage_outline_color},&H90180404,{bd},0,0,0,100,100,1.4,0,1,{round(ow + 0.6, 1)},2.8,2,80,80,{main_mv},1
Style: HookSub,{fn},{fs + 2},&H00EEFCFF,&H000000FF,&H00601246,&H881E0814,{bd},0,0,0,100,100,1.4,0,1,{hook_ow},2.6,2,80,80,{max(40, main_mv)},1
Style: CommInline,{fn},46,&H00D8F4FF,&H000000FF,&H00381642,&H88180814,{bd},0,0,0,100,100,1.0,0,1,4.2,1.8,2,90,90,{main_mv + 78},1
Style: CommHype,{fn},46,&H00CA94FF,&H000000FF,&H004C123A,&H901E0814,{bd},0,0,0,100,100,1.0,0,1,4.2,2.0,8,90,90,34,1
Style: CommAlert,{fn},48,&H004AE2FF,&H000000FF,&H003C1444,&H961E0814,{bd},0,0,0,100,100,1.2,0,1,4.4,2.2,8,90,90,34,1
Style: CommChat,{fn},45,&H00FFF098,&H000000FF,&H004A1836,&H901E0814,{bd},0,0,0,100,100,1.0,0,1,4.0,2.0,8,90,90,34,1
Style: CommDry,{fn},44,&H00FFD4E6,&H000000FF,&H0048142C,&H901E0814,{bd},0,0,0,100,100,1.0,0,1,4.0,1.8,8,90,90,34,1
Style: CommBW,{fn},46,&H00F2F2F2,&H000000FF,&H001A1A1A,&H90000000,{bd},0,0,0,100,100,1.0,0,1,4.4,2.0,8,90,90,34,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    valid_styles = {"Main", "MainLift", "MainBW", "MainRage", "HookSub"}
    events: list[str] = []

    for cue in cues:
        if cue.end - cue.start < 0.08 or not cue.text.strip():
            continue

        in_bw = _overlaps_intervals(cue.start, cue.end, bw_spans)
        if in_bw or cue.style == "MainBW":
            style = "MainBW"
        elif cue.style in valid_styles:
            style = cue.style
        elif cue.emotion.lower() in ("rage", "crash", "panic", "scream", "boom"):
            style = "MainRage"
        elif cue.is_hook:
            style = "HookSub"
        else:
            style = "MainLift" if use_lift_style else "Main"

        pop = r"{\fscx93\fscy93\t(0,70,\fscx103\fscy103)\t(70,130,\fscx100\fscy100)}"
        rich_text = _apply_inline_highlights(
            cue.text,
            cue.highlight_words,
            base_style=style,
            highlight_color=highlight_color,
            outline_color=outline_color,
            outline_width=float(outline_width),
        )
        events.append(
            f"Dialogue: 2,{format_ts_ass(cue.start)},{format_ts_ass(cue.end)},{style},,0,0,0,,{pop}{rich_text}"
        )

    last_comm_end = -1.0
    for cm in sorted(commentaries, key=lambda c: c.start):
        if cm.end - cm.start < 0.15 or not cm.text.strip():
            continue
        s = cm.start
        e = cm.end
        if s < last_comm_end:
            s = last_comm_end + 0.04
            if e - s < 0.35:
                continue
        last_comm_end = e

        in_bw = _overlaps_intervals(s, e, bw_spans)
        st_key = (cm.style or "hype").lower()
        if in_bw or st_key in ("bw", "mainbw", "commbw", "freeze"):
            ass_style = "CommBW"
        elif st_key == "inline":
            ass_style = "CommInline"
        elif any(k in st_key for k in ("alert", "warn", "panic", "gold", "boom")):
            ass_style = "CommAlert"
        elif any(k in st_key for k in ("chat", "danmaku", "react")):
            ass_style = "CommChat"
        elif any(k in st_key for k in ("dry", "whisper", "cold", "meta", "soft")):
            ass_style = "CommDry"
        else:
            ass_style = "CommHype"

        txt = cm.text.strip()
        if not (txt.startswith("（") or txt.startswith("(") or txt.startswith("【") or txt.startswith("[")):
            txt = f"（{txt}）"
        anim = r"{\fad(100,120)\fscx95\fscy95\t(0,90,\fscx100\fscy100)}"
        events.append(
            f"Dialogue: 3,{format_ts_ass(s)},{format_ts_ass(e)},{ass_style},,0,0,0,,{anim}{_escape_ass(txt)}"
        )

    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# 7. Highlighted Live-Chat Danmaku Spotlight Bubble
# ---------------------------------------------------------------------------


def _wrap_cjk_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
    stroke_width: int = 0,
) -> list[str]:
    lines: list[str] = []
    for raw_para in (text or "").replace("\r\n", "\n").split("\n"):
        para = raw_para.strip()
        if not para:
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            _, _, w, _ = _text_bbox_size(draw, cand, font, stroke_width=stroke_width)
            if cur and w > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur = cand
        if cur:
            lines.append(cur)
    return lines or [""]


def render_danmaku_spotlight(
    out_path: str | Path,
    user: str,
    text: str,
    accent: str = "pink",
    max_width: int = 480,
) -> Path:
    """Render a sleek Bilibili live-chat spotlight bubble card for highlighted danmaku."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    S = 2
    is_gold = (accent or "pink").strip().lower() == "gold"
    accent_rgb = (255, 229, 0) if is_gold else (255, 133, 179)
    rim_rgba = (255, 230, 110, 235) if is_gold else (255, 184, 222, 230)
    user_rgba = (255, 240, 170, 255) if is_gold else (255, 214, 236, 255)

    f_badge = _load_font(20 * S)
    f_user = _load_font(22 * S)
    f_body = _load_font(36 * S)

    shadow_pad = 10 * S
    pad_l = 22 * S
    bar_w = 6 * S
    bar_gap = 14 * S
    pad_r = 24 * S
    pad_t = 18 * S
    pad_b = 20 * S
    max_text_w = max(200 * S, (max_width - 72) * S - (shadow_pad * 2))

    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)

    badge_txt = "弹幕"
    _, by0, bw, bh = _text_bbox_size(td, badge_txt, f_badge, stroke_width=0)
    badge_px = 10 * S
    badge_py = 4 * S
    pill_w = bw + badge_px * 2
    pill_h = bh + badge_py * 2

    user_str = (user or "弹幕").strip()
    _, uy0, uw, uh = _text_bbox_size(td, user_str, f_user, stroke_width=2 * S)
    header_gap = 10 * S
    header_w = pill_w + header_gap + uw
    header_h = max(pill_h, uh)

    body_lines = _wrap_cjk_lines(td, text, f_body, max_w=max_text_w, stroke_width=3 * S)
    line_metrics = [_text_bbox_size(td, ln, f_body, stroke_width=3 * S) for ln in body_lines]
    body_w = max((m[2] for m in line_metrics), default=0)
    line_gap = 8 * S
    body_h = sum(m[3] for m in line_metrics) + line_gap * max(0, len(line_metrics) - 1)

    row_gap = 12 * S
    content_w = max(header_w, body_w)
    card_w = min((max_width * S) - shadow_pad * 2, pad_l + bar_w + bar_gap + content_w + pad_r)
    card_h = pad_t + header_h + row_gap + body_h + pad_b

    cw = card_w + shadow_pad * 2
    ch = card_h + shadow_pad * 2
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    # 1. Soft drop shadow
    sh = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle(
        [shadow_pad, shadow_pad + 4 * S, shadow_pad + card_w, shadow_pad + card_h + 4 * S],
        radius=20 * S,
        fill=(10, 4, 20, 175),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=6 * S))
    canvas.alpha_composite(sh)

    # 2. Dark-plum glass card + luminous rim
    draw = ImageDraw.Draw(canvas)
    x0, y0 = shadow_pad, shadow_pad
    x1, y1 = shadow_pad + card_w, shadow_pad + card_h
    draw.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=20 * S,
        fill=(24, 12, 38, 224),
        outline=rim_rgba,
        width=2 * S,
    )

    # 3. Left vertical accent bar
    bx0 = x0 + pad_l
    by_top = y0 + pad_t
    by_bot = y1 - pad_b
    draw.rounded_rectangle(
        [bx0, by_top, bx0 + bar_w, by_bot],
        radius=3 * S,
        fill=(*accent_rgb, 255),
    )

    # 4. Header row: "弹幕" pill + username
    cx = bx0 + bar_w + bar_gap
    pill_y0 = y0 + pad_t + (header_h - pill_h) // 2
    draw.rounded_rectangle(
        [cx, pill_y0, cx + pill_w, pill_y0 + pill_h],
        radius=8 * S,
        fill=(*accent_rgb, 255),
    )
    draw.text(
        (cx + badge_px, pill_y0 + badge_py - by0),
        badge_txt,
        font=f_badge,
        fill=(26, 10, 38, 255),
    )
    ux = cx + pill_w + header_gap
    uy = y0 + pad_t + (header_h - uh) // 2 - uy0
    draw.text(
        (ux, uy),
        user_str,
        font=f_user,
        fill=user_rgba,
        stroke_width=2 * S,
        stroke_fill=(28, 10, 42, 230),
    )

    # 5. Body text lines
    cur_y = y0 + pad_t + header_h + row_gap
    for ln, (_, ly0, _, lh) in zip(body_lines, line_metrics):
        draw.text(
            (cx, cur_y - ly0),
            ln,
            font=f_body,
            fill=(255, 249, 252, 255),
            stroke_width=3 * S,
            stroke_fill=(38, 12, 54, 240),
        )
        cur_y += lh + line_gap

    final = canvas.resize((max(2, cw // S), max(2, ch // S)), Image.Resampling.LANCZOS)
    final.save(out)
    return out


def render_danmaku_crop_callout(
    out_path: str | Path,
    src_image_path: str | Path,
    crop_box: tuple[int, int, int, int],
    *,
    scale: float = 1.75,
    accent: str = "pink",
    corner_radius: int = 14,
    border_width: int = 3,
) -> Path:
    """Crop an authentic live-chat row from a source frame, enlarge sharply, and frame with glow."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(src_image_path) as raw_im:
        src_im = raw_im.convert("RGBA")
    img_w, img_h = src_im.size
    rx, ry, rw, rh = crop_box
    x0 = max(0, min(img_w - 2, int(rx)))
    y0 = max(0, min(img_h - 2, int(ry)))
    x1 = max(x0 + 2, min(img_w, x0 + int(rw)))
    y1 = max(y0 + 2, min(img_h, y0 + int(rh)))
    cropped = src_im.crop((x0, y0, x1, y1))

    eff_scale = max(0.5, float(scale))
    out_w = max(2, int(round((x1 - x0) * eff_scale)))
    out_h = max(2, int(round((y1 - y0) * eff_scale)))
    enlarged = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)

    rgb = enlarged.convert("RGB")
    rgb = ImageEnhance.Sharpness(rgb).enhance(1.28)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
    rgb = ImageEnhance.Brightness(rgb).enhance(1.05)
    polished = rgb.convert("RGBA")

    # Anti-aliased rounded corners via 2x supersampled mask
    eff_rad = max(2, min(int(corner_radius), out_w // 2, out_h // 2))
    mask_2x = Image.new("L", (out_w * 2, out_h * 2), 0)
    md = ImageDraw.Draw(mask_2x)
    md.rounded_rectangle([0, 0, out_w * 2 - 1, out_h * 2 - 1], radius=eff_rad * 2, fill=255)
    rounded_mask = mask_2x.resize((out_w, out_h), Image.Resampling.LANCZOS)
    polished.putalpha(rounded_mask)

    accent_norm = (accent or "pink").strip().lower()
    is_clean = accent_norm in ("clean", "ivory", "white")
    is_gold = accent_norm == "gold"

    shadow_pad = 18
    cw = out_w + shadow_pad * 2
    ch = out_h + shadow_pad * 2
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    # 1. Soft dark drop shadow
    sh = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle(
        [shadow_pad, shadow_pad + (6 if is_clean else 5), shadow_pad + out_w - 1, shadow_pad + out_h + (5 if is_clean else 4)],
        radius=eff_rad,
        fill=(8, 5, 16, 205 if is_clean else 195),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=11 if is_clean else 9))
    canvas.alpha_composite(sh)

    if is_clean:
        border_rgba = (255, 248, 244, 220)
    else:
        glow_rgba = (255, 229, 0, 120) if is_gold else (255, 133, 179, 120)
        border_rgba = (255, 229, 80, 245) if is_gold else (255, 150, 198, 245)
        # 2. Subtle outer accent halo
        halo = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        hd.rounded_rectangle(
            [shadow_pad - 2, shadow_pad - 2, shadow_pad + out_w + 1, shadow_pad + out_h + 1],
            radius=eff_rad + 2,
            outline=glow_rgba,
            width=max(2, int(border_width) + 3),
        )
        halo = halo.filter(ImageFilter.GaussianBlur(radius=4))
        canvas.alpha_composite(halo)

    # 3. Enlarged real chat screenshot
    canvas.alpha_composite(polished, dest=(shadow_pad, shadow_pad))

    # 4. Crisp rounded border
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [shadow_pad, shadow_pad, shadow_pad + out_w - 1, shadow_pad + out_h - 1],
        radius=eff_rad,
        outline=border_rgba,
        width=max(1, int(border_width)),
    )

    canvas.save(out)
    return out
