"""Sample-accurate vocal splicing, SFX placement, sidechain-ducked BGM, and Bilibili EBU R128 mastering."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.ndimage import uniform_filter1d

from vclip.audio.separator import AudioMetrics, TARGET_SR, analyze_wav
from vclip.audio.sfx_bank import REQUIRED_SFX_KEYS, ensure_bgm_asset, ensure_sfx_bank
from vclip.config import resolve_project_root
from vclip.utils.ffmpeg import find_ffmpeg, find_ffprobe, run_ffmpeg

SR = TARGET_SR

# Per-SFX musical calibration gains (calibrated for script volume ~0.55-0.75)
SFX_DEFAULT_GAIN: dict[str, float] = {
    "hook_sting": 0.58,
    "whoosh": 0.62,
    "pop": 0.52,
    "ding": 0.48,
    "boom": 0.65,
    "wooden_fish": 0.64,
    "crow": 0.55,
    "alarm": 0.48,
    "sparkle": 0.52,
    "record_scratch": 0.48,
    "smpte_beep": 0.72,
    "shutter": 0.72,
    "bonk": 0.62,
}

SFX_ALIASES: dict[str, str] = {
    "woodfish": "wooden_fish",
    "muyu": "wooden_fish",
    "merit": "wooden_fish",
    "sting": "hook_sting",
    "transition": "whoosh",
    "swoosh": "whoosh",
    "bubble": "pop",
    "bell": "ding",
    "chime": "ding",
    "impact": "boom",
    "vine_boom": "boom",
    "freeze": "crow",
    "wind": "crow",
    "caution": "alarm",
    "warning": "alarm",
    "twinkle": "sparkle",
    "magic": "sparkle",
    "scratch": "record_scratch",
    "vinyl_scratch": "record_scratch",
    "brake": "record_scratch",
    "beep": "smpte_beep",
    "censor": "smpte_beep",
    "censor_beep": "smpte_beep",
    "smpte": "smpte_beep",
    "camera": "shutter",
    "camera_shutter": "shutter",
    "snap": "shutter",
    "freeze_shutter": "shutter",
    "hit": "bonk",
    "thwack": "bonk",
    "knock": "bonk",
    "boink": "bonk",
}


@dataclass
class CutSpan:
    cut_id: str
    src_start: float
    src_end: float
    dst_start: float
    dst_end: float
    out_start_sample: int
    out_end_sample: int
    crossfade_ms: float
    is_hook: bool = False


@dataclass
class MixReport:
    script_path: str
    expected_duration_sec: float
    hook_duration_sec: float
    num_cuts: int
    num_sfx_placed: int
    num_sfx_skipped: int
    max_silence_gap_sec: float
    vocals_cut: dict[str, Any]
    sfx_track: dict[str, Any]
    master_mix: dict[str, Any]
    ffprobe_durations: dict[str, float]
    sync_delta_ms: float
    cuts: list[dict[str, Any]]
    placed_sfx: list[dict[str, Any]]
    num_bgm_dropouts: int = 0
    bgm_dropouts: list[dict[str, Any]] = field(default_factory=list)
    bgm_tracks_used: list[dict[str, Any]] = field(default_factory=list)
    boundary_diagnostics: list[dict[str, Any]] = field(default_factory=list)


def _resolve_sfx_key(raw_key: str) -> str:
    key = (raw_key or "").strip().lower().replace("-", "_").replace(" ", "_")
    if key in REQUIRED_SFX_KEYS:
        return key
    if key in SFX_ALIASES:
        return SFX_ALIASES[key]
    for candidate in REQUIRED_SFX_KEYS:
        if candidate in key or key in candidate:
            return candidate
    return "pop"


def build_edited_timeline(script: dict[str, Any], sr: int = SR) -> tuple[list[CutSpan], int, float]:
    """Build exact zero-drift sample-aligned cut spans from director_script.json."""
    raw_items: list[tuple[str, float, float, float, bool]] = []

    hook = script.get("hook")
    if isinstance(hook, dict):
        hs = float(hook.get("start", 0.0))
        he = float(hook.get("end", 0.0))
        if he > hs + 0.01:
            raw_items.append(("hook", hs, he, 25.0, True))

    for idx, seg in enumerate(script.get("segments", [])):
        ss = float(seg["start"])
        se = float(seg["end"])
        if se <= ss + 0.01:
            continue
        seg_id = str(seg.get("id", f"seg_{idx + 1:02d}"))
        xf_ms = float(seg.get("crossfade_ms", 30.0))
        xf_ms = float(np.clip(xf_ms, 8.0, 40.0))
        raw_items.append((seg_id, ss, se, xf_ms, False))

    cuts: list[CutSpan] = []
    cum_t = 0.0
    for cut_id, ss, se, xf_ms, is_hook in raw_items:
        dur = se - ss
        dst_s = cum_t
        dst_e = cum_t + dur
        out_s = int(round(dst_s * sr))
        out_e = int(round(dst_e * sr))
        cuts.append(
            CutSpan(
                cut_id=cut_id,
                src_start=ss,
                src_end=se,
                dst_start=dst_s,
                dst_end=dst_e,
                out_start_sample=out_s,
                out_end_sample=out_e,
                crossfade_ms=xf_ms,
                is_hook=is_hook,
            )
        )
        cum_t = dst_e

    total_samples = int(round(cum_t * sr))
    return cuts, total_samples, cum_t


def _extract_src_slice(src: np.ndarray, start_idx: int, length: int) -> np.ndarray:
    """Safely extract `length` stereo samples starting at `start_idx` with zero-padding if out of bounds."""
    n_src, ch = src.shape
    out = np.zeros((length, ch), dtype=np.float32)
    src_s = max(0, start_idx)
    src_e = min(n_src, start_idx + length)
    if src_e > src_s:
        dst_s = src_s - start_idx
        out[dst_s : dst_s + (src_e - src_s)] = src[src_s:src_e]
    return out


def splice_vocals_zero_drift(
    vocals_clean: np.ndarray,
    cuts: list[CutSpan],
    total_samples: int,
    sr: int = SR,
) -> np.ndarray:
    """Splice vocals_clean using exact cumulative sample positions and smooth 25-35ms micro-crossfades.

    At body-to-body boundaries we perform a centered equal-power crossfade using a small
    half-crossfade margin from the continuous source audio so the edited timeline duration
    is preserved to the exact sample (ZERO lip-sync drift across 30+ cuts!).
    At the hook->main boundary we apply crisp in-place cosine edge fades so cold-open
    syllables never bleed into main segment 0.
    """
    out = np.zeros((total_samples, 2), dtype=np.float32)
    n_cuts = len(cuts)

    for i, cut in enumerate(cuts):
        out_s = cut.out_start_sample
        out_e = min(cut.out_end_sample, total_samples)
        seg_len = out_e - out_s
        if seg_len <= 0:
            continue

        src_s = int(round(cut.src_start * sr))
        prev_cut = cuts[i - 1] if i > 0 else None
        next_cut = cuts[i + 1] if i + 1 < n_cuts else None

        # Decide left boundary style
        if prev_cut is None:
            # Very start of video: clean 12ms fade-in
            left_pad = 0
            left_in_fade = min(int(round(0.012 * sr)), seg_len // 4)
        elif prev_cut.is_hook and not cut.is_hook:
            # Hook -> Main boundary: crisp 18ms in-place cosine fade-in (no syllable bleed)
            left_pad = 0
            left_in_fade = min(int(round(0.018 * sr)), seg_len // 4)
        else:
            # Body -> Body boundary: centered equal-power crossfade
            xf_ms = min(cut.crossfade_ms, prev_cut.crossfade_ms)
            half_xf = int(round((xf_ms * 0.5) * sr / 1000.0))
            max_half = min(seg_len // 5, (prev_cut.out_end_sample - prev_cut.out_start_sample) // 5)
            left_pad = min(half_xf, max_half)
            left_in_fade = 0

        # Decide right boundary style
        if next_cut is None:
            # Very end of video: smooth 35ms fade-out
            right_pad = 0
            right_out_fade = min(int(round(0.035 * sr)), seg_len // 4)
        elif cut.is_hook and not next_cut.is_hook:
            # Hook -> Main boundary: crisp 18ms in-place cosine fade-out
            right_pad = 0
            right_out_fade = min(int(round(0.018 * sr)), seg_len // 4)
        else:
            xf_ms = min(cut.crossfade_ms, next_cut.crossfade_ms)
            half_xf = int(round((xf_ms * 0.5) * sr / 1000.0))
            max_half = min(seg_len // 5, (next_cut.out_end_sample - next_cut.out_start_sample) // 5)
            right_pad = min(half_xf, max_half)
            right_out_fade = 0

        ext_len = left_pad + seg_len + right_pad
        chunk = _extract_src_slice(vocals_clean, src_s - left_pad, ext_len)

        # Apply equal-power crossfade ramps on extended margins
        if left_pad > 0:
            xf_n = 2 * left_pad
            t_in = np.linspace(0.0, 0.5 * np.pi, xf_n, dtype=np.float32)
            chunk[:xf_n] *= np.sin(t_in)[:, None]
        elif left_in_fade > 1:
            t_in = np.linspace(0.0, 0.5 * np.pi, left_in_fade, dtype=np.float32)
            chunk[:left_in_fade] *= np.sin(t_in)[:, None]

        if right_pad > 0:
            xf_n = 2 * right_pad
            t_out = np.linspace(0.0, 0.5 * np.pi, xf_n, dtype=np.float32)
            chunk[-xf_n:] *= np.cos(t_out)[:, None]
        elif right_out_fade > 1:
            t_out = np.linspace(0.0, 0.5 * np.pi, right_out_fade, dtype=np.float32)
            chunk[-right_out_fade:] *= np.cos(t_out)[:, None]

        # Accumulate into output timeline at [out_s - left_pad, out_e + right_pad]
        dst_s = out_s - left_pad
        dst_e = dst_s + ext_len
        clip_s = max(0, dst_s)
        clip_e = min(total_samples, dst_e)
        if clip_e > clip_s:
            c_s = clip_s - dst_s
            c_e = c_s + (clip_e - clip_s)
            out[clip_s:clip_e] += chunk[c_s:c_e]

    return out


def audit_cut_boundaries(
    vocals_clean: np.ndarray,
    cuts: list[CutSpan],
    sr: int = SR,
    thresh_db: float = -24.0,
) -> list[dict[str, Any]]:
    """Audit each cut's exact onset/tail boundary against vocals_clean to detect clipped syllables."""
    n_src = vocals_clean.shape[0]
    win_n = max(1, int(round(0.040 * sr)))  # +-40ms check window
    diags: list[dict[str, Any]] = []

    def _win_rms_db(center_idx: int) -> float:
        i0 = max(0, center_idx - win_n)
        i1 = min(n_src, center_idx + win_n)
        if i1 <= i0:
            return -96.0
        seg = vocals_clean[i0:i1]
        rms = float(np.sqrt(np.mean(seg.astype(np.float32) ** 2)))
        return round(float(20.0 * np.log10(max(1e-6, rms))), 2)

    for c in cuts:
        s_idx = int(round(c.src_start * sr))
        e_idx = int(round(c.src_end * sr))
        onset_db = _win_rms_db(s_idx)
        tail_db = _win_rms_db(e_idx)
        diags.append(
            {
                "cut_id": c.cut_id,
                "src_start": round(c.src_start, 3),
                "src_end": round(c.src_end, 3),
                "onset_rms_db": onset_db,
                "tail_rms_db": tail_db,
                "onset_clip_risk": bool(onset_db > thresh_db),
                "tail_clip_risk": bool(tail_db > thresh_db),
            }
        )
    return diags


