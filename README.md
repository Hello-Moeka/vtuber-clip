# vclip — B 站虚拟主播（VUP）手工风 AI 切片工程与 `vtuber-clip` 技能套件

一套面向 **B 站虚拟主播杂谈 / 弹幕互动切片** 的本地优先 AI 制作流水线与可分发 Agent Skill（`vtuber-clip`）。
设计准则对齐 **170 条 B 站真实高赞正片逐帧实测**，彻底摒弃“网页毛玻璃弹窗 + 句句黄字闪烁 + 机械折线缩放 + 吞高音人声”的常见 AI 模板感，同时完美兼容 **剪映专业版 6.0 ~ 11.9.3+（加密草稿版本）** 二次精修与 `vtuber-art` 封面联动。

---

## 一、核心亮点

1. **双层可分发架构（CLI 确定性引擎 + `vtuber-clip` Agent 编导技能）**
   - 底层 Python 包 `vclip` 负责 GPU 转写、像素标尺探帧、防吞字人声分离、零漂移母带混音、FFmpeg 动态运镜合成与质检抽帧。
   - 仓库内置 `.agents/skills/vtuber-clip/`（遵循渐进式披露规范，含 `modes/` 三大模式与 `references/` 四份实证手册），用 Antigravity / Claude Code / Codex / OpenCode 打开项目即可自动挂载；也支持安装为本机全局插件随处调用。
2. **UI 坐标尺探帧与真实弹幕裁切聚光灯（`vclip inspect-frames`）**
   - 自动输出叠加 `100px` 像素网格与右侧 `MarginV` 标尺的参考图，精准避开底部粉丝牌与桌宠；
   - 支持直接按像素框裁切原直播间左侧真实弹幕（Lanczos 放大 + 白边软阴影 + `left_blur` 局部羽化衬底消除双影），绝不伪造假聊天气泡。
3. **带歌伴奏防吞字三级人声分离（`vclip vocals --mode selective_v7`）**
   - 针对“主播边放带人声歌曲边破防大喊”的高频难题：`HDemucs` 去伴奏乐器 → `DBS-BSRNN-DnR` 提取纯净说话声并在高音呐喊/笑声窗口动态混回 `sfx`（内置 `-3.0 dB` 逐句防吞字自动回补） → `MossFormer2_SE_48K` 48kHz 净噪，自动输出 `vocal_qa_report.json` 逐句音量对比表。
4. **反 AI 味导演脚本自动体检（`vclip audit`）**
   - 自动拦截三段式总结弹窗、AI 震惊体套话、全片句内染黄过密、同屏多元素撞车、音效 `<120ms` 叠响、单字孤儿行与主播隐私禁切词。
5. **一源多出：1080p 直出成片 + 剪映 11.9.3 工程包 + `vtuber-art` 封面移交**
   - 直出 `1920×1080 @ 30fps` 高码率成片（`h264_nvenc` 硬编，支持 `--recomposite-only` 5 秒极速重合成）；
   - 同步输出 `jianying_pack/`（1080p 纯净无字幕底片 + 独立人声轨 `vocals_cut.wav` + 独立音效轨 `sfx_track.wav` + 严格零重叠双轨 SRT + 导入指南），绕开高版本剪映草稿加密限制；
   - 自动探帧生成 16:9 速成封面与可直接移交 `vtuber-art` 的 `vtuber_art_brief.md`。

---

## 二、快速安装与环境自检

