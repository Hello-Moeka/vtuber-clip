"""Visual frame coordinate ruler inspector and post-render QA frame extractor.

Solves two critical steps in human-grade VTuber clip production:
1. Pre-design UI inspection (`inspect_video_frames`): extracts raw VOD frames AND pixel-ruler
   overlaid reference PNGs so the creator/Agent can accurately measure:
   - `face_anchor` ([0.0..1.0, 0.0..1.0]),
   - bottom fan-badge / pet / marquee bar height (`subtitle_margin_v` / `bottom_ui_bar_pct`),
   - live chat column coordinates (`danmaku_spotlights.crop_box = [x, y, w, h]`),
   - extreme dirty-UI `studio_crop_box`.
2. Post-render multimodal QA (`extract_hq_qa_frames`): samples rendered MP4 at exact mapped
   timestamps of danmaku spotlights, head stickers, punchline cards, camera cues, and subtitles.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from vclip.config import AppConfig
from vclip.utils.ffmpeg import find_ffmpeg, probe_media, run_ffmpeg


def _annotate_coordinate_ruler(src_png: Path, out_png: Path, step_px: int = 100) -> Path:
    """Draw a semi-transparent pixel + normalized [0..1] coordinate grid onto `src_png`."""
    with Image.open(src_png) as im:
        base = im.convert("RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()

    # Vertical grid lines (X)
    for x in range(step_px, w, step_px):
        is_major = (x % 200) == 0
        alpha = 115 if is_major else 60
        color = (0, 235, 255, alpha) if is_major else (255, 255, 255, alpha)
        draw.line([(x, 0), (x, h)], fill=color, width=2 if is_major else 1)
        nx = x / float(w)
        label = f"x={x} ({nx:.2f})"
        draw.rectangle([x + 2, 4, x + 88, 18], fill=(0, 0, 0, 165))
        draw.text((x + 4, 5), label, fill=(140, 245, 255, 255), font=font)
        if is_major:
            draw.rectangle([x + 2, h - 20, x + 62, h - 6], fill=(0, 0, 0, 165))
            draw.text((x + 4, h - 19), f"x={x}", fill=(140, 245, 255, 255), font=font)

    # Horizontal grid lines (Y) + MarginV helper on right edge
    for y in range(step_px, h, step_px):
        is_major = (y % 200) == 0
        alpha = 115 if is_major else 60
        color = (255, 220, 80, alpha) if is_major else (255, 255, 255, alpha)
        draw.line([(0, y), (w, y)], fill=color, width=2 if is_major else 1)
        ny = y / float(h)
        margin_v_1080 = int(round((h - y) * (1080.0 / float(h))))
        label = f"y={y} ({ny:.2f})"
        draw.rectangle([4, y + 2, 92, y + 16], fill=(0, 0, 0, 165))
        draw.text((6, y + 3), label, fill=(255, 235, 130, 255), font=font)
        draw.rectangle([w - 116, y + 2, w - 4, y + 16], fill=(0, 0, 0, 165))
        draw.text((w - 112, y + 3), f"MarginV~{margin_v_1080}", fill=(255, 210, 150, 255), font=font)

    # Fine 50px ticks near bottom (y >= h - 180) for precise subtitle MarginV avoidance
    for y_bot in range(max(50, h - 150), h, 50):
        if (y_bot % step_px) == 0:
            continue
        draw.line([(0, y_bot), (w, y_bot)], fill=(255, 140, 180, 85), width=1)
        mv = int(round((h - y_bot) * (1080.0 / float(h))))
        draw.rectangle([w - 116, y_bot + 2, w - 4, y_bot + 16], fill=(35, 10, 25, 165))
        draw.text((w - 112, y_bot + 3), f"y={y_bot}|MV={mv}", fill=(255, 175, 205, 255), font=font)

    comp = Image.alpha_composite(base, overlay).convert("RGB")
    out_png.parent.mkdir(parents=True, exist_ok=True)
    comp.save(out_png, format="PNG")
    return out_png


def inspect_video_frames(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    timestamps: list[float] | None = None,
    count: int = 4,
    with_ruler: bool = True,
    crop_roi: tuple[int, int, int, int] | None = None,
    cfg: AppConfig | None = None,
) -> dict[str, Any]:
    """Extract raw frames, pixel-ruler overlay frames, and optional ROI crops at target timestamps."""
    vp = Path(video_path).resolve()
    od = Path(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)

    info = probe_media(vp, cfg)
    ffmpeg_bin = find_ffmpeg(cfg)

    if timestamps:
        ts_list = [max(0.0, min(max(0.0, info.duration - 0.1), float(t))) for t in timestamps]
    else:
        n = max(1, count)
        step = max(0.5, info.duration / float(n + 1))
        ts_list = [round(step * (i + 1), 2) for i in range(n)]

    extracted: list[dict[str, Any]] = []
    for idx, ts in enumerate(ts_list, 1):
        tag = f"{idx:02d}_{ts:.2f}s".replace(".", "_")
        raw_png = od / f"inspect_{tag}_raw.png"
        run_ffmpeg(
            [
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(vp),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(raw_png),
            ],
            ffmpeg_bin=ffmpeg_bin,
        )
        entry: dict[str, Any] = {"timestamp": round(ts, 3), "raw_png": str(raw_png)}
        if raw_png.exists() and with_ruler:
            ruler_png = od / f"inspect_{tag}_ruler.png"
            _annotate_coordinate_ruler(raw_png, ruler_png)
            entry["ruler_png"] = str(ruler_png)
        if raw_png.exists() and crop_roi is not None:
            rx, ry, rw, rh = crop_roi
            roi_png = od / f"inspect_{tag}_roi.png"
            with Image.open(raw_png) as im:
                x0 = max(0, min(im.width - 1, rx))
                y0 = max(0, min(im.height - 1, ry))
                x1 = max(x0 + 1, min(im.width, x0 + rw))
                y1 = max(y0 + 1, min(im.height, y0 + rh))
                im.crop((x0, y0, x1, y1)).save(roi_png, format="PNG")
            entry["roi_png"] = str(roi_png)
        extracted.append(entry)

    manifest = {
        "video_path": str(vp),
        "width": info.width,
        "height": info.height,
        "fps": info.fps,
        "duration": info.duration,
        "frames": extracted,
    }
    (od / "inspect_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def extract_hq_qa_frames(
    rendered_mp4: str | Path,
    director_script: str | Path | dict[str, Any],
    out_dir: str | Path,
    *,
    max_frames: int = 8,
    cfg: AppConfig | None = None,
) -> list[dict[str, Any]]:
    """Extract key verification PNGs from a rendered HQ MP4 at mapped spotlight/prop/subtitle points."""
    from vclip.render.hq_renderer import HQTimeline

    mp4_p = Path(rendered_mp4).resolve()
    od = Path(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)
    # Remove stale QA frames from previous runs to prevent misreading outdated screenshots
    for stale_png in od.glob("qa_*.png"):
        try:
            stale_png.unlink()
        except OSError:
            pass
    stale_manifest = od / "qa_manifest.json"
    if stale_manifest.exists():
        try:
            stale_manifest.unlink()
        except OSError:
            pass
    script = (
        director_script
        if isinstance(director_script, dict)
        else json.loads(Path(director_script).read_text(encoding="utf-8"))
    )

    tl = HQTimeline(script, fps=30.0)
    total_dur = max(0.2, tl.total_duration)
    candidates: list[tuple[float, str]] = [(min(0.8, total_dur * 0.1), "opening")]

    for i, sp in enumerate(tl.collect_danmaku_spotlights(), 1):
        candidates.append(((sp.dst_start + sp.dst_end) * 0.5, f"danmaku_{i:02d}"))
    for i, hp in enumerate(tl.collect_head_props(), 1):
        candidates.append(((hp.dst_start + hp.dst_end) * 0.5, f"prop_{hp.prop_type}_{i:02d}"))
    for i, card in enumerate(tl.collect_province_cards(), 1):
        candidates.append(((card.dst_start + card.dst_end) * 0.5, f"card_{i:02d}"))
    for i, cc in enumerate(tl.collect_camera_cues(), 1):
        candidates.append(((cc.dst_start + cc.dst_end) * 0.5, f"cam_{cc.effect}_{i:02d}"))
    for c in tl.collect_cues():
        if c.emotion == "rage":
            candidates.append(((c.start + c.end) * 0.5, "sub_rage"))
            break

    candidates.append((max(0.1, total_dur - 1.2), "ending"))

    # Deduplicate timestamps closer than 0.6s while respecting max_frames
    chosen: list[tuple[float, str]] = []
    for ts, label in candidates:
        t_clamped = round(max(0.05, min(total_dur - 0.08, ts)), 3)
        if all(abs(t_clamped - prev_t) >= 0.55 for prev_t, _ in chosen):
            chosen.append((t_clamped, label))
        if len(chosen) >= max_frames:
            break
    chosen.sort(key=lambda x: x[0])

    ffmpeg_bin = find_ffmpeg(cfg)
    results: list[dict[str, Any]] = []
    for idx, (ts, label) in enumerate(chosen, 1):
        out_png = od / f"qa_{idx:02d}_{label}_{ts:.2f}s.png"
        run_ffmpeg(
            [
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(mp4_p),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_png),
            ],
            ffmpeg_bin=ffmpeg_bin,
        )
        results.append({"index": idx, "dst_time": ts, "label": label, "png_path": str(out_png)})

    (od / "qa_manifest.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