def _map_src_time_to_dst(
    src_t: float,
    cuts: list[CutSpan],
    *,
    prefer_hook: bool = False,
    tolerance_sec: float = 0.25,
) -> tuple[float | None, str]:
    """Map a source timestamp onto the edited timeline."""
    ordered = [c for c in cuts if c.is_hook == prefer_hook] + [c for c in cuts if c.is_hook != prefer_hook]
    # Exact match first
    for c in ordered:
        if c.src_start <= src_t <= c.src_end:
            return c.dst_start + (src_t - c.src_start), c.cut_id

    # Nearest boundary within tolerance (handles SFX cues placed slightly on cut edge)
    best_dist = tolerance_sec + 1.0
    best_dst: float | None = None
    best_id = ""
    for c in ordered:
        if src_t < c.src_start:
            d = c.src_start - src_t
            dst_candidate = c.dst_start
        else:
            d = src_t - c.src_end
            dst_candidate = c.dst_end
        if d <= tolerance_sec and d < best_dist:
            best_dist = d
            best_dst = dst_candidate
            best_id = c.cut_id
    return best_dst, best_id


def render_sfx_track(
    script: dict[str, Any],
    cuts: list[CutSpan],
    total_samples: int,
    sfx_paths: dict[str, Path],
    sr: int = SR,
) -> tuple[np.ndarray, list[dict[str, Any]], int]:
    """Place all scripted SFX cues (plus hook transition SFX) sample-accurately on 48kHz stereo track."""
    sfx_buf = np.zeros((total_samples, 2), dtype=np.float32)
    cache: dict[str, np.ndarray] = {}

    def _load_sfx(key: str) -> np.ndarray:
        if key not in cache:
            data, fs = sf.read(str(sfx_paths[key]), dtype="float32", always_2d=True)
            if fs != sr:
                raise RuntimeError(f"SFX {key} sample rate {fs} != {sr}")
            cache[key] = data
        return cache[key]

    placed: list[dict[str, Any]] = []
    skipped = 0

    def _mix_at(key: str, dst_time: float, volume: float, reason: str, cut_id: str) -> None:
        clip = _load_sfx(key)
        gain = SFX_DEFAULT_GAIN.get(key, 0.38) * float(np.clip(volume, 0.05, 2.0))
        start_idx = int(round(dst_time * sr))
        # Clamp slightly negative starts (e.g. pre-whoosh at t=0)
        clip_offset = 0
        if start_idx < 0:
            clip_offset = -start_idx
            start_idx = 0
        if start_idx >= total_samples or clip_offset >= clip.shape[0]:
            return
        avail = min(clip.shape[0] - clip_offset, total_samples - start_idx)
        sfx_buf[start_idx : start_idx + avail] += clip[clip_offset : clip_offset + avail] * gain
        placed.append(
            {
                "sfx_type": key,
                "dst_time": round(dst_time, 3),
                "volume": round(volume, 3),
                "effective_gain": round(gain, 3),
                "cut_id": cut_id,
                "reason": reason,
            }
        )

    # Index cuts by cut_id for exact schema v2.0 segment_id matching
    cut_by_id = {c.cut_id: c for c in cuts}
    body_cuts = [c for c in cuts if not c.is_hook]

    # 1. Hook SFX cues (schema v2.0 puts hook cues in hook.sfx_cues; fallback to transition_sfx)
    hook = script.get("hook")
    hook_cut = next((c for c in cuts if c.is_hook), None)
    if isinstance(hook, dict) and hook_cut is not None:
        hook_sfx_list = hook.get("sfx_cues")
        if isinstance(hook_sfx_list, list) and len(hook_sfx_list) > 0:
            for cue in hook_sfx_list:
                raw_type = str(cue.get("sfx_type") or cue.get("type") or "pop")
                key = _resolve_sfx_key(raw_type)
                vol = float(cue.get("volume", 0.7))
                reason = str(cue.get("reason", "hook_sfx"))
                src_t = float(cue.get("src_time", hook_cut.src_start))
                dst_t = hook_cut.dst_start + float(np.clip(src_t - hook_cut.src_start, 0.0, hook_cut.src_end - hook_cut.src_start))
                _mix_at(key, dst_t, vol, reason, "hook")
        else:
            trans_key_raw = str(hook.get("outro_sfx") or hook.get("transition_sfx") or "whoosh")
            trans_key = _resolve_sfx_key(trans_key_raw)
            trans_time = max(0.0, hook_cut.dst_end - 0.12)
            _mix_at(trans_key, trans_time, 0.7, "hook_to_main_transition", "hook")

    # 2. Main body scripted sfx_cues (strictly mapped to body segments, never duplicating hook)
    for cue in script.get("sfx_cues", []):
        raw_type = str(cue.get("sfx_type") or cue.get("type") or "pop")
        key = _resolve_sfx_key(raw_type)
        vol = float(cue.get("volume", 0.65))
        reason = str(cue.get("reason", ""))

        if "dst_time" in cue and cue["dst_time"] is not None:
            dst_t: float | None = float(cue["dst_time"])
            cut_id = "explicit_dst"
        else:
            src_t = float(cue.get("src_time", cue.get("time", -1.0)))
            seg_id = cue.get("segment_id")
            if seg_id and str(seg_id) in cut_by_id:
                c = cut_by_id[str(seg_id)]
                clamped_off = float(np.clip(src_t - c.src_start, 0.0, c.src_end - c.src_start))
                dst_t = c.dst_start + clamped_off
                cut_id = c.cut_id
            else:
                prefer_hook = bool(cue.get("in_hook", False) or cue.get("target") == "hook")
                search_cuts = cuts if prefer_hook else (body_cuts or cuts)
                dst_t, cut_id = _map_src_time_to_dst(src_t, search_cuts, prefer_hook=prefer_hook)

        if dst_t is None:
            skipped += 1
            continue

        _mix_at(key, dst_t, vol, reason, cut_id)

    # Soft safety ceiling on isolated SFX stem (-1.5 dBFS)
    peak = float(np.max(np.abs(sfx_buf)))
    if peak > 0.84:
        sfx_buf = np.tanh(sfx_buf / peak * 1.1) * (0.84 / np.tanh(1.1))

    return sfx_buf.astype(np.float32), placed, skipped


