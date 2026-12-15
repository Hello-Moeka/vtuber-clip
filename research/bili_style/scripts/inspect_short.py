#!/usr/bin/env python3
"""
Track 4 (`short`) real video frame extractor & contact-sheet builder.

Supports two compliant, polite pathways for fetching real Bilibili video frames:
1. Primary (`hd_stream_frames`): Fetches public HTML5 MP4 stream via Bilibili
   public `playurl` API (no login, polite rate-limiting), measures real scene
   cut rate (`cuts_per_min`) and audio silence ratio (`silence_ratio`) via
   FFmpeg, and extracts 9 HD frames (including 0~3s cold open hook + body +
   ending) into a 3x3 annotated contact sheet.
2. Fallback / Full-coverage (`bilibili_videoshot`): Fetches Bilibili official
   player preview sprite sheets via `x/player/videoshot?bvid=...&index=1`,
   slices individual frames, selects 9 representative frames, and builds an
   annotated 3x3 contact sheet.

Strictly respects anti-crawl signals: immediately stops calling an endpoint on
HTTP 412/429 or Bilibili risk-control codes (-352, -401, -412) without any
bypass attempts.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

WORKSPACE_ROOT = Path(r"E:\OpenCode\AI切片")
DEFAULT_INPUT = WORKSPACE_ROOT / "research" / "bili_style" / "raw_short.json"
DEFAULT_OUT_DIR = WORKSPACE_ROOT / "research" / "bili_style" / "video_frames" / "short"
DEFAULT_META_PATH = WORKSPACE_ROOT / "research" / "bili_style" / "scripts" / "inspect_meta_short.json"
TEMP_DIR = Path(r"C:\Users\Moeka\.gemini\antigravity\brain\f6b7ebaa-eb90-4ad9-914a-649c0cc067cb\scratch\tmp_video_short")

DEFAULT_FFMPEG = Path(
    r"C:\Users\Moeka\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin\ffmpeg.exe"
)
DEFAULT_FFPROBE = DEFAULT_FFMPEG.parent / "ffprobe.exe"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.bilibili.com/",
}

RISK_HTTP_CODES = {412, 429}
RISK_BILI_CODES = {-352, -401, -412, -509}


class AntiCrawlTriggered(RuntimeError):
    """Raised when Bilibili signals rate limit / risk control; stop immediately."""


def find_ffmpeg_bins() -> tuple[str, str]:
    if DEFAULT_FFMPEG.exists() and DEFAULT_FFPROBE.exists():
        return str(DEFAULT_FFMPEG), str(DEFAULT_FFPROBE)
    try:
        sys.path.insert(0, str(WORKSPACE_ROOT / "src"))
        from vclip.utils.ffmpeg import find_ffmpeg, find_ffprobe  # type: ignore

        return find_ffmpeg(), find_ffprobe()
    except Exception:
        return "ffmpeg", "ffprobe"


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def format_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    s = sec % 60
    return f"{m:02d}:{s:04.1f}"


def check_response_safety(resp: requests.Response, endpoint_name: str) -> dict[str, Any]:
    if resp.status_code in RISK_HTTP_CODES:
        raise AntiCrawlTriggered(
            f"[{endpoint_name}] HTTP {resp.status_code} risk-control/rate-limit detected; halting endpoint."
        )
    resp.raise_for_status()
    data = resp.json()
    code = data.get("code")
    if code in RISK_BILI_CODES:
        raise AntiCrawlTriggered(
            f"[{endpoint_name}] Bilibili API code={code} ({data.get('message')}) detected; halting endpoint."
        )
    return data


def fetch_video_info(session: requests.Session, bvid: str) -> dict[str, Any]:
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    resp = session.get(url, headers=HEADERS, timeout=15)
    payload = check_response_safety(resp, "view")
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"view API failed for {bvid}: code={payload.get('code')} msg={payload.get('message')}")
    return payload["data"]


def fetch_playurl_mp4(
    session: requests.Session, bvid: str, cid: int, high_quality: bool = True
) -> dict[str, Any] | None:
    """Fetch public progressive MP4 stream URL via HTML5 playurl endpoint (no login required)."""
    hq_param = "&high_quality=1" if high_quality else ""
    qn = 64 if high_quality else 32
    url = (
        f"https://api.bilibili.com/x/player/playurl"
        f"?bvid={bvid}&cid={cid}&qn={qn}&fnval=1&platform=html5{hq_param}"
    )
    headers = dict(HEADERS)
    headers["Referer"] = f"https://www.bilibili.com/video/{bvid}/"
    resp = session.get(url, headers=headers, timeout=15)
    payload = check_response_safety(resp, "playurl")
    if payload.get("code") != 0 or not payload.get("data"):
        return None
    durl = payload["data"].get("durl") or []
    if not durl:
        return None
    first = durl[0]
    return {
        "url": first.get("url"),
        "size": int(first.get("size") or 0),
        "length_ms": int(first.get("length") or 0),
        "quality": payload["data"].get("quality"),
        "format": payload["data"].get("format"),
    }


def download_stream(
    session: requests.Session,
    stream_url: str,
    bvid: str,
    dest_path: Path,
    max_bytes: int,
) -> Path:
    headers = dict(HEADERS)
    headers["Referer"] = f"https://www.bilibili.com/video/{bvid}/"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with session.get(stream_url, headers=headers, stream=True, timeout=30) as resp:
        if resp.status_code in RISK_HTTP_CODES:
            raise AntiCrawlTriggered(f"[stream] HTTP {resp.status_code} during download.")
        resp.raise_for_status()
        total = 0
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RuntimeError(f"Stream exceeded max_bytes ({max_bytes})")
                f.write(chunk)
    return dest_path


def probe_video(ffprobe_bin: str, video_path: Path) -> dict[str, Any]:
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height,r_frame_rate",
        "-of",
        "json",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    info = json.loads(res.stdout)
    duration = float(info.get("format", {}).get("duration") or 0.0)
    width, height = 0, 0
    for st in info.get("streams", []):
        if st.get("codec_type") == "video":
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
            break
    return {"duration": duration, "width": width, "height": height}


def measure_ffmpeg_metrics(
    ffmpeg_bin: str, video_path: Path, duration: float, scene_thresh: float = 0.28
) -> dict[str, Any]:
    """Measure real scene-cut frequency (cuts/min) and audio silence ratio."""
    # 1. Scene cuts (scale down to 320px wide for super-fast detection)
    scene_cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-i",
        str(video_path),
        "-vf",
        f"scale=320:-2,select='gt(scene,{scene_thresh})',showinfo",
        "-an",
        "-f",
        "null",
        "-",
    ]
    scene_res = subprocess.run(
        scene_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    pts_times = [float(m.group(1)) for m in re.finditer(r"pts_time:([0-9.]+)", scene_res.stderr)]
    # Debounce rapid flash frames within 0.35s
    dedup_cuts: list[float] = []
    for t in pts_times:
        if not dedup_cuts or (t - dedup_cuts[-1]) >= 0.35:
            dedup_cuts.append(t)
    cuts_per_min = round(len(dedup_cuts) / (duration / 60.0), 2) if duration > 1.0 else None

    # 2. Audio silence ratio (-35dB, >=0.4s)
    sil_cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-i",
        str(video_path),
        "-vn",
        "-af",
        "silencedetect=noise=-35dB:d=0.4",
        "-f",
        "null",
        "-",
    ]
    sil_res = subprocess.run(
        sil_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    sil_durs = [float(m.group(1)) for m in re.finditer(r"silence_duration:\s*([0-9.]+)", sil_res.stderr)]
    total_sil = sum(sil_durs)
    silence_ratio = round(min(1.0, total_sil / duration), 4) if duration > 1.0 else None

    return {
        "scene_cuts": len(dedup_cuts),
        "cuts_per_min": cuts_per_min,
        "silence_sec": round(total_sil, 2),
        "silence_ratio": silence_ratio,
    }


def compute_9_timestamps(duration: float) -> list[float]:
    d = max(3.0, float(duration))
    if d >= 14.0:
        pts = [
            0.6,
            2.8,
            d * 0.14,
            d * 0.27,
            d * 0.41,
            d * 0.55,
            d * 0.69,
            d * 0.82,
            max(d - 2.5, d * 0.93),
        ]
    else:
        pts = [
            0.3,
            min(1.8, d * 0.14),
            d * 0.24,
            d * 0.36,
            d * 0.48,
            d * 0.60,
            d * 0.72,
            d * 0.83,
            max(d - 0.6, d * 0.92),
        ]
    # Clamp strictly within [0.1, d - 0.2] and ensure monotonically non-decreasing
    clamped = [round(min(max(0.1, t), max(0.2, d - 0.2)), 2) for t in pts]
    return clamped


def extract_hd_frames(ffmpeg_bin: str, video_path: Path, timestamps: list[float]) -> list[tuple[float, Image.Image]]:
    frames: list[tuple[float, Image.Image]] = []
    for ts in timestamps:
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "3",
            "pipe:1",
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=20)
        if res.returncode == 0 and res.stdout:
            img = Image.open(io.BytesIO(res.stdout)).convert("RGB")
            frames.append((ts, img))
    return frames


def fit_tile(img: Image.Image, tile_w: int, tile_h: int) -> Image.Image:
    """Fit frame cleanly inside tile_w x tile_h preserving aspect ratio (no stretching!)."""
    iw, ih = img.size
    if iw <= 0 or ih <= 0:
        return Image.new("RGB", (tile_w, tile_h), (20, 20, 24))
    scale = min(tile_w / iw, tile_h / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (tile_w, tile_h), (18, 18, 22))
    ox = (tile_w - nw) // 2
    oy = (tile_h - nh) // 2
    canvas.paste(resized, (ox, oy))
    return canvas


def build_contact_sheet(
    frames: list[tuple[float, Image.Image]],
    header_text: str,
    out_path: Path,
    cols: int = 3,
    rows: int = 3,
    tile_w: int = 640,
    tile_h: int = 360,
) -> Path:
    header_h = 46
    pad = 4
    sheet_w = cols * tile_w + (cols + 1) * pad
    sheet_h = header_h + rows * tile_h + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (14, 14, 18))
    draw = ImageDraw.Draw(sheet)

    header_font = load_font(22)
    badge_font = load_font(18)

    # Top banner
    draw.rectangle([0, 0, sheet_w, header_h], fill=(24, 24, 32))
    draw.text((14, 10), header_text, fill=(245, 245, 250), font=header_font)

    for idx in range(min(cols * rows, len(frames))):
        ts, img = frames[idx]
        r = idx // cols
        c = idx % cols
        x = pad + c * (tile_w + pad)
        y = header_h + pad + r * (tile_h + pad)
        tile = fit_tile(img, tile_w, tile_h)
        sheet.paste(tile, (x, y))

        # Timestamp badge top-left of tile
        label = f"#{idx + 1}  {format_ts(ts)}"
        bbox = draw.textbbox((0, 0), label, font=badge_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        bx1, by1 = x + 6, y + 6
        bx2, by2 = bx1 + tw + 14, by1 + th + 8
        draw.rectangle([bx1, by1, bx2, by2], fill=(0, 0, 0))
        draw.text((bx1 + 7, by1 + 3), label, fill=(255, 235, 90), font=badge_font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="JPEG", quality=90, optimize=True)
    return out_path


def extract_videoshot_frames(
    session: requests.Session, bvid: str, duration: float
) -> tuple[list[tuple[float, Image.Image]], dict[str, Any]]:
    """Fallback / full-coverage official Bilibili player videoshot sprite extractor."""
    url = f"https://api.bilibili.com/x/player/videoshot?bvid={bvid}&index=1"
    resp = session.get(url, headers=HEADERS, timeout=15)
    payload = check_response_safety(resp, "videoshot")
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"videoshot failed for {bvid}: code={payload.get('code')} msg={payload.get('message')}")
    data = payload["data"]
    img_urls = data.get("image") or []
    if not img_urls:
        raise RuntimeError(f"videoshot returned no sprite images for {bvid}")

    x_len = int(data.get("img_x_len") or 10)
    y_len = int(data.get("img_y_len") or 10)
    x_size = int(data.get("img_x_size") or 160)
    y_size = int(data.get("img_y_size") or 90)
    raw_index = data.get("index") or []
    # Bilibili videoshot index starts with a sentinel 0 at index[0],
    # followed by per-frame timestamps in index[1:].
    if len(raw_index) >= 2 and raw_index[0] == 0:
        timestamps_all = [float(v) for v in raw_index[1:]]
    else:
        timestamps_all = [float(v) for v in raw_index]

    per_sheet = x_len * y_len
    total_frames = len(timestamps_all) if timestamps_all else (len(img_urls) * per_sheet)
    if total_frames <= 0:
        raise RuntimeError(f"videoshot has 0 frames for {bvid}")

    # Pick 9 evenly distributed indices covering start (0), early, middle, end
    if total_frames <= 9:
        picked_indices = list(range(total_frames))
    else:
        picked_indices = [
            0,
            min(1, total_frames - 1),
            int(round((total_frames - 1) * 0.16)),
            int(round((total_frames - 1) * 0.30)),
            int(round((total_frames - 1) * 0.44)),
            int(round((total_frames - 1) * 0.58)),
            int(round((total_frames - 1) * 0.72)),
            int(round((total_frames - 1) * 0.85)),
            total_frames - 1,
        ]
        # Ensure unique indices if small total_frames
        seen: set[int] = set()
        dedup_idx: list[int] = []
        for idx in picked_indices:
            while idx in seen and idx + 1 < total_frames:
                idx += 1
            if idx not in seen:
                seen.add(idx)
                dedup_idx.append(idx)
        picked_indices = dedup_idx

    # Download only needed sprite sheets
    needed_sheets = sorted({idx // per_sheet for idx in picked_indices if (idx // per_sheet) < len(img_urls)})
    sheet_imgs: dict[int, Image.Image] = {}
    for s_idx in needed_sheets:
        s_url = img_urls[s_idx]
        if s_url.startswith("//"):
            s_url = "https:" + s_url
        s_resp = session.get(s_url, headers=HEADERS, timeout=20)
        if s_resp.status_code in RISK_HTTP_CODES:
            raise AntiCrawlTriggered(f"[videoshot_img] HTTP {s_resp.status_code}")
        s_resp.raise_for_status()
        sheet_imgs[s_idx] = Image.open(io.BytesIO(s_resp.content)).convert("RGB")

    frames: list[tuple[float, Image.Image]] = []
    for idx in picked_indices:
        s_idx = idx // per_sheet
        if s_idx not in sheet_imgs:
            continue
        local_idx = idx % per_sheet
        row = local_idx // x_len
        col = local_idx % x_len
        left = col * x_size
        top = row * y_size
        crop = sheet_imgs[s_idx].crop((left, top, left + x_size, top + y_size))
        ts = timestamps_all[idx] if idx < len(timestamps_all) else (duration * idx / max(1, total_frames - 1))
        frames.append((ts, crop))

    meta = {
        "sprite_frame_size": f"{x_size}x{y_size}",
        "total_sprite_frames": total_frames,
    }
    return frames, meta


def process_one_video(
    session: requests.Session,
    bvid: str,
    out_dir: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    allow_hd: bool,
    max_hd_duration: int,
    max_hd_mb: int,
    delay: float,
    known_duration: float | None = None,
) -> dict[str, Any]:
    out_path = out_dir / f"{bvid}.jpg"
    record: dict[str, Any] = {
        "bvid": bvid,
        "frame_sheet_path": str(out_path),
        "visual_source": None,
        "resolution": None,
        "duration_sec": known_duration,
        "cuts_per_min": None,
        "scene_cuts": None,
        "silence_ratio": None,
        "timestamps": [],
        "status": "pending",
        "error": None,
    }

    info = fetch_video_info(session, bvid)
    cid = int(info["cid"])
    duration = float(info.get("duration") or known_duration or 0.0)
    dim = info.get("dimension") or {}
    record["duration_sec"] = duration
    record["title"] = info.get("title")
    record["resolution"] = f"{dim.get('width', 0)}x{dim.get('height', 0)}"
    time.sleep(delay)

    hd_error: str | None = None
    if allow_hd and 0 < duration <= max_hd_duration:
        tmp_mp4 = TEMP_DIR / f"{bvid}.mp4"
        try:
            max_bytes = max_hd_mb * 1024 * 1024
            stream_info = fetch_playurl_mp4(session, bvid, cid, high_quality=True)
            time.sleep(delay)
            # If 720p stream is larger than max_hd_mb, fall back to lightweight 360p/480p HTML5 stream
            if stream_info and stream_info.get("size", 0) > max_bytes:
                stream_info_low = fetch_playurl_mp4(session, bvid, cid, high_quality=False)
                time.sleep(delay)
                if stream_info_low and stream_info_low.get("url"):
                    stream_info = stream_info_low
            if stream_info and stream_info.get("url"):
                size_bytes = stream_info.get("size", 0)
                if size_bytes == 0 or size_bytes <= max_bytes:
                    download_stream(session, stream_info["url"], bvid, tmp_mp4, max_bytes=max_bytes)
                    probe = probe_video(ffprobe_bin, tmp_mp4)
                    actual_dur = probe["duration"] or duration
                    metrics = measure_ffmpeg_metrics(ffmpeg_bin, tmp_mp4, actual_dur)
                    ts_list = compute_9_timestamps(actual_dur)
                    frames = extract_hd_frames(ffmpeg_bin, tmp_mp4, ts_list)
                    if len(frames) >= 6:
                        res_str = f"{probe['width']}x{probe['height']}"
                        sil_pct = (
                            f"{metrics['silence_ratio'] * 100:.1f}%"
                            if metrics["silence_ratio"] is not None
                            else "N/A"
                        )
                        cpm_str = (
                            f"{metrics['cuts_per_min']:.1f}/min"
                            if metrics["cuts_per_min"] is not None
                            else "N/A"
                        )
                        header = (
                            f"{bvid} | HD_STREAM {res_str} | {actual_dur:.1f}s | "
                            f"cuts: {cpm_str} ({metrics['scene_cuts']}) | silence: {sil_pct}"
                        )
                        build_contact_sheet(frames, header, out_path, cols=3, rows=3, tile_w=640, tile_h=360)
                        record.update(
                            {
                                "visual_source": "hd_stream_frames",
                                "resolution": res_str,
                                "duration_sec": round(actual_dur, 2),
                                "cuts_per_min": metrics["cuts_per_min"],
                                "scene_cuts": metrics["scene_cuts"],
                                "silence_ratio": metrics["silence_ratio"],
                                "timestamps": [round(t, 2) for t, _ in frames],
                                "status": "ok",
                            }
                        )
                        return record
                    else:
                        hd_error = f"Only extracted {len(frames)} HD frames"
                else:
                    hd_error = f"Stream too large ({size_bytes / 1048576:.1f} MB > {max_hd_mb} MB)"
            else:
                hd_error = "playurl returned no progressive durl"
        except AntiCrawlTriggered:
            raise
        except Exception as exc:
            hd_error = f"HD failed: {exc}"
        finally:
            if tmp_mp4.exists():
                try:
                    tmp_mp4.unlink()
                except Exception:
                    pass

    # Fallback: official Bilibili player videoshot sprite sheet
    try:
        frames, vs_meta = extract_videoshot_frames(session, bvid, duration)
        time.sleep(delay)
        header = (
            f"{bvid} | VIDEOSHOT {vs_meta['sprite_frame_size']} | {duration:.1f}s | "
            f"frames: {len(frames)}/{vs_meta['total_sprite_frames']}"
        )
        build_contact_sheet(frames, header, out_path, cols=3, rows=3, tile_w=480, tile_h=270)
        record.update(
            {
                "visual_source": "bilibili_videoshot",
                "timestamps": [round(t, 2) for t, _ in frames],
                "videoshot_meta": vs_meta,
                "hd_fallback_reason": hd_error,
                "status": "ok",
            }
        )
        return record
    except AntiCrawlTriggered:
        raise
    except Exception as exc:
        record["status"] = "failed"
        record["error"] = f"HD({hd_error}) | Videoshot({exc})"
        return record


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract real Bilibili frames for track 4 (short).")
    parser.add_argument("--test", type=str, help="Test on a single BVID.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Path to raw_short.json")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output frame sheet directory")
    parser.add_argument("--meta-path", type=Path, default=DEFAULT_META_PATH, help="Extraction metadata JSON path")
    parser.add_argument("--hd-limit", type=int, default=60, help="Max number of HD stream extractions")
    parser.add_argument("--max-hd-duration", type=int, default=360, help="Max video duration (s) for HD download")
    parser.add_argument("--max-hd-mb", type=int, default=45, help="Max MP4 download size (MB)")
    parser.add_argument("--delay", type=float, default=0.55, help="Polite delay between API calls (seconds)")
    parser.add_argument("--skip-existing", action="store_true", help="Skip already extracted BVIDs")
    parser.add_argument("--bvids", nargs="*", help="Optional explicit list of BVIDs to process")
    args = parser.parse_args()

    ffmpeg_bin, ffprobe_bin = find_ffmpeg_bins()
    session = requests.Session()

    if args.test:
        out_dir = TEMP_DIR / "test_out"
        rec = process_one_video(
            session=session,
            bvid=args.test.strip(),
            out_dir=out_dir,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            allow_hd=True,
            max_hd_duration=args.max_hd_duration,
            max_hd_mb=args.max_hd_mb,
            delay=args.delay,
        )
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0 if rec["status"] == "ok" else 1

    # Load existing metadata if present
    meta_map: dict[str, Any] = {}
    if args.meta_path.exists():
        try:
            existing = json.loads(args.meta_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                meta_map = existing
        except Exception:
            meta_map = {}

    if args.bvids:
        items = [{"bvid": b.strip()} for b in args.bvids]
    else:
        if not args.input.exists():
            print(f"[ERROR] Input file not found: {args.input}", file=sys.stderr)
            return 1
        items = json.loads(args.input.read_text(encoding="utf-8"))

    hd_count = sum(1 for v in meta_map.values() if v.get("visual_source") == "hd_stream_frames" and v.get("status") == "ok")
    total = len(items)
    print(f"Processing {total} videos (existing ok={sum(1 for v in meta_map.values() if v.get('status')=='ok')}, hd={hd_count})...")

    for i, item in enumerate(items, 1):
        bvid = item["bvid"].strip()
        out_file = args.out_dir / f"{bvid}.jpg"
        if args.skip_existing and bvid in meta_map and meta_map[bvid].get("status") == "ok" and out_file.exists():
            print(f"[{i}/{total}] {bvid} SKIP (cached: {meta_map[bvid].get('visual_source')})")
            continue

        allow_hd = hd_count < args.hd_limit
        try:
            rec = process_one_video(
                session=session,
                bvid=bvid,
                out_dir=args.out_dir,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
                allow_hd=allow_hd,
                max_hd_duration=args.max_hd_duration,
                max_hd_mb=args.max_hd_mb,
                delay=args.delay,
                known_duration=item.get("duration_sec"),
            )
            meta_map[bvid] = rec
            if rec.get("visual_source") == "hd_stream_frames" and rec.get("status") == "ok":
                hd_count += 1
            print(
                f"[{i}/{total}] {bvid} -> {rec['status']} | {rec.get('visual_source')} | "
                f"res={rec.get('resolution')} dur={rec.get('duration_sec')}s "
                f"cuts/m={rec.get('cuts_per_min')} sil={rec.get('silence_ratio')}"
            )
        except AntiCrawlTriggered as exc:
            print(f"[ANTI-CRAWL HALT] {exc}", file=sys.stderr)
            break
        except Exception as exc:
            meta_map[bvid] = {
                "bvid": bvid,
                "frame_sheet_path": str(out_file),
                "status": "failed",
                "error": str(exc),
            }
            print(f"[{i}/{total}] {bvid} -> FAILED: {exc}", file=sys.stderr)

        # Persist incrementally after every video
        args.meta_path.parent.mkdir(parents=True, exist_ok=True)
        args.meta_path.write_text(json.dumps(meta_map, ensure_ascii=False, indent=2), encoding="utf-8")

    args.meta_path.parent.mkdir(parents=True, exist_ok=True)
    args.meta_path.write_text(json.dumps(meta_map, ensure_ascii=False, indent=2), encoding="utf-8")

    ok_n = sum(1 for it in items if meta_map.get(it["bvid"], {}).get("status") == "ok")
    hd_n = sum(1 for it in items if meta_map.get(it["bvid"], {}).get("visual_source") == "hd_stream_frames")
    vs_n = sum(1 for it in items if meta_map.get(it["bvid"], {}).get("visual_source") == "bilibili_videoshot")
    print(f"Done: ok={ok_n}/{total} (hd_stream_frames={hd_n}, bilibili_videoshot={vs_n})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
