# `vclip` & `vtuber-clip` 二次开发与持续优化指南

本文档面向希望修改剪辑引擎、扩展花字/镜头特效、接入新语音模型或迭代 `vtuber-clip` Agent Skill 的开发者。

---

## 一、整体分层架构

项目采用 **「上层声明式认知编导（Agent Skill） + 下层确定性音视频渲染管线（Python CLI）」** 解耦设计：

```text
vtuber-clip-kit/
├── .agents/skills/vtuber-clip/      # [认知编导层] Agent 技能包（渐进式披露）
│   ├── SKILL.md                     # 五步标准工作流与核心审美红线
│   ├── modes/                       # 单点杂谈 / 多梗合集 / 去AI重设计 三大模式策略
│   ├── references/                  # Schema、170样本实证表、人声分离手册、10项QA门禁
│   └── scripts/run_vclip.py         # 跨工作区零硬编码定位并拉起 vclip 的桥接器
├── profiles/                        # [主播配置层] 热词、谐音纠错、禁切词、构图、字体配色
├── examples/                        # 最小可过检 director_script_template.json 样例
├── research/bili_style/             # B站 170 条高赞正片实测报告与工程参数对标指南
├── src/vclip/                       # [确定性执行层] 核心 Python 引擎
│   ├── config.py                    # AppConfig / VtuberProfile / resolve_project_root()
│   ├── cli.py                       # Typer CLI 统一入口（含旗舰 v7 命令组与旧版速切兼容）
│   ├── dist.py                      # 纯净脱敏分发打包器 (`vclip export-dist`)
│   ├── analyze/                     # 多信号分析：FunASR+SenseVoice、弹幕泊松突发、音频能量
│   ├── planner/                     # 脚本 Schema 与自动化门禁 (`audit_director_script`)
│   ├── audio/                       # DSP 音效/BGM 合成、三级防吞字人声分离、0ms 漂移混音
│   ├── render/                      # PIL 手工花字/真实弹幕裁切、ASS 字幕、FFmpeg 动态运镜合成
│   ├── ui/                          # FastAPI + HTTP 206 流式拖动本地 Web 审核台
│   └── utils/                       # FFmpeg 探测封装、像素/MarginV 坐标标尺探针与 QA 抽帧
└── tests/
    └── test_pipeline_e2e.py         # 全链路回归测试（含真实 FFmpeg 合成、字体、反AI体检、打包测试）
```

### 核心时间轴零漂移契约
在旗舰管线中，`director_script.json` 的 `hook` + `segments` 定义了精确的裁剪片段序列：
- **音频侧**（`audio/mixer.py:build_edited_timeline`）：以 `48000 Hz` 采样点取整累加，段间执行 `20~40ms` 等功率微交叉淡化，两遍 `loudnorm` 后强制对齐精确采样长度 `total_samples`，确保 `sync_delta_ms == 0.0 ms`。
- **视频侧**（`render/hq_renderer.py:HQTimeline`）：以 `30.0 fps` 帧数对齐每个片段时长，先输出帧数锁定的 `1080p纯净无字幕.mp4`，再叠加基于成片时间 `dst_t` 的运镜滤镜、PNG 透明图层与 `libass` 字幕。
- **二次开发铁律**：任何新增的视觉或音频事件都应输入原片秒数 `src_time` / `[src_start, src_end]`，通过 `HQTimeline` 或 `build_edited_timeline` 统一映射为成片时间 `dst_t`，切勿手算累加秒数。

---

## 二、常见二次开发与优化入口

### 1. 替换真实音效采样或新增音效类型
- **零代码替换音色**：`assets/sfx/` 下的 `.wav` 文件（如 `pop.wav`、`bonk.wav`、`boom.wav`）优先于内置合成器加载。直接放入同名 `48kHz` 真实采样 `.wav` 即可替换默认合成音效。
- **新增音效键名**：
  1. 在 `src/vclip/audio/sfx_bank.py` 的 `REQUIRED_SFX_KEYS` 注册键名并补充生成函数（或放入默认 WAV）；
  2. 在 `src/vclip/audio/mixer.py` 的 `SFX_DEFAULT_GAIN` 与 `SFX_ALIASES` 配置默认增益与别名。

