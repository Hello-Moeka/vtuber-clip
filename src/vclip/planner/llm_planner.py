"""Optional two-stage OpenAI-compatible LLM auto-planner for unattended `vclip plan`."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from vclip.analyze.asr import TranscriptData
from vclip.config import AppConfig, VtuberProfile
from vclip.planner.audit import audit_clip_plan, write_review_markdown
from vclip.planner.prompt import STAGE1_SYSTEM_PROMPT, STAGE2_BOUNDARY_PROMPT
from vclip.planner.schema import ClipItem, ClipPlan
from vclip.utils.ffmpeg import MediaInfo


def _extract_json_block(text: str) -> dict:
    cleaned = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    else:
        first = cleaned.find("{")
        last = cleaned.rfind("}")
        if first != -1 and last != -1 and last > first:
            cleaned = cleaned[first : last + 1]
    return json.loads(cleaned)


def _split_digest(digest_text: str, max_chars: int = 24000) -> list[str]:
    if len(digest_text) <= max_chars:
        return [digest_text]
    sections = digest_text.split("\n### [")
    header = sections[0]
    chunks: list[str] = []
    cur = header
    for sec in sections[1:]:
        piece = "\n### [" + sec
        if len(cur) + len(piece) > max_chars and len(cur) > len(header):
            chunks.append(cur)
            cur = header + "\n（接上文续段）\n" + piece
        else:
            cur += piece
    if cur:
        chunks.append(cur)
    return chunks


def generate_clip_plan_via_llm(
    work_dir: str | Path,
    video_path: str | Path,
    danmaku_path: str | Path | None,
    transcript: TranscriptData,
    media_info: MediaInfo,
    cfg: AppConfig,
    profile: VtuberProfile,
) -> ClipPlan:
    """Run Stage 1 highlight selection + Stage 2 boundary review via OpenAI-compatible API."""
    api_key = os.environ.get(cfg.llm.api_key_env, "").strip()
    if not api_key:
        raise RuntimeError(
            f"未检测到环境变量 `{cfg.llm.api_key_env}`。\n"
            "你可以选择：\n"
            f"  1) 设置 `$env:{cfg.llm.api_key_env}='你的API_Key'` 后再运行 `vclip plan` / `vclip run`；\n"
            f"  2) 或者直接让 AI 助手阅读 `{Path(work_dir) / 'transcript_digest.md'}` 生成 `clip_plan.json`。"
        )

    from openai import OpenAI

    wd = Path(work_dir)
    digest_path = wd / "transcript_digest.md"
    if not digest_path.exists():
        raise FileNotFoundError(f"未找到 {digest_path}，请先运行 `vclip analyze`。")

    digest_text = digest_path.read_text(encoding="utf-8")
    client = OpenAI(api_key=api_key, base_url=cfg.llm.base_url)

    profile_note = (
        f"主播名：{profile.name}，粉丝称呼：{profile.fan_name}。"
        + (f" 禁切词（绝对避开）：{', '.join(profile.forbidden_keywords)}。" if profile.forbidden_keywords else "")
        + f" 目标切片数量上限：{cfg.llm.max_clips} 条。"
    )

    raw_clips: list[dict] = []
    chunks = _split_digest(digest_text)
    for idx, chunk in enumerate(chunks, 1):
        resp = client.chat.completions.create(
            model=cfg.llm.model,
            temperature=cfg.llm.temperature,
            messages=[
                {"role": "system", "content": STAGE1_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"{profile_note}\n（分段 {idx}/{len(chunks)}）\n\n{chunk}",
                },
            ],
        )
        content = resp.choices[0].message.content or "{}"
        parsed = _extract_json_block(content)
        raw_clips.extend(parsed.get("clips") or [])

    # Stage 2: boundary review per candidate clip
    validated_clips: list[ClipItem] = []
    for seq, rc in enumerate(raw_clips[: cfg.llm.max_clips], 1):
        rc["index"] = seq
        try:
            clip = ClipItem.model_validate(rc)
        except Exception:
            continue

        nearby = [
            f"[{u.start:.2f} -> {u.end:.2f}] {u.text}"
            for u in transcript.utterances
            if u.end >= clip.start - 15.0 and u.start <= clip.end + 15.0
        ]
        if nearby:
            review_input = (
                f"当前候选：{clip.title}\n"
                f"当前 start={clip.start:.2f}, end={clip.end:.2f}\n"
                f"附近逐句时间戳：\n" + "\n".join(nearby)
            )
            try:
                rev_resp = client.chat.completions.create(
                    model=cfg.llm.model,
                    temperature=0.2,
                    messages=[
                        {"role": "system", "content": STAGE2_BOUNDARY_PROMPT},
                        {"role": "user", "content": review_input},
                    ],
                )
                rev_json = _extract_json_block(rev_resp.choices[0].message.content or "{}")
                new_s = float(rev_json.get("start", clip.start))
                new_e = float(rev_json.get("end", clip.end))
                if 0 <= new_s < new_e <= (media_info.duration or new_e):
                    clip.start = round(new_s, 2)
                    clip.end = round(new_e, 2)
                if rev_json.get("boundary_notes"):
                    clip.boundary_notes = str(rev_json["boundary_notes"])
            except Exception:
                pass

        validated_clips.append(clip)

    plan = ClipPlan(
        video_path=str(Path(video_path).resolve()),
        danmaku_path=str(Path(danmaku_path).resolve()) if danmaku_path else None,
        transcript_path=str((wd / "transcript.json").resolve()),
        profile=profile.profile_id,
        clips=validated_clips,
    )
    plan_path = wd / "clip_plan.json"
    plan.save(plan_path)

    report = audit_clip_plan(plan, transcript, media_info, cfg, profile)
    report.save(wd / "audit_report.json")
    write_review_markdown(plan, report, wd / "clip_review.md")
    return plan
