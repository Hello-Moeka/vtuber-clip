# 旧切片去 AI 味重设计与极速精修工作流

当用户反馈已有切片“AI 味重”、“节奏太赶/复读多”、“运镜生硬突兀”、“音效太吵”、“弹幕气泡假”或“主人声被吞”时，按以下诊断表一次性根除病灶，切忌在错误模板上打补丁。

## 1. 八大常见病灶与根治处方

| 常见病灶表现 | 真实根因 | 根治处方 |
| :--- | :--- | :--- |
| **浮窗文案一眼 AI** | 使用了 `四字总结 + 大字 + (括号解说)` 三段式模板或 `当场破防/老板震怒/彻底破案` 套话 | 清空 `punchline_cards` 的 `tag` 与 `sub`（只留单行短梗如 `工资 -50`），或短片直接设 `punchline_cards: []` |
| **字幕模板感强、显机械** | 商用黑体过硬 + 每句话都有黄色 `highlight_words` 局部跳色 | 换圆润手写感字体（`仓耳渔阳体-W05.ttf` / `LXGWMarkerGothic-Regular.ttf`），清空 `highlight_words: []`，仅暴言句加 `emotion: "rage"` |
| **字幕与直播间挂件撞车** | 未看标尺帧盲目启用 `smart_lift_sub` 把字幕抬到了粉丝牌高度 | 跑 `inspect-frames` 读右侧 `MarginV` 标尺，改用 `native_full` + 精确 `subtitle_margin_v` + `soft_bottom_vignette` |
| **弹幕展示像假造 UI** | 用代码画了深色毛玻璃合成聊天气泡，且与原左侧弹幕列双影打架 | 改为 `crop_image` + `crop_box` 直接截取左侧真实弹幕放大，`accent: "clean"` 白边软阴影 + `"spotlight_backdrop": "left_blur"` |
| **运镜抽搐、来回拉扯** | 线性折线推镜 + 在硬切前 `0.2s` 匆忙缩回 `1.0x` + 7~8 秒推一次 | 减至 `3~4` 处运镜；改用 `cut_zoom` 切点直切稳态近景，或 `smoothstep` 推近设 `release_s: 0` 保持到切镜点 |
| **音效浑浊吵闹、BGM 卡顿** | 1 分钟塞了 10+ 个合成音效（含电子味重的 `crow`/`alarm`）、两音效相距 `<100ms`、BGM 断电 3 次 | 删减至 `3~5` 个干净音效（`pop`/`bonk`/`boom`/`whoosh`，音量 `0.24~0.34`），去掉 `crow`/`alarm`，BGM 断电最多留 `1` 处 |
| **讲话像机关枪或原地复读** | 保留了主播连喊 4 遍的同义句，且把句间笑声/换气切得太死 | 删去多余复读只留两级情绪递进；相邻同话题段合并为 `10~15s` 长段并设 `preserve_comedic_pause: true` |
| **去伴奏后高音呐喊被吞** | `DBS-BSRNN-DnR` 把高音破音/大笑分进了 `sfx` 轨，单取 `speech` 导致哑音 | 重跑 `vclip vocals director_script.json --mode selective_v7 --force`，检查 `vocal_qa_report.json` 自动回补结果 |

## 2. 分层极速迭代策略（避免重复全量编码）

重修时根据改动层级选择最快路径：
1. **仅改视觉层**（改字幕错字、换字体/描边、改弹幕 `crop_box`、删花字卡片、调贴纸或调 `camera_cues`；**未改 `segments` 起止秒数与音频**）：
   ```powershell
   python "<本技能目录>/scripts/run_vclip.py" audit "work/<录播>/director_script.json"
   python "<本技能目录>/scripts/run_vclip.py" hq-render "work/<录播>/director_script.json" --recomposite-only
   ```
   直接复用已渲染的 `jianying_pack/*_1080p纯净无字幕.mp4` 与 `master_mix.wav`，数秒即可出新片并抽取 `qa_frames/` 复验。
2. **改了音效 / BGM 电平 / 断电区间**（未改 `segments` 起止秒数，人声无需重分离）：
   先跑 `mix` 再跑 `hq-render --recomposite-only`。
3. **改了 `segments` 剪辑切点或重做了人声分离**：
   跑完整 `hq-pipeline`（若已有全片 `vocals_raw.wav` 缓存，分段 `selective_v7` 仅重算目标切片区间，速度依然很快），确保 `jianying_pack/` 内的纯净底片、双轨 SRT 与分轨 WAV 100% 同步刷新。
