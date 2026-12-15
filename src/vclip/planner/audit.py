"""Automated script audit for clip plans (`vclip audit`)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from vclip.analyze.asr import TranscriptData, Utterance
from vclip.config import AppConfig, VtuberProfile
from vclip.planner.schema import ClipItem, ClipPlan
from vclip.render.jumpcut import TimelineMapper
from vclip.render.srt_builder import build_main_cues
from vclip.utils.ffmpeg import MediaInfo
from vclip.utils.text import format_ts_hms

MAX_OVERLAY_DENSITY_PER_MIN = 3.5
MAX_SUBTITLE_CORE_CHARS = 15

_SPEAKER_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
_NON_CORE_SUB_RE = re.compile(r"[\s，。！？、；：,.!?;:（）()【】\[\]「」『』\"'‘’“”…—\-~·•♪]+")


def _count_core_chars(line: str) -> int:
    """Count readable characters in a subtitle line excluding speaker tags, spaces, and punctuation."""
    s = _SPEAKER_PREFIX_RE.sub("", line.strip())
    core = _NON_CORE_SUB_RE.sub("", s)
    return len(core)


class AuditIssue(BaseModel):
    severity: Literal["ERROR", "WARN", "INFO"]
    code: str
    message: str
    suggestion: str | None = None


class ClipAuditResult(BaseModel):
    clip_index: int
    title: str
    enabled: bool
    status: Literal["PASS", "WARN", "ERROR"]
    duration_sec: float
    issues: list[AuditIssue] = Field(default_factory=list)
    suggested_start: float | None = None
    suggested_end: float | None = None
    preview_lines: list[str] = Field(default_factory=list)


class AuditReport(BaseModel):
    video_path: str
    profile: str
    overall_status: Literal["PASS", "WARN", "ERROR"]
    total_clips: int
    enabled_clips: int
    results: list[ClipAuditResult] = Field(default_factory=list)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return p


def _find_utterance_crossing(utterances: list[Utterance], t: float, margin: float = 0.25) -> Utterance | None:
    for u in utterances:
        if u.start + margin < t < u.end - margin:
            return u
    return None


def _clip_utterances(utterances: list[Utterance], start: float, end: float) -> list[Utterance]:
    return [u for u in utterances if u.end > start and u.start < end]


def _check_nested_span(
    issues: list[AuditIssue],
    kind: str,
    s: float,
    e: float,
    clip_start: float,
    clip_end: float,
) -> None:
    if e <= s:
        issues.append(
            AuditIssue(
                severity="ERROR",
                code=f"{kind}_INVALID_SPAN",
                message=f"{kind} 区间无效 ({s:.2f}s ~ {e:.2f}s)",
            )
        )
    elif s < clip_start - 0.1 or e > clip_end + 0.1:
        issues.append(
            AuditIssue(
                severity="WARN",
                code=f"{kind}_OUT_OF_BOUNDS",
                message=f"{kind} ({s:.1f}s~{e:.1f}s) 超出切片范围 ({clip_start:.1f}s~{clip_end:.1f}s)",
                suggestion=f"将 {kind} 调整到 [{clip_start:.1f}, {clip_end:.1f}] 内",
            )
        )


def audit_clip_plan(
    plan: ClipPlan,
    transcript: TranscriptData,
    media_info: MediaInfo,
    cfg: AppConfig,
    profile: VtuberProfile,
) -> AuditReport:
    """Validate clip plan boundaries, duration, forbidden keywords, hooks, and overlaps."""
    results: list[ClipAuditResult] = []
    cd = cfg.clip_defaults
    video_dur = media_info.duration if media_info.duration > 0 else transcript.duration

    sorted_clips = sorted(plan.clips, key=lambda c: c.start)
    overlap_pairs: dict[int, list[int]] = {}
    for i in range(len(sorted_clips)):
        for j in range(i + 1, len(sorted_clips)):
            a, b = sorted_clips[i], sorted_clips[j]
            if a.enabled and b.enabled and b.start < a.end - 1.0:
                overlap_pairs.setdefault(a.index, []).append(b.index)
                overlap_pairs.setdefault(b.index, []).append(a.index)

    for clip in plan.clips:
        issues: list[AuditIssue] = []
        if clip.keep_segments:
            dur = sum(max(0.0, ks.end - ks.start) for ks in clip.keep_segments)
        else:
            dur = max(0.0, clip.end - clip.start)
        suggested_start: float | None = None
        suggested_end: float | None = None

        # 1. Range validity
        if clip.start < 0 or clip.end <= clip.start or (video_dur > 0 and clip.end > video_dur + 0.5):
            issues.append(
                AuditIssue(
                    severity="ERROR",
                    code="OUT_OF_RANGE",
                    message=f"切片时间区间越界: {clip.start:.2f}s ~ {clip.end:.2f}s (视频总长 {video_dur:.2f}s)",
                )
            )
        for idx_k, ks in enumerate(clip.keep_segments, 1):
            if ks.start < 0 or ks.end <= ks.start or (video_dur > 0 and ks.end > video_dur + 0.5):
                issues.append(
                    AuditIssue(
                        severity="ERROR",
                        code="KEEP_SEGMENT_OUT_OF_RANGE",
                        message=f"精切保留段 #{idx_k} 越界: {ks.start:.2f}s ~ {ks.end:.2f}s",
                    )
                )

        # 2. Duration bounds
        if dur < cd.hard_min_sec:
            issues.append(
                AuditIssue(
                    severity="WARN" if dur >= 15 else "ERROR",
                    code="TOO_SHORT",
                    message=f"切片时长 {dur:.1f}s 偏短（硬下限 {cd.hard_min_sec:.0f}s，推荐 {cd.target_min_sec:.0f}~{cd.target_max_sec:.0f}s）",
                    suggestion="建议前后各补齐铺垫或合并相邻段子",
                )
            )
        elif dur > cd.hard_max_sec:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="TOO_LONG",
                    message=f"切片时长 {dur:.1f}s 超过建议上限 {cd.hard_max_sec:.0f}s，可能影响 B 站完播率",
                    suggestion="考虑拆分为上下两集或收紧起止边界",
                )
            )
        elif dur < cd.target_min_sec or dur > cd.target_max_sec:
            issues.append(
                AuditIssue(
                    severity="INFO",
                    code="DURATION_NOTE",
                    message=f"时长 {dur:.1f}s（常规杂谈推荐 {cd.target_min_sec:.0f}~{cd.target_max_sec:.0f}s）",
                )
            )

        # 3. Mid-sentence boundary check (skipped when curated keep_segments slice at word level)
        if not clip.keep_segments:
            u_start = _find_utterance_crossing(transcript.utterances, clip.start)
            if u_start is not None:
                suggested_start = round(max(0.0, u_start.start - 0.15), 2)
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="MID_SENTENCE_START",
                        message=f"起始点 {clip.start:.2f}s 卡在句子中间：「{u_start.text[:28]}」({u_start.start:.2f}s~{u_start.end:.2f}s)",
                        suggestion=f"建议起始点提前至 {suggested_start:.2f}s",
                    )
                )

            u_end = _find_utterance_crossing(transcript.utterances, clip.end)
            if u_end is not None:
                suggested_end = round(min(video_dur or u_end.end + 1.5, u_end.end + 1.2), 2)
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="MID_SENTENCE_END",
                        message=f"结束点 {clip.end:.2f}s 截断了句子：「{u_end.text[:28]}」({u_end.start:.2f}s~{u_end.end:.2f}s)",
                        suggestion=f"建议结束点延后至 {suggested_end:.2f}s（保留收尾缓冲）",
                    )
                )

        # 4. Utterances inside clip & forbidden keywords
        if clip.keep_segments:
            inside = [
                u
                for u in transcript.utterances
                if any(u.end > ks.start and u.start < ks.end for ks in clip.keep_segments)
            ]
        else:
            inside = _clip_utterances(transcript.utterances, clip.start, clip.end)
        if not inside:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="NO_SPEECH",
                    message="该区间内没有识别到人声字幕",
                )
            )

        kws = [k.strip() for k in profile.forbidden_keywords if k.strip()]
        if kws:
            for u in inside:
                for kw in kws:
                    if kw in u.text:
                        issues.append(
                            AuditIssue(
                                severity="ERROR",
                                code="FORBIDDEN_KEYWORD",
                                message=f"口播中命中禁切/敏感词【{kw}】 @ {u.start:.1f}s: 「{u.text[:40]}」",
                                suggestion="请跳过此切片、缩小区间或手动消音处理",
                            )
                        )
            for field_name, val in (("标题", clip.title), ("封面文案", clip.cover_text)):
                for kw in kws:
                    if kw in val:
                        issues.append(
                            AuditIssue(
                                severity="ERROR",
                                code="FORBIDDEN_KEYWORD_META",
                                message=f"{field_name}命中禁切词【{kw}】: 「{val}」",
                            )
                        )

        # 5. Hook & hook_mode check
        if clip.hook_mode == "teaser_cold_open" and not clip.hook:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="HOOK_MISSING_FOR_TEASER",
                    message="hook_mode 为 teaser_cold_open 但未配置 hook 片段",
                    suggestion="补充 2.5~4.5s 高能预告 hook，或改为 direct_entry",
                )
            )
        if clip.hook:
            hd = clip.hook.end - clip.hook.start
            _check_nested_span(issues, "hook", clip.hook.start, clip.hook.end, clip.start, clip.end)
            if hd > 0 and (hd < cd.hook_min_sec or hd > cd.hook_max_sec):
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="HOOK_DURATION",
                        message=f"片头高能钩子时长 {hd:.1f}s，推荐 {cd.hook_min_sec:.1f}~{cd.hook_max_sec:.1f}s",
                    )
                )

        # 6. Emphases / commentaries / zoom events / bgm_dropouts
        for idx_e, em in enumerate(clip.emphases, 1):
            _check_nested_span(issues, f"emphasis#{idx_e}", em.start, em.end, clip.start, clip.end)
        for idx_c, cm in enumerate(clip.commentaries, 1):
            _check_nested_span(issues, f"commentary#{idx_c}", cm.start, cm.end, clip.start, clip.end)
        for idx_z, zm in enumerate(clip.zoom_events, 1):
            _check_nested_span(issues, f"zoom#{idx_z}", zm.start, zm.end, clip.start, clip.end)
        for idx_b, bd in enumerate(clip.bgm_dropouts, 1):
            _check_nested_span(issues, f"bgm_dropout#{idx_b}", bd.src_start, bd.src_end, clip.start, clip.end)

        # 6.5 Overlay density & same-frame stacking check (<= 3.5 / min anti-AI-clutter gate)
        overlay_spans: list[tuple[float, float, str]] = [
            (em.start, em.end, f"花字「{em.text[:12]}」") for em in clip.emphases if em.end > em.start
        ] + [
            (cm.start, cm.end, f"吐槽「{cm.text[:12]}」") for cm in clip.commentaries if cm.end > cm.start
        ]
        if dur > 0 and overlay_spans:
            density_per_min = len(overlay_spans) / (dur / 60.0)
            if density_per_min > MAX_OVERLAY_DENSITY_PER_MIN:
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="OVERLAY_DENSITY_HIGH",
                        message=(
                            f"花字/吐槽密度偏高：{len(overlay_spans)} 处 / {dur:.1f}s "
                            f"（{density_per_min:.2f} 次/分 > {MAX_OVERLAY_DENSITY_PER_MIN:.1f} 次/分上限）"
                        ),
                        suggestion="按真人手工风精简花字与顶部吐槽至 <= 3.5 次/分，仅保留核心爆点",
                    )
                )
            overlay_spans.sort(key=lambda x: (x[0], x[1]))
            for oi in range(len(overlay_spans) - 1):
                a_s, a_e, a_lbl = overlay_spans[oi]
                b_s, b_e, b_lbl = overlay_spans[oi + 1]
                if a_e > b_s + 0.05:
                    issues.append(
                        AuditIssue(
                            severity="WARN",
                            code="OVERLAY_SAME_FRAME_OVERLAP",
                            message=f"同帧叠加冲突：{a_lbl} ({a_s:.2f}s~{a_e:.2f}s) 与 {b_lbl} ({b_s:.2f}s~{b_e:.2f}s) 重叠",
                            suggestion="错开显示时间，确保单帧除主字幕外最多 1 个叠加视觉元素",
                        )
                    )

        # 6.6 Subtitle readability check: single line > 15 core chars & single-char orphan line
        if inside:
            tl = TimelineMapper.build_timeline(clip, transcript, cfg.jumpcut)
            main_cues = build_main_cues(clip, transcript, tl, cfg.style)
            long_hits: list[str] = []
            orphan_hits: list[str] = []
            for cue in main_cues:
                for line in cue.text.splitlines():
                    core_len = _count_core_chars(line)
                    if core_len > MAX_SUBTITLE_CORE_CHARS:
                        long_hits.append(f"「{line.strip()}」({core_len}字)")
                    elif core_len == 1:
                        orphan_hits.append(f"「{line.strip()}」")
            if long_hits:
                sample = "、".join(long_hits[:3])
                extra = f" 等共 {len(long_hits)} 处" if len(long_hits) > 3 else ""
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="SUBTITLE_LINE_TOO_LONG",
                        message=f"存在单行超过 {MAX_SUBTITLE_CORE_CHARS} 字的主字幕：{sample}{extra}",
                        suggestion=f"拆分长句或收紧断句，确保每行严格 <= {MAX_SUBTITLE_CORE_CHARS} 汉字",
                    )
                )
            if orphan_hits:
                sample = "、".join(orphan_hits[:3])
                extra = f" 等共 {len(orphan_hits)} 处" if len(orphan_hits) > 3 else ""
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="SUBTITLE_ORPHAN_CHAR",
                        message=f"存在单字孤儿行字幕：{sample}{extra}",
                        suggestion="将孤字并入相邻短句，避免单字单独成行",
                    )
                )

        # 7. Overlaps
        if clip.index in overlap_pairs:
            others = ", ".join(f"#{n}" for n in sorted(set(overlap_pairs[clip.index])))
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="OVERLAP",
                    message=f"与切片 {others} 存在时间重叠",
                )
            )

        if any(i.severity == "ERROR" for i in issues):
            status: Literal["PASS", "WARN", "ERROR"] = "ERROR"
        elif any(i.severity == "WARN" for i in issues):
            status = "WARN"
        else:
            status = "PASS"

        preview_lines = [f"[{format_ts_hms(u.start)}] {u.text}" for u in inside[:4]]
        if len(inside) > 4:
            preview_lines.append("...")
            preview_lines.extend(f"[{format_ts_hms(u.start)}] {u.text}" for u in inside[-2:])

        results.append(
            ClipAuditResult(
                clip_index=clip.index,
                title=clip.title,
                enabled=clip.enabled,
                status=status,
                duration_sec=round(dur, 2),
                issues=issues,
                suggested_start=suggested_start,
                suggested_end=suggested_end,
                preview_lines=preview_lines,
            )
        )

    if any(r.status == "ERROR" and r.enabled for r in results):
        overall: Literal["PASS", "WARN", "ERROR"] = "ERROR"
    elif any(r.status in ("WARN", "ERROR") for r in results):
        overall = "WARN"
    else:
        overall = "PASS"

    return AuditReport(
        video_path=plan.video_path,
        profile=profile.profile_id,
        overall_status=overall,
        total_clips=len(plan.clips),
        enabled_clips=sum(1 for c in plan.clips if c.enabled),
        results=results,
    )


def write_review_markdown(
    plan: ClipPlan,
    report: AuditReport,
    out_md: str | Path,
) -> Path:
    """Write human-readable `clip_review.md` summarizing audit findings and copy."""
    icon = {"PASS": "✅ PASS", "WARN": "⚠️ WARN", "ERROR": "❌ ERROR"}
    lines: list[str] = [
        f"# 切片方案审核单 (`{Path(plan.video_path).name}`)",
        "",
        f"- **总状态**: {icon[report.overall_status]} | 切片总数: {report.total_clips} | 已启用: {report.enabled_clips}",
        f"- **主播档案**: `{report.profile}`",
        "",
        "| # | 启用 | 状态 | 区间 | 时长 | 主标题 | 封面大字 |",
        "|---:|:---:|:---:|---|---:|---|---|",
    ]
    clip_map: dict[int, ClipItem] = {c.index: c for c in plan.clips}
    for r in report.results:
        c = clip_map[r.clip_index]
        rng = f"{format_ts_hms(c.start)}~{format_ts_hms(c.end)}"
        lines.append(
            f"| {r.clip_index} | {'是' if c.enabled else '否'} | {icon[r.status]} | {rng} | {r.duration_sec:.1f}s | {c.title} | {c.cover_text or '-'} |"
        )

    lines.append("")
    for r in report.results:
        c = clip_map[r.clip_index]
        lines.extend(
            [
                f"## #{r.clip_index} {c.title} — {icon[r.status]}",
                f"- **源区间**: `{c.start:.2f}s ~ {c.end:.2f}s` ({r.duration_sec:.1f}s) | **启用**: `{c.enabled}`",
            ]
        )
        if c.keep_segments:
            raw_span = max(0.0, c.end - c.start)
            lines.append(
                f"- **精切保留段数**: `{len(c.keep_segments)}` 段（原跨度 `{raw_span:.1f}s` → 浓缩后 `{r.duration_sec:.1f}s`）"
            )
            for idx_k, ks in enumerate(c.keep_segments, 1):
                note_part = f" — {ks.note}" if ks.note else ""
                lines.append(f"  - `{idx_k:02d}`. `{ks.start:.2f}s ~ {ks.end:.2f}s` ({ks.end - ks.start:.1f}s){note_part}")
        if c.hook:
            lines.append(f"- **片头钩子**: `{c.hook.start:.2f}s ~ {c.hook.end:.2f}s` ({c.hook.label})")
        if c.cover_text:
            lines.append(f"- **封面文案**: `{c.cover_text}` / `{c.cover_subtext}`")
        if c.alt_titles:
            lines.append(f"- **备选标题**: {' / '.join(c.alt_titles)}")
        if r.suggested_start is not None or r.suggested_end is not None:
            s_fix = r.suggested_start if r.suggested_start is not None else c.start
            e_fix = r.suggested_end if r.suggested_end is not None else c.end
            lines.append(f"- **脚本建议边界**: `{s_fix:.2f}s ~ {e_fix:.2f}s`")
        if r.issues:
            lines.append("- **体检问题**:")
            for iss in r.issues:
                sug = f" → {iss.suggestion}" if iss.suggestion else ""
                lines.append(f"  - `[{iss.severity}]` {iss.message}{sug}")
        else:
            lines.append("- **体检问题**: 无问题，可直接渲染。")
        if r.preview_lines:
            lines.append("- **首尾台词预览**:")
            for pl in r.preview_lines:
                lines.append(f"  > {pl}")
        lines.append("")

    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# Flagship Director Script (v3 / v7) Automated Anti-AI & Quality Audit
# ---------------------------------------------------------------------------

_AI_CLICHE_PATTERNS: tuple[str, ...] = (
    "当场破防",
    "老板震怒",
    "彻底破案",
    "惨遭已读不回",
    "你礼貌吗",
    "简称",
    "谐音：",
    "功德预警",
)


class DirectorAuditReport(BaseModel):
    script_path: str
    video_path: str
    profile: str
    title: str
    hook_mode: str
    total_duration_sec: float
    segment_count: int
    cue_count: int
    overall_status: Literal["PASS", "WARN", "ERROR"]
    issues: list[AuditIssue] = Field(default_factory=list)
    metrics: dict[str, float | int] = Field(default_factory=dict)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return p


def is_director_script_payload(data: dict) -> bool:
    """Return True if parsed JSON payload is a flagship `director_script` rather than legacy `ClipPlan`."""
    return isinstance(data, dict) and ("segments" in data or str(data.get("schema_version", "")).startswith(("2", "3")))


def audit_director_script(
    script: dict,
    cfg: AppConfig,
    profile: VtuberProfile,
    *,
    script_path: str = "",
    media_info: MediaInfo | None = None,
) -> DirectorAuditReport:
    """Audit flagship `director_script.json` (v3/v7) for boundary safety, subtitle craft, and anti-AI rules."""
    issues: list[AuditIssue] = []
    video_path = str(script.get("video_path") or "")
    title = str(script.get("title") or "未命名切片")
    hook_mode = str(script.get("hook_mode") or ("teaser_cold_open" if script.get("hook") else "direct_entry"))
    video_dur = media_info.duration if media_info and media_info.duration > 0 else 0.0
    max_chars = int(cfg.style.max_chars_per_line or MAX_SUBTITLE_CORE_CHARS)

    # 1. Build segment timeline map & check segment spans
    seg_spans: dict[str, tuple[float, float, float, float]] = {}  # seg_id -> (src_s, src_e, dst_s, dst_e)
    cum_t = 0.0

    hook = script.get("hook")
    if isinstance(hook, dict) and float(hook.get("end", 0.0)) > float(hook.get("start", 0.0)):
        hs, he = float(hook["start"]), float(hook["end"])
        hdur = he - hs
        seg_spans["hook"] = (hs, he, 0.0, hdur)
        cum_t += hdur
        if video_dur > 0 and he > video_dur + 0.5:
            issues.append(
                AuditIssue(
                    severity="ERROR",
                    code="HOOK_OUT_OF_VIDEO_RANGE",
                    message=f"片头 hook ({hs:.2f}s~{he:.2f}s) 超出原视频总长 ({video_dur:.2f}s)",
                )
            )

    raw_segments = script.get("segments") or []
    if not raw_segments:
        issues.append(
            AuditIssue(
                severity="ERROR",
                code="EMPTY_SEGMENTS",
                message="director_script 缺少有效的 segments 列表",
            )
        )

    prev_src_end = -1.0
    all_cues: list[tuple[str, float, float, str, list[str]]] = []
    for idx, seg in enumerate(raw_segments):
        seg_id = str(seg.get("id") or f"seg_{idx + 1:02d}")
        ss = float(seg.get("start", 0.0))
        se = float(seg.get("end", 0.0))
        if se <= ss + 0.02:
            issues.append(
                AuditIssue(
                    severity="ERROR",
                    code="INVALID_SEGMENT_SPAN",
                    message=f"{seg_id} 起止时间无效 ({ss:.2f}s ~ {se:.2f}s)",
                )
            )
            continue
        if video_dur > 0 and se > video_dur + 0.5:
            issues.append(
                AuditIssue(
                    severity="ERROR",
                    code="SEGMENT_OUT_OF_VIDEO_RANGE",
                    message=f"{seg_id} 结束时间 {se:.2f}s 超出原视频时长 {video_dur:.2f}s",
                )
            )
        if prev_src_end > 0 and ss < prev_src_end - 0.05:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="NON_MONOTONIC_SEGMENTS",
                    message=f"{seg_id} 起点 ({ss:.2f}s) 早于前一段终点 ({prev_src_end:.2f}s)，存在回溯或重叠",
                )
            )
        prev_src_end = max(prev_src_end, se)
        dur = se - ss
        seg_spans[seg_id] = (ss, se, cum_t, cum_t + dur)
        cum_t += dur

        for c in seg.get("curated_cues") or []:
            cs, ce = float(c.get("src_start", 0.0)), float(c.get("src_end", 0.0))
            txt = str(c.get("text") or "").strip()
            hl = [str(w) for w in (c.get("highlight_words") or []) if str(w).strip()]
            all_cues.append((seg_id, cs, ce, txt, hl))
            if ce <= cs:
                issues.append(
                    AuditIssue(
                        severity="ERROR",
                        code="CUE_INVALID_SPAN",
                        message=f"{seg_id} 字幕 '{txt}' 时间无效 ({cs:.2f}s~{ce:.2f}s)",
                    )
                )
            elif cs < ss - 0.15 or ce > se + 0.15:
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="CUE_OUT_OF_SEGMENT",
                        message=f"{seg_id} 字幕 '{txt}' ({cs:.2f}s~{ce:.2f}s) 超出所属片段 [{ss:.2f}s, {se:.2f}s]",
                        suggestion="扩展片段收尾气口或将字幕时间收拢至片段内部",
                    )
                )

    total_dur = max(0.001, cum_t)

    # Hook mode vs total duration heuristic (170-sample Bilibili benchmark)
    if total_dur < 85.0 and hook_mode == "teaser_cold_open" and "hook" in seg_spans:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="SHORT_CLIP_COLD_OPEN_SPOILER",
                message=f"成片总长仅 {total_dur:.1f}s (<85s) 却使用了片头高能预告，容易剧透核心包袱且显得拖沓",
                suggestion='短单点爆梗建议改用 "hook_mode": "direct_entry" (hook 置空) 0秒直入冲突',
            )
        )

    # 2. Subtitle quality & Anti-AI inline highlight check
    forbidden_pool = list(profile.forbidden_keywords)
    full_text_blob = title + "\n" + "\n".join(c[3] for c in all_cues)
    for kw in forbidden_pool:
        if kw and kw in full_text_blob:
            issues.append(
                AuditIssue(
                    severity="ERROR",
                    code="FORBIDDEN_KEYWORD",
                    message=f"命中主播禁切/隐私保护词：「{kw}」",
                    suggestion="立即删除对应片段或脱敏消音后再出片",
                )
            )

    hl_cue_count = 0
    for seg_id, cs, ce, txt, hl in all_cues:
        if hl:
            hl_cue_count += 1
        for line in txt.splitlines():
            core_n = _count_core_chars(line)
            if core_n > max_chars:
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="SUBTITLE_LINE_TOO_LONG",
                        message=f"{seg_id} [{cs:.2f}s] 单行字幕净字数 {core_n} > {max_chars}：「{line}」",
                        suggestion=f"按自然语流拆成两句短字幕（单行 <= {max_chars} 字）",
                    )
                )
        core_total = _count_core_chars(txt)
        if core_total == 1 and (ce - cs) > 0.65:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="SUBTITLE_ORPHAN_CHAR",
                    message=f"{seg_id} [{cs:.2f}s] 疑似单字孤儿字幕：「{txt}」",
                    suggestion="并入相邻短句，避免单字孤立闪烁",
                )
            )

    if len(all_cues) >= 6 and (hl_cue_count / float(len(all_cues))) > 0.25:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="INLINE_HIGHLIGHT_SPAM",
                message=f"全片 {len(all_cues)} 句字幕中有 {hl_cue_count} 句开启了句内局部高亮染色 ({hl_cue_count * 100 // len(all_cues)}%)",
                suggestion="B站真人手工风（v7 规范）建议将 highlight_words 清空，仅在 1~3 句破防暴言处用 emotion='rage' 切换整行描边色",
            )
        )

    # Helper to map source span onto destination timeline
    def _map_dst(seg_id_hint: str | None, src_s: float, src_e: float) -> tuple[float, float] | None:
        if seg_id_hint and seg_id_hint in seg_spans:
            ss, se, ds, de = seg_spans[seg_id_hint]
            os_ = max(ss, src_s)
            oe_ = min(se, src_e)
            if oe_ > os_:
                return (ds + (os_ - ss), ds + (oe_ - ss))
        for _sid, (ss, se, ds, _de) in seg_spans.items():
            if not _sid.startswith("hook") and se > src_s and ss < src_e:
                os_ = max(ss, src_s)
                oe_ = min(se, src_e)
                if oe_ > os_:
                    return (ds + (os_ - ss), ds + (oe_ - ss))
        return None

    # 3. Anti-AI floating cards, cliché copy, and overlay density budget
    cards_raw = (script.get("punchline_cards") or []) + (script.get("province_cards") or [])
    comms_raw = script.get("commentaries") or []
    spots_raw = script.get("danmaku_spotlights") or []
    props_raw = script.get("head_props") or []

    dst_overlays: list[tuple[float, float, str]] = []

    for c in cards_raw:
        tag = str(c.get("tag") or c.get("province") or "").strip()
        ctitle = str(c.get("title") or c.get("pun_title") or "").strip()
        sub = str(c.get("sub") or c.get("pun_sub") or "").strip()
        if tag and ctitle and sub:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="AI_THREE_TIER_CARD",
                    message=f"花字卡「{tag} / {ctitle} / {sub}」使用了三段式总结模板，AI 弹窗感较重",
                    suggestion="建议清空 tag 与 sub，仅保留单行简短口语大字（或对 <60s 日常杂谈直接不放悬浮总结卡）",
                )
            )
        joined_card = f"{tag} {ctitle} {sub}"
        for cliche in _AI_CLICHE_PATTERNS:
            if cliche in joined_card:
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="AI_CLICHE_COPY",
                        message=f"花字文案包含 AI 高频套话「{cliche}」：{joined_card.strip()}",
                        suggestion="改为贴近直播间弹幕的简短口语梗（如『工资 -50』『真杀晕了』）",
                    )
                )
                break
        mapped = _map_dst(c.get("segment_id"), float(c.get("src_start", 0.0)), float(c.get("src_end", 0.0)))
        if mapped:
            dst_overlays.append((mapped[0], mapped[1], f"花字:{ctitle or tag}"))

    for cm in comms_raw:
        cm_txt = str(cm.get("text") or "").strip()
        for cliche in _AI_CLICHE_PATTERNS:
            if cliche in cm_txt:
                issues.append(
                    AuditIssue(
                        severity="WARN",
                        code="AI_CLICHE_COPY",
                        message=f"顶部吐槽包含 AI 总结腔套话「{cliche}」：{cm_txt}",
                        suggestion="改为具体细节吐槽或直接删去冗余解说",
                    )
                )
                break
        mapped = _map_dst(cm.get("segment_id"), float(cm.get("src_start", 0.0)), float(cm.get("src_end", 0.0)))
        if mapped:
            dst_overlays.append((mapped[0], mapped[1], f"吐槽:{cm_txt[:10]}"))

    for hp in props_raw:
        mapped = _map_dst(hp.get("segment_id"), float(hp.get("src_start", 0.0)), float(hp.get("src_end", 0.0)))
        if mapped:
            dst_overlays.append((mapped[0], mapped[1], f"贴纸:{hp.get('prop_type', 'prop')}"))

    overlay_count = len(cards_raw) + len(comms_raw) + len(props_raw)
    density_per_min = overlay_count / max(total_dur / 60.0, 0.25)
    if overlay_count > 1 and density_per_min > MAX_OVERLAY_DENSITY_PER_MIN:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="OVERLAY_DENSITY_HIGH",
                message=f"花字+吐槽+贴纸密度为 {density_per_min:.2f} 次/分，高于手工精剪上限 ({MAX_OVERLAY_DENSITY_PER_MIN:.1f} 次/分)",
                suggestion="做减法删除次要花字/吐槽，避免满屏包装抢戏",
            )
        )

    dst_overlays.sort(key=lambda x: (x[0], x[1]))
    for i in range(len(dst_overlays) - 1):
        s1, e1, n1 = dst_overlays[i]
        s2, e2, n2 = dst_overlays[i + 1]
        if s2 < e1 - 0.06:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="OVERLAY_SAME_FRAME_OVERLAP",
                    message=f"成片 {s2:.2f}s 处视觉强调元素同屏重叠：{n1} 与 {n2}",
                    suggestion="错开出现时间或只保留其一（单帧除主字幕外最多保留 1 个强调元素）",
                )
            )

    # 4. Real Danmaku Spotlight crop verification
    for sp in spots_raw:
        cbox = sp.get("crop_box")
        cimg = sp.get("crop_image")
        csrc_t = sp.get("crop_src_time")
        sp_txt = str(sp.get("text") or "")[:16]
        if not cbox:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="SYNTHETIC_DANMAKU_BUBBLE",
                    message=f"弹幕聚光灯「{sp_txt}」未配置 crop_box，将退回合成文字气泡",
                    suggestion="若原直播画面自带弹幕列，优先用 `vclip inspect-frames` 量取真实弹幕坐标裁切放大",
                )
            )
        elif cimg:
            img_p = Path(str(cimg))
            if not img_p.exists():
                issues.append(
                    AuditIssue(
                        severity="ERROR",
                        code="DANMAKU_CROP_IMAGE_MISSING",
                        message=f"弹幕聚光灯「{sp_txt}」引用的截图文件不存在：{img_p}",
                    )
                )
            elif isinstance(cbox, (list, tuple)) and len(cbox) == 4:
                try:
                    from PIL import Image

                    with Image.open(img_p) as im:
                        iw, ih = im.size
                    x, y, w, h = (int(cbox[0]), int(cbox[1]), int(cbox[2]), int(cbox[3]))
                    if x < 0 or y < 0 or w <= 4 or h <= 4 or (x + w) > iw or (y + h) > ih:
                        issues.append(
                            AuditIssue(
                                severity="ERROR",
                                code="DANMAKU_CROP_OUT_OF_BOUNDS",
                                message=f"弹幕「{sp_txt}」crop_box={cbox} 超出原图尺寸 ({iw}x{ih})",
                            )
                        )
                except Exception:
                    pass
        elif csrc_t is None:
            # crop_box provided without crop_image or crop_src_time: renderer extracts at src_start, fine
            pass

    # 5. Camera & SFX / BGM restraint checks
    cam_raw = script.get("camera_cues") or []
    bw_count = sum(1 for c in cam_raw if str(c.get("effect") or "") == "bw_freeze")
    shake_count = sum(1 for c in cam_raw if str(c.get("effect") or "") == "shake")
    if bw_count > 2:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="BW_FREEZE_EXCESSIVE",
                message=f"黑白定格滤镜 (bw_freeze) 使用了 {bw_count} 次（建议全片 <= 2 次，日常短片 0~1 次）",
            )
        )
    if shake_count > 2:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="SHAKE_EXCESSIVE",
                message=f"震动运镜 (shake) 使用了 {shake_count} 次（建议全片 <= 2 次以防眩晕）",
            )
        )

    sfx_raw = list(script.get("sfx_cues") or [])
    dst_sfx: list[tuple[float, str]] = []
    noisy_sfx: list[str] = []
    for sx in sfx_raw:
        st = float(sx.get("src_time", 0.0))
        stype = str(sx.get("sfx_type") or "")
        if stype in ("crow", "alarm"):
            noisy_sfx.append(stype)
        mapped = _map_dst(sx.get("segment_id"), st, st + 0.05)
        if mapped:
            dst_sfx.append((mapped[0], stype))
    dst_sfx.sort(key=lambda x: x[0])
    for i in range(len(dst_sfx) - 1):
        dt_gap = dst_sfx[i + 1][0] - dst_sfx[i][0]
        if dt_gap < 0.12:
            issues.append(
                AuditIssue(
                    severity="WARN",
                    code="SFX_STACKED_TOO_CLOSE",
                    message=f"成片 {dst_sfx[i][0]:.2f}s 处两个音效 ({dst_sfx[i][1]} 与 {dst_sfx[i + 1][1]}) 间隔仅 {dt_gap * 1000:.0f}ms，叠响易浑浊刺耳",
                    suggestion="同一气口只保留 1 枚点睛音效，音量控制在 0.24 ~ 0.36",
                )
            )
    if noisy_sfx:
        issues.append(
            AuditIssue(
                severity="INFO",
                code="SFX_SYNTHETIC_TIMBRE_NOTICE",
                message=f"脚本使用了合成感较强的音效 ({', '.join(sorted(set(noisy_sfx)))})，请试听确认与主播语境自然贴合",
            )
        )

    dropouts_raw = script.get("bgm_dropouts") or []
    if total_dur < 90.0 and len(dropouts_raw) > 2:
        issues.append(
            AuditIssue(
                severity="WARN",
                code="BGM_DROPOUT_EXCESSIVE",
                message=f"{total_dur:.1f}s 短切片内设置了 {len(dropouts_raw)} 次 BGM 断电急刹，音乐易显卡顿",
                suggestion="1 分钟内短切片建议仅在最炸裂的结尾暴言处保留 1 次 BGM 留白",
            )
        )

    if any(i.severity == "ERROR" for i in issues):
        overall: Literal["PASS", "WARN", "ERROR"] = "ERROR"
    elif any(i.severity == "WARN" for i in issues):
        overall = "WARN"
    else:
        overall = "PASS"

    return DirectorAuditReport(
        script_path=script_path,
        video_path=video_path,
        profile=profile.profile_id,
        title=title,
        hook_mode=hook_mode,
        total_duration_sec=round(total_dur, 3),
        segment_count=len(raw_segments),
        cue_count=len(all_cues),
        overall_status=overall,
        issues=issues,
        metrics={
            "overlay_density_per_min": round(density_per_min, 2),
            "highlight_cue_ratio": round(hl_cue_count / float(max(1, len(all_cues))), 3),
            "danmaku_spotlights": len(spots_raw),
            "head_props": len(props_raw),
            "punchline_cards": len(cards_raw),
            "commentaries": len(comms_raw),
            "camera_cues": len(cam_raw),
            "sfx_cues": len(sfx_raw),
            "bgm_dropouts": len(dropouts_raw),
        },
    )


def write_director_review_markdown(
    report: DirectorAuditReport,
    out_md: str | Path,
) -> Path:
    """Write human-readable `director_review.md` for a flagship `director_script.json`."""
    icon = {"PASS": "✅ PASS", "WARN": "⚠️ WARN", "ERROR": "❌ ERROR"}
    m = report.metrics
    lines: list[str] = [
        f"# 旗舰导演脚本体检报告 (`{Path(report.video_path).name if report.video_path else report.title}`)",
        "",
        f"- **总状态**: {icon[report.overall_status]}",
        f"- **主标题**: `{report.title}`",
        f"- **主播档案**: `{report.profile}` | **开场模式**: `{report.hook_mode}`",
        f"- **成片预计时长**: `{report.total_duration_sec:.2f}s`（共 `{report.segment_count}` 段 / `{report.cue_count}` 句精校字幕）",
        f"- **包装密度指标**: `{m.get('overlay_density_per_min', 0):.2f} 次/分`（弹幕特写 `{m.get('danmaku_spotlights', 0)}` | 贴纸 `{m.get('head_props', 0)}` | 花字 `{m.get('punchline_cards', 0)}` | 吐槽 `{m.get('commentaries', 0)}` | 运镜 `{m.get('camera_cues', 0)}` | 音效 `{m.get('sfx_cues', 0)}` | BGM留白 `{m.get('bgm_dropouts', 0)}`）",
        "",
        "## 体检结果明细",
    ]
    if not report.issues:
        lines.append("- ✅ 全部通过 B 站手工精剪与去 AI 味门禁检查，可直接进入混音与渲染。")
    else:
        for iss in report.issues:
            sug = f" → *建议：{iss.suggestion}*" if iss.suggestion else ""
            lines.append(f"- `[{iss.severity}]` **{iss.code}**: {iss.message}{sug}")

    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
