"""FunASR (SeACo-Paraformer) + SenseVoiceSmall transcription and event detection."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, Field

from vclip.config import AppConfig, VtuberProfile
from vclip.utils.text import apply_corrections, to_simplified

_SV_TAG_RE = re.compile(r"<\|([^|>]+)\|>")
_INTERESTING_EVENTS = {
    "Laughter": "笑声",
    "Applause": "掌声",
    "HAPPY": "开心/兴奋",
    "ANGRY": "破防/激动",
    "SURPRISED": "震惊",
}


class WordStamp(BaseModel):
    word: str
    start: float
    end: float


class Utterance(BaseModel):
    id: int
    start: float
    end: float
    text: str
    speaker: str | None = None
    words: list[WordStamp] = Field(default_factory=list)


class EmotionEvent(BaseModel):
    start: float
    end: float
    event: str
    label: str
    text: str = ""


class TranscriptData(BaseModel):
    duration: float
    engine: str = "funasr"
    profile: str = "default"
    utterances: list[Utterance] = Field(default_factory=list)
    events: list[EmotionEvent] = Field(default_factory=list)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "TranscriptData":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _clean_text(text: str, corrections: dict[str, str]) -> str:
    s = to_simplified(text)
    s = re.sub(r"\s+", "", s) if _mostly_cjk(s) else re.sub(r"\s+", " ", s)
    return apply_corrections(s, corrections)


def _mostly_cjk(text: str) -> bool:
    if not text:
        return False
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cjk >= max(1, len(text) // 4)


def _build_word_stamps_for_sentence(
    text: str, timestamps: list[list[int]] | None, fallback_start: float, fallback_end: float
) -> list[WordStamp]:
    if not text:
        return []
    tokens = [ch for ch in text if not ch.isspace()]
    if timestamps and len(timestamps) > 0:
        # FunASR sentence_info["timestamp"] gives [start_ms, end_ms] per non-punct token or char
        non_punct = [ch for ch in tokens if re.match(r"[\w\u4e00-\u9fff]", ch)]
        if len(timestamps) == len(non_punct) and non_punct:
            words: list[WordStamp] = []
            ts_idx = 0
            for ch in tokens:
                if re.match(r"[\w\u4e00-\u9fff]", ch) and ts_idx < len(timestamps):
                    s_ms, e_ms = timestamps[ts_idx][0], timestamps[ts_idx][1]
                    words.append(WordStamp(word=ch, start=round(s_ms / 1000.0, 3), end=round(e_ms / 1000.0, 3)))
                    ts_idx += 1
                elif words:
                    words[-1].word += ch
            return words

    # Fallback: proportional interpolation across [fallback_start, fallback_end]
    dur = max(0.05, fallback_end - fallback_start)
    n = max(1, len(tokens))
    step = dur / n
    return [
        WordStamp(
            word=ch,
            start=round(fallback_start + i * step, 3),
            end=round(fallback_start + (i + 1) * step, 3),
        )
        for i, ch in enumerate(tokens)
    ]


def _resolve_device(requested: str) -> str:
    if requested.startswith("cuda"):
        try:
            import torch

            if torch.cuda.is_available():
                return requested
        except Exception:
            pass
        return "cpu"
    return requested


def _extract_sensevoice_events(
    wav_path: Path, cfg: AppConfig, device: str
) -> list[EmotionEvent]:
    try:
        from funasr import AutoModel
    except Exception:
        return []

    events: list[EmotionEvent] = []
    model = None
    try:
        model = AutoModel(
            model=cfg.asr.sensevoice_model,
            trust_remote_code=True,
            vad_model=cfg.asr.vad_model,
            vad_kwargs={"max_single_segment_time": 30000},
            device=device,
            disable_update=True,
        )
        res = model.generate(
            input=str(wav_path),
            language="auto",
            use_itn=True,
            batch_size_s=60,
            merge_vad=False,
            output_timestamp=True,
        )
        for item in res or []:
            raw = str(item.get("text") or "")
            tags = _SV_TAG_RE.findall(raw)
            plain = to_simplified(_SV_TAG_RE.sub("", raw)).strip()
            s_ms = item.get("start")
            e_ms = item.get("end")
            if (s_ms is None or e_ms is None) and item.get("timestamp"):
                ts = item["timestamp"]
                if isinstance(ts, list) and ts and isinstance(ts[0], (list, tuple)):
                    s_ms = ts[0][0]
                    e_ms = ts[-1][1]
            if s_ms is None or e_ms is None:
                # If no timestamp returned for single whole clip, skip unreliable item
                continue
            start_s = round(float(s_ms) / 1000.0, 2)
            end_s = round(float(e_ms) / 1000.0, 2)
            for tag in tags:
                if tag in _INTERESTING_EVENTS:
                    events.append(
                        EmotionEvent(
                            start=start_s,
                            end=end_s,
                            event=tag,
                            label=_INTERESTING_EVENTS[tag],
                            text=plain[:80],
                        )
                    )
    except Exception:
        return events
    finally:
        del model
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
    return events


def transcribe_audio(
    wav_path: str | Path,
    duration: float,
    cfg: AppConfig,
    profile: VtuberProfile,
    cache_path: str | Path,
    force: bool = False,
) -> TranscriptData:
    """Transcribe 16kHz mono WAV using FunASR SeACo-Paraformer (+ optional SenseVoice events)."""
    cp = Path(cache_path)
    wp = Path(wav_path)
    if not force and cp.exists():
        return TranscriptData.load(cp)

    from funasr import AutoModel

    device = _resolve_device(cfg.asr.device)
    model_kwargs: dict = {
        "model": cfg.asr.paraformer_model,
        "vad_model": cfg.asr.vad_model,
        "punc_model": cfg.asr.punc_model,
        "device": device,
        "disable_update": True,
    }
    if profile.multi_speaker and cfg.asr.spk_model:
        model_kwargs["spk_model"] = cfg.asr.spk_model

    model = AutoModel(**model_kwargs)
    hotword_str = " ".join(w.strip() for w in profile.hotwords if w.strip())
    gen_kwargs: dict = {
        "input": str(wp),
        "batch_size_s": cfg.asr.batch_size_s,
        "sentence_timestamp": True,
    }
    if hotword_str:
        gen_kwargs["hotword"] = hotword_str

    try:
        res = model.generate(**gen_kwargs)
    finally:
        del model
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    utterances: list[Utterance] = []
    uid = 1
    for item in res or []:
        sent_info = item.get("sentence_info")
        if sent_info:
            for sent in sent_info:
                raw_text = str(sent.get("text") or "").strip()
                text = _clean_text(raw_text, profile.corrections)
                if not text:
                    continue
                start_s = round(float(sent.get("start", 0)) / 1000.0, 3)
                end_s = round(float(sent.get("end", 0)) / 1000.0, 3)
                if end_s <= start_s:
                    end_s = round(start_s + 0.3, 3)
                spk = sent.get("spk")
                speaker = f"SPK{spk}" if spk is not None else None
                words = _build_word_stamps_for_sentence(
                    text, sent.get("timestamp"), start_s, end_s
                )
                utterances.append(
                    Utterance(
                        id=uid,
                        start=start_s,
                        end=end_s,
                        text=text,
                        speaker=speaker,
                        words=words,
                    )
                )
                uid += 1
        else:
            raw_text = str(item.get("text") or "").strip()
            text = _clean_text(raw_text, profile.corrections)
            if not text:
                continue
            ts = item.get("timestamp") or []
            if ts and isinstance(ts[0], (list, tuple)):
                start_s = round(float(ts[0][0]) / 1000.0, 3)
                end_s = round(float(ts[-1][1]) / 1000.0, 3)
            else:
                start_s = 0.0
                end_s = round(duration, 3)
            words = _build_word_stamps_for_sentence(text, ts, start_s, end_s)
            utterances.append(
                Utterance(
                    id=uid,
                    start=start_s,
                    end=max(start_s + 0.3, end_s),
                    text=text,
                    words=words,
                )
            )
            uid += 1

    events: list[EmotionEvent] = []
    if cfg.asr.enable_sensevoice_events:
        events = _extract_sensevoice_events(wp, cfg, device)

    data = TranscriptData(
        duration=round(duration, 2),
        engine=cfg.asr.engine,
        profile=profile.profile_id,
        utterances=utterances,
        events=events,
    )
    data.save(cp)
    return data