### 2. 优化带歌伴奏人声分离策略（`src/vclip/audio/separator.py`）
- `separate_speech_selective()` 是当前处理“唱歌 BGM + 主播高音破音”的主力函数：
  - 若某位主播声线极细、常规对白也容易被 `DBS-BSRNN-DnR` 分入 `sfx` 轨，可将 `auto_restore_threshold_db` 从 `-3.0` 调敏至 `-1.8`，或在 `director_script.json` 的 `vocal_sfx_windows` 中显式指定保护区间。
  - 若未来引入更新的音源分离模型（如 BS-RoFormer Speech / UVR MDX-Net），只需实现同签名的 `(video_path, out_dir, ...) -> (Path, VocalSeparationReport)` 并在 `cli.py:vocals` 增加一个 `--mode` 分支即可无缝接入下游 `mix`。

### 3. 新增手工贴纸、花字样式或竖屏画幅（`src/vclip/render/`）
- **新增头顶手绘贴纸**：在 `hq_overlays.py:render_head_prop_sticker()` 中新增 `prop_type` 绘制分支（例如 `"sweat"` 汗滴、`"lightbulb"` 灯泡），`director_script.json` 的 `head_props` 即可直接调用。
- **新增字体映射**：`resolve_variety_font()` 支持自动读取 TTF/OTF 内部 `family name`，若遇到特殊中文字体家族名与 `libass` DirectWrite 识别名不一致，在 `hq_overlays.py:_EXTRA_FONT_SPECS` 添加一行 `(文件名小写): ("ASS字体家族名", bold_flag)` 即可彻底杜绝宋体回退。
- **扩展运镜效果**：在 `hq_renderer.py:_build_camera_filter_chain()` 中按三次 `smoothstep` 表达式扩展新的 `effect` 类型；调试视觉改动时始终使用 `uv run vclip hq-render <script.json> --recomposite-only` 实现秒级预览。

### 4. 扩充反 AI 味与质量门禁规则（`src/vclip/planner/audit.py`）
- 所有针对 `director_script.json` 的静态规范检查集中在 `audit_director_script()`。
- 当你在实际审片中发现新的翻车模式（例如标题超长、相邻字幕闪断 `<0.25s`、特定口癖禁词），优先在 `audit_director_script()` 中新增一条 `AuditIssue(severity="WARN"|"ERROR", code="...", ...)`，并在 `.agents/skills/vtuber-clip/references/bili-170-benchmark-and-anti-ai.md` 同步写明，这样代码拦截与 AI 编导认知会同步进化。

### 5. 迭代 `vtuber-clip` Skill 并同步至本机全局插件
- 仓库内的权威技能源位于 `.agents/skills/vtuber-clip/`。
- 修改 `SKILL.md`、`modes/*.md` 或 `references/*.md` 时遵循两条原则：
  1. **渐进式披露**：`SKILL.md` 只保留主干决策流与硬红线，长篇参数表下沉到 `references/` 按需读取，节省上下文 Token；
  2. **零硬编码路径**：脚本统一走 `scripts/run_vclip.py` 动态解析项目根目录，不把个人盘符写进 Markdown。
- 若本机同时安装了全局插件 `~/.gemini/config/plugins/vtuber-clip/`，改完仓库内 `.agents/skills/vtuber-clip/` 后将其同步覆盖至全局插件的 `skills/vtuber-clip/`（保留全局插件目录内的本地 `engine_config.json`）即可全局即时生效。

---

## 三、开发调试与测试规范

每次修改 `src/vclip/` 代码后，请按以下顺序回归验证：

```powershell
# 1. 运行全量单元与端到端合成测试（涵盖弹幕解析、时间轴映射、字体加载、FFmpeg 渲染、反AI体检与分发打包）
uv run --no-sync pytest -v

# 2. 用示例导演脚本模板验证体检门禁为 PASS
uv run --no-sync vclip audit examples/director_script_template.json

# 3. 验证纯净分发包导出正常且不含隐私/大文件
uv run --no-sync vclip export-dist
```
