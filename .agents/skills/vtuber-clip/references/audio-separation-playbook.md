# 直播全形态音频工程与人声分离避坑手册

虚拟主播成片翻车最集中的环节在音频：**带歌杂谈吞哭腔高音**、**纯干声误跑分离伤齿音**、**歌切伴奏被破坏**、**切点硬切截断音头音尾**、以及 **MP4 seek 造成两秒音画漂移**。请先按决策树定路线，再执行混音与实听验收。

---

## 1. 五路音频决策树（先判定原片音频性质）

| 原片音频形态 | 推荐工具与模式 | 严禁操作 | 目标响度与关键参数 |
| :--- | :--- | :--- | :--- |
| **带人声演唱 BGM 的杂谈/游戏录播** | `vclip vocals <script.json> --mode uvr5_roformer` | 禁止对 MP4 `-ss` 局部 seek 提音；禁止只取 `dbs_speech` 吞哭喊 | `-15.5 LUFS`、`TP <= -1.0 dBTP`、`crossfade_ms: 14` |
| **纯器乐轻背景 / 轻微环境底噪杂谈** | `vclip vocals <script.json> --mode hdemucs` | 无需加载二级说话声分离 | `-15.5 LUFS`、温和 `enable_cue_gate` |
| **纯干声录播 / 独立干声台本读文** | 跳过分离，直接 `polish_vocals_clean`（80Hz 高通+轻压+限幅；深夜近讲可加 ~6% 暖室混响） | **严禁跑 `uvr5_roformer` / `selective_v7` / `hdemucs`**（损伤清亮齿音与耳运气声） | `-15.5 LUFS`，近讲独白关闭激进噪声门 |
| **翻唱歌切 / 特效 PV** | **保留原片完整立体声（人声+伴奏）**；`HDemucs` 仅作 FunASR 对齐、BPM 包络与剪映参考轨 | **严禁拿分离人声替换原唱伴奏** | `-14.5 LUFS`（Hi-Res 版需真 `24-bit/48kHz` ALAC/FLAC/WAV） |
| **中段插入外部参考视频（B-roll）** | 探测原响度 → `_two_pass_loudnorm` 降压拉齐后按精确采样点拼接 | 严禁直接拼接平台高响度原音（常见 `-7 LUFS` 炸耳） | `-15.5 LUFS / -1.2 dBTP`，插播段静音主播 BGM |

---

## 2. `uvr5_roformer` 并行双分支原理（带歌杂谈标准解法）

旧版串行路线（先 `HDemucs` 剥伴奏再把纯人声喂给 `DBS-BSRNN-DnR`）会导致两大隐患：① `DBS` 失去伴奏上下文后把歌手唱声误判为 `speech` 漏进干声；② `MP4` 关键帧 seek 提音可造成高达 **`2.14s`（102,720 samples）** 错位漂移。

现行 `uvr5_roformer` 采用以下四步黄金管线：
1. **全片顺序提取 `orig_48k.wav`**：一次性顺序解码导出 48kHz 无损原始混音缓存，后续只按精确采样索引切片，彻底消除 MP4 seek 漂移（严格区分 `orig_48k.wav` 与旧缓存 `vocals_raw.wav`）。
2. **Stage 1（`UVR5 BS-RoFormer` 局部窗口推理）**：在 `director_script` 活跃区间（`±5s`）剥离伴奏乐器，完整保留高音呐喊、哭腔与大笑泛音。
3. **Stage 2（并行 `DBS-BSRNN-DnR` + 80ms 帧级防吞回补）**：
   - **并行喂入含完整伴奏的 `orig_48k`**，让 `DBS` 借助乐器上下文将背景歌手演唱彻底踢进 `music` 轨（句间停顿压低可达 `-26 dB`）；
   - 对 **`curated_cues`** 与 **`vocal_sfx_windows`** 内的每 80ms 帧（40ms 步长）实时对比 Stage 1 与 Stage 2 能量，一旦跌落超过 `-5.0 dB`（情绪窗口 `-3.5 dB`），自动余弦平滑回补 Stage 1 `BS-RoFormer` 高保真音色。
4. **Stage 3（`polish_vocals_transparent` 透明润色）**：关闭向下扩展器，仅做温和 EQ 与软限幅，输出 `vocals_uvr5_clean.wav` 与 `vocal_qa_report.json`（确认所有台词 `delta_db` 平稳，句间 `gap_diagnostics` 充分压净）。

---

## 3. 防截音头音尾、句间情感保护与多幕成品配乐

1. **切点静音谷与 `crossfade_ms: 14`**：
   - 所有粗切点必须先运行 `media_tools.py snap-cuts` 寻找前后 `±0.45s` 内 `<-34 dB` 真实静音谷；
   - 段间 `crossfade_ms` 设为 `12~16`（默认 `14`），避免 `30ms+` 重叠吃掉辅音音头或词尾韵母；
   - 运行 `vclip mix` 后核查 `audio_hq_mix/mix_report.json` 的 `boundary_diagnostics`，确保 `onset_clip_risk` 与 `tail_clip_risk` 全为 `false`。
2. **`vocal_sfx_windows` 双端保护**：
   - 句间大哭、抽泣、爆笑、长吸气（无字幕但属戏剧核心）**必须**填入顶层 `vocal_sfx_windows: [{"src_start": ..., "src_end": ..., "weight": 1.0}]`。
   - 分离回补与混音 `_apply_cue_soft_gate`（底噪 `-10.0 dB`）都会跳过并保护这些区间，杜绝句间消音。
3. **多幕成品 BGM 切换（`bgm_tracks`）**：
   - 优先从 `assets/bgm/library/` 挑选真实无版权成品曲（或联网取 CC BY 4.0 / 甘茶の音楽工房 / PeriTune 免费可商用曲），通过 `bgm_tracks` 按 `from_segment` / `to_segment` 分幕切换情绪并填好 `license` / `attribution`，渲染器会自动写入 `bilibili_meta.md`。
   - 电平参考：日常杂谈 `speech: -19.5 / pause: -15.0 dB`；快节奏爆梗 `-21.0 / -16.5 dB`。

---

## 4. 按需实听排障工具（仅用户反馈异常后启用）

平时出片以 `vocal_qa_report.json` 与 `mix_report.json` 数值通过为准，直接交付给用户人工检查；**仅当用户试听成片后反馈某处存在错字、吞字或句间消音时**，再跑以下定向排障命令精准定位：
```powershell
python "<本技能目录>/scripts/media_tools.py" audio-preview "work/<录播>/director_script.json" --spans "问题起始秒-结束秒"
```
导出轻量 MP3 后用 `read_file` 重点复听两类问题：
1. **高风险台词句**：含**数字**（如“两张”vs“三张”）、**圈内黑话**（`SC`/`弹幕`/`大舞台`）或**哭腔/极快语速**片段，对照原声逐字纠偏；
2. **句间高能情绪间隙**：`curated_cues` 之间的哭喊、吸气与 BGM 切换点，排查是否漏填 `vocal_sfx_windows` 导致衰减。
