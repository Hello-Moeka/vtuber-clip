"""Gentle jump-cut timeline builder and source-to-edited timestamp mapper."""

from __future__ import annotations

from pydantic import BaseModel, Field

from vclip.analyze.asr import TranscriptData, WordStamp
from vclip.config import JumpCutConfig
from vclip.planner.schema import ClipItem


class TimelineSegment(BaseModel):
    src_start: float
    src_end: float
    dst_start: float
    dst_end: float
    is_hook: bool = False
    preserve_comedic_pause: bool = False


def _collect_words_in_span(
    transcript: TranscriptData,
    span_start: float,
    span_end: float,
) -> list[WordStamp]:
    words: list[WordStamp] = []
    for u in transcript.utterances:
        if u.end <= span_start or u.start >= span_end:
            continue
        if u.words:
            for w in u.words:
                if w.end > span_start and w.start < span_end:
                    words.append(w)
        else:
            words.append(WordStamp(word=u.text, start=u.start, end=u.end))
    words.sort(key=lambda w: w.start)
    return words


def _jumpcut_span(
    transcript: TranscriptData,
    span_start: float,
    span_end: float,
    cfg: JumpCutConfig,
    preserve_outer_bounds: bool = False,
) -> list[tuple[float, float]]:
    words = _collect_words_in_span(transcript, span_start, span_end)
    if not words:
        return []

    spans: list[tuple[float, float]] = []
    cur_s = max(span_start, words[0].start - cfg.pad_before)
    cur_e = min(span_end, words[0].end + cfg.pad_after)
    if preserve_outer_bounds and cur_s - span_start <= cfg.min_pause_to_cut:
        cur_s = span_start

    for w in words[1:]:
        w_s = max(span_start, w.start - cfg.pad_before)
        w_e = min(span_end, w.end + cfg.pad_after)
        if w_s - cur_e <= cfg.min_pause_to_cut:
            cur_e = max(cur_e, w_e)
        else:
            if cur_e - cur_s >= cfg.min_segment_sec:
                spans.append((round(cur_s, 3), round(cur_e, 3)))
            cur_s, cur_e = w_s, w_e

    if preserve_outer_bounds and span_end - cur_e <= cfg.min_pause_to_cut:
        cur_e = span_end
    if cur_e - cur_s >= cfg.min_segment_sec:
        spans.append((round(cur_s, 3), round(cur_e, 3)))
    return spans


class TimelineMapper(BaseModel):
    segments: list[TimelineSegment] = Field(default_factory=list)
    total_duration: float = 0.0

    @classmethod
    def build_timeline(
        cls,
        clip: ClipItem,
        transcript: TranscriptData,
        cfg: JumpCutConfig,
    ) -> "TimelineMapper":
        raw_spans: list[tuple[float, float, bool, bool]] = []

        if clip.hook and clip.hook.end > clip.hook.start:
            raw_spans.append((round(clip.hook.start, 3), round(clip.hook.end, 3), True, False))

        body_spans: list[tuple[float, float, bool]] = []
        if clip.keep_segments:
            sorted_keeps = sorted(
                (ks for ks in clip.keep_segments if ks.end > ks.start),
                key=lambda x: x.start,
            )
            for ks in sorted_keeps:
                ks_s = round(max(0.0, ks.start), 3)
                ks_e = round(max(0.0, ks.end), 3)
                if ks.preserve_comedic_pause or not (clip.enable_jumpcut and cfg.enabled):
                    body_spans.append((ks_s, ks_e, ks.preserve_comedic_pause))
                else:
                    sub_spans = _jumpcut_span(
                        transcript, ks_s, ks_e, cfg, preserve_outer_bounds=True
                    )
                    if sub_spans:
                        for ss, se in sub_spans:
                            body_spans.append((ss, se, False))
                    else:
                        body_spans.append((ks_s, ks_e, False))
        elif clip.enable_jumpcut and cfg.enabled:
            for ss, se in _jumpcut_span(transcript, clip.start, clip.end, cfg):
                body_spans.append((ss, se, False))

        if not body_spans:
            body_spans = [(round(clip.start, 3), round(clip.end, 3), False)]

        # Merge any overlapping spans after clamping/padding
        merged_body: list[tuple[float, float, bool]] = []
        for s, e, preserve_pause in body_spans:
            if merged_body and s <= merged_body[-1][1] + 0.05:
                merged_body[-1] = (
                    merged_body[-1][0],
                    max(merged_body[-1][1], e),
                    merged_body[-1][2] or preserve_pause,
                )
            else:
                merged_body.append((s, e, preserve_pause))

        for s, e, preserve_pause in merged_body:
            raw_spans.append((s, e, False, preserve_pause))

        segments: list[TimelineSegment] = []
        cursor = 0.0
        for s, e, is_hook, preserve_pause in raw_spans:
            dur = max(0.0, e - s)
            if dur <= 0.01:
                continue
            segments.append(
                TimelineSegment(
                    src_start=s,
                    src_end=e,
                    dst_start=round(cursor, 3),
                    dst_end=round(cursor + dur, 3),
                    is_hook=is_hook,
                    preserve_comedic_pause=preserve_pause,
                )
            )
            cursor += dur

        return cls(segments=segments, total_duration=round(cursor, 3))

    def map_span(
        self,
        src_start: float,
        src_end: float,
        include_hook: bool = False,
        only_hook: bool = False,
    ) -> list[tuple[float, float]]:
        """Map a source time span onto edited timeline intervals."""
        if src_end <= src_start:
            return []
        mapped: list[tuple[float, float]] = []
        for seg in self.segments:
            if only_hook and not seg.is_hook:
                continue
            if not only_hook and not include_hook and seg.is_hook:
                continue
            ov_s = max(src_start, seg.src_start)
            ov_e = min(src_end, seg.src_end)
            if ov_e - ov_s > 0.02:
                dst_s = seg.dst_start + (ov_s - seg.src_start)
                dst_e = seg.dst_start + (ov_e - seg.src_start)
                mapped.append((round(dst_s, 3), round(dst_e, 3)))
        return mapped

    def map_point(self, src_t: float, include_hook: bool = False) -> float | None:
        """Map a single source timestamp onto the edited timeline."""
        for seg in self.segments:
            if not include_hook and seg.is_hook:
                continue
            if seg.src_start <= src_t <= seg.src_end:
                return round(seg.dst_start + (src_t - seg.src_start), 3)
        return None

    def hook_duration(self) -> float:
        return round(sum(s.dst_end - s.dst_start for s in self.segments if s.is_hook), 3)
