"""Merge, deduplicate, audit, and quantitatively analyze Bilibili VTuber clip corpus.

Inputs (read-only):
  - visual_chat.json, visual_classic.json, visual_collab.json, visual_short.json
  - rejected_chat.json, rejected_classic.json, rejected_collab.json, rejected_short.json
  - rejected_visual_chat.json, rejected_visual_classic.json,
    rejected_visual_collab.json, rejected_visual_short.json

Outputs:
  - dataset_100plus_hq.json        (strictly deduplicated, visually verified HQ corpus)
  - rejected_low_quality.json      (unified Stage-1 metadata + Stage-2 visual rejections)
"""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(r"E:\OpenCode\AI切片\research\bili_style")
OUT_HQ = ROOT / "dataset_100plus_hq.json"
OUT_REJ = ROOT / "rejected_low_quality.json"

TRACK_FILES = [
    ("chat", "杂谈爆梗", ROOT / "visual_chat.json"),
    ("classic", "标杆精剪", ROOT / "visual_classic.json"),
    ("collab", "联动破防", ROOT / "visual_collab.json"),
    ("short", "短平快精剪", ROOT / "visual_short.json"),
]

RAW_FILES = [
    ROOT / "raw_chat.json",
    ROOT / "raw_classic.json",
    ROOT / "raw_collab.json",
    ROOT / "raw_short.json",
]

STAGE1_REJ_FILES = [
    ("chat", ROOT / "rejected_chat.json"),
    ("classic", ROOT / "rejected_classic.json"),
    ("collab", ROOT / "rejected_collab.json"),
    ("short", ROOT / "rejected_short.json"),
]

STAGE2_REJ_FILES = [
    ("chat", ROOT / "rejected_visual_chat.json"),
    ("classic", ROOT / "rejected_visual_classic.json"),
    ("collab", ROOT / "rejected_visual_collab.json"),
    ("short", ROOT / "rejected_visual_short.json"),
]

BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
FORBIDDEN_TITLE_RE = re.compile(
    r"全场录播|完整录播|直播回放|官方MV|官方PV|出道PV|同人手书|MMD", re.IGNORECASE
)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(xs[int(k)])
    return float(xs[f] + (xs[c] - xs[f]) * (k - f))


def summarize_dist(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"n": 0, "min": 0.0, "p25": 0.0, "median": 0.0, "mean": 0.0, "p75": 0.0, "p90": 0.0, "max": 0.0}
    return {
        "n": len(values),
        "min": round(min(values), 4),
        "p25": round(percentile(values, 25), 4),
        "median": round(statistics.median(values), 4),
        "mean": round(statistics.mean(values), 4),
        "p75": round(percentile(values, 75), 4),
        "p90": round(percentile(values, 90), 4),
        "max": round(max(values), 4),
    }


def classify_cold_open(item: dict[str, Any]) -> str:
    """Normalize cold-open 0~5s visual structure across all 4 tracks."""
    text = f"{item.get('cold_open_type', '')} {item.get('cold_open_hook', '')}"
    if any(k in text for k in ["弹幕/评论卡片", "弹幕白卡", "放大原SC", "放大SC", "居中放大触发弹幕", "放大弹幕", "白底黑字大卡片", "SC白卡", "高亮弹幕条", "单条真实弹幕", "原生SC截图", "放大原差评", "差评SC"]):
        return "弹幕/SC原图放大引入"
    if any(k in text for k in ["黑屏", "黑底", "大字卡", "花字标题引入", "剧场标题", "白色字卡", "片头标题"]):
        return "黑屏/大字卡引入"
    if any(k in text for k in ["倒叙", "高能片段", "预告", "前情回顾", "片头冷开场", "冷开场预告", "阵容卡", "小剧场梗片", "梗图/特效转场", "关注片头", "三连引导"]):
        return "冷开场预告/倒叙/梗片引入"
    if any(k in text for k in ["特写", "怼脸", "定格", "黑白", "Loading", "星光反差", "立Flag", "推近", "反差视觉钩子"]):
        return "强特写/反差定格钩子"
    if any(k in text for k in ["直接", "零废话", "零寒暄", "开门见山", "直接开讲", "直接切入", "直接进正文", "无片头"]):
        return "直接高能开讲(0s进正文)"
    return "直接高能开讲(0s进正文)"