def resolve_bgm_dropouts(
    script: dict[str, Any],
    cuts: list[CutSpan],
) -> list[dict[str, Any]]:
    """Map script `bgm_dropouts` spans onto the edited timeline cleanly (backward-compatible)."""
    raw_dropouts = script.get("bgm_dropouts")
    if not isinstance(raw_dropouts, list) or not raw_dropouts:
        return []

    cut_by_id = {c.cut_id: c for c in cuts}
    body_cuts = [c for c in cuts if not c.is_hook]
    resolved: list[dict[str, Any]] = []

    for item in raw_dropouts:
        if not isinstance(item, dict):
            continue
        fade_out_ms = float(np.clip(float(item.get("fade_out_ms", 45.0)), 0.0, 2000.0))
        fade_in_ms = float(np.clip(float(item.get("fade_in_ms", 180.0)), 0.0, 4000.0))
        reason = str(item.get("reason", ""))

        if item.get("dst_start") is not None and item.get("dst_end") is not None:
            ds = float(item["dst_start"])
            de = float(item["dst_end"])
            if de > ds + 0.01:
                resolved.append(
                    {
                        "src_start": item.get("src_start"),
                        "src_end": item.get("src_end"),
                        "dst_start": round(ds, 6),
                        "dst_end": round(de, 6),
                        "fade_out_ms": fade_out_ms,
                        "fade_in_ms": fade_in_ms,
                        "cut_id": str(item.get("segment_id") or "explicit_dst"),
                        "reason": reason,
                    }
                )
            continue

        src_s_raw = item.get("src_start", item.get("start"))
        src_e_raw = item.get("src_end", item.get("end"))
        if src_s_raw is None or src_e_raw is None:
            continue
        src_s = float(src_s_raw)
        src_e = float(src_e_raw)
        if src_e <= src_s + 0.01:
            continue

        seg_id = item.get("segment_id")
        prefer_hook = bool(item.get("in_hook", False) or item.get("target") == "hook" or str(seg_id) == "hook")

        # Collect mapped destination sub-intervals
        sub_spans: list[tuple[float, float, str]] = []
        if seg_id and str(seg_id) in cut_by_id:
            anchor_cut = cut_by_id[str(seg_id)]
            # If dropout lies entirely within anchor_cut (with small edge tolerance), clamp inside it;
            # if it extends beyond anchor_cut into subsequent cuts, map across overlapping cuts.
            if src_e <= anchor_cut.src_end + 0.05:
                clamped_s = max(anchor_cut.src_start, min(src_s, anchor_cut.src_end))
                clamped_e = max(anchor_cut.src_start, min(src_e, anchor_cut.src_end))
                if clamped_e > clamped_s + 0.01:
                    sub_spans.append(
                        (
                            anchor_cut.dst_start + (clamped_s - anchor_cut.src_start),
                            anchor_cut.dst_start + (clamped_e - anchor_cut.src_start),
                            anchor_cut.cut_id,
                        )
                    )
            else:
                search_cuts = cuts if prefer_hook else (body_cuts or cuts)
                for c in search_cuts:
                    ov_s = max(src_s, c.src_start)
                    ov_e = min(src_e, c.src_end)
                    if ov_e > ov_s + 0.01:
                        sub_spans.append(
                            (
                                c.dst_start + (ov_s - c.src_start),
                                c.dst_start + (ov_e - c.src_start),
                                c.cut_id,
                            )
                        )
        else:
            search_cuts = cuts if prefer_hook else (body_cuts or cuts)
            for c in search_cuts:
                ov_s = max(src_s, c.src_start)
                ov_e = min(src_e, c.src_end)
                if ov_e > ov_s + 0.01:
                    sub_spans.append(
                        (
                            c.dst_start + (ov_s - c.src_start),
                            c.dst_start + (ov_e - c.src_start),
                            c.cut_id,
                        )
                    )

        if not sub_spans:
            continue

        # Merge contiguous destination spans (e.g. a dropout bridging two adjacent edited cuts)
        sub_spans.sort(key=lambda x: x[0])
        merged: list[list[Any]] = [[sub_spans[0][0], sub_spans[0][1], [sub_spans[0][2]]]]
        for ds, de, cid in sub_spans[1:]:
            if ds <= merged[-1][1] + 0.02:
                merged[-1][1] = max(merged[-1][1], de)
                if cid not in merged[-1][2]:
                    merged[-1][2].append(cid)
            else:
                merged.append([ds, de, [cid]])

        for ds, de, cids in merged:
            if de > ds + 0.01:
                resolved.append(
                    {
                        "src_start": round(src_s, 4),
                        "src_end": round(src_e, 4),
                        "dst_start": round(float(ds), 6),
                        "dst_end": round(float(de), 6),
                        "fade_out_ms": fade_out_ms,
                        "fade_in_ms": fade_in_ms,
                        "cut_id": "+".join(cids),
                        "reason": reason,
                    }
                )

    resolved.sort(key=lambda d: float(d["dst_start"]))
    return resolved


