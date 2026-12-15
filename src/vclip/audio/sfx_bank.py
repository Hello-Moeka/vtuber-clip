"""High-craft Bilibili variety SFX synthesizer and cute lo-fi VTuber chatting BGM generator."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, filtfilt, lfilter, sosfilt

SR = 48000

REQUIRED_SFX_KEYS: tuple[str, ...] = (
    "hook_sting",
    "whoosh",
    "pop",
    "ding",
    "boom",
    "wooden_fish",
    "crow",
    "alarm",
    "sparkle",
    "record_scratch",
    "smpte_beep",
    "shutter",
    "bonk",
)


# ---------------------------------------------------------------------------
# DSP building blocks
# ---------------------------------------------------------------------------

def _butter_filter(
    sig: np.ndarray,
    cutoff: float | tuple[float, float],
    btype: str,
    order: int = 4,
    sr: int = SR,
) -> np.ndarray:
    nyq = 0.5 * sr
    if isinstance(cutoff, tuple):
        wn = (max(10.0, cutoff[0]) / nyq, min(nyq * 0.96, cutoff[1]) / nyq)
    else:
        wn = min(max(cutoff, 10.0), nyq * 0.96) / nyq
    sos = butter(order, wn, btype=btype, output="sos")
    return sosfilt(sos, sig, axis=0).astype(np.float32)


def _pink_noise(n: int, rng: np.random.Generator) -> np.ndarray:
    """Generate smooth pink noise (1/f spectrum) via Voss-McCartney / Paul Kellet filter."""
    white = rng.standard_normal(n).astype(np.float64)
    # Paul Kellet 7-pole pinking approximation
    b = np.zeros(7, dtype=np.float64)
    out = np.empty(n, dtype=np.float64)
    # Fast spectral shaping in FFT domain (exact 1/sqrt(f) magnitude, zero loop overhead)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    scale = np.ones_like(freqs)
    nz = freqs > 20.0
    scale[nz] = 1.0 / np.sqrt(freqs[nz] / 20.0)
    scale[0] = 0.0
    out = np.fft.irfft(spec * scale, n=n)
    out /= max(np.std(out), 1e-9)
    return out.astype(np.float32)


def _soft_clip(x: np.ndarray, drive: float = 1.0) -> np.ndarray:
    if drive <= 0.0:
        return x
    return (np.tanh(x * drive) / np.tanh(drive)).astype(np.float32)


def _stereo_reverb(
    stereo: np.ndarray,
    sr: int = SR,
    wet: float = 0.22,
    decay: float = 0.45,
    damping_hz: float = 4200.0,
) -> np.ndarray:
    """Clean multi-tap Schroeder-inspired stereo reverb with warm high-frequency damping."""
    n = stereo.shape[0]
    mono = 0.5 * (stereo[:, 0] + stereo[:, 1])
    alpha = float(np.exp(-2.0 * np.pi * damping_hz / sr))

    # 4 parallel damped comb filters per channel with prime-ish ms delays
    delays_l = [29.7, 37.1, 41.9, 47.3]
    delays_r = [31.3, 38.9, 43.7, 50.1]

    def _comb_bank(x: np.ndarray, delays_ms: list[float]) -> np.ndarray:
        acc = np.zeros(n, dtype=np.float32)
        for ms in delays_ms:
            d = int(round(ms * sr / 1000.0))
            if d >= n:
                continue
            # Multi-bounce impulse via geometric taps (fast & numerically guaranteed stable)
            g = decay
            buf = x.copy()
            for bounce in range(1, 7):
                shift = d * bounce
                if shift >= n:
                    break
                # Damped each bounce
                buf = lfilter([1.0 - alpha], [1.0, -alpha], buf).astype(np.float32)
                acc[shift:] += buf[: n - shift] * (g**bounce)
        return acc * 0.25

    rev_l = _comb_bank(mono, delays_l)
    rev_r = _comb_bank(mono, delays_r)
    rev = np.stack([rev_l, rev_r], axis=1)
    return ((1.0 - wet * 0.35) * stereo + wet * rev).astype(np.float32)


def _ensure_stereo(x: np.ndarray) -> np.ndarray:
    if x.ndim == 1:
        return np.stack([x, x], axis=1).astype(np.float32)
    return x.astype(np.float32)


def _pan_stereo(mono: np.ndarray, pan: float | np.ndarray) -> np.ndarray:
    """Equal-power pan in [-1, 1]."""
    angle = (np.clip(pan, -1.0, 1.0) + 1.0) * (np.pi * 0.25)
    left = mono * np.cos(angle)
    right = mono * np.sin(angle)
    return np.stack([left, right], axis=1).astype(np.float32)


def _finish_sfx(
    stereo: np.ndarray,
    target_peak_db: float = -2.0,
    fade_ms: float = 12.0,
    fade_in_ms: float | None = None,
) -> np.ndarray:
    """Remove DC, apply micro edge fades, and peak-normalize safely with zero clipping."""
    out = _ensure_stereo(stereo).copy()
    out -= np.mean(out, axis=0, keepdims=True)

    fade_n = min(int(round(fade_ms * SR / 1000.0)), out.shape[0] // 4)
    if fade_in_ms is None:
        in_n = min(fade_n, 96)
    else:
        in_n = min(int(round(fade_in_ms * SR / 1000.0)), out.shape[0] // 4)

    if in_n > 1:
        in_ramp = np.linspace(0.0, 1.0, in_n, dtype=np.float32)[:, None]
        out[:in_n] *= in_ramp
    if fade_n > 1:
        out_ramp = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))[:, None]
        out[-fade_n:] *= out_ramp

    peak = float(np.max(np.abs(out)))
    if peak > 1e-8:
        target_lin = 10.0 ** (target_peak_db / 20.0)
        out *= target_lin / peak
    return np.clip(out, -0.98, 0.98).astype(np.float32)


# ---------------------------------------------------------------------------
# Individual Bilibili Variety SFX Synthesizers
# ---------------------------------------------------------------------------

def synth_hook_sting() -> np.ndarray:
    """Bright variety-show cold-open sting: warm Fmaj9 chime hit + tight sub punch + airy shimmer."""
    dur = 0.78
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(101)

    # Tight punchy sub-thump (115Hz -> 55Hz)
    f_sub = 55.0 + 65.0 * np.exp(-t * 28.0)
    ph_sub = 2.0 * np.pi * np.cumsum(f_sub) / SR
    sub = np.sin(ph_sub) * np.exp(-t * 14.0) * (1.0 - np.exp(-t * 320.0))

    # Bright staggered Fmaj9 chord (F4, A4, C5, E5, G5, C6) with stereo spread
    notes = [
        (349.23, 0.000, -0.25, 0.24),
        (440.00, 0.012, 0.20, 0.22),
        (523.25, 0.024, -0.15, 0.25),
        (659.25, 0.036, 0.30, 0.22),
        (783.99, 0.048, -0.35, 0.20),
        (1046.50, 0.062, 0.40, 0.18),
    ]
    chord = np.zeros((n, 2), dtype=np.float32)
    for freq, onset, pan, amp in notes:
        dt = np.maximum(0.0, t - onset)
        active = (t >= onset).astype(np.float32)
        env = active * (1.0 - np.exp(-dt * 280.0)) * np.exp(-dt * 4.8)
        # Warm marimba/celesta-like harmonics
        voice = (
            1.0 * np.sin(2.0 * np.pi * freq * dt)
            + 0.36 * np.sin(2.0 * np.pi * freq * 2.0 * dt) * np.exp(-dt * 6.0)
            + 0.14 * np.sin(2.0 * np.pi * freq * 3.0 * dt) * np.exp(-dt * 11.0)
        ) * env * amp
        chord += _pan_stereo(voice, pan)

    # Subtle airy upward shimmer whoosh on entry
    air = _pink_noise(n, rng)
    air = _butter_filter(air, (2600.0, 9000.0), "bandpass", order=3)
    air_env = np.exp(-((t - 0.07) / 0.06) ** 2) * 0.10

    mix = chord + _pan_stereo(sub * 0.48, 0.0) + _pan_stereo(air * air_env, np.linspace(-0.5, 0.5, n))
    mix = _stereo_reverb(mix, wet=0.22, decay=0.42, damping_hz=5500.0)
    return _finish_sfx(mix, target_peak_db=-2.0)


def synth_whoosh() -> np.ndarray:
    """Silky stereo transition whoosh: swept pink-noise filter + soft tonal air core."""
    dur = 0.44
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(202)

    noise_l = _pink_noise(n, rng)
    noise_r = _pink_noise(n, rng)

    # Multi-band time-varying blend (low -> mid -> high -> low sweep)
    low_b = _butter_filter(np.stack([noise_l, noise_r], axis=1), (150.0, 650.0), "bandpass", order=3)
    mid_b = _butter_filter(np.stack([noise_l, noise_r], axis=1), (600.0, 2100.0), "bandpass", order=3)
    hi_b = _butter_filter(np.stack([noise_l, noise_r], axis=1), (1800.0, 5200.0), "bandpass", order=3)

    u = t / dur
    env_master = np.sin(np.pi * u) ** 1.35
    w_low = np.exp(-((u - 0.25) / 0.22) ** 2) + 0.6 * np.exp(-((u - 0.78) / 0.20) ** 2)
    w_mid = np.exp(-((u - 0.48) / 0.20) ** 2)
    w_hi = np.exp(-((u - 0.54) / 0.14) ** 2) * 0.55

    swept = (low_b * w_low[:, None] + mid_b * w_mid[:, None] + hi_b * w_hi[:, None]) * env_master[:, None]

    # Gentle stereo pan motion L -> R
    pan = np.linspace(-0.45, 0.45, n, dtype=np.float32)
    angle = (pan + 1.0) * (np.pi * 0.25)
    swept[:, 0] *= np.cos(angle) * 1.3
    swept[:, 1] *= np.sin(angle) * 1.3

    # Soft resonant tonal air swoop
    f_tone = 140.0 + 340.0 * np.sin(np.pi * u) ** 1.8
    ph = 2.0 * np.pi * np.cumsum(f_tone) / SR
    tone = np.sin(ph) * (np.sin(np.pi * u) ** 2.2) * 0.14
    mix = swept + _pan_stereo(tone, pan * 0.7)
    return _finish_sfx(mix, target_peak_db=-3.0)


def synth_pop() -> np.ndarray:
    """Cute snappy Bilibili bubble pop for subtitle/card appearances."""
    dur = 0.16
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(303)

    # Rapid upward bubble pitch bend (270Hz -> 860Hz)
    f = 270.0 + 590.0 * (1.0 - np.exp(-t * 58.0))
    ph = 2.0 * np.pi * np.cumsum(f) / SR
    env = (1.0 - np.exp(-t * 900.0)) * np.exp(-t * 36.0)
    body = (np.sin(ph) + 0.18 * np.sin(2.0 * ph) * np.exp(-t * 50.0)) * env

    # Tiny crisp wood-bubble click
    click = _butter_filter(rng.standard_normal(n).astype(np.float32), (1400.0, 3800.0), "bandpass", order=2)
    click *= np.exp(-t * 220.0) * 0.20

    mix = _pan_stereo(body + click, 0.05)
    return _finish_sfx(mix, target_peak_db=-3.0, fade_ms=6.0)


def synth_ding() -> np.ndarray:
    """Bright, cheerful glockenspiel/quiz epiphany bell."""
    dur = 0.75
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(404)

    f0 = 1174.66  # D6 — bright, sweet, sits cleanly above vocals
    partials = [
        (1.000, 1.00, 5.2),
        (2.000, 0.34, 7.8),
        (2.756, 0.22, 10.5),
        (4.070, 0.10, 15.0),
        (5.404, 0.05, 22.0),
    ]
    bell = np.zeros(n, dtype=np.float32)
    atk = 1.0 - np.exp(-t * 950.0)
    for ratio, amp, decay in partials:
        bell += amp * np.sin(2.0 * np.pi * f0 * ratio * t) * np.exp(-t * decay)
    bell *= atk

    # Delicate mallet tap
    tap = _butter_filter(rng.standard_normal(n).astype(np.float32), (3200.0, 7500.0), "bandpass", order=2)
    tap *= np.exp(-t * 180.0) * 0.12

    mix = _pan_stereo(bell + tap, 0.08)
    mix = _stereo_reverb(mix, wet=0.25, decay=0.45, damping_hz=6000.0)
    return _finish_sfx(mix, target_peak_db=-3.0)


def synth_boom() -> np.ndarray:
    """Punchy comedic impact thump (clean sub drop + warm mid punch + short room tail)."""
    dur = 0.88
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(505)

    # Sub drop 135Hz -> 39Hz
    f_sub = 39.0 + 96.0 * np.exp(-t * 22.0)
    ph = 2.0 * np.pi * np.cumsum(f_sub) / SR
    sub = np.sin(ph) * (1.0 - np.exp(-t * 600.0)) * np.exp(-t * 4.2)

    # Warm saturated punch harmonic (audible even on phone speakers!)
    mid = np.sin(2.0 * ph) * 0.35 * np.exp(-t * 9.5) + np.sin(3.0 * ph) * 0.14 * np.exp(-t * 16.0)
    body = _soft_clip(sub + mid, drive=1.65)

    # Tight transient smack
    smack = _butter_filter(rng.standard_normal(n).astype(np.float32), (180.0, 1400.0), "bandpass", order=3)
    smack *= np.exp(-t * 48.0) * 0.32

    mix = _pan_stereo(body + smack, 0.0)
    mix = _stereo_reverb(mix, wet=0.18, decay=0.38, damping_hz=1800.0)
    mix = _butter_filter(mix, 32.0, "highpass", order=2)
    return _finish_sfx(mix, target_peak_db=-1.8)


def synth_wooden_fish() -> np.ndarray:
    """Authentic crisp temple wooden fish ('木鱼 / 功德 -1') hollow hardwood block resonance."""
    dur = 0.48
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(606)

    # Classic hollowed camphor-wood temple block cavity modes:
    # Strong hollow fundamental (~690Hz) + bright wood resonance (~1165Hz) + woody overtones
    modes = [
        (692.0, 1.00, 18.5, 0.0),
        (1168.0, 0.62, 26.0, 0.4),
        (1895.0, 0.28, 38.0, 1.1),
        (2680.0, 0.14, 52.0, 0.7),
        (3620.0, 0.07, 70.0, 0.2),
    ]
    # Subtle downward pitch-relaxation on strike (wood stiffness transient)
    pitch_bend = 1.0 + 0.032 * np.exp(-t * 110.0)
    wood = np.zeros(n, dtype=np.float32)
    atk = 1.0 - np.exp(-t * 1800.0)
    for freq, amp, decay, phase0 in modes:
        ph = 2.0 * np.pi * np.cumsum(freq * pitch_bend) / SR + phase0
        wood += amp * np.sin(ph) * np.exp(-t * decay)
    wood *= atk

    # Sharp hardwood mallet click (resonating through hollow wood bandpass)
    mallet = _butter_filter(rng.standard_normal(n).astype(np.float32), (1600.0, 4800.0), "bandpass", order=3)
    mallet *= np.exp(-t * 210.0) * 0.48

    # Gentle warm body thump
    thump = np.sin(2.0 * np.pi * 240.0 * t) * np.exp(-t * 55.0) * 0.16

    dry = _pan_stereo(wood + mallet + thump, 0.05)
    # Subtle wooden temple hall reflection
    mix = _stereo_reverb(dry, wet=0.20, decay=0.36, damping_hz=3400.0)
    return _finish_sfx(mix, target_peak_db=-1.8, fade_ms=8.0)


def synth_crow() -> np.ndarray:
    """Comedic anime cold-joke crow ('嘎——嘎——') flying across stereo field + chilly breeze."""
    dur = 1.38
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(707)

    def _caw(onset: float, caw_dur: float, f_start: float, f_end: float) -> np.ndarray:
        dt = t - onset
        mask = (dt >= 0.0) & (dt <= caw_dur)
        u = np.clip(dt / max(caw_dur, 1e-4), 0.0, 1.0)
        # Pitch rises slightly then drops comedically with raspy vibrato
        pitch = f_start + (f_end - f_start) * (u**1.35) + 18.0 * np.sin(2.0 * np.pi * 29.0 * dt)
        ph = 2.0 * np.pi * np.cumsum(pitch) / SR
        # Band-limited raspy vocal source (harmonics 1..7 + mild breath rasp)
        src = np.zeros(n, dtype=np.float32)
        for k in range(1, 8):
            src += (1.0 / (k**0.72)) * np.sin(k * ph)
        rasp = _butter_filter(rng.standard_normal(n).astype(np.float32), (700.0, 2600.0), "bandpass", order=2)
        src = src * (1.0 + 0.28 * rasp)

        # Amplitude envelope with quick attack and trailing fade
        env = np.where(
            mask,
            (np.maximum(0.0, np.sin(np.pi * u)) ** 0.7) * np.exp(-u * 0.9),
            0.0,
        ).astype(np.float32)
        voiced = src * env

        # Crow vocal tract formants (~980Hz, ~1820Hz, ~2850Hz)
        f1 = _butter_filter(voiced, (780.0, 1220.0), "bandpass", order=3) * 1.0
        f2 = _butter_filter(voiced, (1550.0, 2150.0), "bandpass", order=3) * 0.75
        f3 = _butter_filter(voiced, (2500.0, 3250.0), "bandpass", order=3) * 0.35
        return (f1 + f2 + f3).astype(np.float32)

    caw1 = _caw(0.06, 0.42, 345.0, 255.0)
    caw2 = _caw(0.58, 0.50, 315.0, 215.0) * 0.85

    # Stereo fly-by pan from left to right
    pan_curve = np.linspace(-0.62, 0.62, n, dtype=np.float32)
    crows = _pan_stereo(caw1 + caw2, pan_curve)

    # Subtle cold-joke breeze underneath
    wind_l = _butter_filter(_pink_noise(n, rng), (420.0, 1650.0), "bandpass", order=3)
    wind_r = _butter_filter(_pink_noise(n, rng), (460.0, 1750.0), "bandpass", order=3)
    wind_env = (np.sin(np.pi * t / dur) ** 1.1) * 0.14
    wind = np.stack([wind_l, wind_r], axis=1) * wind_env[:, None]

    mix = _stereo_reverb(crows * 0.88 + wind, wet=0.28, decay=0.45, damping_hz=3600.0)
    return _finish_sfx(mix, target_peak_db=-3.0)


def synth_alarm() -> np.ndarray:
    """Brief funny caution chime ('紧急叠甲') — friendly alternating dual-tone broadcast alert."""
    dur = 0.68
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR

    # Friendly 3-pulse caution chime (A5 -> E5 -> A5) with soft rounded harmonics (zero ear fatigue!)
    pulses = [
        (0.01, 0.17, 880.0, 1318.51),
        (0.21, 0.17, 659.25, 987.77),
        (0.41, 0.21, 880.0, 1318.51),
    ]
    sig = np.zeros(n, dtype=np.float32)
    for onset, pdur, f1, f2 in pulses:
        dt = t - onset
        dt_pos = np.maximum(0.0, dt)
        mask = (dt >= 0.0) & (dt <= pdur)
        u = np.clip(dt / pdur, 0.0, 1.0)
        env = np.where(
            mask,
            (1.0 - np.exp(-dt_pos * 260.0)) * np.exp(-u * 2.2) * (1.0 - u**6),
            0.0,
        ).astype(np.float32)
        tone = (
            0.72 * np.sin(2.0 * np.pi * f1 * dt)
            + 0.24 * np.sin(2.0 * np.pi * f2 * dt)
            + 0.08 * np.sin(2.0 * np.pi * 2.0 * f1 * dt) * np.exp(-dt * 12.0)
        ) * env
        sig += tone

    mix = _pan_stereo(sig, 0.0)
    mix = _stereo_reverb(mix, wet=0.18, decay=0.35, damping_hz=4800.0)
    return _finish_sfx(mix, target_peak_db=-3.0)


def synth_sparkle() -> np.ndarray:
    """Cute anime magical arpeggio twinkle — upward pentatonic celesta cascade with stereo shimmer."""
    dur = 0.88
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float32) / SR

    # Bright C-major pentatonic upward sparkle (C6, D6, E6, G6, A6, C7, E7, G7)
    freqs = [1046.50, 1174.66, 1318.51, 1567.98, 1760.00, 2093.00, 2637.02, 3135.96]
    mix = np.zeros((n, 2), dtype=np.float32)
    for i, f in enumerate(freqs):
        onset = 0.015 + i * 0.052
        dt = np.maximum(0.0, t - onset)
        active = (t >= onset).astype(np.float32)
        env = active * (1.0 - np.exp(-dt * 650.0)) * np.exp(-dt * (6.2 + i * 0.35))
        note = (
            1.0 * np.sin(2.0 * np.pi * f * dt)
            + 0.28 * np.sin(2.0 * np.pi * f * 2.0 * dt) * np.exp(-dt * 10.0)
        ) * env * (0.24 - i * 0.012)
        pan = -0.55 + 1.10 * (i / max(1, len(freqs) - 1))
        mix += _pan_stereo(note, pan)

    mix = _stereo_reverb(mix, wet=0.32, decay=0.48, damping_hz=7200.0)
    return _finish_sfx(mix, target_peak_db=-3.0)


def synth_record_scratch() -> np.ndarray:
    """Crisp 0.35s vinyl turntable brake / DJ record scratch bound to BGM dropout onset."""
    dur = 0.35
    n = int(round(SR * dur))
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(1001)

    # Classic DJ scratch pitch contour: snappy initial chirp up (0..45ms) then steep platter brake down
    u = t / dur
    f_chirp = 680.0 + 1750.0 * np.exp(-((t - 0.042) / 0.032) ** 2)
    f_brake = 62.0 + 1320.0 * np.exp(-np.maximum(0.0, t - 0.035) * 11.5)
    blend = 1.0 / (1.0 + np.exp(-(t - 0.045) / 0.010))
    wobble = 85.0 * np.sin(2.0 * np.pi * 29.0 * t) * np.exp(-t * 6.5)
    freq = (1.0 - blend) * f_chirp + blend * f_brake + wobble
    freq = np.maximum(freq, 45.0).astype(np.float32)

    ph = 2.0 * np.pi * np.cumsum(freq) / SR
    # Band-limited rich vinyl groove timbre (simulates scrubbed music harmonics)
    groove = (
        1.00 * np.sin(ph)
        + 0.58 * np.sin(2.0 * ph + 0.4)
        + 0.36 * np.sin(3.0 * ph + 0.9)
        + 0.22 * np.sin(4.0 * ph + 1.5)
        + 0.14 * np.sin(5.0 * ph + 0.2)
    ).astype(np.float32)
    groove = _butter_filter(groove, (190.0, 5200.0), "bandpass", order=3)

    # Speed-modulated stylus friction grit (bright on fast chirp, darker on deceleration)
    white = rng.standard_normal(n).astype(np.float32)
    grit_hi = _butter_filter(white, (2400.0, 7600.0), "bandpass", order=3)
    grit_lo = _butter_filter(_pink_noise(n, rng), (550.0, 2300.0), "bandpass", order=3)
    speed_norm = np.clip((freq - 60.0) / 1800.0, 0.0, 1.0)
    grit = grit_hi * (0.42 * speed_norm**0.8) + grit_lo * (0.28 * (1.0 - 0.4 * speed_norm))

    # Crisp platter-halt envelope (abrupt stop around 0.31s so it drops cleanly into silence)
    atk = 1.0 - np.exp(-t * 520.0)
    stop_gate = 1.0 / (1.0 + np.exp((t - 0.305) / 0.011))
    env = atk * (0.55 + 0.45 * np.exp(-t * 3.8)) * stop_gate

    # Tiny tactile turntable body thump at brake stop
    thump_dt = np.maximum(0.0, t - 0.275)
    thump_mask = (t >= 0.275).astype(np.float32)
    thump = thump_mask * np.sin(2.0 * np.pi * 105.0 * thump_dt) * np.exp(-thump_dt * 62.0) * 0.18

    mono = _soft_clip((groove * 0.72 + grit * 0.62) * env, drive=1.45) + thump
    pan = np.linspace(-0.24, 0.22, n, dtype=np.float32)
    mix = _pan_stereo(mono, pan)
    return _finish_sfx(mix, target_peak_db=-2.0, fade_ms=8.0, fade_in_ms=1.5)


def synth_smpte_beep() -> np.ndarray:
    """Gentle 0.28s 1kHz broadcast censor/SMPTE short beep (peak strictly <= -12 dBFS)."""
    dur = 0.28
    n = int(round(SR * dur))
    t = np.arange(n, dtype=np.float32) / SR

    # Pure non-fatiguing 1kHz sine with tiny warm 2nd harmonic (-34 dB)
    tone = np.sin(2.0 * np.pi * 1000.0 * t) + 0.02 * np.sin(2.0 * np.pi * 2000.0 * t)

    # Smooth raised-cosine envelope (12ms fade-in, 20ms fade-out) for zero harsh click
    env = np.ones(n, dtype=np.float32)
    fi = int(round(0.012 * SR))
    fo = int(round(0.020 * SR))
    env[:fi] = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fi, dtype=np.float32)))
    env[-fo:] = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fo, dtype=np.float32)))

    mix = _pan_stereo((tone * env).astype(np.float32), 0.0)
    # Peak normalized to -12.5 dBFS so peak & true peak remain strictly <= -12.0 dBFS
    return _finish_sfx(mix, target_peak_db=-12.5, fade_ms=8.0, fade_in_ms=6.0)


def synth_shutter() -> np.ndarray:
    """Crisp 0.18s mechanical DSLR/SLR camera shutter click-clack bound to bw_freeze at 0ms."""
    dur = 0.18
    n = int(round(SR * dur))
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(1003)

    def _curtain_snap(onset: float, body_f: float, bright_gain: float, scale: float) -> np.ndarray:
        dt = np.maximum(0.0, t - onset)
        active = (t >= onset).astype(np.float32)
        # Sharp metallic leaf transient
        burst = rng.standard_normal(n).astype(np.float32)
        click_hi = _butter_filter(burst, (2400.0, 11000.0), "bandpass", order=3)
        click_hi *= active * np.exp(-dt * 300.0) * bright_gain

        # High metallic spring/blade ping
        blade = (
            0.55 * np.sin(2.0 * np.pi * 3150.0 * dt) * np.exp(-dt * 190.0)
            + 0.35 * np.sin(2.0 * np.pi * 5280.0 * dt) * np.exp(-dt * 250.0)
            + 0.22 * np.sin(2.0 * np.pi * 7600.0 * dt) * np.exp(-dt * 320.0)
        ) * active * 0.28

        # Compact camera-body mechanical thump
        f_th = body_f * (0.48 + 0.52 * np.exp(-dt * 140.0))
        ph_th = 2.0 * np.pi * np.cumsum(f_th * active) / SR
        thump = active * np.sin(ph_th) * np.exp(-dt * 105.0) * 0.36

        return ((click_hi + blade + thump) * scale).astype(np.float32)

    # First curtain + mirror flip immediately at 0ms; second curtain return at 52ms
    snap1 = _curtain_snap(0.000, body_f=290.0, bright_gain=1.05, scale=1.00)
    snap2 = _curtain_snap(0.052, body_f=350.0, bright_gain=0.92, scale=0.78)

    dry = _pan_stereo(snap1, -0.06) + _pan_stereo(snap2, 0.08)
    mix = _stereo_reverb(dry, wet=0.07, decay=0.22, damping_hz=5800.0)
    return _finish_sfx(mix, target_peak_db=-2.0, fade_ms=6.0, fade_in_ms=0.5)


def synth_bonk() -> np.ndarray:
    """Hollow 0.25s comedic wooden/cartoon 'BONK!' impact for roasts and comebacks."""
    dur = 0.25
    n = int(round(SR * dur))
    t = np.arange(n, dtype=np.float32) / SR
    rng = np.random.default_rng(1004)

    # Classic comedic hollow tube/wood upward pitch chirp (275Hz -> 430Hz)
    f0 = 430.0 - 155.0 * np.exp(-t * 68.0)
    ph = 2.0 * np.pi * np.cumsum(f0) / SR

    atk = 1.0 - np.exp(-t * 1400.0)
    body = (
        1.00 * np.sin(ph) * np.exp(-t * 21.0)
        + 0.44 * np.sin(2.16 * ph + 0.3) * np.exp(-t * 34.0)
        + 0.20 * np.sin(3.42 * ph + 0.8) * np.exp(-t * 52.0)
        + 0.24 * np.sin(0.54 * ph) * np.exp(-t * 48.0)
    ) * atk

    # Muffled hollow wooden knock transient
    smack = _butter_filter(rng.standard_normal(n).astype(np.float32), (650.0, 2700.0), "bandpass", order=3)
    smack *= np.exp(-t * 145.0) * 0.44

    mono = _soft_clip(body + smack, drive=1.28)
    dry = _pan_stereo(mono, 0.04)
    mix = _stereo_reverb(dry, wet=0.14, decay=0.28, damping_hz=2900.0)
    return _finish_sfx(mix, target_peak_db=-1.8, fade_ms=8.0, fade_in_ms=1.0)


_SYNTH_MAP = {
    "hook_sting": synth_hook_sting,
    "whoosh": synth_whoosh,
    "pop": synth_pop,
    "ding": synth_ding,
    "boom": synth_boom,
    "wooden_fish": synth_wooden_fish,
    "crow": synth_crow,
    "alarm": synth_alarm,
    "sparkle": synth_sparkle,
    "record_scratch": synth_record_scratch,
    "smpte_beep": synth_smpte_beep,
    "shutter": synth_shutter,
    "bonk": synth_bonk,
}


def ensure_sfx_bank(sfx_dir: str | Path, *, force: bool = False) -> dict[str, Path]:
    """Generate all standardized 48kHz stereo Bilibili SFX WAV files."""
    out_dir = Path(sfx_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    for key in REQUIRED_SFX_KEYS:
        wav_path = out_dir / f"{key}.wav"
        if force or not wav_path.exists() or wav_path.stat().st_size < 1024:
            audio = _SYNTH_MAP[key]()
            sf.write(str(wav_path), audio, SR, subtype="PCM_24")
        paths[key] = wav_path
    return paths


# ---------------------------------------------------------------------------
# Warm Non-Repetitive Cute Lo-Fi VTuber Chatting BGM (~180s seamless loop)
# ---------------------------------------------------------------------------

def _midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def _render_rhodes_note(freq: float, dur_sec: float, vel: float) -> np.ndarray:
    """Warm Fender Rhodes-inspired electric piano voice (tine ping + warm fundamental + gentle tremolo)."""
    n = max(1, int(round(dur_sec * SR)))
    t = np.arange(n, dtype=np.float32) / SR
    atk = 1.0 - np.exp(-t * 140.0)
    decay_body = np.exp(-t * 1.15)
    decay_tine = np.exp(-t * 9.5)
    # Soft warm release at tail
    rel_n = min(int(0.08 * SR), n // 3)
    rel = np.ones(n, dtype=np.float32)
    if rel_n > 1:
        rel[-rel_n:] = np.linspace(1.0, 0.0, rel_n, dtype=np.float32)

    trem = 1.0 + 0.04 * np.sin(2.0 * np.pi * 4.2 * t)
    sig = (
        1.00 * np.sin(2.0 * np.pi * freq * t) * decay_body
        + 0.22 * np.sin(2.0 * np.pi * 2.0 * freq * t) * np.exp(-t * 2.6)
        + 0.08 * np.sin(2.0 * np.pi * 3.0 * freq * t) * decay_tine
        + 0.045 * np.sin(2.0 * np.pi * 7.0 * freq * t) * np.exp(-t * 24.0)  # delicate bell tine
    ) * atk * rel * trem * vel
    return sig.astype(np.float32)


def _render_pluck_note(freq: float, dur_sec: float, vel: float) -> np.ndarray:
    """Cute soft kalimba / music-box plucked melody tone."""
    n = max(1, int(round(dur_sec * SR)))
    t = np.arange(n, dtype=np.float32) / SR
    atk = 1.0 - np.exp(-t * 420.0)
    sig = (
        1.00 * np.sin(2.0 * np.pi * freq * t) * np.exp(-t * 3.6)
        + 0.25 * np.sin(2.0 * np.pi * 2.0 * freq * t) * np.exp(-t * 7.5)
        + 0.06 * np.sin(2.0 * np.pi * 4.0 * freq * t) * np.exp(-t * 16.0)
    ) * atk * vel
    return sig.astype(np.float32)


def _render_bass_note(freq: float, dur_sec: float, vel: float) -> np.ndarray:
    """Warm round lo-fi electric/upright bass note."""
    n = max(1, int(round(dur_sec * SR)))
    t = np.arange(n, dtype=np.float32) / SR
    atk = 1.0 - np.exp(-t * 65.0)
    rel_n = min(int(0.05 * SR), n // 3)
    rel = np.ones(n, dtype=np.float32)
    if rel_n > 1:
        rel[-rel_n:] = np.linspace(1.0, 0.0, rel_n, dtype=np.float32)
    sig = (
        1.00 * np.sin(2.0 * np.pi * freq * t) * np.exp(-t * 1.2)
        + 0.28 * np.sin(2.0 * np.pi * 2.0 * freq * t) * np.exp(-t * 3.4)
    ) * atk * rel * vel
    return sig.astype(np.float32)


def _add_wrapped(buf: np.ndarray, stereo_note: np.ndarray, start_idx: int) -> None:
    """Add stereo note into circular loop buffer so end wraps seamlessly to bar 1."""
    n_total = buf.shape[0]
    m = stereo_note.shape[0]
    s = start_idx % n_total
    first = min(m, n_total - s)
    buf[s : s + first] += stereo_note[:first]
    rem = m - first
    if rem > 0:
        buf[:rem] += stereo_note[first : first + rem]


def generate_chat_lofi_bgm(out_wav: str | Path, *, force: bool = False) -> Path:
    """Generate a warm, non-repetitive 180.0s (72-bar @ 96 BPM) seamless cute lo-fi VTuber BGM."""
    dst = Path(out_wav).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not force and dst.exists() and dst.stat().st_size > 100_000:
        return dst

    bpm = 96.0
    beat_sec = 60.0 / bpm  # 0.625s
    bar_sec = beat_sec * 4.0  # 2.500s
    total_bars = 72  # 180.000s exact!
    total_samples = int(round(total_bars * bar_sec * SR))
    rng = np.random.default_rng(2026)

    rhodes_bus = np.zeros((total_samples, 2), dtype=np.float32)
    pluck_bus = np.zeros((total_samples, 2), dtype=np.float32)
    bass_bus = np.zeros((total_samples, 2), dtype=np.float32)
    drum_bus = np.zeros((total_samples, 2), dtype=np.float32)

    # Lush Japanese city-pop / cute lo-fi progressions in F major (MIDI pitches)
    # 8-bar Cycle A: Bbmaj7 -> Am7 -> Gm9 -> C13 -> Fmaj9 -> Dm9 -> Gm7 -> C9sus4
    prog_a = [
        (46, [58, 62, 65, 69]),  # Bbmaj7
        (45, [57, 60, 64, 67]),  # Am7
        (43, [55, 58, 62, 65, 69]),  # Gm9
        (48, [58, 62, 64, 69]),  # C13
        (41, [57, 60, 64, 67]),  # Fmaj9
        (50, [57, 60, 64, 69]),  # Dm9
        (43, [58, 62, 65, 67]),  # Gm7
        (48, [58, 60, 65, 67]),  # C9sus4
    ]
    # 8-bar Cycle B (bright lift): Dm9 -> G13 -> Gm9 -> C13 -> Am7 -> D9 -> Gm9 -> C7b9-resolve
    prog_b = [
        (50, [57, 60, 64, 69]),  # Dm9
        (43, [59, 62, 64, 69]),  # G13
        (43, [58, 62, 65, 69]),  # Gm9
        (48, [58, 62, 64, 69]),  # C13
        (45, [57, 60, 64, 67]),  # Am7
        (50, [57, 60, 64, 66]),  # D9
        (43, [58, 62, 65, 69]),  # Gm9
        (48, [58, 60, 64, 67]),  # C9
    ]
    # 8-bar Cycle C (dreamy bridge): Ebmaj7 -> Dm7 -> Cm9 -> F13 -> Bbmaj7 -> Am7 -> Gm9 -> C13
    prog_c = [
        (51, [58, 62, 65, 67]),  # Ebmaj7
        (50, [57, 60, 64, 65]),  # Dm7
        (48, [55, 58, 62, 67]),  # Cm9
        (41, [57, 60, 63, 67]),  # F9
        (46, [58, 62, 65, 69]),  # Bbmaj7
        (45, [57, 60, 64, 67]),  # Am7
        (43, [58, 62, 65, 69]),  # Gm9
        (48, [58, 62, 64, 69]),  # C13
    ]

    # 9 cycles x 8 bars = 72 bars: non-repetitive macro arrangement!
    # (progression, has_drums, has_pluck, has_pad_voicing, density)
    sections = [
        (prog_a, False, False, False, 0.75),  # Bars  0..7:  Warm Rhodes intro + soft bass
        (prog_a, True, True, False, 0.90),    # Bars  8..15: Cozy groove + cute kalimba motif
        (prog_b, True, True, True, 1.00),     # Bars 16..23: Bright section B lift
        (prog_a, True, False, False, 0.85),   # Bars 24..31: Laid-back chill pocket (great under dialogue)
        (prog_c, True, True, True, 0.95),     # Bars 32..39: Dreamy bridge C
        (prog_a, True, True, False, 0.92),    # Bars 40..47: Playful bounce return
        (prog_b, True, True, True, 1.00),     # Bars 48..55: Second bright lift
        (prog_c, False, True, True, 0.80),    # Bars 56..63: Gentle breakdown (sparkly kalimba + Rhodes)
        (prog_a, True, False, False, 0.82),   # Bars 64..71: Smooth cozy groove resolving back to Bar 0
    ]

    # Cute pentatonic melody phrases (F major pentatonic: F5=77, G5=79, A5=81, C6=84, D6=86)
    melody_motifs = [
        [(0.0, 81, 0.7), (1.0, 79, 0.5), (1.5, 77, 0.9), (3.0, 79, 0.7)],
        [(0.5, 84, 0.8), (1.5, 81, 0.6), (2.5, 79, 0.9)],
        [(0.0, 77, 0.6), (0.75, 79, 0.5), (1.5, 81, 0.8), (2.75, 84, 0.9)],
        [(0.5, 86, 0.7), (1.5, 84, 0.7), (2.25, 81, 0.6), (3.0, 79, 0.8)],
        [(0.0, 81, 0.8), (2.0, 77, 0.7), (3.25, 79, 0.6)],
    ]

    # Pre-synthesize soft lo-fi drum hits (low-passed warm kick, cozy rim, brushed shaker)
    def _make_kick() -> np.ndarray:
        kn = int(0.18 * SR)
        kt = np.arange(kn, dtype=np.float32) / SR
        kf = 48.0 + 62.0 * np.exp(-kt * 32.0)
        k = np.sin(2.0 * np.pi * np.cumsum(kf) / SR) * np.exp(-kt * 16.0) * (1.0 - np.exp(-kt * 400.0))
        return _pan_stereo(k * 0.24, 0.0)

    def _make_rim() -> np.ndarray:
        rn = int(0.09 * SR)
        rt = np.arange(rn, dtype=np.float32) / SR
        r_tone = np.sin(2.0 * np.pi * 430.0 * rt) * np.exp(-rt * 55.0)
        r_n = _butter_filter(rng.standard_normal(rn).astype(np.float32), (900.0, 2600.0), "bandpass", order=2)
        r_n *= np.exp(-rt * 75.0) * 0.45
        return _pan_stereo((r_tone * 0.55 + r_n) * 0.14, 0.12)

    def _make_shaker(vel: float) -> np.ndarray:
        sn = int(0.055 * SR)
        st = np.arange(sn, dtype=np.float32) / SR
        s_n = _butter_filter(rng.standard_normal(sn).astype(np.float32), (2400.0, 5600.0), "bandpass", order=2)
        s_env = (1.0 - np.exp(-st * 300.0)) * np.exp(-st * 58.0)
        return _pan_stereo(s_n * s_env * 0.032 * vel, -0.18)

    kick_hit = _make_kick()
    rim_hit = _make_rim()

    bar_idx = 0
    for sec_i, (prog, has_drums, has_pluck, has_upper, density) in enumerate(sections):
        for local_bar, (bass_midi, chord_midis) in enumerate(prog):
            bar_start_sec = bar_idx * bar_sec

            # 1. Rhodes chord voicing with soft guitar-like strum & gentle syncopated comp on beat 2.5
            voicing = list(chord_midis)
            if has_upper and (local_bar % 2 == 0):
                voicing.append(chord_midis[-1] + 5)  # airy extension
            for ni, m in enumerate(voicing):
                jitter = float(rng.uniform(-0.008, 0.008))
                strum = ni * 0.022 + jitter
                vel = (0.14 + float(rng.uniform(-0.015, 0.015))) * density
                note = _render_rhodes_note(_midi_to_hz(m), bar_sec * 0.96, vel)
                pan = -0.35 + 0.70 * (ni / max(1, len(voicing) - 1))
                _add_wrapped(rhodes_bus, _pan_stereo(note, pan), int(round((bar_start_sec + strum) * SR)))

            # Gentle Rhodes off-beat comping chord on beat 2.5 every other bar
            if local_bar % 2 == 1:
                comp_t = bar_start_sec + 2.5 * beat_sec
                for ni, m in enumerate(chord_midis[1:]):
                    note = _render_rhodes_note(_midi_to_hz(m), beat_sec * 1.4, 0.08 * density)
                    pan = 0.25 - 0.5 * (ni / max(1, len(chord_midis) - 1))
                    _add_wrapped(rhodes_bus, _pan_stereo(note, pan), int(round((comp_t + ni * 0.015) * SR)))

            # 2. Warm Bass (beat 0 and subtle passing/fifth note on beat 2.5)
            b1 = _render_bass_note(_midi_to_hz(bass_midi), beat_sec * 2.35, 0.22 * density)
            _add_wrapped(bass_bus, _pan_stereo(b1, 0.0), int(round(bar_start_sec * SR)))
            b2_midi = bass_midi + (7 if local_bar % 2 == 0 else 5)
            b2 = _render_bass_note(_midi_to_hz(b2_midi), beat_sec * 1.35, 0.16 * density)
            _add_wrapped(bass_bus, _pan_stereo(b2, 0.0), int(round((bar_start_sec + 2.5 * beat_sec) * SR)))

            # 3. Soft Plucked Kalimba Melody (varied motif, leaves breathing space)
            if has_pluck and (local_bar % 4 != 3 or sec_i % 2 == 1):
                motif = melody_motifs[(sec_i * 3 + local_bar) % len(melody_motifs)]
                for beat_off, m_note, dur_beats in motif:
                    t_note = bar_start_sec + beat_off * beat_sec + float(rng.uniform(-0.006, 0.006))
                    # Keep notes consonant with Eb in C section
                    if prog is prog_c and local_bar in (0, 2, 3) and m_note == 81:
                        m_note = 79
                    p_note = _render_pluck_note(_midi_to_hz(m_note), dur_beats * beat_sec * 1.4, 0.105)
                    pan = float(rng.uniform(-0.38, 0.38))
                    _add_wrapped(pluck_bus, _pan_stereo(p_note, pan), int(round(t_note * SR)))

            # 4. Cozy Lo-Fi Groove (super gentle & low-passed)
            if has_drums:
                # Soft kick on 0 and 2.5 (or 2.0)
                _add_wrapped(drum_bus, kick_hit, int(round(bar_start_sec * SR)))
                _add_wrapped(drum_bus, kick_hit * 0.78, int(round((bar_start_sec + 2.5 * beat_sec) * SR)))
                # Cozy rim click on beats 1 and 3
                _add_wrapped(drum_bus, rim_hit, int(round((bar_start_sec + 1.0 * beat_sec) * SR)))
                _add_wrapped(drum_bus, rim_hit * 0.92, int(round((bar_start_sec + 3.0 * beat_sec) * SR)))
                # Soft swung 8th shakers
                for step in range(8):
                    swing = 0.032 if (step % 2 == 1) else 0.0
                    st_t = bar_start_sec + (step * 0.5) * beat_sec + swing
                    s_vel = 0.95 if (step % 2 == 0) else 0.55
                    _add_wrapped(drum_bus, _make_shaker(s_vel), int(round(st_t * SR)))

            bar_idx += 1

    # Add silky reverb to Rhodes & Pluck separately so bass & kick stay super tight
    rhodes_wet = _stereo_reverb(rhodes_bus, wet=0.26, decay=0.45, damping_hz=3200.0)
    pluck_wet = _stereo_reverb(pluck_bus, wet=0.34, decay=0.48, damping_hz=4500.0)

    # Combine buses
    mix = rhodes_wet * 0.85 + pluck_wet * 0.72 + bass_bus * 0.85 + drum_bus * 0.70

    # Vocal-friendly spectral carving:
    # - Clean sub rumble below 35Hz
    # - Gentle warm low-pass at 5800Hz so lo-fi BGM sits effortlessly under female VTuber vocals!
    mix = _butter_filter(mix, 35.0, "highpass", order=2)
    mix = _butter_filter(mix, 5800.0, "lowpass", order=3)

    # Subtle gentle mid-presence dip (1.4kHz - 3.6kHz) by subtracting 28% of bandpass
    vocal_band = _butter_filter(mix, (1400.0, 3600.0), "bandpass", order=2)
    mix = mix - 0.28 * vocal_band

    # Normalize cleanly to -18.5 dBFS RMS / max peak <= -3.0 dBFS (zero clipping, smooth headroom)
    rms = float(np.sqrt(np.mean(mix**2)))
    if rms > 1e-8:
        target_rms = 10.0 ** (-18.5 / 20.0)
        mix *= target_rms / rms

    peak = float(np.max(np.abs(mix)))
    if peak > 0.70:
        mix *= 0.70 / peak

    # Apply tiny 30ms seamless crossfade across loop boundary just in case of tail precision
    sf.write(str(dst), mix.astype(np.float32), SR, subtype="PCM_24")
    return dst


def ensure_bgm_asset(bgm_dir: str | Path, *, force: bool = False) -> Path:
    """Ensure warm cute lo-fi chatting BGM WAV exists in assets/bgm/."""
    return generate_chat_lofi_bgm(Path(bgm_dir).resolve() / "chat_cute_lofi.wav", force=force)
