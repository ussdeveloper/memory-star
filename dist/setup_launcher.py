"""Extract bundled installer payload and run MemoryStar-Setup.ps1 (PyInstaller entry)."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def stage_payload(src: Path) -> Path:
    work = Path(tempfile.mkdtemp(prefix="memorystar-setup-"))
    shutil.copy2(src / "MemoryStar-Setup.ps1", work / "MemoryStar-Setup.ps1")
    for name in ("memorystar", "install", "AGENTS.md"):
        item = src / name
        if not item.exists():
            continue
        dest = work / name
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)
    return work


def main() -> int:
    src = bundle_root()
    ps1 = src / "MemoryStar-Setup.ps1"
    if not ps1.is_file():
        print("Missing MemoryStar-Setup.ps1 in bundle", file=sys.stderr)
        return 1

    if getattr(sys, "frozen", False):
        work = stage_payload(src)
    else:
        work = src

    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(work / "MemoryStar-Setup.ps1"),
        *sys.argv[1:],
    ]
    return subprocess.call(cmd, cwd=str(work))


if __name__ == "__main__":
    raise SystemExit(main())
