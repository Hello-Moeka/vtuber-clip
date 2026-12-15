"""Real video frame extraction, FFmpeg pacing metrics, and contact-sheet builder for track: collab.

Compliant, polite-rate-limited Bilibili video visual inspection script:
- Preferred path (`hd_stream_frames`): uses Bilibili public `view` + `playurl` (mp4 progressive 360p/480p)
  to download a short clip to a temp dir, runs FFmpeg scene-cut detection (`cuts_per_min`) and
  `silencedetect` (`silence_ratio`), extracts 9 HD frames (including 0-3s cold open + body + ending),
  and builds a 3x3 annotated contact sheet at `research/bili_style/video_frames/collab/<bvid>.jpg`.
- Fallback / bulk path (`bilibili_videoshot`): uses Bilibili official player preview sprite endpoint
  `https://api.bilibili.com/x/player/videoshot?bvid=<BV>&index=1` (no login required), slices 12
  representative frames (4x3 grid) with timestamps and saves to `<bvid>.jpg`.
- Strict anti-bot compliance: immediately aborts an endpoint if HTTP 412/403 or Bilibili risk codes
  (-352 / -412) are returned; never attempts any bypass.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

WORKSPACE_ROOT = Path(r"E:\OpenCode\AI切片")
BILI_STYLE_DIR = WORKSPACE_ROOT / "research" / "bili_style"
FRAMES_DIR = BILI_STYLE_DIR / "video_frames" / "collab"
TMP_DIR = FRAMES_DIR / "_tmp"
METRICS_CACHE = FRAMES_DIR / "_metrics_collab.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

RISK_CODES = {-352, -412, -403}


class AntiBotStopError(RuntimeError):
    """Raised when Bilibili returns a rate-limit/risk-control signal."""


def find_ffmpeg_bin(name: str = "ffmpeg") -> str:
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        winget_root = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
        if winget_root.exists():
            for pkg in sorted(winget_root.glob("Gyan.FFmpeg*")):
                for sub in sorted(pkg.glob("*/bin")):
                    exe = sub / f"{name}.exe"
                    if exe.exists():
                        return str(exe)
                exe = pkg / "bin" / f"{name}.exe"
                if exe.exists():
                    return str(exe)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Cannot locate {name}")


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def format_ts(sec: float) -> str:
    sec_i = max(0, int(round(sec)))
    m, s = divmod(sec_i, 60)
    return f"{m:02d}:{s:02d}"


def check_response_safety(resp: requests.Response, label: str) -> None:
    if resp.status_code in (403, 412, 429):
        raise AntiBotStopError(f"{label} returned HTTP {resp.status_code}; stopping politely.")


def get_video_meta(session: requests.Session, bvid: str) -> dict[str, Any]:
    url = "https://api.bilibili.com/x/web-interface/view"
    resp = session.get(url, params={"bvid": bvid}, headers=HEADERS, timeout=15)
    check_response_safety(resp, f"view({bvid})")
    data = resp.json()
    code = data.get("code")
    if code in RISK_CODES:
        raise AntiBotStopError(f"view({bvid}) returned code {code}: {data.get('message')}")
    if code != 0:
        raise RuntimeError(f"view({bvid}) failed: code={code}, msg={data.get('message')}")
    d = data["data"]
    return {
        "bvid": d.get("bvid", bvid),
        "aid": d.get("aid"),
        "cid": d.get("cid"),
        "title": d.get("title", ""),
        "duration": int(d.get("duration") or 0),
        "owner": (d.get("owner") or {}).get("name", ""),
        "stat": d.get("stat") or {},
    }


def get_playurl_mp4(session: requests.Session, bvid: str, cid: int) -> tuple[str | None, int | None]:
    """Fetch public progressive MP4 stream URL (no login needed for 360p/480p html5/durl)."""
    # Prefer qn=32 (480p) or qn=64 (720p if <=40MB) progressive MP4 via platform=html5
    attempts = [
        {"bvid": bvid, "cid": cid, "qn": 64, "fnval": 1, "platform": "html5", "high_quality": 1},
        {"bvid": bvid, "cid": cid, "qn": 32, "fnval": 1, "platform": "html5"},
        {"bvid": bvid, "cid": cid, "qn": 16, "fnval": 1, "platform": "html5"},
    ]
    url = "https://api.bilibili.com/x/player/playurl"
    for params in attempts:
        resp = session.get(url, params=params, headers=HEADERS, timeout=15)
        check_response_safety(resp, f"playurl({bvid})")
        data = resp.json()
        code = data.get("code")
        if code in RISK_CODES:
            raise AntiBotStopError(f"playurl({bvid}) returned code {code}: {data.get('message')}")
        if code != 0:
            continue
        d = data.get("data") or {}
        durl = d.get("durl") or []
        if durl and durl[0].get("url"):
            size = int(durl[0].get("size") or 0)
            # If high_quality=1 returned a huge file (>45MB), fall through to smaller qn=32/16
            if size > 45 * 1024 * 1024 and params.get("high_quality"):
                time.sleep(0.3)
                continue
            return durl[0]["url"], d.get("quality")
        time.sleep(0.3)
    return None, None


def download_stream(session: requests.Session, stream_url: str, out_path: Path, max_mb: float = 45.0) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stream_headers = dict(HEADERS)
    stream_headers["Referer"] = "https://www.bilibili.com/"
    with session.get(stream_url, headers=stream_headers, stream=True, timeout=30) as resp:
        check_response_safety(resp, "stream_download")
        if resp.status_code != 200:
            return False
        content_len = int(resp.headers.get("Content-Length") or 0)
        if content_len > max_mb * 1024 * 1024:
            return False
        downloaded = 0
        with open(out_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > max_mb * 1024 * 1024:
                    return False
                f.write(chunk)
    return out_path.exists() and out_path.stat().st_size > 10000


def analyze_video_ffmpeg(ffmpeg_bin: str, ffprobe_bin: str, video_path: Path) -> dict[str, Any]:
    """Measure real duration, resolution, cuts_per_min (scene>0.30), and audio silence ratio."""
    probe_cmd = [
        ffprobe_bin, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(video_path),
    ]
    p = subprocess.run(probe_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    info = json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else {}
    vstream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    duration = float((info.get("format") or {}).get("duration") or vstream.get("duration") or 0.0)
    width = int(vstream.get("width") or 0)
    height = int(vstream.get("height") or 0)

    # 1) Scene cuts (threshold 0.30)
    scene_cmd = [
        ffmpeg_bin, "-hide_banner", "-i", str(video_path),
        "-vf", "select='gt(scene,0.30)',showinfo",
        "-an", "-f", "null", "-",
    ]
    sp = subprocess.run(scene_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    pts_matches = re.findall(r"pts_time:([0-9.]+)", sp.stderr)
    # Deduplicate cuts within 0.35s to avoid flash/transition double-counting
    cut_times: list[float] = []
    for m in pts_matches:
        t = float(m)
        if not cut_times or (t - cut_times[-1]) >= 0.35:
            cut_times.append(t)
    cuts_count = len(cut_times)
    cuts_per_min = round(cuts_count / (duration / 60.0), 2) if duration > 5 else None

    # 2) Audio silence ratio (-32dB for >= 0.4s)
    sil_cmd = [
        ffmpeg_bin, "-hide_banner", "-i", str(video_path),
        "-vn", "-af", "silencedetect=noise=-32dB:d=0.4",
        "-f", "null", "-",
    ]
    ap = subprocess.run(sil_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    sil_durs = [float(x) for x in re.findall(r"silence_duration:\s*([0-9.]+)", ap.stderr)]
    total_silence = sum(sil_durs)
    silence_ratio = round(min(1.0, total_silence / duration), 4) if duration > 1 else None

    return {
        "duration_sec": round(duration, 2),
        "width": width,
        "height": height,
        "scene_cuts_count": cuts_count,
        "cuts_per_min": cuts_per_min,
        "silence_sec": round(total_silence, 2),
        "silence_ratio": silence_ratio,
    }


def extract_hd_grid(
    ffmpeg_bin: str,
    video_path: Path,
    duration: float,
    out_jpg: Path,
    bvid: str,
    title: str,
    metrics: dict[str, Any],
) -> None:
    """Extract 9 representative HD frames (0-3s hook + body + ending) and stitch into a 3x3 grid."""
    if duration <= 8:
        timestamps = [round(duration * (i + 0.5) / 9.0, 2) for i in range(9)]
    else:
        # Frames 0 & 1 inspect cold open (0.8s, 2.8s); frames 2..7 cover main body; frame 8 covers ending
        t_start_1 = min(1.0, duration * 0.03)
        t_start_2 = min(3.2, duration * 0.08)
        t_end = max(duration - 3.0, duration * 0.94)
        body_fracs = [0.16, 0.29, 0.42, 0.55, 0.68, 0.81]
        timestamps = [round(t_start_1, 2), round(t_start_2, 2)]
        timestamps.extend(round(duration * f, 2) for f in body_fracs)
        timestamps.append(round(t_end, 2))

    tile_w, tile_h = 640, 360
    frames: list[tuple[float, Image.Image]] = []
    for idx, ts in enumerate(timestamps):
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error",
            "-ss", f"{ts:.2f}", "-i", str(video_path),
            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
        ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and proc.stdout:
            img = Image.open(io.BytesIO(proc.stdout)).convert("RGB")
        else:
            img = Image.new("RGB", (tile_w, tile_h), (24, 24, 28))
        # Preserve aspect ratio with letterbox into 640x360 so vertical/weird aspect ratios are clearly visible!
        img_resized = fit_letterbox(img, tile_w, tile_h)
        frames.append((ts, img_resized))

    header_h = 46
    cols, rows = 3, 3
    canvas = Image.new("RGB", (cols * tile_w, header_h + rows * tile_h), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    title_font = load_font(22)
    badge_font = load_font(20)

    cpm = metrics.get("cuts_per_min")
    sil = metrics.get("silence_ratio")
    res = f"{metrics.get('width', '?')}x{metrics.get('height', '?')}"
    sil_pct = f"{sil * 100:.1f}%" if sil is not None else "N/A"
    cpm_str = f"{cpm:.1f}/min" if cpm is not None else "N/A"
    short_title = (title[:42] + "...") if len(title) > 45 else title
    header_text = (
        f"{bvid} | HD {res} | {format_ts(duration)} | cuts:{cpm_str} | sil:{sil_pct} | {short_title}"
    )
    draw.text((12, 10), header_text, fill=(245, 245, 245), font=title_font)

    for idx, (ts, frame) in enumerate(frames):
        r, c = divmod(idx, cols)
        x0 = c * tile_w
        y0 = header_h + r * tile_h
        canvas.paste(frame, (x0, y0))
        # Grid border
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(55, 55, 65), width=2)
        # Timestamp badge
        label = f"#{idx+1} {format_ts(ts)}"
        draw.rectangle([x0 + 6, y0 + 6, x0 + 118, y0 + 34], fill=(0, 0, 0))
        draw.text((x0 + 12, y0 + 8), label, fill=(255, 230, 80), font=badge_font)

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, format="JPEG", quality=90)


def fit_letterbox(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    w, h = img.size
    if w == target_w and h == target_h:
        return img
    scale = min(target_w / w, target_h / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    bg = Image.new("RGB", (target_w, target_h), (12, 12, 16))
    bg.paste(resized, ((target_w - nw) // 2, (target_h - nh) // 2))
    return bg


def extract_videoshot_grid(
    session: requests.Session,
    bvid: str,
    title: str,
    duration: int,
    out_jpg: Path,
) -> dict[str, Any]:
    """Fetch official Bilibili player videoshot sprites and stitch 12 frames (4x3) into a contact sheet."""
    url = "https://api.bilibili.com/x/player/videoshot"
    resp = session.get(url, params={"bvid": bvid, "index": 1}, headers=HEADERS, timeout=15)
    check_response_safety(resp, f"videoshot({bvid})")
    data = resp.json()
    code = data.get("code")
    if code in RISK_CODES:
        raise AntiBotStopError(f"videoshot({bvid}) returned code {code}")
    if code != 0:
        raise RuntimeError(f"videoshot({bvid}) failed: code={code}, msg={data.get('message')}")
    d = data.get("data") or {}
    images_urls = d.get("image") or []
    if not images_urls:
        raise RuntimeError(f"videoshot({bvid}) has no sprite images")

    x_len = int(d.get("img_x_len") or 10)
    y_len = int(d.get("img_y_len") or 10)
    x_size = int(d.get("img_x_size") or 160)
    y_size = int(d.get("img_y_size") or 90)
    indices = d.get("index") or []

    # Slice all available frames across sprite sheets
    all_tiles: list[tuple[float, Image.Image]] = []
    per_sheet = x_len * y_len
    total_expected = len(indices) if indices else per_sheet * len(images_urls)

    for sheet_idx, raw_url in enumerate(images_urls):
        img_url = "https:" + raw_url if raw_url.startswith("//") else raw_url
        r = session.get(img_url, headers=HEADERS, timeout=20)
        check_response_safety(r, f"videoshot_img({bvid})")
        sheet = Image.open(io.BytesIO(r.content)).convert("RGB")
        for pos in range(per_sheet):
            global_idx = sheet_idx * per_sheet + pos
            if global_idx >= total_expected:
                break
            row, col = divmod(pos, x_len)
            crop_box = (col * x_size, row * y_size, (col + 1) * x_size, (row + 1) * y_size)
            if crop_box[2] > sheet.width or crop_box[3] > sheet.height:
                continue
            tile = sheet.crop(crop_box)
            # Skip pure black trailing slots if indices missing
            if not indices and tile.getbbox() is None:
                continue
            ts = float(indices[global_idx]) if global_idx < len(indices) else (
                duration * global_idx / max(1, total_expected - 1)
            )
            all_tiles.append((ts, tile))

    if not all_tiles:
        raise RuntimeError(f"videoshot({bvid}) yielded 0 frames")

    # Select 12 frames: keep first two frames (cold open) + evenly sampled rest + last frame
    target_n = min(12, len(all_tiles))
    if len(all_tiles) <= 12:
        selected = all_tiles
    else:
        idxs = [0, 1]
        remaining = target_n - 3
        for i in range(1, remaining + 1):
            frac = i / (remaining + 1)
            idxs.append(int(round(2 + frac * (len(all_tiles) - 4))))
        idxs.append(len(all_tiles) - 1)
        # Deduplicate while preserving order
        seen = set()
        uniq = []
        for idx in idxs:
            idx = max(0, min(len(all_tiles) - 1, idx))
            if idx not in seen:
                seen.add(idx)
                uniq.append(idx)
        selected = [all_tiles[i] for i in uniq]

    cols, rows = 4, 3
    tile_w, tile_h = 360, 202
    header_h = 40
    canvas = Image.new("RGB", (cols * tile_w, header_h + rows * tile_h), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    title_font = load_font(18)
    badge_font = load_font(16)

    short_title = (title[:48] + "...") if len(title) > 50 else title
    header_text = (
        f"{bvid} | VIDEOSHOT ({x_size}x{y_size} -> {len(selected)}f) | {format_ts(duration)} | {short_title}"
    )
    draw.text((10, 9), header_text, fill=(245, 245, 245), font=title_font)

    for idx, (ts, tile) in enumerate(selected[:12]):
        r, c = divmod(idx, cols)
        x0 = c * tile_w
        y0 = header_h + r * tile_h
        upscaled = fit_letterbox(tile, tile_w, tile_h)
        canvas.paste(upscaled, (x0, y0))
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(55, 55, 65), width=2)
        label = f"#{idx+1} {format_ts(ts)}"
        draw.rectangle([x0 + 4, y0 + 4, x0 + 96, y0 + 26], fill=(0, 0, 0))
        draw.text((x0 + 8, y0 + 5), label, fill=(130, 235, 255), font=badge_font)

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, format="JPEG", quality=90)
    return {
        "sprite_frame_size": f"{x_size}x{y_size}",
        "total_sprite_frames": len(all_tiles),
        "selected_frames": len(selected),
    }


def process_one(
    session: requests.Session,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    bvid: str,
    title: str = "",
    duration: int = 0,
    prefer_hd: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    out_jpg = FRAMES_DIR / f"{bvid}.jpg"
    if out_jpg.exists() and not force:
        return {"bvid": bvid, "status": "cached", "frame_sheet_path": str(out_jpg)}

    meta = get_video_meta(session, bvid)
    real_title = title or meta["title"]
    real_duration = duration or meta["duration"]
    cid = meta["cid"]

    result: dict[str, Any] = {
        "bvid": bvid,
        "title": real_title,
        "duration_sec": real_duration,
        "frame_sheet_path": str(out_jpg),
        "visual_source": None,
        "cuts_per_min": None,
        "silence_ratio": None,
    }

    if prefer_hd and cid and real_duration <= 960:
        try:
            stream_url, qn = get_playurl_mp4(session, bvid, cid)
            if stream_url:
                tmp_mp4 = TMP_DIR / f"{bvid}.mp4"
                ok = download_stream(session, stream_url, tmp_mp4, max_mb=45.0)
                if ok:
                    metrics = analyze_video_ffmpeg(ffmpeg_bin, ffprobe_bin, tmp_mp4)
                    extract_hd_grid(
                        ffmpeg_bin, tmp_mp4, metrics["duration_sec"] or real_duration,
                        out_jpg, bvid, real_title, metrics,
                    )
                    try:
                        tmp_mp4.unlink(missing_ok=True)
                    except OSError:
                        pass
                    result.update({
                        "visual_source": "hd_stream_frames",
                        "stream_qn": qn,
                        "width": metrics["width"],
                        "height": metrics["height"],
                        "cuts_per_min": metrics["cuts_per_min"],
                        "scene_cuts_count": metrics["scene_cuts_count"],
                        "silence_ratio": metrics["silence_ratio"],
                        "status": "ok",
                    })
                    return result
                else:
                    try:
                        tmp_mp4.unlink(missing_ok=True)
                    except OSError:
                        pass
        except AntiBotStopError:
            raise
        except Exception as e:
            result["hd_error"] = str(e)

    # Fallback to official Bilibili videoshot
    vs_info = extract_videoshot_grid(session, bvid, real_title, real_duration, out_jpg)
    result.update({
        "visual_source": "bilibili_videoshot",
        "videoshot_info": vs_info,
        "status": "ok",
    })
    return result


def parse_duration(val: Any) -> int:
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
        parts = s.split(":")
        try:
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        except ValueError:
            return 0
    return 0


def load_candidates(raw_json: Path) -> list[dict[str, Any]]:
    data = json.loads(raw_json.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    for key in ("items", "videos", "samples", "candidates", "data"):
        if isinstance(data.get(key), list):
            return data[key]
    raise ValueError(f"Unrecognized JSON structure in {raw_json}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract real video frames for collab track.")
    parser.add_argument("--test-bvid", type=str, help="Test a single BVID")
    parser.add_argument("--input", type=Path, default=BILI_STYLE_DIR / "raw_collab.json")
    parser.add_argument("--hd-limit", type=int, default=60, help="Max videos to fetch via HD stream")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--delay", type=float, default=1.0, help="Polite delay between videos (sec)")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--videoshot-only", action="store_true")
    args = parser.parse_args()

    ffmpeg_bin = find_ffmpeg_bin("ffmpeg")
    ffprobe_bin = find_ffmpeg_bin("ffprobe")
    FRAMES_DIR.mkdir(parents=True, exist_ok=True)

    session = requests.Session()

    if args.test_bvid:
        res = process_one(
            session, ffmpeg_bin, ffprobe_bin, args.test_bvid,
            prefer_hd=not args.videoshot_only, force=True,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if not args.input.exists():
        print(f"Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    candidates = load_candidates(args.input)
    existing_metrics: dict[str, Any] = {}
    if METRICS_CACHE.exists():
        try:
            existing_metrics = json.loads(METRICS_CACHE.read_text(encoding="utf-8"))
        except Exception:
            existing_metrics = {}

    hd_done = sum(1 for v in existing_metrics.values() if v.get("visual_source") == "hd_stream_frames")
    slice_items = candidates[args.start : args.start + args.limit]
    print(f"Processing {len(slice_items)} candidates (total in raw={len(candidates)}, already HD={hd_done})")

    for i, item in enumerate(slice_items, 1):
        bvid = item.get("bvid") or item.get("bv") or item.get("id")
        if not bvid:
            continue
        title = item.get("title") or ""
        duration = parse_duration(item.get("duration_sec") or item.get("duration") or 0)
        out_jpg = FRAMES_DIR / f"{bvid}.jpg"
        if out_jpg.exists() and bvid in existing_metrics and not args.force:
            print(f"[{i}/{len(slice_items)}] {bvid} cached ({existing_metrics[bvid].get('visual_source')})")
            continue

        prefer_hd = (not args.videoshot_only) and (hd_done < args.hd_limit)
        try:
            res = process_one(
                session, ffmpeg_bin, ffprobe_bin, bvid,
                title=title, duration=duration, prefer_hd=prefer_hd, force=args.force,
            )
            if res.get("visual_source") == "hd_stream_frames":
                hd_done += 1
            existing_metrics[bvid] = res
            METRICS_CACHE.write_text(json.dumps(existing_metrics, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"[{i}/{len(slice_items)}] {bvid} -> {res.get('visual_source')} "
                f"| cuts/min={res.get('cuts_per_min')} | sil={res.get('silence_ratio')}"
            )
        except AntiBotStopError as e:
            print(f"[STOP] Anti-bot signal encountered on {bvid}: {e}", file=sys.stderr)
            break
        except Exception as e:
            print(f"[{i}/{len(slice_items)}] {bvid} ERROR: {e}", file=sys.stderr)
            existing_metrics[bvid] = {"bvid": bvid, "status": "error", "error": str(e)}
            METRICS_CACHE.write_text(json.dumps(existing_metrics, ensure_ascii=False, indent=2), encoding="utf-8")

        time.sleep(args.delay)

    # Clean empty tmp dir
    if TMP_DIR.exists():
        try:
            shutil.rmtree(TMP_DIR, ignore_errors=True)
        except OSError:
            pass
    print(f"Done. Cached metrics count: {len(existing_metrics)}, HD count: {hd_done}")


if __name__ == "__main__":
    main()
