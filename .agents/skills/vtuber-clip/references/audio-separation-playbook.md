# 直播带歌伴奏人声分离与母带混音避坑手册

虚拟主播杂谈录播最棘手的音频难题是：**主播边放带日文/中文人声演唱的快节奏歌曲边聊天，且聊到破防处经常出现高音呐喊、假音撒娇或大笑**。

## 1. 为什么常规单模型分离会翻车？

1. **单跑 `HDemucs`（器乐/人声四轨分离）**：
   - 能干净剥离鼓、贝斯和伴奏乐器，但会把**背景歌里的歌手演唱声**连同主播说话声一起留在 `vocals` 轨里；后续再铺新 BGM 就会出现“两首歌人声打架”。
2. **盲目串接 `DBS-BSRNN-DnR`（电影对白 `speech` / 音乐 `music` / 音效 `sfx` 三轨分离）**：
   - `DBS-BSRNN-DnR` 能精准把背景歌手演唱踢进 `music` 轨（压低至 `-40 dB` 以下）；
   - **致命坑点**：它会把主播情绪激动时的**高音呐喊、拖长音撒娇、尖叫和爆笑**误判进 `sfx` 轨！如果只取 `speech` 轨，高潮金句会直接哑掉（衰减 `-10 ~ -35 dB`）；反之如果全片无脑把 `speech + sfx` 相加，句间停顿里的伴奏残响又会漏回来。

---

## 2. `selective_v7` 台词保护三级分离原理（标准解法）

运行 `vclip vocals work/<录播>/director_script.json --mode selective_v7` 时，引擎自动执行以下四步：

1. **Stage 1（`HDemucs` 44.1k→48k 线性相位重采样）**：剥离伴奏乐器，产出全片缓存 `vocals_raw.wav`。
2. **Stage 2（切片区间 `DBS-BSRNN-DnR` 动态 `sfx` 保护混合）**：
   - 仅截取 `director_script.json` 覆盖的 `[min_start - 4s, max_end + 4s]` 活跃区间推理，省时省显存；
   - 以纯净 `dbs_speech` 为基底（句间停顿处 `w_sfx = 0`，彻底压净背景唱歌声）；
   - 对脚本中标记 `emotion: "rage"` / 含 `？！` 的高能句及手动指定的 `vocal_sfx_windows` 涂抹余弦平滑保护窗；
   - **逐句自动防吞字兜底**：逐一对比每句 `curated_cues` 在当前混合轨与 `speech + sfx` 全量轨的 RMS 能量——凡跌落超过 `-3.0 dB` 的台词，自动将该句窗口 `w_sfx` 抬升至 `0.85`，确保高音呐喊 100% 饱满保留。
3. **Stage 3（`MossFormer2_SE_48K` 48kHz 语音增强）**：全频段清除残余伴奏与底噪。
4. **Stage 4（`polish_vocals_clean` 无抽吸感透明润色 + 核验表落盘）**：
   - 输出 `audio_hq/vocals_v7_clean.wav` 与 `audio_hq/vocal_qa_report.json`。

---

## 3. 分离模式选用速查

| 原录播背景音情况 | 推荐 `--mode` | 说明 |
| :--- | :--- | :--- |
| **带人声演唱的 BGM / 歌杂混合** | `selective_v7`（默认推荐） | 兼顾句间歌声剥离与高音破音防吞字，输出逐句 RMS 对比表 |
| **纯器乐轻音乐 BGM / 无 BGM 清谈** | `hdemucs` | 速度最快、音色最自然温润，无需加载二级语音分离模型 |
| **尚未写脚本、需先全片分离试听** | `full_3stage` | 全片合并 `speech + sfx` 跑三级分离，适合长录播前期摸底 |

---

## 4. 混音电平与句间软门控建议

- **句间软门控（`enable_cue_gate: true`）**：仅对 `>= 0.85s` 的较长停顿温和压低 `-14 dB`（句前留 `0.18s`、句后留 `0.28s` 余量），切勿设过猛阈值以免吞掉换气与冷笑。
- **BGM 闪避电平**：
  - 温暖日常吐槽：`bgm_speech_db: -19.5`、`bgm_pause_db: -15.0`；
  - 快节奏密集爆梗：`bgm_speech_db: -21.0`、`bgm_pause_db: -16.5`。
- **母带硬指标**：两遍线性 `loudnorm` 锁定综合响度 `-15.5 ± 0.5 LUFS`、True Peak `<= -1.0 dBTP`、削波采样数 `0`、`sync_delta_ms < 5 ms`。
