# `vclip` B 站高赞真人手工风切片生产与工程改造指南

> **文档定位**：将本次 **170 条真实 B 站正片画面核验切片**（含 128 条高清流 FFmpeg 实测）的核心规律，直接翻译为可落入本项目 `E:\OpenCode\AI切片` 代码库（`config.yaml`、`profiles/*.yaml`、`director_script.json`、`src/vclip/planner/prompt.py`、`src/vclip/render/hq_overlays.py`、`src/vclip/render/hq_renderer.py`、`src/vclip/audio/mixer.py`、`src/vclip/audio/sfx_bank.py`）的**精确参数标准、JSON Schema 扩展与代码改造清单**。

---

## 一、核心参数对标总表（当前 `vclip` vs 170 条高赞实测最优值）

| 模块 / 参数 | 当前 `vclip` 现状 | 170 条真实正片实证基准 | 建议目标值（改造后） | 对应文件 |
| --- | --- | --- | --- | --- |
| **冷开场钩子策略** | Prompt 强制每条加 3~5s `高能预告` | 58.2% 直接开讲；13.5% 冷开场预告；5.3% 弹幕白卡（超高赞） | 按题材四选一：`direct_entry` / `danmaku_spotlight` / `teaser_cold_open` / `title_card` | `planner/prompt.py`、`schema.py` |
| **去气口阈值** | `min_pause_to_cut: 0.85`（全局一刀切） | 过检中位静音 `1.47%`（71.9% ≤3.5%），但喜剧留白需保留 | 常规收紧至 `0.48s`，增加段级 `preserve_comedic_pause: true` 豁免 | `config.yaml`、`render/jumpcut.py` |
| **硬烧滚动弹幕** | `danmaku.render_on_final: true` | 密弹幕遮屏是正片淘汰重灾区；高赞用单条真实弹幕放大 | **默认改为 `false`**，用 `danmaku_spotlight` 替代滚屏弹幕 | `config.yaml` |
| **原直播 UI 处理** | 硬编码星野九穗裁切+模糊双翼+黑紫底遮罩 | 38.8% 保留全景 / 28.8% 平时全景+爆点推近 / 22.4% 适度裁切 | 抽离 4 档 `reframe_mode` 写入 `profiles/*.yaml` | `render/hq_renderer.py`、`profiles/*.yaml` |
| **爆点镜头缩放幅度** | `zoom_scale: 1.12`，硬上限 `min(1.24, ...)` | 53.5% 用推近特写；爆点怼脸 `1.45x~2.2x`，SC 特写 `2.5x~3.5x` | 放开上限至 **`2.4x`**（ROI 特写至 `3.2x`）；`punch_zoom` 默认 `1.55x`，attack `80ms` | `render/hq_renderer.py`、`config.yaml` |
| **1080p 主字幕字号/描边** | `62px`（5.7%）、`Outline=4.8`、`MarginV=46`、微软雅黑 | 99.4% 无底框；字高 `6.0%~7.8%`；横屏距底中位 `5.0%`（遇底栏 `10%~15%`） | 字号 **`70px`（6.5%）**、`Outline=5.8`、常规 `MarginV=54`、避底栏 `MarginV=116`；优先圆黑/综艺粗体 | `render/hq_overlays.py`、`config.yaml` |
| **黑白滤镜字幕联动** | 进 `bw_freeze` 字幕仍保持彩色描边 | 标杆 `BV1YG4y1r7gC` 黑白帧字幕描边同步变炭灰 | 进入 `bw_freeze` 区间时 ASS 自动切 `MainBW`（炭黑描边 `#1A1A1A`） | `render/hq_overlays.py` |
| **花字与卡片克制度** | v2 已去弹窗；但缺少全片频率上限约束 | **0% 网页弹窗卡**；53.5% 显式极简克制；即现即走 | 强制无框双描边+微倾 `-6°~+6°`；**密度预算器限制 ≤3.5 次/分，单次停留 1.2~2.2s** | `render/hq_overlays.py`、`planner/audit.py` |
| **常驻角标水印** | `watermark_enabled: true` | 头部手工切片几乎零常驻文字框 | 默认 `watermark_enabled: false`（若开启则纯无框小字且透明度 ≤25%） | `config.yaml`、`render/hq_overlays.py` |
| **BGM 节奏与音效** | 全程连续 -20dB 闪避；9 种基础 SFX | 暴言/冷场瞬间 **BGM 骤停断电 1~2.5s** 是核心喜剧放大器 | 新增 `bgm_dropouts` 轨道；`sfx_bank.py` 补齐 `record_scratch`、`smpte_beep`、`shutter`、`bonk` | `audio/mixer.py`、`audio/sfx_bank.py` |

