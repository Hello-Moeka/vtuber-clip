#!/usr/bin/env python3
"""Cross-mode atomic media & font QA tools for the `vtuber-clip` skill.

All subcommands emit structured JSON to stdout for deterministic Agent consumption.
Automatically locates the `vclip` `.venv` interpreter if current Python lacks
`numpy`/`scipy`/`soundfile`/`PIL` (mirroring `run_vclip.py` discovery order).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _is_vclip_repo(path: Path) -> bool:
    pyproj = path / "pyproject.toml"
    if not pyproj.is_file():
        return False
    try:
        head = pyproj.read_text(encoding="utf-8", errors="ignore")[:600]
        return 'name = "vclip"' in head or "name='vclip'" in head
    except OSError:
        return False


def _locate_engine_root(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if p.exists():
            return p
    env_home = os.environ.get("VCLIP_HOME", "").strip()
    if env_home:
        ep = Path(env_home).expanduser().resolve()
        if ep.exists():
            return ep
    cwd = Path.cwd().resolve()
    for anc in (cwd, *cwd.parents):
        if _is_vclip_repo(anc):
            return anc
    skill_dir = Path(__file__).resolve().parent.parent
    cfg_file = skill_dir / "engine_config.json"
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            er = str(data.get("engine_root") or "").strip()
            if er and Path(er).expanduser().exists():
                return Path(er).expanduser().resolve()
        except Exception:
            pass
    repo_cand = skill_dir.parents[2] if len(skill_dir.parents) >= 3 else skill_dir
    if _is_vclip_repo(repo_cand):
        return repo_cand
    return None


def _ensure_venv_python() -> None:
    """Re-exec inside `vclip` `.venv` if core scientific/imaging packages are missing."""
    if os.environ.get("VCLIP_MEDIA_TOOLS_REEXEC") == "1":
        return
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
        import scipy  # noqa: F401
        import soundfile  # noqa: F401
        return
    except ImportError:
        pass

    root = _locate_engine_root()
    if root is None:
        return
    for cand in (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    ):
        if cand.is_file() and Path(sys.executable).resolve() != cand.resolve():
            env = os.environ.copy()
            env["VCLIP_MEDIA_TOOLS_REEXEC"] = "1"
            env["VCLIP_HOME"] = str(root)
            env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
            proc = subprocess.run([str(cand), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            raise SystemExit(proc.returncode)


_ensure_venv_python()

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from scipy.signal import correlate  # noqa: E402


def _find_ffmpeg() -> str:
    env_ff = os.environ.get("FFMPEG_BIN", "").strip()
    if env_ff and Path(env_ff).exists():
        return env_ff
    root = _locate_engine_root()
    if root is not None:
        cfg_p = root / "config.yaml"
        if cfg_p.is_file():
            try:
                import yaml

                raw = yaml.safe_load(cfg_p.read_text(encoding="utf-8")) or {}
                fb = str((raw.get("paths") or {}).get("ffmpeg_bin") or "").strip()
                if fb and Path(fb).exists():
                    return fb
            except Exception:
                pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("未找到可用的 ffmpeg 可执行文件。")


def _font_dirs() -> list[Path]:
    dirs: list[Path] = []
    root = _locate_engine_root()
    if root is not None:
        for sub in (root / "fonts", root / "assets" / "fonts"):
            if sub.is_dir():
                dirs.append(sub)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        d = Path(local_app) / "Microsoft" / "Windows" / "Fonts"
        if d.is_dir():
            dirs.append(d)
    win_fonts = Path(r"C:\Windows\Fonts")
    if win_fonts.is_dir():
        dirs.append(win_fonts)
    linux_fonts = Path("/usr/share/fonts")
    if linux_fonts.is_dir():
        dirs.append(linux_fonts)
    return dirs


def _resolve_font_path(font_spec: str) -> Path | None:
    p = Path(font_spec)
    if p.is_file():
        return p.resolve()
    target_lower = p.name.lower()
    for d in _font_dirs():
        direct = d / p.name
        if direct.is_file():
            return direct.resolve()
        for f in d.rglob("*"):
            if f.is_file() and f.name.lower() == target_lower:
                return f.resolve()
    return None


def _extract_text_from_script(script_path: Path) -> str:
    data = json.loads(script_path.read_text(encoding="utf-8"))
    chunks: list[str] = []
    for k in ("title", "short_title", "cover_text", "cover_subtext"):
        v = str(data.get(k) or "").strip()
        if v:
            chunks.append(v)
    hook = data.get("hook")
    if isinstance(hook, dict):
        for k in ("badge_text", "subtitle_text"):
            v = str(hook.get(k) or "").strip()
            if v:
                chunks.append(v)
    for seg in data.get("segments") or []:
        for cue in seg.get("curated_cues") or []:
            t = str(cue.get("text") or "").strip()
            if t:
                chunks.append(t)
    for card in (data.get("punchline_cards") or []) + (data.get("province_cards") or []):
        for k in ("tag", "title", "sub", "province", "pun_title", "pun_sub"):
            v = str(card.get(k) or "").strip()
            if v:
                chunks.append(v)
    for cm in data.get("commentaries") or []:
        t = str(cm.get("text") or "").strip()
        if t:
            chunks.append(t)
    return "\n".join(chunks)


def _check_single_font(font_path: Path, text: str) -> dict[str, Any]:
    ft = ImageFont.truetype(str(font_path), size=48)
    fam, sty = ft.getname()
    notdef_sigs: set[tuple[tuple[int, int], bytes]] = set()
    for probe in ("\U0010ffff", "\uffff", "\ufffe"):
        try:
            m = ft.getmask(probe)
            notdef_sigs.add((m.size, bytes(m)))
        except Exception:
            pass

    unique_chars: list[str] = []
    seen: set[str] = set()
    for ch in text:
        if ch.isspace() or ch in seen:
            continue
        seen.add(ch)
        unique_chars.append(ch)

    missing: list[str] = []
    for ch in unique_chars:
        try:
            bbox = ft.getbbox(ch)
            mask = ft.getmask(ch)
            mbbox = mask.getbbox()
            sig = (mask.size, bytes(mask))
            if bbox is None or mbbox is None or (sig in notdef_sigs):
                missing.append(ch)
        except Exception:
            missing.append(ch)

    return {
        "font_file": font_path.name,
        "resolved_path": str(font_path),
        "family": fam,
        "style": sty,
        "checked_unique_chars": len(unique_chars),
        "missing_count": len(missing),
        "missing_chars": missing,
        "ok": len(missing) == 0,
    }


def _cmd_check_font(args: argparse.Namespace) -> dict[str, Any]:
    text_parts: list[str] = []
    if args.text:
        text_parts.append(args.text)
    if args.text_file:
        text_parts.append(Path(args.text_file).read_text(encoding="utf-8"))
    if args.script:
        text_parts.append(_extract_text_from_script(Path(args.script)))
    full_text = "\n".join(p for p in text_parts if p).strip()
    if not full_text:
        raise SystemExit("check-font 需要提供 --text、--text-file 或 --script。")

    default_candidates = [
        "仓耳渔阳体-W05.ttf",
        "ZCOOLKuaiLe-Regular.ttf",
        "LXGWMarkerGothic-Regular.ttf",
        "LXGWWenKai-Medium.ttf",
        "SmileySans-Oblique.otf",
        "HarmonyOS_Sans_SC_Black.ttf",
        "msyhbd.ttc",
    ]
    font_specs = args.font if args.font else default_candidates
    results: list[dict[str, Any]] = []
    resolved_paths: list[Path] = []
    for spec in font_specs:
        fp = _resolve_font_path(spec)
        if fp is None:
            results.append({"font_file": spec, "resolved_path": None, "ok": False, "error": "FONT_NOT_FOUND"})
            continue
        res = _check_single_font(fp, full_text)
        results.append(res)
        resolved_paths.append(fp)

    preview_out: str | None = None
    if args.preview_out and resolved_paths:
        out_p = Path(args.preview_out).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        sample_line = full_text.splitlines()[0][:24]
        row_h = 84
        canvas = Image.new("RGB", (1200, max(120, len(resolved_paths) * row_h + 24)), (24, 24, 30))
        draw = ImageDraw.Draw(canvas)
        label_font = ImageFont.load_default()
        for idx, fp in enumerate(resolved_paths):
            y = 18 + idx * row_h
            draw.text((20, y), f"[{fp.name}]", fill=(160, 210, 255), font=label_font)
            try:
                f_sample = ImageFont.truetype(str(fp), size=42)
                draw.text((20, y + 20), sample_line, fill=(255, 252, 246), font=f_sample)
            except Exception as exc:
                draw.text((20, y + 24), f"RENDER ERROR: {exc}", fill=(255, 110, 110), font=label_font)
        canvas.save(out_p, format="PNG")
        preview_out = str(out_p)

    return {
        "tool": "check-font",
        "all_ok": all(bool(r.get("ok")) for r in results),
        "preview_png": preview_out,
        "results": results,
    }


def _decode_mono_f32(path: Path, target_sr: int = 16000) -> tuple[np.ndarray, int]:
    """Decode audio or video sequentially (no -ss seek) to mono float32."""
    if path.suffix.lower() in (".wav", ".flac", ".ogg"):
        try:
            data, sr = sf.read(str(path), dtype="float32", always_2d=True)
            mono = data.mean(axis=1).astype(np.float32)
            if sr == target_sr:
                return mono, sr
        except Exception:
            pass

    ffmpeg_bin = _find_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(target_sr),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", errors="replace")[-400:]
        raise RuntimeError(f"音频解码失败 ({path.name}): {err}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy(), target_sr


def _cmd_snap_cuts(args: argparse.Namespace) -> dict[str, Any]:
    src = Path(args.source).resolve()
    if not src.exists():
        raise FileNotFoundError(f"输入文件不存在: {src}")
    pts = [float(x.strip()) for x in args.points.split(",") if x.strip()]
    if not pts:
        raise SystemExit("snap-cuts 需要通过 --points 提供逗号分隔的秒数。")

    mono, sr = _decode_mono_f32(src, target_sr=16000)
    dur = len(mono) / float(sr)
    frame_n = max(16, int(round((args.frame_ms / 1000.0) * sr)))
    hop_n = max(8, frame_n // 2)
    n_frames = max(1, (len(mono) - frame_n) // hop_n + 1)

    t_centers = np.empty(n_frames, dtype=np.float64)
    rms_db = np.empty(n_frames, dtype=np.float64)
    for i in range(n_frames):
        s0 = i * hop_n
        seg = mono[s0 : s0 + frame_n]
        r = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        t_centers[i] = (s0 + frame_n * 0.5) / float(sr)
        rms_db[i] = 20.0 * np.log10(max(r, 1e-8))

    snapped: list[dict[str, Any]] = []
    for p in pts:
        lo = max(0.0, p - args.window)
        hi = min(dur, p + args.window)
        mask = (t_centers >= lo) & (t_centers <= hi)
        if not np.any(mask):
            snapped.append({"original_s": round(p, 3), "snapped_s": round(p, 3), "delta_ms": 0.0, "valley_db": None, "below_threshold": False})
            continue
        sub_t = t_centers[mask]
        sub_db = rms_db[mask]
        quiet_idx = np.where(sub_db <= args.threshold_db)[0]
        if len(quiet_idx) > 0:
            dists = np.abs(sub_t[quiet_idx] - p)
            best_local = int(quiet_idx[int(np.argmin(dists))])
            below = True
        else:
            best_local = int(np.argmin(sub_db))
            below = False
        best_t = float(sub_t[best_local])
        snapped.append(
            {
                "original_s": round(p, 3),
                "snapped_s": round(best_t, 3),
                "delta_ms": round((best_t - p) * 1000.0, 1),
                "valley_db": round(float(sub_db[best_local]), 2),
                "below_threshold": below,
            }
        )

    return {
        "tool": "snap-cuts",
        "source": str(src),
        "duration_s": round(dur, 3),
        "threshold_db": args.threshold_db,
        "results": snapped,
    }


def _cmd_sync_audio(args: argparse.Namespace) -> dict[str, Any]:
    vp = Path(args.video).resolve()
    ap = Path(args.audio).resolve()
    if not vp.exists() or not ap.exists():
        raise FileNotFoundError("视频或外部音频文件不存在。")

    sr = int(args.sr)
    v_mono, _ = _decode_mono_f32(vp, target_sr=sr)
    a_mono, _ = _decode_mono_f32(ap, target_sr=sr)
    v_dur = len(v_mono) / float(sr)
    a_dur = len(a_mono) / float(sr)

    # 1. Coarse 100 Hz RMS envelope correlation (safe for long VODs)
    hop = max(1, sr // 100)
    def _env_100hz(x: np.ndarray) -> np.ndarray:
        n = max(1, len(x) // hop)
        trimmed = x[: n * hop].reshape(n, hop)
        e = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
        e -= np.mean(e)
        return e.astype(np.float64)

    ve = _env_100hz(v_mono)
    ae = _env_100hz(a_mono)
    cc_env = correlate(ve, ae, mode="full", method="fft")
    lags_env = np.arange(-len(ae) + 1, len(ve))
    best_env_idx = int(np.argmax(cc_env))
    coarse_offset_s = float(lags_env[best_env_idx]) * (hop / float(sr))

    # 2. Fine waveform FFT correlation in +-2.0s window around coarse peak
    pad_s = 2.0
    v_win_s = max(0.0, coarse_offset_s - pad_s)
    v_win_e = min(v_dur, coarse_offset_s + a_dur + pad_s)
    i0 = int(round(v_win_s * sr))
    i1 = max(i0 + 1, int(round(v_win_e * sr)))
    v_sub = v_mono[i0:i1].astype(np.float64)
    a_sub = a_mono.astype(np.float64)
    v_sub = v_sub - np.mean(v_sub)
    a_sub = a_sub - np.mean(a_sub)

    cc = correlate(v_sub, a_sub, mode="full", method="fft")
    lags = np.arange(-len(a_sub) + 1, len(v_sub))
    best_idx = int(np.argmax(cc))
    fine_lag_samples = int(lags[best_idx])
    offset_s = v_win_s + (fine_lag_samples / float(sr))

    # Compute normalized Pearson correlation on overlapping region
    ov_v0 = max(0, int(round(offset_s * sr)))
    ov_a0 = max(0, -int(round(offset_s * sr)))
    ov_len = min(len(v_mono) - ov_v0, len(a_mono) - ov_a0)
    if ov_len > sr // 4:
        vx = v_mono[ov_v0 : ov_v0 + ov_len].astype(np.float64)
        ax = a_mono[ov_a0 : ov_a0 + ov_len].astype(np.float64)
        vx -= np.mean(vx)
        ax -= np.mean(ax)
        denom = float(np.sqrt(np.sum(vx * vx) * np.sum(ax * ax)) + 1e-12)
        corr = float(np.sum(vx * ax) / denom)
    else:
        corr = 0.0

    # Active speech window in external audio (relative to -48 dB below peak)
    peak_a = float(np.max(np.abs(a_mono)) + 1e-8)
    active = np.where(np.abs(a_mono) > peak_a * 0.025)[0]
    a_first = float(active[0] / sr) if len(active) else 0.0
    a_last = float(active[-1] / sr) if len(active) else a_dur
    rec_start = max(0.0, offset_s + a_first - 1.0)
    rec_end = min(v_dur, offset_s + a_last + 1.3)

    return {
        "tool": "sync-audio",
        "video": str(vp),
        "audio": str(ap),
        "sample_rate": sr,
        "offset_s": round(offset_s, 4),
        "formula": "vid_t = ext_t + offset_s",
        "correlation": round(corr, 4),
        "video_duration_s": round(v_dur, 3),
        "audio_duration_s": round(a_dur, 3),
        "recommended_trim": {
            "start_s": round(rec_start, 3),
            "end_s": round(rec_end, 3),
            "duration_s": round(max(0.0, rec_end - rec_start), 3),
        },
    }


def _cmd_audio_preview(args: argparse.Namespace) -> dict[str, Any]:
    src = Path(args.source).resolve()
    if not src.exists():
        raise FileNotFoundError(f"输入文件不存在: {src}")

    spans: list[tuple[float, float, str]] = []
    audio_src = src
    default_out = src.parent / "audio_preview"

    if src.suffix.lower() == ".json":
        script = json.loads(src.read_text(encoding="utf-8"))
        audio_base = src.parent / "audio_hq"
        cand_wavs = [
            audio_base / "vocals_uvr5_clean.wav",
            audio_base / "vocals_v7_clean.wav",
            audio_base / "orig_48k.wav",
        ]
        chosen_wav = next((c for c in cand_wavs if c.exists()), None)
        audio_src = chosen_wav if chosen_wav is not None else Path(script["video_path"]).resolve()
        default_out = src.parent / "audio_preview"

        if not args.spans:
            for seg in script.get("segments") or []:
                cues = seg.get("curated_cues") or []
                for idx, cue in enumerate(cues):
                    cs, ce = float(cue["src_start"]), float(cue["src_end"])
                    if str(cue.get("emotion") or "") == "rage":
                        spans.append((cs, ce, f"rage_{seg.get('id', 'seg')}_{idx + 1}"))
                    if idx + 1 < len(cues):
                        next_s = float(cues[idx + 1]["src_start"])
                        if next_s - ce >= 0.40:
                            spans.append((ce, next_s, f"gap_{seg.get('id', 'seg')}_{idx + 1}"))
                for w_idx, w in enumerate(script.get("vocal_sfx_windows") or [], 1):
                    spans.append((float(w["src_start"]), float(w["src_end"]), f"vsfx_{w_idx}"))

    if args.spans:
        for idx, item in enumerate(args.spans.split(","), 1):
            item = item.strip()
            if "-" not in item:
                continue
            a_s, b_s = item.split("-", 1)
            spans.append((float(a_s), float(b_s), f"span_{idx:02d}"))

    if not spans:
        raise SystemExit("audio-preview 未发现可提取区间，请通过 --spans 's1-e1,s2-e2' 指定。")

    spans = spans[: int(args.max_clips)]
    out_dir = Path(args.out_dir).resolve() if args.out_dir else default_out
    out_dir.mkdir(parents=True, exist_ok=True)

    # Decode/load full 48k stereo once (zero MP4 seek drift)
    if audio_src.suffix.lower() in (".wav", ".flac"):
        data, sr = sf.read(str(audio_src), dtype="float32", always_2d=True)
    else:
        ffmpeg_bin = _find_ffmpeg()
        tmp_wav = out_dir / "_tmp_full_48k.wav"
        subprocess.run(
            [ffmpeg_bin, "-v", "error", "-y", "-i", str(audio_src), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_f32le", str(tmp_wav)],
            check=True,
        )
        data, sr = sf.read(str(tmp_wav), dtype="float32", always_2d=True)
        tmp_wav.unlink(missing_ok=True)

    ffmpeg_bin = _find_ffmpeg()
    dur = len(data) / float(sr)
    pad = float(args.pad)
    generated: list[dict[str, Any]] = []
    for idx, (s0, s1, label) in enumerate(spans, 1):
        ps = max(0.0, s0 - pad)
        pe = min(dur, s1 + pad)
        if pe <= ps + 0.05:
            continue
        i0 = int(round(ps * sr))
        i1 = int(round(pe * sr))
        seg = data[i0:i1]
        tmp_seg = out_dir / f"_tmp_{idx:02d}.wav"
        mp3_out = out_dir / f"preview_{idx:02d}_{label}_{ps:.2f}s_{pe:.2f}s.mp3"
        sf.write(str(tmp_seg), seg, sr, subtype="PCM_16")
        subprocess.run(
            [ffmpeg_bin, "-v", "error", "-y", "-i", str(tmp_seg), "-b:a", "128k", str(mp3_out)],
            check=True,
        )
        tmp_seg.unlink(missing_ok=True)
        generated.append(
            {
                "label": label,
                "src_start": round(ps, 3),
                "src_end": round(pe, 3),
                "mp3_path": str(mp3_out),
            }
        )

    return {
        "tool": "audio-preview",
        "audio_source": str(audio_src),
        "out_dir": str(out_dir),
        "clips": generated,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="vtuber-clip 跨模式原子媒体与字体检测工具（JSON 输出）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_font = sub.add_parser("check-font", help="使用 Pillow 逐字检查字体字形覆盖（不依赖 fontTools）")
    p_font.add_argument("--text", default="", help="待检测文本")
    p_font.add_argument("--text-file", default="", help="待检测文本文件")
    p_font.add_argument("--script", default="", help="从 director_script.json 提取全片文字检测")
    p_font.add_argument("--font", action="append", default=[], help="字体文件名或绝对路径（可多次指定）")
    p_font.add_argument("--preview-out", default="", help="可选输出字体实绘对比 PNG 路径")

    p_snap = sub.add_parser("snap-cuts", help="扫描音频波形为粗切点吸附 <-34 dB 真实静音谷")
    p_snap.add_argument("source", help="音视频文件路径")
    p_snap.add_argument("--points", required=True, help="逗号分隔粗切点秒数，如 '12.4,28.9'")
    p_snap.add_argument("--window", type=float, default=0.45, help="前后搜索半径秒数")
    p_snap.add_argument("--threshold-db", type=float, default=-34.0, help="静音谷能量阈值 dB")
    p_snap.add_argument("--frame-ms", type=float, default=25.0, help="分析窗长毫秒数")

    p_sync = sub.add_parser("sync-audio", help="FFT 互相关精测视频参考轨与独立干声录音偏移")
    p_sync.add_argument("video", help="录屏视频路径")
    p_sync.add_argument("audio", help="独立干声音频路径")
    p_sync.add_argument("--sr", type=int, default=16000, help="对齐采样率")

    p_prev = sub.add_parser("audio-preview", help="精确按样本切片导出轻量化 MP3 供 read_file 实听核验")
    p_prev.add_argument("source", help="音视频文件或 director_script.json")
    p_prev.add_argument("--spans", default="", help="逗号分隔区间，如 '33.0-35.0,48.5-51.5'")
    p_prev.add_argument("--out-dir", default="", help="MP3 输出目录")
    p_prev.add_argument("--pad", type=float, default=0.25, help="前后缓冲余量秒数")
    p_prev.add_argument("--max-clips", type=int, default=8, help="最大导出条数")

    args = parser.parse_args()
    handlers = {
        "check-font": _cmd_check_font,
        "snap-cuts": _cmd_snap_cuts,
        "sync-audio": _cmd_sync_audio,
        "audio-preview": _cmd_audio_preview,
    }
    res = handlers[args.cmd](args)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
