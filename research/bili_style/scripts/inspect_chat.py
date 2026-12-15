"""Video-frame extraction & contact-sheet builder for Bilibili VTuber clip visual inspection (Track 1: chat).

Supports two compliant public methods:
1. `hd_stream_frames`: Fetches a lightweight public HTML5 stream via Bilibili public `playurl` API
   (or yt-dlp if available), runs FFmpeg scene-cut & audio-silence analysis, and extracts 9 HD frames
   (including 0-3s cold open, mid beats, ending) into a 3x3 contact sheet.
2. `bilibili_videoshot`: Fetches Bilibili's official public player preview sprite sheets
   (`https://api.bilibili.com/x/player/videoshot?bvid=<BV>&index=1`) and composes a clean 4x3
   contact sheet of 12 real video frames with timestamps.

Strictly polite & compliant: low request rate, stops immediately if HTTP 412 / anti-bot / captcha
codes (-352, -412, -403) are returned. Never bypasses any access control or anti-bot gate.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Ensure project src is importable for find_ffmpeg
PROJECT_ROOT = Path(r"E:\OpenCode\AI切片")
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from vclip.utils.ffmpeg import find_ffmpeg, find_ffprobe  # noqa: E402

BILI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.bilibili.com/",
}

ANTIBOT_CODES = {-352, -412, -403, -509, -799}


class AntiBotStopError(RuntimeError):
    """Raised immediately when Bilibili returns a rate-limit/anti-bot/captcha signal."""


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fmt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m:02d}:{s:04.1f}"


def _check_response_safe(resp: requests.Response, label: str) -> dict[str, Any]:
    if resp.status_code in (403, 412, 429):
        raise AntiBotStopError(f"{label}: HTTP {resp.status_code} (stopping politely)")
    resp.raise_for_status()
    data = resp.json()
    code = data.get("code", 0)
    if code in ANTIBOT_CODES:
        raise AntiBotStopError(f"{label}: Bilibili API code {code} ({data.get('message')})")
    return data


def fetch_video_info(session: requests.Session, bvid: str) -> dict[str, Any]:
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    headers = {**BILI_HEADERS, "Referer": f"https://www.bilibili.com/video/{bvid}/"}
    resp = session.get(url, headers=headers, timeout=15)
    payload = _check_response_safe(resp, f"view({bvid})")
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"view({bvid}) failed: code={payload.get('code')} msg={payload.get('message')}")
    return payload["data"]


def fetch_hd_stream_and_analyze(
    session: requests.Session,
    bvid: str,
    cid: int,
    duration_hint: float,
    title: str,
    out_sheet: Path,
    tmp_dir: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    max_mb: float = 45.0,
) -> dict[str, Any]:
    """Download public HTML5 mp4 stream (<=360p/480p), measure cuts/min & silence, build 3x3 HD sheet."""
    # Try platform=html5 high_quality=1 (720p/480p muxed mp4) then qn=16 (360p muxed mp4)
    stream_url = None
    stream_quality = None
    for qn, hq in [(32, 1), (16, 0)]:
        playurl = (
            f"https://api.bilibili.com/x/player/playurl"
            f"?bvid={bvid}&cid={cid}&qn={qn}&fnval=1&platform=html5&high_quality={hq}"
        )
        headers = {**BILI_HEADERS, "Referer": f"https://www.bilibili.com/video/{bvid}/"}
        resp = session.get(playurl, headers=headers, timeout=15)
        payload = _check_response_safe(resp, f"playurl({bvid})")
        if payload.get("code") == 0 and payload.get("data", {}).get("durl"):
            durl0 = payload["data"]["durl"][0]
            size_mb = (durl0.get("size") or 0) / (1024 * 1024)
            stream_url = durl0.get("url")
            stream_quality = payload["data"].get("quality")
            if stream_url and (size_mb == 0 or size_mb <= max_mb):
                break
            # If high_quality stream is too large, loop will try qn=16 (360p)
            if size_mb > max_mb and qn == 32:
                stream_url = None
                time.sleep(0.3)
                continue

    if not stream_url:
        raise RuntimeError(f"playurl({bvid}) returned no suitable lightweight HTML5 stream")

    tmp_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = tmp_dir / f"{bvid}.mp4"
    dl_headers = {**BILI_HEADERS, "Referer": f"https://www.bilibili.com/video/{bvid}/"}
    try:
        with session.get(stream_url, headers=dl_headers, stream=True, timeout=30) as r:
            if r.status_code in (403, 412, 429):
                raise AntiBotStopError(f"stream_dl({bvid}): HTTP {r.status_code}")
            r.raise_for_status()
            written = 0
            limit_bytes = int(max_mb * 1024 * 1024)
            with open(mp4_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=131072):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > limit_bytes:
                        raise RuntimeError(f"Stream exceeded {max_mb}MB cap for {bvid}")
                    f.write(chunk)

        # Probe actual duration & resolution
        probe = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(mp4_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        pdata = json.loads(probe.stdout)
        vstream = next((s for s in pdata.get("streams", []) if s.get("codec_type") == "video"), {})
        duration = float(pdata.get("format", {}).get("duration") or duration_hint or 1.0)
        width = int(vstream.get("width") or 0)
        height = int(vstream.get("height") or 0)

        # 1. Measure real scene cuts (cuts/min) via FFmpeg scene detector
        # Using scene threshold 0.30 and minimum 0.4s spacing to avoid single-effect double-counting
        scene_proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-i",
                str(mp4_path),
                "-vf",
                "select='gt(scene,0.30)',showinfo",
                "-an",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        pts_times: list[float] = []
        for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", scene_proc.stderr):
            t = float(m.group(1))
            if not pts_times or (t - pts_times[-1]) >= 0.4:
                pts_times.append(t)
        cuts_count = len(pts_times)
        cuts_per_min = round(cuts_count / (duration / 60.0), 2) if duration > 0 else 0.0

        # 2. Measure audio silence ratio via FFmpeg silencedetect
        sil_proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-i",
                str(mp4_path),
                "-af",
                "silencedetect=noise=-35dB:d=0.4",
                "-vn",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        silence_total = 0.0
        for m in re.finditer(r"silence_duration:\s*([0-9]+(?:\.[0-9]+)?)", sil_proc.stderr):
            silence_total += float(m.group(1))
        silence_ratio = round(min(1.0, silence_total / duration), 4) if duration > 0 else 0.0

        # 3. Extract 9 representative HD frames (0.5s, 2.5s, 5.5s, 18%, 35%, 52%, 69%, 84%, end-3s)
        if duration <= 12.0:
            raw_ts = [duration * p for p in (0.04, 0.15, 0.27, 0.39, 0.51, 0.63, 0.75, 0.87, 0.96)]
        else:
            raw_ts = [
                0.5,
                min(2.5, duration * 0.06),
                min(5.5, duration * 0.11),
                duration * 0.20,
                duration * 0.36,
                duration * 0.52,
                duration * 0.68,
                duration * 0.83,
                max(duration - 3.0, duration * 0.93),
            ]
        # Ensure strictly increasing & within [0.1, duration - 0.1]
        timestamps: list[float] = []
        for idx, t in enumerate(raw_ts):
            clamped = max(0.1, min(duration - 0.15, t))
            if timestamps and clamped <= timestamps[-1] + 0.1:
                clamped = min(duration - 0.1, timestamps[-1] + 0.3)
            timestamps.append(round(clamped, 2))

        frames: list[tuple[float, Image.Image]] = []
        for idx, t in enumerate(timestamps):
            frame_file = tmp_dir / f"{bvid}_f{idx}.jpg"
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-ss",
                    f"{t:.2f}",
                    "-i",
                    str(mp4_path),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    str(frame_file),
                ],
                check=True,
                capture_output=True,
            )
            if frame_file.exists():
                with Image.open(frame_file) as im:
                    frames.append((t, im.convert("RGB")))
                frame_file.unlink(missing_ok=True)

        if len(frames) < 4:
            raise RuntimeError(f"Only extracted {len(frames)} frames for {bvid}")

        _compose_contact_sheet(
            frames=frames,
            out_path=out_sheet,
            cols=3,
            tile_w=640,
            tile_h=360,
            header_text=(
                f"{bvid} | HD {width}x{height} | dur={duration:.1f}s | "
                f"cuts/min={cuts_per_min} ({cuts_count}) | silence={silence_ratio*100:.1f}% | {title[:42]}"
            ),
        )

        return {
            "bvid": bvid,
            "visual_source": "hd_stream_frames",
            "frame_sheet_path": str(out_sheet.resolve()),
            "duration_sec_measured": round(duration, 2),
            "stream_resolution": f"{width}x{height}",
            "stream_quality_qn": stream_quality,
            "scene_cuts_count": cuts_count,
            "cuts_per_min": cuts_per_min,
            "silence_ratio": silence_ratio,
            "frame_timestamps": [t for t, _ in frames],
        }
    finally:
        mp4_path.unlink(missing_ok=True)


def fetch_videoshot_contact_sheet(
    session: requests.Session,
    bvid: str,
    duration_hint: float,
    title: str,
    out_sheet: Path,
) -> dict[str, Any]:
    """Fetch official Bilibili player videoshot sprites and compose a 4x3 sharpened contact sheet."""
    url = f"https://api.bilibili.com/x/player/videoshot?bvid={bvid}&index=1"
    headers = {**BILI_HEADERS, "Referer": f"https://www.bilibili.com/video/{bvid}/"}
    resp = session.get(url, headers=headers, timeout=15)
    payload = _check_response_safe(resp, f"videoshot({bvid})")
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"videoshot({bvid}) failed: code={payload.get('code')} msg={payload.get('message')}")

    data = payload["data"]
    images_urls = data.get("image") or []
    if not images_urls:
        raise RuntimeError(f"videoshot({bvid}) has no sprite images")

    x_len = int(data.get("img_x_len") or 10)
    y_len = int(data.get("img_y_len") or 10)
    x_size = int(data.get("img_x_size") or 160)
    y_size = int(data.get("img_y_size") or 90)
    per_sheet = x_len * y_len
    ts_index: list[int] = data.get("index") or []

    # Download sprite sheets (usually 1 sheet for <=100 frames)
    sheets: list[Image.Image] = []
    for raw_url in images_urls:
        img_url = f"https:{raw_url}" if raw_url.startswith("//") else raw_url
        r = session.get(img_url, headers=headers, timeout=20)
        if r.status_code in (403, 412, 429):
            raise AntiBotStopError(f"sprite_dl({bvid}): HTTP {r.status_code}")
        r.raise_for_status()
        sheets.append(Image.open(io.BytesIO(r.content)).convert("RGB"))
        time.sleep(0.15)

    total_slots = len(ts_index) if ts_index else len(sheets) * per_sheet
    # Filter out trailing empty black tiles if ts_index is absent
    def _crop_frame(slot_idx: int) -> Image.Image:
        sheet_i = slot_idx // per_sheet
        local_i = slot_idx % per_sheet
        row = local_i // x_len
        col = local_i % x_len
        left = col * x_size
        top = row * y_size
        return sheets[sheet_i].crop((left, top, left + x_size, top + y_size))

    max_available = min(total_slots, len(sheets) * per_sheet)
    if max_available <= 0:
        raise RuntimeError(f"videoshot({bvid}) empty slots")

    # Build unique-timestamp slot list so duplicate t=0 entries are not double-picked
    valid_slots: list[tuple[int, float]] = []
    seen_ts: set[int] = set()
    for slot_i in range(max_available):
        if slot_i < len(ts_index):
            t_val = int(ts_index[slot_i])
            if t_val in seen_ts and len(valid_slots) > 0:
                continue
            seen_ts.add(t_val)
            valid_slots.append((slot_i, float(t_val)))
        else:
            est = (slot_i / max(1, max_available - 1)) * (duration_hint or 100.0)
            valid_slots.append((slot_i, est))

    avail_n = len(valid_slots)
    target_count = min(12, avail_n)
    if avail_n <= 12:
        chosen_pos = list(range(avail_n))
    else:
        # Always include first 3 distinct frames (opening/cold open), then 9 evenly spaced through end
        chosen_pos = [0, 1, 2]
        remaining = target_count - len(chosen_pos)
        start_i = 3
        end_i = avail_n - 1
        for k in range(remaining):
            pos = start_i + round(k * (end_i - start_i) / max(1, remaining - 1))
            if pos not in chosen_pos:
                chosen_pos.append(pos)
        chosen_pos = sorted(set(chosen_pos))
        cursor = 0
        while len(chosen_pos) < target_count and cursor < avail_n:
            if cursor not in chosen_pos:
                chosen_pos.append(cursor)
            cursor += 1
        chosen_pos.sort()

    frames: list[tuple[float, Image.Image]] = []
    for pos in chosen_pos:
        slot_idx, t = valid_slots[pos]
        tile = _crop_frame(slot_idx)
        frames.append((t, tile))

    # Upscale 3x (480x270) with mild sharpen for clear visual reading
    upscaled: list[tuple[float, Image.Image]] = []
    for t, tile in frames:
        up = tile.resize((480, 270), Image.Resampling.LANCZOS)
        up = up.filter(ImageFilter.UnsharpMask(radius=1.0, percent=70, threshold=2))
        upscaled.append((t, up))

    _compose_contact_sheet(
        frames=upscaled,
        out_path=out_sheet,
        cols=4,
        tile_w=480,
        tile_h=270,
        header_text=(
            f"{bvid} | VIDEOSHOT ({x_size}x{y_size}->480x270, n={len(upscaled)}/{max_available}) | "
            f"dur={duration_hint:.0f}s | {title[:44]}"
        ),
    )

    return {
        "bvid": bvid,
        "visual_source": "bilibili_videoshot",
        "frame_sheet_path": str(out_sheet.resolve()),
        "duration_sec_measured": round(float(duration_hint or (ts_index[-1] if ts_index else 0)), 2),
        "sprite_tile_size": f"{x_size}x{y_size}",
        "total_sprite_frames": max_available,
        "cuts_per_min": None,
        "silence_ratio": None,
        "frame_timestamps": [round(t, 1) for t, _ in upscaled],
    }


def _compose_contact_sheet(
    frames: list[tuple[float, Image.Image]],
    out_path: Path,
    cols: int,
    tile_w: int,
    tile_h: int,
    header_text: str,
) -> None:
    rows = math.ceil(len(frames) / cols)
    header_h = 46
    pad = 6
    canvas_w = cols * tile_w + (cols + 1) * pad
    canvas_h = header_h + rows * tile_h + (rows + 1) * pad

    canvas = Image.new("RGB", (canvas_w, canvas_h), (20, 22, 28))
    draw = ImageDraw.Draw(canvas)
    header_font = _load_font(22)
    badge_font = _load_font(20)

    draw.rectangle([(0, 0), (canvas_w, header_h)], fill=(30, 34, 44))
    draw.text((14, 10), header_text, fill=(245, 245, 245), font=header_font)

    for idx, (ts, im) in enumerate(frames):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tile_w + pad)
        y0 = header_h + pad + r * (tile_h + pad)
        # Preserve aspect ratio inside tile_w x tile_h with dark letterbox so we never distort!
        iw, ih = im.size
        scale = min(tile_w / iw, tile_h / ih)
        nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
        resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
        tile_bg = Image.new("RGB", (tile_w, tile_h), (10, 10, 14))
        tile_bg.paste(resized, ((tile_w - nw) // 2, (tile_h - nh) // 2))
        canvas.paste(tile_bg, (x0, y0))

        # Timestamp tag in top-left corner
        tag = f"#{idx+1} {_fmt_ts(ts)}"
        bbox = draw.textbbox((0, 0), tag, font=badge_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.rectangle([(x0 + 4, y0 + 4), (x0 + 14 + tw, y0 + 10 + th)], fill=(0, 0, 0))
        draw.text((x0 + 9, y0 + 6), tag, fill=(255, 230, 80), font=badge_font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=90, optimize=True)


def process_single_bvid(
    session: requests.Session,
    bvid: str,
    mode: str,
    out_dir: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    title_hint: str = "",
    duration_hint: float = 0.0,
) -> dict[str, Any]:
    out_sheet = out_dir / f"{bvid}.jpg"
    tmp_dir = out_dir / "_tmp_streams"

    if mode == "hd":
        info = fetch_video_info(session, bvid)
        cid = int(info["cid"])
        dur = float(info.get("duration") or duration_hint or 0)
        title = title_hint or str(info.get("title") or "")
        time.sleep(0.35)
        try:
            return fetch_hd_stream_and_analyze(
                session=session,
                bvid=bvid,
                cid=cid,
                duration_hint=dur,
                title=title,
                out_sheet=out_sheet,
                tmp_dir=tmp_dir,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
            )
        except AntiBotStopError:
            raise
        except Exception as e:
            print(f"[WARN] HD stream failed for {bvid} ({e}); falling back to videoshot.", file=sys.stderr)
            time.sleep(0.5)
            res = fetch_videoshot_contact_sheet(
                session=session,
                bvid=bvid,
                duration_hint=dur,
                title=title,
                out_sheet=out_sheet,
            )
            res["hd_fallback_reason"] = str(e)
            return res
    else:
        return fetch_videoshot_contact_sheet(
            session=session,
            bvid=bvid,
            duration_hint=duration_hint,
            title=title_hint,
            out_sheet=out_sheet,
        )


def run_batch(
    input_json: Path,
    out_dir: Path,
    hd_count: int,
    delay: float,
    force: bool,
    only_bvids: set[str] | None = None,
) -> None:
    items = json.loads(input_json.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        raise ValueError(f"Expected JSON array in {input_json}")
    if only_bvids:
        items = [it for it in items if it.get("bvid") in only_bvids]

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "_extract_manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    ffmpeg_bin = find_ffmpeg()
    ffprobe_bin = find_ffprobe()

    # Pick top `hd_count` candidates for HD stream analysis (prefer high views/like_rate and reasonable duration <= 360s)
    def _hd_priority(it: dict[str, Any]) -> tuple[int, float]:
        dur = float(it.get("duration_sec") or 999)
        views = float(it.get("views") or 0)
        like_rate = float(it.get("like_rate") or 0)
        short_bonus = 1 if 25 <= dur <= 360 else 0
        score = math.log10(max(views, 10.0)) * (1.0 + like_rate * 5.0)
        return (short_bonus, score)

    ranked = sorted(items, key=_hd_priority, reverse=True)
    hd_bvids = {it["bvid"] for it in ranked[:hd_count]}

    session = requests.Session()
    ok_hd = 0
    ok_vs = 0
    failed = 0

    for i, item in enumerate(items, 1):
        bvid = item["bvid"]
        title = item.get("title", "")
        dur = float(item.get("duration_sec") or 0)
        target_mode = "hd" if bvid in hd_bvids else "videoshot"
        out_sheet = out_dir / f"{bvid}.jpg"

        if (
            not force
            and bvid in manifest
            and not manifest[bvid].get("error")
            and out_sheet.exists()
            and out_sheet.stat().st_size > 10000
        ):
            # Upgrade to HD if previously videoshot and now selected for HD
            if not (target_mode == "hd" and manifest[bvid].get("visual_source") != "hd_stream_frames"):
                src = manifest[bvid].get("visual_source")
                if src == "hd_stream_frames":
                    ok_hd += 1
                else:
                    ok_vs += 1
                print(f"[{i}/{len(items)}] SKIP cached {bvid} ({src})")
                continue

        print(f"[{i}/{len(items)}] Processing {bvid} (mode={target_mode}, dur={dur}s)...")
        try:
            res = process_single_bvid(
                session=session,
                bvid=bvid,
                mode=target_mode,
                out_dir=out_dir,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
                title_hint=title,
                duration_hint=dur,
            )
            manifest[bvid] = res
            if res["visual_source"] == "hd_stream_frames":
                ok_hd += 1
                print(
                    f"  -> HD OK: {res['stream_resolution']} cuts/min={res['cuts_per_min']} "
                    f"silence={res['silence_ratio']}"
                )
            else:
                ok_vs += 1
                print(f"  -> VIDEOSHOT OK: {res['total_sprite_frames']} frames")
        except AntiBotStopError as e:
            print(f"[STOP] Anti-bot/rate-limit signal: {e}", file=sys.stderr)
            manifest[bvid] = {"bvid": bvid, "error": str(e)}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            raise SystemExit(2)
        except Exception as e:
            failed += 1
            print(f"  -> FAIL {bvid}: {e}", file=sys.stderr)
            manifest[bvid] = {"bvid": bvid, "error": str(e)}

        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(delay)

    print(f"\nDONE! HD={ok_hd}, VIDEOSHOT={ok_vs}, FAILED={failed}, manifest={manifest_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract real Bilibili video frames for Track 1 (chat).")
    parser.add_argument(
        "--input",
        type=Path,
        default=Path(r"E:\OpenCode\AI切片\research\bili_style\raw_chat.json"),
        help="Path to raw_chat.json",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(r"E:\OpenCode\AI切片\research\bili_style\video_frames\chat"),
        help="Directory for contact sheets",
    )
    parser.add_argument("--hd-count", type=int, default=20, help="Number of top videos for HD stream + FFmpeg analysis")
    parser.add_argument("--delay", type=float, default=0.6, help="Polite delay (seconds) between videos")
    parser.add_argument("--force", action="store_true", help="Re-extract even if cached")
    parser.add_argument("--bvids", type=str, default="", help="Optional comma-separated subset of BVIDs to process")
    parser.add_argument("--test-bvid", type=str, default="", help="Test a single BVID")
    parser.add_argument("--test-mode", choices=["hd", "videoshot"], default="hd", help="Mode for --test-bvid")
    args = parser.parse_args()

    if args.test_bvid:
        ffmpeg_bin = find_ffmpeg()
        ffprobe_bin = find_ffprobe()
        session = requests.Session()
        res = process_single_bvid(
            session=session,
            bvid=args.test_bvid,
            mode=args.test_mode,
            out_dir=args.out_dir / "_selftest",
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    only_bvids = {b.strip() for b in args.bvids.split(",") if b.strip()} if args.bvids else None
    run_batch(
        input_json=args.input,
        out_dir=args.out_dir,
        hd_count=args.hd_count,
        delay=args.delay,
        force=args.force,
        only_bvids=only_bvids,
    )


if __name__ == "__main__":
    main()