def _apply_bgm_dropout_envelope(
    gain_curve: np.ndarray,
    bgm_dropouts: list[dict[str, Any]],
    sr: int = SR,
) -> np.ndarray:
    """Multiply BGM ducking gain curve by smooth cosine dropout gates (0.0 across [dst_start, dst_end])."""
    if not bgm_dropouts:
        return gain_curve

    total_samples = gain_curve.shape[0]
    dropout_mask = np.ones(total_samples, dtype=np.float32)

    for dp in bgm_dropouts:
        dst_s = float(dp["dst_start"])
        dst_e = float(dp["dst_end"])
        fade_out_ms = float(dp.get("fade_out_ms", 45.0))
        fade_in_ms = float(dp.get("fade_in_ms", 180.0))

        s_idx = int(np.clip(round(dst_s * sr), 0, total_samples))
        e_idx = int(np.clip(round(dst_e * sr), 0, total_samples))
        if e_idx <= s_idx:
            continue

        cur_mask = np.ones(total_samples, dtype=np.float32)
        # Strict silence across [dst_start, dst_end]
        cur_mask[s_idx:e_idx] = 0.0

        # Left edge: crisp cosine brake (default 45ms) ending cleanly at dst_start
        fo_n = int(round(fade_out_ms * sr / 1000.0))
        if fo_n > 1 and s_idx > 0:
            fo_start = max(0, s_idx - fo_n)
            actual_fo = s_idx - fo_start
            if actual_fo > 1:
                ramp_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, actual_fo, dtype=np.float32)))
                cur_mask[fo_start:s_idx] = ramp_out

        # Right edge: smooth musical cosine return (default 180ms) starting at dst_end
        fi_n = int(round(fade_in_ms * sr / 1000.0))
        if fi_n > 1 and e_idx < total_samples:
            fi_end = min(total_samples, e_idx + fi_n)
            actual_fi = fi_end - e_idx
            if actual_fi > 1:
                ramp_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, actual_fi, dtype=np.float32)))
                cur_mask[e_idx:fi_end] = ramp_in

        dropout_mask *= cur_mask

    return (gain_curve * dropout_mask).astype(np.float32)


def _measure_bgm_dropouts(
    bgm_ducked: np.ndarray,
    resolved_dropouts: list[dict[str, Any]],
    sr: int = SR,
) -> list[dict[str, Any]]:
    """Programmatically verify BGM energy inside every dropout span (< -60 dBFS)."""
    total_samples = bgm_ducked.shape[0]
    verified: list[dict[str, Any]] = []

    for dp in resolved_dropouts:
        s_idx = int(np.clip(round(float(dp["dst_start"]) * sr), 0, total_samples))
        e_idx = int(np.clip(round(float(dp["dst_end"]) * sr), 0, total_samples))
        seg = bgm_ducked[s_idx:e_idx]
        if seg.size > 0:
            rms = float(np.sqrt(np.mean(seg**2)))
            peak = float(np.max(np.abs(seg)))
        else:
            rms = 0.0
            peak = 0.0
        rms_db = round(float(20.0 * np.log10(max(rms, 1e-6))), 2)
        peak_db = round(float(20.0 * np.log10(max(peak, 1e-6))), 2)

        # Reference BGM RMS 0.5s before fade-out for contrast verification
        fo_n = int(round(float(dp.get("fade_out_ms", 45.0)) * sr / 1000.0))
        pre_e = max(0, s_idx - fo_n)
        pre_s = max(0, pre_e - int(round(0.5 * sr)))
        pre_seg = bgm_ducked[pre_s:pre_e]
        pre_rms = float(np.sqrt(np.mean(pre_seg**2))) if pre_seg.size > 0 else 0.0
        pre_rms_db = round(float(20.0 * np.log10(max(pre_rms, 1e-6))), 2)

        entry = dict(dp)
        entry["bgm_rms_dbfs"] = rms_db
        entry["bgm_peak_dbfs"] = peak_db
        entry["bgm_pre_rms_dbfs"] = pre_rms_db
        entry["verified_silent"] = bool(rms_db < -60.0 and peak_db < -60.0)
        verified.append(entry)

    return verified


