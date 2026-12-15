"""FastAPI local Web review UI server (`vclip ui`) with HTTP 206 Range streaming."""

from __future__ import annotations

import json
import mimetypes
import threading
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from vclip.analyze.asr import TranscriptData
from vclip.analyze.danmaku import DanmakuEvent, parse_bilibili_xml
from vclip.analyze.digest import CombinedHeatmap
from vclip.config import AppConfig, load_profile
from vclip.planner.audit import audit_clip_plan, write_review_markdown
from vclip.planner.schema import ClipPlan
from vclip.render.composer import render_clip
from vclip.utils.ffmpeg import probe_media

_HTML_PATH = Path(__file__).with_name("index.html")


class RenderRequest(BaseModel):
    mode: Literal["both", "final", "jianying"] = "both"


def _iter_file_range(video_path: Path, start: int, length: int):
    with open(video_path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            chunk = f.read(min(256 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def create_app(work_dir: Path, cfg: AppConfig) -> FastAPI:
    wd = Path(work_dir).resolve()
    plan_path = wd / "clip_plan.json"
    transcript_path = wd / "transcript.json"
    heatmap_path = wd / "heatmap.json"

    if not transcript_path.exists():
        raise FileNotFoundError(f"Missing transcript.json in {wd}")

    transcript = TranscriptData.load(transcript_path)
    heatmap = (
        CombinedHeatmap.model_validate_json(heatmap_path.read_text(encoding="utf-8"))
        if heatmap_path.exists()
        else None
    )

    if plan_path.exists():
        initial_plan = ClipPlan.load(plan_path)
    else:
        raise FileNotFoundError(f"Missing clip_plan.json in {wd}")

    media_info = probe_media(initial_plan.video_path, cfg)
    profile, merged_cfg = load_profile(initial_plan.profile or "default", cfg)

    render_lock = threading.Lock()
    render_state: dict = {
        "running": False,
        "done": 0,
        "total": 0,
        "current_title": "",
        "error": "",
        "outputs": [],
    }

    app = FastAPI(title="vclip 切片审核台")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _HTML_PATH.read_text(encoding="utf-8")

    @app.get("/api/state")
    def get_state() -> dict:
        plan = ClipPlan.load(plan_path)
        prof, mcfg = load_profile(plan.profile or "default", cfg)
        report = audit_clip_plan(plan, transcript, media_info, mcfg, prof)
        return {
            "plan": plan.model_dump(),
            "audit_report": report.model_dump(),
            "heatmap": heatmap.model_dump() if heatmap else {"highlights": []},
            "media_info": media_info.model_dump(),
            "profile": prof.model_dump(),
            "work_dir": str(wd),
        }

    @app.get("/api/transcript")
    def get_transcript(start: float = 0.0, end: float = 999999.0) -> dict:
        items = [
            {"id": u.id, "start": u.start, "end": u.end, "text": u.text, "speaker": u.speaker}
            for u in transcript.utterances
            if u.end >= start and u.start <= end
        ]
        return {"utterances": items}

    @app.get("/api/video")
    def stream_video(request: Request) -> Response:
        plan = ClipPlan.load(plan_path)
        video_path = Path(plan.video_path)
        if not video_path.exists():
            raise HTTPException(status_code=404, detail="Source video not found")

        file_size = video_path.stat().st_size
        mime, _ = mimetypes.guess_type(str(video_path))
        media_type = mime or "video/mp4"
        range_header = request.headers.get("range")

        if not range_header:
            def _iter_full():
                with open(video_path, "rb") as f:
                    while chunk := f.read(1024 * 1024):
                        yield chunk

            return StreamingResponse(
                _iter_full(),
                media_type=media_type,
                headers={"Accept-Ranges": "bytes", "Content-Length": str(file_size)},
            )

        try:
            unit, rng = range_header.strip().split("=", 1)
            if unit != "bytes":
                raise ValueError
            s_str, e_str = rng.split("-", 1)
            start = int(s_str) if s_str else 0
            end = int(e_str) if e_str else min(file_size - 1, start + 4 * 1024 * 1024 - 1)
            end = min(end, file_size - 1)
            if start < 0 or start > end:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=416, detail="Invalid Range header")

        length = end - start + 1
        return StreamingResponse(
            _iter_file_range(video_path, start, length),
            status_code=206,
            media_type=media_type,
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
            },
        )

    @app.post("/api/plan")
    def save_plan(updated: ClipPlan) -> dict:
        updated.save(plan_path)
        prof, mcfg = load_profile(updated.profile or "default", cfg)
        report = audit_clip_plan(updated, transcript, media_info, mcfg, prof)
        report.save(wd / "audit_report.json")
        write_review_markdown(updated, report, wd / "clip_review.md")
        return {
            "ok": True,
            "plan": updated.model_dump(),
            "audit_report": report.model_dump(),
        }

    @app.post("/api/render")
    def start_render(req: RenderRequest) -> dict:
        with render_lock:
            if render_state["running"]:
                return {"started": False, "message": "已有渲染任务正在运行"}
            plan = ClipPlan.load(plan_path)
            enabled_clips = [c for c in plan.clips if c.enabled]
            if not enabled_clips:
                raise HTTPException(status_code=400, detail="没有已启用的切片")
            render_state.update(
                {
                    "running": True,
                    "done": 0,
                    "total": len(enabled_clips),
                    "current_title": "",
                    "error": "",
                    "outputs": [],
                }
            )

        def _worker() -> None:
            try:
                cur_plan = ClipPlan.load(plan_path)
                prof, mcfg = load_profile(cur_plan.profile or "default", cfg)
                dm_events: list[DanmakuEvent] = (
                    parse_bilibili_xml(cur_plan.danmaku_path) if cur_plan.danmaku_path else []
                )
                out_root = Path(mcfg.paths.output_dir) / Path(cur_plan.video_path).stem
                for idx, clip in enumerate([c for c in cur_plan.clips if c.enabled], 1):
                    with render_lock:
                        render_state["current_title"] = f"#{clip.index} {clip.title}"
                    res = render_clip(
                        cur_plan,
                        clip,
                        transcript,
                        dm_events,
                        heatmap,
                        media_info,
                        mcfg,
                        prof,
                        out_root,
                        mode=req.mode,
                    )
                    with render_lock:
                        render_state["done"] = idx
                        render_state["outputs"].append(
                            {k: str(v) for k, v in res.items()}
                        )
            except Exception as exc:
                with render_lock:
                    render_state["error"] = str(exc)
            finally:
                with render_lock:
                    render_state["running"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True}

    @app.get("/api/render/status")
    def get_render_status() -> dict:
        with render_lock:
            return dict(render_state)

    return app