---

## 二、编导脚本与 Prompt 升级规范（`planner/prompt.py` + `director_script`）

### 2.1 `hook_mode` 智能路由规则（替代强制片头预告）

在 `STAGE1_SYSTEM_PROMPT` 与 `director_script.json` 顶层增加 `hook_mode` 字段，严禁再把所有切片都塞进 4 秒“高能预告”：

| 切片类型与时长 | 推荐 `hook_mode` | 画面与时间结构 | 真实高赞参照 |
| --- | --- | --- | --- |
| `<90s` 单点爆梗 / 嘴瓢事故 / 神反转 | `"direct_entry"` | `hook: null`，00:00 直接从冲突第一句切入，绝不剧透包袱 | `BV1BL4y1g7sR`（189.9万播）、`BV1wrWy64E3Y`（14.8%赞） |
| 读 SC / 回应奇葩弹幕 / 提问箱 | `"danmaku_spotlight"` | `0.0s~2.2s` 原直播背景高斯虚化 + 居中 `2.4x` 放大触发弹幕/SC 区域 + `pop` 音效 | `BV1FDwPeVE48`（21.9%赞）、`BV1ZS411A7sr`、`BV1QMR5YKE8e` |
| `>=110s` 多包袱串烧 / 慢热长故事 | `"teaser_cold_open"` | 截取中后段最炸 `2.5s~4.5s`（配微倾无框“高能预告”花字，禁止紫金胶囊按钮），`0.18s` 白闪+`whoosh` 进正片 | `BV1Lh1bB9EWa`、星野九穗 16 省地狱冷笑话（150s） |
| 离谱社死 / 悬念反转小剧场 | `"title_card"` | `0.0s~1.8s` 原画面压暗 65% + 居中纯漫画白底黑边对话卡或极简大字 | `BV1jq6dY4EyC`（23.2%赞） |

### 2.2 喜剧节奏与去气口平衡规则

1. **常规口播目标**：`silence_ratio <= 2.5%`，对应 `config.yaml` 中：
   ```yaml
   jumpcut:
     enabled: true
     min_pause_to_cut: 0.48   # 原 0.85 偏松，实测收紧至 0.45~0.55s 可逼近 B 站 1.47% 中位静音
     pad_before: 0.14         # 严防吞掉句首辅音（修复星野九穗“叫香飘”丢字坑）
     pad_after: 0.18          # 保留句尾自然气声与笑声起头
     min_segment_sec: 0.35
   ```
2. **喜剧留白白名单**：`director_script.json` 的每个 `segment` 增加 `"preserve_comedic_pause": false`。当主播说完暴论后出现 **0.5~1.5s 死寂憋笑、瞳孔地震、或 3D 肢体社死停顿** 时置为 `true`，`jumpcut.py` 与剪辑器跳过该段静音裁切。
3. **单行字幕质检硬约束（写入 `planner/audit.py`）**：
   - 单行字数严格 `<= 15` 汉字（不含标点）；
   - 禁止单字孤儿行（如 `尸。`、`啊` 单独成句，除非为蓄意 1 秒特写爆字）；
   - 自动剥离句末拖尾逗号与句号（仅保留 `!`、`？`、`……` 等情绪标点）；
   - 严格通过主播 `profiles/<vtuber>.yaml` 的 `corrections` 词典做谐音梗精准锁定，不把刻意制造的谐音梗改回普通词。

---

## 三、原直播间 UI 避让与构图策略配置（`hq_renderer.py` + `profiles/*.yaml`）

