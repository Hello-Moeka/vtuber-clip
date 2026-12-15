"""Configuration and multi-VTuber profile loading for vclip."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


def resolve_project_root(
    explicit_root: str | Path | None = None,
    config_path: str | Path | None = None,
) -> Path:
    """Resolve the vclip workspace/project root across source checkouts, wheel installs, and VCLIP_HOME."""
    if explicit_root:
        p = Path(explicit_root).expanduser().resolve()
        if p.exists():
            return p

    if config_path:
        cp = Path(config_path).expanduser()
        if cp.exists():
            return cp.resolve().parent

    env_home = os.environ.get("VCLIP_HOME", "").strip()
    if env_home:
        ep = Path(env_home).expanduser().resolve()
        if ep.exists():
            return ep

    cwd = Path.cwd().resolve()
    for ancestor in (cwd, *cwd.parents):
        if (ancestor / "config.yaml").exists() and (ancestor / "profiles").is_dir():
            return ancestor
        if (ancestor / "pyproject.toml").exists() and (ancestor / "src" / "vclip").is_dir():
            return ancestor

    # Source checkout fallback (when running via editable install / .pth)
    src_candidate = Path(__file__).resolve().parents[2]
    if (src_candidate / "pyproject.toml").exists():
        return src_candidate

    return cwd


class PathsConfig(BaseModel):
    input_dir: str = "input"
    work_dir: str = "work"
    output_dir: str = "output"
    profiles_dir: str = "profiles"
    assets_dir: str = "assets"
    ffmpeg_bin: str = ""
    ffprobe_bin: str = ""


class ASRConfig(BaseModel):
    engine: Literal["funasr"] = "funasr"
    paraformer_model: str = "paraformer-zh"
    vad_model: str = "fsmn-vad"
    punc_model: str = "ct-punc"
    spk_model: str = "cam++"
    sensevoice_model: str = "iic/SenseVoiceSmall"
    enable_sensevoice_events: bool = True
    device: str = "cuda:0"
    batch_size_s: int = 300


class DanmakuConfig(BaseModel):
    window_sec: float = 15.0
    hot_keywords: list[str] = Field(
        default_factory=lambda: [
            "哈哈",
            "草",
            "？",
            "?",
            "666",
            "典",
            "绷不住",
            "地狱",
            "逆天",
            "爆",
            "笑死",
            "好活",
            "离谱",
            "wc",
            "卧槽",
            "什么鬼",
            "难绷",
            "抽象",
            "哈哈哈哈",
            "急了",
            "孝",
        ]
    )
    render_on_final: bool = False
    max_danmaku_per_sec: int = 3


class JumpCutConfig(BaseModel):
    enabled: bool = True
    min_pause_to_cut: float = 0.48
    pad_before: float = 0.14
    pad_after: float = 0.18
    min_segment_sec: float = 0.35


class ClipDefaultsConfig(BaseModel):
    target_min_sec: float = 60.0
    target_max_sec: float = 180.0
    hard_min_sec: float = 30.0
    hard_max_sec: float = 360.0
    hook_min_sec: float = 2.5
    hook_max_sec: float = 6.0


class StyleConfig(BaseModel):
    font_name: str = "Microsoft YaHei"
    font_file: str = "C:/Windows/Fonts/msyhbd.ttc"
    main_font_size: int = 70
    main_primary_color: str = "&H00FFFFFF"
    main_outline_color: str = "&H00281818"
    main_outline: float = 5.8
    emphasis_font_size: int = 78
    emphasis_primary_color: str = "&H0000E5FF"
    commentary_font_size: int = 46
    commentary_primary_color: str = "&H00B8F5FF"
    hook_badge_text: str = "高能预告"
    watermark_enabled: bool = False
    watermark_position: Literal["top_right", "top_left"] = "top_right"
    max_chars_per_line: int = 15
    zoom_scale: float = 1.55


class FramingConfig(BaseModel):
    reframe_mode: Literal["native_full", "smart_lift_sub", "mild_crop", "studio_reframe"] = "native_full"
    face_anchor: list[float] = Field(default_factory=lambda: [0.5, 0.42])
    bottom_ui_bar_pct: float = 0.0
    mild_crop_scale: float = 1.18
    studio_crop_box: list[int] = Field(default_factory=list)
    use_bottom_scrim: bool = False
    soft_bottom_vignette: bool = False
    spotlight_backdrop: Literal["none", "left_blur", "full_dim"] = "none"
    card_position: Literal["left", "right"] = "left"
    hook_position: Literal["left", "right"] = "left"


class SubtitleOverrideConfig(BaseModel):
    font_file: str = ""
    font_size: int | None = None
    margin_v: int | None = None
    outline_width: float | None = None


class CoverConfig(BaseModel):
    probe_count: int = 10
    top_frames: int = 4
    quick_cover_enabled: bool = True
    vtuber_art_brief_enabled: bool = True


class RenderConfig(BaseModel):
    mode: Literal["both", "final", "jianying"] = "both"
    video_codec: str = "h264_nvenc"
    nvenc_cq: int = 20
    x264_crf: int = 19
    audio_bitrate: str = "192k"
    loudnorm: bool = True
    bgm_path: str = ""
    bgm_volume: float = 0.12


class LLMConfig(BaseModel):
    base_url: str = "https://api.deepseek.com/v1"
    api_key_env: str = "VCLIP_LLM_API_KEY"
    model: str = "deepseek-chat"
    temperature: float = 0.6
    max_clips: int = 6


class UIConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765


class VtuberArtConfig(BaseModel):
    character_image: str = ""
    brand_colors: list[str] = Field(default_factory=list)
    series_elements: str = ""


class VtuberProfile(BaseModel):
    profile_id: str = "default"
    name: str = "默认主播"
    fan_name: str = "观众"
    multi_speaker: bool = False
    hotwords: list[str] = Field(default_factory=list)
    corrections: dict[str, str] = Field(default_factory=dict)
    forbidden_keywords: list[str] = Field(default_factory=list)
    source_prefix: str = "直播录播"
    bgm_path: str = ""
    style: dict[str, Any] = Field(default_factory=dict)
    framing: FramingConfig = Field(default_factory=FramingConfig)
    subtitle: SubtitleOverrideConfig = Field(default_factory=SubtitleOverrideConfig)
    vtuber_art: VtuberArtConfig = Field(default_factory=VtuberArtConfig)


class AppConfig(BaseModel):
    paths: PathsConfig = Field(default_factory=PathsConfig)
    asr: ASRConfig = Field(default_factory=ASRConfig)
    danmaku: DanmakuConfig = Field(default_factory=DanmakuConfig)
    jumpcut: JumpCutConfig = Field(default_factory=JumpCutConfig)
    clip_defaults: ClipDefaultsConfig = Field(default_factory=ClipDefaultsConfig)
    style: StyleConfig = Field(default_factory=StyleConfig)
    framing: FramingConfig = Field(default_factory=FramingConfig)
    cover: CoverConfig = Field(default_factory=CoverConfig)
    render: RenderConfig = Field(default_factory=RenderConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ui: UIConfig = Field(default_factory=UIConfig)


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load YAML configuration, falling back to VCLIP_HOME/project root or defaults if missing."""
    cfg_path = Path(path)
    if not cfg_path.exists() and not cfg_path.is_absolute():
        alt = resolve_project_root() / cfg_path
        if alt.exists():
            cfg_path = alt
    if not cfg_path.exists():
        return AppConfig()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)


