"""Pydantic schema for clip_plan.json."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


HookMode = Literal["direct_entry", "danmaku_spotlight", "teaser_cold_open", "title_card"]


class HookSpec(BaseModel):
    start: float
    end: float
    label: str = "高能预告"
    caption: str | None = None


class EmphasisItem(BaseModel):
    start: float
    end: float
    text: str


class CommentaryItem(BaseModel):
    start: float
    end: float
    text: str


class ZoomEvent(BaseModel):
    start: float
    end: float
    scale: float = 1.55
    anchor: list[float] | None = None


class BgmDropout(BaseModel):
    src_start: float
    src_end: float
    segment_id: str | None = None
    fade_out_ms: int = 45
    fade_in_ms: int = 180
    reason: str = ""


class KeepSegment(BaseModel):
    start: float
    end: float
    note: str = ""
    preserve_comedic_pause: bool = False


class ClipItem(BaseModel):
    index: int
    title: str
    alt_titles: list[str] = Field(default_factory=list)
    start: float
    end: float
    enabled: bool = True
    hook_mode: HookMode = "direct_entry"
    hook: HookSpec | None = None
    keep_segments: list[KeepSegment] = Field(default_factory=list)
    subtitle_corrections: dict[str, str] = Field(default_factory=dict)
    enable_jumpcut: bool = True
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    cover_text: str = ""
    cover_subtext: str = ""
    source_label: str = ""
    boundary_notes: str = ""
    emphases: list[EmphasisItem] = Field(default_factory=list)
    commentaries: list[CommentaryItem] = Field(default_factory=list)
    zoom_events: list[ZoomEvent] = Field(default_factory=list)
    bgm_dropouts: list[BgmDropout] = Field(default_factory=list)
    render_danmaku: bool | None = None


class ClipPlan(BaseModel):
    video_path: str
    danmaku_path: str | None = None
    transcript_path: str = ""
    profile: str = "default"
    recording_date: str = ""
    clips: list[ClipItem] = Field(default_factory=list)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "ClipPlan":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))