不要再对所有视频套用硬编码的模糊侧翼重构图。请在 `profiles/<vtuber>.yaml` 中新增 `framing` 配置块，由 `hq_renderer.py` 动态读取：

```yaml
framing:
  # 可选值: native_full | smart_lift_sub | mild_crop | studio_reframe
  reframe_mode: "smart_lift_sub"
  face_anchor: [0.52, 0.40]          # 主播面部中心归一化坐标，供 punch_zoom 精准锁定五官！
  bottom_ui_bar_pct: 0.08            # 若原直播间底部有滚字条/灯牌条，填其占屏高比例（0.0 表示干净）
  mild_crop_scale: 1.18              # reframe_mode="mild_crop" 时的无羽化干净放大倍率
  # 仅当 reframe_mode="studio_reframe"（极端脏 UI 如星野九穗底部 1/3 白框）时生效：
  studio_crop_box: [264, 0, 710, 454]
  use_bottom_scrim: false            # 常规直播间默认 false！仅极端杂乱底色才启用浅渐变托底
```

**4 种模式选用决策树（严格对应 170 条正片实证）**：
1. **`native_full`**（覆盖约 39% 干净直播间）：原片 16:9 无底部杂栏，直接原比例拉 1080p，字幕 `MarginV = 54px`（5.0%），依靠爆点 `punch_zoom`（1.55x~1.9x）动态甩开两侧 UI。
2. **`smart_lift_sub`**（最推荐的通用防撞车模式）：原片底部 6%~10% 有滚字灯牌/键盘/成员栏（如 `BV1qPb8zPEwx`、`BV1xh411x7xQ`），**不裁切画面、不加黑遮罩**，仅自动计算 `MarginV = int(1080 * (bottom_ui_bar_pct + 0.025))`（约 `110~140px`），让字幕清爽悬浮于原底栏正上方。
3. **`mild_crop`**（覆盖约 22% 边栏杂乱直播间）：像 `BV1YG4y1r7gC` 那样用 `1.15x~1.22x` 干净居中放大直接切掉顶部跑马灯与左侧礼物框，**绝不拼高斯模糊侧翼**。
4. **`studio_reframe`**（极端脏 UI 专用，如星野九穗原片）：仅当底部 >25% 为无法避让的巨型白底聊天框且左右满屏礼物栏时启用无痕羽化重构图。

---

## 四、字幕与手工花字精确渲染规范（`hq_overlays.py`）

### 4.1 1080p ASS 主字幕推荐参数模板

```ini
; 推荐字体加载顺位（优先圆润综艺粗黑，避免办公感默认雅黑）：
; 1. 思源黑体 CN Heavy / Source Han Sans CN Heavy
; 2. 阿里巴巴普惠体 2.0 85 Bold / Alibaba PuHuiTi 2.0 85 Bold
; 3. 方正粗圆简体 / FZCuYuan-M03S
; 4. 站酷快乐体 / 微软雅黑 Bold（兜底）

; 单人主播常规主字幕（字高约 6.5% 屏高，距底 5.0%，无底框厚描边）
Style: Main,Source Han Sans CN Heavy,70,&H00FFF9FD,&H000000FF,&H0052143E,&H881E0814,-1,0,0,0,100,100,1.2,0,1,5.8,2.4,2,80,80,54,1

; 遇原直播间底部滚字条时自动启用（MarginV 动态抬升至 116px ≈ 10.7%）
Style: MainLift,Source Han Sans CN Heavy,70,&H00FFF9FD,&H000000FF,&H0052143E,&H881E0814,-1,0,0,0,100,100,1.2,0,1,5.8,2.4,2,80,80,116,1

; 进入 bw_freeze 黑白定格瞬间自动切换（描边转纯炭黑，杜绝彩色描边违和）
Style: MainBW,Source Han Sans CN Heavy,70,&H00FFFFFF,&H000000FF,&H001A1A1A,&H90000000,-1,0,0,0,100,100,1.2,0,1,6.0,2.6,2,80,80,54,1

; 暴击/破防情绪整行变色（红描边或亮黄描边，无需加卡片）
Style: MainRage,Source Han Sans CN Heavy,76,&H00FFF8E8,&H000000FF,&H001B16B8,&H90180404,-1,0,0,0,100,100,1.4,0,1,6.4,2.8,2,80,80,54,1

; 行内上方极简括号吐槽（主字号 66%，零边框，位于底部字幕正上方或顶部）
Style: CommInline,Source Han Sans CN Heavy,46,&H00D8F4FF,&H000000FF,&H00381642,&H88180814,-1,0,0,0,100,100,1.0,0,1,4.2,1.8,2,90,90,132,1
```