### 1. 基础环境要求
- Windows 10/11 或 Linux（推荐配备 NVIDIA GPU 以开启 CUDA 推理与 `h264_nvenc` 硬编；无独显时自动回退 CPU + `libx264`）
- Python `3.11 ~ 3.12`、`uv` 包管理器、带 `libass` 滤镜的 `FFmpeg`
- （推荐可选）安装圆润手工感免费商用字体：[仓耳渔阳体 W05](https://www.tsanger.cn/) 或 [霞鹜漫黑 LXGW Marker Gothic](https://github.com/lxgw/LxgwMarkerGothic)（未安装时自动回退鸿蒙黑体 / 阿里巴巴普惠体 / 微软雅黑粗体）

### 2. 一键同步依赖与自检
```powershell
uv sync
# 如需处理“带歌手演唱的背景音乐”直播录播，推荐额外安装语音增强可选依赖：
# uv sync --extra hq-audio
uv run vclip check
```

---

## 三、标准使用流程

### 方式 A：交给 AI 助手全流程协作（推荐）
直接用支持 `SKILL.md` 的 AI 编程工具打开本仓库（或安装全局插件后在任意目录对话），把录播视频或压缩包发给助手即可：
> `@录播视频.mp4 帮我做成 B 站手工风切片`

AI 会自动按 `.agents/skills/vtuber-clip/SKILL.md` 规范执行：**转写 → 看标尺帧定构图 → 对齐剪辑方向 → 写 `director_script.json` 并跑反 AI 体检 → 防吞字分离与混音 → 1080p 渲染 → 抽关键帧多模态自检交付**。

### 方式 B：命令行手动分步 / 二次调试（旗舰 v7 管线）
```powershell
# 1. 语音与笑声转写分析（产出 work/<录播>/transcript.json 与 transcript_digest.md）
uv run vclip analyze "input/录播.mp4" --profile example_vtuber

# 2. 抽取原片与像素/MarginV 坐标尺图（测量字幕避让高度与左侧真实弹幕框坐标）
uv run vclip inspect-frames "input/录播.mp4" --count 4

# 3. 编写/修改 work/<录播>/director_script.json（可参考 examples/director_script_template.json）后运行自动体检
uv run vclip audit "work/录播/director_script.json"

# 4. 一键跑完：防吞字人声分离 -> -15.5 LUFS 零漂移混音 -> 1080p 成片 + 剪映包 + 封面 + 质检抽帧
uv run vclip hq-pipeline "work/录播/director_script.json"

# 5. 微调字幕/花字/弹幕框/运镜后 5 秒极速重合成（复用 1080p 净片与母带混音）
uv run vclip hq-render "work/录播/director_script.json" --recomposite-only
```

---

## 四、如何打包分发与跨目录安装 Skill

### 1. 一键导出纯净分发包（发给他人或上传开源仓库）
本机 `input/`、`work/`、`output/` 下的个人录播与缓存无需手动清理，直接运行：
```powershell
uv run vclip export-dist
```
将在 `dist/vtuber-clip-kit/` 与 `dist/vtuber-clip-kit.zip` 生成几百 KB 的轻量脱敏分发包（仅含核心源码、`.agents/skills/vtuber-clip`、脱敏主播模板、导演脚本模板、自动化测试与 B 站实证规范文档；13 枚音效与默认 Lo-Fi BGM 会在接收方首次运行时由内置 DSP 自动合成）。

### 2. 在其他 Agent 中独立挂载 Skill
- **Antigravity / OpenCode / Codex**：克隆或解压项目后打开根目录即自动识别 `.agents/skills/vtuber-clip`。若想跨工作区全局使用，将 `.agents/skills/vtuber-clip` 复制到全局插件或技能目录，并在该技能目录下新建 `engine_config.json`：
  ```json
  { "engine_root": "E:/你的路径/vtuber-clip-kit" }
  ```
- **Claude Code**：将 `.agents/skills/vtuber-clip` 复制到 `~/.claude/skills/vtuber-clip` 并同样配置 `engine_config.json`（或在系统环境变量设置 `VCLIP_HOME`）。

---

## 五、二次开发与架构扩展
详细的模块职责、数据流、新增音效/花字/运镜滤镜/审核规则的扩展接口说明，请查阅 **[二次开发与持续优化指南 (`DEVELOPMENT.md`)](./DEVELOPMENT.md)**。

---

## 六、许可证

本项目采用 [`AGPL-3.0-only`](./LICENSE)。
