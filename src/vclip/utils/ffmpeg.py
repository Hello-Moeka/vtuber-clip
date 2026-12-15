"""FFmpeg / FFprobe discovery, media probing, audio extraction, and safe execution."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel

from vclip.config import AppConfig


class MediaInfo(BaseModel):
    path: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    vcodec: str = ""
    acodec: str = ""


def _candidate_bin_dirs() -> list[Path]:
    dirs: list[Path] = []
    local_tools = Path.cwd() / "tools" / "ffmpeg" / "bin"
    if local_tools.exists():
        dirs.append(local_tools)

    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        winget_root = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
        if winget_root.exists():
            for pkg in sorted(winget_root.glob("Gyan.FFmpeg*")):
                for sub in sorted(pkg.glob("*/bin")):
                    if sub.is_dir():
                        dirs.append(sub)
                bin_direct = pkg / "bin"
                if bin_direct.is_dir():
                    dirs.append(bin_direct)
    return dirs


def _find_binary(name: str, configured: str = "") -> str:
    if configured:
        p = Path(configured)
        if p.exists():
            return str(p)
        resolved = shutil.which(configured)
        if resolved:
            return resolved

    for d in _candidate_bin_dirs():
        exe = d / f"{name}.exe"
        if exe.exists():
            return str(exe)
        plain = d / name
        if plain.exists():
            return str(plain)

    on_path = shutil.which(name)
    if on_path:
        return on_path

    raise FileNotFoundError(
        f"Cannot locate `{name}`. Please install Gyan.FFmpeg or set paths.{name}_bin in config.yaml."
    )


def find_ffmpeg(cfg: AppConfig | None = None) -> str:
    return _find_binary("ffmpeg", cfg.paths.ffmpeg_bin if cfg else "")


def find_ffprobe(cfg: AppConfig | None = None) -> str:
    return _find_binary("ffprobe", cfg.paths.ffprobe_bin if cfg else "")


def run_ffmpeg(
    args: list[str],
    ffmpeg_bin: str | None = None,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_path = ffmpeg_bin or find_ffmpeg()
    cmd = [bin_path, *args]
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        stderr_tail = "\n".join(proc.stderr.splitlines()[-25:])
        raise RuntimeError(
            f"FFmpeg exited with code {proc.returncode}.\nCommand: {' '.join(cmd)}\nStderr:\n{stderr_tail}"
        )
    return proc


def _parse_fps(rate_str: str) -> float:
    if not rate_str or rate_str == "0/0":
        return 30.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d != 0 else 30.0
        except ValueError:
            return 30.0
    try:
        return float(rate_str)
    except ValueError:
        return 30.0


def probe_media(video_path: str | Path, cfg: AppConfig | None = None) -> MediaInfo:
    ffprobe_bin = find_ffprobe(cfg)
    vp = Path(video_path).resolve()
    if not vp.exists():
        raise FileNotFoundError(f"Video file not found: {vp}")

    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(vp),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {vp}: {proc.stderr}")

    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise RuntimeError(f"No video stream found in {vp}")

    duration = float(fmt.get("duration") or vstream.get("duration") or 0.0)
    width = int(vstream.get("width") or 1920)
    height = int(vstream.get("height") or 1080)
    fps = _parse_fps(vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "30/1")

    return MediaInfo(
        path=str(vp),
        duration=duration,
        width=width,
        height=height,
        fps=round(fps, 3),
        has_audio=astream is not None,
        vcodec=str(vstream.get("codec_name") or ""),
        acodec=str(astream.get("codec_name") or "") if astream else "",
    )


def extract_audio_16k(
    video_path: str | Path,
    out_wav: str | Path,
    cfg: AppConfig | None = None,
    force: bool = False,
) -> Path:
    vp = Path(video_path).resolve()
    wp = Path(out_wav).resolve()
    wp.parent.mkdir(parents=True, exist_ok=True)

    if not force and wp.exists() and wp.stat().st_size > 1024 and wp.stat().st_mtime >= vp.stat().st_mtime:
        return wp

    ffmpeg_bin = find_ffmpeg(cfg)
    run_ffmpeg(
        [
            "-y",
            "-i",
            str(vp),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-acodec",
            "pcm_s16le",
            str(wp),
        ],
        ffmpeg_bin=ffmpeg_bin,
    )
    return wp


def check_nvenc(ffmpeg_bin: str) -> bool:
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode == 0 and "h264_nvenc" in proc.stdout


def check_libass(ffmpeg_bin: str) -> bool:
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return False
    return any(line.strip().split()[1:2] == ["ass"] for line in proc.stdout.splitlines() if len(line.strip().split()) >= 2)


def get_filter_complex_script_flag(ffmpeg_bin: str) -> str:
    """Return `-/filter_complex` for FFmpeg >= 7.1 (including 8.x/9.x) else `-filter_complex_script`."""
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-h", "full"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if "-filter_complex_script" in proc.stdout:
        return "-filter_complex_script"
    return "-/filter_complex"