**多人联动分色铁律（85%+ 实证规范）**：
- 保持 `PrimaryColour = &H00FFFFFF`（纯白填充）不变，**仅按角色应援色切换 `OutlineColour`**（如主播 A 深紫 `&H00661A4A`、搭档 B 深青 `&H006E5A0E`、搭档 C 暖棕 `&H00184488`）；
- 当两句台词时间戳重叠（抢话修罗场）时，自动把后开口者抬高一层至 `MarginV = 136px` 实现**双行分色叠排**，或双人分屏时按 `Alignment=1/3`（左下/右下）空间锚定（复刻 20.29% 赞标杆 `BV1xN411v7WV`）。

### 4.2 “真人手工感”包装密度预算器（强制防 AI 堆料）

在 `hq_overlays.py` 与 `planner/audit.py` 中落实以下 **4 条反 AI 味铁律**：
1. **绝对禁止网页 UI 组件**：零圆角毛玻璃背景框、零定位图标/警告徽章、零百科前缀（`简称X · 谐音：`）；
2. **密度硬上限**：花字 + 贴纸 + 顶部吐槽合计 **`<= 3.5` 次/分钟**（每条停留 **`1.2s ~ 2.2s`**，即现即走）；单帧除主字幕外最多同时存在 **1 个**视觉强调元素；
3. **4 类推荐轻量化手工组件**（全部透明 PNG + 双层描边 + 微倾 `-6°~+6°`）：
   - `frameless_kinetic_text`：双描边渐变斜角大字 + 极简口语括号小注（沿用并泛化星野九穗 v2 样式）；
   - `native_danmaku_spotlight`：截取原视频 ROI `[x, y, w, h]` 放大 `2.4x` + 轻白边阴影，底层原画面做 `gblur=sigma=18,eq=brightness=-0.18`（1.5~2.5s）；
   - `head_doodle_sticker`：锚定在 `face_anchor` 右上/左上偏移处的单枚白边小贴纸（`?` / 蓝汗滴 / 乱线团 / 亮灯泡 / 小木鱼，大小 `80~120px`）；
   - `corner_counter`：左上角纯白粗体黑描边无框实时计数器（如 `功德 -1` / `尖叫 *3`）。
4. **常驻角标退场**：默认关闭右上角文字水印（`watermark_enabled: false`）；如用户主动开启，字号 `<=24px`、不透明度 `<=25%`、纯无框。

---

## 五、镜头语言与音频混音代码改造点（`hq_renderer.py` + `audio/`）

### 5.1 `_build_camera_filter_chain`（`src/vclip/render/hq_renderer.py` L461~548）改造点

1. **放开缩放上限并区分 4 档运镜**：
   - 将 L487 `inten = max(0.04, min(0.22, cc.intensity))` 与 L529 `min(1.24, ...)` 升级为支持 `max_zoom = 2.40`（`roi_zoom` 可达 `3.20`）；
   - 推荐默认力度与包络：
     - `zoom_in`（缓慢推进铺垫）：`intensity = 0.15 ~ 0.25`（即 `1.15x ~ 1.25x`），缓入缓出；
     - `punch_zoom`（爆点/嘴瓢/破防怼脸）：**`intensity = 0.45 ~ 0.85`（即 `1.45x ~ 1.85x`）**，`attack = 0.08s`（约 2~3 帧干脆弹入），`release = 0.12s` 利落回弹；
     - **`roi_zoom`（新增，原 SC / 弹幕 / 网页局部特写）**：接受可选 `anchor: [cx, cy]`（默认回退 `profile.framing.face_anchor`），推至 `2.2x ~ 3.0x`，配合 `x_expr = (iw - ow) * cx` 精准对焦目标区域；
     - `bw_freeze`（石化/叠甲）：持续 `1.5s ~ 3.5s`，配 `hue=s=0` + `eq=contrast=1.22` + `vignette=PI/3.6` + 极缓推进 `1.08x`，全片硬限 **≤2 次**；
     - `shake`（尖叫/震击）：持续 **`0.35s ~ 0.75s`**，全片硬限 **≤2 次**，避免头晕。

