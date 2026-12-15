# `director_script.json`（v3 / v7 旗舰版）Schema 与引擎边界参考

`vclip` 旗舰杂谈管线（`audit` / `vocals` / `mix` / `hq-render` / `hq-pipeline`）以 `director_script.json` 为单一事实来源（Single Source of Truth），所有子模块按 `30fps` 帧边界与 `48kHz` 采样点映射，保证成片与剪映工程包 `0.0 ms` 累积漂移。

> **引擎适用边界说明**：当前 `vclip hq-render` 主干固定输出 **`1920×1080 @ 30fps` 单源视频**。若当前任务属于 **3:4 / 9:16 竖屏**、**外部 B-roll 插播**、**绿幕 Live2D 1080p60 合成** 或 **60fps 特效歌切 PV**，请复用 `vclip` 的 `audit`、`mixer`、`_two_pass_loudnorm`、`hq_overlays` 与 `HQTimeline` 组件，在 `work/<项目>/` 编写对应模式脚本执行，切勿硬改主干尺寸破坏 16:9 回归。

---

## 1. 顶层结构速查模板（含多幕 BGM 与情绪保护窗）

```json
{
  "schema_version": "3.0",
  "hook_mode": "direct_entry",
  "hook_zoom_pulse": false,
  "enable_cue_gate": true,
  "bgm_speech_db": -19.5,
  "bgm_pause_db": -15.0,
  "font_file": "仓耳渔阳体-W05.ttf",
  "subtitle_font_size": 68,
  "subtitle_margin_v": 40,
  "subtitle_outline_width": 5.0,
  "soft_bottom_vignette": true,
  "spotlight_backdrop": "left_blur",
  "video_path": "input/示例录播.mp4",
  "vtuber_name": "示例主播",
  "profile": "example_vtuber",
  "file_prefix": "示例主播_话题简称",
  "short_title": "话题简称",
  "fps": 30.0,
  "timing_mode": "concat_exact_edge_fade",
  "title": "【主播名】B站风格主标题（点出核心冲突与金句）",
  "alt_titles": ["备选标题 1", "备选标题 2"],
  "cover_text": "封面主大字\n第二行",
  "cover_subtext": "简短副标梗",
  "summary": "投稿简介正文……",
  "tags": ["虚拟主播", "VUP", "B站切片", "搞笑杂谈"],
  "outro_cta": "喜欢这期切片的话别忘了点赞投币收藏三连支持一下主播呀～",
  "pinned_comment": "> 📢 欢迎在评论区聊聊最让你绷不住的名场面！",
  "chapters": [
    { "seg_id": "seg_01", "label": "第一幕：自信立 Flag" },
    { "seg_id": "seg_03", "label": "第二幕：现世报崩溃" }
  ],
  "bgm_tracks": [
    {
      "name": "Fluffing a Duck",
      "path": "assets/bgm/library/Fluffing_a_Duck.mp3",
      "from_segment": "seg_01",
      "to_segment": "seg_02",
      "start_offset_s": 0.0,
      "speech_db": -19.5,
      "pause_db": -14.5,
      "crossfade_ms": 180,
      "license": "CC BY 4.0",
      "attribution": "\"Fluffing a Duck\" Kevin MacLeod (incompetech.com) Licensed under Creative Commons: By Attribution 4.0"
    }
  ],
  "framing": {
    "reframe_mode": "native_full",
    "face_anchor": [0.54, 0.45],
    "bottom_ui_bar_pct": 0.0,
    "use_bottom_scrim": false,
    "soft_bottom_vignette": true,
    "spotlight_backdrop": "left_blur",
    "card_position": "right",
    "hook_position": "right"
  },
  "hook": null,
  "segments": [
    {
      "id": "seg_01",
      "start": 168.45,
      "end": 182.18,
      "topic": "自信立 Flag",
      "crossfade_ms": 14,
      "preserve_comedic_pause": true,
      "curated_cues": [
        {
          "src_start": 168.60,
          "src_end": 171.08,
          "text": "把我刚才那段给我切片切出来！",
          "highlight_words": [],
          "emotion": "normal"
        }
      ]
    }
  ],
  "vocal_sfx_windows": [
    { "src_start": 227.70, "src_end": 230.55, "weight": 1.0 }
  ],
  "danmaku_spotlights": [
    {
      "segment_id": "seg_01",
      "src_start": 168.60,
      "src_end": 171.00,
      "user": "观众昵称",
      "text": "真实弹幕原文（同步写入剪映副轨 SRT）",
      "accent": "clean",
      "crop_image": "work/示例录播/preview_frames/inspect_01_169_00s_raw.png",
      "crop_box": [78, 212, 290, 78],
      "scale": 1.85,
      "pos_x": 48,
      "pos_y": 375
    }
  ],
  "head_props": [
    {
      "segment_id": "seg_01",
      "src_start": 169.00,
      "src_end": 170.80,
      "prop_type": "question",
      "pos_x": 1235,
      "pos_y": 210
    }
  ],
  "punchline_cards": [],
  "commentaries": [],
  "bgm_dropouts": [
    {
      "segment_id": "seg_01",
      "src_start": 170.00,
      "src_end": 171.15,
      "fade_out_ms": 45,
      "fade_in_ms": 180,
      "reason": "结尾暴言留白"
    }
  ],
  "sfx_cues": [
    {
      "segment_id": "seg_01",
      "src_time": 168.62,
      "sfx_type": "pop",
      "volume": 0.26,
      "reason": "弹幕截图弹出"
    }
  ],
  "camera_cues": [
    {
      "segment_id": "seg_01",
      "src_start": 168.45,
      "src_end": 182.18,
      "effect": "cut_zoom",
      "intensity": 0.14,
      "anchor": [0.54, 0.45]
    }
  ]
}
```

