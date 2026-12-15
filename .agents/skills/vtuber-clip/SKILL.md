---
name: vtuber-clip
description: >-
  制作、重设计或精修 B 站虚拟主播（VUP）杂谈与互动直播切片。支持从录播视频/压缩包自动完成语音情绪转写、直播间 UI 坐标尺探帧、带歌伴奏防吞字人声分离、去 AI 味真人手工风导演脚本编排、1080p 成片压制、剪映专业版 11.9.3 双轨精修素材包导出及 vtuber-art 封面需求单移交。当用户要求剪切片、做 VUP 二创切片、优化切片节奏/字幕/花字或排查吞人声与 AI 感问题时激活本技能。
metadata:
  short-description: B站虚拟主播手工风 AI 切片全流程
---

# B 站虚拟主播手工风切片流水线（`vtuber-clip`）

本技能将直播录播转化为贴近 **B 站高赞真人切片 man 手工质感** 的 `1920×1080 @ 30fps` 旗舰成片，同时同步交付 **剪映专业版（含 6.0~11.9+ 加密草稿版本）双轨无损分轨精修包**、速成横版封面与可直接联动 `vtuber-art` 的封面需求单。

## 核心美学铁律（先读再动笔）

1. **先看原片标尺帧，严禁盲猜构图与 `MarginV`**：任何新主播或新直播间布局，必须先抽帧叠加像素标尺查看粉丝牌、桌宠、底部滚字条与左侧弹幕列真实坐标。例如底部 `y=808..862` 有粉丝铭牌时，盲目抬高 `MarginV=135` 反而撞字，贴底 `MarginV=40` 配 `soft_bottom_vignette` 才最干净。
2. **彻底去 AI 弹窗味**：
   - **禁止**网页毛玻璃圆角卡片、胶囊徽章、三段式「四字总结标签 + 大字 +（百科括号解说）」与 AI 套话（`当场破防`、`老板震怒`、`彻底破案`、`惨遭已读不回`）。
   - **禁止**句句局部染黄关键词（`highlight_words` 默认置空 `[]`），仅在全片 1~3 句真正破音/暴言处用 `emotion: "rage"` 切换整行描边色。
   - **优先真实弹幕裁切放大**：主播读弹幕互动时，从原直播画面弹幕列按像素 `crop_box` 截取真实弹幕（挑选无高光光斑的干净帧）配 `accent: "clean"` 与 `left_blur` 局部羽化衬底弹出，绝不凭空伪造聊天气泡。
3. **听感自然克制，严防吞高音**：
   - 原片含有人声演唱 BGM 时，必须使用 `selective_v7` 台词保护分离（`DBS speech` 压制句间伴奏歌声 + 高音呐喊/笑声窗口回补 `dbs_sfx` + `-3.0 dB` 自动防吞字兜底 + `MossFormer2_SE_48K`），核验逐句 RMS 无异常跌落。
   - 运镜只用三次 `smoothstep` 缓动、`cut_zoom` 切点跳近景或 `release_s: 0` 保持到切点，禁止切镜前匆忙缩回 `1.0x`；1 分钟内短切片音效控制在 `2~5` 枚轻音量（`0.24~0.34`）、BGM 断电留白 `0~1` 次。

---

## 标准五步执行工作流

所有 CLI 命令统一通过本技能自带的桥接脚本调用（自动定位当前工作区或本机 `VCLIP_HOME` 下的 `vclip` 引擎，兼容任意工作目录）：
`python "<本技能目录>/scripts/run_vclip.py" <子命令> [参数...]`

### 阶段 1：素材接入、转写分析与 UI 坐标尺探帧
1. 若输入为 `.zip` 压缩包，先解压视频（及可选同名 `.xml` 弹幕）至引擎 `input/` 目录；首次运行可执行 `check` 核对 GPU、FFmpeg 与字体栈。
2. 执行多信号转写与情绪分析：
   ```powershell
   python "<本技能目录>/scripts/run_vclip.py" analyze "input/<录播>.mp4" --profile <主播档案或default>
   ```
