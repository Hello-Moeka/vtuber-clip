"""Broadcast audio separation, sound effects synthesis, and mastering pipeline."""

from __future__ import annotations

from vclip.audio.mixer import MixReport, build_edited_timeline, produce_master_mix
from vclip.audio.separator import (
    AudioMetrics,
    VocalSeparationReport,
    analyze_wav,
    polish_vocals,
    polish_vocals_clean,
    separate_speech_hq,
    separate_speech_selective,
    separate_vocals,
)
from vclip.audio.sfx_bank import (
    REQUIRED_SFX_KEYS,
    ensure_bgm_asset,
    ensure_sfx_bank,
)

__all__ = [
    "AudioMetrics",
    "MixReport",
    "REQUIRED_SFX_KEYS",
    "VocalSeparationReport",
    "analyze_wav",
    "build_edited_timeline",
    "ensure_bgm_asset",
    "ensure_sfx_bank",
    "polish_vocals",
    "polish_vocals_clean",
    "produce_master_mix",
    "separate_speech_hq",
    "separate_speech_selective",
    "separate_vocals",
]
