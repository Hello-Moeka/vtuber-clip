#!/usr/bin/env python3
"""Portable cross-workspace launcher for the `vclip` CLI engine.

Resolution priority for the `vclip` project root:
1. `--project-root <dir>` CLI flag (stripped before forwarding to `vclip`)
2. `VCLIP_HOME` environment variable
3. Current working directory or any ancestor containing `pyproject.toml` (`name = "vclip"`)
4. Optional `<skill_dir>/engine_config.json` (`{"engine_root": "..."}`) created for machine-global plugins
5. Repository root relative to `.agents/skills/vtuber-clip/scripts/run_vclip.py`
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _is_vclip_repo(path: Path) -> bool:
    pyproj = path / "pyproject.toml"
    if not pyproj.is_file():
        return False
    try:
        head = pyproj.read_text(encoding="utf-8", errors="ignore")[:600]
        return 'name = "vclip"' in head or "name='vclip'" in head
    except OSError:
        return False


def locate_engine_root(explicit: str | None = None) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if p.exists():
            return p

    env_home = os.environ.get("VCLIP_HOME", "").strip()
    if env_home:
        ep = Path(env_home).expanduser().resolve()
        if ep.exists():
            return ep

    cwd = Path.cwd().resolve()
    for anc in (cwd, *cwd.parents):
        if _is_vclip_repo(anc):
            return anc

    skill_dir = Path(__file__).resolve().parent.parent
    cfg_file = skill_dir / "engine_config.json"
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            er = str(data.get("engine_root") or "").strip()
            if er and Path(er).expanduser().exists():
                return Path(er).expanduser().resolve()
        except Exception:
            pass

    # If located inside `<repo>/.agents/skills/vtuber-clip/scripts/run_vclip.py`
    repo_cand = skill_dir.parents[2] if len(skill_dir.parents) >= 3 else skill_dir
    if _is_vclip_repo(repo_cand):
        return repo_cand

    raise SystemExit(
        "无法定位 vclip 引擎目录。请在 vclip 项目目录内运行、设置环境变量 VCLIP_HOME，"
        f"或在 {cfg_file} 中配置 {{\"engine_root\": \"你的vclip项目绝对路径\"}}。"
    )


def main() -> int:
    argv = list(sys.argv[1:])
    explicit_root: str | None = None
    if len(argv) >= 2 and argv[0] == "--project-root":
        explicit_root = argv[1]
        argv = argv[2:]

    engine_root = locate_engine_root(explicit_root)
    env = os.environ.copy()
    env["VCLIP_HOME"] = str(engine_root)

    # Prefer direct virtualenv python `-m vclip.cli` (zero uv lock/network check overhead)
    win_py = engine_root / ".venv" / "Scripts" / "python.exe"
    posix_py = engine_root / ".venv" / "bin" / "python"
    win_vclip = engine_root / ".venv" / "Scripts" / "vclip.exe"
    posix_vclip = engine_root / ".venv" / "bin" / "vclip"

    if win_vclip.is_file():
        cmd = [str(win_vclip), *argv]
    elif posix_vclip.is_file():
        cmd = [str(posix_vclip), *argv]
    elif win_py.is_file():
        env["PYTHONPATH"] = str(engine_root / "src") + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [str(win_py), "-m", "vclip.cli", *argv]
    elif posix_py.is_file():
        env["PYTHONPATH"] = str(engine_root / "src") + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [str(posix_py), "-m", "vclip.cli", *argv]
    elif shutil.which("uv"):
        cmd = ["uv", "run", "--project", str(engine_root), "vclip", *argv]
    else:
        env["PYTHONPATH"] = str(engine_root / "src") + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [sys.executable, "-m", "vclip.cli", *argv]

    proc = subprocess.run(cmd, cwd=str(engine_root), env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