3. 执行 **UI 坐标尺探帧**，并用 `read_file` 肉眼查看生成的 `*_ruler.png`：
   ```powershell
   python "<本技能目录>/scripts/run_vclip.py" inspect-frames "input/<录播>.mp4" --count 4
   ```
   记录：① 主播面部中心 `face_anchor`；② 底部 UI 分布与最佳字幕 `subtitle_margin_v`；③ 左侧弹幕列起止像素区；④ 原片是否带人声 BGM。

### 阶段 2：创作方向对齐与导演脚本编排
1. 按素材长度与节目结构读取对应模式说明：
   - **单点爆梗 / 日常破防 / 读弹幕互动（35~90s）** → 读 [单点杂谈精剪模式](modes/single-gag-chat.md)
   - **多包袱串烧 / 全场盘点合集（90~180s）** → 读 [多梗串烧合集模式](modes/multi-gag-montage.md)
   - **旧切片返修 / 去 AI 味重设计** → 读 [切片诊断与重设计模式](modes/redesign-and-polish.md)
2. 若为首次为该主播制作或关键风格（全景 vs 裁切、字体气质、叙事起止跨度）存在明显分叉，先整理候选切入点并用 `ask_question` 与用户对齐；若用户已明确委托全权制作，按推荐手工风默认推进。
3. 如需截取原片真实弹幕，先在弹幕出现秒数附近运行 `inspect-frames --at "t1,t2,..." --roi "x,y,w,h"` 挑选无特效光斑遮挡的干净原帧，确认四角完整不裁字。
4. 对照 [`director_script` 字段规范](references/director-script-schema.md) 与 [B站 170 样本反 AI 红线](references/bili-170-benchmark-and-anti-ai.md)，创建/更新 `profiles/<主播>.yaml` 与 `work/<录播>/director_script.json`，然后运行脚本自动体检直至零 `ERROR`、消除不合理 `WARN`：
   ```powershell
   python "<本技能目录>/scripts/run_vclip.py" audit "work/<录播>/director_script.json"
   ```

### 阶段 3：防吞字人声分离与广播级母带混音
参照 [直播人声分离避坑手册](references/audio-separation-playbook.md) 选择分离模式（含唱歌 BGM 必选 `selective_v7`，纯器乐/清谈可选 `hdemucs`）：
```powershell
python "<本技能目录>/scripts/run_vclip.py" vocals "work/<录播>/director_script.json" --mode selective_v7
python "<本技能目录>/scripts/run_vclip.py" mix "work/<录播>/director_script.json"
```
检查 `audio_hq/vocal_qa_report.json`（确认高音句无 `<-4 dB` 异常吞字，句间伴奏明显压低）与 `audio_hq_mix/mix_report.json`（确认响度约 `-15.5 LUFS`、真峰值 `<=-1.0 dBTP`、削波 `0`、同步误差 `<5 ms`）。

### 阶段 4：1080p 旗舰渲染（支持 5 秒极速重合成）
```powershell
python "<本技能目录>/scripts/run_vclip.py" hq-render "work/<录播>/director_script.json"
```
- 若后续仅修改字幕错字、花字文案、弹幕框坐标、贴纸或运镜（未改 `segments` 剪辑切点与混音），加 `--recomposite-only` 直接复用 `1080p纯净无字幕.mp4` 秒级重出成片。
- 也可在写完 `director_script.json` 后直接用 `hq-pipeline` 一条命令串行跑完 `audit -> vocals -> mix -> hq-render`。

### 阶段 5：多模态实帧验收与封面联动交付
1. 用 `read_file` 逐张检查 `work/<录播>/qa_frames/` 下自动抽取的关键帧，对照 [出片前 10 项必检清单](references/qa-checklist.md) 核验：字幕无遮挡无孤字、真实弹幕完整无重影、贴纸/花字不挡眼、字体已实装生效（非宋体回退）。
2. 向用户交付完整产物链接：成片 `.mp4`、`.ass` 字幕、`jianying_pack/`（含 1080p 净片、独立人声轨、独立音效轨、零重叠双轨 SRT 与导入说明）、`covers/quick_cover_16x9.png` 及 `bilibili_meta.md`。
3. 如用户需要精制双比例封面，引导或直接联动 `vtuber-art` 技能读取 `covers/vtuber_art_brief.md` 出三个美术方向。
