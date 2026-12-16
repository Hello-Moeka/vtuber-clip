# `vclip` & `vtuber-clip` 二次开发与持续优化指南

本文档面向希望修改剪辑引擎、扩展花字/镜头特效、接入新语音/分离模型或迭代 `vtuber-clip` Agent Skill 的开发者。

---

## 一、整体分层架构

项目采用 **「上层 Triage-Router 认知编导（Agent Skill）+ 跨模式原子工具 + 下层确定性音视频渲染管线（Python CLI）」** 解耦设计：

```text
vtuber-clip/
├── .agents/skills/vtuber-clip/      # [认知编导层] Agent 技能包（渐进式披露）
│   ├── SKILL.md                     # 四条通用铁律、Triage-Router 分诊路由表与交付规范
│   ├── modes/                       # 6 大模式策略（single-gag-chat / multi-gag-montage /
│   │                                #   portrait-and-broll / greenscreen-live2d / song-clip-pv / redesign-and-polish）
│   ├── references/                  # 5 份实证手册（audio-separation-playbook / bili-170-benchmark-and-anti-ai /
│   │                                #   director-script-schema / engineering-pitfalls / qa-checklist）
│   └── scripts/
│       ├── run_vclip.py             # 跨工作区零硬编码定位并拉起 vclip 的桥接器
│       └── media_tools.py           # 跨模式 JSON 原子工具（check-font / snap-cuts / sync-audio / audio-preview）
├── assets/
│   ├── bgm/library/                 # 4 首内置免费可商用成品 BGM（用于多幕 bgm_tracks 切换）
│   ├── sfx/                         # 运行时自动合成 13 枚 48kHz DSP 音效（支持同名 WAV 零代码覆盖）
│   └── readme/pipeline.svg          # README 架构管线图
├── profiles/                        # [主播配置层] 热词、谐音纠错、禁切词、构图、字体配色
├── examples/                        # 最小可过检 director_script_template.json 样例
├── research/bili_style/             # B 站 170 条高赞正片实测脚本、调研报告与生产指南
├── src/vclip/                       # [确定性执行层] 核心 Python 引擎
│   ├── config.py                    # AppConfig / VtuberProfile / resolve_project_root()
│   ├── cli.py                       # Typer CLI 统一入口（含旗舰 v7 命令组与旧版速切兼容）
│   ├── dist.py                      # 纯净脱敏分发打包器 (`vclip export-dist`)
│   ├── analyze/                     # 多信号分析：FunASR+SenseVoice、弹幕泊松突发、音频能量
│   ├── planner/                     # 脚本 Schema 与反 AI 自动化门禁 (`audit_director_script`)
│   ├── audio/                       # DSP 音效/BGM 合成、UVR5/HDemucs/DBS 人声分离、0ms 漂移混音
│   ├── render/                      # PIL 手工花字/真实弹幕裁切、ASS/SRT、1080p HQ 与速切合成
│   ├── ui/                          # FastAPI + HTTP 206 流式拖动本地 Web 审核台
│   └── utils/                       # FFmpeg 探测封装、像素/MarginV 坐标标尺探针与 QA 抽帧清理
└── tests/
    └── test_pipeline_e2e.py         # 15 项全链路回归测试（含 FFmpeg 合成、字体、反 AI 体检、音频与原子工具）
```

### 核心时间轴零漂移与引擎适用边界契约

1. **音频侧**（`src/vclip/audio/mixer.py`：`build_edited_timeline` / `produce_master_mix`）：
   - 对原始录播一次性顺序解码导出 `orig_48k.wav` 后按 `48000 Hz` 精确采样点切片（严禁对 MP4 用 FFmpeg `-ss` 局部 seek 提音，防止高达 `2.14s` 的 GOP 错位漂移）。
   - 段间默认执行 `14ms`（`12~16ms`）微交叉淡化以保护辅音音头与词尾韵母；两遍 `loudnorm`（杂谈 `-15.5 LUFS`）后将同一线性增益等比例作用于 `master_mix.wav`、`vocals_cut.wav` 与 `sfx_track.wav`，强制对齐精确采样长度 `total_samples`，确保 `sync_delta_ms == 0.0 ms`。
