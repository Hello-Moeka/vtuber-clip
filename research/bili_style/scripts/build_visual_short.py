#!/usr/bin/env python3
"""
Builds `visual_short.json` (40 real-frame-verified high-quality samples) and
`rejected_visual_short.json` (14 real-frame-rejected samples) from:
- `raw_short.json` (54 candidates from @collector-short)
- `scripts/inspect_meta_short.json` (real FFmpeg cuts/min, silence_ratio, resolution)
- Manual eye-verified visual observations of all 54 3x3 HD contact sheets.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

BASE = Path(r"E:\OpenCode\AI切片\research\bili_style")
RAW_PATH = BASE / "raw_short.json"
META_PATH = BASE / "scripts" / "inspect_meta_short.json"
OUT_VISUAL = BASE / "visual_short.json"
OUT_REJECTED = BASE / "rejected_visual_short.json"


# 14 real-frame visual rejections (verified directly on 3x3 HD contact sheets)
REJECTED_ANNOTATIONS: dict[str, dict[str, str]] = {
    "BV1PgBfBNEjN": {
        "reject_category": "非直播切片-竖屏美食配音短视频",
        "reject_reason": "实看正片720x960竖屏帧图：全程为烤鸡/蛋挞/火锅/薯条等实拍美食B-roll混剪+底部Q版立绘贴纸+居中黄白渐变歌词字，完全无直播间画面与直播互动，属独立制作的竖屏音乐/美食配音短视频，非虚拟主播直播切片。",
    },
    "BV1seYKzFEow": {
        "reject_category": "非直播切片-竖屏独立段子短视频",
        "reject_reason": "实看正片720x960竖屏帧图：顶栏常驻“泰语教学”花字，底部配三行泰文/谐音/中文教学字幕，无直播画面与弹幕互动，且简介注明由AI提取泰文并参考抖音博主录制，属独立拍摄剪辑的搞笑教学短视频，非直播切片。",
    },
    "BV1u2iPeyEKB": {
        "reject_category": "全程无字幕且画面完全静止",
        "reject_reason": "实看正片976x720帧图：27.5秒全程为单张静止黑白Q版躺平插画（cuts/min=0.0），画面零运动、零剪辑变化、全程无任何字幕或花字包装，不满足高质量直播切片视觉标准。",
    },
    "BV19M411m7P6": {
        "reject_category": "非直播切片-萌宠配音短视频",
        "reject_reason": "实看正片360x640竖屏帧图：主体为实拍宠物兔视频+主播Q版头像贴纸跟拍配音，结尾#9明确标注“萌宠小动物配音 每周四、周天更新”，属独立萌宠配音短视频而非直播切片。",
    },
    "BV177TfzhEyB": {
        "reject_category": "无剪辑包装的静态竖屏独白",
        "reject_reason": "实看正片720x1280竖屏帧图：24.2秒全程单机位固定正面立绘（cuts/min=0.0），无直播间交互痕迹、无任何运镜推拉、无转场与花字贴片，仅居中偏下平铺极简小号默认白字幕，疑似独立录制段子且视觉剪辑感极弱。",
    },
    "BV1Ke4y1f7hD": {
        "reject_category": "非直播切片-实拍玩偶恶搞短视频",
        "reject_reason": "实看正片640x360帧图：前18秒为纯黑底复古颗粒滤镜“前情提要”文字PPT（仅#5贴入1张直播截图），后半段为线下沙发实拍纸片人喂蟾蜍恶搞短视频，非虚拟主播直播正片切片。",
    },
    "BV1hwJX6nE8W": {
        "reject_category": "全程无字幕且为3D舞蹈展示",
        "reject_reason": "实看正片720x1280竖屏帧图：45.2秒全程为3D动捕模型竖屏舞蹈/动作展示，全程零字幕、零花字、零语音互动剪辑包装，属舞蹈短视频而非直播切片。",
    },
    "BV1d5JgzHEyo": {
        "reject_category": "非直播切片-新人出道自我介绍视频",
        "reject_reason": "实看正片720x1280竖屏帧图：全程固定竖屏立绘配合居中黄黑字介绍开播时间与人设（“非常开心在b站与各位…”“每天8点至下午2点准时开播”），属独立录制的新V出道自我介绍视频，非直播切片。",
    },
    "BV1Jf29BvEb6": {
        "reject_category": "一刀未剪粗糙直出/高静音无包装",
        "reject_reason": "实看正片1280x720帧图与FFmpeg实测：137.3秒全程纯黑底单机位静止头像（cuts/min=0.0），音频静音占比高达28.3%未做去气口处理，底部仅默认极细白字且几乎无描边、零运镜零花字，属粗糙直出低质口播。",
    },
    "BV1uvVD6bE9c": {
        "reject_category": "非直播切片-纯黑底口播声明视频",
        "reject_reason": "实看正片1280x720帧图：开头“大家好，相信大家看到封面…”纯黑背景居中立绘录屏口播回应未成年退款事件，中段贴微信聊天记录截图、结尾大字“谢谢大家”，属独立录制的瓜田澄清/声明视频而非直播切片。",
    },
    "BV1xqH16cEoo": {
        "reject_category": "非直播切片-竖屏第一人称角色扮演剧场",
        "reject_reason": "实看正片720x1280竖屏帧图：开头顶部白字“当你有个有点阴晴不定的学妹belike:”，全程为3D场景内拿菜刀/喂食等编排好的第一人称竖屏情景小剧场，非直播切片。",
    },
    "BV1PLhw6fEGG": {
        "reject_category": "粗糙自动字幕/偏糊低包装竖屏直出",
        "reject_reason": "实看正片720x1280竖屏帧图：画面偏雾糊、几乎固定单机位（cuts/min=2.2），仅配极小号剪映默认黄字自动字幕且出现“男通吗/谈谈”生硬断行，无直播间互动上下文亦无花字/运镜精剪包装。",
    },
    "BV1eVWJ6BELx": {
        "reject_category": "一刀未剪纯录播段/极高静音占比",
        "reject_reason": "实看正片1280x720帧图与FFmpeg实测：170.7秒全程单机位一刀未剪（cuts/min=0.0），音频静音占比高达63.0%完全未剪气口与等待空白，仅底部平铺常规细小浅蓝描边译文，缺乏短平快或精剪节奏变化。",
    },
    "BV1wWYheeERi": {
        "reject_category": "非直播切片-纯蓝底谐音梗图文PPT",
        "reject_reason": "实看正片1280x720帧图：24.5秒全程为纯蓝背景+竖排谐音文字+鸽子/尼龙袋/汤姆猫/孙子/喜羊羊等网图轮播，全程未出现虚拟主播形象与任何直播画面，非直播切片。",
    },
}


# 40 real-frame-verified HIGH-QUALITY visual analyses
VISUAL_ANNOTATIONS: dict[str, dict[str, Any]] = {
    "BV19WCHBtE7T": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "0~2s直接在原3D直播间画面左上角弹出大号无框粗白字黑描边“弹幕：路人，up声音好甜好可爱”交代触发源，随即直接进入主播声线整活反转，零拖沓。",
        "subtitle_visual": "底部居中距底约8%，中大号圆润粗黑体纯白填充+厚黑描边+柔和投影，无底框；全程精准卡在左右黑色弹幕柱之间，与原直播间UI零冲突；无花哨变色，靠字号厚重感保证手机端一眼清晰。",
        "subtitle_bottom_pct": 8,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极度克制的手工注释风格：仅在00:00.6左上加无框“弹幕：...”引语，在00:36.7口误处左上贴一条极简亮黄细长条“注释：其实这里本来想说 喜欢的play”，全片仅2处叠加、绝不滥用弹窗卡片。",
        "overlay_style_type": "括号/星号吐槽注释",
        "framing_and_camera": "平时保留左右窄黑半透明弹幕柱与居中3D人物（00:00~00:03全景），随后00:07切中景半身，00:21~00:50逐级切入面部近景特写，镜头递进完全贴合情绪升温。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "53.2s零静音（0.0%），4.5 cuts/min但每次机位景别推进都精准踩在包袱节点，中景→怼脸特写的视觉逼近感极强，完播率高。",
        "visual_quality_reason": "百万播放自剪短切片标杆：用极简无框弹幕引语+逐级推进3D特写+单条精准口误黄条注释，证明“少而准”的手工克制比堆砌特效更自然耐看。",
    },
    "BV1wrWy64E3Y": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6起直接切3:4竖屏居中主播大特写并抛弹幕问句“精通三语的v吗”，0.6秒内直接入戏接梗，无任何片头铺垫。",
        "subtitle_visual": "底部居中距底约5%，中粗圆黑体厚黑描边无底框；采用经典“弹幕/提问=明黄字黑边、主播口播=纯白字黑边”双色分化，一眼区分观众与主播对话。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "高度克制无冗余贴纸，仅靠字幕黄白分色与00:11.9突然切纯黑背景制造“冷场/抽象模拟”视觉反差，完全没有AI弹窗违和感。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "将原横屏直播大胆裁切重构为3:4竖屏居中大头像（彻底裁掉原直播间两侧弹幕栏与礼物UI，仅留少许背景），配合12.4 cuts/min快切与黑底瞬间切换。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "29.0s零静音（0.0%）、12.4 cuts/min，三连反转（猫语→摩托车叫→大象叫）每6~8秒一个包袱，去气口极干净，点赞率高达14.83%。",
        "visual_quality_reason": "竖屏重构图+黄白双色区分弹幕/主播字幕的极简短平快典范，30秒内高密度抖包袱，完全适配移动端竖屏流观看体验。",
    },
    "BV1BL4y1g7sR": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6保留完整直播间全景直接放出嘴瓢第一句“你们tmd一群南桐”，2.8s瞬间暴力拉近至面部大特写接连补救越描越黑，前3秒笑点拉满。",
        "subtitle_visual": "底部居中距底约6%，大号厚重黑体纯白填充+深粉红/暗红粗描边，无底框；全景时精准卡在底部滚动公告条正上方避免压字，特写时贴底居中，辨识度极高。",
        "subtitle_bottom_pct": 6,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "零花字、零表情包、零弹窗卡片，100%依靠高频景别跳切与嘴瓢表情特写制造顶级喜剧效果，是“零特效但极具手工剪辑灵魂”的教科书案例。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "教科书级“平时全景+爆点暴力推镜特写”：全景（#1/#6/#7）保留左右今日计划与Comments栏交代“直播间突然涌入很多人”的社死背景，嘴瓢瞬间（#2-#5/#8-#9）秒切面部特写乃至超近眼嘴大特写，顺手将杂乱UI推出屏外。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "23.9s内实测高达37.7 cuts/min（15次景别/画面跳切）、静音仅3.9%，全景与特写交替如鼓点般精准踩在每次口胡重音上，成就190万播放神作。",
        "visual_quality_reason": "190万播放短平快天花板：完美示范“保留全景交代语境+爆点暴力推近甩掉UI+红描边大字”的纯运镜喜剧剪辑法则，极易在vclip中参数化复刻。",
    },
    "BV1ZS411A7sr": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6居中放大主播并直接在左下贴出真实单条弹幕卡“八个总督：8毛钱的榜一”，主播同步爆笑复读，0.5秒即完成前提交代与笑点引爆。",
        "subtitle_visual": "底部居中距底约5%，大号加粗圆黑体纯白填充+厚黑描边，无底框；含括号旁白说明“(高能榜榜一名字)”，与左下弹幕条和画面主体完美错层零遮挡。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "真人手剪视觉语法大全：单条关键弹幕清晰截条贴位（#1/#2/#4/#7），#4配背景高斯模糊居中高亮；#5/#6暗角聚焦+无框抠图真人手指指屏幕与举手枪梗图，节奏克制且每处贴片都紧扣台词。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "前半段居中放大裁切去杂乱右侧舰长栏（#1-#6），中段配合高斯模糊弹幕特写与暗角聚焦，结尾#7-#9刻意缩回带黑边的原直播全景制造“原来他走后榜一真只有3毛钱”的冷场反差感。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "39.8s零静音（0.0%）、9.0 cuts/min，前30秒密集放大推进+梗图打击，最后10秒缩回全景收尾，起承转合极其完整。",
        "visual_quality_reason": "短平快强包装标杆范本：兼顾“裁切去杂乱边栏+单条关键弹幕高亮+无框抠图手指/手枪梗图+结尾缩回全景反差”，极具可复刻价值。",
    },
    "BV1ooofBqE1S": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6保留完整直播间直接开讲，底部同步用方括号“[弹幕：主播感觉很聪明]”交代观众提问，随后主播自信“来我给你演示一下”设下反转钩子。",
        "subtitle_visual": "底部居中距底约5%，大号粗黑体白填厚黑描边无底框；读弹幕或引用弹幕时统一加方括号“[弹幕：...]”且微调暖黄/纯白区分，清晰压在杂乱直播间底景上依然极易读。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "极为克制自然：仅在00:04.2右侧贴一个无框黄色竖大拇指表情贴片，其余亮点全部利用“直接放大原直播间左侧真实弹幕区”来呈现刷屏“啥/啥/啥”的爆笑证据。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "平时保留原直播间丰富全景（左弹幕+右盲盒统计与时钟），00:16~00:21笑点爆发时直接将镜头暴力推近放大到左半屏原弹幕栏（#6/#7满屏“啥”字特写），完全省去重画假UI弹窗！",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "30.3s零静音（0.0%）、11.9 cuts/min，设问(12s)→弹幕满屏“啥”反转(8s)→自嘲收尾(10s)，节奏如单口喜剧般利落。",
        "visual_quality_reason": "最聪明且最无AI味的“原直播弹幕利用术”：不重绘网页弹窗卡片，而是直接推近放大原画面的左侧弹幕区做特写，既真实又极具笑果，10.9%高赞率实至名归。",
    },
    "BV1q9KA6sELV": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接在极干净的无边栏直播画面左上角贴无框白字深蓝描边状态标“读弹幕中：”，直接开读观众温馨铺垫，为结尾谐音/反转笑点蓄力。",
        "subtitle_visual": "底部居中距底约8%，中号圆黑体纯白填充+厚黑描边无底框；结尾00:28.6关键爆梗词“打击”字号瞬间放大约1.6倍居中强调，其余全程保持清爽统一。",
        "subtitle_bottom_pct": 8,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极简克制流：仅前8秒左上常驻无框手剪标“读弹幕中：”，零表情包零弹窗，靠背景场景切换与结尾关键词骤然放大完成喜剧收束。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "原直播画面无任何侧边栏与弹幕框干扰，前半段中景海边背景，00:12.6随转折切至室内暖光背景并略微推进中近景特写。",
        "ui_strategy": "纯净无UI直播源/画中画重构",
        "editing_pacing": "30.7s静音仅3.3%、3.9 cuts/min，前半段柔和慢铺垫、结尾关键词突然放大收尾，以克制反差拿12.17%高点赞率。",
        "visual_quality_reason": "验证了“左上极简无框状态标（读弹幕中：）+结尾单关键词1.6倍放大”的极简手工套路，零AI弹窗味且开发落地成本极低。",
    },
    "BV1FDwPeVE48": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6背景高斯模糊+居中放大单条灰色半透明原弹幕卡“不是，温柔小蛇呢？”，2.8s立刻切回主播特写配大号无框白黑描边问号“?”与梗图手，前3秒悬念感极强。",
        "subtitle_visual": "底部居中距底约5%，中粗圆黑体纯白填充+主播专属墨绿/深黑描边，无底框；贴合清竹绿黑发色体系，背景切换暗黑或B站截图时依然清晰。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "强花字与高频梗图天花板：无框巨型问号“?”（#2）、B站历史视频页实锤截图（#3）、电视彩条故障转场（#4）、Irasutoya风格卡通小人+对话气泡情景还原（#7）、无框手部梗图（#2/#8）与结尾绿蛇Q图（#9），节奏密集却无网页UI弹窗感。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "全程高比例居中放大裁切弱化边缘UI，高频推拉至眼部超近特写（#5/#8）并与外插截图/漫画小人/电视彩条快速切镜。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "55.0s零静音（0.0%）、实测17.5 cuts/min，平均每3.4秒一次画面/梗图/景别变化，信息密度极高，拿下21.88%超高点赞率。",
        "visual_quality_reason": "21.88%点赞率强包装神作：融合高斯模糊弹幕钩子、电视彩条转场、Irasutoya漫画小人、无框大问号与超近眼神特写，是“短平快强花字流”的核心样板。",
    },
    "BV17b421n714": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6将CS游戏背景高斯模糊，画面中央弹出简洁白底圆角气泡“弹幕：主播没开麦吗？”（仅此1秒交代乌龙前提），随即切入正片破防吐槽。",
        "subtitle_visual": "极富个人特色的“中上部居中（距顶约38%，距底约62%）大号暖橙红描边白字+每句必配手工颜文字”风格（如(°口°)、(;´O`)o、_(:3」∠)_），巧妙避开底部CS血条/武器栏与右下Q版立绘。",
        "subtitle_bottom_pct": 62,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "除开场1秒模糊背景弹幕气泡交代前提外，正片零弹窗卡片、零多余贴纸，靠“大号无框颜文字字幕”本身承担全部情绪可视化功能，清爽又可爱。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "保留完整CS游戏直播全景+右下Q版立绘与底部“弹幕发送 敲一下”原组件，通过游戏内操作节奏与破防语音切换带动画面（6.7 cuts/min）。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "62.4s、6.7 cuts/min、静音12.1%（保留适当委屈停顿留白），15.08%高赞率证明游戏杂谈中把字幕上移避让底部HUD+融入手写感颜文字极受观众喜爱。",
        "visual_quality_reason": "极具启发性的游戏切片字幕避让策略：当底部有密集游戏HUD/立绘时，将无框暖色描边大字幕+手工颜文字置于画面中上部安全区，零遮挡且极具萌系手工质感。",
    },
    "BV1o94y147ps": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6起9:16竖屏居中大头像+偏下浅蓝白条贴入高能弹幕原文“搞慌油，阿想同意一下”，2.8s瞬间叠加日漫放射速度线进入吐槽，钩子极强。",
        "subtitle_visual": "竖屏底部偏上（距底约12%）居中，中大号可爱圆体纯白填充+甜粉紫粗描边无底框；弹幕引述用简洁白底浅蓝字细条与主播口播彻底区分。",
        "subtitle_bottom_pct": 12,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "高频二次元手工特效：日漫冲击速度线（#2）、Q版幼态形象切换反差（#8）、结尾暗角压暗恐怖氛围（#9），全部贴合台词节奏触发。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "彻底裁切为9:16竖屏居中特写去尽原直播边栏UI，实测高达30.1 cuts/min的超高频微跳切/特效/立绘切换，结尾推进至暗角特写。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "41.8s零静音（0.0%）、30.1 cuts/min，几乎每2秒就有表情、速度线或立绘形态变化，是典型的高密度竖屏精剪。",
        "visual_quality_reason": "9:16竖屏强特效直播切片代表：展示速度线、Q版形态切换、暗角反差与极简弹幕白条如何协同拉高短切片完播率。",
    },
    "BV11c411w71v": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6保留手绘温馨直播间全景直接交代“不能说某字挑战”规则，26s规则完毕插全屏大字“START!”正式入题，仪式感与期待感拉满。",
        "subtitle_visual": "底部居中距底约5%，大号可爱圆体纯白填充+与直播间主色调完全统一的草绿色粗描边，无底框；全程清新通透、零抢戏。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "克制而精准的萌系手工点缀：规则结束后的全屏无框绿边“START!”转场字（#4）、顿悟瞬间头顶小号无框手绘亮灯泡贴纸（#8）、结尾圆形聚光灯暗角收缩（#9），零塑料AI框感。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "“平时全景+爆点拉近特写”的典范：平时保留左弹幕+上挑战白板+右时钟全景，主播得意/顿悟瞬间（#6/#8）立刻推进居中大特写把边栏推出画面外，结尾圆形聚光灯定格收束。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "99.8s静音仅0.9%、10.8 cuts/min，铺垫→START!转场→三次推近立Flag→聚光灯翻车收尾，喜剧结构堪称完美。",
        "visual_quality_reason": "本赛道点赞率第一（27.10%！）的顶级真人手工质感范本：字幕描边色严格取自直播间主色系，配合克制小贴纸与聚光灯收尾，是消除AI机械感的最佳样板。",
    },
    "BV1jq6dY4EyC": {
        "cold_open_type": "黑屏/花字标题引入",
        "cold_open_hook": "00:00.6~00:03将直播间压暗，屏幕中央叠加手绘白框黑描边超大粗字“那你很有概率是我同学”先声夺人抛出社死爆点，随后用日漫红黑撕裂特效切入正片。",
        "subtitle_visual": "底部居中距底约5%，大号加粗综艺体无底框；采用明确双色描边区分说话主体：主播台词为白填暖红褐描边、读弹幕/他人发言切换白填天蓝描边。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "顶级强花字+日漫情景剧包装：Persona风撕裂转场（#3）、巨大漫画爆炸框手写红字“等等!”（#5）、Irasutoya风日系小人+看手机气泡情景演绎（#4/#6）、压暗高亮单条弹幕（#7）及萌系定制三连尾帧（#9）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "高比例居中放大裁切去边栏UI（#4/#6/#8），高频配合全屏漫画特效、压暗聚焦单条弹幕卡（#7）与小人同屏构图。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "101.3s静音仅0.7%、实测20.7 cuts/min（35次切换），每3秒一个情绪或视觉锚点，紧凑如专业日综。",
        "visual_quality_reason": "23.24%高赞率S级强包装样本：集日漫撕裂转场、漫画爆炸花字、Irasutoya情景小人、双色描边字幕与单条弹幕聚焦于一体，代表B站顶级精剪水准。",
    },
    "BV1BPm8YzEoz": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6~00:10用精致旧皮套+极光背景配严肃口吻“这是以前的永恒娘，是个正经虚拟主播”做反差冷开场，18s骤然切入带货卖内裤直播间引爆全场笑点。",
        "subtitle_visual": "底部居中距底约5%，大号厚重黑体无底框；前10秒正经回忆用白填黑描边，切入正片带货现场后切换为主播标志性白填深紫蓝粗描边，视觉分层清晰。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "极度克制无多余贴纸，依靠“精致旧立绘vs简笔画火柴人卖内裤”的强画面对比与原直播间滚动爆笑弹幕本身制造笑果。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "前10秒居中纯净旧皮套展示，后60秒完整保留“妮妮小商品市场”直播全景（左弹幕柱+中间内裤商品页+右Q版立绘），因为左侧刷屏弹幕与中间商品图都是核心笑点。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "69.8s零静音（0.0%），虽然仅1.7 cuts/min，但靠“前10s正经反差铺垫→18s骤切带货现场”的强叙事结构拿下17.99%高赞率与16.8万播放。",
        "visual_quality_reason": "证明了“前后反差冷开场+精准保留信息量极高的原直播全景+专属色粗描边无框字幕”在内容型切片中的强大威力。",
    },
    "BV12y411Y7Ek": {
        "cold_open_type": "黑屏/花字标题引入",
        "cold_open_hook": "00:00.6~00:04纯黑底居中三行超大白填红描边综艺花字抛出灵魂拷问“主播为什么一定要公开女朋友并且让女朋友出道？”，2.8s顶部弹出真实提问者粉丝牌截图，瞬间锁住点击。",
        "subtitle_visual": "底部居中距底约4%，大号粗黑体白填鲜红厚描边，无底框；高反差红白配色在纯黑背景上极具视觉冲击力且全程零遮挡。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "清爽实用的信息辅助贴片：开场粉丝牌截图（#2）+中段聊到日本旅行时画面中央直接弹出实景大阪城照片（#7），其余时间保持纯黑底极简干净。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "纯净黑底去背景抠图直播源（零侧边UI），通过18.3 cuts/min高频去气口跳切与情绪高点切近景特写（#6）维持高密度对话张力。",
        "ui_strategy": "纯净无UI直播源/画中画重构",
        "editing_pacing": "85.3s静音仅1.0%、18.3 cuts/min（26次跳切），问答直给、金句频出，达成79万播放与16.66%高赞率。",
        "visual_quality_reason": "纯黑底红描边大字问答冷开场+高频去气口跳切+按需插实景图的极简高效范本，非常适合直出杂谈爆典切片。",
    },
    "BV1dE421w7DT": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6~00:03直接切3D VRChat女仆装近景整活镜头作为视觉强钩子，随后切回VR房间交互现场，前3秒吸睛度拉满。",
        "subtitle_visual": "底部居中距底约5%，大号加粗黑体白填暗红粗描边无底框；仅在说话段出现、纯动作搞笑段留空给画面呼吸。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "少量无框真人梗图抠图贴片（#4竖大拇指与搞笑人脸贴片），其余依靠VRChat内真实3D道具互动（喷雾瓶、巨型玫瑰、爱心眼特效）承载笑点。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "VRChat 3D直播保留右上窄半透明弹幕流，同时高频在全景、近景、怼脸爱心眼大特写（#5）与多机位间切换（22.6 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "108.7s、22.6 cuts/min（41次切换），快切节奏紧密配合3D整活动作，达成17.65%高点赞率。",
        "visual_quality_reason": "3D VRChat直播精剪代表：22.6 cuts/min高频机位切换配合克制无框梗图贴片与红描边大字，视觉动感十足。",
    },
    "BV1U5L3ziEdk": {
        "cold_open_type": "黑屏/花字标题引入",
        "cold_open_hook": "00:00.6~00:05纯黑背景居中放主播Q版萌系表情贴纸+大白字导语“最近听说打瓦会被叫妈妈 / 玥玥这种小孩音不至于吧”+下方小红字括号吐槽“(下个游戏试试)”，极简清晰交代全场悬念。",
        "subtitle_visual": "底部偏中左距底约4%，采用极富辨识度的“柔边微白底+高饱和彩字”多人分色方案：主播粉红字、瓦学弟队友天蓝字，彻底压过底部原直播白条文字并一眼区分对话双方。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": True,
        "subtitle_color_coded": True,
        "overlay_and_effects": "开场Q版贴纸+红字括号吐槽（#1-#2），正片中段在游戏画面中央下方精准叠放无框经典熊猫头“纯真无邪”（#5）与小黄鸭贴纸（#7），密度克制且笑点精准。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "保留瓦罗兰特游戏画面+右侧弹幕栏+右下角主播立绘完整布局，依靠流畅的语音分色与表情包贴片驱动喜剧节奏。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "82.1s零静音（0.0%）、5.8 cuts/min，前5秒黑底立Flag→游戏内连环被叫妈妈破防，68.7万播放与10.50%高赞率印证结构有效性。",
        "visual_quality_reason": "游戏连麦切片标杆：黑底Q版表情+括号吐槽冷开场零门槛交代背景，粉/蓝双色分人字幕解决语音对话归属问题。",
    },
    "BV1AiNm6QEP1": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接从保留完整直播间全景的“跟豆包AI对线”切入，快速铺垫“女儿天天和豆包吵架被妈妈撞见”的社死故事。",
        "subtitle_visual": "底部居中距底约4%，大号加粗黑体白填厚黑描边无底框；原直播间底部虽有小号歌词与广告条，但大号厚黑描边字幕层级明显更高，并用方括号“[弹幕：...] / [直播内容...]”清晰区分旁白与弹幕。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "多层次实锤叙事包装：左侧贴豆包AI圆头像贴片（#3）、经典海绵宝宝“A FEW MOMENTS LATER”全屏转场卡（#4）、左侧贴真实微信聊天记录截图（#5）与方括号弹幕引语（#7）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "平时保留信息密度较高的原直播全景，中段插全屏时间转场卡与左侧微信记录覆层，结尾#9推近主播特写放大尴尬表情。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "77.0s零静音（0.0%）、10.1 cuts/min，前段铺梗→海绵宝宝时间转场→微信实锤→妈妈进房反转，叙事节奏极丝滑。",
        "visual_quality_reason": "故事型短平快切片典范：用“A FEW MOMENTS LATER”时间跳跃卡+真实微信截图覆层+方括号弹幕注释，让生活化社死故事一秒具象化。",
    },
    "BV1LpojYHEN8": {
        "cold_open_type": "梗图/特效转场引入",
        "cold_open_hook": "00:00.6直接截取暗调动漫名台词梗片段“我上这个节目从来没有开心过”做0~2s情绪钩子，00:02.8以极短白色Logo闪白切入正片。",
        "subtitle_visual": "底部居中距底约4%，中大号圆体纯白填充+甜美樱花粉粗描边无底框，与主播粉白礼帽立绘高度协调，清晰柔和不刺眼。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "顶配故事可视化包装：Irasutoya手绘小人举牌还原“只有4分钟了 / 现场公屏上还有”（#3/#5）、左半屏微信对话气泡复原+右半屏主播实时反应分屏（#6/#7）、定制趣味“点赞/投币/收藏”规则尾卡（#9）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "正片全程居中放大裁切彻底去除原直播间边栏UI，人物干净透亮；在故事关键段无缝切换至“左聊天还原/右主播反应”的50/50分屏构图。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "118.7s静音仅2.2%、11.6 cuts/min，动漫梗钩子→小人举牌还原→左右聊天分屏揭晓真相→定制尾卡，完整度与精致度俱佳。",
        "visual_quality_reason": "故事复盘类高赞标杆（22万播放）：示范了“去UI居中特写+小人举牌可视化+微信对话/主播分屏”这套极具观众缘的手工叙事模板。",
    },
    "BV19M4m1Q7kX": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6将直播画面高斯模糊，屏幕中央弹出白框弹幕条“出售二手舍友 有要的嘛”，00:02.8该弹幕条倾斜飞入左侧并配手绘手指指向，迅速切入主播吐槽。",
        "subtitle_visual": "底部居中距底约5%，大号加粗圆黑体纯白填充+深紫褐厚描边无底框，全程统一稳定，在高密度切入动漫和插画素材时依然极其醒目。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "高频抽象整活包装大全：倾斜弹幕条+手指贴片（#2）、数学公式脑补特效（#3）、无框灰小人贴片（#4）、番剧吐槽镜头（#5）、电视彩条防过审转场（#6）、Irasutoya小人魔改恶搞图（#7-#8）及Q版三连尾卡（#9）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "居中放大裁切弱化边缘原直播UI，主播本体占画面70%以上，高频与全屏番剧/漫画小人/电视彩条切镜（13.4 cuts/min）。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "76.3s零静音（0.0%）、13.4 cuts/min，每5~6秒一个视觉梗或转场，23.3万播放与7.8%点赞率表现稳健。",
        "visual_quality_reason": "高频梗图+电视彩条+模糊弹幕条开场的经典B站抽象精剪范本，生动展现“用全屏梗图/小人替代表达”如何避免单调站桩。",
    },
    "BV1uEjS6wEsV": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6直接从观看旧联动名场面视频切入，前3秒即出现手动模糊打码敏感字幕+白填粉红描边大字“我的故事很短啊 / 我对着我自己的██”，用打码悬念牢牢勾住好奇心。",
        "subtitle_visual": "底部居中距底约5%，大号厚重黑体无底框；开场旧片段用白填亮粉红描边，切回本人回应后换白填深紫黑描边，清晰区分历史片段与当下回应。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "密集手动整活贴片：无框双手摆手表情（#4）、真人竖大拇指抠图（#5）、Irasutoya小人看打码电视屏幕（#6）、多段二次元动画反应素材穿插（#7-#8）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "前3秒保留看旧录屏全景交代出处，00:13起迅速暴力放大右下角主播特写（把杂乱的网页界面推至背景边缘），并高频切入全屏梗图素材（22.1 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "94.9s静音仅1.9%、实测22.1 cuts/min（35次切换），看片起兴→暴力放大辩解→高频梗图吐槽→被超管拿下收尾，节奏极其紧凑。",
        "visual_quality_reason": "极佳的“看视频/反应类直播切片”构图范本：先给3秒原网页全景交代上下文，随后果断放大主播特写并用全屏梗图替代表达，22.5万播放验证效果。",
    },
    "BV1hL411171A": {
        "cold_open_type": "梗图/特效转场引入",
        "cold_open_hook": "00:00.6~00:04使用专属Q版蓝鲸游泳与粉色手绘Logo动画片头引入，随后切入清晰完整的直播间杂谈正片。",
        "subtitle_visual": "底部居中距底约6%，大号白填充+冷蓝灰厚描边手校圆黑体，无底框；精准安放在人物胸前与左右弹幕柱之间，清晰度极高、零错字。",
        "subtitle_bottom_pct": 6,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "原汁原味伴随弹幕流：除定制片头动画（#1-#2）与定制插画“谢谢观看”片尾（#9）外，正片零花字贴纸，完全靠原直播间左右弹幕互动氛围与精准手校字幕呈现故事。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "完整保留原直播全景（左弹幕+右SC+顶部滚动公告+右下角“标题：杂谈时间”），构图端正稳定，适合吃瓜/叙事向深度杂谈。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "111.2s静音9.4%，虽无高频切镜，但片头片尾包装规范、全片口播叙事连贯完整（12万播放、5.33%赞率），是典型的“清爽伴随流”对照样本。",
        "visual_quality_reason": "作为强花字流的高质量对照样本，验证了在“娓娓道来型故事切片”中，规范片头片尾+清爽大号蓝灰描边字幕+保留弹幕氛围同样能稳定获得高播放与高留存。",
    },
    "BV1rpSdBUEf4": {
        "cold_open_type": "弹幕/评论卡片引入",
        "cold_open_hook": "00:00.6~00:03将画面背景柔和虚化，中央大比例贴出单条真实直播间弹幕白卡“事子夜喵 30辰婚线：煮啵怎么27w粉直播间只有17个人”，一秒立住强反差冲突。",
        "subtitle_visual": "底部居中距底约4%，大号粗圆体纯白填充+紫蓝厚描边无底框，全程高可读性，与直播间浅色手绘UI对比鲜明。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极具统一审美的手绘波浪白框素材流：高频切入带手绘不规则白框的Irasutoya漫画小人与二次元梗图（#3/#5/#6/#7/#8），回直播画面时加无框大问号贴纸（#4），结尾极简黑底三连动画（#9）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "直播画面仅在关键节点以居中大特写穿插（#4去右侧冗余UI），大部分吐槽段直接以带手绘边框的全屏漫画小人/动画梗图替代单调立绘（14.9 cuts/min）。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "76.3s静音仅2.7%、14.9 cuts/min，开场扎心弹幕卡→密集自黑梗图连击→极简三连收尾，拿下17.15%超高赞率。",
        "visual_quality_reason": "新锐个人势靠强包装出圈的代表作：用“单条扎心弹幕白卡钩子+统一手绘波浪框漫画小人”彻底化解小主播单人杂谈画面单调的痛点。",
    },
    "BV1tBmvBcECR": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6~00:03采用复古暗角滤镜+左上无框黄填黑厚描边大字“前情回顾”+青蓝描边回忆字幕，3秒极速唤醒老观众记忆并交代“突破40人发照片”承诺。",
        "subtitle_visual": "底部居中距底约5%，大号加粗无底框字体并按叙事态严格分色：前情回顾用白填青绿描边、正片口播用白填深紫蓝描边、吐槽弹幕附括号“(绝对又是双天(滑稽))”用白填黑描边。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "百万播放级综艺花字与贴纸运用：左上无框“前情回顾”（#1-#2）、动漫震惊小窗+搞笑红圆“码”字手动打码（#5）、底部居中超大无框蓝白渐变状态花字“奋力调整图片大小中”（#6），全无AI弹窗框感。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "平时保留原直播间（左弹幕+右舰长礼）让观众同步看弹幕狂欢，中段灵活穿插全屏梗图/照片打码特写与居中微推镜（20.6 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "136.7s静音仅3.3%、20.6 cuts/min（47次切镜），前情回顾→悬念拉扯→发图打码整活→高潮兑现，狂揽139.4万播放。",
        "visual_quality_reason": "139万播放爆款教科书：完美示范“暗角+左上黄字‘前情回顾’冷开场”与“无框渐变大字状态花字（奋力调整图片大小中）”的真人手剪审美。",
    },
    "BV1BmVW6vE7J": {
        "cold_open_type": "黑屏/花字标题引入",
        "cold_open_hook": "00:00.6~00:03在9:16竖屏直播画面中上部直接浮现无框白字黑描边梗概“前略 / 因为主播一个人玩冰火人 漏读弹幕被压力了”（关键词“冰火人”粉红高亮），3秒完成情感背景铺垫。",
        "subtitle_visual": "竖屏中下部距底约22%居中，中等字号干净白字厚黑描边无底框；前略段做关键词异色高亮，正片情感爆发段保持素雅克制白字不抢戏。",
        "subtitle_bottom_pct": 22,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "极度克制的走心剪辑：除前3秒无框文字“前略”交代背景外，全片零搞笑贴纸、零弹窗，完整尊重情感破防氛围，切忌滥用综艺特效。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "横屏直播裁切为9:16竖屏居中特写，右上角仅微留一条蓝色弹幕气泡点题，中段#5略微拉远展示互动细节后再切回情绪近景。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "77.4s静音仅4.1%、1.6 cuts/min，慢节奏情感留白与克制字幕相得益彰，取得20.76%极高点赞率。",
        "visual_quality_reason": "重要的风格边界样本：证明走心/感动/破防类切片必须“3秒极简前略定调+正文零花字克制陪伴”，反衬出情绪识别对AI剪辑策略分发的重要性。",
    },
    "BV17mwkzMESa": {
        "cold_open_type": "黑屏/花字标题引入",
        "cold_open_hook": "00:00.6~00:03纯黑底左放前作爆款视频卡片（带51.4万播放封面）+右侧三行超大纯白粗字“被50多万人看过的‘沉默的舰长’回应来了”，完美复用爆款流量做续集钩子。",
        "subtitle_visual": "底部居中距底约5%，大号加粗黑体白填深紫灰厚描边无底框，全片字体与位置高度统一，在实拍截图、动漫梗图与直播全景间切换均零遮挡。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "顶级吃瓜/叙事向实锤包装：前作封面卡片开场（#1-#2）、电视彩条转场（#3）、打码B站主页截图（#6）、动漫人物贴ID标签“暗中观察的zero”（#7）、真实私信蓝白气泡截图（#8）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "平时保留原直播间全景（左弹幕+右舰礼），频繁切入全屏聊天/主页实锤截图与动漫梗图，结尾#9推近居中特写（28.9 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "122.6s零静音（0.0%）、实测高达28.9 cuts/min（59次切换），几乎每2秒一次视觉信息刷新，将2分钟故事讲得跌宕起伏（36万播放）。",
        "visual_quality_reason": "高密度叙事/续集切片标杆：“黑底左封面+右大字标题冷开场”与28.9 cuts/min的实锤截图穿插节奏极其吸睛。",
    },
    "BV1NCdGYtEv6": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6~00:03直接将主播哭脸大特写定格/慢推，画面上下无框排布三色大号手剪综艺花字“唯一的观众 / 上舰了 / 真 哭”（蓝描边/粉描边/黄填黑边），3秒直接引爆情绪。",
        "subtitle_visual": "底部居中距底约5%，大号粗黑体白填暖深棕描边无底框；在浅蓝直播间与深色暗角情感段均保持极佳对比度。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "情绪驱动的精准视觉手法：开场三色无框手剪大字（#1-#2）、00:08日漫放射速度线冲击转场（#3）、00:32~00:40倾诉焦虑时叠加柔和黑色暗角滤镜（vignette，#6-#7），绝无多余AI卡片。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "开场极端特写钩子→速度线进全景（#3）→适度推进中景（#4）→切至温馨房间背景+暗角特写致谢（#5-#9），景别与滤镜服务于情绪曲线。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "58.4s、5.1 cuts/min、静音7.4%，先冲击拉满情绪再柔光走心收尾，达成23.9万播放。",
        "visual_quality_reason": "极佳的“高能特写+无框多色大字冷开场”与“走心段自动加暗角滤镜（vignette）”实战范本，极易转化为vclip情绪滤镜参数。",
    },
    "BV1vJ4m1u7Dk": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6居中裁切放大主播直接反问“什么叫做昨天晚上玩到3点”，00:02.8秒切怼脸推近+无框真人手指指屏幕“你从哪里听说的!!”，3秒瞬间进入对质高潮。",
        "subtitle_visual": "底部居中距底约5%，大号厚重圆黑体白填深蓝紫粗描边无底框；心理活动/潜台词用星号前缀“*用喵娘糊弄过去吧”简洁区分，清晰贴合蓝白发色。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极具真人手剪灵魂的轻量化贴片与吐槽字：真人指屏幕手指（#2）、左侧Irasutoya小人+微倾白填褐描边无框大花字“我可是有你Steam好友的”+头顶星号小注“*已隐身”（#5）、联动好友头像叠加（#6）、结尾黑底语音频道实锤截图+超大总结花字（#9）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "高比例居中放大裁切去原直播左侧弹幕栏（仅微留右上小挂件），爆笑段切超近怼脸大特写（#2/#7），穿插游戏实况与Discord语音截图实锤（15.6 cuts/min）。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "123.2s静音仅0.7%、15.6 cuts/min（32次切镜），反驳→查房实锤→装傻卖萌→次日再抓包反转，节奏环环相扣（21.8万播放）。",
        "visual_quality_reason": "头顶无框星号状态小注“*已隐身”与左侧微倾无框双层描边花字是去AI弹窗味的最佳参考范例之一。",
    },
    "BV1hH1kYZEnZ": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接以居中放大半身特写切入对话，00:02.8贴入无框拿手机道具贴片制造叙事悬念，紧接快节奏连麦爆笑反转。",
        "subtitle_visual": "底部居中距底约4%，大号加粗圆黑体无底框，按人物明确分色描边：蓝发主播深蓝描边、紫发联动伙伴红棕描边、旁白/梗图深黑描边，对话归属一目了然。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "丰富但不杂乱的二次元梗图库：手机道具贴片（#2）、点赞大拇指（#5）、墨镜西装鸟梗图（#6）、黑白去色背景+大字滚动吐槽+简笔画猫贴头像（#7）、恶搞耐克“JUST DO IT”+卷纸定制尾帧（#9）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "高比例居中放大裁切去左侧原直播栏，仅在#8偶尔放宽展示互动语境，其余时间以双人特写轮切+高频全屏梗图驱动画面（19.6 cuts/min）。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "147.0s静音仅2.4%、实测19.6 cuts/min（48次切镜），笑点密集连环爆破，拿下79.1万播放。",
        "visual_quality_reason": "79万播放爆笑精剪范本：展现“人物分色厚描边+高频去UI特写+黑白去色大字吐槽背景+定制梗图尾帧”的顶级商业级切片水准。",
    },
    "BV14rxgzxEKX": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接放大主播面部并叠放虚化前景人手贴片吐槽“他终于意识到我的好了吧”，2.8s瞬间拉远成“大屏幕画中画+台下白小人观众”的创意舞台剧构图。",
        "subtitle_visual": "底部居中距底约5%，大号加粗黑体白填厚黑描边无底框，贯穿全部舞台重构画面与特效特写，极高对比度零遮挡。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极富创造力的舞台可视化包装：将原直播画面缩成舞台屏幕，前景叠加成排举手机剪影（#3）或极简白小人+吐槽对话气泡（#4/#5），配红金火焰“NEW”边栏（#6）、烈焰暗角（#7）与黑白飘雪悲情特写（#8）。",
        "overlay_style_type": "情景剧小人/聊天分屏强包装",
        "framing_and_camera": "创新的“画中画舞台重构+情绪特写切镜”策略：吐槽平台推流与观众心理时用缩小画中画+台下小人演绎，情绪燃爆或崩溃时瞬间切回全屏烈焰/黑白下雪大特写（15.4 cuts/min）。",
        "ui_strategy": "纯净无UI直播源/画中画重构",
        "editing_pacing": "105.2s零静音（0.0%）、15.4 cuts/min（27次切换），视觉创意层出不穷，24.9万播放、7.28%赞率。",
        "visual_quality_reason": "证明了情绪滤镜（红焰燃爆 vs 黑白下雪崩溃）与情景小人可视化能把纯口播吐槽变成极具观赏性的短片。",
    },
    "BV18b421J7gH": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接保留粉嫩直播间全景开嗓“好震惊哦”，迅速切入“榜一仅花两毛钱”的爆笑反差段子。",
        "subtitle_visual": "底部居中距底约5%，大号加粗综艺圆体纯白填充+甜美紫粉粗描边无底框；完美呼应主播粉发形象，与左下浅色弹幕框自然错开零冲突。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "轻量可爱系点缀：全程无多余文字弹窗，仅在情绪破防处给主播眼睛叠加无框手绘爆哭瀑布流泪贴纸（#9），既萌又不打断观看。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "典型的“平时全景+爆点居中大特写”：平时保留左弹幕+右主播的温馨全景，惊呼“我不相信”瞬间（#5）直接暴力推进居中大特写把左侧弹幕完全推出画面，极具爆发力（17.9 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "93.7s零静音（0.0%）、17.9 cuts/min（28次切换），去气口干净利落、推近卡点精准，收获16.6万播放。",
        "visual_quality_reason": "甜美系小主播高赞范本：演示了“主播发色同色系厚描边字幕+爆点一键推近去左侧弹幕栏+单处流泪贴纸”的高性价比轻包装公式。",
    },
    "BV1DbbfzzEzv": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6保留完整直播间直接开讲“我跟你们说一下”，2.8s即抛出“我怎么了解这种奇怪的东西啊”引发悬念，11s贴Steam R-18分级截图实锤。",
        "subtitle_visual": "底部居中距底约4%，大号厚黑体无底框，采用极具冲击力的“情绪变色”机制：常态为白填深蓝粗描边，破防暴走时（#7）整行瞬间切换为鲜红填色+厚黑描边并追加怒颜文字“ヽ(#`Д´)ノ”。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "精准贴合游戏整活语境的无框包装：Steam年龄分级R-18真实界面贴片（#3）、右半屏游戏暗景配超大竖排黄橙黑描边手剪花字“被攻陷了”（#6）、情绪变红颜文字字幕（#7）及白猫动图搞笑片尾（#9）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "平时保留原直播间（左弹幕+右礼物栏），关键游戏情境切换为“左主播+右游戏场景+竖排大花字”半屏拼接（#6），14.3 cuts/min节奏轻快。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "83.8s零静音（0.0%）、14.3 cuts/min（20次切镜），层层递进抖包袱，18.3万播放。",
        "visual_quality_reason": "极佳的“常态蓝边→破防瞬间红字+颜文字+竖排无框黄橙冲击花字”情绪可视化范例，可直接落入vclip情绪字幕样式档位。",
    },
    "BV1xD421g7M4": {
        "cold_open_type": "梗图/特效转场引入",
        "cold_open_hook": "00:00.6以满屏蓝色爱心贴纸扫屏动画可爱开场，00:02.8切入闺蜜偷偷开播的直播间全景，第一时间用清新视觉抓住注意力。",
        "subtitle_visual": "底部居中距底约4%，大号加粗圆体无底框，严格执行人物与身份分色：闺蜜主播为白填温柔粉描边、读弹幕加括号并切白填深蓝描边“(这个女水友好吵)”、委屈哭泣颜文字“(ToT)”换暖红描边。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "全赛道最优雅的“原弹幕高斯模糊居中放大”示范：每逢本人弹幕“啊喂！！！”（#3）或神评水友弹幕（#5/#7）出现，立刻虚化背景+高清居中放大该条真实弹幕卡，并配手绘火焰（#3）或顶部动漫无语黑线（#5）点睛。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "平时在保留左弹幕全景（#2/#8）与适度右移放大人物特写（#4/#6）间流畅切换，爆点全屏高斯模糊凸显核心弹幕（15.9 cuts/min）。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "155.0s静音仅1.5%、15.9 cuts/min（41次切换），偷播→正主抓包→弹幕拱火→反客为主，节奏丝滑如剧集，狂揽61.2万播放。",
        "visual_quality_reason": "61万播放S级教学样本：把“高斯模糊背景+原弹幕高清居中特写+动漫火焰/黑线点缀+三色身份字幕”做到极致自然，极具可复刻性。",
    },
    "BV1WY4y1u74Q": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6保留直播间直接抛出标题同款设问“我长得真的很像重云吗”，00:02.8立刻推近至居中大特写“就我跟你们讲啊”进入吐槽正文。",
        "subtitle_visual": "底部居中距底约5%，大号标准粗黑体白填厚黑描边无底框，简洁干练、零花哨干扰，完美适配高频快切。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "经典B站传统快切素材：复古圆形彩条电视测试卡转场（#4）、相关角色同人搞笑条漫插图（#7）、结尾暗调特写反差（#9），无任何生硬UI弹窗。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "高频在“带左COMMENTS框的原直播全景”（#1/#3/#5/#6）与“居中面部大特写”（#2/#8）之间反复推拉切镜（19.7 cuts/min），极度贴合吐槽语速。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "118.6s静音仅0.8%、19.7 cuts/min（39次切换），快切密集且节奏轻快，收获26.8万播放与9.59%高赞率。",
        "visual_quality_reason": "标准高口碑男V单人吐槽精剪模板：黑白高反差大字幕+高频全景/特写推拉+电视彩条与同人梗图插帧，简洁耐看。",
    },
    "BV18sUQYtE1e": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6倾斜暗角画面+无框大拇指贴纸直接抛主题“这个翻译机好像特别强”，00:02.8以径向模糊高速冲屏转场切入实测，极富节奏感。",
        "subtitle_visual": "底部居中距底约5%，超大号加粗综艺黑体白填深红褐厚描边无底框；特色是在主字幕正上方叠排小号同风格括号语种注释（如“(日式韩语)”），主次分明且绝不遮挡网页翻译区。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "顶级日V熟切/整活质感：径向模糊冲屏（#2）、崩溃重影半透明叠化特写（#6）、双脑容量对比萌系简笔画贴图（#7）、极简黑底三连动画（#9）。",
        "overlay_style_type": "纯无框手剪花字+梗图贴片",
        "framing_and_camera": "网页实测全景与“暴力放大左下角主播脸+右侧翻译结果词”双焦点特写（#4/#8）灵活切换，完美解决网页直播字小看不清的痛点。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "130.9s静音仅1.6%、6.0 cuts/min，每次翻译翻车必配推近或重影崩溃特效，拿下13.36%高点赞率。",
        "visual_quality_reason": "电脑屏幕/网页直播切片的最佳范例：示范了“放大左下角主播+局部网页关键结果词”的聚焦运镜与主字幕正上方小号括号注释的双层排版。",
    },
    "BV1yCa16pEmg": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接从Ollie视角开启“現在有誰在直播呢？我們就突襲她吧！”，前12秒迅速完成突袭动机铺垫，随后用海绵宝宝时间卡无缝切换至Kyoko视角。",
        "subtitle_visual": "底部居中距底约4%，超大号粗综艺黑体无底框，采用典型海外V熟肉双人代表色分色方案：Ollie白填深红描边、Kyoko白填暖橙棕描边，提及关键人物“Kyoko有在直播”时更切明黄绿描边关键词高亮。",
        "subtitle_bottom_pct": 4,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "克制规范的海外熟肉精剪风格：仅在视角切换处使用经典全屏“A FEW MOMENTS LATER”转场卡（#4），后半段在画面左侧叠加实时滚动的YouTube评论流条（#7/#9）还原跨语言突袭氛围。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "前半段保留Ollie完整直播全景，后半段切Kyoko游戏全景+左侧叠加实时聊天室，在01:09.5震惊切换英文瞬间（#8）突然切全屏居中大特写去尽UI，冲击力极强。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "84.7s零静音（0.0%）、5.0 cuts/min，双视角对照剪辑+爆点特写让跨语种名场面极具代入感。",
        "visual_quality_reason": "海外V双视角熟肉标杆：代表色双人描边+关键词黄绿高亮+海绵宝宝视角转场+爆点去UI大特写，是多人/双视角切片的标准工业规范。",
    },
    "BV1Hysr6DETL": {
        "cold_open_type": "高能片段/前情回顾前置",
        "cold_open_hook": "00:00.6直接将全场最爆笑的高潮词“「Mysta!」”配推近大特写+超大白填深红描边花字前置到第1秒作为冷开场悬念，2.8s立刻切回正常直播全景从头讲述。",
        "subtitle_visual": "底部居中距底约5%，极为工整的“中英双语双行无底框”排版（上方中文大字、下方英文原句略小，统一白填深红粗描边），精准压在底部左右UI之间的空白安全区。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "克制精良的海外V烤肉规范：前1秒高能词前置放大（#1）、讲述关联角色时右上角干净弹出参考梗图小窗（#7）、结尾定制手绘Q版“THANKS FOR WATCHING”尾帧（#9）。",
        "overlay_style_type": "弹幕条高亮+极简贴片",
        "framing_and_camera": "冷开场采用居中特写强钩子，正文完整保留海外直播间全景（左上弹幕+左下BGM组件+右上时钟+右下商品标），视觉稳定耐看。",
        "ui_strategy": "平时全景+爆点拉近特写",
        "editing_pacing": "115.5s、3.6 cuts/min、静音13.5%，1秒高能词冷开场+完整流畅讲故事+定制片尾，双语烤肉质感上乘。",
        "visual_quality_reason": "教科书级的“1~2秒高能单句特写前置冷开场”示范，同时展示了中英双语无框红描边字幕如何在复杂直播底栏中保持优雅可读。",
    },
    "BV1Cr4y1s76h": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接从治愈游戏画面切入，2.8s即在主字幕上方挂出烤肉man星号吐槽“*他是真的很爱wooo啊 lol*”，迅速奠定轻松玩梗基调。",
        "subtitle_visual": "底部居中距底约5%，极具个人辨识度的浅紫粉填充+细白内边+深紫黑外描边综艺字（完美呼应紫发猫耳形象）；烤肉吐槽用小号纯白黑描边星号字稳居主字幕正上方，双层清晰零重叠。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "极度清爽自然的熟切包装：主字幕正上方星号吐槽注释（#2）、原直播互动摸头手部贴件保留（#6-#8）、结尾纯黑底紫光手写体“Twitch: @LexParteVT”定制引流尾卡（#9）。",
        "overlay_style_type": "括号/星号吐槽注释",
        "framing_and_camera": "多场不同游戏/杂谈直播片段（Old Man's Journey→杂谈→Ib→Slime Rancher）丝滑串剪，每段保留原直播间游戏+聊天框全景并确保字幕统一贴底居中。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "87.1s内串剪4场高光小片段，每段约20秒一个可爱/搞笑名场面，依靠精准选段与高颜值紫系双层字幕拿下16.26%超高点赞率。",
        "visual_quality_reason": "多段精选熟切合集范本：主字幕配色与主播发色强绑定+正上方星号吐槽双层排版，既克制又充满人情味。",
    },
    "BV1ou41187fg": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6零废话直接切入恐怖游戏追逐高潮，全程36秒高能密集输出，第25秒瞬间破防飙出经典国粹收尾。",
        "subtitle_visual": "底部居中距底约5%，大号加粗圆黑体无底框，精准运用“情绪变色”：常态对话为白填厚黑描边，惊恐尖叫“烦人啊啊啊啊”瞬间切换高饱和天蓝填色+深红描边（#7），情绪爆发力跃然屏上。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": True,
        "overlay_and_effects": "零冗余花字与贴纸，完全不遮挡恐怖游戏暗景与右下4人Q版联动头像，单靠高反差情绪变色字幕与无缝声画冲击力取胜。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "完整保留恐怖游戏第一人称全景+右下4人Q版立绘+右上实时聊天框，保证多人游戏沉浸感与空间连贯性。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "35.9s零静音（0.0%），一镜到底的36秒极限追逐与破防爆笑，44.2万播放验证“强情绪瞬间切忌画蛇添足乱贴花字”。",
        "visual_quality_reason": "44万播放短平快恐怖游戏切片示范：在强刺激游戏场景下，克制零贴片+常态黑白/破防蓝红情绪变色字幕是最自然的高播方案。",
    },
    "BV1h14y1Z7qa": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6先用1秒竖屏裁切的网页测试题引入语境，00:02.8立即切至居中大头像开始吐槽翻译器离谱误译，直截了当。",
        "subtitle_visual": "竖屏底部距底约14%居中，大号加粗圆黑体纯白填充+鲜明钴蓝厚描边无底框（精准呼应主播黑蓝挑染发色），在白底/浅色背景上醒目锐利。",
        "subtitle_bottom_pct": 14,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "极简快切风格，无多余花字贴纸，靠高频景别缩放跳切与醒目蓝边大字制造节奏感。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "彻底重构为9:16竖屏居中特写去尽原直播UI，并随主播情绪起伏高频推拉缩放面部特写（实测21.3 cuts/min）。",
        "ui_strategy": "居中裁切放大去UI",
        "editing_pacing": "47.8s零静音（0.0%）、21.3 cuts/min（17次切镜），48秒短平快一气呵成，完播体验极佳。",
        "visual_quality_reason": "竖屏海外V精剪标杆：展示“1秒网页引入→彻底去UI竖屏特写→发色同系亮蓝描边大字→21 cuts/min微缩放节奏”的高效短切片公式。",
    },
    "BV1sefxBwEff": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接从竖屏直播读离谱弹幕“冷知识风油精可以去包皮垢”高能起手，2.8秒即切下一场爆梗，用多场名场面连发牢牢抓住注意力。",
        "subtitle_visual": "竖屏中下部距底约24%居中，中号明黄粗字+厚黑描边无底框，刻意抬高至24%位置完美避开竖屏原直播间底部的左下弹幕气泡与右下时钟挂件。",
        "subtitle_bottom_pct": 24,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "快节奏串剪流：无额外弹窗贴纸，靠多场直播造型切换、甚至倒立翻转画面（#5）制造密集视觉新鲜感。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "保留9:16竖屏手机直播原貌（顶部公告+底部弹幕/时间条），以16.0 cuts/min高速串剪6+场不同造型与机位的短梗瞬间。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "41.4s静音仅4.2%、16.0 cuts/min（11次切换），每4~6秒一个短笑点，拿下9.82%高赞率与5.6万播放。",
        "visual_quality_reason": "竖屏多场高光快剪范例：特别示范了在原竖屏底部自带弹幕与时钟UI时，将高对比黄黑字幕精准抬高至距底24%安全区的自然避让做法。",
    },
    "BV1mL8R61E1s": {
        "cold_open_type": "直接高能开讲",
        "cold_open_hook": "00:00.6直接保留日V原直播间开讲“那么我来教大家日语”，38秒一气呵成抖完“看似日语教学实则抽象翻车”的短平快包袱。",
        "subtitle_visual": "底部居中距底约5%，极具质感的樱花粉白填充+紫粉厚描边粗圆体无底框，与霓虹粉黑直播间及角色发色浑然一体，精致度远超默认字幕。",
        "subtitle_bottom_pct": 5,
        "subtitle_has_box": False,
        "subtitle_color_coded": False,
        "overlay_and_effects": "清爽克制日V熟切风格：正片零贴纸遮挡，完整呈现原直播间右上角轮播的生活照片与右下滚动日文弹幕，让字幕配色本身成为精致感来源。",
        "overlay_style_type": "克制无花字(纯靠字幕与运镜)",
        "framing_and_camera": "完整保留赛博粉紫风原直播间全景（左半身大立绘+右上照片展示框+右下弹幕与订阅数），画面构图原本即极清爽无需裁切。",
        "ui_strategy": "保留原直播全景",
        "editing_pacing": "37.8s静音仅4.0%，虽然单机位无切镜，但38秒超短时长内语速紧密、包袱完整，拿下14.25%超高赞率。",
        "visual_quality_reason": "高赞超短日V熟切代表：验证了当原直播画面本身美观且时长<40s、包袱一气呵成时，仅凭高审美定制配色字幕+极少静音留白即可达成14%+高赞率。",
    },
}

# Wait - let's check if all 40 passing BVIDs are in VISUAL_ANNOTATIONS!
# Let's verify programmatically in main() so not a single one is missed!


def infer_aspect_ratio(res: str | None) -> str:
    if not res or "x" not in res:
        return "unknown"
    try:
        w, h = [int(p) for p in res.split("x", 1)]
        if w <= 0 or h <= 0:
            return "unknown"
        r = w / h
        if r >= 1.5:
            return "16:9"
        if r <= 0.65:
            return "9:16"
        if r < 1.0:
            return "3:4"
        return "4:3"
    except Exception:
        return "unknown"


def main() -> int:
    raw_items: list[dict[str, Any]] = json.loads(RAW_PATH.read_text(encoding="utf-8"))
    meta_map: dict[str, Any] = json.loads(META_PATH.read_text(encoding="utf-8"))

    raw_bvids = [x["bvid"] for x in raw_items]
    covered = set(VISUAL_ANNOTATIONS.keys()) | set(REJECTED_ANNOTATIONS.keys())
    overlap = set(VISUAL_ANNOTATIONS.keys()) & set(REJECTED_ANNOTATIONS.keys())
    missing = [b for b in raw_bvids if b not in covered]
    extra = [b for b in covered if b not in set(raw_bvids)]

    if overlap:
        raise ValueError(f"Overlap between visual and rejected: {overlap}")
    if missing:
        raise ValueError(f"Missing annotations for {len(missing)} BVIDs: {missing}")
    if extra:
        raise ValueError(f"Extra unknown BVIDs: {extra}")

    visual_out: list[dict[str, Any]] = []
    rejected_out: list[dict[str, Any]] = []

    for item in raw_items:
        bvid = item["bvid"]
        m = meta_map[bvid]
        sheet_path = Path(m["frame_sheet_path"])
        if not sheet_path.exists():
            raise FileNotFoundError(f"Missing contact sheet on disk: {sheet_path}")

        if bvid in REJECTED_ANNOTATIONS:
            rej = REJECTED_ANNOTATIONS[bvid]
            rejected_out.append(
                {
                    "bvid": bvid,
                    "url": item["url"],
                    "category": item["category"],
                    "subtrack": item.get("subtrack"),
                    "vtuber": item["vtuber"],
                    "uploader": item["uploader"],
                    "title": item["title"],
                    "duration_sec": item["duration_sec"],
                    "views": item["views"],
                    "likes": item["likes"],
                    "like_rate": item["like_rate"],
                    "frame_sheet_path": str(sheet_path),
                    "visual_source": m["visual_source"],
                    "resolution": m.get("resolution"),
                    "aspect_ratio": infer_aspect_ratio(m.get("resolution")),
                    "cuts_per_min": m.get("cuts_per_min"),
                    "scene_cuts": m.get("scene_cuts"),
                    "silence_ratio": m.get("silence_ratio"),
                    "reject_category": rej["reject_category"],
                    "reject_reason": rej["reject_reason"],
                }
            )
        else:
            ann = VISUAL_ANNOTATIONS[bvid]
            merged = dict(item)
            merged.update(
                {
                    "frame_sheet_path": str(sheet_path),
                    "visual_source": m["visual_source"],
                    "resolution": m.get("resolution"),
                    "aspect_ratio": infer_aspect_ratio(m.get("resolution")),
                    "cuts_per_min": m.get("cuts_per_min"),
                    "scene_cuts": m.get("scene_cuts"),
                    "silence_ratio": m.get("silence_ratio"),
                    "cold_open_type": ann["cold_open_type"],
                    "cold_open_hook": ann["cold_open_hook"],
                    "hook_style": f"[{ann['cold_open_type']}] {ann['cold_open_hook']}",
                    "subtitle_visual": ann["subtitle_visual"],
                    "subtitle_bottom_pct": ann["subtitle_bottom_pct"],
                    "subtitle_has_box": ann["subtitle_has_box"],
                    "subtitle_color_coded": ann["subtitle_color_coded"],
                    "overlay_and_effects": ann["overlay_and_effects"],
                    "overlay_style_type": ann["overlay_style_type"],
                    "framing_and_camera": ann["framing_and_camera"],
                    "ui_strategy": ann["ui_strategy"],
                    "editing_pacing": ann["editing_pacing"],
                    "visual_quality_reason": ann["visual_quality_reason"],
                    "visual_notes": f"UI策略={ann['ui_strategy']} | 开场={ann['cold_open_type']} | 字幕距底{ann['subtitle_bottom_pct']}%({'有底框' if ann['subtitle_has_box'] else '无底框'}) | {ann['overlay_style_type']}",
                }
            )
            visual_out.append(merged)

    OUT_VISUAL.write_text(json.dumps(visual_out, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_REJECTED.write_text(json.dumps(rejected_out, ensure_ascii=False, indent=2), encoding="utf-8")

    # Print rich verification & quantitative summary
    cpms = [x["cuts_per_min"] for x in visual_out if x["cuts_per_min"] is not None]
    sils = [x["silence_ratio"] for x in visual_out if x["silence_ratio"] is not None]
    durs = [x["duration_sec"] for x in visual_out]
    likes = [x["like_rate"] for x in visual_out]
    bot_pcts_169 = [x["subtitle_bottom_pct"] for x in visual_out if x["aspect_ratio"] == "16:9" and x["subtitle_bottom_pct"] <= 20]

    print(f"=== TRACK 4 (short) VISUAL VERIFICATION SUMMARY ===")
    print(f"Total inspected: {len(raw_items)} | PASSED: {len(visual_out)} | REJECTED: {len(rejected_out)}")
    print(f"Visual source: {Counter(x['visual_source'] for x in visual_out)}")
    print(f"Aspect ratios (PASS): {Counter(x['aspect_ratio'] for x in visual_out)}")
    print(f"Duration median: {statistics.median(durs):.1f}s (range {min(durs)}s~{max(durs)}s)")
    print(f"Like rate median: {statistics.median(likes)*100:.2f}% (mean {statistics.mean(likes)*100:.2f}%)")
    print(f"FFmpeg cuts/min: median={statistics.median(cpms):.2f}, mean={statistics.mean(cpms):.2f}, range={min(cpms)}~{max(cpms)}")
    print(f"FFmpeg silence_ratio: median={statistics.median(sils)*100:.2f}%, mean={statistics.mean(sils)*100:.2f}%, zero-silence={sum(1 for s in sils if s == 0)}/{len(sils)}")
    print(f"16:9 bottom-subtitle margin median: {statistics.median(bot_pcts_169):.1f}% (range {min(bot_pcts_169)}%-{max(bot_pcts_169)}%)")
    print(f"Subtitle box-free rate: {sum(1 for x in visual_out if not x['subtitle_has_box'])}/{len(visual_out)} ({sum(1 for x in visual_out if not x['subtitle_has_box'])/len(visual_out)*100:.1f}%)")
    print(f"Subtitle color-coded rate: {sum(1 for x in visual_out if x['subtitle_color_coded'])}/{len(visual_out)} ({sum(1 for x in visual_out if x['subtitle_color_coded'])/len(visual_out)*100:.1f}%)")
    print(f"UI strategy dist: {Counter(x['ui_strategy'] for x in visual_out)}")
    print(f"Cold open dist: {Counter(x['cold_open_type'] for x in visual_out)}")
    print(f"Overlay style dist: {Counter(x['overlay_style_type'] for x in visual_out)}")
    print(f"Reject categories: {Counter(x['reject_category'] for x in rejected_out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
