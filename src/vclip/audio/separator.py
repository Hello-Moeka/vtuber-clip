"""AI vocal separation (HDemucs on CUDA) and broadcast vocal polish."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import torch
import torchaudio
from scipy.signal import resample_poly

from vclip.config import resolve_project_root
from vclip.utils.ffmpeg import find_ffmpeg, run_ffmpeg


def _cache_root(project_root: str | Path | None = None) -> Path:
    return resolve_project_root(explicit_root=project_root) / ".cache"


DEFAULT_TORCH_CACHE = _cache_root() / "torch"
DEFAULT_HF_CACHE = _cache_root() / "huggingface"
DEFAULT_CLEARVOICE_CACHE = _cache_root() / "clearvoice"
TARGET_SR = 48000


@dataclass
class AudioMetrics:
    path: str
    sample_rate: int
    channels: int
    num_samples: int
    duration_sec: float
    peak_dbfs: float
    rms_dbfs: float
    integrated_lufs: float | None = None
    true_peak_dbtp: float | None = None
    lra_lu: float | None = None
    clipped_samples: int = 0
    stereo_corr: float | None = None


def _ensure_torch_home(project_root: str | Path | None = None) -> None:
    cand = _cache_root(project_root) / "torch"
    if "TORCH_HOME" not in os.environ and cand.exists():
        os.environ["TORCH_HOME"] = str(cand)


def _ensure_hf_home(project_root: str | Path | None = None) -> None:
    cand = _cache_root(project_root) / "huggingface"
    if "HF_HOME" not in os.environ and cand.exists():
        os.environ["HF_HOME"] = str(cand)


def extract_stereo_44k(video_path: str | Path, out_wav: str | Path, force: bool = False) -> Path:
    """Extract lossless 44.1kHz stereo float32 WAV matching HDemucs native rate."""
    vp = Path(video_path).resolve()
    wp = Path(out_wav).resolve()
    wp.parent.mkdir(parents=True, exist_ok=True)
    if not force and wp.exists() and wp.stat().st_size > 4096:
        return wp

    run_ffmpeg(
        [
            "-y",
            "-i",
            str(vp),
            "-vn",
            "-ac",
            "2",
            "-ar",
            "44100",
            "-c:a",
            "pcm_f32le",
            str(wp),
        ]
    )
    return wp


def _separate_chunked_hdemucs(
    model: torch.nn.Module,
    mix: torch.Tensor,
    sample_rate: int,
    device: torch.device,
    segment_sec: float = 10.0,
    overlap_sec: float = 1.5,
) -> torch.Tensor:
    """Overlap-add chunked inference with cosine crossfade to preserve exact sample count."""
    channels, total_samples = mix.shape
    chunk_len = int(round(segment_sec * sample_rate))
    overlap = int(round(overlap_sec * sample_rate))
    step = chunk_len - overlap
    if step <= 0:
        raise ValueError("segment_sec must be larger than overlap_sec")

    num_sources = len(model.sources)
    out = torch.zeros((num_sources, channels, total_samples), dtype=torch.float32, device="cpu")
    weight_sum = torch.zeros((total_samples,), dtype=torch.float32, device="cpu")

    # Smooth raised-cosine fade on overlap margins, flat 1.0 in center
    win = torch.ones(chunk_len, dtype=torch.float32)
    if overlap > 0:
        ramp = 0.5 * (1.0 - torch.cos(torch.linspace(0.0, np.pi, overlap, dtype=torch.float32)))
        win[:overlap] = ramp
        win[-overlap:] = ramp.flip(0)

    starts: list[int] = list(range(0, max(1, total_samples - chunk_len + 1), step))
    if not starts or starts[-1] + chunk_len < total_samples:
        starts.append(max(0, total_samples - chunk_len))

    model.eval()
    with torch.inference_mode():
        for idx, start in enumerate(starts):
            end = min(start + chunk_len, total_samples)
            actual_len = end - start
            chunk = mix[:, start:end]
            if actual_len < chunk_len:
                pad = torch.zeros((channels, chunk_len - actual_len), dtype=torch.float32)
                chunk = torch.cat([chunk, pad], dim=1)

            inp = chunk.unsqueeze(0).to(device)
            est = model(inp).squeeze(0).detach().cpu()  # (S, C, chunk_len)
            est = est[:, :, :actual_len]

            w = win[:actual_len].clone()
            # Keep full weight at true file boundaries so start/end never attenuate
            if idx == 0:
                w[: min(overlap, actual_len)] = 1.0
            if end == total_samples:
                w[max(0, actual_len - overlap) :] = 1.0

            out[:, :, start:end] += est * w.view(1, 1, -1)
            weight_sum[start:end] += w

    out /= weight_sum.clamp_min(1e-8).view(1, 1, -1)
    return out


def separate_vocals(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    force: bool = False,
    segment_sec: float = 10.0,
    overlap_sec: float = 1.5,
) -> Path:
    """Separate clean vocals from input video using HDEMUCS_HIGH_MUSDB_PLUS on CUDA."""
    _ensure_torch_home()
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    vocals_raw_path = out_root / "vocals_raw.wav"
    if not force and vocals_raw_path.exists() and vocals_raw_path.stat().st_size > 4096:
        return vocals_raw_path

    source_44k = extract_stereo_44k(video_path, out_root / "source_44k.wav", force=force)
    audio_np, sr = sf.read(str(source_44k), dtype="float32", always_2d=True)
    if sr != 44100:
        raise RuntimeError(f"Expected 44100 Hz source audio, got {sr}")

    waveform = torch.from_numpy(audio_np.T.copy())  # (2, N)
    ref = waveform.mean(dim=0)
    ref_mean = ref.mean()
    ref_std = ref.std().clamp_min(1e-6)
    waveform_norm = (waveform - ref_mean) / ref_std

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    bundle = torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS
    model = bundle.get_model().to(device)

    sources_norm = _separate_chunked_hdemucs(
        model=model,
        mix=waveform_norm,
        sample_rate=bundle.sample_rate,
        device=device,
        segment_sec=segment_sec,
        overlap_sec=overlap_sec,
    )
    sources = sources_norm * ref_std + ref_mean

    vocals_idx = model.sources.index("vocals")
    vocals_44k = sources[vocals_idx].numpy()  # (2, N)

    # Free GPU memory promptly
    del model, sources_norm, sources
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # Exact rational resampling 44100 -> 48000 (160/147) with linear-phase FIR
    vocals_48k = resample_poly(vocals_44k, up=160, down=147, axis=-1).astype(np.float32)

    # Prevent accidental digital clipping while preserving dynamics
    peak = float(np.max(np.abs(vocals_48k)))
    if peak > 0.96:
        vocals_48k *= 0.95 / peak

    sf.write(str(vocals_raw_path), vocals_48k.T, TARGET_SR, subtype="PCM_24")
    return vocals_raw_path


def _add_subtle_room_warmth(audio: np.ndarray, sr: int) -> np.ndarray:
    """Add ultra-subtle low-passed early reflections (-27 dB) so dry AI vocals sound natural."""
    # audio shape: (N, 2)
    n = audio.shape[0]
    mono = 0.5 * (audio[:, 0] + audio[:, 1])

    # Gentle 1-pole low-pass at ~3.5 kHz for warm, non-sibilant reflections
    alpha = float(np.exp(-2.0 * np.pi * 3500.0 / sr))
    lp = np.empty_like(mono)
    acc = 0.0
    # Vectorized via scipy lfilter
    from scipy.signal import lfilter

    lp = lfilter([1.0 - alpha], [1.0, -alpha], mono).astype(np.float32)

    wet = np.zeros_like(audio, dtype=np.float32)
    # Short studio booth early reflections (ms, gain_L, gain_R)
    taps = [
        (7.5, 0.032, 0.018),
        (12.8, 0.016, 0.030),
        (19.4, 0.020, 0.014),
        (27.2, 0.011, 0.016),
    ]
    for ms, gl, gr in taps:
        d = int(round(ms * sr / 1000.0))
        if d < n:
            wet[d:, 0] += lp[: n - d] * gl
            wet[d:, 1] += lp[: n - d] * gr

    out = audio + wet
    peak = float(np.max(np.abs(out)))
    if peak > 0.85:
        out *= 0.84 / peak
    return out.astype(np.float32)


def polish_vocals(
    vocals_raw_path: str | Path,
    vocals_clean_path: str | Path,
    *,
    force: bool = False,
) -> Path:
    """Apply gentle broadcast vocal polish: HPF, presence EQ, de-ess, soft expander, smooth comp, subtle room warmth."""
    src = Path(vocals_raw_path).resolve()
    dst = Path(vocals_clean_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not force and dst.exists() and dst.stat().st_size > 4096:
        return dst

    tmp_eq = dst.with_name(dst.stem + "_pre_warmth.wav")

    # Gentle, musical broadcast chain tailored for cute female VTuber dialogue:
    # 1. highpass=80Hz: cleans sub-bass bleed / mic rumble
    # 2. mild warmth at 185Hz (+0.8dB), clear mud at 270Hz (-1.4dB)
    # 3. crisp presence at 3.5kHz (+1.8dB), tame sibilance at 6.8kHz (-1.6dB), airy sheen at 10.5kHz (+1.0dB)
    # 4. gentle downward expander below -46dB (attenuates faint BGM residue by ~8dB without chopping breaths/laughs)
    # 5. smooth broadcast compressor (-20dB, 2.5:1, 10ms attack, 150ms release, +2.5dB makeup)
    # 6. soft peak ceiling (-1.0 dBTP)
    af_chain = ",".join(
        [
            "highpass=f=80:poles=2",
            "equalizer=f=185:t=q:w=1.0:g=0.8",
            "equalizer=f=270:t=q:w=1.2:g=-1.4",
            "equalizer=f=3500:t=q:w=1.3:g=1.8",
            "equalizer=f=6800:t=q:w=2.4:g=-1.6",
            "highshelf=f=10500:g=1.0",
            "compand=attacks=0.015:decays=0.22:points=-80/-90|-52/-60|-44/-44|0/0:soft-knee=6",
            "acompressor=threshold=-20dB:ratio=2.4:attack=10:release=150:makeup=1.5:knee=4",
            "alimiter=limit=0.84:attack=2:release=40:level=disabled",
        ]
    )

    run_ffmpeg(
        [
            "-y",
            "-i",
            str(src),
            "-af",
            af_chain,
            "-ar",
            str(TARGET_SR),
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(tmp_eq),
        ]
    )

    audio, sr = sf.read(str(tmp_eq), dtype="float32", always_2d=True)
    polished = _add_subtle_room_warmth(audio, sr)

    # Preserve exact sample length matching vocals_raw.wav
    raw_info = sf.info(str(src))
    target_frames = raw_info.frames
    if polished.shape[0] > target_frames:
        polished = polished[:target_frames]
    elif polished.shape[0] < target_frames:
        pad = np.zeros((target_frames - polished.shape[0], polished.shape[1]), dtype=np.float32)
        polished = np.vstack([polished, pad])

    sf.write(str(dst), polished, sr, subtype="PCM_24")
    try:
        tmp_eq.unlink(missing_ok=True)
    except OSError:
        pass
    return dst


def measure_ebur128(wav_path: str | Path) -> tuple[float | None, float | None, float | None]:
    """Measure integrated LUFS, True Peak (dBTP), and LRA (LU) via FFmpeg ebur128."""
    ffmpeg_bin = find_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostats",
            "-i",
            str(Path(wav_path).resolve()),
            "-filter_complex",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stderr = proc.stderr
    # Grab the Summary block at the end of stderr
    summary_idx = stderr.rfind("Summary:")
    block = stderr[summary_idx:] if summary_idx != -1 else stderr

    def _find(pattern: str) -> float | None:
        m = re.search(pattern, block)
        return float(m.group(1)) if m else None

    lufs = _find(r"I:\s*([-\d.]+)\s*LUFS")
    lra = _find(r"LRA:\s*([-\d.]+)\s*LU")
    tp = _find(r"Peak:\s*([-\d.]+)\s*dBFS")
    return lufs, tp, lra


def analyze_wav(wav_path: str | Path, with_ebur128: bool = True) -> AudioMetrics:
    """Compute sample stats, peak/RMS, clipping count, stereo correlation, and optional EBU R128."""
    p = Path(wav_path).resolve()
    data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    n, ch = data.shape
    peak = float(np.max(np.abs(data))) if n > 0 else 0.0
    rms = float(np.sqrt(np.mean(data**2))) if n > 0 else 0.0
    peak_db = float(20.0 * np.log10(max(peak, 1e-12)))
    rms_db = float(20.0 * np.log10(max(rms, 1e-12)))
    clipped = int(np.sum(np.abs(data) >= 0.999))

    corr: float | None = None
    if ch >= 2 and n > 0:
        l_ch, r_ch = data[:, 0].astype(np.float64), data[:, 1].astype(np.float64)
        denom = float(np.linalg.norm(l_ch) * np.linalg.norm(r_ch))
        corr = float(np.clip(np.dot(l_ch, r_ch) / denom, -1.0, 1.0)) if denom > 1e-12 else 1.0

    lufs = tp = lra = None
    if with_ebur128:
        lufs, tp, lra = measure_ebur128(p)

    return AudioMetrics(
        path=str(p),
        sample_rate=sr,
        channels=ch,
        num_samples=n,
        duration_sec=n / sr,
        peak_dbfs=round(peak_db, 2),
        rms_dbfs=round(rms_db, 2),
        integrated_lufs=round(lufs, 2) if lufs is not None else None,
        true_peak_dbtp=round(tp, 2) if tp is not None else None,
        lra_lu=round(lra, 2) if lra is not None else None,
        clipped_samples=clipped,
        stereo_corr=round(corr, 4) if corr is not None else None,
    )


def polish_vocals_clean(
    vocals_raw_path: str | Path,
    vocals_clean_path: str | Path,
    *,
    force: bool = False,
) -> Path:
    """Lighter, transparent broadcast polish for 3-stage isolated speech (zero expander pumping)."""
    src = Path(vocals_raw_path).resolve()
    dst = Path(vocals_clean_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not force and dst.exists() and dst.stat().st_size > 4096:
        return dst

    tmp_eq = dst.with_name(dst.stem + "_pre_warmth.wav")
    af_chain = ",".join(
        [
            "highpass=f=85:poles=2",
            "equalizer=f=180:t=q:w=1.0:g=0.6",
            "equalizer=f=280:t=q:w=1.2:g=-1.2",
            "equalizer=f=3500:t=q:w=1.3:g=1.2",
            "equalizer=f=7000:t=q:w=2.4:g=-1.8",
            "acompressor=threshold=-20dB:ratio=2.2:attack=10:release=140:makeup=1.2:knee=4",
            "alimiter=limit=0.86:attack=2:release=40:level=disabled",
        ]
    )

    run_ffmpeg(
        [
            "-y",
            "-i",
            str(src),
            "-af",
            af_chain,
            "-ar",
            str(TARGET_SR),
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(tmp_eq),
        ]
    )

    audio, sr = sf.read(str(tmp_eq), dtype="float32", always_2d=True)
    polished = _add_subtle_room_warmth(audio, sr)

    raw_info = sf.info(str(src))
    target_frames = raw_info.frames
    if polished.shape[0] > target_frames:
        polished = polished[:target_frames]
    elif polished.shape[0] < target_frames:
        pad = np.zeros((target_frames - polished.shape[0], polished.shape[1]), dtype=np.float32)
        polished = np.vstack([polished, pad])

    sf.write(str(dst), polished, sr, subtype="PCM_24")
    try:
        tmp_eq.unlink(missing_ok=True)
    except OSError:
        pass
    return dst


def separate_speech_hq(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    force: bool = False,
    enable_dbs: bool = True,
    enable_clearvoice_se: bool = True,
) -> Path:
    """3-stage speech isolation: HDemucs -> DBS-BSRNN-DnR (speech) -> MossFormer2_SE_48K -> clean polish."""
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    final_clean = out_root / "vocals_hq_clean.wav"
    if not force and final_clean.exists() and final_clean.stat().st_size > 4096:
        return final_clean

    # Stage 1: HDemucs removes drums/bass/instruments
    vocals_raw_path = separate_vocals(video_path, out_root, force=force)
    raw_info = sf.info(str(vocals_raw_path))
    target_frames = raw_info.frames
    cur_path = vocals_raw_path

    # Stage 2: DBS-BSRNN-DnR separates foreground speech from singing/music residue
    dbs_path = out_root / "vocals_dbs_48k.wav"
    if enable_dbs:
        if not force and dbs_path.exists() and dbs_path.stat().st_size > 4096:
            cur_path = dbs_path
        else:
            try:
                _ensure_hf_home()
                from dbs.engine import separate as dbs_separate
                from dbs.models import DBSBSRNN

                voc_48, sr_v = sf.read(str(vocals_raw_path), dtype="float32", always_2d=True)
                if sr_v != TARGET_SR:
                    raise RuntimeError(f"Expected {TARGET_SR} Hz vocals_raw, got {sr_v}")
                voc_mono_48 = voc_48.mean(axis=1).astype(np.float32)
                voc_mono_44 = resample_poly(voc_mono_48, up=147, down=160).astype(np.float32)

                device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
                dbs_model = DBSBSRNN.from_pretrained("JusperLee/DBS-BSRNN-DnR").eval().to(device)
                mix_t = torch.from_numpy(voc_mono_44).view(1, 1, -1).to(device)
                with torch.inference_mode():
                    _, dbs_sfx_44, dbs_sp_44 = dbs_separate(
                        dbs_model,
                        mix_t,
                        {"mode": "chunked", "chunk_seconds": 3.0, "hop_seconds": 1.5},
                        sample_rate=44100,
                    )[0]
                # Combine speech + sfx (keeps VTuber high-pitched shouts/laughs/screams while discarding music/singing)
                dbs_sp_44_np = (dbs_sp_44 + dbs_sfx_44).detach().cpu().numpy().reshape(-1).astype(np.float32)
                del dbs_model, mix_t, dbs_sp_44, dbs_sfx_44
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

                dbs_48_mono = resample_poly(dbs_sp_44_np, up=160, down=147).astype(np.float32)
                if len(dbs_48_mono) > target_frames:
                    dbs_48_mono = dbs_48_mono[:target_frames]
                elif len(dbs_48_mono) < target_frames:
                    dbs_48_mono = np.pad(dbs_48_mono, (0, target_frames - len(dbs_48_mono)))

                pk = float(np.max(np.abs(dbs_48_mono)))
                if pk > 0.95:
                    dbs_48_mono *= 0.94 / pk
                dbs_48_stereo = np.stack([dbs_48_mono, dbs_48_mono], axis=1)
                sf.write(str(dbs_path), dbs_48_stereo, TARGET_SR, subtype="PCM_24")
                cur_path = dbs_path
            except ImportError:
                cur_path = vocals_raw_path

    # Stage 3: MossFormer2_SE_48K cleans residual background vocals/noise at full 48kHz
    hq_raw_path = out_root / "vocals_hq_raw.wav"
    if enable_clearvoice_se:
        if not force and hq_raw_path.exists() and hq_raw_path.stat().st_size > 4096:
            cur_path = hq_raw_path
        else:
            try:
                _ensure_hf_home()
                from clearvoice import ClearVoice

                mono_tmp = out_root / "_dbs_mono_48k_tmp.wav"
                cur_audio, cur_sr = sf.read(str(cur_path), dtype="float32", always_2d=True)
                sf.write(str(mono_tmp), cur_audio.mean(axis=1).astype(np.float32), cur_sr, subtype="PCM_24")

                cv_cache = _cache_root() / "clearvoice"
                cv_cache.mkdir(parents=True, exist_ok=True)
                prev_cwd = os.getcwd()
                cv_se = None
                try:
                    os.chdir(cv_cache)
                    cv_se = ClearVoice(task="speech_enhancement", model_names=["MossFormer2_SE_48K"])
                    se_out = cv_se(input_path=str(mono_tmp), online_write=False)
                finally:
                    os.chdir(prev_cwd)
                    try:
                        mono_tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                    del cv_se
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()

                se_mono = np.asarray(se_out, dtype=np.float32).reshape(-1)
                if len(se_mono) > target_frames:
                    se_mono = se_mono[:target_frames]
                elif len(se_mono) < target_frames:
                    se_mono = np.pad(se_mono, (0, target_frames - len(se_mono)))

                pk = float(np.max(np.abs(se_mono)))
                if pk > 0.94:
                    se_mono *= 0.94 / pk
                se_stereo = np.stack([se_mono, se_mono], axis=1)
                sf.write(str(hq_raw_path), se_stereo, TARGET_SR, subtype="PCM_24")
                cur_path = hq_raw_path
            except ImportError:
                pass

    # Stage 4: Clean, transparent broadcast polish
    return polish_vocals_clean(cur_path, final_clean, force=force)


@dataclass
class VocalCueDiagnostic:
    src_start: float
    src_end: float
    text: str
    raw_rms_db: float
    clean_rms_db: float
    delta_db: float
    auto_sfx_restored: bool = False
    stage1_rescued: bool = False


@dataclass
class VocalSeparationReport:
    video_path: str
    vocals_clean_path: str
    mode_used: str
    slice_start_s: float
    slice_end_s: float
    dbs_applied: bool
    clearvoice_applied: bool
    auto_restored_count: int
    cue_diagnostics: list[dict[str, Any]] = field(default_factory=list)
    gap_diagnostics: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _rms_db(arr: np.ndarray) -> float:
    if arr.size == 0:
        return -96.0
    return float(20.0 * np.log10(max(1e-8, float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))))))


def _paint_sfx_window(
    env: np.ndarray,
    abs_s: float,
    abs_e: float,
    slice_start_s: float,
    val: float,
    fade_ms: float = 60.0,
) -> None:
    i0 = max(0, int(round((abs_s - slice_start_s) * TARGET_SR)))
    i1 = min(len(env), int(round((abs_e - slice_start_s) * TARGET_SR)))
    if i1 <= i0:
        return
    fade_n = min(int(round(fade_ms * TARGET_SR / 1000.0)), (i1 - i0) // 2)
    w = np.full(i1 - i0, val, dtype=np.float32)
    if fade_n > 1:
        ramp_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
        ramp_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
        w[:fade_n] *= ramp_in
        w[-fade_n:] *= ramp_out
    env[i0:i1] = np.maximum(env[i0:i1], w)


def extract_cues_and_windows_from_script(
    script: dict[str, Any],
    *,
    padding_sec: float = 4.0,
) -> tuple[float | None, float | None, list[tuple[float, float, str]], list[tuple[float, float, float]]]:
    """Extract active [slice_start, slice_end], curated cues, and shout/laugh SFX windows from director_script."""
    bounds: list[float] = []
    cues: list[tuple[float, float, str]] = []
    sfx_windows: list[tuple[float, float, float]] = []

    hook = script.get("hook")
    if isinstance(hook, dict) and hook.get("end", 0) > hook.get("start", 0):
        hs, he = float(hook["start"]), float(hook["end"])
        bounds.extend([hs, he])
        for c in hook.get("curated_cues") or []:
            cs, ce = float(c["src_start"]), float(c["src_end"])
            cues.append((cs, ce, str(c.get("text") or "")))
            if str(c.get("emotion") or "").lower() == "rage":
                sfx_windows.append((cs - 0.10, ce + 0.12, 1.0))

    for seg in script.get("segments") or []:
        ss, se = float(seg["start"]), float(seg["end"])
        bounds.extend([ss, se])
        for c in seg.get("curated_cues") or []:
            cs, ce = float(c["src_start"]), float(c["src_end"])
            txt = str(c.get("text") or "")
            cues.append((cs, ce, txt))
            if str(c.get("emotion") or "").lower() == "rage" or "？！" in txt or "?!" in txt:
                sfx_windows.append((cs - 0.10, ce + 0.12, 1.0))

    for win in script.get("vocal_sfx_windows") or []:
        if isinstance(win, dict):
            sfx_windows.append(
                (float(win["src_start"]), float(win["src_end"]), float(win.get("weight", 1.0)))
            )
        elif isinstance(win, (list, tuple)) and len(win) >= 2:
            w_val = float(win[2]) if len(win) >= 3 else 1.0
            sfx_windows.append((float(win[0]), float(win[1]), w_val))

    # Deduplicate cues sorted by start time
    cues.sort(key=lambda x: (x[0], x[1]))
    slice_start = max(0.0, min(bounds) - padding_sec) if bounds else None
    slice_end = (max(bounds) + padding_sec) if bounds else None
    return slice_start, slice_end, cues, sfx_windows


def separate_speech_selective(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    director_script: str | Path | dict[str, Any] | None = None,
    slice_start_s: float | None = None,
    slice_end_s: float | None = None,
    sfx_windows: list[tuple[float, float, float]] | None = None,
    auto_restore_threshold_db: float = -3.0,
    restore_sfx_weight: float = 0.85,
    force: bool = False,
    out_filename: str = "vocals_v7_clean.wav",
    report_filename: str = "vocal_qa_report.json",
) -> tuple[Path, VocalSeparationReport]:
    """Flagship v7 cue-guarded vocal separation for VODs with singing/music BGM.

    Solves the classic VTuber separation dilemma:
    - `HDemucs` removes instruments;
    - `DBS-BSRNN-DnR` isolates `speech` (suppressing background vocals in pauses), while selectively
      blending `dbs_sfx` ONLY during high-energy shouts/laughs (`sfx_windows`) OR whenever a cue's
      `speech` energy drops below `speech + sfx` by more than `auto_restore_threshold_db` (-3.0 dB);
    - `MossFormer2_SE_48K` cleans residual bleed at full 48kHz;
    - Emits `vocal_qa_report.json` with per-cue RMS deltas and inter-cue singing gap suppression.
    """
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    out_final = out_root / out_filename
    report_path = out_root / report_filename

    script_obj: dict[str, Any] = {}
    if isinstance(director_script, dict):
        script_obj = director_script
    elif director_script is not None:
        sp = Path(director_script).resolve()
        if sp.exists():
            script_obj = json.loads(sp.read_text(encoding="utf-8"))

    sc_start, sc_end, cues, sc_windows = extract_cues_and_windows_from_script(script_obj)
    active_start = slice_start_s if slice_start_s is not None else (sc_start or 0.0)
    active_windows = list(sc_windows)
    if sfx_windows:
        active_windows.extend(sfx_windows)

    if not force and out_final.exists() and out_final.stat().st_size > 4096 and report_path.exists():
        cached_rep = json.loads(report_path.read_text(encoding="utf-8"))
        return out_final, VocalSeparationReport(**cached_rep)

    # Stage 1: HDemucs full-file separation (cached across iterations)
    vocals_raw_path = separate_vocals(video_path, out_root, force=force)
    voc_raw, sr = sf.read(str(vocals_raw_path), dtype="float32", always_2d=True)
    if sr != TARGET_SR:
        raise RuntimeError(f"Unexpected vocals_raw sample rate: {sr}")
    total_frames = voc_raw.shape[0]
    total_dur = total_frames / float(TARGET_SR)

    active_end = min(total_dur, slice_end_s if slice_end_s is not None else (sc_end or total_dur))
    active_start = max(0.0, min(active_start, active_end))
    s_idx = int(round(active_start * TARGET_SR))
    e_idx = min(total_frames, int(round(active_end * TARGET_SR)))
    sub_mono_48 = voc_raw[s_idx:e_idx].mean(axis=1).astype(np.float32)
    sub_frames = len(sub_mono_48)

    notes: list[str] = []
    dbs_applied = False
    cv_applied = False
    auto_restored_cues: set[tuple[float, float]] = set()
    blended_48 = sub_mono_48.copy()

    # Stage 2: Slice-scoped DBS-BSRNN-DnR with cue-level anti-swallow protection
    if sub_frames > 0:
        try:
            _ensure_hf_home()
            from dbs.engine import separate as dbs_separate
            from dbs.models import DBSBSRNN

            sub_mono_44 = resample_poly(sub_mono_48, up=147, down=160).astype(np.float32)
            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            dbs_model = DBSBSRNN.from_pretrained("JusperLee/DBS-BSRNN-DnR").eval().to(device)
            mix_t = torch.from_numpy(sub_mono_44).view(1, 1, -1).to(device)
            with torch.inference_mode():
                _, dbs_sfx_44, dbs_sp_44 = dbs_separate(
                    dbs_model,
                    mix_t,
                    {"mode": "chunked", "chunk_seconds": 3.0, "hop_seconds": 1.5},
                    sample_rate=44100,
                )[0]
            sp_44_np = dbs_sp_44.detach().cpu().numpy().reshape(-1).astype(np.float32)
            sfx_44_np = dbs_sfx_44.detach().cpu().numpy().reshape(-1).astype(np.float32)
            del dbs_model, mix_t, dbs_sp_44, dbs_sfx_44
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            dbs_sp_48 = resample_poly(sp_44_np, up=160, down=147).astype(np.float32)[:sub_frames]
            dbs_sfx_48 = resample_poly(sfx_44_np, up=160, down=147).astype(np.float32)[:sub_frames]
            if len(dbs_sp_48) < sub_frames:
                dbs_sp_48 = np.pad(dbs_sp_48, (0, sub_frames - len(dbs_sp_48)))
            if len(dbs_sfx_48) < sub_frames:
                dbs_sfx_48 = np.pad(dbs_sfx_48, (0, sub_frames - len(dbs_sfx_48)))

            w_sfx = np.zeros(sub_frames, dtype=np.float32)
            for ws, we, wv in active_windows:
                _paint_sfx_window(w_sfx, ws, we, active_start, wv, fade_ms=60.0)

            for cs, ce, _txt in cues:
                i0 = max(0, int(round((cs - active_start) * TARGET_SR)))
                i1 = min(sub_frames, int(round((ce - active_start) * TARGET_SR)))
                if i1 <= i0:
                    continue
                cur_mix = dbs_sp_48[i0:i1] + w_sfx[i0:i1] * dbs_sfx_48[i0:i1]
                full_mix = dbs_sp_48[i0:i1] + dbs_sfx_48[i0:i1]
                diff = _rms_db(cur_mix) - _rms_db(full_mix)
                if diff < auto_restore_threshold_db:
                    _paint_sfx_window(
                        w_sfx, cs - 0.05, ce + 0.08, active_start, restore_sfx_weight, fade_ms=50.0
                    )
                    auto_restored_cues.add((cs, ce))

            blended_48 = (dbs_sp_48 + w_sfx * dbs_sfx_48).astype(np.float32)
            pk = float(np.max(np.abs(blended_48)))
            if pk > 0.94:
                blended_48 *= 0.94 / pk
            dbs_applied = True
        except ImportError:
            notes.append("未安装 dbs (DBS-BSRNN-DnR)，已回退为 HDemucs 单级分离。")

    # Stage 3: MossFormer2_SE_48K speech enhancement on blended slice
    se_mono = blended_48
    if sub_frames > 0:
        try:
            _ensure_hf_home()
            from clearvoice import ClearVoice

            tmp_mono = out_root / "_v7_blended_mono_tmp.wav"
            sf.write(str(tmp_mono), blended_48, TARGET_SR, subtype="PCM_24")
            cv_cache = _cache_root() / "clearvoice"
            cv_cache.mkdir(parents=True, exist_ok=True)
            prev_cwd = os.getcwd()
            cv_se = None
            try:
                os.chdir(cv_cache)
                cv_se = ClearVoice(task="speech_enhancement", model_names=["MossFormer2_SE_48K"])
                se_out = cv_se(input_path=str(tmp_mono), online_write=False)
            finally:
                os.chdir(prev_cwd)
                tmp_mono.unlink(missing_ok=True)
                del cv_se
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

            se_mono = np.asarray(se_out, dtype=np.float32).reshape(-1)[:sub_frames]
            if len(se_mono) < sub_frames:
                se_mono = np.pad(se_mono, (0, sub_frames - len(se_mono)))
            pk2 = float(np.max(np.abs(se_mono)))
            if pk2 > 0.94:
                se_mono *= 0.94 / pk2
            cv_applied = True
        except ImportError:
            notes.append("未安装 clearvoice (MossFormer2_SE_48K)，已跳过 48kHz 语音增强。")

    out_raw_v7 = out_root / (Path(out_filename).stem + "_pre_polish.wav")
    full_v7 = voc_raw.copy()
    if sub_frames > 0:
        full_v7[s_idx:e_idx] = np.stack([se_mono, se_mono], axis=1)
    sf.write(str(out_raw_v7), full_v7, TARGET_SR, subtype="PCM_24")

    if dbs_applied or cv_applied:
        polish_vocals_clean(out_raw_v7, out_final, force=True)
        mode_used = "selective_v7"
    else:
        polish_vocals(out_raw_v7, out_final, force=True)
        mode_used = "hdemucs_fallback"
    out_raw_v7.unlink(missing_ok=True)

    # Stage 4: Per-cue RMS & inter-cue gap audit report
    new_clean, _ = sf.read(str(out_final), dtype="float32", always_2d=True)
    cue_diags: list[dict[str, Any]] = []
    for cs, ce, txt in cues:
        a, b = max(0, int(round(cs * TARGET_SR))), min(total_frames, int(round(ce * TARGET_SR)))
        r_raw = _rms_db(voc_raw[a:b])
        r_cln = _rms_db(new_clean[a:b])
        cue_diags.append(
            asdict(
                VocalCueDiagnostic(
                    src_start=round(cs, 3),
                    src_end=round(ce, 3),
                    text=txt,
                    raw_rms_db=round(r_raw, 2),
                    clean_rms_db=round(r_cln, 2),
                    delta_db=round(r_cln - r_raw, 2),
                    auto_sfx_restored=(cs, ce) in auto_restored_cues,
                )
            )
        )

    gap_diags: list[dict[str, Any]] = []
    for i in range(len(cues) - 1):
        gs = cues[i][1] + 0.08
        ge = cues[i + 1][0] - 0.08
        if 0.45 <= (ge - gs) <= 6.0:
            a, b = max(0, int(round(gs * TARGET_SR))), min(total_frames, int(round(ge * TARGET_SR)))
            r_raw = _rms_db(voc_raw[a:b])
            r_cln = _rms_db(new_clean[a:b])
            gap_diags.append(
                {
                    "gap_start": round(gs, 3),
                    "gap_end": round(ge, 3),
                    "raw_rms_db": round(r_raw, 2),
                    "clean_rms_db": round(r_cln, 2),
                    "suppression_db": round(r_cln - r_raw, 2),
                }
            )

    report = VocalSeparationReport(
        video_path=str(Path(video_path).resolve()),
        vocals_clean_path=str(out_final),
        mode_used=mode_used,
        slice_start_s=round(active_start, 3),
        slice_end_s=round(active_end, 3),
        dbs_applied=dbs_applied,
        clearvoice_applied=cv_applied,
        auto_restored_count=len(auto_restored_cues),
        cue_diagnostics=cue_diags,
        gap_diagnostics=gap_diags,
        notes=notes,
    )
    report_path.write_text(json.dumps(asdict(report), ensure_ascii=False, indent=2), encoding="utf-8")
    return out_final, report


def _merge_active_windows(
    script_obj: dict[str, Any],
    total_dur: float,
    *,
    padding_sec: float = 5.0,
    merge_gap_sec: float = 8.0,
) -> list[tuple[float, float]]:
    """Collect active segment spans (+padding), merging close spans to avoid processing whole VOD."""
    spans: list[tuple[float, float]] = []
    hook = script_obj.get("hook")
    if isinstance(hook, dict) and float(hook.get("end", 0.0)) > float(hook.get("start", 0.0)):
        spans.append((float(hook["start"]), float(hook["end"])))
    for seg in script_obj.get("segments") or []:
        ss, se = float(seg.get("start", 0.0)), float(seg.get("end", 0.0))
        if se > ss:
            spans.append((ss, se))
    if not spans:
        return [(0.0, total_dur)]

    padded = sorted(
        (max(0.0, s - padding_sec), min(total_dur, e + padding_sec))
        for s, e in spans
    )
    merged: list[list[float]] = []
    for s, e in padded:
        if not merged or s - merged[-1][1] > merge_gap_sec:
            merged.append([s, e])
        else:
            merged[-1][1] = max(merged[-1][1], e)
    return [(round(s, 3), round(e, 3)) for s, e in merged if e > s + 0.05]


def extract_full_audio_48k(video_path: str | Path, out_wav: str | Path, force: bool = False) -> Path:
    """Sequentially extract sample-accurate 48kHz stereo PCM24 WAV with zero keyframe seek drift."""
    vp = Path(video_path).resolve()
    wp = Path(out_wav).resolve()
    wp.parent.mkdir(parents=True, exist_ok=True)
    if not force and wp.exists() and wp.stat().st_size > 4096:
        try:
            if sf.info(str(wp)).samplerate == TARGET_SR:
                return wp
        except Exception:
            pass

    run_ffmpeg(
        [
            "-y",
            "-i",
            str(vp),
            "-vn",
            "-ac",
            "2",
            "-ar",
            str(TARGET_SR),
            "-c:a",
            "pcm_s24le",
            str(wp),
        ]
    )
    return wp


def _extract_audio_window_44k(video_path: Path, start_s: float, end_s: float, out_wav: Path) -> Path:
    """Accurate post-input FFmpeg seek to extract 44.1kHz stereo float32 WAV without keyframe drift."""
    dur_s = max(0.1, end_s - start_s)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        [
            "-y",
            "-i",
            str(video_path),
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{dur_s:.3f}",
            "-vn",
            "-ac",
            "2",
            "-ar",
            "44100",
            "-c:a",
            "pcm_f32le",
            str(out_wav),
        ]
    )
    return out_wav


def polish_vocals_transparent(
    vocals_raw_path: str | Path,
    vocals_clean_path: str | Path,
    *,
    force: bool = False,
) -> Path:
    """Ultra-transparent vocal polish: sub-rumble HPF, gentle de-ess, soft ceiling (zero gating/pumping)."""
    src = Path(vocals_raw_path).resolve()
    dst = Path(vocals_clean_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not force and dst.exists() and dst.stat().st_size > 4096:
        return dst

    tmp_eq = dst.with_name(dst.stem + "_pre_warmth.wav")
    af_chain = ",".join(
        [
            "highpass=f=75:poles=2",
            "equalizer=f=280:t=q:w=1.2:g=-0.9",
            "equalizer=f=3500:t=q:w=1.3:g=0.9",
            "equalizer=f=6800:t=q:w=2.4:g=-1.4",
            "alimiter=limit=0.88:attack=2:release=45:level=disabled",
        ]
    )
    run_ffmpeg(
        [
            "-y",
            "-i",
            str(src),
            "-af",
            af_chain,
            "-ar",
            str(TARGET_SR),
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(tmp_eq),
        ]
    )

    audio, sr = sf.read(str(tmp_eq), dtype="float32", always_2d=True)
    polished = _add_subtle_room_warmth(audio, sr)

    raw_info = sf.info(str(src))
    target_frames = raw_info.frames
    if polished.shape[0] > target_frames:
        polished = polished[:target_frames]
    elif polished.shape[0] < target_frames:
        pad = np.zeros((target_frames - polished.shape[0], polished.shape[1]), dtype=np.float32)
        polished = np.vstack([polished, pad])

    sf.write(str(dst), polished, sr, subtype="PCM_24")
    try:
        tmp_eq.unlink(missing_ok=True)
    except OSError:
        pass
    return dst


def separate_speech_uvr5(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    director_script: str | Path | dict[str, Any] | None = None,
    primary_model: str = "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
    fallback_model: str = "UVR-MDX-NET-Inst_HQ_3.onnx",
    rescue_threshold_db: float = -5.0,
    force: bool = False,
    out_filename: str = "vocals_uvr5_clean.wav",
    report_filename: str = "vocal_qa_report.json",
) -> tuple[Path, VocalSeparationReport]:
    """UVR5-powered localized vocal separation (BS-RoFormer + DBS speech + frame-level anti-swallow rescue).

    1. Extracts only localized active windows around `director_script` segments (+-5s) so long VODs finish quickly.
    2. Stage 1 runs UVR5 SOTA `BS-RoFormer` (via `audio-separator`) to strip instruments cleanly while
       preserving VTuber crying/shouting/laughing harmonics.
    3. Stage 2 optionally runs `DBS-BSRNN-DnR` to suppress background singer vocals in pauses, while performing
       80ms frame-level RMS rescue from Stage 1 RoFormer inside every dialogue cue whenever Stage 2 attenuates
       by more than `rescue_threshold_db` (-2.5 dB).
    4. Stage 3 applies transparent EQ + soft limiter without downward gating so breath/onset/tail never clips.
    """
    from vclip.utils.ffmpeg import probe_media

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    out_final = out_root / out_filename
    report_path = out_root / report_filename

    script_obj: dict[str, Any] = {}
    if isinstance(director_script, dict):
        script_obj = director_script
    elif director_script is not None:
        sp = Path(director_script).resolve()
        if sp.exists():
            script_obj = json.loads(sp.read_text(encoding="utf-8"))

    if not force and out_final.exists() and out_final.stat().st_size > 4096 and report_path.exists():
        cached_rep = json.loads(report_path.read_text(encoding="utf-8"))
        return out_final, VocalSeparationReport(**cached_rep)

    vp = Path(video_path).resolve()
    mi = probe_media(vp)
    total_dur = float(mi.duration or 0.0)
    if total_dur <= 0.0:
        raise RuntimeError(f"无法读取视频时长: {vp}")

    _sc_s, _sc_e, cues, sc_windows = extract_cues_and_windows_from_script(script_obj)
    active_windows = _merge_active_windows(script_obj, total_dur, padding_sec=5.0, merge_gap_sec=8.0)
    span_end_s = min(total_dur, max(e for _, e in active_windows) + 2.0)
    out_total_frames = int(round(span_end_s * TARGET_SR))

    # Extract full sample-accurate 48kHz mix once to eliminate MP4 keyframe seek drift
    raw_wav = extract_full_audio_48k(vp, out_root / "orig_48k.wav", force=False)

    stage1_full = np.zeros((out_total_frames, 2), dtype=np.float32)
    stage2_full = np.zeros((out_total_frames, 2), dtype=np.float32)
    notes: list[str] = []

    uvr5_cache = _cache_root() / "uvr5"
    uvr5_cache.mkdir(parents=True, exist_ok=True)
    tmp_uvr_dir = out_root / "_uvr5_tmp"
    tmp_uvr_dir.mkdir(parents=True, exist_ok=True)

    # Stage 1: UVR5 BS-RoFormer on localized windows
    from audio_separator.separator import Separator

    _ensure_hf_home()
    _ensure_torch_home()
    sep = Separator(
        model_file_dir=str(uvr5_cache),
        output_dir=str(tmp_uvr_dir),
        output_format="WAV",
        output_single_stem="Vocals",
        sample_rate=44100,
        normalization_threshold=0.9,
        use_autocast=torch.cuda.is_available(),
    )
    model_loaded = primary_model
    try:
        sep.load_model(model_filename=primary_model)
    except Exception as exc:
        notes.append(f"主模型 {primary_model} 加载失败 ({exc})，已回退至 {fallback_model}")
        model_loaded = fallback_model
        sep.load_model(model_filename=fallback_model)

    win_arrays_48: list[tuple[float, float, np.ndarray, np.ndarray]] = []
    try:
        for idx, (ws, we) in enumerate(active_windows):
            i0 = int(round(ws * TARGET_SR))
            expected_n = max(1, int(round(we * TARGET_SR)) - i0)
            raw_win_48, _ = sf.read(
                str(raw_wav),
                start=i0,
                frames=expected_n,
                dtype="float32",
                always_2d=True,
            )
            if raw_win_48.shape[0] < expected_n:
                raw_win_48 = np.pad(raw_win_48, ((0, expected_n - raw_win_48.shape[0]), (0, 0)))

            win_wav = tmp_uvr_dir / f"win_{idx:02d}_in.wav"
            raw_win_44 = resample_poly(raw_win_48, up=147, down=160, axis=0).astype(np.float32)
            sf.write(str(win_wav), raw_win_44, 44100, subtype="FLOAT")

            out_files = sep.separate(str(win_wav), custom_output_names={"Vocals": f"win_{idx:02d}_vocals"})
            if not out_files:
                raise RuntimeError(f"UVR5 未输出分离文件: window {idx}")
            voc_cand = Path(out_files[0])
            if not voc_cand.is_absolute():
                voc_cand = tmp_uvr_dir / voc_cand

            v44, sr44 = sf.read(str(voc_cand), dtype="float32", always_2d=True)
            if sr44 == 44100:
                v48 = resample_poly(v44, up=160, down=147, axis=0).astype(np.float32)
            elif sr44 == TARGET_SR:
                v48 = v44
            else:
                v48 = resample_poly(v44, up=TARGET_SR, down=sr44, axis=0).astype(np.float32)

            if v48.shape[0] > expected_n:
                v48 = v48[:expected_n]
            elif v48.shape[0] < expected_n:
                v48 = np.pad(v48, ((0, expected_n - v48.shape[0]), (0, 0)))

            pk = float(np.max(np.abs(v48)))
            if pk > 0.94:
                v48 *= 0.94 / pk

            end_clip = min(out_total_frames, i0 + expected_n)
            take_n = max(0, end_clip - i0)
            if take_n > 0:
                stage1_full[i0:end_clip] = v48[:take_n]
                win_arrays_48.append((ws, we, v48[:take_n], raw_win_48[:take_n]))

            for p in (win_wav, voc_cand):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
    finally:
        del sep
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        try:
            tmp_uvr_dir.rmdir()
        except OSError:
            pass

    # Stage 2: DBS-BSRNN-DnR pause singing suppression + 80ms frame-level Stage-1 anti-swallow rescue
    dbs_applied = False
    rescued_cues: set[tuple[float, float]] = set()
    stage2_full[:] = stage1_full

    try:
        from dbs.engine import separate as dbs_separate
        from dbs.models import DBSBSRNN

        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        dbs_model = DBSBSRNN.from_pretrained("JusperLee/DBS-BSRNN-DnR").eval().to(device)
        try:
            for ws, we, v48, raw_win_48 in win_arrays_48:
                n48 = v48.shape[0]
                v48_mono = v48.mean(axis=1).astype(np.float32)
                raw_mono48 = raw_win_48.mean(axis=1).astype(np.float32)
                mono44 = resample_poly(raw_mono48, up=147, down=160).astype(np.float32)
                mix_t = torch.from_numpy(mono44).view(1, 1, -1).to(device)
                with torch.inference_mode():
                    _, dbs_sfx_44, dbs_sp_44 = dbs_separate(
                        dbs_model,
                        mix_t,
                        {"mode": "chunked", "chunk_seconds": 3.0, "hop_seconds": 1.5},
                        sample_rate=44100,
                    )[0]
                sp_44 = dbs_sp_44.detach().cpu().numpy().reshape(-1).astype(np.float32)
                sfx_44 = dbs_sfx_44.detach().cpu().numpy().reshape(-1).astype(np.float32)
                del mix_t, dbs_sp_44, dbs_sfx_44

                sp_48 = resample_poly(sp_44, up=160, down=147).astype(np.float32)[:n48]
                sfx_48 = resample_poly(sfx_44, up=160, down=147).astype(np.float32)[:n48]
                if len(sp_48) < n48:
                    sp_48 = np.pad(sp_48, (0, n48 - len(sp_48)))
                if len(sfx_48) < n48:
                    sfx_48 = np.pad(sfx_48, (0, n48 - len(sfx_48)))

                # Blend attenuated sfx only in explicit high-emotion windows
                w_sfx = np.zeros(n48, dtype=np.float32)
                for sws, swe, swv in sc_windows:
                    _paint_sfx_window(w_sfx, sws, swe, ws, swv, fade_ms=60.0)
                base_mono = (sp_48 + 0.35 * w_sfx * sfx_48).astype(np.float32)

                # Frame-level anti-swallow rescue against Stage 1 RoFormer inside padded dialogue cues
                w_rescue = np.zeros(n48, dtype=np.float32)
                frame_len = int(round(0.080 * TARGET_SR))
                hop_len = int(round(0.040 * TARGET_SR))
                for cs, ce, _txt in cues:
                    p_s = max(ws, cs - 0.14)
                    p_e = min(we, ce + 0.16)
                    if p_e <= p_s:
                        continue
                    c0 = max(0, int(round((p_s - ws) * TARGET_SR)))
                    c1 = min(n48, int(round((p_e - ws) * TARGET_SR)))
                    cue_triggered = False
                    for pos in range(c0, max(c0 + 1, c1 - frame_len + 1), hop_len):
                        f1 = min(n48, pos + frame_len)
                        ft0 = ws + (pos / TARGET_SR)
                        ft1 = ws + (f1 / TARGET_SR)
                        has_vsfx = any(sws <= ft1 and swe >= ft0 for sws, swe, _ in sc_windows)
                        thr = -3.5 if has_vsfx else rescue_threshold_db
                        r_s1 = _rms_db(v48_mono[pos:f1])
                        r_s2 = _rms_db(base_mono[pos:f1])
                        if r_s1 > -30.0 and (r_s2 - r_s1) < thr:
                            t_a = ft0 - 0.03
                            t_b = ft1 + 0.04
                            _paint_sfx_window(w_rescue, t_a, t_b, ws, 1.0, fade_ms=55.0)
                            cue_triggered = True
                    if cue_triggered:
                        rescued_cues.add((cs, ce))

                # Also rescue high-energy cries/laughs/screams in explicit vocal_sfx_windows between cues
                for sws, swe, _ in sc_windows:
                    p_s = max(ws, sws)
                    p_e = min(we, swe)
                    if p_e <= p_s:
                        continue
                    c0 = max(0, int(round((p_s - ws) * TARGET_SR)))
                    c1 = min(n48, int(round((p_e - ws) * TARGET_SR)))
                    for pos in range(c0, max(c0 + 1, c1 - frame_len + 1), hop_len):
                        f1 = min(n48, pos + frame_len)
                        ft0 = ws + (pos / TARGET_SR)
                        ft1 = ws + (f1 / TARGET_SR)
                        r_s1 = _rms_db(v48_mono[pos:f1])
                        r_s2 = _rms_db(base_mono[pos:f1])
                        if r_s1 > -26.0 and (r_s2 - r_s1) < -3.5:
                            _paint_sfx_window(w_rescue, ft0 - 0.03, ft1 + 0.04, ws, 1.0, fade_ms=55.0)

                # Blend frame-wise: Stage 2 (clean pauses & bg-singer stripped) + Stage 1 rescue (full cries/laughs)
                rescued_stereo = (
                    (1.0 - w_rescue)[:, None] * np.stack([base_mono, base_mono], axis=1)
                    + w_rescue[:, None] * v48
                ).astype(np.float32)

                pk2 = float(np.max(np.abs(rescued_stereo)))
                if pk2 > 0.94:
                    rescued_stereo *= 0.94 / pk2

                i0 = int(round(ws * TARGET_SR))
                stage2_full[i0 : i0 + n48] = rescued_stereo
        finally:
            del dbs_model
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        dbs_applied = True
    except ImportError:
        notes.append("未安装 dbs，已直接使用 UVR5 BS-RoFormer 纯净人声轨。")

    # Stage 3: Transparent broadcast polish (no downward expander / heavy comp)
    pre_polish = out_root / (Path(out_filename).stem + "_pre_polish.wav")
    sf.write(str(pre_polish), stage2_full, TARGET_SR, subtype="PCM_24")
    polish_vocals_transparent(pre_polish, out_final, force=True)
    try:
        pre_polish.unlink(missing_ok=True)
    except OSError:
        pass

    # Stage 4: Per-cue RMS diagnostics relative to Stage 1 BS-RoFormer
    new_clean, _ = sf.read(str(out_final), dtype="float32", always_2d=True)
    cue_diags: list[dict[str, Any]] = []
    for cs, ce, txt in cues:
        a, b = max(0, int(round(cs * TARGET_SR))), min(out_total_frames, int(round(ce * TARGET_SR)))
        r_raw = _rms_db(stage1_full[a:b])
        r_cln = _rms_db(new_clean[a:b])
        cue_diags.append(
            asdict(
                VocalCueDiagnostic(
                    src_start=round(cs, 3),
                    src_end=round(ce, 3),
                    text=txt,
                    raw_rms_db=round(r_raw, 2),
                    clean_rms_db=round(r_cln, 2),
                    delta_db=round(r_cln - r_raw, 2),
                    auto_sfx_restored=(cs, ce) in rescued_cues,
                    stage1_rescued=(cs, ce) in rescued_cues,
                )
            )
        )

    gap_diags: list[dict[str, Any]] = []
    for i in range(len(cues) - 1):
        gs = cues[i][1] + 0.12
        ge = cues[i + 1][0] - 0.12
        if 0.45 <= (ge - gs) <= 6.0:
            a, b = max(0, int(round(gs * TARGET_SR))), min(out_total_frames, int(round(ge * TARGET_SR)))
            r_raw = _rms_db(stage1_full[a:b])
            r_cln = _rms_db(new_clean[a:b])
            gap_diags.append(
                {
                    "gap_start": round(gs, 3),
                    "gap_end": round(ge, 3),
                    "raw_rms_db": round(r_raw, 2),
                    "clean_rms_db": round(r_cln, 2),
                    "suppression_db": round(r_cln - r_raw, 2),
                }
            )

    notes.append(f"UVR5 主模型: {model_loaded} | 局部推理窗口: {len(active_windows)} 个")
    report = VocalSeparationReport(
        video_path=str(vp),
        vocals_clean_path=str(out_final),
        mode_used="uvr5_roformer",
        slice_start_s=active_windows[0][0],
        slice_end_s=active_windows[-1][1],
        dbs_applied=dbs_applied,
        clearvoice_applied=False,
        auto_restored_count=len(rescued_cues),
        cue_diagnostics=cue_diags,
        gap_diagnostics=gap_diags,
        notes=notes,
    )
    report_path.write_text(json.dumps(asdict(report), ensure_ascii=False, indent=2), encoding="utf-8")
    return out_final, report
