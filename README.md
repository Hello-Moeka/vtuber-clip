<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://shieldcn.dev/header/graph.svg?title=vclip&amp;subtitle=Bilibili+VUP+AI+Clipping+Pipeline+%26+vtuber-clip+Skill&amp;logo=python&amp;align=left&amp;mode=dark" />
    <img alt="vclip — Bilibili VUP AI Clipping Pipeline &amp; vtuber-clip Skill" src="https://shieldcn.dev/header/graph.svg?title=vclip&amp;subtitle=Bilibili+VUP+AI+Clipping+Pipeline+%26+vtuber-clip+Skill&amp;logo=python&amp;align=left&amp;mode=light" />
  </picture>
</p>

<p align="center">
  <a href="./LICENSE"><img alt="License AGPL-3.0" src="https://shieldcn.dev/github/license/Hello-Moeka/vtuber-clip.svg?variant=secondary" /></a>
  <a href="./pyproject.toml"><img alt="Python 3.11-3.12" src="https://shieldcn.dev/badge/Python-3.11--3.12-52525b.svg?variant=secondary&amp;logo=python" /></a>
  <a href="./pyproject.toml"><img alt="Package uv" src="https://shieldcn.dev/badge/Package-uv-52525b.svg?variant=secondary&amp;logo=uv" /></a>
  <a href="./DEVELOPMENT.md"><img alt="Engine FFmpeg + CUDA" src="https://shieldcn.dev/badge/Engine-FFmpeg_%2B_CUDA-52525b.svg?variant=secondary&amp;logo=ffmpeg" /></a>
  <a href="#交付物与剪映联动"><img alt="JianYing 11.9.3+ Dual-Track" src="https://shieldcn.dev/badge/JianYing-11.9.3%2B_Dual--Track-52525b.svg?variant=secondary" /></a>
</p>

<p align="center">
  面向 <b>B 站虚拟主播（VUP）</b> 的本地优先手工风 AI 切片渲染引擎与 <code>vtuber-clip</code> Triage-Router 编导技能套件。
</p>

<p align="center">
  <a href="#核心架构与管线">架构总览</a> ·
  <a href="#分诊路由与核心能力">分诊路由</a> ·
  <a href="#快速安装与环境自检">快速安装</a> ·
  <a href="#使用流程与原子工具">使用流程</a> ·
  <a href="#交付物与剪映联动">剪映联动</a> ·
  <a href="#打包分发与跨目录挂载">打包分发</a> ·
  <a href="./DEVELOPMENT.md">二次开发指南</a>
</p>

---

## 核心架构与管线

设计准则对齐 **170 条 B 站真实高赞正片逐帧实测**，摒弃“网页毛玻璃弹窗 + 句句染黄闪烁 + 机械折线推镜 + 吞高音人声”的常见 AI 模板感。项目采用 **「上层 Triage-Router 认知编导（`.agents/skills/vtuber-clip/`）+ 跨模式原子媒体工具（`media_tools.py`）+ 下层确定性音视频渲染引擎（`vclip` CLI）」** 解耦架构，直出成品视频并同步交付兼容 **剪映专业版 6.0 ~ 11.9.3+（加密草稿版本）** 的无损分轨精修包与投稿元数据。

<p align="center">
  <img src="assets/readme/pipeline.svg" alt="vclip &amp; vtuber-clip 全形态分诊与极速交付管线" />
</p>

<details>
<summary>展开查看完整仓库目录结构（引擎源码 · Skill 技能包 · 配置与实证资料）</summary>