def load_profile(name_or_path: str | Path, cfg: AppConfig) -> tuple[VtuberProfile, AppConfig]:
    """Load a VTuber profile and return `(profile, merged_config)`."""
    candidate = Path(name_or_path)
    if not candidate.exists():
        stem = str(name_or_path)
        if not stem.endswith((".yaml", ".yml")):
            stem = f"{stem}.yaml"
        candidate = Path(cfg.paths.profiles_dir) / stem
        if not candidate.exists() and not Path(cfg.paths.profiles_dir).is_absolute():
            alt = resolve_project_root() / cfg.paths.profiles_dir / stem
            if alt.exists():
                candidate = alt

    if not candidate.exists():
        if str(name_or_path) == "default":
            return VtuberProfile(), cfg
        raise FileNotFoundError(f"VTuber profile not found: {name_or_path} ({candidate})")

    raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
    raw.setdefault("profile_id", candidate.stem)
    profile = VtuberProfile.model_validate(raw)

    merged_cfg = cfg.model_copy(deep=True)
    if profile.style:
        style_data = merged_cfg.style.model_dump()
        for k, v in profile.style.items():
            if k in style_data and v is not None:
                style_data[k] = v
        merged_cfg.style = StyleConfig.model_validate(style_data)
    if profile.bgm_path:
        merged_cfg.render.bgm_path = profile.bgm_path
    if isinstance(raw.get("framing"), dict):
        framing_data = merged_cfg.framing.model_dump()
        for k, v in raw["framing"].items():
            if k in framing_data and v is not None:
                framing_data[k] = v
        merged_cfg.framing = FramingConfig.model_validate(framing_data)
        profile.framing = merged_cfg.framing.model_copy(deep=True)
    return profile, merged_cfg
