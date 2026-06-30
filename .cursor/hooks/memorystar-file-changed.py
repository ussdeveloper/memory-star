#!/usr/bin/env python3
"""Cursor hook: queue MemoryStar file sync after agent edits a file."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

WEBHOOK_HOST = os.environ.get("MEMORYSTAR_WEBHOOK_HOST", "127.0.0.1")


def _resolve_port(project_path: str) -> int:
    """Per-project webhook port from .memorystar/runtime.json (falls back to env, then 9120)."""
    if project_path:
        runtime = os.path.join(project_path, ".memorystar", "runtime.json")
        try:
            with open(runtime, encoding="utf-8") as fh:
                port = json.load(fh).get("webhook_port")
                if port:
                    return int(port)
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return int(os.environ.get("MEMORYSTAR_WEBHOOK_PORT", "9120"))


def _extract_paths(payload: dict) -> tuple[str, str]:
    file_path = (
        payload.get("file_path")
        or payload.get("path")
        or payload.get("filePath")
        or ""
    )
    project_path = (
        payload.get("project_path")
        or payload.get("workspace_root")
        or payload.get("workspaceRoot")
        or payload.get("cwd")
        or os.environ.get("MEMORYSTAR_PROJECT_PATH", "")
    )
    if not project_path and file_path:
        project_path = os.path.dirname(os.path.abspath(file_path))
    if not project_path:
        project_path = os.getcwd()
    return project_path, file_path


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        payload = {}

    project_path, file_path = _extract_paths(payload)
    if not project_path:
        print("{}")
        return 0

    port = _resolve_port(project_path)
    body = json.dumps({"project_path": project_path, "file_path": file_path}).encode("utf-8")
    req = urllib.request.Request(
        f"http://{WEBHOOK_HOST}:{port}/webhook/file-changed",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            json.loads(resp.read().decode("utf-8"))
        print("{}")
    except (urllib.error.URLError, TimeoutError, OSError):
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
