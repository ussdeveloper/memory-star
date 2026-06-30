"""Extract bundled installer payload and run MemoryStar-Setup.ps1 (PyInstaller entry)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def log_path() -> Path:
    """Where MemoryStar-Setup.ps1 writes its transcript (Desktop, then home)."""
    desktop = Path(os.path.expanduser("~")) / "Desktop"
    base = desktop if desktop.is_dir() else Path(os.path.expanduser("~"))
    return base / "MemoryStar-Setup.log"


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


def _pause(code: int) -> None:
    """Keep the EXE console window open so the user can read/copy any errors."""
    log = log_path()
    print()
    print("=" * 60)
    if code == 0:
        print("  MemoryStar installer finished.")
    else:
        print(f"  MemoryStar installer exited with code {code}.")
        print("  Something went wrong - copy the text above or the log file below.")
    if log.exists():
        print(f"  Full log: {log}")
    print("=" * 60)
    try:
        input("Press Enter to close this window...")
    except (EOFError, KeyboardInterrupt):
        pass


def main() -> int:
    code = 1
    try:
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
        code = subprocess.call(cmd, cwd=str(work))
    except Exception as e:  # noqa: BLE001 - last-resort guard so window still pauses
        print(f"\n[LAUNCHER ERROR] {e}", file=sys.stderr)
        code = 1
    finally:
        _pause(code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