```text
vtuber-clip/
├── .agents/skills/vtuber-clip/      # [认知编导层] Triage-Router Agent 技能包
│   ├── SKILL.md                     # 跨模式通用铁律、任务分诊路由表与交付规范
│   ├── modes/                       # 6 大节目形态专属策略
│   │   ├── single-gag-chat.md       # 16:9 单点杂谈 / 三幕强反差喜剧
│   │   ├── multi-gag-montage.md     # 16:9 多包袱串烧 / 盘点合集
│   │   ├── portrait-and-broll.md    # 3:4 / 9:16 竖屏重裁切与外部 B-roll 插播
│   │   ├── greenscreen-live2d.md    # 绿幕 Live2D 60fps 抠像超分与台本读文
│   │   ├── song-clip-pv.md          # 横版特效歌切与日系杂志 PV（含可选 HDR/DV/Hi-Res）
│   │   └── redesign-and-polish.md   # 旧切片 11 项病灶诊断与去 AI 味返修
│   ├── references/                  # 5 份按需加载的专业工程手册
│   │   ├── audio-separation-playbook.md     # 五路音频决策树与 uvr5_roformer 原理
│   │   ├── bili-170-benchmark-and-anti-ai.md# 170 样本量化基准、字体梯队与八条反 AI 红线
│   │   ├── director-script-schema.md        # director_script.json Schema 与引擎适用边界
│   │   ├── engineering-pitfalls.md          # Python/FFmpeg 8-9 避坑与工具链签名约束
│   │   └── qa-checklist.md                  # 极速出片校验门禁与满意度收集规范
│   └── scripts/
│       ├── run_vclip.py             # 跨工作区零硬编码定位并拉起 vclip 的桥接器
│       └── media_tools.py           # 跨模式 JSON 原子工具（check-font / snap-cuts / sync-audio / audio-preview）
├── assets/
│   ├── bgm/library/                 # 内置 4 首多幕成品无版权 BGM（另含首次运行自动合成的 Lo-Fi BGM 与 13 枚 SFX）
│   └── readme/pipeline.svg          # README 架构管线图
├── examples/
│   └── director_script_template.json# 最小可过检 v3/v7 导演脚本模板
├── profiles/                        # 主播档案（热词、谐音纠错、禁切词、构图、字体配色）
├── research/bili_style/             # B 站 170 条高赞正片调研脚本与蒸馏生产指南
├── src/vclip/                       # [确定性执行层] vclip Python 引擎包
│   ├── analyze/                     # FunASR + SenseVoice 转写、弹幕泊松突发、音频能量热力图
│   ├── audio/                       # DSP 音效/BGM 合成、UVR5/HDemucs/DBS 人声分离、0ms 漂移母带混音
│   ├── planner/                     # 脚本 Schema、LLM 初筛规划与反 AI 味自动化体检 (`audit`)
│   ├── render/                      # 1080p HQ 渲染、PIL 手工花字/真实弹幕裁切、ASS/SRT、封面与速切合成
│   ├── ui/                          # FastAPI + HTTP 206 流式拖动本地 Web 审核台
│   ├── utils/                       # FFmpeg/FFprobe 封装、像素/MarginV 坐标尺探针与 QA 抽帧
│   ├── cli.py                       # Typer CLI 统一入口
│   ├── config.py                    # 配置与档案加载 (`AppConfig` / `VtuberProfile`)
│   └── dist.py                      # 脱敏轻量分发打包器 (`vclip export-dist`)
└── tests/
    └── test_pipeline_e2e.py         # 15 项端到端与原子工具回归测试
```

</details>

---

## 分诊路由与核心能力

### 1. 六大形态 Triage-Router 分诊路由

面对录播、绿幕、竖屏改制或整歌翻唱，Agent 会先侦察原片规格、音频性质与坐标标尺，再路由至唯一匹配的模式文件（位于 [`.agents/skills/vtuber-clip/modes/`](./.agents/skills/vtuber-clip/modes)）：

| 素材与节目形态 | 适用场景与核心规格 | 模式文档 |
| :--- | :--- | :--- |
| **16:9 单点杂谈 / 三幕喜剧** | `35~140s`，单事件吐槽、弹幕对线，或「立 Flag → 现世报 → 洗脑绝杀」长切保留 | [`single-gag-chat.md`](./.agents/skills/vtuber-clip/modes/single-gag-chat.md) |
| **16:9 多包袱串烧 / 合集** | `90~180s`，跨长时间轴剃除冷场与谢礼物，浓缩多段子（含冷开场与章节） | [`multi-gag-montage.md`](./.agents/skills/vtuber-clip/modes/multi-gag-montage.md) |
| **竖屏（3:4 / 9:16）与外部插播** | 横屏裁竖（`1080×1440` / `1080×1920`），或中段无缝插播外部原梗 B-roll | [`portrait-and-broll.md`](./.agents/skills/vtuber-clip/modes/portrait-and-broll.md) |
| **绿幕 Live2D 自我介绍 / 读文** | 纯绿幕 + 独立干声对口型、RIFE 插帧与 4× 超分、`1080p60` 2.5D 视差合成 | [`greenscreen-live2d.md`](./.agents/skills/vtuber-clip/modes/greenscreen-live2d.md) |
| **横版特效歌切与日系杂志 PV** | `60fps` 整歌翻唱、动能歌词、防旧歌词分镜（支持可选 HDR/DV P8.4/Hi-Res） | [`song-clip-pv.md`](./.agents/skills/vtuber-clip/modes/song-clip-pv.md) |
| **旧切片返修 / 去 AI 味重设计** | 针对吞人声、AI 弹窗感、机械推镜、字体割裂与分镜闪跳的 11 项定向根治 | [`redesign-and-polish.md`](./.agents/skills/vtuber-clip/modes/redesign-and-polish.md) |

