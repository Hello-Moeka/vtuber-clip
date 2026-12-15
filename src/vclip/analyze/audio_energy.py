"""Audio RMS energy & silence analysis from 16kHz mono WAV."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
from pydantic import BaseModel, Field


class AudioSpike(BaseModel):
    start: float
    end: float
    peak_db: float
    z_score: float


class AudioHeatmap(BaseModel):
    duration: float
    window_sec: float = 1.0
    mean_db: float
    std_db: float
    db_per_window: list[float] = Field(default_factory=list)
    spikes: list[AudioSpike] = Field(default_factory=list)
    silences: list[tuple[float, float]] = Field(default_factory=list)


def analyze_audio_energy(
    wav_path: str | Path,
    window_sec: float = 1.0,
    spike_z_threshold: float = 1.5,
    silence_db_threshold: float = -45.0,
    min_silence_sec: float = 0.85,
) -> AudioHeatmap:
    """Compute per-window RMS dBFS, high-energy spikes, and silence intervals."""
    wp = Path(wav_path)
    with wave.open(str(wp), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    duration = len(samples) / float(sr) if sr > 0 else 0.0
    if len(samples) == 0 or sr <= 0:
        return AudioHeatmap(duration=0.0, window_sec=window_sec, mean_db=-60.0, std_db=0.0)

    win_samples = max(1, int(round(sr * window_sec)))
    n_wins = int(np.ceil(len(samples) / win_samples))
    padded = np.pad(samples, (0, n_wins * win_samples - len(samples)))
    chunks = padded.reshape(n_wins, win_samples)

    rms = np.sqrt(np.mean(chunks * chunks, axis=1) + 1e-12)
    db = 20.0 * np.log10(np.maximum(rms, 1e-6))

    active = db[db > -55.0]
    mean_db = float(np.mean(active)) if len(active) > 0 else float(np.mean(db))
    std_db = float(np.std(active)) if len(active) > 1 else 1.0
    std_db = max(std_db, 1.0)

    z_scores = (db - mean_db) / std_db
    spikes: list[AudioSpike] = []
    i = 0
    while i < n_wins:
        if z_scores[i] >= spike_z_threshold:
            j = i + 1
            while j < n_wins and z_scores[j] >= spike_z_threshold * 0.7:
                j += 1
            seg_db = float(np.max(db[i:j]))
            seg_z = float(np.max(z_scores[i:j]))
            spikes.append(
                AudioSpike(
                    start=round(i * window_sec, 2),
                    end=round(min(duration, j * window_sec), 2),
                    peak_db=round(seg_db, 1),
                    z_score=round(seg_z, 2),
                )
            )
            i = j
        else:
            i += 1

    spikes.sort(key=lambda s: s.z_score, reverse=True)

    silences: list[tuple[float, float]] = []
    i = 0
    while i < n_wins:
        if db[i] <= silence_db_threshold:
            j = i + 1
            while j < n_wins and db[j] <= silence_db_threshold:
                j += 1
            s_t = round(i * window_sec, 2)
            e_t = round(min(duration, j * window_sec), 2)
            if e_t - s_t >= min_silence_sec:
                silences.append((s_t, e_t))
            i = j
        else:
            i += 1

    return AudioHeatmap(
        duration=round(duration, 2),
        window_sec=window_sec,
        mean_db=round(mean_db, 2),
        std_db=round(std_db, 2),
        db_per_window=[round(float(x), 1) for x in db.tolist()],
        spikes=spikes[:80],
        silences=silences,
    )