2. **视频侧**（`src/vclip/render/hq_renderer.py`：`HQTimeline`）：
   - 以 `30.0 fps` 帧数对齐每个片段时长，先输出帧数锁定的 `1080p纯净无字幕.mp4`，再叠加基于成片时间 `dst_t` 的运镜滤镜、PNG 透明图层与 `libass` 字幕。
   - **主干边界**：`vclip hq-render` 主干固定输出 **`1920×1080 @ 30fps` 单源视频**。涉及 `3:4 / 9:16` 竖屏、外部 B-roll 插播、`1080p60` 绿幕 Live2D 或 `60fps` 歌切 PV 时，应复用 `audit`、`mixer`、`_two_pass_loudnorm`、`hq_overlays` 与 `HQTimeline` 组件在 `work/<项目>/` 编写模式脚本执行，**切勿直接修改 `hq_renderer.py` 全局 `TARGET_W / TARGET_H`** 破坏 16:9 横屏主干回归。
3. **二次开发铁律**：任何新增的视觉或音频事件都应输入原片秒数 `src_time` / `[src_start, src_end]`，通过 `HQTimeline` 或 `build_edited_timeline` 统一映射为成片时间 `dst_t`，切勿手算累加秒数。

---

## 二、常见二次开发与优化入口

### 1. 替换真实音效采样、多幕 BGM 或新增音效类型
- **零代码替换音效音色**：`assets/sfx/` 下的 `.wav` 文件（如 `pop.wav`、`bonk.wav`、`boom.wav`）优先于内置合成器加载。直接放入同名 `48kHz` 真实采样 `.wav` 即可替换默认合成音效。
- **扩展成品配乐库**：`assets/bgm/library/` 内置 4 首免费可商用 MP3（`Bensound_Buddy.mp3`、`Fluffing_a_Duck.mp3`、`Monkeys_Spinning_Monkeys.mp3`、`Sad_Trio.mp3`）；在 `director_script.json` 的 `bgm_tracks` 按 `from_segment` / `to_segment` 配置切换并填好 `license` 与 `attribution`，`hq_renderer.py` 会在全量渲染与 `--recomposite-only` 时自动将其写入 `bilibili_meta.md`。
- **新增音效键名**：
  1. 在 `src/vclip/audio/sfx_bank.py` 的 `REQUIRED_SFX_KEYS` 注册键名并补充合成函数（或放入默认 WAV）；
  2. 在 `src/vclip/audio/mixer.py` 的 `SFX_DEFAULT_GAIN` 与 `SFX_ALIASES` 配置默认增益与别名。

### 2. 优化带歌伴奏人声分离策略（`src/vclip/audio/separator.py`）
- **`separate_speech_uvr5()`（`--mode uvr5_roformer`，传入 `director_script.json` 时 `--mode auto` 默认首选）**：
  - 采用 **并行双分支防吞路线**：全片顺序导出 `orig_48k.wav` → Stage 1 用 `UVR5 BS-RoFormer`（回退 `UVR-MDX-NET-Inst_HQ_3.onnx`）仅在 `director_script` 活跃区间（`±5s`）剥离伴奏乐器 → Stage 2 将完整 `orig_48k.wav` 喂入 `DBS-BSRNN-DnR` 利用乐器上下文踢除背景唱声，并在 `curated_cues` 与 `vocal_sfx_windows` 内做 80ms 帧级能量比对（跌落超 `rescue_threshold_db = -5.0 dB` 自动余弦回补 Stage 1 高音泛音） → Stage 3 `polish_vocals_transparent()` 透明 EQ 与软限幅。
- **`separate_speech_selective()`（`--mode selective_v7`）**：
  - `HDemucs` → `DBS-BSRNN-DnR` → `MossFormer2_SE_48K` 串行三级路线；若声线极细可通过 `auto_restore_threshold_db` 或 `vocal_sfx_windows` 保护。
- **纯净干声 / 歌切红线**：纯干声独白直接调用 `polish_vocals_clean()`；翻唱歌切仅允许用 `HDemucs` 产物作 ASR 对齐与参考轨，绝不替换原曲立体声伴奏。
- **接入新模型**：保持 `(video_path, out_dir, ...) -> (Path, VocalSeparationReport)` 签名并在 `src/vclip/cli.py:vocals` 增加 `--mode` 分支即可无缝对接下游 `mix`。