def classify_ui_strategy(item: dict[str, Any]) -> str:
    """Normalize livestream UI handling & reframing strategy."""
    explicit = f"{item.get('ui_strategy', '')} {item.get('ui_handling_strategy', '')} {item.get('framing_strategy', '')}"
    text = f"{explicit} {item.get('framing_and_camera', '')}"
    if any(k in explicit for k in ["平时全景+爆点拉近", "平时全景+爆点特写", "全景+爆点"]):
        return "平时全景+爆点推近特写"
    if any(k in explicit for k in ["裁切放大去UI", "适度裁切", "大幅裁切", "去边栏", "重构舞台"]):
        return "主动裁切放大/重构去UI"
    if any(k in explicit for k in ["分屏", "多POV", "多视角"]):
        return "多人分屏/多视角切换"
    if any(k in explicit for k in ["无UI", "纯净游戏", "纯净无UI", "3D"]):
        return "纯净无UI/3D多机位舞台"
    if any(k in explicit for k in ["保留原直播全景", "保留干净原全景", "保留全景"]):
        return "保留原直播全景(含干净UI)"

    # Fallback inference from framing_and_camera free text
    if any(k in text for k in ["分屏", "多视角", "多POV", "左右并排"]):
        return "多人分屏/多视角切换"
    if any(k in text for k in ["平时全景", "爆点拉近", "爆点推近", "平时保持", "笑点推近", "推近特写", "拉近特写", "局部特写", "2.5x", "3x", "2x"]):
        if any(k in text for k in ["全景", "原直播", "常规", "平时"]):
            return "平时全景+爆点推近特写"
    if any(k in text for k in ["裁切", "裁掉", "裁去", "重构图", "重构舞台", "放大去", "隐藏侧边", "无边框"]):
        return "主动裁切放大/重构去UI"
    if any(k in text for k in ["3D", "多机位", "纯净游戏", "无直播间边框", "无UI"]):
        return "纯净无UI/3D多机位舞台"
    return "保留原直播全景(含干净UI)"


def _has_positive_match(text: str, patterns: list[str]) -> bool:
    """Match pattern only when NOT negated by a preceding negative qualifier (excluding '无框/无底框/无边框/无缝')."""
    # Sanitize positive compound modifiers starting with 无/零 so they don't trigger negation
    clean = re.sub(r"无底框|无边框|无框|无缝|无废话|无遮挡|无黑框|无压力|无违和|零冲突|零漂移|零寒暄|零废话|零遮挡|零卡顿|零违和|不遮挡|不抢戏|不撞车", "", text)
    neg_re = re.compile(r"(?:无|零|未|非|绝不|没有|毫无|摒弃|去掉|告别|拒绝|不加|不用|不做|极少)[^，。；、！？\n（）()]{0,5}$")
    for pat in patterns:
        for m in re.finditer(pat, clean):
            prefix = clean[max(0, m.start() - 8) : m.start()]
            if not neg_re.search(prefix):
                return True
    return False


def extract_subtitle_features(item: dict[str, Any]) -> dict[str, bool]:
    sub_txt = f"{item.get('subtitle_visual', '')} {item.get('speaker_color_mode', '')}"
    ovl_txt = f"{item.get('subtitle_visual', '')} {item.get('overlay_and_effects', '')}"
    has_box = bool(item.get("subtitle_has_box")) or _has_positive_match(
        sub_txt, [r"半透明底条", r"半透明黑条", r"黑底衬条", r"浅黑底框", r"色块底框", r"纯黑底条"]
    )
    color_coded = bool(item.get("subtitle_color_coded")) or _has_positive_match(
        sub_txt,
        [r"分色", r"多色", r"异色", r"情绪变色", r"双色", r"角色专属", r"切换红字", r"变红", r"红字", r"应援色", r"主题色", r"按角色", r"区分说话人"],
    )
    keyword_pop = _has_positive_match(
        sub_txt, [r"关键词.{0,8}(?:放大|异色|变色|高亮|加粗)", r"1\.[2345]x", r"异色放大", r"重点词", r"爆点.{0,4}放大", r"红字强调", r"情绪.{0,4}放大", r"大号红字", r"突然放大"]
    )
    bracket_note = _has_positive_match(
        ovl_txt, [r"括号吐槽", r"括号注释", r"括号状态", r"极简括号", r"行内括号", r"括号.{0,6}(?:注|吐槽|补|状态|标注)", r"文化译注", r"顶部译注", r"星号注释", r"吐槽注释", r"画外音"]
    )
    ui_lift = _has_positive_match(
        sub_txt, [r"抬高", r"主动上移", r"上移至", r"避开原.{0,10}(?:底|滚字|聊天|弹幕|栏|HUD|键盘)", r"避让.{0,10}(?:底|滚字|聊天|栏|UI|键盘)", r"距底\s*(?:1[0-9]|2[0-9]|3[0-9])%", r"中上部"]
    )
    return {
        "frameless_stroke": not has_box,
        "multi_or_emotion_color": color_coded,
        "keyword_pop": keyword_pop,
        "inline_bracket_note": bracket_note,
        "ui_avoidance_lift": ui_lift,
    }


