# 旧切片诊断、去 AI 味重设计与极速精修模式

当用户反馈已有切片或首版样片存在“AI 味重”、“像流水账/节奏太赶”、“音头音尾截断或消音”、“字体丑/不贴画风”或“分镜乱”时，按以下 11 项病灶对照根治，切忌在错误模板上打补丁。

## 一、十一大实证病灶与根治处方

| # | 常见病灶表现 | 真实根因 | 根治处方 |
| :--- | :--- | :--- | :--- |
| 1 | **浮窗文案一眼 AI** | `四字标签+大字+(括号解说)` 三段式模板或 `当场破防/老板震怒` 套话；或纯背景自我介绍右侧无故弹窗重复口播 | 清空 `punchline_cards` 的 `tag`/`sub`；短片或已有完整字幕的自我介绍直接设 `punchline_cards: []` |
| 2 | **字体生硬、缺字或画风割裂** | 商用黑体过硬、句句 `highlight_words` 染黄；或盲用默认圆体配冷雅御姐（显幼态） / 仓耳配无厘头搞笑（不够逗） | 按风格选字（搞笑 `站酷快乐体`/`得意黑`、温柔日常 `仓耳渔阳体`/`霞鹜漫黑`、冷雅衬线/明朝）；用 `media_tools.py check-font` 实测零缺字；清空 `highlight_words: []` |
| 3 | **字幕与直播间 UI / 项链撞车** | 未看标尺帧盲目 `smart_lift_sub` 撞粉丝牌；或竖屏近景压到领口/珍珠项链 | 跑 `inspect-frames` 测真实 `MarginV`，贴底或避让饰品，配合 `soft_bottom_vignette` |
| 4 | **弹幕/SC 像假 UI 或有双影** | 代码画深色毛玻璃气泡，或裁切帧带礼物光斑且左侧原弹幕重影 | 用 `inspect-frames --roi` 选无光斑干净帧，`crop_box` + `accent: "clean"` + `spotlight_backdrop: "left_blur"` |
| 5 | **剧情像流水账、碎片化赶场** | 为求“紧凑”把 90s 切成十几个碎段，把笑点发酵与名场面复读切死 | 改用“立 Flag → 现世报 → 洗脑/反转”三幕长切结构，核心名场面整段一刀不剪保留，设 `preserve_comedic_pause: true` |
| 6 | **音头音尾被截、句间喘不过气** | 切点紧贴 ASR 字边界、`crossfade_ms=30` 吃尾音、向下扩展器削弱呼吸 | `snap-cuts` 吸附 `<-34 dB` 静音谷；`crossfade_ms` 降至 `14`；保持温和软门限 `-10 dB` 并检查 `boundary_diagnostics` |
| 7 | **带歌杂谈高音被吞 / 句间哭喊消音** | `selective_v7` 吞细声线，或 `vocal_sfx_windows` 未标注导致哭喊被双层压低 `-20 dB` | 切 `--mode uvr5_roformer --force`（并行双分支 + `orig_48k` 零漂移），将哭喊/爆笑区间写入 `vocal_sfx_windows` 并用 `audio-preview` 实听验证 |
| 8 | **错听错字（同音脑补）** | SenseVoice 在情绪激动/唱词时将 `弹幕→大舞台`、`赌徒→赌托`、`两张→三张` | 导出 `audio-preview` 对数字、黑话、哭腔句逐句实听，对照 `transcript` 逐字修订 |
| 9 | **运镜抽搐或静默失效** | 线性爬行、切点前 `0.2s` 缩回 `1.0x`；或自定义脚本在 FFmpeg `crop` 中用动态 `w/h` 表达式导致完全没缩放 | 改 `cut_zoom` 或 `smoothstep`（`release_s: 0`）；自写滤镜一律用 `scale=...:eval=frame` + 固定宽高 `crop(x/y)`，QA 对比前后帧验证 |
| 10 | **歌切 PV 分镜高频闪跳或留旧歌词** | 副歌每 2 秒硬切宽银幕与分屏，或 `find_active_line(t)` 句间空隙回落默认版式 | 宏观 `sections` 与单句歌词彻底解耦；副歌锁定稳定大框架；PV 裁切框收紧彻底切除原画面旧歌词 |
| 11 | **音效叠响、BGM 单调或失署名** | 1 分钟塞 10+ 合成音效、间距 `<120ms`、单曲合成 BGM 单调 | 精简至 `2~5` 枚轻音效（`0.24~0.34`）；改用 `assets/bgm/library/` 成品多幕切歌并填 `attribution` |

---

## 二、分层极速迭代路径（避免盲目全量重渲）

1. **仅改视觉层**（改字幕错字、换字体、调 `crop_box`/贴纸/`camera_cues`、改章节；**未改 `segments` 切点与混音**）：
   ```powershell
   python "<本技能目录>/scripts/run_vclip.py" audit "work/<录播>/director_script.json"
   python "<本技能目录>/scripts/run_vclip.py" hq-render "work/<录播>/director_script.json" --recomposite-only
   ```
   数秒复用 `1080p纯净无字幕.mp4` 出新片并自动刷新 `bilibili_meta.md`（如需定位具体画面 bug 可临时加 `--qa-frames`，声画异常可用 `media_tools.py audio-preview` 试听排查）。修完直接交付并再次触发满意度收集。
2. **仅改音效 / BGM 曲目 / 断电区间**（未改 `segments` 起止秒数）：
   先跑 `mix`，再跑 `hq-render --recomposite-only`。
3. **改了 `segments` 切点、吸附了静音谷或重做人声分离**：
   跑完整 `hq-pipeline`（或重跑自定义合成流水线），确保 `jianying_pack/` 的净片、分轨 WAV 与双轨 SRT 100% 同步刷新。
