"""End-to-end and unit tests for vclip pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import Request
from PIL import Image

from vclip.analyze.asr import EmotionEvent, TranscriptData, Utterance, WordStamp
from vclip.analyze.audio_energy import AudioHeatmap
from vclip.analyze.danmaku import analyze_danmaku, parse_bilibili_xml
from vclip.analyze.digest import CombinedHeatmap, build_transcript_digest
from vclip.config import AppConfig, FramingConfig, VtuberProfile, load_config, load_profile
from vclip.planner.audit import audit_clip_plan, write_review_markdown
from vclip.planner.schema import (
    BgmDropout,
    ClipItem,
    ClipPlan,
    CommentaryItem,
    EmphasisItem,
    HookSpec,
    KeepSegment,
    ZoomEvent,
)
from vclip.render.ass_builder import build_ass_file
from vclip.render.composer import render_clip
from vclip.render.jumpcut import TimelineMapper
from vclip.render.srt_builder import build_main_cues, build_track2_cues, write_srt
from vclip.ui.server import create_app
from vclip.utils.ffmpeg import find_ffmpeg, probe_media, run_ffmpeg


def _make_utterance(uid: int, start: float, end: float, text: str) -> Utterance:
    chars = list(text)
    step = (end - start) / max(1, len(chars))
    words = [
        WordStamp(
            word=ch,
            start=round(start + i * step, 3),
            end=round(start + (i + 1) * step, 3),
        )
        for i, ch in enumerate(chars)
    ]
    return Utterance(id=uid, start=start, end=end, text=text, words=words)


def test_parse_danmaku_xml_including_truncated(tmp_path: Path) -> None:
    xml_file = tmp_path / "live.xml"
    # Intentionally truncated closing </i to simulate live crash XML
    xml_file.write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<d p="12.5,1,25,16777215,1700000000,0,abc,1">哈哈哈哈</d>'
        '<d p="13.0,1,25,16777215,1700000001,0,def,2">草</d>'
        '<d p="13.4,1,25,16777215,1700000002,0,ghi,3">笑死我了</d>'
        '<d p="14.1,1,25,16777215,1700000003,0,jkl,4">666</d>'
        '<d p="90.0,1,25,16777215,1700000080,0,mno,5">路过</d>',
        encoding="utf-8",
    )
    events = parse_bilibili_xml(xml_file)
    assert len(events) == 5
    hm = analyze_danmaku(events, duration=120.0, window_sec=15.0, hot_keywords=["哈哈", "草", "笑死", "666"])
    assert hm.total_events == 5
    assert len(hm.peaks) >= 1
    assert hm.peaks[0].start <= 15.0


def test_timeline_mapper_hook_and_jumpcut() -> None:
    cfg = AppConfig().jumpcut
    tx = TranscriptData(
        duration=20.0,
        utterances=[
            _make_utterance(1, 1.0, 3.0, "今天聊个好玩的事"),
            # 3.0 -> 6.0 is 3.0s silence (> 0.85s), should be cut
            _make_utterance(2, 6.0, 8.5, "结果直接原地爆典了"),
        ],
    )
    clip = ClipItem(
        index=1,
        title="测试切片",
        start=0.5,
        end=9.5,
        hook=HookSpec(start=6.0, end=8.0, label="高能预告"),
        enable_jumpcut=True,
    )
    tl = TimelineMapper.build_timeline(clip, tx, cfg)
    assert tl.hook_duration() == pytest.approx(2.0, abs=0.05)
    assert len(tl.segments) == 3  # hook + 2 speech segments
    assert tl.total_duration < 8.0  # significantly shorter than raw 2s + 9s

    mapped = tl.map_span(6.2, 7.8, include_hook=False)
    assert len(mapped) == 1
    assert mapped[0][0] >= 2.0  # placed after hook


def test_audit_detects_mid_sentence_and_forbidden_keyword(tmp_path: Path) -> None:
    cfg = AppConfig()
    profile = VtuberProfile(profile_id="testv", name="测试V", forbidden_keywords=["手机号"])
    tx = TranscriptData(
        duration=100.0,
        utterances=[
            _make_utterance(1, 10.0, 18.0, "我跟你们说昨天差点把我手机号念出来了"),
            _make_utterance(2, 19.0, 35.0, "后来幸好反应快直接切回杂谈话题"),
        ],
    )
    plan = ClipPlan(
        video_path=str(tmp_path / "dummy.mp4"),
        profile="testv",
        clips=[
            ClipItem(
                index=1,
                title="差点翻车现场",
                start=12.0,  # mid-sentence inside u1 (10.0..18.0)
                end=32.0,    # mid-sentence inside u2 (19.0..35.0)
                hook=HookSpec(start=18.0, end=22.0),
                cover_text="差点出事",
            )
        ],
    )
    from vclip.utils.ffmpeg import MediaInfo

    mi = MediaInfo(path=str(tmp_path / "dummy.mp4"), duration=100.0, width=1920, height=1080, fps=30.0, has_audio=True)
    report = audit_clip_plan(plan, tx, mi, cfg, profile)
    assert report.overall_status == "ERROR"
    codes = {i.code for i in report.results[0].issues}
    assert "MID_SENTENCE_START" in codes
    assert "MID_SENTENCE_END" in codes
    assert "FORBIDDEN_KEYWORD" in codes
    assert report.results[0].suggested_start == pytest.approx(9.85, abs=0.05)
    assert report.results[0].suggested_end == pytest.approx(36.2, abs=0.05)

    md = write_review_markdown(plan, report, tmp_path / "clip_review.md")
    assert md.exists()
    assert "手机号" in md.read_text(encoding="utf-8")


def test_srt_and_ass_generation(tmp_path: Path) -> None:
    cfg = AppConfig()
    profile = VtuberProfile(profile_id="p", name="测试主播", source_prefix="测试主播 · 录播")
    tx = TranscriptData(
        duration=15.0,
        utterances=[_make_utterance(1, 1.0, 4.5, "欢迎来到今天的杂谈直播间大家晚上好")],
    )
    clip = ClipItem(
        index=1,
        title="欢迎杂谈",
        start=0.5,
        end=5.0,
        hook=HookSpec(start=2.0, end=4.0),
        emphases=[EmphasisItem(start=2.5, end=3.8, text="直接爆典")],
        commentaries=[CommentaryItem(start=1.2, end=2.4, text="（突然正经）")],
        enable_jumpcut=False,
    )
    tl = TimelineMapper.build_timeline(clip, tx, cfg.jumpcut)
    c1 = build_main_cues(clip, tx, tl, cfg.style)
    c2 = build_track2_cues(clip, tl)
    s1 = write_srt(c1, tmp_path / "01.srt")
    s2 = write_srt(c2, tmp_path / "02.srt")
    assert "欢迎来到" in s1.read_text(encoding="utf-8")
    assert "【高能预告】" in s2.read_text(encoding="utf-8")
    assert "直接爆典" in s2.read_text(encoding="utf-8")

    dm = parse_bilibili_xml(tmp_path / "missing.xml")
    ass_p = build_ass_file(clip, tx, tl, dm, 1280, 720, cfg, profile, "2026-12-05", tmp_path / "sub.ass")
    ass_txt = ass_p.read_text(encoding="utf-8")
    assert "PlayResX: 1280" in ass_txt
    assert "Style: Emphasis" in ass_txt
    assert "Style: Commentary" in ass_txt
    # Default v3 style disables constant corner watermark
    assert "Watermark,,0,0,0,," not in ass_txt

    cfg.style.watermark_enabled = True
    ass_wm_p = build_ass_file(clip, tx, tl, dm, 1280, 720, cfg, profile, "2026-12-05", tmp_path / "sub_wm.ass")
    assert "测试主播" in ass_wm_p.read_text(encoding="utf-8")


def test_real_ffmpeg_e2e_render_covers_and_ui(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.paths.work_dir = str(tmp_path / "work")
    cfg.paths.output_dir = str(tmp_path / "output")
    cfg.paths.profiles_dir = str(Path("profiles").resolve())
    # Force libx264 inside headless/CI tests only if nvenc unavailable; keep default auto-fallback
    ffmpeg_bin = find_ffmpeg(cfg)

    # 1. Synthesize a 12-second 1280x720 30fps test video with tone bursts and a 3.5s silence gap
    src_mp4 = tmp_path / "stream_test.mp4"
    run_ffmpeg(
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=12",
            "-af",
            "volume=enable='between(t,3.5,7.0)':volume=0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(src_mp4),
        ],
        ffmpeg_bin=ffmpeg_bin,
    )

    xml_path = tmp_path / "stream_test.xml"
    xml_path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<d p="7.5,1,25,16777215,1700000000,0,a,1">哈哈哈哈</d>'
        '<d p="8.0,1,25,16777215,1700000001,0,b,2">草</d>'
        '<d p="8.4,1,25,16777215,1700000002,0,c,3">笑死</d>'
        "</i>",
        encoding="utf-8",
    )

    work_dir = tmp_path / "work" / "stream_test"
    work_dir.mkdir(parents=True, exist_ok=True)
    tx = TranscriptData(
        duration=12.0,
        utterances=[
            _make_utterance(1, 0.8, 3.2, "昨天直播发生了一件超级离谱的事情"),
            # 3.2 -> 7.2 is 4.0s gap -> jump-cut trims dead air!
            _make_utterance(2, 7.2, 10.6, "结果话筒直接掉了弹幕全在笑我"),
        ],
        events=[EmotionEvent(start=7.5, end=10.2, event="Laughter", label="笑声")],
    )
    tx.save(work_dir / "transcript.json")

    mi = probe_media(src_mp4, cfg)
    dm_events = parse_bilibili_xml(xml_path)
    dm_hm = analyze_danmaku(dm_events, mi.duration, 15.0, cfg.danmaku.hot_keywords)
    hm = build_transcript_digest(
        mi,
        tx,
        AudioHeatmap(duration=12.0, mean_db=-20.0, std_db=3.0),
        dm_hm,
        VtuberProfile(),
        work_dir / "transcript_digest.md",
        work_dir / "heatmap.json",
    )

    clip = ClipItem(
        index=1,
        title="直播话筒掉了全场爆笑",
        alt_titles=["话筒事故实录"],
        start=0.5,
        end=11.2,
        hook=HookSpec(start=7.2, end=9.4, label="高能预告"),
        enable_jumpcut=True,
        summary="主播杂谈讲故事讲到一半话筒掉了。",
        tags=["虚拟主播", "杂谈", "高能"],
        cover_text="话筒直接掉了",
        cover_subtext="杂谈名场面",
        emphases=[EmphasisItem(start=7.6, end=9.2, text="话筒直接掉了")],
        commentaries=[CommentaryItem(start=1.0, end=2.8, text="（旗立稳了）")],
        zoom_events=[ZoomEvent(start=7.5, end=9.5, scale=1.12)],
    )
    plan = ClipPlan(
        video_path=str(src_mp4),
        danmaku_path=str(xml_path),
        transcript_path=str(work_dir / "transcript.json"),
        profile="default",
        recording_date="2026-12-05",
        clips=[clip],
    )
    plan.save(work_dir / "clip_plan.json")

    # 2. Run render_clip in dual mode
    out_root = tmp_path / "output" / "stream_test"
    arts = render_clip(
        plan,
        clip,
        tx,
        dm_events,
        hm,
        mi,
        cfg,
        VtuberProfile(),
        out_root,
        mode="both",
    )

    final_mp4 = arts["final_video"]
    jy_mp4 = arts["jianying_video"]
    assert final_mp4.exists() and final_mp4.stat().st_size > 10_000
    assert jy_mp4.exists() and jy_mp4.stat().st_size > 10_000
    assert arts["srt_main"].exists() and "话筒" in arts["srt_main"].read_text(encoding="utf-8")
    assert arts["srt_track2"].exists() and "【高能预告】" in arts["srt_track2"].read_text(encoding="utf-8")
    assert (jy_mp4.parent / "剪映导入说明.txt").exists()
    assert arts["meta"].exists() and "话筒" in arts["meta"].read_text(encoding="utf-8")

    # Verify trimmed duration (~hook 2.2s + ~6.3s speech = ~8.5s, strictly less than raw 10.7s + 2.2s)
    fin_info = probe_media(final_mp4, cfg)
    assert fin_info.has_audio
    assert 6.5 <= fin_info.duration <= 10.5

    # Verify covers + vtuber-art brief
    covers_dir = final_mp4.parent / "covers"
    assert (covers_dir / "frame_01.png").exists()
    qc = arts["quick_cover"]
    assert qc.exists()
    with Image.open(qc) as im:
        assert im.size == (1920, 1080)
    brief_txt = arts["vtuber_art_brief"].read_text(encoding="utf-8")
    assert "话筒直接掉了" in brief_txt
    assert "1440×1080" in brief_txt

    # 3. Verify FastAPI Web UI endpoints including HTTP 206 Range streaming (direct route calls avoid sandbox socketpair block)
    fastapi_app = create_app(work_dir, cfg)
    route_map = {r.path: r.endpoint for r in fastapi_app.routes if hasattr(r, "endpoint")}

    home_html = route_map["/"]()
    assert "vclip 切片审核台" in home_html

    state_data = route_map["/api/state"]()
    assert state_data["plan"]["clips"][0]["index"] == 1
    assert "audit_report" in state_data

    req = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/video",
            "headers": [(b"range", b"bytes=0-1023")],
        }
    )
    from vclip.ui.server import _iter_file_range

    r_vid = route_map["/api/video"](req)
    assert r_vid.status_code == 206
    assert r_vid.headers["content-range"].startswith("bytes 0-1023/")
    assert r_vid.headers["content-length"] == "1024"
    assert len(b"".join(_iter_file_range(src_mp4, 0, 1024))) == 1024

    tx_res = route_map["/api/transcript"](start=0.0, end=5.0)
    assert len(tx_res["utterances"]) == 1

    save_res = route_map["/api/plan"](plan)
    assert save_res["ok"] is True
    assert (work_dir / "clip_review.md").exists()


def test_fine_cut_keep_segments_and_word_slicing(tmp_path: Path) -> None:
    from vclip.utils.ffmpeg import MediaInfo

    cfg = AppConfig()
    profile = VtuberProfile(profile_id="default", name="默认主播")
    tx = TranscriptData(
        duration=120.0,
        utterances=[
            _make_utterance(1, 10.0, 14.0, "欢迎宝宝新疆人死了之后叫僵尸"),
            _make_utterance(2, 20.0, 25.0, "谢谢点赞"),
            _make_utterance(3, 30.0, 65.0, "海南人死了之后是穷鬼"),
        ],
    )
    clip = ClipItem(
        index=1,
        title="精切测试",
        start=10.0,
        end=65.0,
        keep_segments=[
            KeepSegment(start=11.3, end=14.0, note="新疆梗"),
            KeepSegment(start=30.0, end=65.0, note="海南梗"),
        ],
        subtitle_corrections={"僵尸": "疆尸（僵尸）", "穷鬼": "琼鬼（穷鬼）"},
    )
    tl = TimelineMapper.build_timeline(clip, tx, cfg.jumpcut)
    assert tl.total_duration == pytest.approx(2.7 + 35.0, abs=0.05)

    cues = build_main_cues(clip, tx, tl, cfg.style)
    joined = " ".join(c.text for c in cues)
    assert "疆尸（僵尸）" in joined
    assert "琼鬼（穷鬼）" in joined
    assert "欢迎宝宝" not in joined
    assert "谢谢点赞" not in joined

    mi = MediaInfo(path=str(tmp_path / "d.mp4"), duration=120.0, width=1920, height=1080, fps=30.0, has_audio=True)
    plan = ClipPlan(video_path=str(tmp_path / "d.mp4"), profile="default", clips=[clip])
    report = audit_clip_plan(plan, tx, mi, cfg, profile)
    assert report.overall_status == "PASS"
    assert report.results[0].duration_sec == pytest.approx(37.7, abs=0.1)


def test_v3_config_and_profile_framing_compat(tmp_path: Path) -> None:
    cfg = load_config("config.yaml")
    assert cfg.jumpcut.min_pause_to_cut == pytest.approx(0.48)
    assert cfg.jumpcut.pad_before == pytest.approx(0.14)
    assert cfg.jumpcut.pad_after == pytest.approx(0.18)
    assert cfg.jumpcut.min_segment_sec == pytest.approx(0.35)
    assert cfg.danmaku.render_on_final is False
    assert cfg.style.main_font_size == 70
    assert cfg.style.main_outline == pytest.approx(5.8)
    assert cfg.style.watermark_enabled is False
    assert cfg.style.zoom_scale == pytest.approx(1.55)
    assert cfg.framing.reframe_mode == "native_full"

    profile, merged = load_profile("xingye_jiusui", cfg)
    assert profile.framing.reframe_mode == "studio_reframe"
    assert profile.framing.face_anchor == pytest.approx([0.50, 0.44])
    assert profile.framing.studio_crop_box == [264, 0, 710, 454]
    assert profile.framing.use_bottom_scrim is True
    assert merged.framing == profile.framing

    # Backward compatibility: legacy YAML without `framing` key loads cleanly
    legacy_yaml = tmp_path / "legacy.yaml"
    legacy_yaml.write_text('name: "老档案"\nfan_name: "观众"\n', encoding="utf-8")
    legacy_profile, legacy_merged = load_profile(legacy_yaml, cfg)
    assert legacy_profile.name == "老档案"
    assert isinstance(legacy_profile.framing, FramingConfig)
    assert legacy_profile.framing.reframe_mode == "native_full"
    assert legacy_merged.framing.reframe_mode == "native_full"


def test_preserve_comedic_pause_and_schema_v3() -> None:
    cfg = AppConfig().jumpcut
    tx = TranscriptData(
        duration=30.0,
        utterances=[
            # Segment 1 (0..10): 2.5s internal pause between 3.0 and 5.5 -> preserved
            _make_utterance(1, 0.5, 3.0, "我没有任何种族歧视"),
            _make_utterance(2, 5.5, 9.0, "大家千万别误会啊"),
            # Segment 2 (12..22): 2.5s internal pause between 15.0 and 17.5 -> trimmed
            _make_utterance(3, 12.5, 15.0, "然后下面看这个省"),
            _make_utterance(4, 17.5, 21.0, "这个笑话太地狱了"),
        ],
    )
    clip = ClipItem(
        index=1,
        title="喜剧停顿保留与新 Schema 测试",
        start=0.0,
        end=22.0,
        hook_mode="direct_entry",
        keep_segments=[
            KeepSegment(start=0.5, end=9.0, note="憋笑停顿", preserve_comedic_pause=True),
            KeepSegment(start=12.5, end=21.0, note="普通口播", preserve_comedic_pause=False),
        ],
        zoom_events=[ZoomEvent(start=0.5, end=2.5, scale=1.6, anchor=[0.5, 0.44])],
        bgm_dropouts=[BgmDropout(src_start=3.0, src_end=5.2, fade_out_ms=45, fade_in_ms=180, reason="光速叠甲")],
    )
    # Round-trip JSON validation
    plan = ClipPlan(video_path="dummy.mp4", clips=[clip])
    reloaded = ClipPlan.model_validate_json(plan.model_dump_json())
    assert reloaded.clips[0].hook_mode == "direct_entry"
    assert reloaded.clips[0].bgm_dropouts[0].fade_out_ms == 45
    assert reloaded.clips[0].zoom_events[0].anchor == [0.5, 0.44]
    assert reloaded.clips[0].keep_segments[0].preserve_comedic_pause is True

    tl = TimelineMapper.build_timeline(clip, tx, cfg)
    # Segment 1 kept intact (8.5s), Segment 2 split into 2 segments (~2.68s + ~3.64s < 8.5s)
    assert len(tl.segments) == 3
    assert tl.segments[0].preserve_comedic_pause is True
    assert (tl.segments[0].src_end - tl.segments[0].src_start) == pytest.approx(8.5, abs=0.05)
    assert tl.total_duration < 8.5 + 7.2


def test_audit_overlay_density_and_subtitle_checks(tmp_path: Path) -> None:
    from vclip.utils.ffmpeg import MediaInfo

    cfg = AppConfig()
    profile = VtuberProfile(profile_id="testv", name="测试V")
    tx = TranscriptData(
        duration=80.0,
        utterances=[
            # Long utterance without word timestamps -> wraps into >15 char line
            Utterance(
                id=1,
                start=2.0,
                end=12.0,
                text="这一句话故意写得超级长超过三十四个汉字看看换行之后单行字数体检能不能报警告",
                words=[],
            ),
            # Single-character orphan utterance
            _make_utterance(2, 15.0, 16.2, "啊"),
            _make_utterance(3, 20.0, 58.0, "正常长度的一句台词"),
        ],
    )
    # 60s clip with 5 overlays -> 5.0 / min > 3.5 / min + one overlapping pair
    clip = ClipItem(
        index=1,
        title="密度与字幕体检测试",
        start=0.0,
        end=60.0,
        hook_mode="direct_entry",
        enable_jumpcut=False,
        emphases=[
            EmphasisItem(start=2.0, end=4.0, text="花字一"),
            EmphasisItem(start=10.0, end=12.0, text="花字二"),
            EmphasisItem(start=20.0, end=22.0, text="花字三"),
        ],
        commentaries=[
            CommentaryItem(start=3.0, end=5.0, text="（和花字一撞车）"),
            CommentaryItem(start=35.0, end=37.0, text="（吐槽二）"),
        ],
    )
    mi = MediaInfo(path=str(tmp_path / "d.mp4"), duration=80.0, width=1920, height=1080, fps=30.0, has_audio=True)
    plan = ClipPlan(video_path=str(tmp_path / "d.mp4"), profile="testv", clips=[clip])
    report = audit_clip_plan(plan, tx, mi, cfg, profile)
    codes = {i.code for i in report.results[0].issues}
    assert "OVERLAY_DENSITY_HIGH" in codes
    assert "OVERLAY_SAME_FRAME_OVERLAP" in codes
    assert "SUBTITLE_LINE_TOO_LONG" in codes
    assert "SUBTITLE_ORPHAN_CHAR" in codes
    assert report.overall_status == "WARN"


def test_v7_overlays_and_tsanger_font(tmp_path: Path) -> None:
    from PIL import Image
    from vclip.render.hq_overlays import (
        generate_left_spotlight_mask,
        generate_soft_bottom_vignette,
        render_danmaku_crop_callout,
        render_head_prop_sticker,
        resolve_variety_font,
    )

    fi = resolve_variety_font("仓耳渔阳体-W05.ttf")
    if fi.path is not None:
        assert fi.ass_name == "TsangerYuYangT W05"

    mask_p = generate_left_spotlight_mask(tmp_path / "spot_mask.png")
    with Image.open(mask_p) as m_im:
        assert m_im.size == (1920, 1080)
        assert m_im.mode == "L"
        assert m_im.getpixel((200, 400)) > 200
        assert m_im.getpixel((700, 400)) == 0
        assert m_im.getpixel((200, 900)) == 0

    vig_p = generate_soft_bottom_vignette(tmp_path / "vig.png")
    with Image.open(vig_p) as v_im:
        assert v_im.size == (1920, 1080)
        assert v_im.getpixel((500, 700))[3] == 0
        assert 40 <= v_im.getpixel((500, 1075))[3] <= 100

    src_img = tmp_path / "src.png"
    Image.new("RGBA", (400, 200), (40, 30, 50, 255)).save(src_img)
    dm_p = render_danmaku_crop_callout(tmp_path / "dm.png", src_img, (20, 20, 200, 60), scale=1.5, accent="clean")
    assert dm_p.exists()

    q_p = render_head_prop_sticker(tmp_path / "q.png", prop_type="question")
    a_p = render_head_prop_sticker(tmp_path / "a.png", prop_type="anger")
    assert q_p.exists() and a_p.exists()


def test_director_script_audit_and_anti_ai_gates(tmp_path: Path) -> None:
    import json
    from vclip.planner.audit import audit_director_script, is_director_script_payload

    root = Path(__file__).resolve().parents[1]
    cfg = load_config(root / "config.yaml")
    prof, mcfg = load_profile("example_vtuber", cfg)

    # 1. Clean v7 template passes with zero warnings/errors
    tpl_path = root / "examples" / "director_script_template.json"
    tpl_data = json.loads(tpl_path.read_text(encoding="utf-8"))
    assert is_director_script_payload(tpl_data) is True
    rep_ok = audit_director_script(tpl_data, mcfg, prof, script_path=str(tpl_path))
    assert rep_ok.overall_status == "PASS", [i.model_dump() for i in rep_ok.issues]

    # 2. Intentional AI-flavored defects trigger expected warnings & errors
    bad_script = {
        "schema_version": "3.0",
        "hook_mode": "teaser_cold_open",
        "title": "包含隐私词真名的测试切片",
        "hook": {"start": 20.0, "end": 24.0},
        "segments": [
            {
                "id": "seg_01",
                "start": 10.0,
                "end": 30.0,
                "curated_cues": [
                    {"src_start": 10.2, "src_end": 12.0, "text": "第一句染黄", "highlight_words": ["染黄"]},
                    {"src_start": 12.2, "src_end": 14.0, "text": "第二句染黄", "highlight_words": ["染黄"]},
                    {"src_start": 14.2, "src_end": 16.0, "text": "第三句染黄", "highlight_words": ["染黄"]},
                    {"src_start": 16.2, "src_end": 18.0, "text": "第四句染黄", "highlight_words": ["染黄"]},
                    {"src_start": 18.2, "src_end": 20.0, "text": "第五句染黄", "highlight_words": ["染黄"]},
                    {"src_start": 20.2, "src_end": 22.0, "text": "第六句染黄", "highlight_words": ["染黄"]},
                ],
            }
        ],
        "punchline_cards": [
            {
                "segment_id": "seg_01",
                "src_start": 11.0,
                "src_end": 13.0,
                "tag": "当场破防",
                "title": "什么意思?!",
                "sub": "回粉丝不回主播",
            }
        ],
        "sfx_cues": [
            {"segment_id": "seg_01", "src_time": 15.00, "sfx_type": "boom", "volume": 0.4},
            {"segment_id": "seg_01", "src_time": 15.05, "sfx_type": "bonk", "volume": 0.4},
        ],
    }
    rep_bad = audit_director_script(bad_script, mcfg, prof)
    codes = {i.code for i in rep_bad.issues}
    assert rep_bad.overall_status == "ERROR"
    assert "FORBIDDEN_KEYWORD" in codes
    assert "AI_THREE_TIER_CARD" in codes
    assert "AI_CLICHE_COPY" in codes
    assert "INLINE_HIGHLIGHT_SPAM" in codes
    assert "SFX_STACKED_TOO_CLOSE" in codes
    assert "SHORT_CLIP_COLD_OPEN_SPOILER" in codes


def test_inspector_and_clean_distribution_export(tmp_path: Path) -> None:
    from vclip.audio.separator import extract_cues_and_windows_from_script
    from vclip.dist import export_clean_distribution
    from vclip.utils.inspector import _annotate_coordinate_ruler
    from PIL import Image

    # 1. Coordinate ruler overlay test
    raw_img = tmp_path / "raw_1080p.png"
    Image.new("RGB", (1920, 1080), (30, 35, 45)).save(raw_img)
    ruler_img = _annotate_coordinate_ruler(raw_img, tmp_path / "ruler_1080p.png")
    assert ruler_img.exists()
    with Image.open(ruler_img) as rim:
        assert rim.size == (1920, 1080)

    # 2. Cue & shout window extraction from template
    import json

    root = Path(__file__).resolve().parents[1]
    tpl = json.loads((root / "examples" / "director_script_template.json").read_text(encoding="utf-8"))
    s_min, s_max, cues, wins = extract_cues_and_windows_from_script(tpl)
    assert s_min == pytest.approx(6.0)
    assert s_max == pytest.approx(57.0)
    assert len(cues) == 7
    assert len(wins) >= 2  # rage cues automatically protected

    # 3. Clean distribution export excludes VODs/caches and ships SKILL.md
    dist_out = tmp_path / "vtuber-clip-kit"
    res = export_clean_distribution(out_dir=dist_out, project_root=root, make_zip=True)
    assert (dist_out / "pyproject.toml").is_file()
    assert (dist_out / "DEVELOPMENT.md").is_file()
    assert (dist_out / ".agents" / "skills" / "vtuber-clip" / "SKILL.md").is_file()
    assert (dist_out / "profiles" / "example_vtuber.yaml").is_file()
    assert not (dist_out / "profiles" / "xiaoli.yaml").exists()
    assert not list((dist_out / "input").glob("*.mp4"))
    assert Path(res["zip_path"]).is_file()


def test_mixer_multitrack_bgm_and_boundary_diagnostics(tmp_path: Path) -> None:
    import json
    import numpy as np
    import soundfile as sf
    from vclip.audio.mixer import SR, produce_master_mix

    # 1. Create a 10s clean vocal WAV with speech bursts in [1.0, 3.0] and [6.0, 8.0], quiet valleys around 0.5, 3.5, 5.5, 8.5
    n_tot = int(10.0 * SR)
    t = np.arange(n_tot, dtype=np.float32) / SR
    voc = np.zeros((n_tot, 2), dtype=np.float32)
    m1 = (t >= 1.0) & (t <= 3.0)
    m2 = (t >= 6.0) & (t <= 8.0)
    voc[m1, :] = 0.20 * np.sin(2.0 * np.pi * 220.0 * t[m1])[:, None]
    voc[m2, :] = 0.25 * np.sin(2.0 * np.pi * 330.0 * t[m2])[:, None]
    voc_wav = tmp_path / "vocals_test.wav"
    sf.write(str(voc_wav), voc, SR, subtype="PCM_24")

    # 2. Create two distinct BGM files (one WAV, one MP3 via ffmpeg)
    bgm1 = np.full((SR * 4, 2), 0.0, dtype=np.float32)
    bt = np.arange(SR * 4, dtype=np.float32) / SR
    bgm1[:, :] = 0.12 * np.sin(2.0 * np.pi * 196.0 * bt)[:, None]
    bgm1_wav = tmp_path / "bgm1.wav"
    sf.write(str(bgm1_wav), bgm1, SR, subtype="PCM_24")

    bgm2_wav = tmp_path / "bgm2.wav"
    bgm2_mp3 = tmp_path / "bgm2.mp3"
    sf.write(str(bgm2_wav), 0.12 * np.sin(2.0 * np.pi * 523.25 * bt)[:, None].astype(np.float32), SR, subtype="PCM_24")
    run_ffmpeg(["-y", "-i", str(bgm2_wav), "-b:a", "128k", str(bgm2_mp3)])

    script = {
        "schema_version": "3.0",
        "enable_cue_gate": True,
        "bgm_tracks": [
            {"path": str(bgm1_wav), "from_segment": "seg_01", "to_segment": "seg_01", "crossfade_ms": 80},
            {"path": str(bgm2_mp3), "from_segment": "seg_02", "to_segment": "seg_02", "crossfade_ms": 80},
        ],
        "segments": [
            {
                "id": "seg_01",
                "start": 0.5,
                "end": 3.5,
                "crossfade_ms": 14,
                "curated_cues": [{"src_start": 1.0, "src_end": 3.0, "text": "第一段"}],
            },
            {
                "id": "seg_02",
                "start": 5.5,
                "end": 8.5,
                "crossfade_ms": 14,
                "curated_cues": [{"src_start": 6.0, "src_end": 8.0, "text": "第二段"}],
            },
        ],
    }
    sp = tmp_path / "director_script.json"
    sp.write_text(json.dumps(script), encoding="utf-8")

    rep = produce_master_mix(sp, voc_wav, tmp_path / "mix_out")
    assert rep.expected_duration_sec == pytest.approx(6.0, abs=0.01)
    assert rep.sync_delta_ms < 5.0
    assert len(rep.bgm_tracks_used) == 2
    assert len(rep.boundary_diagnostics) == 2
    assert all(not d["onset_clip_risk"] and not d["tail_clip_risk"] for d in rep.boundary_diagnostics)


def test_qa_frame_cleanup_and_bgm_attribution_meta(tmp_path: Path) -> None:
    from vclip.render.hq_renderer import HQTimeline, _write_bilibili_meta
    from vclip.utils.inspector import extract_hq_qa_frames

    # 1. Stale qa_*.png files are purged before fresh extraction
    ffmpeg_bin = find_ffmpeg(AppConfig())
    mp4_p = tmp_path / "mini.mp4"
    run_ffmpeg(
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=640x360:r=30:d=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(mp4_p),
        ],
        ffmpeg_bin=ffmpeg_bin,
    )
    qa_dir = tmp_path / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    stale = qa_dir / "qa_99_stale_old.png"
    stale.write_bytes(b"stale")

    script = {
        "schema_version": "3.0",
        "title": "版权署名与旧帧清理测试",
        "vtuber_name": "测试主播",
        "segments": [{"id": "seg_01", "start": 0.0, "end": 2.0, "topic": "开场", "curated_cues": []}],
        "bgm_tracks": [
            {
                "name": "Fluffing a Duck",
                "path": "assets/bgm/library/Fluffing_a_Duck.mp3",
                "attribution": '"Fluffing a Duck" Kevin MacLeod (incompetech.com) CC BY 4.0',
            }
        ],
    }
    extracted = extract_hq_qa_frames(mp4_p, script, qa_dir)
    assert not stale.exists()
    assert len(extracted) >= 1 and Path(extracted[0]["png_path"]).exists()

    # 2. _write_bilibili_meta preserves bgm_tracks copyright attribution
    tl = HQTimeline(script, fps=30.0)
    meta_p = _write_bilibili_meta(script, tl, [], tmp_path / "bilibili_meta.md")
    meta_txt = meta_p.read_text(encoding="utf-8")
    assert "【配乐版权署名】" in meta_txt
    assert "Kevin MacLeod" in meta_txt


def test_skill_media_tools_atomic_subcommands(tmp_path: Path) -> None:
    import json
    import subprocess
    import sys
    import numpy as np
    import soundfile as sf

    root = Path(__file__).resolve().parents[1]
    tools_py = root / ".agents" / "skills" / "vtuber-clip" / "scripts" / "media_tools.py"
    assert tools_py.is_file()

    # 1. check-font (using system msyhbd.ttc or fallback if missing)
    font_cand = Path(r"C:\Windows\Fonts\msyhbd.ttc")
    if font_cand.exists():
        p_font = subprocess.run(
            [sys.executable, str(tools_py), "check-font", "--text", "测试中文！\U0010ffff", "--font", str(font_cand)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        res_font = json.loads(p_font.stdout)
        assert res_font["tool"] == "check-font"
        assert res_font["results"][0]["missing_chars"] == ["\U0010ffff"]

    # 2. snap-cuts finds quiet valley between two tone bursts
    sr = 16000
    t = np.arange(sr * 4, dtype=np.float32) / sr
    sig = np.zeros_like(t)
    sig[(t >= 0.2) & (t <= 1.4)] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t[(t >= 0.2) & (t <= 1.4)])
    sig[(t >= 2.2) & (t <= 3.6)] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t[(t >= 2.2) & (t <= 3.6)])
    wav_p = tmp_path / "cuts.wav"
    sf.write(str(wav_p), sig, sr, subtype="PCM_16")

    p_snap = subprocess.run(
        [sys.executable, str(tools_py), "snap-cuts", str(wav_p), "--points", "1.35,2.25", "--window", "0.55"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    res_snap = json.loads(p_snap.stdout)
    assert len(res_snap["results"]) == 2
    assert 1.4 <= res_snap["results"][0]["snapped_s"] <= 2.2
    assert res_snap["results"][0]["below_threshold"] is True

    # 3. sync-audio detects known offset between dry audio and shifted video reference track
    rng = np.random.default_rng(42)
    dry_len = int(1.5 * sr)
    dry_sig = (0.3 * np.sin(2.0 * np.pi * 310.0 * (np.arange(dry_len) / sr)) + 0.08 * rng.standard_normal(dry_len)).astype(np.float32)
    dry_wav = tmp_path / "dry.wav"
    sf.write(str(dry_wav), dry_sig, sr, subtype="PCM_16")

    vid_audio = np.zeros(int(4.0 * sr), dtype=np.float32)
    offset_samples = int(1.25 * sr)
    vid_audio[offset_samples : offset_samples + dry_len] = dry_sig * 0.25
    vid_wav = tmp_path / "vid_ref.wav"
    sf.write(str(vid_wav), vid_audio, sr, subtype="PCM_16")

    ffmpeg_bin = find_ffmpeg(AppConfig())
    vid_mp4 = tmp_path / "vid_ref.mp4"
    run_ffmpeg(
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:r=30:d=4",
            "-i",
            str(vid_wav),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(vid_mp4),
        ],
        ffmpeg_bin=ffmpeg_bin,
    )

    p_sync = subprocess.run(
        [sys.executable, str(tools_py), "sync-audio", str(vid_mp4), str(dry_wav)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    res_sync = json.loads(p_sync.stdout)
    assert res_sync["offset_s"] == pytest.approx(1.25, abs=0.04)
    assert res_sync["correlation"] > 0.75