def _apply_cue_soft_gate(
    vocals_cut: np.ndarray,
    script: dict[str, Any],
    cuts: list[CutSpan],
    sr: int = SR,
    floor_db: float = -10.0,
    pre_pad_s: float = 0.30,
    post_pad_s: float = 0.45,
    ramp_s: float = 0.085,
    min_gap_s: float = 1.20,
) -> np.ndarray:
    """Gently duck non-speech gaps between curated cues so residual singing bleed never leaks in pauses."""
    total_samples = vocals_cut.shape[0]
    if total_samples == 0:
        return vocals_cut

    cut_by_id = {c.cut_id: c for c in cuts}
    intervals: list[tuple[float, float]] = []

    hook = script.get("hook")
    if hook and "hook" in cut_by_id:
        hc = cut_by_id["hook"]
        h_cues = hook.get("curated_cues") or []
        if h_cues:
            for c in h_cues:
                cs = max(hc.src_start, min(hc.src_end, float(c["src_start"])))
                ce = max(hc.src_start, min(hc.src_end, float(c["src_end"])))
                if ce > cs:
                    intervals.append((hc.dst_start + (cs - hc.src_start), hc.dst_start + (ce - hc.src_start)))
        else:
            intervals.append((hc.dst_start, hc.dst_end))

    for seg in script.get("segments", []):
        sid = str(seg.get("id") or "")
        if sid not in cut_by_id:
            continue
        sc = cut_by_id[sid]
        cues = seg.get("curated_cues") or []
        if cues:
            for c in cues:
                cs = max(sc.src_start, min(sc.src_end, float(c["src_start"])))
                ce = max(sc.src_start, min(sc.src_end, float(c["src_end"])))
                if ce > cs:
                    intervals.append((sc.dst_start + (cs - sc.src_start), sc.dst_start + (ce - sc.src_start)))
        else:
            intervals.append((sc.dst_start, sc.dst_end))

    for win in script.get("vocal_sfx_windows") or []:
        if not isinstance(win, dict):
            continue
        ws_s = float(win.get("src_start", 0.0))
        ws_e = float(win.get("src_end", 0.0))
        if ws_e <= ws_s:
            continue
        for c in cuts:
            ov_s = max(c.src_start, ws_s)
            ov_e = min(c.src_end, ws_e)
            if ov_e > ov_s:
                intervals.append((c.dst_start + (ov_s - c.src_start), c.dst_start + (ov_e - c.src_start)))

    if not intervals:
        return vocals_cut

    # Expand with padding and merge overlapping or short-gap (< min_gap_s) active speech windows
    padded = sorted(
        (max(0.0, s - pre_pad_s), min(total_samples / sr, e + post_pad_s))
        for s, e in intervals
    )
    merged: list[list[float]] = []
    for s, e in padded:
        if not merged or s - merged[-1][1] >= min_gap_s:
            merged.append([s, e])
        else:
            merged[-1][1] = max(merged[-1][1], e)

    floor_lin = float(10.0 ** (floor_db / 20.0))
    env = np.full(total_samples, floor_lin, dtype=np.float32)
    ramp_n = max(1, int(round(ramp_s * sr)))

    for s_sec, e_sec in merged:
        s_idx = int(np.clip(round(s_sec * sr), 0, total_samples))
        e_idx = int(np.clip(round(e_sec * sr), 0, total_samples))
        if e_idx <= s_idx:
            continue
        env[s_idx:e_idx] = 1.0

        fi_start = max(0, s_idx - ramp_n)
        fi_n = s_idx - fi_start
        if fi_n > 1:
            ramp = floor_lin + (1.0 - floor_lin) * (
                0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fi_n, dtype=np.float32)))
            )
            env[fi_start:s_idx] = np.maximum(env[fi_start:s_idx], ramp)

        fo_end = min(total_samples, e_idx + ramp_n)
        fo_n = fo_end - e_idx
        if fo_n > 1:
            ramp = floor_lin + (1.0 - floor_lin) * (
                0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fo_n, dtype=np.float32)))
            )
            env[e_idx:fo_end] = np.maximum(env[e_idx:fo_end], ramp)

    return (vocals_cut * env[:, None]).astype(np.float32)


def _load_bgm_48k_stereo(bgm_path: Path, sr: int = SR) -> np.ndarray:
    """Load any BGM file (.wav/.mp3/.flac/.m4a/.ogg) and decode/resample to 48kHz stereo float32."""
    p = Path(bgm_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"BGM 文件不存在: {p}")
    if p.suffix.lower() in (".wav", ".flac"):
        try:
            data, bgm_sr = sf.read(str(p), dtype="float32", always_2d=True)
            if bgm_sr == sr:
                if data.shape[1] == 1:
                    data = np.repeat(data, 2, axis=1)
                elif data.shape[1] > 2:
                    data = data[:, :2]
                return data.astype(np.float32)
        except Exception:
            pass

    ffmpeg_bin = find_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(p),
            "-vn",
            "-ac",
            "2",
            "-ar",
            str(sr),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"解码 BGM 失败 ({p}): {proc.stderr.decode('utf-8', errors='replace')[-500:]}")
    arr = np.frombuffer(proc.stdout, dtype=np.float32)
    n_frames = arr.size // 2
    return arr[: n_frames * 2].reshape(n_frames, 2).copy()


