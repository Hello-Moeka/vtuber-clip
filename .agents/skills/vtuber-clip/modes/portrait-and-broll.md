# 竖屏短视频（3:4 / 9:16）与外部参考视频插播模式

适用于需要将横屏主播录播改制为抖音/小红书/B站竖屏信息流短视频（`3:4` `1080×1440` 或 `9:16` `1080×1920`），或需要在主片中段无缝插播外部原梗教学/对比视频形成笑点闭环的场景。

---

## 1. 画幅歧义确认与架构边界

1. **画幅术语防歧义**：中文口语常把竖屏 `3:4` 说成“4:3 竖屏”。遇此类表述默认按 **`3:4` 竖屏（`1080×1440`）** 规划并在方案中明确写出像素宽高；默认不制作封面（由用户单独做）。
2. **当前引擎边界**：`vclip hq-render` 主干目前硬编码 `1920×1080` 单源视频。因此本模式采取 **“复用 `vclip` 核心组件 + 项目工作目录独立合成脚本”** 策略：
   - **直接复用**：`director_script.json` + `audit` 门禁、`HQTimeline` 时间映射、`vclip.audio` 分离/润色/`_two_pass_loudnorm`/`mixer`、`hq_overlays`（`build_hq_ass` / `render_head_prop_sticker` / `_draw_double_stroke_text` / `resolve_variety_font`）及 `vclip.utils.ffmpeg`。
   - **严禁**：直接修改 `src/vclip/render/hq_renderer.py` 的全局 `TARGET_W/TARGET_H` 破坏现有 16:9 横屏主干回归。

---

## 2. 横裁竖构图与动态运镜铁律

1. **单次精裁去边栏杂物**：先用 `inspect-frames` 标尺图定位角色头肩核心框，直接按目标竖屏比例计算静态基础裁切 `[base_x, base_y, base_w, base_h]`（如 `1920×1080` 裁出 `720×960` 避开左右背景字与悬浮小饰品），确保人物头顶发饰/帽球上方留出充足顶部呼吸区以安置顶部花字与手绘贴纸。
2. **FFmpeg 动态缩放铁律（严防运镜静默失效）**：
   - FFmpeg `crop` 滤镜的 `w/h` **只在初始化求值一次**，绝不会随 `t` 变化！
   - 必须采用：`静态基础裁切 crop(base_w, base_h, base_x, base_y)` → `scale=w='trunc(OUT_W*(zoom_expr)/2)*2':h='trunc(OUT_H*(zoom_expr)/2)*2':eval=frame:flags=lanczos` → `crop=w=OUT_W:h=OUT_H:x='...':y='...'`。
   - 竖屏下 `shake` 振幅需适当放大（如 `amp_x≈18, amp_y≈14`），并在脚本测试阶段确认静态基础裁切与动态缩放表达无语法报错。
3. **字体选型与 `bw_freeze` 字幕同步**：
   - 搞笑/整活竖屏优先推荐 `ZCOOLKuaiLe-Regular.ttf`（站酷快乐体）等高辨识度手绘圆胖字（跑 `media_tools.py check-font` 验零缺字）；
   - `bw_freeze` 黑白快门定格切换瞬间，若跨越同一句 `curated_cues`，必须将该句精准拆分为两段，后半段显式指定 `"style": "MainBW"`（炭黑描边），避免黑白画面上挂着彩色描边字；
   - 竖屏合成图层顺序固定为：`vcam(含bw_freeze) → vignette → head_props → top_punchline → ass`。成片渲染完成且无报错即直接展示给用户人工验收并附满意度收集。

---

## 3. 外部参考视频插播（B-roll / 原梗闭环）双轨规范

当用户要求在主片某切点（如“让我们先看一眼视频”之后）插入第二路外部视频（如 Part A 主播 → Part B 外部视频 `[1:v]` → Part C 主播）：

1. **音频防炸耳与采样零漂移（必做）**：
   - 先用 `ffprobe` / `loudnorm` 探测外部视频原始响度（平台下载视频常高达 `-7 LUFS`，直接拼接必炸耳）。
   - 对截取的 `[insert_start, insert_end]` 外部音轨执行 `_two_pass_loudnorm` 降压标准化至 **`-15.5 LUFS / -1.2 dBTP`**，样本数精确锁定为 `round(insert_dur * 48000)` 并加 `15ms` 边缘淡入淡出。
   - 同步切分并三段拼接 `master_mix.wav`、`vocals_cut.wav`、`sfx_track.wav`（确保剪映包全轨零漂移一致）：Part B 期间**静音主播 BGM、SFX 轨填零静音**，仅在 A→B / B→C 切点轻叠转场音（如 `whoosh` 音量 `~0.24`）。
2. **视频三段异构流标准化拼接**：
   - Part B 外部参考视频通常自带原硬字幕/标题，应保持原汁原味：**跳过主播暗角、跳过动态运镜、跳过重复 ASS 字幕**，仅等比缩放填充目标画幅并保留自带字母安全区。
   - **FFmpeg 9+ `concat` 铁律**：Part A/C 经过了 RGBA `overlay` 而 Part B 仅经过 `scale`，三路输入 `concat=n=3:v=1:a=0` 前**每一路末尾必须显式接 `format=yuv420p,setsar=1`**，否则必报滤镜图连接失败。
   - Part C 的 ASS 字幕、贴纸、`bw_freeze` 时间戳全部整体平移 `+insert_dur`，且 Part C 的局部运镜表达式时钟归零（`t_local = dst_t - split_sec`）。
3. **同比例精简交付**：输出对应竖屏成片、`jianying_pack/`（`竖屏纯净无字幕.mp4` + 三段对齐分轨 WAV + 零重叠双轨 SRT）与 `bilibili_meta.md`（含插播章节），默认不生成封面；交付后同回合调用 `ask_question` 收集满意度与意见。