### 2. 四项底层硬核工程能力

1. **带歌伴奏防吞字人声分离（`uvr5_roformer` 并行双分支 + `orig_48k.wav` 零漂移）**
   - 针对“边放带人声歌曲边破防大喊”的高频场景：先顺序解码导出完整 `orig_48k.wav` 消除 MP4 seek 漂移；Stage 1 用 `UVR5 BS-RoFormer` 在脚本活跃窗口剥离乐器保留高音哭喊泛音；Stage 2 将完整 `orig_48k` 喂入 `DBS-BSRNN-DnR` 压净背景歌手，并在台词与 `vocal_sfx_windows` 内按 80ms 帧级实时能量比对回补；Stage 3 执行透明 EQ 与软限幅，输出 `vocals_uvr5_clean.wav` 与 `vocal_qa_report.json`（同时保留 `selective_v7`、`hdemucs`、`full_3stage` 模式）。
2. **UI 坐标标尺探帧与真实弹幕聚光灯（`vclip inspect-frames`）**
   - 自动绘制 `100px` 像素网格与右侧 `MarginV` 标尺图，精准避开底部粉丝牌与桌宠；支持 `--roi` 提取无礼物光斑的原帧真实弹幕区（Lanczos 放大 + 白边软阴影 + `left_blur` 局部羽化衬底消双影），不伪造假聊天气泡。
3. **跨模式 JSON 原子工具箱（`media_tools.py`）**
   - `check-font`：用 Pillow `getbbox()` 逐字实测脚本全部台词与标点零缺字，杜绝符号方块与宋体回退；
   - `snap-cuts`：扫描粗切点前后 `±0.45s` 内 `<-34 dB` 真实静音谷，配合默认 `crossfade_ms: 14` 防截断辅音音头；
   - `sync-audio`：FFT 互相关精测录屏参考音轨与独立干声录音偏移量（对齐绿幕口型）；
   - `audio-preview`：按样本精确导出轻量 MP3 片段，供按需复听核查高风险台词或句间情绪间隙。
4. **反 AI 味导演脚本体检（`vclip audit`）**
   - 自动拦截三段式总结弹窗（`AI_THREE_TIER_CARD`）、AI 震惊体套话（`AI_CLICHE_COPY`）、句内染黄过密（`INLINE_HIGHLIGHT_SPAM`）、同屏多元素撞车、音效 `<120ms` 叠响（`SFX_STACKED_TOO_CLOSE`）、短片强塞剧透冷开场及主播隐私禁切词（`FORBIDDEN_KEYWORD`）。

> [!IMPORTANT]
> **音频路线严禁混用**：纯干声独白（如绿幕自我介绍）**禁止**跑 `uvr5_roformer` / `selective_v7` / `hdemucs`，以免损伤清亮齿音与气声；翻唱歌切 PV **严禁**用分离人声替换原唱伴奏（分离轨仅作 FunASR 对齐、BPM 包络与剪映参考轨）。

---

## 快速安装与环境自检

