"""Typer CLI entrypoint for vclip (legacy ClipPlan + flagship HQ v7 DirectorScript workflows)."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from vclip.analyze.asr import TranscriptData, transcribe_audio
from vclip.analyze.audio_energy import analyze_audio_energy
from vclip.analyze.danmaku import analyze_danmaku, parse_bilibili_xml
from vclip.analyze.digest import CombinedHeatmap, build_transcript_digest
from vclip.config import AppConfig, load_config, load_profile, resolve_project_root
from vclip.planner.audit import (
    audit_clip_plan,
    audit_director_script,
    is_director_script_payload,
    write_director_review_markdown,
    write_review_markdown,
)
from vclip.planner.llm_planner import generate_clip_plan_via_llm
from vclip.planner.schema import ClipItem, ClipPlan, HookSpec
from vclip.render.composer import render_clip
from vclip.utils.ffmpeg import (
    check_libass,
    check_nvenc,
    extract_audio_16k,
    find_ffmpeg,
    find_ffprobe,
    probe_media,
)

app = typer.Typer(help="B站虚拟主播（VUP）AI 杂谈切片流水线（含 v7 旗舰手工风管线与可分发工具链）")
console = Console()


def _resolve_work_dir(target: Path, cfg: AppConfig) -> Path:
    if target.is_dir() and (target / "transcript.json").exists():
        return target
    if target.is_file():
        return target.parent
    by_work = Path(cfg.paths.work_dir) / target.name
    if by_work.is_dir():
        return by_work
    alt_work = resolve_project_root() / cfg.paths.work_dir / target.name
    if alt_work.is_dir():
        return alt_work
    return target


def _parse_float_list(csv_text: str | None) -> list[float] | None:
    if not csv_text:
        return None
    vals = [float(x.strip()) for x in csv_text.split(",") if x.strip()]
    return vals or None


def _parse_roi_box(roi_text: str | None) -> tuple[int, int, int, int] | None:
    if not roi_text:
        return None
    parts = [int(x.strip()) for x in roi_text.split(",") if x.strip()]
    if len(parts) != 4:
        raise typer.BadParameter("--roi 必须为 'x,y,w,h' 四个整数，例如 '60,180,380,620'")
    return (parts[0], parts[1], parts[2], parts[3])


@app.command()
def check(config: Path = typer.Option(Path("config.yaml"), "--config", help="配置文件路径")) -> None:
    """检查运行环境：Python、CUDA、FunASR、人声分离模型栈、FFmpeg/NVENC/libass、手工字体与主播档案。"""
    proj_root = resolve_project_root(config_path=config if config.exists() else None)
    cfg = load_config(config)
    table = Table(title="vclip 运行环境自检（旗舰 v7 管线）")
    table.add_column("检查项", style="cyan")
    table.add_column("状态", style="bold")
    table.add_column("详情")

    table.add_row("项目根目录", "[green]OK[/green]", str(proj_root))
    table.add_row("Python", "[green]OK[/green]", sys.version.split()[0])

    try:
        import torch
        import torchaudio

        cuda_ok = torch.cuda.is_available()
        gpu_name = torch.cuda.get_device_name(0) if cuda_ok else "CPU 模式"
        table.add_row(
            "PyTorch CUDA + HDemucs",
            "[green]OK[/green]" if cuda_ok else "[yellow]WARN[/yellow]",
            f"torch {torch.__version__} / torchaudio {torchaudio.__version__} | {gpu_name}",
        )
    except Exception as exc:
        table.add_row("PyTorch CUDA + HDemucs", "[red]FAIL[/red]", str(exc))

    # Optional enhanced vocal separation extras (UVR5 BS-RoFormer + DBS + ClearVoice)
    opt_parts: list[str] = []
    try:
        import audio_separator  # noqa: F401

        opt_parts.append("UVR5(audio-separator): 已安装")
    except ImportError:
        opt_parts.append("UVR5(audio-separator): 未装(可选)")
    try:
        import onnxruntime as ort

        provs = ort.get_available_providers()
        has_cuda_ep = "CUDAExecutionProvider" in provs
        opt_parts.append(f"ONNXRuntime: {'GPU' if has_cuda_ep else 'CPU'}")
    except ImportError:
        opt_parts.append("ONNXRuntime: 未装(可选)")
    try:
        import dbs  # noqa: F401

        opt_parts.append("DBS-BSRNN-DnR: 已安装")
    except ImportError:
        opt_parts.append("DBS-BSRNN-DnR: 未装(可选)")
    try:
        import clearvoice  # noqa: F401

        opt_parts.append("ClearVoice(MossFormer2): 已安装")
    except ImportError:
        opt_parts.append("ClearVoice: 未装(可选)")
    table.add_row("增强人声分离组件", "[green]OK[/green]", " | ".join(opt_parts))

    try:
        import funasr
        import modelscope  # noqa: F401

        table.add_row("FunASR / SenseVoice", "[green]OK[/green]", f"funasr {funasr.__version__}")
    except Exception as exc:
        table.add_row("FunASR / SenseVoice", "[red]FAIL[/red]", str(exc))

    try:
        ff = find_ffmpeg(cfg)
        _ = find_ffprobe(cfg)
        nv = check_nvenc(ff)
        ass_ok = check_libass(ff)
        table.add_row("FFmpeg / FFprobe", "[green]OK[/green]", ff)
        table.add_row(
            "h264_nvenc 硬编",
            "[green]OK[/green]" if nv else "[yellow]WARN[/yellow]",
            "可用" if nv else "未检测到，将自动回退 libx264",
        )
        table.add_row(
            "libass 字幕滤镜",
            "[green]OK[/green]" if ass_ok else "[red]FAIL[/red]",
            "可用" if ass_ok else "缺少 ass 滤镜",
        )
    except Exception as exc:
        table.add_row("FFmpeg / FFprobe", "[red]FAIL[/red]", str(exc))

    try:
        from vclip.render.hq_overlays import resolve_variety_font

        fi = resolve_variety_font()
        cang_fi = resolve_variety_font("仓耳渔阳体-W05.ttf")
        font_desc = f"默认综艺字体: {fi.ass_name}"
        if cang_fi.path and "Tsanger" in cang_fi.ass_name:
            font_desc += f" | 手工圆体: {cang_fi.ass_name}"
        table.add_row("Pillow & 字幕字体栈", "[green]OK[/green]", font_desc)
    except Exception as exc:
        table.add_row("Pillow & 字幕字体栈", "[red]FAIL[/red]", str(exc))

    try:
        import fastapi

        table.add_row("Web 审核台 (FastAPI)", "[green]OK[/green]", f"fastapi {fastapi.__version__}")
    except Exception as exc:
        table.add_row("Web 审核台 (FastAPI)", "[red]FAIL[/red]", str(exc))

    profiles_dir = Path(cfg.paths.profiles_dir)
    if not profiles_dir.is_absolute() and not profiles_dir.exists():
        profiles_dir = proj_root / profiles_dir
    prof_count = len(list(profiles_dir.glob("*.yaml"))) if profiles_dir.exists() else 0
    table.add_row("主播档案 (profiles/)", "[green]OK[/green]", f"共 {prof_count} 个 YAML 档案 ({profiles_dir})")

    console.print(table)


@app.command()
def analyze(
    video: Path = typer.Argument(..., help="录播视频路径"),
    danmaku: Optional[Path] = typer.Option(None, "--danmaku", "-d", help="B站弹幕 XML 路径（默认自动匹配同名 .xml）"),
    profile: str = typer.Option("default", "--profile", "-p", help="主播档案名或 YAML 路径"),
    work_dir: Optional[Path] = typer.Option(None, "--work-dir", help="自定义工作输出目录"),
    force: bool = typer.Option(False, "--force", help="忽略缓存重新提取和转写"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """提取音频、运行 FunASR/SenseVoice 转写、弹幕与能量分析，生成 transcript_digest.md。"""
    cfg = load_config(config)
    prof, mcfg = load_profile(profile, cfg)
    vp = video.resolve()
    if not vp.exists():
        raise typer.BadParameter(f"视频不存在: {vp}")

    dm_path: Path | None = None
    if danmaku is not None:
        dm_path = danmaku.resolve()
    else:
        auto_xml = vp.with_suffix(".xml")
        if auto_xml.exists():
            dm_path = auto_xml

    wd = work_dir.resolve() if work_dir else (Path(mcfg.paths.work_dir) / vp.stem)
    wd.mkdir(parents=True, exist_ok=True)

    console.print(f"[cyan]1/4 探测媒体信息:[/cyan] {vp.name}")
    media_info = probe_media(vp, mcfg)
    (wd / "media_info.json").write_text(media_info.model_dump_json(indent=2), encoding="utf-8")

    console.print("[cyan]2/4 提取 16kHz 音频并计算音量能量...[/cyan]")
    wav_path = extract_audio_16k(vp, wd / "audio_16k.wav", mcfg, force=force)
    audio_hm = analyze_audio_energy(wav_path)

    console.print(f"[cyan]3/4 运行 FunASR + SenseVoice 中文语音识别（档案: {prof.name}）...[/cyan]")
    transcript = transcribe_audio(wav_path, media_info.duration, mcfg, prof, wd / "transcript.json", force=force)

    dm_hm = None
    if dm_path and dm_path.exists():
        console.print(f"[cyan]4/4 解析 B站弹幕 XML:[/cyan] {dm_path.name}")
        dm_events = parse_bilibili_xml(dm_path)
        dm_hm = analyze_danmaku(dm_events, media_info.duration, mcfg.danmaku.window_sec, mcfg.danmaku.hot_keywords)
    else:
        console.print("[cyan]4/4 未检测到弹幕 XML，以纯视频信号（语音+笑声+音量）生成高能摘要...[/cyan]")

    digest_md = wd / "transcript_digest.md"
    heatmap_json = wd / "heatmap.json"
    build_transcript_digest(media_info, transcript, audio_hm, dm_hm, prof, digest_md, heatmap_json)

    src_meta = {
        "video_path": str(vp),
        "danmaku_path": str(dm_path) if dm_path else None,
        "profile": prof.profile_id,
        "recording_date": dt.date.fromtimestamp(vp.stat().st_mtime).isoformat(),
    }
    (wd / "source_meta.json").write_text(json.dumps(src_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print(f"[green]分析完成！[/green] 请查看摘要：{digest_md}")


@app.command("inspect-frames")
def inspect_frames(
    video: Path = typer.Argument(..., help="录播视频路径"),
    at: Optional[str] = typer.Option(None, "--at", help="指定抽帧秒数（逗号分隔，如 '182.5,223.0,301.2'）"),
    count: int = typer.Option(4, "--count", "-n", help="未指定 --at 时均匀抽帧张数"),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="输出目录（默认 work/<录播名>/preview_frames）"),
    roi: Optional[str] = typer.Option(None, "--roi", help="额外导出局部裁切区 'x,y,w,h'（用于核验真实弹幕行无光斑）"),
    no_ruler: bool = typer.Option(False, "--no-ruler", help="不叠加像素与 MarginV 坐标标尺网格"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """抽取原画帧与像素坐标尺参考图（用于测量 MarginV、面部锚点及真实弹幕裁切框）。"""
    from vclip.utils.inspector import inspect_video_frames

    cfg = load_config(config)
    vp = video.resolve()
    if not vp.exists():
        raise typer.BadParameter(f"视频不存在: {vp}")
    od = out_dir.resolve() if out_dir else (Path(cfg.paths.work_dir) / vp.stem / "preview_frames")
    ts_list = _parse_float_list(at)
    roi_box = _parse_roi_box(roi)

    manifest = inspect_video_frames(
        vp,
        od,
        timestamps=ts_list,
        count=count,
        with_ruler=not no_ruler,
        crop_roi=roi_box,
        cfg=cfg,
    )
    console.print(
        f"[green]已导出 {len(manifest['frames'])} 组探帧与坐标标尺图[/green] ({manifest['width']}x{manifest['height']}) -> {od}"
    )


@app.command()
def plan(
    work: Path = typer.Argument(..., help="工作目录或视频 stem（如 work/录播名）"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="覆盖主播档案"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """使用兼容 OpenAI 的大模型 API 执行自动初筛生成 clip_plan.json。"""
    cfg = load_config(config)
    wd = _resolve_work_dir(work, cfg)
    meta = json.loads((wd / "source_meta.json").read_text(encoding="utf-8"))
    prof_name = profile or meta.get("profile") or "default"
    prof, mcfg = load_profile(prof_name, cfg)
    transcript = TranscriptData.load(wd / "transcript.json")
    media_info = probe_media(meta["video_path"], mcfg)

    clip_plan = generate_clip_plan_via_llm(
        wd, meta["video_path"], meta.get("danmaku_path"), transcript, media_info, mcfg, prof
    )
    console.print(f"[green]已生成切片方案与审核单：[/green] {wd / 'clip_plan.json'} ({len(clip_plan.clips)} 条)")


@app.command()
def audit(
    target_json: Path = typer.Argument(..., help="director_script.json、clip_plan.json 路径或工作目录"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="主播档案"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """自动识别并体检 director_script.json（反AI味/边界/弹幕裁切/音效堆叠）或 clip_plan.json。"""
    cfg = load_config(config)
    if target_json.is_dir():
        ds_candidates = sorted(target_json.glob("director_script*.json"))
        p_path = ds_candidates[-1] if ds_candidates else (target_json / "clip_plan.json")
    else:
        p_path = target_json

    if not p_path.exists():
        raise typer.BadParameter(f"找不到待体检 JSON 文件: {p_path}")

    wd = p_path.parent
    raw_data = json.loads(p_path.read_text(encoding="utf-8"))

    if is_director_script_payload(raw_data):
        prof_name = profile or str(raw_data.get("profile") or "default")
        prof, mcfg = load_profile(prof_name, cfg)
        vpath = str(raw_data.get("video_path") or "")
        mi = probe_media(vpath, mcfg) if vpath and Path(vpath).exists() else None
        rep = audit_director_script(raw_data, mcfg, prof, script_path=str(p_path), media_info=mi)
        rep.save(wd / "director_audit_report.json")
        review_md = write_director_review_markdown(rep, wd / "director_review.md")
        console.print(
            f"[bold]旗舰导演脚本体检结果: {rep.overall_status}[/bold] ({len(rep.issues)} 项提示) | 报告: {review_md}"
        )
        for iss in rep.issues:
            console.print(f"  - [{iss.severity}] {iss.code}: {iss.message}")
        return

    cplan = ClipPlan.load(p_path)
    prof, mcfg = load_profile(profile or cplan.profile or "default", cfg)
    tx_path = Path(cplan.transcript_path) if cplan.transcript_path else wd / "transcript.json"
    transcript = TranscriptData.load(tx_path)
    media_info = probe_media(cplan.video_path, mcfg)

    report = audit_clip_plan(cplan, transcript, media_info, mcfg, prof)
    report.save(wd / "audit_report.json")
    review_md = write_review_markdown(cplan, report, wd / "clip_review.md")
    console.print(f"[bold]审核结果: {report.overall_status}[/bold] | 审核单: {review_md}")


@app.command()
def vocals(
    source: Path = typer.Argument(..., help="director_script.json 路径或原视频路径"),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="音频工作目录（默认 work/<录播名>/audio_hq）"),
    mode: str = typer.Option(
        "auto",
        "--mode",
        "-m",
        help="分离模式：auto | uvr5_roformer (UVR5 BS-RoFormer 防吞高音推荐) | selective_v7 | full_3stage | hdemucs",
    ),
    force: bool = typer.Option(False, "--force", help="强制重新运行分离"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """运行 AI 人声分离与广播级润色（支持 UVR5 BS-RoFormer 与逐句防吞字核验）。"""
    from vclip.audio.separator import (
        polish_vocals,
        separate_speech_hq,
        separate_speech_selective,
        separate_speech_uvr5,
        separate_vocals,
    )

    cfg = load_config(config)
    sp = source.resolve()
    script_data: dict | None = None
    if sp.suffix.lower() == ".json":
        script_data = json.loads(sp.read_text(encoding="utf-8"))
        vp = Path(script_data["video_path"]).resolve()
        default_od = sp.parent / "audio_hq"
    else:
        vp = sp
        default_od = Path(cfg.paths.work_dir) / vp.stem / "audio_hq"

    if not vp.exists():
        raise typer.BadParameter(f"视频文件不存在: {vp}")
    od = out_dir.resolve() if out_dir else default_od
    od.mkdir(parents=True, exist_ok=True)

    chosen_mode = mode.lower().strip()
    if chosen_mode == "auto":
        chosen_mode = "uvr5_roformer" if script_data is not None else "hdemucs"

    console.print(f"[cyan]开始人声分离[/cyan] 模式={chosen_mode} | 视频={vp.name}")
    if chosen_mode == "uvr5_roformer":
        clean_wav, rep = separate_speech_uvr5(
            vp, od, director_script=script_data, force=force
        )
        console.print(
            f"[green]UVR5 人声分离完成：[/green] {clean_wav} "
            f"(区间 {rep.slice_start_s:.1f}s~{rep.slice_end_s:.1f}s | Stage1 高音防吞回补 {rep.auto_restored_count} 句)"
        )
        for n in rep.notes:
            console.print(f"  [yellow]提示:[/yellow] {n}")
    elif chosen_mode == "hdemucs":
        raw_wav = separate_vocals(vp, od, force=force)
        clean_wav = polish_vocals(raw_wav, od / "vocals_clean.wav", force=force)
        console.print(f"[green]HDemucs + 广播润色完成：[/green] {clean_wav}")
    elif chosen_mode == "full_3stage":
        clean_wav = separate_speech_hq(vp, od, force=force)
        console.print(f"[green]全片三级说话声分离完成：[/green] {clean_wav}")
    elif chosen_mode == "selective_v7":
        clean_wav, rep = separate_speech_selective(
            vp, od, director_script=script_data, force=force
        )
        console.print(
            f"[green]v7 防吞字人声分离完成：[/green] {clean_wav} "
            f"(区间 {rep.slice_start_s:.1f}s~{rep.slice_end_s:.1f}s | 自动高音回补 {rep.auto_restored_count} 句)"
        )
        for n in rep.notes:
            console.print(f"  [yellow]提示:[/yellow] {n}")
    else:
        raise typer.BadParameter(f"未知分离模式: {mode}")


@app.command()
def mix(
    script_json: Path = typer.Argument(..., help="director_script.json 路径"),
    vocals_wav: Optional[Path] = typer.Option(None, "--vocals", "-v", help="指定纯净人声 WAV（默认自动匹配 audio_hq 下最新文件）"),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="混音输出目录（默认 work/<录播名>/audio_hq_mix）"),
    target_lufs: float = typer.Option(-15.5, "--lufs", help="目标综合响度 LUFS"),
) -> None:
    """基于 director_script.json 执行零漂移人声精剪、SFX 卡点、BGM 闪避/断电与 -15.5 LUFS 母带混音。"""
    from vclip.audio.mixer import produce_master_mix

    sp = script_json.resolve()
    if not sp.exists():
        raise typer.BadParameter(f"找不到导演脚本: {sp}")

    audio_base = sp.parent / "audio_hq"
    if vocals_wav is not None:
        vw = vocals_wav.resolve()
    else:
        candidates = [
            audio_base / "vocals_uvr5_clean.wav",
            audio_base / "vocals_v7_clean.wav",
            audio_base / "vocals_hq_clean.wav",
            audio_base / "vocals_clean.wav",
        ]
        vw = next((c for c in candidates if c.exists()), candidates[0])

    if not vw.exists():
        raise typer.BadParameter(f"未找到纯净人声轨 {vw}，请先运行 `vclip vocals`")

    od = out_dir.resolve() if out_dir else (sp.parent / "audio_hq_mix")
    rep = produce_master_mix(sp, vw, od, target_lufs=target_lufs)
    console.print(
        f"[green]母带混音完成！[/green] 时长={rep.expected_duration_sec:.3f}s | "
        f"响度={rep.master_mix.get('integrated_lufs')} LUFS | "
        f"真峰值={rep.master_mix.get('true_peak_dbtp')} dBTP | "
        f"同步误差={rep.sync_delta_ms:.3f} ms -> {od}"
    )


def _generate_covers_for_director_script(
    script: dict,
    out_hq_dir: Path,
    cfg: AppConfig,
    prof_name: str,
) -> list[str]:
    """Generate candidate sharp frames, quick 16:9 cover, and `vtuber_art_brief.md` from director_script."""
    from vclip.render.cover import probe_candidate_frames, render_quick_cover, write_vtuber_art_brief
    from vclip.render.hq_overlays import resolve_variety_font

    prof, mcfg = load_profile(prof_name or "default", cfg)
    segs = script.get("segments") or []
    s_min = float(segs[0]["start"]) if segs else 0.0
    s_max = float(segs[-1]["end"]) if segs else 60.0
    hook_raw = script.get("hook")
    hook_spec = (
        HookSpec(start=float(hook_raw["start"]), end=float(hook_raw["end"]), label=str(hook_raw.get("badge_text") or "高能预告"))
        if isinstance(hook_raw, dict) and float(hook_raw.get("end", 0)) > float(hook_raw.get("start", 0))
        else None
    )
    pseudo_clip = ClipItem(
        index=1,
        title=str(script.get("title") or "高能切片"),
        start=s_min,
        end=s_max,
        hook=hook_spec,
        cover_text=str(script.get("cover_text") or ""),
        cover_subtext=str(script.get("cover_subtext") or ""),
        summary=str(script.get("summary") or ""),
    )

    covers_dir = out_hq_dir / "covers"
    frames = probe_candidate_frames(script["video_path"], pseudo_clip, None, covers_dir, mcfg)
    generated = [str(f) for f in frames]
    if frames and mcfg.cover.quick_cover_enabled:
        fi = resolve_variety_font(script.get("font_file") or prof.subtitle.font_file or mcfg.style.font_file)
        qc = render_quick_cover(
            frames[0],
            pseudo_clip.cover_text or pseudo_clip.title[:12],
            pseudo_clip.cover_subtext,
            mcfg,
            covers_dir / "quick_cover_16x9.png",
            font_path=fi.path,
        )
        generated.append(str(qc))
    if mcfg.cover.vtuber_art_brief_enabled:
        brief = write_vtuber_art_brief(pseudo_clip, prof, frames, covers_dir / "vtuber_art_brief.md")
        generated.append(str(brief))
    return generated


@app.command("hq-render")
def hq_render(
    script_json: Path = typer.Argument(..., help="director_script.json 路径"),
    audio_dir: Optional[Path] = typer.Option(None, "--audio-dir", "-a", help="包含 master_mix.wav 的混音目录"),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="成品输出目录（默认 output/<录播名>/HQ_v3_调研对齐成品）"),
    recomposite_only: bool = typer.Option(False, "--recomposite-only", help="复用已有 1080p 纯净底片秒级重合成花字/字幕/运镜"),
    skip_covers: bool = typer.Option(
        True,
        "--skip-covers/--with-covers",
        help="默认跳过封面探帧与生成（用户单独做封面）；如需生成加 --with-covers",
    ),
    qa_frames: bool = typer.Option(
        False,
        "--qa-frames/--no-qa-frames",
        help="可选：从成片抽取关键核验帧（默认关闭以加快出片，排查问题时开启）",
    ),
    profile: Optional[Path] = typer.Option(None, "--profile", "-p", help="覆盖主播档案 YAML 路径"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """渲染旗舰 1080p@30fps B站成片、剪映 11.9.3 双轨分轨素材包与投稿元数据（默认跳过封面与抽帧以极速出片）。"""
    from vclip.render.hq_renderer import recomposite_hq_only, render_hq_deliverable
    from vclip.utils.inspector import extract_hq_qa_frames

    cfg = load_config(config)
    sp = script_json.resolve()
    if not sp.exists():
        raise typer.BadParameter(f"找不到导演脚本: {sp}")
    script = json.loads(sp.read_text(encoding="utf-8"))
    vp = Path(script["video_path"]).resolve()

    if audio_dir is not None:
        ad = audio_dir.resolve()
    else:
        ad_candidates = [sp.parent / "audio_hq_mix", sp.parent / "audio_hq"]
        ad = next((c for c in ad_candidates if (c / "master_mix.wav").exists()), ad_candidates[0])

    od = out_dir.resolve() if out_dir else (Path(cfg.paths.output_dir) / vp.stem / "HQ_v3_调研对齐成品")
    cfg_arg = config if config.exists() else None

    if recomposite_only:
        res = recomposite_hq_only(
            sp, ad, od, profile_path=profile, config_path=cfg_arg
        )
        console.print(f"[green]快速重合成完成：[/green] {res['final_mp4']}")
    else:
        res = render_hq_deliverable(
            sp, ad, od, profile_path=profile, config_path=cfg_arg
        )
        console.print(f"[green]旗舰成片与剪映 11.9.3 工程包渲染完成：[/green] {res['final_mp4']}")
        if not skip_covers:
            prof_name = str(profile) if profile else str(script.get("profile") or "default")
            covs = _generate_covers_for_director_script(script, od, cfg, prof_name)
            console.print(f"  [cyan]封面与 vtuber-art 需求单已生成 ({len(covs)} 项):[/cyan] {od / 'covers'}")

    if qa_frames:
        qa_dir = sp.parent / "qa_frames"
        extracted = extract_hq_qa_frames(res["final_mp4"], script, qa_dir, cfg=cfg)
        console.print(f"  [cyan]已自动抽取 {len(extracted)} 张成片核验关键帧:[/cyan] {qa_dir}")


@app.command("hq-pipeline")
def hq_pipeline(
    script_json: Path = typer.Argument(..., help="编写好的 director_script.json 路径"),
    vocal_mode: str = typer.Option(
        "auto",
        "--vocal-mode",
        help="auto | uvr5_roformer | selective_v7 | hdemucs | full_3stage",
    ),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="成品输出目录"),
    force_vocals: bool = typer.Option(False, "--force-vocals", help="强制重跑人声分离"),
    skip_covers: bool = typer.Option(True, "--skip-covers/--with-covers", help="默认跳过封面生成（用户单独做封面）"),
    qa_frames: bool = typer.Option(False, "--qa-frames/--no-qa-frames", help="默认关闭产后抽帧以加快出片，排查问题时加 --qa-frames"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """旗舰一键合成流水线：audit -> vocals -> mix -> hq-render（默认极速直出）。"""
    sp = script_json.resolve()
    audit(target_json=sp, profile=None, config=config)
    vocals(source=sp, out_dir=sp.parent / "audio_hq", mode=vocal_mode, force=force_vocals, config=config)
    mix_dir = sp.parent / "audio_hq_mix"
    mix(script_json=sp, vocals_wav=None, out_dir=mix_dir, target_lufs=-15.5)
    hq_render(
        script_json=sp,
        audio_dir=mix_dir,
        out_dir=out_dir,
        recomposite_only=False,
        skip_covers=skip_covers,
        qa_frames=qa_frames,
        profile=None,
        config=config,
    )


@app.command("export-dist")
def export_dist(
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="导出目录（默认 dist/vtuber-clip-kit）"),
    no_zip: bool = typer.Option(False, "--no-zip", help="不生成 .zip 压缩包"),
    include_custom_profiles: bool = typer.Option(False, "--include-custom-profiles", help="包含非模板主播个人档案"),
    include_audio_assets: bool = typer.Option(False, "--include-audio-assets", help="包含预合成的 WAV 音频文件（默认首次运行自动合成以保持轻量）"),
    include_research_data: bool = typer.Option(False, "--include-research-data", help="包含百兆级调研抽帧图集"),
) -> None:
    """导出可分发、脱敏轻量的项目源码 + Skill 压缩包（自动剔除个人录播、缓存与大体积产物）。"""
    from vclip.dist import export_clean_distribution

    res = export_clean_distribution(
        out_dir=out_dir,
        make_zip=not no_zip,
        include_custom_profiles=include_custom_profiles,
        include_audio_assets=include_audio_assets,
        include_research_data=include_research_data,
    )
    console.print(f"[green]纯净分发包导出成功！[/green] 共打包 {res['copied_files']} 个文件 -> {res['bundle_dir']}")
    if res.get("zip_path"):
        kb = res["zip_size_bytes"] / 1024.0
        console.print(f"  [cyan]分发压缩包:[/cyan] {res['zip_path']} ({kb:.1f} KB)")


@app.command()
def ui(
    work: Path = typer.Argument(..., help="工作目录或视频 stem"),
    port: Optional[int] = typer.Option(None, "--port", help="监听端口"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """启动本地轻量 Web 审核台，支持拖动试看原录播、微调边界与一键触发渲染。"""
    import uvicorn
    from vclip.ui.server import create_app

    cfg = load_config(config)
    wd = _resolve_work_dir(work, cfg)
    fastapi_app = create_app(wd, cfg)
    listen_port = port or cfg.ui.port
    console.print(f"[green]Web 审核台已启动：[/green] http://{cfg.ui.host}:{listen_port}")
    uvicorn.run(fastapi_app, host=cfg.ui.host, port=listen_port, log_level="warning")


@app.command()
def render(
    plan_json: Path = typer.Argument(..., help="clip_plan.json 路径或工作目录"),
    mode: Optional[str] = typer.Option(None, "--mode", "-m", help="both | final | jianying"),
    clip_index: Optional[int] = typer.Option(None, "--clip", help="只渲染指定序号的切片"),
    bgm: Optional[str] = typer.Option(None, "--bgm", help="覆盖 BGM 路径或填 auto"),
    skip_audit: bool = typer.Option(False, "--skip-audit", help="跳过渲染前自动体检警告"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """基于轻量 clip_plan.json 渲染基础速切视频、剪映双轨字幕与封面包。"""
    cfg = load_config(config)
    p_path = plan_json / "clip_plan.json" if plan_json.is_dir() else plan_json
    wd = p_path.parent
    cplan = ClipPlan.load(p_path)
    prof, mcfg = load_profile(cplan.profile or "default", cfg)
    tx_path = Path(cplan.transcript_path) if cplan.transcript_path else wd / "transcript.json"
    transcript = TranscriptData.load(tx_path)
    media_info = probe_media(cplan.video_path, mcfg)
    dm_events = parse_bilibili_xml(cplan.danmaku_path) if cplan.danmaku_path else []
    hm_path = wd / "heatmap.json"
    heatmap = (
        CombinedHeatmap.model_validate_json(hm_path.read_text(encoding="utf-8"))
        if hm_path.exists()
        else None
    )

    if not skip_audit:
        report = audit_clip_plan(cplan, transcript, media_info, mcfg, prof)
        report.save(wd / "audit_report.json")
        write_review_markdown(cplan, report, wd / "clip_review.md")
        if report.overall_status == "ERROR":
            console.print("[yellow]提示：审核发现 ERROR 级别问题（如禁切词或越界），详情见 clip_review.md。[/yellow]")

    use_mode = mode or mcfg.render.mode
    out_root = Path(mcfg.paths.output_dir) / Path(cplan.video_path).stem
    targets = [
        c
        for c in cplan.clips
        if (clip_index is not None and c.index == clip_index) or (clip_index is None and c.enabled)
    ]
    if not targets:
        console.print("[yellow]没有需要渲染的切片。[/yellow]")
        return

    for c in targets:
        console.print(f"[cyan]正在渲染 #{c.index}:[/cyan] {c.title} (模式: {use_mode})")
        arts = render_clip(
            cplan, c, transcript, dm_events, heatmap, media_info, mcfg, prof, out_root, mode=use_mode, explicit_bgm=bgm
        )
        console.print(f"  [green]完成[/green] -> {arts.get('meta', out_root).parent}")


@app.command()
def run(
    video: Path = typer.Argument(..., help="录播视频路径"),
    danmaku: Optional[Path] = typer.Option(None, "--danmaku", "-d"),
    profile: str = typer.Option("default", "--profile", "-p"),
    mode: Optional[str] = typer.Option(None, "--mode", "-m"),
    config: Path = typer.Option(Path("config.yaml"), "--config"),
) -> None:
    """无人值守 API 速切流水线：analyze -> plan -> audit -> render。"""
    analyze(video=video, danmaku=danmaku, profile=profile, work_dir=None, force=False, config=config)
    cfg = load_config(config)
    wd = Path(cfg.paths.work_dir) / video.resolve().stem
    plan(work=wd, profile=profile, config=config)
    render(plan_json=wd / "clip_plan.json", mode=mode, clip_index=None, bgm=None, skip_audit=False, config=config)