def extract_camera_and_fx_features(item: dict[str, Any]) -> dict[str, bool]:
    cam_txt = f"{item.get('framing_and_camera', '')} {item.get('editing_pacing', '')}"
    ovl_txt = f"{item.get('overlay_and_effects', '')} {item.get('framing_and_camera', '')}"
    return {
        "zoom_punch": _has_positive_match(cam_txt, [r"推近", r"拉近", r"推拉", r"局部放大", r"怼脸", r"特写", r"1\.[5-9]x", r"[23](\.\d)?x"]),
        "bw_desat_freeze": _has_positive_match(ovl_txt, [r"黑白", r"去色", r"去饱和", r"灰度", r"石化定格", r"黑白定格"]),
        "shake_impact": _has_positive_match(ovl_txt, [r"震动", r"抖动", r"晃动", r"摇晃", r"红温滤镜", r"红闪"]),
        "meme_or_irasutoya": _has_positive_match(
            item.get("overlay_and_effects", ""),
            [r"表情包", r"梗图", r"[Ii]rasutoya", r"插画", r"小人", r"抠图", r"猫猫", r"白猫", r"Q版", r"手绘", r"漫画", r"贴纸", r"贴片"],
        ),
        "frameless_variety_text": _has_positive_match(
            item.get("overlay_and_effects", ""),
            [r"花字", r"飘字", r"倾斜", r"斜角", r"毛笔", r"笔刷", r"计数器", r"追踪箭头", r"头顶", r"问号", r"汗滴", r"吐槽字", r"吐槽大字", r"大字"],
        ),
        "minimalist_restraint": _has_positive_match(
            item.get("overlay_and_effects", ""),
            [r"克制", r"留白", r"极简", r"零多余", r"零常驻", r"纯靠字幕", r"即现即走", r"点到为止"],
        ),
        "ai_glass_card": _has_positive_match(
            item.get("overlay_and_effects", ""),
            [r"毛玻璃弹窗", r"网页弹窗", r"AI卡片", r"信息弹窗卡片"],
        ),
    }


def classify_genre_archetype(item: dict[str, Any]) -> str:
    """Assign each verified clip to one of the 5 major Bilibili VTuber editing archetypes."""
    track = item["track"]
    dur = item["duration_sec"]
    cpm = item.get("cuts_per_min")
    txt = " ".join(
        [
            item.get("title", ""),
            " ".join(item.get("style_tags") or []),
            item.get("overlay_and_effects", ""),
            item.get("framing_and_camera", ""),
            item.get("editing_pacing", ""),
            item.get("subtitle_visual", ""),
        ]
    )
    # 1. 多人连麦分色修罗场/游戏破防流
    if track == "collab" or any(k in txt for k in ["多人分色", "分色字幕", "连麦", "茶话会", "辩论", "多POV", "双人分屏", "派对游戏", "恐游", "联机"]):
        return "多人连麦分色修罗场流"
    # 2. 强花字梗图整活综艺流
    if any(k in txt for k in ["irasutoya", "Irasutoya", "情景剧", "手绘", "梗图空镜", "密集花字", "强花字", "表情包", "小剧场", "微信聊天", "彩条", "计数器"]):
        return "花字梗图整活综艺流"
    # 3. 短平快高反转钩子流 (<=95s with fast pacing or strong hook)
    if dur <= 95 and (track == "short" or (cpm is not None and cpm >= 10.0) or any(k in txt for k in ["短平快", "高反转", "弹幕白卡", "猝不及防", "光速反转"])):
        return "短平快高反转钩子流"
    # 4. 原汁原味精校伴随流 (low cuts / full monologue / bilingual sub / heartfelt / original danmaku)
    if (cpm is not None and cpm <= 4.0) or any(k in txt for k in ["原汁原味", "熟肉", "精译", "走心", "治愈", "一镜到底", "伴随", "原生态", "保留原直播全景"]):
        if not any(k in txt for k in ["快节奏", "高频跳剪", "密集跳剪"]):
            return "原汁原味精校伴随流"
    # 5. 快节奏杂谈精剪流
    return "快节奏杂谈精剪流"


def classify_reject_bucket(stage: str, cat: str, reason: str, dur: int | float | None) -> str:
    txt = f"{cat} {reason}"
    if "冗余" in txt or "同UP" in txt:
        return "冗余去重"
    if stage == "visual_frame_audit":
        if any(k in txt for k in ["非虚拟主播", "非直播切片", "独立短视频", "美食", "萌宠", "实拍", "出道", "口播声明", "图文PPT", "校招", "角色扮演", "纯游戏连段"]):
            return "非直播切片(独立短视频/非VUP/二创)"
        if any(k in txt for k in ["黑边", "硬拉", "弹幕遮屏", "内嵌密弹幕", "重叠打架", "撞原直播", "进度条", "画面模糊"]):
            return "画面严重缺陷(巨幅黑边/弹幕污染/字幕撞车)"
        if any(k in txt for k in ["无字幕", "零字幕", "字幕极稀疏", "默认小字", "粗糙自动字幕", "粗糙字幕"]):
            return "正片无字幕/粗糙默认字裸切"
        if any(k in txt for k in ["一刀未剪", "静态", "静止", "录播", "高静音", "零剪辑"]):
            return "纯录播/一刀未剪高静音原片"
        return "正片无字幕/粗糙默认字裸切"
    # Stage 1 metadata prescreen
    if any(k in txt for k in ["非切片", "非直播切片", "非杂谈", "非虚拟主播", "非联动", "MMD", "手书", "鬼畜", "MV", "PV", "翻唱", "商业", "品牌", "瓜田", "营销号", "科普", "绿幕", "配音"]):
        return "非直播切片(MV/手书/鬼畜/营销号/独立视频)"
    if any(k in txt for k in ["录播", "回放", "超长", "生肉", "合集", "拼盘", "补档"]) or (dur is not None and dur > 900):
        return "纯录播/超长未精剪原片"
    return "低播低赞粗糙搬运/流水线水号"


