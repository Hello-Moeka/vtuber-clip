# 单点杂谈与三幕强反差喜剧精剪模式（16:9，35s ~ 140s）

适用于主播围绕单一事件吐槽、破防、嘴瓢、弹幕对线，或包含清晰起承转合的强反差喜剧片段。

## 1. 两种子结构选择（忌把强情绪剪成流水账）

1. **短单点爆梗（35s ~ 90s，`hook_mode: "direct_entry"`）**
   - 严禁在片头硬塞 4~6 秒“高能预告”剧透结局包袱。
   - 补齐 `1.5~3s` 自然前因引子（触发点 → 弹幕起哄 → 破防反击），绝不没头没尾半句切入。
2. **三幕强反差喜剧（100s ~ 140s，典型节奏如“立 Flag → 现世报+SC贴脸+秒变脸 → 30s 一刀不剪洗脑绝杀”）**
   - **警惕过度碎剪**：切勿为了“紧凑”把 90 秒塞进 11+ 个碎片段导致像赶场播报。情绪铺垫、崩溃哭喊和魔性复读名场面（如连续洗脑嘴瓢 20~30s）应**整段一刀不剪保留**，让喜剧张力充分发酵。
   - 正常口播段可合并为 `8~16s` 连贯长段并开启 `"preserve_comedic_pause": true`。

## 2. 切点静音谷与防吞人声音频链

1. **切点必须吸附真实静音谷**
   - 禁止贴着 ASR 字边界硬切（ASR 滞后于真实辅音音头且未留尾音气口）。先用 `media_tools.py snap-cuts` 扫描切点前后 `±0.45s` 内 `<-34 dB` 的真实静音谷微调 `start/end`；
   - 段间 `crossfade_ms` 统一设 **`12~16`（推荐 `14`）**，严禁使用 `30ms+` 吃掉音头音尾。
2. **人声分离与非言语哭喊保护**
   - 原片含带人声 BGM 时，使用 `--mode uvr5_roformer`（并行双分支 `BS-RoFormer` + `DBS-BSRNN-DnR(orig_48k)` + `orig_48k.wav` 样本零漂移切片）。
   - **必须标注 `vocal_sfx_windows`**：凡句间无字幕的崩溃大哭、倒吸凉气、尖叫或爆笑，必须写入 `vocal_sfx_windows`，引擎会在分离回补与软门控（`-10 dB`）两端同步保护，杜绝句间消音。
   - 原片确认为纯净干声（无 BGM）时，跳过分离直接轻润色；纯器乐轻背景可用 `hdemucs`。
3. **成品多幕 BGM 切换（优先于单调合成循环）**
   - 优先从 `assets/bgm/library/` 选用无版权成品配乐，或联网下载明确许可（如 CC BY 4.0）的曲目，通过 `bgm_tracks` 按幕次切换情绪（例如：`Fluffing_a_Duck.mp3` 搞怪立 Flag → `Sad_Trio.mp3` 悲情反差 → `Monkeys_Spinning_Monkeys.mp3` 魔性洗脑），并填好 `license` 与 `attribution` 供 `bilibili_meta.md` 自动落盘。
   - 1 分钟内短片音效 `2~5` 枚轻音量（`0.24~0.34`）、`bgm_dropouts` `0~1` 次；三幕剧可在转折暴言处放 `1~2` 次断电。

## 3. 构图、真实弹幕/SC 截图与字幕节奏

1. **原画全景与精准避让**：运行 `inspect-frames` 核对底部粉丝牌/桌宠高度后再定 `subtitle_margin_v`（例如贴底 `40` 配 `"soft_bottom_vignette": true`），不要盲目 `smart_lift_sub` 撞到铭牌。
2. **真实弹幕 / SC 聚光灯**：主播念弹幕或读 SC 破防时，用 `inspect-frames --at ... --roi ...` 寻找无全屏礼物光斑的干净原帧，填 `crop_image` + `crop_box` + `"accent": "clean"` + `"spotlight_backdrop": "left_blur"`，绝不伪造网页气泡。
3. **字体与情绪变色**：按主播与片段风格从梯队选字（温柔日常：`仓耳渔阳体-W05` / 霞鹜漫黑；搞怪整活：`站酷快乐体` / `得意黑`），跑 `media_tools.py check-font` 验零缺字。全部 `curated_cues` 的 `highlight_words` 设 `[]`，仅真正红温破音句设 `"emotion": "rage"`；`bw_freeze` 区间跨句需拆分或标 `"style": "MainBW"`。
4. **极速直出交付与满意度收集**：跑完 `hq-pipeline` / `hq-render` 且程序化报告（`audit` / `vocal_qa_report` / `mix_report`）数值达标后，**不抽 QA 帧、不强制跑 `audio-preview` 前审**，直接展示成片给用户人工验收并在同回合附带满意度收集（仅用户反馈具体秒数错听或消音时再用 `audio-preview` 定点排查）。
