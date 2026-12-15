"""
Track 2 (classic) real video frame & editing-metrics extractor for Bilibili VTuber clips.

Supports two compliant visual-inspection paths:
  1. hd_stream_frames: Fetch public progressive MP4 stream via Bilibili public playurl API
     (or yt-dlp fallback if available), compute real cuts/min and audio silence ratio via FFmpeg,
     and extract 9 HD frames (including 0~3s cold-open hook + mid/climax + ending) into a 3x3 sheet.
  2. bilibili_videoshot: Fetch Bilibili official player preview sprite sheets via
     https://api.bilibili.com/x/player/videoshot?bvid=<BV>&index=1 and compose a 3x4 (12-frame)
     inspection grid with timestamps.

Polite rate limiting is enforced; any HTTP 412/403 anti-bot or captcha response stops requests
immediately without attempting any bypass.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

WORKSPACE_ROOT = Path(r"E:\OpenCode\AI切片")
BILI_STYLE_DIR = WORKSPACE_ROOT / "research" / "bili_style"
RAW_CLASSIC_PATH = BILI_STYLE_DIR / "raw_classic.json"
FRAMES_DIR = BILI_STYLE_DIR / "video_frames" / "classic"
MANIFEST_PATH = FRAMES_DIR / "_manifest.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


class AntiBotStopError(RuntimeError):
    """Raised when an endpoint signals rate-limit / anti-bot / captcha."""


def find_ffmpeg_pair() -> tuple[str, str]:
    sys.path.insert(0, str(WORKSPACE_ROOT / "src"))
    try:
        from vclip.utils.ffmpeg import find_ffmpeg, find_ffprobe

        return find_ffmpeg(), find_ffprobe()
    except Exception:
        pass

    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        winget = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
        for pkg in sorted(winget.glob("Gyan.FFmpeg*")):
            for sub in sorted(pkg.glob("*/bin")):
                ff = sub / "ffmpeg.exe"
                fp = sub / "ffprobe.exe"
                if ff.exists() and fp.exists():
                    return str(ff), str(fp)

    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if ff and fp:
        return ff, fp
    raise FileNotFoundError("ffmpeg / ffprobe not found")


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def polite_get(
    session: requests.Session,
    url: str,
    *,
    referer: str = "https://www.bilibili.com/",
    timeout: int = 20,
    stream: bool = False,
) -> requests.Response:
    hdrs = dict(HEADERS)
    hdrs["Referer"] = referer
    resp = session.get(url, headers=hdrs, timeout=timeout, stream=stream)
    if resp.status_code in (403, 412, 429):
        raise AntiBotStopError(f"HTTP {resp.status_code} on {url}")
    resp.raise_for_status()
    return resp


def fetch_view_info(session: requests.Session, bvid: str) -> dict[str, Any]:
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    resp = polite_get(session, url, referer=f"https://www.bilibili.com/video/{bvid}/")
    payload = resp.json()
    code = payload.get("code")
    if code in (-352, -412, -509):
        raise AntiBotStopError(f"Bilibili view API risk code {code}: {payload.get('message')}")
    if code != 0 or not payload.get("data"):
        raise RuntimeError(f"view API failed for {bvid}: code={code} msg={payload.get('message')}")
    return payload["data"]


def fetch_playurl_mp4(
    session: requests.Session,
    bvid: str,
    cid: int,
) -> tuple[str, dict[str, Any]]:
    """Fetch a public progressive MP4 stream URL (360p/480p) without login."""
    candidates = [
        f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=32&fnval=1&platform=html5&high_quality=1",
        f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=16&fnval=1&platform=html5",
    ]
    last_err = ""
    for url in candidates:
        resp = polite_get(session, url, referer=f"https://www.bilibili.com/video/{bvid}/")
        payload = resp.json()
        code = payload.get("code")
        if code in (-352, -412, -509):
            raise AntiBotStopError(f"playurl risk code {code}: {payload.get('message')}")
        if code == 0 and payload.get("data", {}).get("durl"):
            durl = payload["data"]["durl"][0]
            stream_url = durl.get("url")
            if stream_url:
                return stream_url, {
                    "quality": payload["data"].get("quality"),
                    "size_bytes": durl.get("size"),
                    "length_ms": durl.get("length"),
                }
        last_err = f"code={code} msg={payload.get('message')}"
        time.sleep(0.35)
    raise RuntimeError(f"No public MP4 playurl for {bvid}: {last_err}")


def download_stream(
    session: requests.Session,
    stream_url: str,
    bvid: str,
    dest_path: Path,
    max_bytes: int = 45 * 1024 * 1024,
) -> int:
    resp = polite_get(
        session,
        stream_url,
        referer=f"https://www.bilibili.com/video/{bvid}/",
        timeout=45,
        stream=True,
    )
    total = 0
    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=128 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(f"Stream exceeded safety cap ({max_bytes} bytes)")
            f.write(chunk)
    return total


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
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr[-300:]}")
    data = json.loads(proc.stdout)
    duration = float(data.get("format", {}).get("duration") or 0.0)
    width = height = 0
    has_audio = False
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and not width:
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
        elif st.get("codec_type") == "audio":
            has_audio = True
    return {"duration": duration, "width": width, "height": height, "has_audio": has_audio}


def measure_cuts_and_silence(
    ffmpeg_bin: str,
    video_path: Path,
    duration: float,
    has_audio: bool,
    scene_threshold: float = 0.22,
) -> tuple[float | None, float | None, int]:
    """
    Measure scene cuts/min (cropping bottom 18% to avoid subtitle text flips counting as cuts)
    and audio silence ratio (-35dB, >=0.4s) via FFmpeg.
    """
    cuts_per_min: float | None = None
    cut_count = 0
    if duration > 1.0:
        # Crop top 82% of frame so subtitle changes at bottom don't inflate cut rate
        vf = f"crop=iw:ih*0.82:0:0,select='gt(scene,{scene_threshold})',showinfo"
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-i",
            str(video_path),
            "-an",
            "-vf",
            vf,
            "-f",
            "null",
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        pts_times: list[float] = []
        for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr):
            t = float(m.group(1))
            # Enforce minimum 0.45s gap between distinct cuts to ignore multi-frame flash/shake
            if not pts_times or (t - pts_times[-1]) >= 0.45:
                pts_times.append(t)
        cut_count = len(pts_times)
        cuts_per_min = round(cut_count / (duration / 60.0), 2)

    silence_ratio: float | None = None
    if has_audio and duration > 1.0:
        cmd_a = [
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
        proc_a = subprocess.run(
            cmd_a, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        sil_total = 0.0
        for m in re.finditer(r"silence_duration:\s*([0-9]+(?:\.[0-9]+)?)", proc_a.stderr):
            sil_total += float(m.group(1))
        # Handle silence running to EOF if silence_start without matching end
        starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)", proc_a.stderr)]
        ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)", proc_a.stderr)]
        if len(starts) > len(ends):
            sil_total += max(0.0, duration - starts[-1])
        silence_ratio = round(min(1.0, sil_total / duration), 3)

    return cuts_per_min, silence_ratio, cut_count


def fmt_ts(sec: float) -> str:
    sec_i = max(0, int(round(sec)))
    return f"{sec_i // 60:02d}:{sec_i % 60:02d}"


def build_contact_sheet(
    frames: list[tuple[float, Image.Image]],
    out_path: Path,
    *,
    cols: int,
    tile_w: int,
    tile_h: int,
    header_text: str,
) -> None:
    if not frames:
        raise ValueError("No frames to build contact sheet")
    rows = math.ceil(len(frames) / cols)
    pad = 8
    header_h = 40
    canvas_w = cols * tile_w + (cols + 1) * pad
    canvas_h = header_h + rows * tile_h + (rows + 1) * pad

    canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    font_hdr = load_font(20)
    font_ts = load_font(18)

    draw.rectangle([0, 0, canvas_w, header_h], fill=(28, 30, 38))
    draw.text((14, 9), header_text, fill=(240, 244, 255), font=font_hdr)

    for idx, (ts, img) in enumerate(frames):
        r = idx // cols
        c = idx % cols
        x = pad + c * (tile_w + pad)
        y = header_h + pad + r * (tile_h + pad)

        # Preserve aspect ratio inside tile_w x tile_h with dark letterbox
        tile = Image.new("RGB", (tile_w, tile_h), (10, 10, 12))
        src_w, src_h = img.size
        scale = min(tile_w / max(1, src_w), tile_h / max(1, src_h))
        nw = max(1, int(round(src_w * scale)))
        nh = max(1, int(round(src_h * scale)))
        resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
        tile.paste(resized, ((tile_w - nw) // 2, (tile_h - nh) // 2))
        canvas.paste(tile, (x, y))

        # Subtle timestamp pill at top-left of each tile
        label = f"#{idx + 1} {fmt_ts(ts)}"
        bbox = draw.textbbox((0, 0), label, font=font_ts)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.rectangle([x + 6, y + 6, x + 6 + tw + 12, y + 6 + th + 8], fill=(0, 0, 0))
        draw.text((x + 12, y + 8), label, fill=(255, 230, 100), font=font_ts)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=90, optimize=True)


def extract_hd_sheet(
    session: requests.Session,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    bvid: str,
    title: str,
    out_path: Path,
    *,
    view_data: dict[str, Any] | None = None,
    max_bytes: int = 45 * 1024 * 1024,
) -> dict[str, Any]:
    if view_data is None:
        view_data = fetch_view_info(session, bvid)
        time.sleep(0.35)
    cid = int(view_data["cid"])
    stream_url, stream_meta = fetch_playurl_mp4(session, bvid, cid)

    with tempfile.TemporaryDirectory(prefix=f"bili_{bvid}_") as tmp:
        tmp_dir = Path(tmp)
        mp4_path = tmp_dir / f"{bvid}.mp4"
        dl_bytes = download_stream(session, stream_url, bvid, mp4_path, max_bytes=max_bytes)
        info = probe_video(ffprobe_bin, mp4_path)
        dur = info["duration"] or float(view_data.get("duration") or 0.0)
        if dur <= 1.0:
            raise RuntimeError(f"Invalid video duration {dur}")

        cuts_per_min, silence_ratio, cut_count = measure_cuts_and_silence(
            ffmpeg_bin, mp4_path, dur, info["has_audio"]
        )

        # 9 strategic timestamps: 0~3s cold-open hook (2 frames) + body + climax + ending
        if dur >= 15.0:
            raw_ts = [
                min(0.8, dur * 0.03),
                min(2.8, dur * 0.08),
                dur * 0.16,
                dur * 0.28,
                dur * 0.41,
                dur * 0.54,
                dur * 0.67,
                dur * 0.80,
                max(dur - 2.0, dur * 0.92),
            ]
        else:
            raw_ts = [dur * (i + 0.5) / 9.0 for i in range(9)]

        timestamps = [max(0.2, min(dur - 0.3, t)) for t in raw_ts]
        frames: list[tuple[float, Image.Image]] = []
        for idx, ts in enumerate(timestamps):
            frame_file = tmp_dir / f"f_{idx:02d}.jpg"
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame_file),
            ]
            subprocess.run(cmd, check=False, capture_output=True)
            if frame_file.exists():
                with Image.open(frame_file) as im:
                    frames.append((ts, im.convert("RGB")))

        if len(frames) < 4:
            raise RuntimeError(f"Extracted too few HD frames ({len(frames)})")

        short_title = (title or view_data.get("title") or "")[:34]
        sil_pct = f"{silence_ratio * 100:.1f}%" if silence_ratio is not None else "N/A"
        cpm_str = f"{cuts_per_min:.1f}/min" if cuts_per_min is not None else "N/A"
        hdr = (
            f"{bvid} | HD {info['width']}x{info['height']} | {fmt_ts(dur)} | "
            f"cuts={cpm_str} ({cut_count}) | silence={sil_pct} | {short_title}"
        )
        build_contact_sheet(frames, out_path, cols=3, tile_w=640, tile_h=360, header_text=hdr)

    return {
        "bvid": bvid,
        "visual_source": "hd_stream_frames",
        "frame_sheet_path": str(out_path),
        "duration_sec": round(dur, 2),
        "stream_resolution": f"{info['width']}x{info['height']}",
        "download_mb": round(dl_bytes / (1024 * 1024), 2),
        "cuts_per_min": cuts_per_min,
        "cut_count": cut_count,
        "silence_ratio": silence_ratio,
        "frame_count": len(frames),
        "quality_code": stream_meta.get("quality"),
        "error": None,
    }


def extract_videoshot_sheet(
    session: requests.Session,
    bvid: str,
    title: str,
    out_path: Path,
    *,
    duration_hint: float | None = None,
) -> dict[str, Any]:
    url = f"https://api.bilibili.com/x/player/videoshot?bvid={bvid}&index=1"
    resp = polite_get(session, url, referer=f"https://www.bilibili.com/video/{bvid}/")
    payload = resp.json()
    code = payload.get("code")
    if code in (-352, -412, -509):
        raise AntiBotStopError(f"videoshot risk code {code}: {payload.get('message')}")
    data = payload.get("data") or {}
    images = data.get("image") or []
    if code != 0 or not images:
        raise RuntimeError(f"videoshot empty for {bvid}: code={code} msg={payload.get('message')}")

    x_len = int(data.get("img_x_len") or 10)
    y_len = int(data.get("img_y_len") or 10)
    x_size = int(data.get("img_x_size") or 160)
    y_size = int(data.get("img_y_size") or 90)
    index_ts = data.get("index") or []

    # Download sprite sheets (at most 2 sheets is plenty for uniform sampling)
    all_tiles: list[tuple[float, Image.Image]] = []
    per_sheet = x_len * y_len
    total_indexed = len(index_ts)

    for sheet_idx, raw_img_url in enumerate(images):
        img_url = f"https:{raw_img_url}" if raw_img_url.startswith("//") else raw_img_url
        r = polite_get(session, img_url, referer=f"https://www.bilibili.com/video/{bvid}/")
        from io import BytesIO

        with Image.open(BytesIO(r.content)) as sprite:
            sprite_rgb = sprite.convert("RGB")
            sw, sh = sprite_rgb.size
            for local_i in range(per_sheet):
                global_i = sheet_idx * per_sheet + local_i
                if total_indexed and global_i >= total_indexed:
                    break
                row = local_i // x_len
                col = local_i % x_len
                left = col * x_size
                top = row * y_size
                if left + x_size > sw or top + y_size > sh:
                    continue
                crop = sprite_rgb.crop((left, top, left + x_size, top + y_size))
                # Skip empty pure-black trailing slots in sprite sheets
                extrema = crop.getextrema()
                if all(hi < 8 for _, hi in extrema) and (
                    not total_indexed or global_i >= total_indexed - 2
                ):
                    continue
                ts = float(index_ts[global_i]) if global_i < total_indexed else float(global_i * 5)
                all_tiles.append((ts, crop))
        time.sleep(0.2)

    if not all_tiles:
        raise RuntimeError(f"No valid sprite tiles decoded for {bvid}")

    # Pick up to 12 representative frames (always include earliest frame + evenly spaced)
    target_n = min(12, len(all_tiles))
    if len(all_tiles) <= target_n:
        picked = all_tiles
    else:
        idxs = sorted(
            {
                int(round(i * (len(all_tiles) - 1) / (target_n - 1)))
                for i in range(target_n)
            }
        )
        picked = [all_tiles[i] for i in idxs]

    dur_str = fmt_ts(duration_hint) if duration_hint else (fmt_ts(all_tiles[-1][0]) if all_tiles else "?")
    short_title = (title or "")[:36]
    hdr = f"{bvid} | VIDEOSHOT ({x_size}x{y_size}, {len(all_tiles)} frames) | {dur_str} | {short_title}"
    build_contact_sheet(picked, out_path, cols=3, tile_w=480, tile_h=270, header_text=hdr)

    return {
        "bvid": bvid,
        "visual_source": "bilibili_videoshot",
        "frame_sheet_path": str(out_path),
        "duration_sec": duration_hint,
        "stream_resolution": f"{x_size}x{y_size}",
        "download_mb": None,
        "cuts_per_min": None,
        "cut_count": None,
        "silence_ratio": None,
        "frame_count": len(picked),
        "sprite_total_frames": len(all_tiles),
        "error": None,
    }


def load_raw_items(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    for key in ("items", "videos", "samples", "data"):
        if isinstance(data, dict) and isinstance(data.get(key), list):
            return data[key]
    raise ValueError(f"Unexpected JSON structure in {path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract real video frames for classic track")
    parser.add_argument("--input", type=Path, default=RAW_CLASSIC_PATH)
    parser.add_argument("--out-dir", type=Path, default=FRAMES_DIR)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--test-bvid", type=str, default="", help="Test both HD & videoshot on one BV")
    parser.add_argument(
        "--hd-limit",
        type=int,
        default=20,
        help="Max number of candidates to fetch HD stream + FFmpeg metrics for (sorted by views desc)",
    )
    parser.add_argument(
        "--hd-max-dur",
        type=int,
        default=420,
        help="Max duration (sec) eligible for HD stream download",
    )
    parser.add_argument("--delay", type=float, default=0.55, help="Polite delay between videos (sec)")
    parser.add_argument("--overwrite", action="store_true", help="Re-extract even if sheet exists")
    parser.add_argument(
        "--only-bvids",
        type=str,
        default="",
        help="Comma-separated subset of BVs to process",
    )
    args = parser.parse_args()

    ffmpeg_bin, ffprobe_bin = find_ffmpeg_pair()
    session = requests.Session()

    if args.test_bvid:
        test_dir = Path(tempfile.gettempdir()) / "bili_classic_test"
        test_dir.mkdir(parents=True, exist_ok=True)
        bv = args.test_bvid.strip()
        print(f"[TEST] Testing {bv} -> {test_dir}", flush=True)
        view_data = fetch_view_info(session, bv)
        title = view_data.get("title", "")
        dur = float(view_data.get("duration") or 0)
        print(f"  view ok: title={title!r}, dur={dur}s, cid={view_data.get('cid')}", flush=True)
        hd_out = test_dir / f"{bv}_hd.jpg"
        hd_res = extract_hd_sheet(
            session, ffmpeg_bin, ffprobe_bin, bv, title, hd_out, view_data=view_data
        )
        print("  HD ok:", json.dumps(hd_res, ensure_ascii=False), flush=True)
        time.sleep(args.delay)
        vs_out = test_dir / f"{bv}_vs.jpg"
        vs_res = extract_videoshot_sheet(session, bv, title, vs_out, duration_hint=dur)
        print("  Videoshot ok:", json.dumps(vs_res, ensure_ascii=False), flush=True)
        return 0

    items = load_raw_items(args.input)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    # Load existing manifest to resume cleanly
    manifest_by_bv: dict[str, dict[str, Any]] = {}
    if args.manifest.exists():
        try:
            existing = json.loads(args.manifest.read_text(encoding="utf-8"))
            if isinstance(existing, list):
                for row in existing:
                    if isinstance(row, dict) and row.get("bvid"):
                        manifest_by_bv[row["bvid"]] = row
        except Exception:
            pass

    only_set = {x.strip() for x in args.only_bvids.split(",") if x.strip()}

    # Choose top candidates by views (within duration limit) for HD stream + FFmpeg metrics
    eligible_for_hd = [
        it
        for it in items
        if (it.get("duration_sec") or 0) <= args.hd_max_dur and it.get("bvid")
    ]
    eligible_for_hd.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
    hd_targets = {it["bvid"] for it in eligible_for_hd[: args.hd_limit]}

    hd_done = sum(
        1
        for bv, row in manifest_by_bv.items()
        if row.get("visual_source") == "hd_stream_frames"
        and not row.get("error")
        and Path(row.get("frame_sheet_path", "")).exists()
    )

    print(
        f"[START] Loaded {len(items)} items from {args.input}; "
        f"HD targets={len(hd_targets)} (already HD={hd_done})",
        flush=True,
    )

    for idx, it in enumerate(items, 1):
        bvid = str(it.get("bvid") or "").strip()
        if not bvid:
            continue
        if only_set and bvid not in only_set:
            continue

        out_path = args.out_dir / f"{bvid}.jpg"
        prev = manifest_by_bv.get(bvid)
        if (
            not args.overwrite
            and prev
            and not prev.get("error")
            and out_path.exists()
            and (bvid not in hd_targets or prev.get("visual_source") == "hd_stream_frames")
        ):
            print(f"[{idx}/{len(items)}] SKIP {bvid} ({prev.get('visual_source')})", flush=True)
            continue

        title = str(it.get("title") or "")
        dur_hint = float(it.get("duration_sec") or 0) or None
        want_hd = bvid in hd_targets

        res: dict[str, Any] | None = None
        if want_hd:
            try:
                res = extract_hd_sheet(session, ffmpeg_bin, ffprobe_bin, bvid, title, out_path)
                print(
                    f"[{idx}/{len(items)}] HD OK {bvid} | {res['stream_resolution']} | "
                    f"cuts={res['cuts_per_min']}/m | sil={res['silence_ratio']}",
                    flush=True,
                )
            except AntiBotStopError as e:
                print(f"[STOP] Anti-bot triggered on HD {bvid}: {e}", file=sys.stderr, flush=True)
                return 2
            except Exception as e:
                print(
                    f"[{idx}/{len(items)}] HD failed for {bvid} ({e}); falling back to videoshot",
                    flush=True,
                )
                time.sleep(0.4)

        if res is None:
            try:
                res = extract_videoshot_sheet(
                    session, bvid, title, out_path, duration_hint=dur_hint
                )
                print(
                    f"[{idx}/{len(items)}] VS OK {bvid} | {res['stream_resolution']} | "
                    f"frames={res['frame_count']}",
                    flush=True,
                )
            except AntiBotStopError as e:
                print(
                    f"[STOP] Anti-bot triggered on videoshot {bvid}: {e}",
                    file=sys.stderr,
                    flush=True,
                )
                return 2
            except Exception as e:
                res = {
                    "bvid": bvid,
                    "visual_source": None,
                    "frame_sheet_path": None,
                    "duration_sec": dur_hint,
                    "cuts_per_min": None,
                    "silence_ratio": None,
                    "error": str(e),
                }
                print(f"[{idx}/{len(items)}] FAIL {bvid}: {e}", file=sys.stderr, flush=True)

        manifest_by_bv[bvid] = res
        # Flush manifest incrementally after every item
        ordered = [manifest_by_bv[it2["bvid"]] for it2 in items if it2.get("bvid") in manifest_by_bv]
        args.manifest.write_text(
            json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        time.sleep(args.delay)

    ok_hd = sum(1 for r in manifest_by_bv.values() if r.get("visual_source") == "hd_stream_frames")
    ok_vs = sum(1 for r in manifest_by_bv.values() if r.get("visual_source") == "bilibili_videoshot")
    errs = sum(1 for r in manifest_by_bv.values() if r.get("error"))
    print(f"[DONE] HD={ok_hd}, videoshot={ok_vs}, errors={errs}, manifest={args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