def normalize_hq_item(raw: dict[str, Any], track: str, default_cat: str) -> dict[str, Any]:
    views = int(raw.get("views") or 0)
    likes = int(raw.get("likes") or 0)
    coins = int(raw.get("coins") or 0)
    favorites = int(raw.get("favorites") or 0)
    danmaku = int(raw.get("danmaku") or 0)
    replies = int(raw.get("replies") or 0)
    dur = int(round(float(raw.get("duration_sec") or 0)))

    like_rate = round(likes / views, 5) if views > 0 else float(raw.get("like_rate") or 0.0)
    coin_rate = round(coins / views, 5) if views > 0 else 0.0
    fav_rate = round(favorites / views, 5) if views > 0 else 0.0
    danmaku_per_min = round(danmaku / max(dur / 60.0, 1e-6), 2) if dur > 0 else 0.0

    cpm = raw.get("cuts_per_min")
    cpm_val = round(float(cpm), 2) if cpm is not None else None
    sr = raw.get("silence_ratio")
    sr_val = round(float(sr), 4) if sr is not None else None

    why_hq = (raw.get("why_high_quality") or "").strip()
    v_reason = (raw.get("visual_quality_reason") or "").strip()
    if track == "classic" and v_reason:
        # Clean mismatched trailing parenthetical view/like stats from upstream classic notes
        v_reason = re.sub(r"（[^（）]*万播[^（）]*）\s*$", "", v_reason).strip()
        if raw.get("bvid") == "BV1g94y18769":
            v_reason = v_reason.replace("本赛道点赞率冠军（11.7%）之一！", "本赛道高能动态精剪标杆！")
        v_str = f"{views / 10000:.1f}万播" if views >= 10000 else f"{views}播"
        v_reason = f"{v_reason}（实测{v_str}、点赞率{like_rate * 100:.2f}%）"
    if not why_hq:
        why_hq = v_reason

    tags = [str(t).strip() for t in (raw.get("style_tags") or []) if str(t).strip()]

    item: dict[str, Any] = {
        "bvid": str(raw["bvid"]).strip(),
        "url": f"https://www.bilibili.com/video/{str(raw['bvid']).strip()}",
        "track": track,
        "category": str(raw.get("category") or default_cat).strip(),
        "vtuber": str(raw.get("vtuber") or "").strip(),
        "uploader": str(raw.get("uploader") or "").strip(),
        "title": str(raw.get("title") or "").strip(),
        "duration_sec": dur,
        "views": views,
        "likes": likes,
        "coins": coins,
        "favorites": favorites,
        "danmaku": danmaku,
        "replies": replies,
        "like_rate": like_rate,
        "coin_rate": coin_rate,
        "fav_rate": fav_rate,
        "danmaku_per_min": danmaku_per_min,
        "pubdate": str(raw.get("pubdate") or "").strip(),
        "style_tags": tags,
        "title_pattern": str(raw.get("title_pattern") or "").strip(),
        "why_high_quality": why_hq,
        "frame_sheet_path": str(raw.get("frame_sheet_path") or "").strip(),
        "visual_source": str(raw.get("visual_source") or "").strip(),
        "cuts_per_min": cpm_val,
        "silence_ratio": sr_val,
        "cold_open_hook": str(raw.get("cold_open_hook") or "").strip(),
        "subtitle_visual": str(raw.get("subtitle_visual") or "").strip(),
        "overlay_and_effects": str(raw.get("overlay_and_effects") or "").strip(),
        "framing_and_camera": str(raw.get("framing_and_camera") or "").strip(),
        "editing_pacing": str(raw.get("editing_pacing") or "").strip(),
        "visual_quality_reason": v_reason,
    }
    # Preserve optional track-specific explicit fields if present
    for opt in ("cold_open_type", "ui_strategy", "ui_handling_strategy", "framing_strategy",
                "speaker_color_mode", "overlay_style_type", "subtitle_bottom_pct",
                "subtitle_has_box", "subtitle_color_coded", "aspect_ratio", "stream_resolution", "resolution"):
        if opt in raw and raw[opt] is not None:
            item[opt] = raw[opt]

    item["cold_open_bucket"] = classify_cold_open(item)
    item["ui_strategy_bucket"] = classify_ui_strategy(item)
    item["subtitle_features"] = extract_subtitle_features(item)
    item["camera_fx_features"] = extract_camera_and_fx_features(item)
    item["genre_archetype"] = classify_genre_archetype(item)
    return item


def quality_audit(item: dict[str, Any]) -> tuple[bool, str]:
    bv = item["bvid"]
    if not BVID_RE.match(bv):
        return False, f"非法 BV 号格式: {bv}"
    fp = item.get("frame_sheet_path", "")
    if not fp or not Path(fp).exists():
        return False, f"缺失真实正片网格图文件: {fp}"
    if item["duration_sec"] <= 0 or item["duration_sec"] > 900:
        return False, f"时长异常或超过15分钟录播红线: {item['duration_sec']}s"
    if FORBIDDEN_TITLE_RE.search(item["title"]):
        return False, f"标题命中非切片/录播红线词: {item['title']}"
    if item["views"] < 5000 and item["like_rate"] < 0.025:
        return False, f"低播放低赞率搬运: views={item['views']}, like_rate={item['like_rate']}"
    for f in ("title", "vtuber", "uploader", "cold_open_hook", "subtitle_visual",
              "overlay_and_effects", "framing_and_camera", "editing_pacing", "visual_quality_reason", "why_high_quality"):
        if not item.get(f):
            return False, f"缺失关键字段: {f}"
    if not item.get("style_tags"):
        return False, "缺失 style_tags"
    return True, ""


