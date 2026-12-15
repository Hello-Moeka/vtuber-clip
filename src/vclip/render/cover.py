"""Cover frame probing, quick 16:9 cover typesetting, and vtuber-art brief generation."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from vclip.analyze.digest import CombinedHeatmap
from vclip.config import AppConfig, VtuberProfile
from vclip.planner.schema import ClipItem
from vclip.utils.ffmpeg import find_ffmpeg, run_ffmpeg
from vclip.utils.text import format_ts_hms


def _choose_probe_timestamps(
    clip: ClipItem,
    heatmap: CombinedHeatmap | None,
    count: int,
) -> list[float]:
    dur = max(1.0, clip.end - clip.start)
    candidates: list[float] = []

    if clip.hook and clip.hook.end > clip.hook.start:
        candidates.append((clip.hook.start + clip.hook.end) / 2.0)
        candidates.append(clip.hook.start + 0.4)

    for em in clip.emphases[:3]:
        candidates.append((em.start + em.end) / 2.0)

    if heatmap:
        for h in heatmap.highlights:
            if h.end >= clip.start and h.start <= clip.end:
                mid = max(clip.start + 0.5, min(clip.end - 0.5, (h.start + h.end) / 2.0))
                candidates.append(mid)

    # Fill evenly across clip body up to `count`
    step = dur / float(max(2, count))
    for i in range(count):
        candidates.append(clip.start + (i + 0.5) * step)

    dedup: list[float] = []
    for t in candidates:
        t_clamped = round(max(clip.start + 0.2, min(clip.end - 0.2, t)), 2)
        if all(abs(t_clamped - prev) >= 1.2 for prev in dedup):
            dedup.append(t_clamped)
        if len(dedup) >= count:
            break
    return dedup or [round(clip.start + dur * 0.5, 2)]


def _score_frame_sharpness(img_path: Path) -> float:
    with Image.open(img_path) as im:
        gray = np.asarray(im.convert("L").resize((480, 270)), dtype=np.float32)
    mean_lum = float(gray.mean())
    if mean_lum < 15.0 or mean_lum > 245.0:
        return -1.0  # Reject near-black / near-white transition frames
    c = gray[1:-1, 1:-1]
    lap = 4.0 * c - gray[:-2, 1:-1] - gray[2:, 1:-1] - gray[1:-1, :-2] - gray[1:-1, 2:]
    return float(lap.var())


def probe_candidate_frames(
    video_path: str | Path,
    clip: ClipItem,
    heatmap: CombinedHeatmap | None,
    out_covers_dir: str | Path,
    cfg: AppConfig,
) -> list[Path]:
    """Extract probe frames near high-energy points and keep top sharpest PNGs."""
    covers_dir = Path(out_covers_dir)
    covers_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_ffmpeg(cfg)
    timestamps = _choose_probe_timestamps(clip, heatmap, max(3, cfg.cover.probe_count))

    scored: list[tuple[float, float, Path]] = []
    with tempfile.TemporaryDirectory(prefix="vclip_probe_") as tmp:
        tmp_dir = Path(tmp)
        for idx, ts in enumerate(timestamps, 1):
            out_png = tmp_dir / f"probe_{idx:02d}.png"
            try:
                run_ffmpeg(
                    [
                        "-y",
                        "-ss",
                        f"{ts:.3f}",
                        "-i",
                        str(Path(video_path).resolve()),
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        str(out_png),
                    ],
                    ffmpeg_bin=ffmpeg_bin,
                )
                if out_png.exists():
                    score = _score_frame_sharpness(out_png)
                    scored.append((score, ts, out_png))
            except Exception:
                continue

        scored.sort(key=lambda item: item[0], reverse=True)
        kept: list[Path] = []
        top_n = max(1, cfg.cover.top_frames)
        for idx, (_, _, src_png) in enumerate(scored[:top_n], 1):
            dst = covers_dir / f"frame_{idx:02d}.png"
            shutil.copy2(src_png, dst)
            kept.append(dst)
        return kept


def _load_font(font_file: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        font_file,
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/NotoSansSC-VF.ttf",
    ]
    for c in candidates:
        if c and Path(c).exists():
            try:
                return ImageFont.truetype(c, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_quick_cover(
    best_frame_path: Path,
    cover_text: str,
    cover_subtext: str,
    cfg: AppConfig,
    out_png: str | Path,
    *,
    font_path: str | Path | None = None,
    crop_focus: tuple[float, float, float] | None = None,
) -> Path:
    """Create a 16:9 quick Bilibili cover PNG avoiding the bottom-right duration badge zone."""
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(best_frame_path) as im:
        src = im.convert("RGBA")
        if crop_focus is not None:
            zoom_s, cx, cy = crop_focus
            zoom_s = max(1.0, min(2.5, float(zoom_s)))
            sw, sh = src.size
            cw = int(round(sw / zoom_s))
            ch = int(round(sh / zoom_s))
            x0 = max(0, min(sw - cw, int(round((sw - cw) * float(cx)))))
            y0 = max(0, min(sh - ch, int(round((sh - ch) * float(cy)))))
            src = src.crop((x0, y0, x0 + cw, y0 + ch))
        base = src.resize((1920, 1080), Image.Resampling.LANCZOS)

    # Seamless bottom & bottom-left vignette (smooth 2D cosine falloff, zero rectangular edge)
    import numpy as np

    yy = np.linspace(0.0, 1.0, 1080, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, 1920, dtype=np.float32)[None, :]
    v_fade = np.clip((yy - 0.56) / 0.44, 0.0, 1.0)
    v_smooth = v_fade * v_fade * (3.0 - 2.0 * v_fade)
    bl_y = np.clip((yy - 0.32) / 0.68, 0.0, 1.0)
    bl_x = np.clip(1.0 - xx / 0.54, 0.0, 1.0)
    bl_smooth = (bl_y * bl_y * (3.0 - 2.0 * bl_y)) * (bl_x * bl_x * (3.0 - 2.0 * bl_x))
    alpha_arr = np.clip(145.0 * v_smooth + 105.0 * bl_smooth, 0.0, 210.0).astype(np.uint8)
    grad_rgba = np.zeros((1080, 1920, 4), dtype=np.uint8)
    grad_rgba[:, :, 0] = 16
    grad_rgba[:, :, 1] = 12
    grad_rgba[:, :, 2] = 24
    grad_rgba[:, :, 3] = alpha_arr
    grad = Image.fromarray(grad_rgba, mode="RGBA")
    comp = Image.alpha_composite(base, grad)

    draw = ImageDraw.Draw(comp)
    title_txt = (cover_text or "高能杂谈切片").strip()
    sub_txt = (cover_subtext or "").strip()

    chosen_font = str(font_path) if font_path else cfg.style.font_file
    font_main = _load_font(chosen_font, 118)
    font_sub = _load_font(chosen_font, 54)

    if "\n" not in title_txt and len(title_txt) > 9:
        mid = len(title_txt) // 2
        title_txt = title_txt[:mid] + "\n" + title_txt[mid:]

    text_y = 710 if "\n" in title_txt else 790
    if sub_txt:
        # Outer dark plum-cocoa stroke + inner crisp white rim
        draw.text(
            (78, text_y - 78),
            sub_txt,
            font=font_sub,
            fill=(255, 250, 246, 255),
            stroke_width=8,
            stroke_fill=(56, 28, 44, 255),
        )

    draw.multiline_text(
        (74, text_y),
        title_txt,
        font=font_main,
        fill=(255, 232, 108, 255),
        stroke_width=16,
        stroke_fill=(52, 24, 42, 255),
        spacing=14,
    )
    draw.multiline_text(
        (74, text_y),
        title_txt,
        font=font_main,
        fill=(255, 234, 114, 255),
        stroke_width=6,
        stroke_fill=(255, 250, 246, 255),
        spacing=14,
    )

    comp.convert("RGB").save(out, format="PNG")
    return out


def write_vtuber_art_brief(
    clip: ClipItem,
    profile: VtuberProfile,
    best_frames: list[Path],
    out_md: str | Path,
) -> Path:
    """Write a ready-to-use brief following the `vtuber-art` skill specification."""
    char_img = profile.vtuber_art.character_image.strip()
    ref_line = (
        f"- **角色立绘原图（主参考）**: `{char_img}`"
        if char_img
        else "- **角色立绘原图（主参考）**: （未在主播档案中配置 `vtuber_art.character_image`，可从下方高能截图中挑选或补充立绘路径）"
    )
    frame_lines = "\n".join(f"  - `{f}`" for f in best_frames) if best_frames else "  - （无）"
    colors = "\n".join(f"  - {c}" for c in profile.vtuber_art.brand_colors) or "  - 主色：亮白 + 醒目黄 #FFE500"
    series = profile.vtuber_art.series_elements or "B站虚拟主播杂谈高能切片风格，字避开五官和右下角时长标"
    cover_main = clip.cover_text or clip.title[:10]
    cover_sub = clip.cover_subtext or profile.name

    content = f"""# `vtuber-art` 切片封面制作需求单