### 3. 新增手工贴纸、字体映射、运镜与快速重合成（`src/vclip/render/`）
- **新增头顶手绘贴纸**：在 `src/vclip/render/hq_overlays.py:render_head_prop_sticker()` 新增 `prop_type` 绘制分支，`director_script.json` 的 `head_props` 即可直接调用。
- **新增字体映射**：`resolve_variety_font()` 会自动读取 TTF/OTF 内部 `family name`；若特殊中文字体与 `libass` DirectWrite 家族名不一致，在 `hq_overlays.py:_EXTRA_FONT_SPECS` 添加 `(文件名小写): ("ASS字体家族名", bold_flag)`（W05 等极粗字重需设 `bold_flag = 0` 防笔画糊连），并可用 `media_tools.py check-font` 验证零缺字。
- **扩展运镜效果**：在 `src/vclip/render/hq_renderer.py:_build_camera_filter_chain()` 中按三次 `smoothstep` 表达式扩展 `effect` 类型。若在模式脚本中自写 FFmpeg 动态缩放，须遵守 **静态基础 `crop` → `scale=w=...:h=...:eval=frame` → 固定宽高动态 `x/y` 的 `crop`**（FFmpeg `crop` 的 `w/h` 仅初始化求值一次）。
- **默认极速出片与重合成**：`hq-render` 与 `hq-pipeline` 默认启用 `--skip-covers` 与 `--no-qa-frames`；视觉层微调使用 `uv run vclip hq-render <script.json> --recomposite-only` 可秒级复用 `1080p纯净无字幕.mp4` 并自动刷新 `bilibili_meta.md`。开启 `--qa-frames` 时，`src/vclip/utils/inspector.py:extract_hq_qa_frames()` 会先清理旧 `qa_*.png` 与 `qa_manifest.json` 防止误读陈旧截图。

### 4. 扩充反 AI 味与质量门禁规则（`src/vclip/planner/audit.py`）
- 所有针对 `director_script.json` 的静态规范检查集中在 `audit_director_script()`。
- 当审片中发现新的翻车模式（如新 AI 套话、相邻字幕闪断、禁切口癖），优先在 `audit_director_script()` 中新增 `AuditIssue(severity="WARN"|"ERROR", code="...", ...)`，并在 [`.agents/skills/vtuber-clip/references/bili-170-benchmark-and-anti-ai.md`](./.agents/skills/vtuber-clip/references/bili-170-benchmark-and-anti-ai.md) 同步更新，保证代码门禁与 Agent 编导认知同步进化。

### 5. 迭代 `vtuber-clip` Skill 与跨模式原子工具
- 仓库权威技能源位于 [`.agents/skills/vtuber-clip/`](./.agents/skills/vtuber-clip)。
- 修改 `SKILL.md`、`modes/*.md`、`references/*.md` 或 `scripts/*.py` 时遵循三条原则：
  1. **渐进式披露**：`SKILL.md` 只保留跨模式硬红线与 Triage-Router 路由表，模式细节放 `modes/`，参数与避坑表放 `references/`；
  2. **跨模式原子工具复用**：字体检测、静音谷吸附、音画互相关对齐、按需试听切片统一沉淀至 `scripts/media_tools.py`（输出结构化 JSON）；
  3. **零硬编码路径**：所有入口通过 `scripts/run_vclip.py` 与 `scripts/media_tools.py` 自动定位仓库与 `.venv`，不把个人盘符写进 Markdown。
- 若本机同时安装了全局插件/技能（如 `~/.gemini/config/plugins/...` 或 `~/.claude/skills/vtuber-clip`），修改完仓库内 `.agents/skills/vtuber-clip/` 后同步覆盖过去（保留本地 `engine_config.json`）即可全局生效。

---

## 三、开发调试与测试规范

每次修改 `src/vclip/` 或 `.agents/skills/vtuber-clip/scripts/` 代码后，按以下顺序回归验证：

```powershell
# 1. 运行全量单元与端到端回归测试（15 项测试：弹幕解析、时间轴、字体、FFmpeg 渲染、反 AI 体检、多段 BGM、原子工具与打包）
uv run --no-sync pytest -v

# 2. 用示例导演脚本模板验证体检门禁为 PASS（可将模板复制到 work/tmp/ 下测试以免在 examples/ 生成临时报告）
Copy-Item examples/director_script_template.json work/tmp_director_script.json
uv run --no-sync vclip audit work/tmp_director_script.json

# 3. 验证纯净分发包导出正常且不含隐私/大文件
uv run --no-sync vclip export-dist
```