def main() -> None:
    # 1. Load & deduplicate HQ visually verified samples
    raw_loaded_per_track: dict[str, int] = {}
    by_bvid: dict[str, dict[str, Any]] = {}
    dedup_events: list[dict[str, Any]] = []
    secondary_rejections: list[dict[str, Any]] = []

    for track, cat, path in TRACK_FILES:
        records = json.loads(path.read_text(encoding="utf-8"))
        raw_loaded_per_track[track] = len(records)
        for rec in records:
            norm = normalize_hq_item(rec, track, cat)
            bv = norm["bvid"]
            ok, reason = quality_audit(norm)
            if not ok:
                secondary_rejections.append({
                    "bvid": bv,
                    "url": norm["url"],
                    "track": track,
                    "title": norm["title"],
                    "vtuber": norm["vtuber"],
                    "uploader": norm["uploader"],
                    "duration_sec": norm["duration_sec"],
                    "views": norm["views"],
                    "like_rate": norm["like_rate"],
                    "reject_stage": "secondary_audit",
                    "reject_bucket": "二次复审淘汰",
                    "reject_reason": reason,
                })
                continue

            if bv in by_bvid:
                prev = by_bvid[bv]
                # Prefer hd_stream_frames & measured cuts_per_min
                prev_score = (1 if prev["visual_source"] == "hd_stream_frames" else 0) + (1 if prev["cuts_per_min"] is not None else 0)
                new_score = (1 if norm["visual_source"] == "hd_stream_frames" else 0) + (1 if norm["cuts_per_min"] is not None else 0)
                if new_score > prev_score:
                    merged_tags = list(dict.fromkeys(norm["style_tags"] + prev["style_tags"]))
                    norm["style_tags"] = merged_tags
                    by_bvid[bv] = norm
                    kept_track, dropped_track = norm["track"], prev["track"]
                else:
                    merged_tags = list(dict.fromkeys(prev["style_tags"] + norm["style_tags"]))
                    prev["style_tags"] = merged_tags
                    kept_track, dropped_track = prev["track"], norm["track"]
                dedup_events.append({
                    "bvid": bv,
                    "title": norm["title"],
                    "kept_track": kept_track,
                    "dropped_track": dropped_track,
                })
            else:
                by_bvid[bv] = norm

    # Sort cleanly by track order then views descending
    track_order = {"chat": 0, "classic": 1, "collab": 2, "short": 3}
    hq_list = sorted(by_bvid.values(), key=lambda x: (track_order[x["track"]], -x["views"]))

    # 2. Load read-only raw_*.json lookup to backfill exact likes/engagement on visual rejections
    raw_meta_by_bvid: dict[str, dict[str, Any]] = {}
    for rf in RAW_FILES:
        if rf.exists():
            for rec in json.loads(rf.read_text(encoding="utf-8")):
                bv = str(rec.get("bvid") or "").strip()
                if bv and bv not in raw_meta_by_bvid:
                    raw_meta_by_bvid[bv] = rec

    # Merge & deduplicate all rejected samples (Stage 1 + Stage 2 + Secondary)
    rej_by_bvid: dict[str, dict[str, Any]] = {}
    stage1_raw_count = 0
    stage2_raw_count = 0

    for track, path in STAGE1_REJ_FILES:
        recs = json.loads(path.read_text(encoding="utf-8"))
        stage1_raw_count += len(recs)
        for r in recs:
            bv = str(r.get("bvid") or "").strip()
            if not bv or bv in by_bvid:
                continue
            cat = str(r.get("reject_category") or r.get("reject_type") or "").strip()
            reason = str(r.get("reject_reason") or "").strip()
            dur = r.get("duration_sec")
            views_val = int(r.get("views") or 0)
            lr_val = round(float(r.get("like_rate") or 0.0), 5)
            likes_val = int(r.get("likes") or 0)
            if likes_val == 0 and views_val > 0 and lr_val > 0:
                likes_val = int(round(views_val * lr_val))
            entry = {
                "bvid": bv,
                "url": str(r.get("url") or f"https://www.bilibili.com/video/{bv}"),
                "track": track,
                "title": str(r.get("title") or "").strip(),
                "vtuber": str(r.get("vtuber") or "").strip(),
                "uploader": str(r.get("uploader") or "").strip(),
                "duration_sec": int(round(float(dur))) if dur is not None else None,
                "views": views_val,
                "likes": likes_val,
                "like_rate": round(likes_val / views_val, 5) if views_val > 0 else lr_val,
                "reject_stage": "metadata_prescreen",
                "reject_category_raw": cat,
                "reject_bucket": classify_reject_bucket("metadata_prescreen", cat, reason, dur),
                "reject_reason": reason,
                "frame_sheet_path": None,
                "cuts_per_min": None,
                "silence_ratio": None,
            }
            if bv not in rej_by_bvid:
                rej_by_bvid[bv] = entry

    for track, path in STAGE2_REJ_FILES:
        recs = json.loads(path.read_text(encoding="utf-8"))
        stage2_raw_count += len(recs)
        for r in recs:
            bv = str(r.get("bvid") or "").strip()
            if not bv or bv in by_bvid:
                continue
            cat = str(r.get("reject_category") or "").strip()
            reason = str(
                r.get("reject_reason_visual")
                or r.get("visual_defect_reason")
                or r.get("reject_reason")
                or ""
            ).strip()
            dur = r.get("duration_sec")
            raw_ref = raw_meta_by_bvid.get(bv, {})
            views_val = int(r.get("views") or raw_ref.get("views") or 0)
            lr_val = round(float(r.get("like_rate") or raw_ref.get("like_rate") or 0.0), 5)
            likes_val = int(r.get("likes") or raw_ref.get("likes") or 0)
            if likes_val == 0 and views_val > 0 and lr_val > 0:
                likes_val = int(round(views_val * lr_val))
            entry = {
                "bvid": bv,
                "url": str(r.get("url") or f"https://www.bilibili.com/video/{bv}"),
                "track": track,
                "title": str(r.get("title") or "").strip(),
                "vtuber": str(r.get("vtuber") or "").strip(),
                "uploader": str(r.get("uploader") or "").strip(),
                "duration_sec": int(round(float(dur))) if dur is not None else None,
                "views": views_val,
                "likes": likes_val,
                "like_rate": round(likes_val / views_val, 5) if views_val > 0 else lr_val,
                "reject_stage": "visual_frame_audit",
                "reject_category_raw": cat,
                "reject_bucket": classify_reject_bucket("visual_frame_audit", cat, reason, dur),
                "reject_reason": reason,
                "frame_sheet_path": str(r.get("frame_sheet_path") or "").strip() or None,
                "cuts_per_min": round(float(r["cuts_per_min"]), 2) if r.get("cuts_per_min") is not None else None,
                "silence_ratio": round(float(r["silence_ratio"]), 4) if r.get("silence_ratio") is not None else None,
            }
            # Visual frame audit is richer than metadata prescreen if ever duplicated
            rej_by_bvid[bv] = entry

    for r in secondary_rejections:
        if r["bvid"] not in by_bvid:
            rej_by_bvid[r["bvid"]] = r

    rej_list = sorted(
        rej_by_bvid.values(),
        key=lambda x: (0 if x["reject_stage"] == "visual_frame_audit" else 1, track_order.get(x["track"], 9), -x["views"]),
    )

    # 3. Write unified datasets
    OUT_HQ.write_text(json.dumps(hq_list, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_REJ.write_text(json.dumps(rej_list, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. Compute comprehensive quantitative statistics
    total_hq = len(hq_list)
    total_rej = len(rej_list)
    rej_stage_counts = Counter(r["reject_stage"] for r in rej_list)
    rej_bucket_counts = Counter(r["reject_bucket"] for r in rej_list)
    rej_stage2_bucket_counts = Counter(r["reject_bucket"] for r in rej_list if r["reject_stage"] == "visual_frame_audit")
    rej_stage1_bucket_counts = Counter(r["reject_bucket"] for r in rej_list if r["reject_stage"] == "metadata_prescreen")

    track_stats = {}
    for t, cat, _ in TRACK_FILES:
        sub = [x for x in hq_list if x["track"] == t]
        hd_sub = [x for x in sub if x["cuts_per_min"] is not None]
        sr_sub = [x for x in sub if x["silence_ratio"] is not None]
        track_stats[t] = {
            "category": cat,
            "count": len(sub),
            "pct": round(len(sub) / total_hq * 100, 1),
            "hd_count": sum(1 for x in sub if x["visual_source"] == "hd_stream_frames"),
            "videoshot_count": sum(1 for x in sub if x["visual_source"] == "bilibili_videoshot"),
            "duration_median": round(statistics.median([x["duration_sec"] for x in sub]), 1),
            "views_median": int(statistics.median([x["views"] for x in sub])),
            "like_rate_median_pct": round(statistics.median([x["like_rate"] for x in sub]) * 100, 2),
            "like_rate_mean_pct": round(statistics.mean([x["like_rate"] for x in sub]) * 100, 2),
            "coin_rate_median_pct": round(statistics.median([x["coin_rate"] for x in sub]) * 100, 2),
            "fav_rate_median_pct": round(statistics.median([x["fav_rate"] for x in sub]) * 100, 2),
            "danmaku_per_min_median": round(statistics.median([x["danmaku_per_min"] for x in sub]), 1),
            "cpm_n": len(hd_sub),
            "cpm_median": round(statistics.median([x["cuts_per_min"] for x in hd_sub]), 2) if hd_sub else None,
            "cpm_mean": round(statistics.mean([x["cuts_per_min"] for x in hd_sub]), 2) if hd_sub else None,
            "silence_median_pct": round(statistics.median([x["silence_ratio"] for x in sr_sub]) * 100, 2) if sr_sub else None,
            "silence_mean_pct": round(statistics.mean([x["silence_ratio"] for x in sr_sub]) * 100, 2) if sr_sub else None,
        }

    # Duration buckets
    dur_buckets = [
        ("<60s", 0, 59),
        ("60~119s", 60, 119),
        ("120~179s", 120, 179),
        ("180~299s", 180, 299),
        ("300~599s", 300, 599),
        (">=600s", 600, 9999),
    ]
    dur_bucket_stats = []
    for label, lo, hi in dur_buckets:
        sub = [x for x in hq_list if lo <= x["duration_sec"] <= hi]
        if sub:
            dur_bucket_stats.append({
                "bucket": label,
                "count": len(sub),
                "pct": round(len(sub) / total_hq * 100, 1),
                "views_median": int(statistics.median([x["views"] for x in sub])),
                "like_rate_median_pct": round(statistics.median([x["like_rate"] for x in sub]) * 100, 2),
                "coin_rate_median_pct": round(statistics.median([x["coin_rate"] for x in sub]) * 100, 2),
                "fav_rate_median_pct": round(statistics.median([x["fav_rate"] for x in sub]) * 100, 2),
            })

    # Overall HD FFmpeg stats + comparison against visually rejected HD samples
    all_cpm = [x["cuts_per_min"] for x in hq_list if x["cuts_per_min"] is not None]
    all_sr = [x["silence_ratio"] for x in hq_list if x["silence_ratio"] is not None]
    high_lr_hq = [x for x in hq_list if x["like_rate"] >= 0.08 and x["cuts_per_min"] is not None]
    mid_lr_hq = [x for x in hq_list if x["like_rate"] < 0.05 and x["cuts_per_min"] is not None]
    rej_cpm = [r["cuts_per_min"] for r in rej_list if r["reject_stage"] == "visual_frame_audit" and r.get("cuts_per_min") is not None]
    rej_sr = [r["silence_ratio"] for r in rej_list if r["reject_stage"] == "visual_frame_audit" and r.get("silence_ratio") is not None]

    # Visual craft distributions
    cold_open_dist = Counter(x["cold_open_bucket"] for x in hq_list)
    ui_dist = Counter(x["ui_strategy_bucket"] for x in hq_list)
    genre_dist = Counter(x["genre_archetype"] for x in hq_list)
    sub_feat_counts = Counter()
    cam_feat_counts = Counter()
    for x in hq_list:
        for k, v in x["subtitle_features"].items():
            if v:
                sub_feat_counts[k] += 1
        for k, v in x["camera_fx_features"].items():
            if v:
                cam_feat_counts[k] += 1

    # Genre archetype detailed stats
    genre_stats = {}
    for g, cnt in genre_dist.most_common():
        sub = [x for x in hq_list if x["genre_archetype"] == g]
        sub_cpm = [x["cuts_per_min"] for x in sub if x["cuts_per_min"] is not None]
        sub_sr = [x["silence_ratio"] for x in sub if x["silence_ratio"] is not None]
        top_ex = sorted(sub, key=lambda x: (-x["like_rate"] * math.log10(max(x["views"], 10))))[:4]
        genre_stats[g] = {
            "count": cnt,
            "pct": round(cnt / total_hq * 100, 1),
            "duration_median": round(statistics.median([x["duration_sec"] for x in sub]), 1),
            "views_median": int(statistics.median([x["views"] for x in sub])),
            "like_rate_median_pct": round(statistics.median([x["like_rate"] for x in sub]) * 100, 2),
            "coin_rate_median_pct": round(statistics.median([x["coin_rate"] for x in sub]) * 100, 2),
            "cpm_median": round(statistics.median(sub_cpm), 2) if sub_cpm else None,
            "silence_median_pct": round(statistics.median(sub_sr) * 100, 2) if sub_sr else None,
            "top_examples": [(e["bvid"], e["vtuber"], e["title"], e["views"], round(e["like_rate"]*100, 2), e["duration_sec"], e["cuts_per_min"]) for e in top_ex],
        }

    # Style tags & title patterns & emotion words
    style_tag_counter = Counter()
    title_pattern_counter = Counter()
    vtuber_counter = Counter()
    uploader_counter = Counter()
    for x in hq_list:
        for t in x["style_tags"]:
            style_tag_counter[t] += 1
        if x["title_pattern"]:
            title_pattern_counter[x["title_pattern"]] += 1
        vtuber_counter[x["vtuber"]] += 1
        uploader_counter[x["uploader"]] += 1

    # Title punctuation & power keywords
    title_signals = {
        "双引号原话金句(「」/“”/\"\")": sum(1 for x in hq_list if re.search(r'[“”"「」『』]', x["title"])),
        "方括号主播/IP标签(【】)": sum(1 for x in hq_list if re.search(r'【.+?】', x["title"])),
        "感叹号/问号强情绪(!！?？)": sum(1 for x in hq_list if re.search(r'[!！?？]', x["title"])),
        "具体数字/量化锚点(如3秒/8毛/15人)": sum(1 for x in hq_list if re.search(r'\d+', x["title"])),
        "爆梗/反差情绪词(破防/崩溃/红温/逆天/地狱/爆典/抽象/社死/难绷/绷不住/急了/尖叫)": sum(
            1 for x in hq_list if re.search(r'破防|崩溃|红温|逆天|地狱|爆典|抽象|社死|难绷|绷不住|急了|尖叫|吓哭|笑死|离谱|炸裂|顶级', x["title"])
        ),
        "含SC/弹幕互动诱因(SC/sc/弹幕/提问箱/榜一/舰长)": sum(
            1 for x in hq_list if re.search(r'sc|SC|弹幕|提问箱|榜一|舰长|粉丝|观众', x["title"])
        ),
    }

    # Year distribution
    pub_years = Counter(x["pubdate"][:4] for x in hq_list if x.get("pubdate"))

    summary = {
        "counts": {
            "total_evaluated_unique_bvids": total_hq + total_rej,
            "stage1_metadata_rejected_raw": stage1_raw_count,
            "stage2_visual_rejected_raw": stage2_raw_count,
            "visual_audited_total_raw": sum(raw_loaded_per_track.values()) + stage2_raw_count,
            "hq_before_dedup": sum(raw_loaded_per_track.values()),
            "cross_track_dedup_removed": len(dedup_events),
            "secondary_audit_rejected": len(secondary_rejections),
            "final_hq_unique_count": total_hq,
            "final_rejected_unique_count": total_rej,
            "final_rejected_by_stage": dict(rej_stage_counts),
            "hd_stream_measured_count": sum(1 for x in hq_list if x["visual_source"] == "hd_stream_frames"),
            "videoshot_count": sum(1 for x in hq_list if x["visual_source"] == "bilibili_videoshot"),
            "unique_vtubers": len(vtuber_counter),
            "unique_uploaders": len(uploader_counter),
            "million_view_clips": sum(1 for x in hq_list if x["views"] >= 1_000_000),
            "high_like_rate_ge_8pct": sum(1 for x in hq_list if x["like_rate"] >= 0.08),
            "high_like_rate_ge_5pct": sum(1 for x in hq_list if x["like_rate"] >= 0.05),
        },
        "dedup_events": dedup_events,
        "track_stats": track_stats,
        "overall_distributions": {
            "duration_sec": summarize_dist([x["duration_sec"] for x in hq_list]),
            "views": summarize_dist([x["views"] for x in hq_list]),
            "likes": summarize_dist([x["likes"] for x in hq_list]),
            "like_rate": summarize_dist([x["like_rate"] for x in hq_list]),
            "coin_rate": summarize_dist([x["coin_rate"] for x in hq_list]),
            "fav_rate": summarize_dist([x["fav_rate"] for x in hq_list]),
            "danmaku_per_min": summarize_dist([x["danmaku_per_min"] for x in hq_list]),
            "cuts_per_min_hq": summarize_dist(all_cpm),
            "silence_ratio_hq": summarize_dist(all_sr),
            "cuts_per_min_high_lr_ge8pct": summarize_dist([x["cuts_per_min"] for x in high_lr_hq]),
            "silence_ratio_high_lr_ge8pct": summarize_dist([x["silence_ratio"] for x in high_lr_hq if x["silence_ratio"] is not None]),
            "cuts_per_min_mid_lr_lt5pct": summarize_dist([x["cuts_per_min"] for x in mid_lr_hq]),
            "silence_ratio_mid_lr_lt5pct": summarize_dist([x["silence_ratio"] for x in mid_lr_hq if x["silence_ratio"] is not None]),
            "cuts_per_min_visual_rejected": summarize_dist(rej_cpm),
            "silence_ratio_visual_rejected": summarize_dist(rej_sr),
            "hq_zero_silence_pct": round(sum(1 for s in all_sr if s <= 0.001) / max(len(all_sr), 1) * 100, 1),
            "hq_silence_le_3_5pct": round(sum(1 for s in all_sr if s <= 0.035) / max(len(all_sr), 1) * 100, 1),
        },
        "duration_buckets": dur_bucket_stats,
        "rejection_breakdown": {
            "all_unique": dict(rej_bucket_counts.most_common()),
            "stage1_metadata": dict(rej_stage1_bucket_counts.most_common()),
            "stage2_visual": dict(rej_stage2_bucket_counts.most_common()),
        },
        "visual_craft_stats": {
            "cold_open_bucket": {k: {"n": v, "pct": round(v / total_hq * 100, 1)} for k, v in cold_open_dist.most_common()},
            "ui_strategy_bucket": {k: {"n": v, "pct": round(v / total_hq * 100, 1)} for k, v in ui_dist.most_common()},
            "subtitle_features": {k: {"n": v, "pct": round(v / total_hq * 100, 1)} for k, v in sub_feat_counts.most_common()},
            "camera_fx_features": {k: {"n": v, "pct": round(v / total_hq * 100, 1)} for k, v in cam_feat_counts.most_common()},
        },
        "genre_archetypes": genre_stats,
        "title_signals": {k: {"n": v, "pct": round(v / total_hq * 100, 1)} for k, v in title_signals.items()},
        "top_style_tags": style_tag_counter.most_common(25),
        "top_title_patterns": title_pattern_counter.most_common(15),
        "pub_years": dict(sorted(pub_years.items())),
    }

    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
