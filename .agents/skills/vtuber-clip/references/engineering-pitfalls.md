# 工程、环境依赖与 FFmpeg 避坑指南

本手册汇总真实项目踩坑后验证通过的硬性工程约束，**编写任何自定义合成/分析脚本前必读**。

---

## 1. Python 虚拟环境与依赖清单（禁止盲 import）

- **主环境**：引擎根目录 `.venv`（Python 3.11 + PyTorch CUDA）。所有脚本统一通过 `run_vclip.py` / `media_tools.py` 或 `.venv\Scripts\python.exe` 执行，**不要调用系统全局 Python**。
- **主 `.venv` 已可用核心包**：`torch`（`cu124`）、`torchaudio`、`funasr`、`modelscope`、`soundfile`、`scipy`、`numpy`、`pillow`、`pydantic`、`pyyaml`、`fastapi`、`typer`、`rich`、`audio-separator`、`onnxruntime`。
- **主 `.venv` 未安装（禁止在脚本中盲目 import）**：
  - ❌ `cv2`（OpenCV）→ 改用 `PIL.Image` + `numpy` 或 FFmpeg 抽帧；
  - ❌ `faster_whisper` → 改用 `vclip.analyze.asr.transcribe_audio`（FunASR + SenseVoice）；
  - ❌ `fontTools` → 改用 `media_tools.py check-font`（基于 `PIL.ImageFont.getbbox()` 实测）。
- **超分与扩展环境**：如绿幕 4× AI 超分需要 `spandrel`，可先探测本机独立环境（如 `ComfyUI/.venv`），避免破坏主 `.venv` 依赖树。
- **依赖安装红线**：在 Windows `.venv` 中用 `uv pip` 补装任何包（如 `audio-separator` / `onnxruntime-gpu`）前，**必须先加 `--dry-run` 预检**，严禁意外卸载或降级 `torch+cu124`；标准库 `wave` 解析长/24-bit/float WAV 易出错，**所有 WAV 读写一律使用 `soundfile`**。

---

## 2. FFmpeg 8 / 9 五大核心避坑铁律

| # | 踩坑现象 | 根因 | 唯一正确做法 |
| :--- | :--- | :--- | :--- |
| 1 | `Unrecognized option 'filter_complex_script'` | **FFmpeg 8.0+ 已移除 `-filter_complex_script`** | 复用 `vclip.utils.ffmpeg.get_filter_complex_script_flag()`（FFmpeg 8 返回 `-/filter_complex`）或直接内联 `-filter_complex` |
| 2 | 写了推镜代码但画面纹丝不动（`1.0x` 原地站桩） | FFmpeg `crop` 滤镜只在初始化求值一次 `w`/`h`，**不支持逐帧动态改变 `w`/`h`** | 改用：`静态基础裁切 crop` → `scale=w='trunc(OUT_W*(zoom_expr)/2)*2':h=...:eval=frame:flags=lanczos` → `固定宽高动态 x/y 的 crop` |
| 3 | 三段视频 `concat=n=3` 报 `Error binding filtergraph` / 管线连接失败 | 经过 RGBA `overlay` 的分支与纯 `scale` 的 B-roll 分支像素格式/SAR 不一致 | 在进入 `concat` 前，**每一路视频末尾显式追加 `format=yuv420p,setsar=1`** |
| 4 | Python 管道推流渲染跑到 `100%` 处永久挂起死锁 | `subprocess.Popen` 开启了 `stderr=subprocess.PIPE`，但 FFmpeg 持续输出进度且主进程未消费 stderr 导致 OS 管道缓冲写满 | 给 FFmpeg 编码子进程**强制加 `-v error` 并统一使用 `proc.communicate()` 收尾** |
| 5 | 切片音频严重滞后或提前达 `2140 ms` | 对录播 MP4 使用 FFmpeg `-ss` 局部 seek 提音（即使两段式 seek 仍会受 GOP 关键帧影响） | **禁止对 MP4 用 `-ss` 局部提音**：先一次性顺序解码导出全片 `orig_48k.wav`，再用 `soundfile` 按采样点精准切片 |

---

## 3. 引擎内部对象签名、磁盘性能与工具链坑

1. **`vclip` 内部 API 常见误用**：
   - `load_profile(name, cfg)` 第二参数是 `AppConfig` 对象（不是文件路径字符串），且返回 `(VtuberProfile, AppConfig)` 二元组；
   - `probe_media()` 返回 Pydantic v2 `MediaInfo` 模型，序列化必须用 `.model_dump()` / `.model_dump_json()`，**不能用 `dataclasses.asdict()`**；
   - `HQTimeline` 片段对象属性为 `.duration`（不是 `.dur`）；
   - `transcribe_audio` 直接从 `vclip.analyze.asr` 导入（没有 `run_asr`）；直接实例化 FunASR `AutoModel` 可能触发在线下载，应优先复用 `vclip.analyze.asr` 缓存配置。
2. **Windows 字体与 `libass` 坑**：
   - 安装在 `%LOCALAPPDATA%\Microsoft\Windows\Fonts` 的用户字体容易被 `libass` 漏扫回退宋体。将选定字体拷贝至项目 `fonts/` 并显式传入 `-vf "ass='...':fontsdir='...'"`；对 W05 等极粗字重在 ASS 中设 `Bold=0` 防笔画糊连。
3. **粒子层磁盘爆炸坑**：
   - 严禁以 `utvideo` 无损 RGBA 预生成整片 `60fps` 粒子缓存（30s 即达 `1.8+ GB`）。改为 GPU 实时叠加或仅预烘 **6~8 秒无缝循环** 轻缓存。
4. **PowerShell 5.1 语法与退出码**：
   - 禁用 `&&` / `||`；复杂多行内联 Python 改用单引号 here-string（`@' ... '@ | python -`）或独立 `.py` 文件；`rife-ncnn-vulkan` 把 Vulkan 初始化日志打到 stderr，PowerShell 可能标记异常但退出码 `0` 即成功。
5. **交互与高阶工具链**：
   - 方案写到“请先确认以下问题”或成片交付时，必须在同回合调用 `ask_question`；
   - 杜比视界 P8.4 封装需确认本机 `dovi_tool` 与 `MP4Box` 路径；所有 RPU 生成与封装帧数必须以实际编码输出 `len(l1_frames)` 为准，不可硬编码源视频标称帧数。
