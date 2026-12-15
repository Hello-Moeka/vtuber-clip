"""Clean distribution bundler for sharing and secondary development (`vclip export-dist`).

Exports a lightweight, privacy-safe copy (and optional `.zip` archive) of the project:
- Includes: `src/vclip`, `tests`, `.agents/skills/vtuber-clip`, sanitized `profiles/` templates,
  `examples/`, `config.yaml`, `pyproject.toml`, `uv.lock`, `.gitignore`, `README.md`, `DEVELOPMENT.md`,
  and the distilled Bilibili empirical style guides (`research/bili_style/*.md`).
- Excludes: personal VODs (`input/*.mp4`), working caches (`work/`, `.cache/`, `.venv/`, `.pytest_cache/`),
  rendered deliverables (`output/`), streamer-specific local profiles (unless `--include-custom-profiles`),
  and ~100MB scraped research frame JPEGs (unless `--include-research-data`).
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from typing import Any

from vclip.config import resolve_project_root

DEFAULT_SAFE_PROFILES = {
    "default.yaml",
    "example_vtuber.yaml",
    "example_dirty_ui_vtuber.yaml",
}

RESEARCH_DOC_WHITELIST = {
    "vclip_production_guide.md",
    "B站虚拟主播切片风格深度调研报告.md",
}

TOP_LEVEL_FILES = (
    ".gitignore",
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    "config.yaml",
    "README.md",
    "DEVELOPMENT.md",
)

EMPTY_GITKEEP_DIRS = (
    "input",
    "work",
    "output",
    "assets/bgm",
    "assets/sfx",
)


def _ignore_pycache(_dir: str, names: list[str]) -> set[str]:
    return {
        n
        for n in names
        if n in ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "engine_config.json")
        or n.endswith((".pyc", ".pyo"))
    }


def export_clean_distribution(
    out_dir: str | Path | None = None,
    *,
    project_root: str | Path | None = None,
    make_zip: bool = True,
    include_custom_profiles: bool = False,
    include_audio_assets: bool = False,
    include_research_data: bool = False,
) -> dict[str, Any]:
    """Export a clean, distributable project bundle + standalone Skill bundle."""
    root = resolve_project_root(explicit_root=project_root)
    target_dir = Path(out_dir).resolve() if out_dir else (root / "dist" / "vtuber-clip-kit")

    # Safety guard: never wipe project root itself
    if target_dir == root or root in target_dir.parents and target_dir.parent == root and target_dir.name in ("src", "profiles", "input", "output", "work"):
        raise ValueError(f"Unsafe distribution output directory: {target_dir}")

    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    copied_files = 0

    # 1. Top-level metadata & docs
    for fname in TOP_LEVEL_FILES:
        src_f = root / fname
        if src_f.exists():
            shutil.copy2(src_f, target_dir / fname)
            copied_files += 1

    # 2. Source code, tests, examples, and Workspace Skill (.agents/skills/vtuber-clip)
    for rel_tree in ("src", "tests", "examples", ".agents"):
        src_tree = root / rel_tree
        if src_tree.is_dir():
            dst_tree = target_dir / rel_tree
            shutil.copytree(src_tree, dst_tree, ignore=_ignore_pycache)
            copied_files += sum(1 for p in dst_tree.rglob("*") if p.is_file())

    # 3. Profiles (privacy-safe templates by default)
    src_profiles = root / "profiles"
    dst_profiles = target_dir / "profiles"
    dst_profiles.mkdir(parents=True, exist_ok=True)
    if src_profiles.is_dir():
        for pf in sorted(src_profiles.glob("*.yaml")):
            if include_custom_profiles or pf.name in DEFAULT_SAFE_PROFILES:
                shutil.copy2(pf, dst_profiles / pf.name)
                copied_files += 1

    # 4. Distilled Bilibili empirical guides (skipping 100MB+ raw frames unless requested)
    src_res = root / "research" / "bili_style"
    if src_res.is_dir():
        dst_res = target_dir / "research" / "bili_style"
        if include_research_data:
            shutil.copytree(src_res, dst_res, ignore=_ignore_pycache)
            copied_files += sum(1 for p in dst_res.rglob("*") if p.is_file())
        else:
            dst_res.mkdir(parents=True, exist_ok=True)
            for doc_name in RESEARCH_DOC_WHITELIST:
                dp = src_res / doc_name
                if dp.exists():
                    shutil.copy2(dp, dst_res / doc_name)
                    copied_files += 1

    # 5. Empty runtime directories with .gitkeep (SFX & BGM auto-synthesize on first run)
    for rel_empty in EMPTY_GITKEEP_DIRS:
        ed = target_dir / rel_empty
        ed.mkdir(parents=True, exist_ok=True)
        gk = ed / ".gitkeep"
        gk.write_text("", encoding="utf-8")
        copied_files += 1

    if include_audio_assets and (root / "assets").is_dir():
        for wav in (root / "assets").rglob("*.wav"):
            rel = wav.relative_to(root)
            dst_wav = target_dir / rel
            dst_wav.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wav, dst_wav)
            copied_files += 1

    zip_path: Path | None = None
    zip_size_bytes = 0
    if make_zip:
        zip_path = target_dir.with_suffix(".zip")
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for file_p in sorted(target_dir.rglob("*")):
                if file_p.is_file():
                    arcname = Path(target_dir.name) / file_p.relative_to(target_dir)
                    zf.write(file_p, arcname=str(arcname).replace("\\", "/"))
        zip_size_bytes = zip_path.stat().st_size

    return {
        "bundle_dir": str(target_dir),
        "zip_path": str(zip_path) if zip_path else None,
        "zip_size_bytes": zip_size_bytes,
        "copied_files": copied_files,
        "included_custom_profiles": include_custom_profiles,
        "included_audio_assets": include_audio_assets,
        "included_research_data": include_research_data,
    }