---

## 2. 关键字段实证要点

1. **`segments[].crossfade_ms`**：推荐设为 **`14`**（`12~16ms` 区间），配合 `media_tools.py snap-cuts` 静音谷起点，消除辅音音头与尾音被吃问题。
2. **`vocal_sfx_windows`**：凡句间无字幕但有崩溃大哭、倒吸凉气、爆笑或撒娇尖叫的高能区间，**必须显式列出**；`uvr5_roformer` 与 `mixer._apply_cue_soft_gate` 都会跳过并保护这些窗口。
3. **`bgm_tracks`**：支持多幕分段切换外部成品配乐（`.mp3/.wav/.flac` 自动转 48kHz stereo）；填写 `license` 与 `attribution` 后，`hq-render`（含 `--recomposite-only`）会自动在 `bilibili_meta.md` 生成配乐版权署名块。
4. **`curated_cues`**：
   - 时间戳为原视频秒数，单行净汉字 `<= 15`，去掉句末普通逗号/句号；
   - `emotion`: 默认省略，破音暴言设 `"rage"`（`MainRage`）；
   - `style`: 当 `bw_freeze` 刚好落在某句中间时，将该句拆分为两段，后半段显式指定 `"style": "MainBW"` 实现字幕同步切炭黑描边。
5. **`framing` 四模式**：`native_full`（全景首选 + `soft_bottom_vignette`）、`smart_lift_sub`（按标尺避让底栏）、`mild_crop`（`1.15~1.22x` 去边栏）、`studio_reframe`（极端脏屏扣人物 + `use_bottom_scrim`）。
6. **`danmaku_spotlights`**：先跑 `inspect-frames --at ... --roi ...` 确认无光斑遮挡，填 `crop_image` + `crop_box: [x, y, w, h]` + `accent: "clean"`，配顶层 `"spotlight_backdrop": "left_blur"` 虚化底层弹幕防双影。
7. **`camera_cues`**：`cut_zoom`（`0.12~0.20` 跳切近景）、`zoom_in`（三次 `smoothstep` 设 `release_s: 0` 不回调）、`punch_zoom`（`0.25~0.65`）、`roi_zoom`（最高 `3.2x`）、`bw_freeze`（`<= 2` 次）、`shake`（`<= 2` 次）。
8. **`sfx_cues`**：推荐 `pop / bonk / boom / whoosh / wooden_fish / ding / shutter / smpte_beep`（音量 `0.24~0.34`）；慎用 `crow / alarm / record_scratch`。