### 5.2 `bgm_dropouts` 与新增综艺音效（`src/vclip/audio/mixer.py` + `sfx_bank.py`）

1. **在 `mixer.py` 的 BGM 闪避包络中叠加 `bgm_dropouts`**：
   - Schema：`bgm_dropouts: [{src_start, src_end, fade_out_ms: 45, fade_in_ms: 180, reason}]`；
   - 实现逻辑：在计算完基于人声 RMS 的侧链闪避增益曲线 `duck_env` 后，对每个映射后的 `[dst_s, dst_e]` 区间将 `duck_env` 乘以 0（左缘 45ms 余弦急刹，右缘 180ms 柔和回切）；在“离谱暴言 / 突然冷场 / 黑白叠甲”处触发，无需换曲即可获得顶级真人剪辑节奏反差。
2. **在 `sfx_bank.py` 的 `REQUIRED_SFX_KEYS` 中按优先级新增 4 枚高频综艺音效**：
   - `record_scratch`（P0）：0.35s 频扫噪波唱片急刹，精准绑定 `bgm_dropouts` 起点；
   - `smpte_beep`（P0）：0.28s 柔和 1kHz 正弦短哔（峰值限制 -12dBFS 防刺耳），绑定 0.3s 彩条切镜或谐音消音；
   - `shutter`（P1）：0.18s 清脆机械快门咔嚓，绑定 `bw_freeze` 定格帧 `0ms` 处；
   - `bonk`（P1）：0.25s 空心木质/金属搞笑闷敲，绑定吐槽反杀与弹幕拷打瞬间。

---

## 六、单条切片出片前自检清单（QA Gate）

每次运行 `vclip` 生成成片前，按以下 8 项对照核验（可逐步固化进 `planner/audit.py` 自动化门禁）：

1. [ ] **开头 3 秒检验**：`<90s` 短切片是否直接进正文或弹幕白卡聚光灯（未剧透包袱）？`>=110s` 多段串烧是否有强冷开场？
2. [ ] **静音与留白检验**：全片 FFmpeg 实测静音占比是否 `<= 3.5%`（非走心/特殊沉默整活），且无被误切掉的喜剧爆笑缓冲？
3. [ ] **字幕避让检验**：100% 无底框厚描边？横屏距底 `5%`（有原底栏时自动抬至 `10%~15%`）？无单字孤儿行、无劈词、无 ASR 同音错字？
4. [ ] **零 AI 弹窗检验**：全片无毛玻璃圆角卡片、无百科腔说明、无常驻胶囊水印、无密弹幕糊脸？
5. [ ] **花字密度检验**：花字 + 贴纸频率 `<= 3.5` 次/分，单次停留 `1.2~2.2s`，绝不遮挡主播双眸？
6. [ ] **运镜力度检验**：爆点 `punch_zoom` 是否果断达到 `1.45x~1.85x`（而非畏手畏脚的 `1.10x` 慢爬）？黑白定格是否同步切换炭黑字幕描边？
7. [ ] **听觉反差检验**：成片响度稳定 `-15.5 ± 0.5 LUFS`、True Peak `<= -1.0 dBTP`、零削波、且关键暴言/冷场处有 BGM 断电或急刹音效？
8. [ ] **剪映可二次精修检验**：`jianying_pack/` 是否完整输出无字幕 1080p 净片、独立人声轨、独立 SFX 轨与分轨 SRT 字幕？