def _duck_bgm_segment(
    bgm_raw: np.ndarray,
    vocals_seg: np.ndarray,
    target_samples: int,
    *,
    start_offset_s: float = 0.0,
    hook_samples: int = 0,
    speech_db: float = -20.5,
    pause_db: float = -16.5,
    sr: int = SR,
) -> np.ndarray:
    """Slice/tile BGM from `start_offset_s` to `target_samples` and sidechain-duck against `vocals_seg`."""
    if target_samples <= 0:
        return np.zeros((0, 2), dtype=np.float32)

    off = int(round(max(0.0, start_offset_s) * sr))
    if bgm_raw.shape[0] > 0:
        off = off % bgm_raw.shape[0]
    rotated = np.vstack([bgm_raw[off:], bgm_raw[:off]]) if off > 0 else bgm_raw

    if rotated.shape[0] < target_samples:
        reps = int(np.ceil(target_samples / max(1, rotated.shape[0])))
        bgm = np.tile(rotated, (reps, 1))[:target_samples].copy()
    else:
        bgm = rotated[:target_samples].copy()

    hop = int(sr // 100)
    n_frames = int(np.ceil(target_samples / hop))
    pad_len = n_frames * hop - target_samples
    v_mono = 0.5 * (vocals_seg[:, 0] + vocals_seg[:, 1])
    if pad_len > 0:
        v_mono = np.pad(v_mono, (0, pad_len))
    v_rms = np.sqrt(np.mean(v_mono.reshape(n_frames, hop) ** 2, axis=1) + 1e-12)

    active_mask = v_rms > 10.0 ** (-42.0 / 20.0)
    speech_ref_rms = float(np.percentile(v_rms[active_mask], 70)) if np.any(active_mask) else 0.10
    bgm_rms = float(np.sqrt(np.mean(bgm**2) + 1e-12))

    speech_gain = (speech_ref_rms * (10.0 ** (speech_db / 20.0))) / bgm_rms
    pause_gain = (speech_ref_rms * (10.0 ** (pause_db / 20.0))) / bgm_rms

    thresh_lo = speech_ref_rms * (10.0 ** (-26.0 / 20.0))
    thresh_hi = speech_ref_rms * (10.0 ** (-12.0 / 20.0))
    activity = np.clip((v_rms - thresh_lo) / max(thresh_hi - thresh_lo, 1e-6), 0.0, 1.0)

    atk_coef = float(np.exp(-0.010 / 0.045))
    rel_coef = float(np.exp(-0.010 / 0.340))
    env = np.empty(n_frames, dtype=np.float32)
    cur = 0.0
    for i in range(n_frames):
        x = float(activity[i])
        cur = (atk_coef * cur + (1.0 - atk_coef) * x) if x > cur else (rel_coef * cur + (1.0 - rel_coef) * x)
        env[i] = cur
    env = uniform_filter1d(env, size=5, mode="nearest")

    gain_frames = pause_gain * (1.0 - env) + speech_gain * env
    if hook_samples > 0:
        hook_frames = min(n_frames, hook_samples // hop)
        gain_frames[:hook_frames] *= 10.0 ** (-1.5 / 20.0)

    t_frames = np.arange(n_frames, dtype=np.float64) * hop
    t_samples = np.arange(target_samples, dtype=np.float64)
    gain_curve = np.interp(t_samples, t_frames, gain_frames).astype(np.float32)
    return (bgm * gain_curve[:, None]).astype(np.float32)


def build_ducked_bgm(
    bgm_path: Path,
    vocals_cut: np.ndarray,
    total_samples: int,
    hook_end_sample: int,
    sr: int = SR,
    *,
    bgm_dropouts: list[dict[str, Any]] | None = None,
    speech_db: float = -20.5,
    pause_db: float = -16.5,
) -> np.ndarray:
    """Loop/trim BGM and apply smooth broadcast sidechain ducking driven by vocal RMS."""
    bgm_raw = _load_bgm_48k_stereo(bgm_path, sr=sr)
    bgm = _duck_bgm_segment(
        bgm_raw,
        vocals_cut,
        total_samples,
        hook_samples=hook_end_sample,
        speech_db=speech_db,
        pause_db=pause_db,
        sr=sr,
    )

    if bgm_dropouts:
        gain_curve = np.ones(total_samples, dtype=np.float32)
        gain_curve = _apply_bgm_dropout_envelope(gain_curve, bgm_dropouts, sr=sr)
        bgm *= gain_curve[:, None]

    # Smooth intro fade-in (0.45s) and musical outro fade-out (1.8s)
    fi_n = min(int(round(0.45 * sr)), total_samples // 4)
    if fi_n > 1:
        bgm[:fi_n] *= np.linspace(0.0, 1.0, fi_n, dtype=np.float32)[:, None]
    fo_n = min(int(round(1.80 * sr)), total_samples // 4)
    if fo_n > 1:
        ramp = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fo_n, dtype=np.float32)))
        bgm[-fo_n:] *= ramp[:, None]

    return bgm.astype(np.float32)


def _resolve_bgm_file(raw_path: str | Path, project_root: Path, script_dir: Path) -> Path:
    p = Path(raw_path)
    if p.is_absolute() and p.exists():
        return p
    for base in (script_dir, project_root, project_root / "assets" / "bgm", project_root / "assets" / "bgm" / "library"):
        cand = (base / p).resolve()
        if cand.exists():
            return cand
    return (project_root / p).resolve()


def build_multi_track_bgm(
    script: dict[str, Any],
    cuts: list[CutSpan],
    vocals_cut: np.ndarray,
    total_samples: int,
    hook_end_sample: int,
    default_bgm_path: Path,
    project_root: Path,
    script_dir: Path,
    *,
    bgm_dropouts: list[dict[str, Any]] | None = None,
    sr: int = SR,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Build single or multi-act BGM track from `bgm_tracks` (or `bgm_path` fallback) with smooth transitions."""
    default_speech_db = float(script.get("bgm_speech_db", -20.5))
    default_pause_db = float(script.get("bgm_pause_db", -16.5))
    raw_tracks = script.get("bgm_tracks")

    if not isinstance(raw_tracks, list) or not raw_tracks:
        single_raw = script.get("bgm_path")
        chosen_p = _resolve_bgm_file(single_raw, project_root, script_dir) if single_raw else default_bgm_path
        if not chosen_p.exists():
            chosen_p = default_bgm_path
        bgm_arr = build_ducked_bgm(
            chosen_p,
            vocals_cut,
            total_samples,
            hook_end_sample,
            sr=sr,
            bgm_dropouts=bgm_dropouts,
            speech_db=default_speech_db,
            pause_db=default_pause_db,
        )
        return bgm_arr, [
            {
                "path": str(chosen_p),
                "dst_start": 0.0,
                "dst_end": round(total_samples / sr, 3),
                "speech_db": default_speech_db,
                "pause_db": default_pause_db,
            }
        ]

    cut_by_id = {c.cut_id: c for c in cuts}
    resolved_spans: list[dict[str, Any]] = []
    for idx, tr in enumerate(raw_tracks):
        if not isinstance(tr, dict) or not tr.get("path"):
            continue
        p = _resolve_bgm_file(str(tr["path"]), project_root, script_dir)
        from_seg = tr.get("from_segment")
        to_seg = tr.get("to_segment")
        if tr.get("dst_start") is not None:
            ds = float(tr["dst_start"])
        elif from_seg and str(from_seg) in cut_by_id:
            ds = cut_by_id[str(from_seg)].dst_start
        else:
            ds = 0.0

        if tr.get("dst_end") is not None:
            de = float(tr["dst_end"])
        elif to_seg and str(to_seg) in cut_by_id:
            de = cut_by_id[str(to_seg)].dst_end
        else:
            de = total_samples / sr

        s_idx = int(np.clip(round(ds * sr), 0, total_samples))
        e_idx = int(np.clip(round(de * sr), 0, total_samples))
        if e_idx <= s_idx:
            continue

        resolved_spans.append(
            {
                "index": idx,
                "path": p,
                "s_idx": s_idx,
                "e_idx": e_idx,
                "dst_start": round(s_idx / sr, 3),
                "dst_end": round(e_idx / sr, 3),
                "start_offset_s": float(tr.get("start_offset_s", 0.0)),
                "speech_db": float(tr.get("speech_db", default_speech_db)),
                "pause_db": float(tr.get("pause_db", default_pause_db)),
                "crossfade_ms": float(np.clip(float(tr.get("crossfade_ms", 180.0)), 15.0, 2000.0)),
            }
        )

    if not resolved_spans:
        return build_multi_track_bgm(
            {k: v for k, v in script.items() if k != "bgm_tracks"},
            cuts,
            vocals_cut,
            total_samples,
            hook_end_sample,
            default_bgm_path,
            project_root,
            script_dir,
            bgm_dropouts=bgm_dropouts,
            sr=sr,
        )

    resolved_spans.sort(key=lambda x: x["s_idx"])
    bgm_out = np.zeros((total_samples, 2), dtype=np.float32)

    for i, sp in enumerate(resolved_spans):
        s_idx, e_idx = sp["s_idx"], sp["e_idx"]
        xf_n = int(round(sp["crossfade_ms"] * sr / 1000.0))
        half_xf = xf_n // 2
        pad_l = min(half_xf, s_idx) if i > 0 else 0
        pad_r = min(half_xf, total_samples - e_idx) if (i + 1 < len(resolved_spans)) else 0

        ext_s = s_idx - pad_l
        ext_e = e_idx + pad_r
        ext_len = ext_e - ext_s
        bgm_raw = _load_bgm_48k_stereo(sp["path"], sr=sr)
        seg_ducked = _duck_bgm_segment(
            bgm_raw,
            vocals_cut[ext_s:ext_e],
            ext_len,
            start_offset_s=sp["start_offset_s"],
            hook_samples=max(0, hook_end_sample - ext_s),
            speech_db=sp["speech_db"],
            pause_db=sp["pause_db"],
            sr=sr,
        )

        if pad_l > 0:
            fi = min(2 * pad_l, ext_len)
            t_in = np.linspace(0.0, 0.5 * np.pi, fi, dtype=np.float32)[:, None]
            seg_ducked[:fi] *= np.sin(t_in)
        if pad_r > 0:
            fo = min(2 * pad_r, ext_len)
            t_out = np.linspace(0.0, 0.5 * np.pi, fo, dtype=np.float32)[:, None]
            seg_ducked[-fo:] *= np.cos(t_out)

        bgm_out[ext_s:ext_e] += seg_ducked

    if bgm_dropouts:
        gain_curve = np.ones(total_samples, dtype=np.float32)
        gain_curve = _apply_bgm_dropout_envelope(gain_curve, bgm_dropouts, sr=sr)
        bgm_out *= gain_curve[:, None]

    fi_n = min(int(round(0.45 * sr)), total_samples // 4)
    if fi_n > 1:
        bgm_out[:fi_n] *= np.linspace(0.0, 1.0, fi_n, dtype=np.float32)[:, None]
    fo_n = min(int(round(1.80 * sr)), total_samples // 4)
    if fo_n > 1:
        ramp = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fo_n, dtype=np.float32)))
        bgm_out[-fo_n:] *= ramp[:, None]

    tracks_meta = [
        {
            "path": str(sp["path"]),
            "dst_start": sp["dst_start"],
            "dst_end": sp["dst_end"],
            "start_offset_s": sp["start_offset_s"],
            "speech_db": sp["speech_db"],
            "pause_db": sp["pause_db"],
            "crossfade_ms": sp["crossfade_ms"],
        }
        for sp in resolved_spans
    ]
    return bgm_out.astype(np.float32), tracks_meta


def _two_pass_loudnorm(
    in_wav: Path,
    out_wav: Path,
    target_i: float = -15.5,
    target_tp: float = -1.0,
    target_lra: float = 8.0,
) -> dict[str, Any]:
    """Run transparent two-pass FFmpeg EBU R128 loudnorm (linear=true, zero pumping)."""
    ffmpeg_bin = find_ffmpeg()

    # Pass 1: measure loudness stats
    p1 = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-y",
            "-i",
            str(in_wav),
            "-af",
            f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p1.returncode != 0:
        raise RuntimeError(f"loudnorm pass 1 failed:\n{p1.stderr[-1000:]}")

    # Extract JSON block from stderr
    m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", p1.stderr)
    if not m:
        raise RuntimeError(f"Could not parse loudnorm pass 1 JSON:\n{p1.stderr[-1000:]}")
    stats = json.loads(m.group(0))

    # Pass 2: linear gain + true-peak limiting
    af2 = (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
        f":measured_I={stats['input_i']}"
        f":measured_LRA={stats['input_lra']}"
        f":measured_TP={stats['input_tp']}"
        f":measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']}"
        f":linear=true:print_format=summary"
    )
    run_ffmpeg(
        [
            "-y",
            "-i",
            str(in_wav),
            "-af",
            af2,
            "-ar",
            str(SR),
            "-ac",
            "2",
            "-c:a",
            "pcm_s24le",
            str(out_wav),
        ]
    )
    return stats


def _probe_duration(wav_path: Path) -> float:
    fp = find_ffprobe()
    out = subprocess.check_output(
        [
            fp,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            str(wav_path),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return float(json.loads(out)["format"]["duration"])


def _max_silence_gap(wav_path: Path, thresh_db: float = -48.0) -> float:
    """Measure longest continuous low-energy silence gap (seconds) in audio file."""
    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    hop = int(sr // 50)  # 20ms frames
    n_frames = data.shape[0] // hop
    if n_frames == 0:
        return 0.0
    mono = 0.5 * (data[: n_frames * hop, 0] + data[: n_frames * hop, 1]).reshape(n_frames, hop)
    rms = np.sqrt(np.mean(mono**2, axis=1) + 1e-12)
    silent = rms < (10.0 ** (thresh_db / 20.0))

    max_run = 0
    cur_run = 0
    for s in silent:
        if s:
            cur_run += 1
            if cur_run > max_run:
                max_run = cur_run
        else:
            cur_run = 0
    return round(max_run * (hop / sr), 3)


def produce_master_mix(
    director_script_path: str | Path,
    vocals_clean_path: str | Path,
    out_dir: str | Path,
    *,
    sfx_dir: str | Path | None = None,
    bgm_dir: str | Path | None = None,
    target_lufs: float = -15.5,
    target_tp: float = -1.0,
    report_name: str = "mix_report.json",
) -> MixReport:
    """Run full Stage 2 audio assembly: vocals_cut.wav, sfx_track.wav, and mastered master_mix.wav."""
    script_p = Path(director_script_path).resolve()
    vocals_p = Path(vocals_clean_path).resolve()
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    project_root = resolve_project_root()
    sfx_paths = ensure_sfx_bank(sfx_dir or (project_root / "assets" / "sfx"))
    bgm_path = ensure_bgm_asset(bgm_dir or (project_root / "assets" / "bgm"))

    script = json.loads(script_p.read_text(encoding="utf-8"))
    cuts, total_samples, expected_dur = build_edited_timeline(script, sr=SR)
    if total_samples <= 0:
        raise ValueError(f"Empty timeline in {script_p}")

    vocals_clean, v_sr = sf.read(str(vocals_p), dtype="float32", always_2d=True)
    if v_sr != SR:
        raise RuntimeError(f"vocals_clean sample rate {v_sr} != {SR}")

    # 1. Boundary clip-risk audit + zero-drift splicing (+ optional relaxed cue-guided pause gate)
    boundary_diags = audit_cut_boundaries(vocals_clean, cuts, sr=SR)
    vocals_cut = splice_vocals_zero_drift(vocals_clean, cuts, total_samples, sr=SR)
    if script.get("enable_cue_gate", False):
        gate_floor = float(script.get("cue_gate_floor_db", -10.0))
        vocals_cut = _apply_cue_soft_gate(vocals_cut, script, cuts, sr=SR, floor_db=gate_floor)

    # Normalize vocals_cut cleanly to ~ -16.5 LUFS working level (avoiding clipping)
    # so JianyingPro vocal stem is immediately broadcast-ready too!
    vocals_cut_tmp = out_root / "_vocals_cut_raw.wav"
    vocals_cut_path = out_root / "vocals_cut.wav"
    sf.write(str(vocals_cut_tmp), vocals_cut, SR, subtype="PCM_24")
    _two_pass_loudnorm(vocals_cut_tmp, vocals_cut_path, target_i=-16.0, target_tp=-1.5, target_lra=9.0)
    try:
        vocals_cut_tmp.unlink(missing_ok=True)
    except OSError:
        pass

    # Re-read exact-length normalized vocals_cut (trim/pad to exact total_samples if loudnorm shifted by 1 sample)
    vocals_norm, _ = sf.read(str(vocals_cut_path), dtype="float32", always_2d=True)
    if vocals_norm.shape[0] != total_samples:
        if vocals_norm.shape[0] > total_samples:
            vocals_norm = vocals_norm[:total_samples]
        else:
            pad = np.zeros((total_samples - vocals_norm.shape[0], 2), dtype=np.float32)
            vocals_norm = np.vstack([vocals_norm, pad])
        sf.write(str(vocals_cut_path), vocals_norm, SR, subtype="PCM_24")

    # 2. Sample-accurate SFX track
    sfx_audio, placed_sfx, skipped_sfx = render_sfx_track(script, cuts, total_samples, sfx_paths, sr=SR)
    sfx_track_path = out_root / "sfx_track.wav"
    sf.write(str(sfx_track_path), sfx_audio, SR, subtype="PCM_24")

    # 3. Sidechain-ducked single or multi-act BGM with comedic bgm_dropouts
    hook_cut = next((c for c in cuts if c.is_hook), None)
    hook_end_sample = hook_cut.out_end_sample if hook_cut else 0
    hook_dur = (hook_cut.dst_end - hook_cut.dst_start) if hook_cut else 0.0
    resolved_dropouts = resolve_bgm_dropouts(script, cuts)
    bgm_ducked, bgm_tracks_used = build_multi_track_bgm(
        script,
        cuts,
        vocals_norm,
        total_samples,
        hook_end_sample,
        bgm_path,
        project_root,
        script_p.parent,
        bgm_dropouts=resolved_dropouts,
        sr=SR,
    )
    verified_dropouts = _measure_bgm_dropouts(bgm_ducked, resolved_dropouts, sr=SR)

    # 4. Sum buses & run transparent 2-pass EBU R128 mastering (-15.5 LUFS, <= -1.0 dBTP)
    pre_mix = vocals_norm + bgm_ducked + sfx_audio
    peak_pre = float(np.max(np.abs(pre_mix)))
    if peak_pre > 0.95:
        pre_mix *= 0.94 / peak_pre

    pre_mix_path = out_root / "_pre_master.wav"
    master_mix_path = out_root / "master_mix.wav"
    sf.write(str(pre_mix_path), pre_mix.astype(np.float32), SR, subtype="FLOAT")

    _two_pass_loudnorm(pre_mix_path, master_mix_path, target_i=target_lufs, target_tp=target_tp, target_lra=8.0)
    try:
        pre_mix_path.unlink(missing_ok=True)
    except OSError:
        pass

    # Guarantee exact sample count on master_mix.wav (zero drift)
    master_data, _ = sf.read(str(master_mix_path), dtype="float32", always_2d=True)
    if master_data.shape[0] != total_samples:
        if master_data.shape[0] > total_samples:
            master_data = master_data[:total_samples]
        else:
            pad = np.zeros((total_samples - master_data.shape[0], 2), dtype=np.float32)
            master_data = np.vstack([master_data, pad])
        sf.write(str(master_mix_path), master_data, SR, subtype="PCM_24")

    # 5. Full verification metrics
    m_voc = analyze_wav(vocals_cut_path, with_ebur128=True)
    m_sfx = analyze_wav(sfx_track_path, with_ebur128=False)
    m_mas = analyze_wav(master_mix_path, with_ebur128=True)

    ffprobe_durs = {
        "vocals_cut.wav": round(_probe_duration(vocals_cut_path), 6),
        "sfx_track.wav": round(_probe_duration(sfx_track_path), 6),
        "master_mix.wav": round(_probe_duration(master_mix_path), 6),
    }
    sync_delta_ms = round(abs(ffprobe_durs["master_mix.wav"] - expected_dur) * 1000.0, 3)
    max_sil = _max_silence_gap(master_mix_path, thresh_db=-48.0)

    report = MixReport(
        script_path=str(script_p),
        expected_duration_sec=round(expected_dur, 6),
        hook_duration_sec=round(hook_dur, 6),
        num_cuts=len(cuts),
        num_sfx_placed=len(placed_sfx),
        num_sfx_skipped=skipped_sfx,
        max_silence_gap_sec=max_sil,
        vocals_cut=asdict(m_voc),
        sfx_track=asdict(m_sfx),
        master_mix=asdict(m_mas),
        ffprobe_durations=ffprobe_durs,
        sync_delta_ms=sync_delta_ms,
        cuts=[asdict(c) for c in cuts],
        placed_sfx=placed_sfx,
        num_bgm_dropouts=len(verified_dropouts),
        bgm_dropouts=verified_dropouts,
        bgm_tracks_used=bgm_tracks_used,
        boundary_diagnostics=boundary_diags,
    )

    report_path = out_root / report_name
    report_path.write_text(json.dumps(asdict(report), ensure_ascii=False, indent=2), encoding="utf-8")
    return report