> 可直接对助手说：**“请按 `{Path(out_md)}` 用 `vtuber-art` 给我出三个封面方向”**。

## 1. 规格与交付要求（遵循 `vtuber-art` 规范）
- **素材类型**: 切片封面
- **母版尺寸**: `1440×1080`（4:3 母版，一次生成后如需要再派生 16:9 横版）
- **安全区要求**: 关键字和人物五官保留在中央 75% 高度内，**避开五官与右下角 B 站时长角标区**

## 2. 允许上图的逐字文案（禁止擅自增删或改写）
- **主标题大字**: `{cover_main}`
- **副标/角标文字**: `{cover_sub}`
- **主播名称**: `{profile.name}`

## 3. 角色与表情参考素材
{ref_line}
- **本切片自动探帧高能表情截图（可用于参考情绪/表情，或无立绘时作底图）**:
{frame_lines}

## 4. 品牌色与系列风格
- **品牌色**:
{colors}
- **系列元素 / 构图提示**: {series}
- **本切片剧情摘要（供构图与情绪基调参考）**:
  - 原标题：`{clip.title}`
  - 时间段：`{format_ts_hms(clip.start)} ~ {format_ts_hms(clip.end)}`
  - 梗概：{clip.summary or '（见标题）'}
"""
    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p