### 1. 环境要求
- **操作系统**：Windows 10/11（[`pyproject.toml`](./pyproject.toml) 中 `[tool.uv]` 默认锁定 `win32 / AMD64` + `pytorch-cu124` CUDA 12.4 索引；无 NVIDIA 独显时推理与编码会自动回退 CPU + `libx264`）
- **核心工具**：Python `3.11 ~ 3.12`（`requires-python = ">=3.11,<3.13"`，[`.python-version`](./.python-version) 为 `3.11`）、[`uv`](https://docs.astral.sh/uv/) 包管理器、带 `libass` 滤镜的 `FFmpeg` / `FFprobe`
- **推荐可选字体**：[仓耳渔阳体 W05](https://www.tsanger.cn/)、[霞鹜漫黑 LXGW Marker Gothic](https://github.com/lxgw/LxgwMarkerGothic)、站酷快乐体、得意黑或霞鹜文楷（未安装时按梯队自动回退 HarmonyOS Sans SC / 阿里巴巴普惠体 / MiSans / 思源黑体 / 微软雅黑粗体）

### 2. 同步依赖与环境自检
```powershell
uv sync
# 如需安装 ClearVoice (MossFormer2_SE_48K) 等可选语音增强依赖：
# uv sync --extra hq-audio
uv run vclip check
```

> [!TIP]
> 运行 `vclip check` 会一次核验 PyTorch CUDA / HDemucs、可选增强分离组件（`audio-separator` / `onnxruntime` / `dbs` / `clearvoice`）、FunASR / SenseVoice、`FFmpeg` (`h264_nvenc` 与 `libass`)、字幕字体栈与 `profiles/` 档案状态。

---

## 使用流程与原子工具

### 方式 A：交给 AI 助手全流程协作（推荐）

用支持 Agent Skills 的工具（Antigravity / Claude Code / Codex / OpenCode）打开本仓库（或全局挂载后在任意工作区对话），直接发送素材即可：

> `@录播视频.mp4 帮我做成 B 站手工风切片`

助手会按 [`.agents/skills/vtuber-clip/SKILL.md`](./.agents/skills/vtuber-clip/SKILL.md) 自动执行：
**侦察定性（媒体探测 + 音频性质判定 + 坐标尺探帧） → Triage-Router 匹配 1 个模式文件 → 前置分叉对齐 → `media_tools.py` 字形检测与静音谷吸附 → 编写 `director_script.json` 并跑 `audit` → 分离/混音/渲染 → 极速直出成片与剪映双轨包，并在同回合发起满意度收集闭环精修**。

### 方式 B：命令行手动分步与极速重合成（旗舰 v7 管线）

```powershell
# 1. 语音与情绪转写分析（生成 work/<录播>/transcript.json 与 transcript_digest.md）
uv run vclip analyze "input/录播.mp4" --profile example_vtuber

# 2. 抽取原画帧与像素/MarginV 坐标标尺图（--roi 可核验真实弹幕区无光斑）
uv run vclip inspect-frames "input/录播.mp4" --count 4

# 3. 编写 work/<录播>/director_script.json（参考 examples/director_script_template.json）并执行反 AI 体检
uv run vclip audit "work/录播/director_script.json"

# 4. 一键极速合成：audit -> vocals(auto 优先 uvr5_roformer) -> -15.5 LUFS 混音 -> 1080p 成片 + 剪映包 + 投稿元数据
uv run vclip hq-pipeline "work/录播/director_script.json"

# 5. 微调字幕/花字/弹幕框/运镜/章节后秒级重合成（复用 1080p 纯净底片并同步刷新 bilibili_meta.md）
uv run vclip hq-render "work/录播/director_script.json" --recomposite-only
```

> [!TIP]
> 为加快出片速度，`hq-render` 与 `hq-pipeline` **默认跳过封面生成（`--skip-covers`）与产后抽帧（`--no-qa-frames`）**。如需生成 16:9 速成封面与 `vtuber_art_brief.md`，可追加 `--with-covers`；需要排查特定秒数画面或音频时，可按需启用 `--qa-frames` 或 `media_tools.py audio-preview`。

<details>
<summary>展开查看 vclip 全量 CLI 子命令、media_tools.py 原子工具与 config.yaml 核心配置</summary>

#### `vclip` 主命令清单（[`src/vclip/cli.py`](./src/vclip/cli.py)）
- **旗舰精剪管线**：`check`（环境自检）、`analyze`（ASR/弹幕/能量分析）、`inspect-frames`（标尺探帧与 ROI 裁切）、`audit`（脚本反 AI 与边界体检）、`vocals`（`auto | uvr5_roformer | selective_v7 | hdemucs | full_3stage`）、`mix`（零漂移 `-15.5 LUFS` 母带混音）、`hq-render`（支持 `--recomposite-only`、`--with-covers`、`--qa-frames`）、`hq-pipeline`（全链路串联）、`export-dist`（导出脱敏分发包）、`ui`（启动本地 FastAPI Web 审核台）
- **快速 API 速切兼容**：`plan`（LLM 初筛 `clip_plan.json`）、`render`（基础速切渲染）、`run`（无人值守 `analyze -> plan -> audit -> render`）

#### `media_tools.py` 跨模式 JSON 原子工具（[`.agents/skills/vtuber-clip/scripts/media_tools.py`](./.agents/skills/vtuber-clip/scripts/media_tools.py)）
```powershell
# 字体字形零缺字检测
python ".agents/skills/vtuber-clip/scripts/media_tools.py" check-font --script "work/录播/director_script.json" --font "仓耳渔阳体-W05.ttf"

# 切点吸附 <-34 dB 真实静音谷
python ".agents/skills/vtuber-clip/scripts/media_tools.py" snap-cuts "input/录播.mp4" --points "12.4,28.9"

# 录屏参考轨与独立干声录音 FFT 对口型测偏
python ".agents/skills/vtuber-clip/scripts/media_tools.py" sync-audio "input/绿幕.mp4" "input/干声.wav"

# 按需导出轻量化 MP3 片段供实听排障
python ".agents/skills/vtuber-clip/scripts/media_tools.py" audio-preview "work/录播/director_script.json" --spans "33.0-35.0,48.5-51.5"
```

#### [`config.yaml`](./config.yaml) 关键默认参数
- **ASR**：`funasr`（`paraformer-zh` + `fsmn-vad` + `ct-punc` + `cam++`）+ `iic/SenseVoiceSmall`，默认 `cuda:0`
- **编码与响度**：`h264_nvenc`（`nvenc_cq: 20`，回退 `libx264` `crf: 19`）、`loudnorm: true`、`audio_bitrate: 192k`
- **Web 审核台**：`127.0.0.1:8765`
- **LLM 初筛（可选）**：`api_key_env: VCLIP_LLM_API_KEY`（兼容 OpenAI 接口协议）

</details>

---

## 交付物与剪映联动

每次渲染校验通过后，输出目录（默认 `output/<录播名>/HQ_v3_调研对齐成品/`）将同步落盘以下产物：

1. **成品成片与字幕**：`1920×1080 @ 30fps` 高码率成片 `.mp4` 与 `.ass` 特效字幕（竖屏/绿幕/歌切 PV 模式按对应规格直出 `1080×1440`、`1080×1920` 或 `1080p60` / 可选 HDR DV P8.4）。
2. **剪映专业版 6.0 ~ 11.9.3+ 双轨工程包（`jianying_pack/`）**：
   - `1080p纯净无字幕底片.mp4`
   - 独立人声轨 `vocals_cut.wav` + 独立 BGM/音效轨 `sfx_track.wav`（与母带 `0.0 ms` 同源零漂移对齐）
   - 严格零重叠双轨 SRT + `剪映导入说明.txt`（彻底绕开高版本剪映 `draft_content.json` 加密限制）
3. **投稿元数据（`bilibili_meta.md`）**：含 B 站风格标题方案、简介、空降章节时间戳、标签、置顶评论引导与外部 `bgm_tracks` CC BY 版权署名（`--recomposite-only` 也会同步刷新）。

---

## 打包分发与跨目录挂载

### 1. 一键导出纯净脱敏分发包
无需手动清理 `input/`、`work/`、`output/` 下的个人录播与缓存，运行：
```powershell
uv run vclip export-dist
```
将在 `dist/vtuber-clip-kit/` 与 `dist/vtuber-clip-kit.zip` 生成轻量脱敏分发包（仅含核心源码、`tests/`、`examples/`、`.agents/skills/vtuber-clip/`、脱敏主播模板 `default.yaml` / `example_vtuber.yaml` / `example_dirty_ui_vtuber.yaml` 及蒸馏 B 站实证文档；13 枚 DSP 音效与默认 Lo-Fi BGM 会在接收方首次运行时自动合成）。

### 2. 跨工作区全局挂载 Skill
技能内置的 [`run_vclip.py`](./.agents/skills/vtuber-clip/scripts/run_vclip.py) 与 [`media_tools.py`](./.agents/skills/vtuber-clip/scripts/media_tools.py) 会按 `--project-root` → `VCLIP_HOME` 环境变量 → 当前工作目录祖先 → `engine_config.json` → 仓库相对路径自动定位引擎与 `.venv`：
- **Antigravity / OpenCode / Codex**：打开本仓库根目录即可自动识别 `.agents/skills/vtuber-clip`。如需跨目录全局调用，可将 `.agents/skills/vtuber-clip` 复制到全局技能/插件目录，并在该技能目录下新建 `engine_config.json`：
  ```json
  { "engine_root": "E:/你的路径/vtuber-clip" }
  ```
- **Claude Code**：复制到 `~/.claude/skills/vtuber-clip` 并配置 `engine_config.json` 或系统环境变量 `VCLIP_HOME`。

---

## 二次开发与测试

详细的分层模块职责、音频采样零漂移契约、新增音效/贴纸/字体/审核规则的扩展接口，以及完整回归测试流程，请查阅 **[二次开发与持续优化指南 (`DEVELOPMENT.md`)](./DEVELOPMENT.md)**。

---

## 许可证

本项目采用 [`AGPL-3.0-only`](./LICENSE) 开源许可证。
