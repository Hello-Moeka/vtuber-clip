# `director_script.json`（v3 / v7 旗舰版）与主播档案 Schema 参考

`vclip` 旗舰渲染管线（`audit` / `vocals` / `mix` / `hq-render` / `hq-pipeline`）统一以 `director_script.json` 为单一事实来源（Single Source of Truth），所有子模块严格按 `30fps` 帧边界与 `48kHz` 采样点映射，保证成片与剪映工程包 `0.0 ms` 累积音画漂移。

---

## 1. 顶层结构速查模板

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
  "alt_titles": [
    "备选标题 1",
    "备选标题 2"
  ],
  "cover_text": "封面主大字\n第二行",
  "cover_subtext": "简短副标梗",
  "summary": "投稿简介正文……",
  "tags": ["虚拟主播", "VUP", "B站切片", "搞笑杂谈"],
  "outro_cta": "喜欢这期切片的话别忘了点赞投币收藏三连支持一下主播呀～",
  "pinned_comment": "> 📢 置顶互动引导文案",
  "chapters": [
    { "seg_id": "seg_01", "label": "开场引子" },
    { "seg_id": "seg_03", "label": "高潮反转" }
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
      "end": 171.18,
      "topic": "开场引子",
      "crossfade_ms": 30,
      "preserve_comedic_pause": true,
      "curated_cues": [
        {
          "src_start": 168.55,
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
      "src_end": 171.18,
      "effect": "cut_zoom",
      "intensity": 0.14,
      "anchor": [0.54, 0.45]
    }
  ]
}
```

---

## 2. 关键组件参数详解

### 2.1 `framing`（四种直播间构图模式）
- `"native_full"`：1.0x 原画 1080p 满屏保留直播间氛围（单人杂谈首选）；可叠 `"soft_bottom_vignette": true` 增强贴底字幕对比度。
- `"smart_lift_sub"`：不裁画面，按 `bottom_ui_bar_pct` 自动抬高字幕 `MarginV`（仅当抬高位置确实无粉丝牌/挂件遮挡时使用）。
- `"mild_crop"`：干净无模糊居中放大 `mild_crop_scale`（`1.15~1.22`）切掉杂乱侧边栏。
- `"studio_reframe"`：仅用于底部 `>25%` 巨型白框等极端脏屏，按 `studio_crop_box: [x, y, w, h]` 抠出人物区羽化融合至柔和暗紫背景，配 `use_bottom_scrim: true`。

### 2.2 `curated_cues`（人工精校主字幕）
- 所有时间戳均为**原视频秒数**（`src_start` / `src_end`），必须落在所属 `segment` 的 `[start, end]` 内。
- 单行净汉字数严格 `<= 15`（不含标点）；去掉句末普通逗号与句号，仅保留 `！`、`？`、`？！`、`……` 等情绪标点。
- `emotion`: 默认省略，红温破音句设 `"rage"`（自动切 `MainRage` 大号深红棕描边）；进入 `bw_freeze` 区间会自动切 `MainBW` 炭黑描边。

### 2.3 `danmaku_spotlights`（真实弹幕截图放大）
- `crop_box`: 原图上的 `[x, y, width, height]` 像素坐标（建议用 `vclip inspect-frames` 生成的 `*_ruler.png` 读取）。
- `crop_image`: 预先抽好的干净无光斑原画 PNG 路径（也可省略改填 `crop_src_time` 由渲染器即时抽帧）。
- `accent`: `"clean"`（推荐，纯白细边+柔和投影）、`"gold"` 或 `"pink"`。
- 搭配顶层 `"spotlight_backdrop": "left_blur"` 可在弹出期间自动虚化压暗左侧原弹幕区，消除双影。

### 2.4 `head_props`（轻量手绘头顶贴纸）
- `prop_type`: `"question"`（手绘问号 `?`）或 `"anger"`（手绘破防青筋 `💢`）。
- `pos_x`, `pos_y`: 在 `1920×1080` 成片画布上的左上角像素坐标（通常位于 `face_anchor` 右上方，避开五官）。

### 2.5 `camera_cues`（平滑缓动与切点运镜）
- `effect`:
  - `"cut_zoom"`：在硬切点直接切入稳态近景（`intensity: 0.12 ~ 0.20`），零线性蠕动，最像真人跳切。
  - `"zoom_in"`：三次 `smoothstep` 缓推（`attack_s: 0.35~0.60`，设 `"release_s": 0` 保持到切点不缩回）。
  - `"punch_zoom"`：爆点快速推近（`intensity: 0.25 ~ 0.65`，`attack_s: 0.08~0.14`）。
  - `"roi_zoom"`：局部特写（最高支持 `3.2x`）。
  - `"bw_freeze"`：高反差黑白暗角强调（全片 `<= 2` 次），自动同步炭黑字幕描边。
  - `"shake"`：短促震动（`0.35~0.65s`，全片 `<= 2` 次）。

### 2.6 `sfx_cues`（内置 13 枚合成/采样音效键名）
- 推荐高频自然键名：`pop`（弹幕/贴纸轻弹）、`bonk`（搞笑闷敲）、`boom`（结尾暴言落点）、`whoosh`（冷开场转场）、`wooden_fish`（功德木鱼）、`ding`（灵光一闪）、`shutter`（黑白快门）、`smpte_beep`（消音短哔）。
- 慎用易显电子合成感的键名：`crow`、`alarm`、`record_scratch`（除非极低音量或用户替换了真实采样 WAV）。
